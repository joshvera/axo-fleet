# codex-fleet

Run coding agents in separate Git worktrees and keep track of which changes
are ready for a human decision.

## Why use a fleet?

One agent finishes a fix while another is waiting for CI. A reviewer approves
the fix, then the author pushes one more commit. Which work can move forward,
and which commit did the reviewer actually see?

Give one conversation the job of coordinating the work. **We recommend
Claude Projects** for this role. Keep the goal, lane assignments, and review
rules together in a project so you can pick up the work across conversations.
A dedicated **Codex delivery thread** can run the same loop from a checkout
with terminal access.

For example, the orchestrator can assign the fix to one lane, ask a different
agent to review it, and check the result against the current commit. If the
author pushes again, the old review no longer counts. [Fleet](#fleet) creates
the worktrees, [Watch](#watch) keeps unfinished events across restarts, and
[Delivery](#delivery) checks the evidence you supply for that commit.

The CLI runs locally. Run it yourself or give the orchestrator access through
a terminal you control. There is no built-in connection to Claude Projects or
Codex conversations. You decide what to push or merge.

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

[The demo](examples/demo.py) creates a disposable repository, branches a lane,
previews a launch and ingests synthetic agent and CI events. Allow 15 seconds
for the real listener. You should see one wake, `request-review`, then
`operator-decision` after a simulated independent review, and an empty inbox
after acknowledgement. It never runs Rex or Codex.

Below, `codex-fleet` is the packaged console command. Substitute
`python3 -m codex_fleet` in this checkout. To use a separate project without
installing, put this checkout on PYTHONPATH and run `python3 -P -m codex_fleet`
from the target repository root. Only use trusted repositories, local state
directories, executables and search paths. Git worktrees share the object
database and configuration. They isolate checkouts. Run untrusted code in a separate sandbox.

## Fleet

```sh
codex-fleet fleet create engine --preview
codex-fleet fleet create engine
codex-fleet fleet launch engine --session demo --preview
```

Twig creates ordinary linked Git worktrees. It shares file data through
copy-on-write where supported and can delegate to Git elsewhere. If Twig
fails, Fleet stops. Inspect `git worktree list` and the destination before
retrying because creation may have partially succeeded.

Creation starts at the current local commit, excluding uncommitted edits. In
a repository named `project`, the result is a sibling `project.fleet-engine`
on a new `fleet/engine` branch. Names start with a lowercase letter and use up
to 48 lowercase letters, digits, hyphens or underscores. Existing destinations
and branches are never overwritten. Git makes the final branch availability
check during creation. Fleet leaves cleanup to the operator.

Rex is optional. With a trusted executable installed, probe its help first.
These examples keep the terminal operations in preview mode.

```sh
codex-fleet fleet --rex rex doctor
codex-fleet fleet list --session demo --preview
codex-fleet fleet capture --session demo --block block:example --preview
codex-fleet fleet send --session demo --block block:example --message 'Review the current change' --preview
```

Remove `--preview` only for an intended live operation. Set `--rex` before the
action to select a different executable. Launch uses `window new` with
`--shell none` and direct `codex` argv in the checked lane. Handle any trust
prompts yourself. List uses `block ls`. Each live action checks its own help
flags. Send requires `send --submit` and fails if unavailable. There is no
keystroke fallback. Help checks cannot verify server behavior.

**Send submits text to a terminal.** Verify the block is the intended agent
and is waiting for input. A shell could execute the message. Supply only
trusted, single-line operator text. Never paste event payloads, captured output
or secrets into send. Arguments can be visible in process listings. Live output
is returned as a JSON string under `output` and may be sensitive.

Fleet passes `PATH` and fixed process settings to Git and Rex. Only Rex
commands and their help probes also receive `HOME` when set, so Rex can
locate the user's local server socket. If socket discovery fails, check
that the invoking process has the intended `HOME`. Fleet does not forward
`REX_SERVER`, session or block selectors, or credential variables. A running
Rex server controls its own environment.

## Watch

From the same directory each time, initialize once and start the foreground
listener. Use a consistent global `--state DIR` before `watch` or `delivery`
to move state outside a project. Ignore the default `.codex-fleet/` in any
other repository that uses it.

```sh
codex-fleet watch init --self operator
codex-fleet watch run
```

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

* Use `agent` for a completed turn, `ci` for a CI observation and `blocker`
  for an urgent interruption. All five fields are mandatory. Free text and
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
