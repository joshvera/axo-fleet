"""Send a fleet snapshot to the status server. The caller's reader decides what a snapshot reveals."""
from datetime import datetime
import json
from pathlib import Path
import re
import stat
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .inputs import fields, lane, parse, token

# server/src/snapshot.ts checks the same rules. Both run server/fixtures/snapshots.json.
MAX_BYTES = 512 * 1024
STATUSES = ("taken", "parked", "done", "failed", "cancelled")
LISTENER = ("running", "stopped", "unknown")
TIMEOUT = 20


def _time(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value, re.ASCII):
        raise ValueError("expected a UTC time such as 2026-12-21T12:00:00Z")
    datetime.fromisoformat(value)
    return value


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str) or len(value.encode("utf-16-le")) // 2 > limit:
        raise ValueError(f"expected text of at most {limit} characters")
    return value


def _list(value: object, limit: int) -> list:
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"expected a list of at most {limit} items")
    return value


def _choice(value: object, choices: tuple[str, ...]) -> str:
    if value not in choices:
        raise ValueError(f"expected one of: {', '.join(choices)}")
    return value


def _job(value: object) -> str:
    job = fields(value, "id kind queued_at history")
    token(job["kind"])
    _time(job["queued_at"])
    for item in _list(job["history"], 100):
        entry = fields(item, "at status summary")
        _time(entry["at"])
        _choice(entry["status"], STATUSES)
        _text(entry["summary"], 1000)
    return token(job["id"])


def check(value: object) -> dict:
    """Return a valid version 1 snapshot, or raise ValueError."""
    data = fields(value, "version fleet taken_at listener jobs wakes problems")
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("expected snapshot version 1")
    lane(data["fleet"])
    _time(data["taken_at"])
    _choice(data["listener"], LISTENER)
    problems = _list(data["problems"], 20)
    if not all(_text(problem, 300) for problem in problems):
        raise ValueError("empty problem")
    if data["jobs"] is not None:
        ids = [_job(job) for job in _list(data["jobs"], 1000)]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate job ID")
    if data["wakes"] is not None:
        for item in _list(data["wakes"], 1000):
            wake = fields(item, "id source kind received_at")
            for name in ("id", "source", "kind"):
                token(wake[name])
            _time(wake["received_at"])
    # An unread part must never look like an empty one.
    if not problems and (data["jobs"] is None or data["wakes"] is None or data["listener"] == "unknown"):
        raise ValueError("a missing part needs a problem that explains it")
    return data


def credentials(path: Path) -> dict[str, str]:
    """Read an Access service token from a file that only its owner can open."""
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("credentials file must be readable only by its owner (chmod 600)")
    try:
        data = fields(parse(path.read_text(encoding="utf-8")), "client_id client_secret")
        return {"CF-Access-Client-Id": token(data["client_id"]),
                "CF-Access-Client-Secret": token(data["client_secret"])}
    except ValueError:
        # Parser errors may quote the file.
        raise ValueError("credentials file must hold client_id and client_secret") from None


class _NoRedirect(HTTPRedirectHandler):
    """Access answers a bad token with a redirect to its sign-in page. Never send the token on."""

    def redirect_request(self, *_args, **_kwargs):
        return None


def send(url: str, snapshot: dict, headers: dict[str, str]) -> None:
    address = urlsplit(url)
    if address.scheme != "https" and not (address.scheme == "http" and address.hostname == "127.0.0.1"):
        raise ValueError("expected an https URL")
    body = json.dumps(snapshot, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()
    if len(body) > MAX_BYTES:
        raise ValueError("snapshot is too large")
    request = Request(url, data=body, method="PUT", headers={
        "Content-Type": "application/json", "User-Agent": "axo-fleet", **headers})
    try:
        with build_opener(_NoRedirect).open(request, timeout=TIMEOUT) as response:
            if response.status != 200 or json.load(response) != {"message": "stored"}:
                raise ValueError("status server gave an unexpected answer")
    except HTTPError as error:
        with error:
            raise ValueError(f"status server refused the snapshot (HTTP {error.code})") from None
