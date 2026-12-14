# codex-fleet

Run coding agents in separate Git worktrees. Track unfinished work across
restarts and check that CI and independent review cover the current commit.

We recommend **Claude Projects** for coordinating lanes, or a dedicated
**Codex delivery thread** with terminal access. Keep the goal, assignments
and review rules in one conversation. Run the CLI locally. You control
terminal access, pushes and merges.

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

Rex is optional. With a trusted executable installed, probe its help first.
These examples keep the terminal operations in preview mode.

```sh
codex-fleet fleet --rex rex doctor
codex-fleet fleet list --session demo --preview
codex-fleet fleet capture --session demo --block block:example --preview
codex-fleet fleet send --session demo --block block:example --message 'Review the current change' --preview
```

For live use, remove `--preview` after checking the target. Rex needs
`send --submit`. Handle trust prompts yourself. Fleet passes PATH and fixed
process settings, plus HOME for Rex socket discovery. It omits credentials,
REX_SERVER and ambient selectors. Help probes only check available flags.

**A shell could execute your message.** Confirm the block is an idle agent.
Send only trusted single-line text. Keep secrets, events and captured output
out of arguments. Process listings and returned output may expose them.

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
