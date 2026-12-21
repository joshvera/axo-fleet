# RFD0001 - Axo-Native Fleet Orchestration

- Feature Name: `axo-native-fleet`
- Status: Accepted
- Author: Josh Vera
- Start Date: 2026-04-17
- Updated: 2026-04-17

## Summary

Migrate `codex-fleet` into `axo-fleet` so local Git worktree lanes, structured prompt delivery, turn-completion watching, and quick side questions run natively on **Axo** (supporting `pi`, `codex`, `claude-code`, and `opencode` harnesses) while preserving **Rex** as an explicit secondary backend (`--backend rex`) and keeping **Claude Projects** and **Axo Projects** as first-class orchestrators.

## Motivation

`codex-fleet` already solves four durable, runtime-agnostic problems well: isolated Git worktree lanes (`git twig`), cryptographic/remote handoff verification (`check-handoff`, `check-bundle`), pure review/budget delivery policy (`delivery`), and an at-least-once SQLite event inbox (`watch`). However, its runtime layer is coupled to Codex CLI inside Rex terminals:

1. **Terminal-keystroke fragility**: Sending instructions via `rex send` types into a terminal PTY; a busy or shell-dropped pane can execute prompt text.
2. **Screen-scraping side chats**: `fleet btw` scrapes Codex's TUI footer and archive modal.
3. **Single-harness lock-in**: Launch, restart, rollout parsing, and sandbox profiles assume Codex CLI and `$CODEX_HOME`.
4. **Worktree layout friction with Axo MCP**: Axo's `agents_create` enforces that a child session's workspace lies within its creator's workspace (`crates/axo-server/src/agents/service.rs`). A `<repo>/main` + sibling `<repo>/fleet-<lane>` layout lets an Axo coordinator rooted at `<repo>/` own every lane workspace, whereas `<repo>.fleet-<lane>` only works from host/account principals.

Axo natively provides structured multi-harness session management (`axo session create|list|show|prompt|fork|recover|close|watch`), idempotent managed-agent RPCs (`axo.managed.*`), Axo Projects (`projects_*`), and Erlang-style supervision (`agents_supervise`).

## Goals

- Rename the package, CLI, state directory, and temporary Git refs to `axo_fleet` / `axo-fleet`, preserving the Python library APIs (`Inbox.transaction()`, `classify_turn`, `evidence`, `delivery`, `guard`) used by private overlays such as `vrai-fleet`.
- Support `--backend axo|rex` with `axo` as the default backend.
- Support harness selection (`--agent pi|codex|claude-code|opencode`) on Axo, emitting Codex permission profiles only when needed (`--agent codex` or `--backend rex`).
- Auto-detect both worktree layouts: `<repo>/main` + `<repo>/fleet-<name>` and legacy `<repo>.fleet-<name>`.
- Replace terminal-keystroke delivery and TUI scraping on Axo with `axo session prompt --message-file -`, `axo session watch --json`, `axo rpc call axo.managed.history`, and `axo session fork`.
- Support Rex visibility natively via `fleet attach <lane>` (opening `axo attach <sid>` in Rex, matching AxoMac's `feat/rex-terminal` behavior) and keep `--backend rex` working for standalone Rex lanes (including `rex send` + `rex send-key enter` when `--submit` is unavailable).
- Support both **Claude Projects** (backgrounded one-shot `watch run --once` wake + Stop guard + Dispatcher/Ops split) and **Axo Projects** (coordinator + Axo Supervision + `watch run --compact --notify-axo <sid>`).
- Preserve zero third-party Python dependencies (Python 3.11+ standard library only).

## Non-goals

- Reimplementing Axo's daemon, relay, or MCP servers inside `axo-fleet`.
- Automatic pushing, PR creation, or merging without operator authority.
- Changing the pure `delivery.decide()` or `evidence.verify_handoff()` trust model.

## Guide-level explanation

From a project checkout (either `<repo>/main` or a standalone `<repo>`):

```sh
axo-fleet fleet create parser
axo-fleet fleet launch parser --agent pi
axo-fleet fleet send parser --message 'Read .axo-fleet/briefs/parser.md and begin.'
axo-fleet fleet btw parser 'Which tests are still running?'
axo-fleet fleet capture parser
axo-fleet fleet restart parser
```

To bridge Axo session completions into the durable Watch inbox:

```sh
axo-fleet watch init --self orchestrator
axo-fleet watch bridge &
axo-fleet watch run --compact
```

To use Rex terminals instead of Axo:

```sh
axo-fleet fleet --backend rex --rex "$REX" launch parser --session myproject
```

Orchestrators in **Claude Projects** or **Axo Projects** inspect `watch brief` / `watch pending` (or receive Axo `[Supervision: completed|blocked|failed]` follow-ups), verify pushed branches with `axo-fleet check-handoff`, route reviews with `axo-fleet delivery`, and acknowledge handled event IDs.

## Reference-level explanation

### Worktree layout auto-detection

`Lane(root, name)` resolves the worktree path deterministically:
1. If a legacy sibling `<root.name>.fleet-<name>` already exists, use it.
2. Otherwise, if `root.name == "main"` (the `<repo>/main` container layout), place the worktree at `<root.parent>/fleet-<name>`.
3. Otherwise, place the worktree at `<root.parent>/<root.name>.fleet-<name>`.

In all cases the branch is `fleet/<name>` and `git twig new -b fleet/<name> <path> <head>` creates the worktree.

### Local lane-to-session registry

Axo sessions are identified by UUID (`session_id`), not mutable window labels. `axo_fleet/state.py` stores a `lanes` table in `watch.db` (or creates `watch.db` on demand under the resolved state directory) mapping `lane_name -> (session_id, backend, agent, updated_at)`.

### Axo backend (`axo_fleet/axo.py`)

Invokes the `axo` binary with a scrubbed environment (`PATH`, `LC_ALL=C`, `HOME`, and optional `AXO_SOCKET` / `--socket`). Never passes prompt text on argv when executing live: `send` writes the prompt to stdin via `--message-file -`.

- `doctor`: checks `axo agents --json` and daemon reachability.
- `launch`: runs `axo session create --folder <lane.path> --name <lane.name> --agent <agent> --json` and records the returned `id`.
- `list`: runs `axo session list --json` and joins with the local lane registry.
- `send`: resolves `session_id` from the lane registry (or explicit `--sid`) and runs `axo session prompt --sid <id> --message-file - --delivery <delivery> --json`.
- `capture`: fetches structured history via `axo rpc call axo.managed.history --params ... --json`, falling back to `axo session show --sid <id> --json`.
- `restart`: tries `axo session recover --sid <id> --json` or `axo session reopen`, or creates a fresh session with a continuation pointer when requested.
- `btw`: for `pi` sessions, forks the session (`axo session fork --sid <id> --json`), sends the question with `--delivery turn`, reads the reply from `axo.managed.history` / `axo session watch`, and closes the forked session (`axo session close --sid <fork_id> --yes --json`).

### Orchestrator wake paths

1. **Claude Projects (Dispatcher / Ops):** A Dispatcher thread arms a backgrounded one-shot wake (`axo-fleet watch run --once` or a private router like `claude_wake.py` built on `axo_fleet.watch.Inbox`), guarded by `examples/claude-stop-guard.sh`.
2. **Axo Projects coordinator:** Worker turns wake the coordinator natively via Axo Supervision (`[Supervision: completed|blocked|failed]`), while external CI/Rex/blocker events wake it via `axo-fleet watch run --compact --notify-axo <coordinator-sid>` (`axo session prompt --sid <sid> --delivery followUp --message-file -`).

### Event bridge (`axo-fleet watch bridge`)

Streams `axo session watch --json` NDJSON, filters turn-completion events belonging to registered lane session IDs, reads the lane's current Git `HEAD`, and ingests deterministic `agent` / `blocker` / `signal` events into `Inbox` so both Claude Projects and Axo Projects can consume Axo lane turns through the same durable SQLite inbox.

### Rex backend (`axo_fleet/fleet.py`)

Retained under `--backend rex`. `Rex.invoke("send", ...)` uses `rex send --submit` when advertised by `rex send --help`, and falls back to `rex send` followed by `rex send-key enter` on Rex versions without `--submit`.

### Invariants

- `--preview` never mutates state or invokes external runtimes.
- Every external command uses explicit argv lists (`shell=False`) and scrubbed environments.
- `delivery` and `check-handoff` remain pure/read-only recommendations; they never push, merge, or message agents.
- Lane names, session IDs, SHAs, and event tokens are validated at every boundary.
