# codex-fleet

Run coding agents in separate Git worktrees. Track unfinished work across
restarts and check that CI and independent review cover the current commit.

We recommend **Claude Projects** for coordinating lanes, or a dedicated
**Codex delivery thread** with terminal access. Keep the goal, assignments
and review rules in one conversation. Run the CLI locally. You control
terminal access, pushes and merges.

Already coordinating several lanes? The [compact delivery loop](#compact-delivery-loop)
shows how to keep prompts short and check a handoff before review.

New here? Paste the [quick start prompt](#quick-start-ask-claude) into Claude, or
read [Getting started](#getting-started). The sections after
it are reference.

## Getting started

Fleet has three parts. A **lane** is one Codex session working in its own
worktree on its own branch. The **orchestrator** (a Claude Project thread, or
you) assigns work, reviews the pushed commit, opens the PR and merges.
**Watch** is a local inbox that tells the orchestrator when a lane finished a
turn, so nobody polls terminals.

### Quick start: ask Claude

The fastest way in is to let Claude do the setup. Open a thread in your
Claude Project (or a Claude Code session) that can reach the machine that
will run the lanes, and paste this prompt, filling in the brackets:

```text
Set up codex-fleet (https://github.com/joshvera/codex-fleet) for [PROJECT REPO]
on this machine and orchestrate it for me.

1. Clone codex-fleet next to my project. Check Python 3.11+, Git 2.40+, Twig,
   the Codex CLI and Rex 1.0.2-preview.2+; tell me what is missing and how to
   install it. Run its offline demo and tests.
2. Read its README, "Getting started" and "Layer project rules on top of Fleet".
   Create the private overlay .codex-fleet/ in my project, excluded through
   .git/info/exclude, with a policy.json, a queue.json, a NOTES.md log and a
   CLAUDE.md describing how you will orchestrate. Ask me for anything you
   cannot infer from my repo's AGENTS.md or CLAUDE.md.
3. Find Rex with `fleet doctor`. Show me every fleet command with --preview
   before running it for real.
4. Start one lane named [LANE] for this task: [TASK]. Write its brief to
   .codex-fleet/briefs/[LANE].md, launch it, and send it the brief. Ask it to
   push only fleet/[LANE] and finish each turn with a HANDOFF line.
5. When it hands off, verify the branch with check-handoff, review the exact
   commit, and open a PR. Do not merge without my go-ahead.
```

Claude follows the steps below. Read them to check its work or to do it by
hand.

### 1. Install

On the machine that will run the lanes (a Mac in the examples):

1. Install Python 3.11+, Git 2.40+, [Twig](https://twig.leostera.dev/),
   the Codex CLI and Rex 1.0.2-preview.2 or later.
2. Clone this repository next to your project, for example
   `~/github/codex-fleet`. It has no dependencies to install.
3. Make a shell function so every command below reads the same:

   ```sh
   codex-fleet() { PYTHONPATH="$HOME/github/codex-fleet" python3 -P -m codex_fleet "$@"; }
   ```

4. Run the offline checks in [Try it offline](#try-it-offline). The demo
   needs neither Rex nor Codex.

Run every later command from the root of the project the lanes work on,
not from this checkout. Fleet keys its worktrees and inbox on that directory.

### 2. Run a lane in Rex

Rex hosts each lane's Codex in a terminal block you can watch, type into and
resume. The macOS app does not put `rex` on PATH, so name it once:

```sh
REX="/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
codex-fleet fleet --rex "$REX" doctor
```

`doctor` prints the supported commands, or fails if this Rex lacks `send
--submit`. Then create a lane,
start it and give it work. Each step has `--preview`, which prints the exact
command without running it. Use it the first time.

```sh
codex-fleet fleet create parser --network              # sibling worktree on fleet/parser, Codex profile that can push
codex-fleet fleet --rex "$REX" launch parser --session myproject --effort medium
codex-fleet fleet --rex "$REX" list --session myproject  # find the lane's block ID
codex-fleet fleet --rex "$REX" send --session myproject --block BLOCK \
  --message 'Read briefs/parser.md in the main checkout and start. Push only fleet/parser.'
codex-fleet fleet --rex "$REX" capture --session myproject --block BLOCK
```

Keep the brief in a file and send a one-line pointer to it, because `send`
types into a terminal (see the warning under [Fleet](#fleet)). Leave out
`--network` if the lane should not push; you then collect its work as a
[bundle](#check-a-local-handoff). When a lane's window closes, `fleet --rex "$REX"
restart parser --session myproject` reopens it in the same worktree and resumes the
same Codex session.

A lane is done with a turn when it prints a handoff line:

```
HANDOFF {"status":"review","branch":"fleet/parser","head":"<full commit ID>"}
```

Ask for that line in every brief.

### 3. Orchestrate from Claude Projects

A Claude Project gives you one conversation for the goal and one thread per
lane, plus memory that outlives both. A practical setup:

1. **Add the project's repository to the Claude Project** and connect the Mac
   that runs the lanes, so a thread can run `codex-fleet` there (folder access
   for reading briefs and notes, Remote Control for running commands).
2. **Allow the fleet commands once.** In Claude Code's auto mode a thread can
   be blocked from starting terminal processes without a prompt. Add allow
   entries in `~/.claude/settings.json` for the exact commands the
   orchestrator runs, such as `codex-fleet fleet launch`, `send`, `capture`
   and `restart`.
3. **Start Watch** in a terminal on the Mac, as in [Watch](#watch) and
   [Compact delivery loop](#compact-delivery-loop):

   ```sh
   codex-fleet watch init --self orchestrator
   codex-fleet watch run --compact
   ```

   Have each lane's turn-complete hook ingest an `agent` event with the lane
   name and its head commit. A wake line such as
   `{"prompt":"$fleet-delivery delta","ids":[...]}` is the cue for the
   orchestrator to act. Point the orchestrator at
   [skills/fleet-delivery/SKILL.md](skills/fleet-delivery/SKILL.md).
4. **One thread per lane.** The project chat decides what to work on and opens
   a thread with the brief. That thread launches the lane, and on each wake it:
   - checks the pushed branch with `codex-fleet check-handoff < handoff.json`;
   - routes review with `codex-fleet delivery NAME policy.json status.json --handoff handoff.json`
     (a second, read-only lane or another thread is the independent reviewer);
   - reviews the exact commit, opens the PR, and merges when the required
     checks pass on that commit;
   - acknowledges the handled IDs with `codex-fleet watch ack ID ...`.
5. **Keep decisions in the project.** When you decide something for every lane
   (a merge rule, a cost limit), say it in the project chat and have it saved
   to project memory or the project instructions. Threads read those; lanes
   read the briefs and files in the next section.

Without Claude Projects, a single Codex thread with terminal access can play
the orchestrator role with the same commands.

## Layer project rules on top of Fleet

Keep this repository generic. Rules for a particular project go in layers
around it, each with one job. From most general to most specific:

| Layer | Where | Holds | Read by |
| --- | --- | --- | --- |
| Fleet | this checkout, pinned to a commit | worktrees, sandbox profiles, Watch, handoff and delivery checks | the orchestrator |
| Repository rules | `AGENTS.md` and `CLAUDE.md`, committed in the project | how anyone contributes: builds, tests, review, issue format | lanes and threads |
| Private overlay | `.codex-fleet/` in the project root, excluded from Git | how this fleet runs: briefs, queue, policy, log, local notes | the orchestrator and lanes |
| Project decisions | Claude Project instructions and memory | standing choices by the operator: goals, approvals, limits | threads |

The private overlay is where per-project orchestration lives. A layout that
works:

```text
project/
  AGENTS.md              committed contributor rules
  AGENTS.local.md        uncommitted notes lanes also read (AGENTS.md can say so)
  .codex-fleet/          listed in .git/info/exclude
    CLAUDE.md            orchestrator mode: how a thread wakes, triages and reports
    SKILL.md             delivery policy layered on skills/fleet-delivery
    policy.json          reviewer routes, slots, budget, required checks (see Delivery)
    queue.json           lanes, their reviewers and ordered tasks (see watch brief --queue)
    briefs/NAME.md       one brief per lane: scope, base commit, evidence to produce
    NOTES.md             dated one-line log of launches, handoffs, merges
```

Some rules for keeping the layers straight:

- **Write a rule once, in the narrowest layer that covers everyone who needs
  it.** A build command every contributor uses belongs in `AGENTS.md`. A
  reviewer route only this fleet uses belongs in `queue.json`. Who may merge
  belongs in the project instructions.
- **A more specific layer may narrow a general one, never loosen it.** A
  brief can forbid network; it cannot grant a push the profile or the
  remote's branch protection forbids. Enforce branch limits on the remote.
- **Pin Fleet.** Record the Fleet commit the overlay was written against, and
  re-test the overlay before moving the pin.
- **Keep private things private.** Briefs, logs and bundle paths often name
  unpublished work. Keep them in the excluded overlay, and keep the
  committed rules free of them.
- **Decide in the project, record in the overlay.** When the operator changes
  a rule in the Claude Project, the orchestrator updates the overlay file it
  affects and logs the change in `NOTES.md`, so lanes see it on their next
  turn.

## Try it offline

Use Python 3.11+ with SQLite, POSIX file locking and Git 2.40+. Install
[Twig](https://twig.leostera.dev/) before running the demo or tests. Fleet
uses `git twig new` (tested with 0.9.0). Check it with `git twig new -h`.
The Python code uses only the standard library.

```sh
python3 -m codex_fleet --help
python3 examples/demo.py
python3 -m unittest discover -s tests -v
```

[The demo](examples/demo.py) uses a disposable repo and simulated inputs.
After about 15 seconds, expect a wake, a review request and an operator
decision. It needs neither Rex nor Codex.

Use `python3 -m codex_fleet` in place of `codex-fleet` from this checkout.
For another trusted repo, put this checkout on `PYTHONPATH` and run
`python3 -P -m codex_fleet` from that repo. Worktrees share Git objects
and config. Sandbox untrusted code separately.

## Lane autonomy

Lanes commit in their worktrees, compile and test there, and push only their
assigned branches. The orchestrator reviews the exact commit, opens PRs and
merges. Relaying patches through the orchestrator can roughly double token
cost because the author emits the diff and the coordinator reads and
reproduces it. Pass a branch and full commit ID instead. Never force-push
or push the default branch. Enforce branch restrictions on the remote.

## Fleet

```sh
codex-fleet fleet create engine --preview
codex-fleet fleet create engine
codex-fleet fleet launch engine --session demo --preview
```

In `project`, this creates a sibling `project.fleet-engine` on `fleet/engine`
at the local commit, excluding uncommitted edits. Use up to 48 lowercase
letters, digits, hyphens or underscores, starting with a letter. Fleet leaves
cleanup to you. If Twig fails, check `git worktree list` and the destination
before retrying.

`fleet create` also writes a Codex permission profile for the lane,
`$CODEX_HOME/fleet-<name>-<hash>.config.toml` (`~/.codex` by default), and
`fleet launch` starts Codex with `-p` on it. Plain workspace-write protects workspace Git
metadata. Fleet extends `:read-only` with explicit writes to this worktree,
the shared Git common directory, the lane Git directory and temp directories.
This lets a lane commit in place. Only use trusted lanes, since Git metadata
is shared. Delete the profile with the worktree.

Network is off by default. Use `fleet create engine --network` to enable
pushes at creation, or preview and replace an existing profile below.
The operator supplies Git access separately.

```sh
codex-fleet fleet profile engine --network
codex-fleet fleet profile engine --network --write
codex-fleet fleet launch engine --read-only --session demo --preview
codex-fleet fleet restart engine --session demo --write --preview
```

Close the old lane before restarting. Fleet opens a new Rex window in the
same worktree. It finds the most recently modified matching rollout under
`$CODEX_HOME/sessions` or takes `--rollout PATH`. By default it resumes
with the stored sandbox. **Codex resume keeps a read-only sandbox even with
a writable profile.** For a read-only session, `restart --write` starts a
fresh Codex with the lane profile and a continuation prompt pointing to
the JSONL and last report line. It leaves edits intact. Fleet ignores a
truncated final record but stops on malformed completed records. Unknown or
unrestricted sessions require an explicit launch.

`fleet create --full-access` writes a profile that turns the sandbox off for
that lane instead (`default_permissions = ":danger-full-access"`), and
`fleet launch` then also passes `-s danger-full-access`, because Codex ignored
a profile's permissions when resuming a lane. Use it only for work Seatbelt
cannot host: Chrome, for example, can neither start its own sandbox nor
register its Mach ports inside it, so it crashes before rendering anything.
The lane's Codex can then write anywhere you can. To resume such a lane by
hand, pass both `-p <profile>` and `-s danger-full-access` (Codex refuses `-s`
together with `--approve-for-me`).

Use `--model` and `--effort` together or separately to override Codex defaults
for one launch without editing your config. Model names start with a lowercase
letter or digit and can include dots, underscores and hyphens (128 characters
maximum). Fleet limits effort to `low`, `medium` or `high` to control costs
across lanes. Preview high effort with

```sh
codex-fleet fleet launch engine --session demo --model example-model --effort high --preview
```

Only `fleet launch`, `restart`, `list`, `capture`, `send`, `btw` and `doctor` call Rex.
`fleet create`, Watch, `check-bundle` and `delivery` run without it. For `fleet send`,
use a Rex CLI whose `send` has `--submit`, which 1.0.1 lacks
(tested with 1.0.2-preview.2). `fleet launch` also starts `codex` from PATH,
so it needs the Codex CLI. The macOS app does not put `rex` on PATH. Pass
its path with `--rex`, for example
`--rex "/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"`.
Probe its help first. These examples keep the terminal operations in
preview mode.

```sh
codex-fleet fleet --rex rex doctor
codex-fleet fleet list --session demo --preview
codex-fleet fleet capture --session demo --block block:example --preview
codex-fleet fleet send --session demo --block block:example --message 'Review the current change' --preview
```

For live use, remove `--preview` after checking the target. Handle trust
prompts yourself. Fleet passes PATH and fixed
process settings, plus HOME for Rex socket discovery. It omits credentials,
REX_SERVER and ambient selectors. Help probes only check available flags.

**A shell could execute your message.** Confirm the block is an idle agent.
Send only trusted single-line text. Keep secrets, events and captured output
out of arguments. Process listings and returned output may expose them.

### Quick questions and progress checks

Use `fleet btw NAME TEXT` for progress checks and quick questions. Reserve
`fleet send` for instructions. Never use `send` to ask a busy lane a question.

```sh
codex-fleet fleet btw parser 'Which checks are still running?' --session myproject
```

Use a trusted, single-line question. The command finds the unique Rex window
named after the lane and uses its focused block. Omit `--session` to use
the current Rex session. Keep the tab on Codex and leave the keyboard alone
until the command finishes. It uses Rex `send` and `send-key` separately.

Codex `/btw` opens a side chat while the main turn continues. Fleet refuses
idle lanes, existing side chats and unfamiliar prompts. It requires a live
Working indicator before sending. After capturing the reply, Fleet rechecks
the side footer before Ctrl+C. It only confirms a new Archive dialog
showing exactly two choices with Cancel visibly selected. Once the main
prompt returns, Fleet prints JSON with `lane` and `reply`.
The timeout covers the whole exchange (default 60 seconds, `--timeout` 1–300).
If the terminal changes or times out, inspect it before retrying. A side
chat may still be open. Use the same state directory for concurrent callers.

### Guarded builds on macOS

A sandboxed lane may lack process and memory-pressure readings. From a
trusted installation outside **all** lane-writable paths (including temp),
generate a [Codex rule](https://developers.openai.com/codex/rules/) for
the standalone guard. Give it existing build directories.

```sh
codex-fleet guard-rules --write-root ../project.fleet-engine --slots 2 --seconds 1200
```

Inspect the line before adding it to `$CODEX_HOME/rules/default.rules`.
The command only prints it. Run the exact argument list in `pattern`
through the final `--`, followed by the build command and its arguments.
The rule pins isolated Python, the script, the roots and the limits.
Only the guard runs outside the lane sandbox. Seatbelt denies network and
restricts child writes to the specified roots (repeat `--write-root` as
needed), `/dev/null` and `/dev/tty*`. Other platforms refuse both rule
generation and execution.

Use consistent slot counts across lanes. The guard checks pressure and disk
before admitting work, samples process-tree RSS, swap growth and disk while
running, and stops the process group on failure or timeout. Defaults are
8192 MiB RSS, 256 MiB swap growth and a 4096 MiB disk floor. These are
sampled limits for cooperative builds. Avoid daemonizing commands or
untrusted code. The guard permits reads and cannot contain detached jobs.

## Watch

Start from the project root each time. Initialize once and run the foreground
listener. `watch path` prints the selected state directory without creating it.

```sh
codex-fleet watch path
codex-fleet watch init --self operator
codex-fleet watch run
```

### Where state lives

The SQLite inbox and listener lock share a private directory keyed by a
SHA-256 hash of the absolute, resolved launch directory. Separate checkouts
have separate inboxes. Moving a checkout changes that key.

* On Linux, Fleet uses `$XDG_STATE_HOME/codex-fleet/<key>`. An empty, unset
  or relative value falls back to `~/.local/state/codex-fleet/<key>`.
* On macOS, Fleet uses `~/Library/Application Support/codex-fleet/<key>`.
* An existing `.codex-fleet/watch.db` in the launch directory keeps working
  in place. If both inboxes exist, choose one explicitly. Fleet never combines
  their histories.

Use the global option `codex-fleet --state DIR watch path` to select a directory
explicitly. Give the same option to every producer, listener and delivery
command. Before moving state, stop all writers and the listener, record the
old path and pending IDs, and move the whole directory to an unused location.
Verify pending IDs with the new path before restarting. Never copy a running
database or mix old and new producers using different defaults.

The examples below use a separate `.codex-fleet/` directory for local inputs.
Create it if needed and exclude it from version control.

In a second terminal, pipe one JSON object per invocation from a local producer.
For example, save this object as `.codex-fleet/event.json`, replacing the example
head with the actual lane commit.

```json
{"id":"agent:engine:turn7","actor":"dev","kind":"agent","lane":"engine","head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
```

```sh
codex-fleet watch ingest < .codex-fleet/event.json
codex-fleet watch pending
```

If several threads share a hook, pin the expected thread in the hook's
configuration. Here the hook receives a notification with a thread ID and
a five-field event on stdin.

```sh
codex-fleet watch ingest --expect-thread worker-7 <<'JSON'
{"thread":"worker-7","event":{"id":"agent:engine:turn8","actor":"dev","kind":"agent","lane":"engine","head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}
JSON
```

A side chat also fires the turn-complete hook. Set `--expect-thread` to the
lane's **main** thread ID. An `agent` event from another thread returns
`{"added":0,"ignored":"side-chat"}` before event ID lookup. It cannot wake
delivery, replace a main event or consume its ID. Other mismatched event
kinds still return `{"added":0,"ignored":"foreign-thread"}`. If your hook
also stores a last result, call `codex_fleet.watch.classify_turn(thread,
main_thread)` before writing it and skip `side-chat`. Update the pin when
launching a fresh main session.
Missing or invalid thread IDs fail. This filter applies only to that invocation.
Snapshots still take plain events. Use trusted producers, since IDs do not
authenticate a sender.

* Use `agent` for a completed turn, `ci` for a CI observation and `blocker`
  for an urgent interruption. These require a full commit ID. If a producer
  only knows that a turn finished, use `"kind":"signal","head":null`.
  A signal wakes the coordinator but cannot satisfy `delivery --event` or
  match a queued revision. Use a fresh ID for subsequent commit evidence.
  All five fields are mandatory. Free text and
  extra fields are rejected. Watch never calls Rex or executes event data.
* Assign a stable, globally unique event ID upstream. Keep it for retries.
  Include the turn number or run, attempt and transition so two events on
  the same lane and head remain distinct. IDs and actors are case-sensitive,
  start with an ASCII alphanumeric and allow letters, digits and `._:-`
  (128 characters total). Use canonical identities. Conflicting reuse of
  an ingested ID fails even for the configured self actor. Watch ignores
  new events from that actor.
* One listener per local inbox polls every 250 ms. A JSON `wake` line includes
  the batch due 15 seconds after the oldest unannounced pending arrival.
  Later arrivals do not extend it. A blocker flushes the batch on the next
  poll. Delivery is at least once across restarts. A wake never handles an ID.
* When you have handled an item, even mid-turn before its wake, run
  `codex-fleet watch ack agent:engine:turn7`. Multiple exact IDs can be
  acknowledged atomically. Repeated acknowledgements are safe. Check pending
  before acting on an in-flight wake. Handled IDs stay in SQLite for deduplication.
* Ctrl-C, SIGTERM or `watch run --until EPOCH_SECONDS` stop the listener.
  `--once` waits for the first wake. Restarting replays unhandled work using
  original arrival times. A cutoff does not discard later events.
* On startup and every 30 minutes of monotonic time, independent of wakes, a
  `reconcile` line lists the complete pending ID set. For recovery of missed
  inputs run `codex-fleet watch run --snapshot .codex-fleet/events.json`.
  This rereads a local JSON array of all source events before each reconciliation.
  Replace it atomically. Missing or invalid snapshots stop the loop with an
  error. Absent entries never imply acknowledgement. Without a snapshot the
  only source is SQLite.

Python integrations can use `with inbox.transaction() as db:` to write
their own SQLite tables and call `inbox.ingest` or `inbox.ack` atomically.
Keep these transactions short. Leave commits and rollbacks to the context
manager and avoid `executescript`, which can commit an open transaction.

Designed for small local queues. Keep stdout draining and the system clock
stable. Batch timing uses wall time for restart durability. Slow I/O, suspension
or clock changes can delay notifications. There is no distributed lock, retention
job, remote polling, authentication or built-in producer.

## Compact delivery loop

Use one standing set of instructions for the coordinator. A completed turn
can then wake it with `$fleet-delivery delta` and a list of IDs. The
[delivery skill](skills/fleet-delivery/SKILL.md) is optional. Point your
coordinator at that file in this checkout or install the skill in your
agent's skills directory. The CLI prints JSON to stdout. Your own integration
decides whether to forward a prompt. Keep IDs separate from executable text.

After [initializing Watch](#watch), start **one** listener with this option
instead of the default listener.

```sh
codex-fleet watch run --compact
```

An example wake looks like this.

```json
{"type":"wake","prompt":"$fleet-delivery delta","ids":["agent:engine:turn7"]}
```

Agent completions, signals and blockers flush the batch immediately. Routine CI
observations wait up to 30 seconds from the first arrival. Send failures
or urgent CI results as `blocker`. A blocker brings the next reconciliation
within 15 minutes, while the regular 30-minute schedule stays in place.
Startup and scheduled reconciliations include the prompt
`$fleet-delivery reconcile` and all pending IDs. A restart may repeat work.
Before acting, refresh the inbox in another terminal.

```sh
codex-fleet watch brief
codex-fleet watch pending
```

The brief shows the pending count, oldest wait in seconds and events grouped
by lane, commit and kind. Use `pending` for individual actors. To attach
ordered next steps, save a local queue like this in `.codex-fleet/queue.json`.

```json
[{"lane":"engine","head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","tasks":["check-fixtures","request-review"]}]
```

Run `codex-fleet watch brief --queue .codex-fleet/queue.json`. Each lane and
head may appear once. Tasks use the same identifier syntax as event IDs.
Only exact matches appear. The operator maintains this file and decides
which tasks are authorized. Check [delivery policy](#delivery) before
assigning work. Acknowledge only handled IDs, then check again for arrivals.

### Check a pushed handoff

Save the author's JSON (optionally prefixed by `HANDOFF `) as `handoff.json`.

```json
{"status":"review","branch":"fleet/engine","head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
```

```sh
codex-fleet check-handoff < handoff.json
codex-fleet delivery engine .codex-fleet/policy.json .codex-fleet/status.json --handoff handoff.json
```

Both commands reject `main`. Add `--branch-prefix fleet/` to either command
to require that literal prefix on pushed branches. The option leaves
bundle verification unchanged.

Both commands check the full branch tip with `git ls-remote origin`, fetch
into a temporary ref and verify the fetched commit before removing the ref.
Objects stay available for review. Run from the intended trusted checkout
with a readable origin. An optional `repo` label never selects a remote.
Check the assigned branch independently. Delivery can route without a local
worktree when given a handoff. An existing lane must be clean and match
the advertised commit. A new push needs fresh checks and review.

Both commands also accept the bundle record below when no branch is given.

### Check a local handoff

For a single-commit change, ask the author for an incremental Git bundle and
a separate JSON handoff. Keep paths and evidence local. Replace these
illustrative values with the absolute path, SHA-256 digest of the bundle
and full Git commit IDs.

```json
{
  "bundle":"/path/to/change.bundle",
  "sha256":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "parent":"cccccccccccccccccccccccccccccccccccccccc",
  "head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}
```

From a trusted repository containing the parent, run
`codex-fleet check-bundle < handoff.json`. The check verifies the bytes,
one advertised head and its sole direct parent in an isolated Git object
store. It leaves the checkout and shared object database alone. Compare
the returned revisions with independent expectations before review.
A `bundle-verified` result establishes integrity against the supplied
record. It cannot establish authorship, correctness or CI success.
Use trusted local artifacts only.

## Delivery

Supply two local JSON documents. For a policy, save this as
`.codex-fleet/policy.json`.

```json
{"routes":{"engine":["peer","backup"]},"slots":2,"budget":10,"reserve":2,"required":["test"]}
```

For status, use a trusted snapshot in `.codex-fleet/status.json`. Replace all
example hashes with the actual full lowercase commit ID (40 or 64 hex digits).
Use one consistent integer unit for budget, reserve, spent and cost.

```json
{
  "head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "author":"dev","active":["backup"],"spent":3,"cost":5,
  "checks":{"test":{"head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","result":"success"}},
  "review":null
}
```

```sh
codex-fleet delivery engine .codex-fleet/policy.json .codex-fleet/status.json --event agent:engine:turn7
```

The optional event must still be pending for this lane and commit. Delivery
requires a clean local lane or verified handoff, matching status head, a nonempty
required set and exact `success` on that head for every required check.
The cleanliness check includes checked-out submodules even when Git is
configured to ignore their changes.
With no review, it recommends the first available independent reviewer in route
order. Each active reviewer occupies one slot. Include committed spend in
`spent`. A new review requires a free slot and
`spent + cost + reserve <= budget`.

After actual review, replace `null` with an object like
`{"reviewer":"peer","verdict":"READY","head":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}`.
Only a routed reviewer distinct from the author and an exact-head `READY`
can yield `operator-decision`. Capacity gates new work only. Stale or failing
evidence yields `hold`. Invalid inputs and operational errors exit nonzero.
Read the JSON action even on success. A hold is a valid recommendation.

These are point-in-time recommendations. The operator supplies and verifies
identities, review independence, required checks and CI provenance. There is
no slot reservation. Only a pushed handoff checks the remote. Refresh evidence and verify the head
again before acting. No recommendation sends a message, acknowledges an event,
pushes or merges.

MIT © 2026 Josh Vera
