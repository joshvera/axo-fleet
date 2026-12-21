"""Ask one question in a Codex side chat without submitting a main-turn message."""
import fcntl
import hashlib
import os
from pathlib import Path
import re
import time

from .fleet import execute
from .inputs import lane, parse, token

PROMPT = re.compile(r"^[ \t]*›[ \t]*(.*)$", re.M)
SWITCH = "ctrl+/ to switch"
ARCHIVE = "ctrl+c to archive"


def footer(screen: str) -> str:
    # Rex includes scrollback. Never authorize a key from an earlier transcript.
    rows = screen.rstrip().lower().splitlines()[-8:]
    for i in reversed(range(len(rows))):
        if rows[i].lstrip().startswith("›"):
            return "\n".join(rows[i:]).strip()
    return ""


def side_visible(screen: str) -> bool:
    hints = footer(screen).partition("\n")[2]
    return ARCHIVE in hints and SWITCH in hints


def main_visible(screen: str) -> bool:
    tail = footer(screen)
    return (tail.partition("\n")[0].strip() == "› ask codex to do anything" and SWITCH not in tail
            and ARCHIVE not in tail and "side from main thread" not in tail)


def busy_main(screen: str) -> bool:
    if not main_visible(screen):
        return False
    # Only the live status immediately above the composer counts, never scrollback.
    composer = list(PROMPT.finditer(screen))[-1]
    rows = screen[:composer.start()].rstrip().splitlines()
    if rows and rows[-1].lstrip().startswith("└ Tip:"):
        rows.pop()
    return bool(rows and re.fullmatch(r"• Working \([^()]+ • esc to interrupt\)", rows[-1].strip()))


def archive_dialog(before: str, current: str) -> bool:
    """Require a new, unambiguous modal with Cancel visibly selected."""
    if side_visible(current) or main_visible(current):
        return False
    rows = [row.strip() for row in current.splitlines()[-10:] if row.strip()]
    titles = [i for i, row in enumerate(rows) if re.fullmatch(r"Archive .+\?", row)]
    if len(rows) < 2 or titles != [len(rows) - 2]:
        return False
    if rows[-2] in before:
        return False
    return bool(re.fullmatch(r"(?:›\s+Cancel|\[Cancel\])\s+Archive", rows[-1]))


def answer(screen: str, question: str) -> str | None:
    if not side_visible(screen):
        return None
    prompts = list(PROMPT.finditer(screen))
    if len(prompts) < 2:
        return None
    sent, composer = prompts[-2:]
    body = screen[sent.end():composer.start()]
    if "esc to interrupt" in body.lower() or "esc to interrupt" in footer(screen):
        return None
    # A long question may wrap onto additional rows.
    lines = body.splitlines()
    for i, line in enumerate(lines):
        if line.lstrip().startswith("• "):
            wrapped = [part for part in lines[:i] if not part.lstrip().startswith("─")]
            echo = " ".join([sent[1], *wrapped]).strip().removeprefix("/btw ")
            if "".join(echo.split()) != "".join(question.split()):
                return None
            return "\n".join([line.lstrip()[2:], *lines[i+1:]]).strip() or None
    return None


def ask(executable: str, name: str, question: str, session: str | None,
        timeout: int, directory: Path) -> dict:
    lane(name)
    if not question.strip() or not question.isprintable():
        raise ValueError("btw requires one printable question")
    if not 1 <= timeout <= 300:
        raise ValueError("timeout must be 1 to 300 seconds")
    deadline = time.monotonic() + timeout

    def call(*args: str) -> str:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("btw timed out; inspect the lane before retrying")
        return execute([executable, *args], rex=True, timeout=min(remaining, 10))

    def pause() -> None:
        time.sleep(max(0, min(0.25, deadline - time.monotonic())))

    selector = session or os.environ.get("REX_BLOCK") or os.environ.get("REX_SESSION")
    info = parse(call("session", "inspect", *([token(selector)] if selector else []), "--json"))
    if not isinstance(info, dict) or not isinstance(info.get("windows"), list):
        raise ValueError("invalid Rex session")
    matches = [w.get("focused_block_id") for w in info["windows"]
               if isinstance(w, dict) and w.get("label") == name]
    if len(matches) != 1:
        raise ValueError("expected exactly one named lane window")
    block = token(matches[0])
    target = ["--session", token(info.get("session_id")), "--block", block]

    def capture() -> str:
        return call("capture", *target, "--trim")

    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = hashlib.sha256(block.encode()).hexdigest()
    with (directory / f"btw-{key}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another btw is active for this lane") from None
        screen = capture()
        if not busy_main(screen):
            raise ValueError("side chat already open or busy main Codex prompt unavailable")
        question = question.strip()
        call("send", *target, "--", "/btw " + question)
        call("send-key", *target, "enter")
        previous = None
        while True:
            pause()
            screen = capture()
            if previous and not side_visible(screen):
                raise ValueError("side footer disappeared; left the terminal untouched")
            reply = answer(screen, question)
            if reply and reply == previous:
                break
            previous = reply
        # The most recent capture must still show the active side footer.
        call("send-key", *target, "ctrl+c")
        while True:
            pause()
            current = capture()
            if main_visible(current):
                raise ValueError("returned to main without an archive confirmation")
            if current == screen:
                continue
            if not archive_dialog(screen, current):
                raise ValueError("ambiguous archive confirmation; inspect the lane")
            break
        call("send-key", *target, "right", "enter")
        while True:
            pause()
            if main_visible(capture()):
                return {"lane": name, "reply": reply}
