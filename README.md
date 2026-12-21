# axo-fleet

Run coding agents in isolated Git worktrees on **Axo** (with **Rex** for terminal
visibility and optional fallback), orchestrate them from **Claude Projects** or
**Axo Projects**, and verify that CI and independent review cover the exact commit
before merging.

Zero third-party Python dependencies (Python 3.11+ standard library only).

## How the pieces fit together

- **Lanes (`fleet create`)**: One Git worktree per task (`git twig new -b fleet/<name>`).
  Auto-detects both `<repo>/main` + sibling `<repo>/fleet-<name>` (so an Axo coordinator
  rooted at `<repo>/` satisfies Axo's child-workspace containment) and legacy
  `<repo>.fleet-<name>`.
- **Runtime (`--backend axo`, default)**: Launches durable `pi`, `codex`, `claude-code`,
  or `opencode` sessions in `axod`, sends prompts over stdin (`--message-file -`, never
  PTY keystrokes), inspects structured status/history, and answers quick side questions
  (`fleet btw`) by forking the session instead of scraping terminal UI.
- **Rex visibility (`fleet attach` & `--backend rex`)**: Axo sessions open and focus in
  Rex (`Axo` session tabs running `axo attach <sid>`). `fleet attach NAME` mirrors any
  headless lane into Rex; `--backend rex` remains available for standalone Rex lanes
  (supporting both `rex send --submit` and `rex send` + `rex send-key enter`).
- **Single-coordinator orchestration**:
  - **Axo Project coordinator** is the sole lane dispatcher, supervising all worker lanes
    natively via Axo `agents_supervise` (`[Supervision: completed|blocked|failed]`).
  - **Claude Projects (Ops & escalation)**: Woken only on explicit coordinator escalations,
    Ops queue items, or CI/external events ingested into `watch` (`axo-fleet watch run --once`
    + `examples/claude-stop-guard.sh`), so there are never two dispatchers competing over lanes.
  - External CI/Rex/blocker events can also wake an Axo coordinator directly via
    `axo-fleet watch run --compact --notify-axo <coordinator-sid>`.
- **Verification & Policy (`check-handoff`, `check-bundle`, `delivery`, `guard`)**:
  Pure, operator-controlled checks for pushed branches, isolated bundles, required CI
  checks, independent reviewer routes, budget/slot limits, and macOS Seatbelt build slots.

## Install & Try It Offline

Requires Python 3.11+ with SQLite, POSIX `fcntl`, Git 2.40+, and
[Twig](https://twig.leostera.dev/) (`git twig new`).

```sh
axo-fleet() { PYTHONPATH="$HOME/github/axo-fleet" python3 -P -m axo_fleet "$@"; }

python3 -m axo_fleet --help
python3 examples/demo.py
python3 -m unittest discover -s tests -v
```

Run project commands from the repository root (`<repo>/main` or `<repo>`).

## Quick Start: Axo + Rex

```sh
# 1. Verify Axo daemon and installed harnesses
axo-fleet fleet doctor

# 2. Create a worktree lane (skips Codex profile for non-codex agents)
axo-fleet fleet create parser --agent pi

# 3. Launch an Axo session in the lane worktree and mirror it in Rex
axo-fleet fleet launch parser --agent pi
axo-fleet fleet attach parser --session Axo

# 4. Send instructions safely over stdin, check status, or ask a side question
axo-fleet fleet send parser --delivery followUp \
  --message 'Read .axo-fleet/briefs/parser.md and begin. Push only fleet/parser.'
axo-fleet fleet status parser
axo-fleet fleet btw parser 'Which tests are still running?'
axo-fleet fleet capture parser --limit 10
axo-fleet fleet restart parser
```

Every runtime command supports `--preview` to print the exact argv without running it.

For standalone Rex lanes (without Axo):

```sh
REX="/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
axo-fleet fleet create parser --network
axo-fleet fleet --backend rex --rex "$REX" doctor
axo-fleet fleet --backend rex --rex "$REX" launch parser --session myproject --effort medium
axo-fleet fleet --backend rex --rex "$REX" send --session myproject --block BLOCK --message 'Continue.'
```

## Watch, Event Bridge & Orchestrator Wakes

Initialize the durable SQLite inbox once per repository:

```sh
axo-fleet watch path
axo-fleet watch init --self orchestrator
```

State lives in `~/Library/Application Support/axo-fleet/<sha256>` on macOS,
`$XDG_STATE_HOME/axo-fleet/<sha256>` on Linux, or an explicit `--state DIR` (an existing
`.axo-fleet/watch.db` in the repo root is also detected automatically).

### Waking an Axo Project coordinator

```sh
axo-fleet watch run --compact --notify-axo <coordinator-session-id>
```

Delivers each `wake` (and non-empty `reconcile`) directly to the coordinator via
`axo session prompt --delivery followUp --message-file -`, while still printing the
JSON wake line to stdout.

### Waking Claude Projects (Ops & escalation)

Keep lane dispatch in one place (the Axo Project coordinator via `agents_supervise`),
and ingest only explicit escalations, Ops queue items, or external blockers into `watch`.
Arm one backgrounded one-shot wake (`axo-fleet watch run --compact --once`), and add
[`examples/claude-stop-guard.sh`](examples/claude-stop-guard.sh) as a Claude Code `Stop`
hook so the Ops thread never ends a turn with unhandled events or a stopped listener:

```json
{"hooks": {"Stop": [{"hooks": [{"type": "command",
  "command": "FLEET_ORCHESTRATOR_SESSION=<session-id> FLEET_STATE=<state-dir> /path/to/examples/claude-stop-guard.sh"}]}]}}
```

Point orchestrators at [`skills/fleet-delivery/SKILL.md`](skills/fleet-delivery/SKILL.md).

## Handoff Verification, Delivery Policy & Build Guard

### Check a pushed branch or local bundle

```sh
axo-fleet check-handoff --branch-prefix fleet/ < handoff.json
axo-fleet check-bundle < bundle-handoff.json
```

`check-handoff` rejects `main`, checks `git ls-remote origin`, fetches into a private
temporary ref (`refs/axo-fleet/<uuid>`), verifies the commit didn't move mid-fetch, and
deletes the temporary ref. `check-bundle` verifies SHA-256 and sole direct parent in an
isolated bare repository.

### Delivery recommendation

```sh
axo-fleet delivery parser .axo-fleet/policy.json .axo-fleet/status.json \
  --handoff handoff.json --event axo:parser:agent:1797827000
```

Returns pure JSON recommendations (`request-review`, `operator-decision`, or `hold`)
after verifying clean lane / verified handoff, required checks on the exact head,
independent reviewer routing, and slot/budget/reserve limits.

### Guarded builds on macOS

```sh
axo-fleet guard-rules --write-root ../fleet-parser --slots 2 --seconds 1200
```

Generates a pinned Seatbelt build-guard prefix rule with bounded slots, RSS, swap growth,
and free-disk floor.

## Read-only status server

[`server/`](server/README.md) is an optional MCP server on Cloudflare Workers. Your machine sends it
snapshots with `axo-fleet publish`, and remote agents read them with two tools, `fleet_status` and
`fleet_job`. It has no path back to your machine. Its npm packages are separate from the Python tool,
which stays dependency-free.

## Architecture Notes

See [`docs/RFD0001-axo-native-fleet.md`](docs/RFD0001-axo-native-fleet.md) for the full
migration contract, invariants, and design rationale.

MIT © 2026 Josh Vera
