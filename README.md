# codex-fleet

Run coding agents in separate Git worktrees. Track unfinished work across
restarts and check that CI and independent review cover the current commit.

We recommend **Claude Projects** for coordinating lanes, or a dedicated
**Codex delivery thread** with terminal access. Keep the goal, assignments
and review rules in one conversation. Run the CLI locally. You control
terminal access, pushes and merges.

Already coordinating several lanes? The [compact delivery loop](#compact-delivery-loop)
shows how to keep prompts short and check a handoff before review.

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
`fleet launch` starts Codex with `-p` on it. A Twig worktree keeps its Git
directory under the main checkout, and Codex keeps that directory read-only
unless a profile names its exact path, so without it `git add` or a command
that snapshots Git fails inside the lane's sandbox. The profile extends
`:workspace` and adds write access to the repository's Git directory and the
lane's own. Only that lane's Codex loads it. Fleet records it in the `create`
output, and you delete it with the worktree.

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
across lanes. Preview Astra at high effort with

```sh
codex-fleet fleet launch engine --session demo --model gpt-6.3-astra --effort high --preview
```

Only `fleet launch`, `list`, `capture`, `send` and `doctor` call Rex.
`fleet create`, Watch, `check-bundle` and `delivery` run without it. The Rex
commands need a Rex CLI whose `send` has `--submit`, which 1.0.1 lacks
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

Other thread IDs return `{"added":0,"ignored":"foreign-thread"}` before event ID lookup.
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
requires a clean lane on its expected branch, matching status head, a nonempty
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
no slot reservation or remote head check. Refresh evidence and verify the head
again before acting. No recommendation sends a message, acknowledges an event,
pushes or merges.

MIT © 2026 Josh Vera
