# Fleet status server

A read-only MCP server that answers from the last snapshot your machine sent. It cannot reach the
machine, start work or change anything.

- `fleet_status(fleet)`: untaken, running and parked jobs, unread wakes, and the wake listener.
- `fleet_job(fleet, job)`: one job's status history and result summaries. A machine may send only open and recent jobs,
  so an older one answers `not_in_snapshot`, which doesn't mean that it never existed.

Every answer has a `data` field:

| Value | Meaning |
| --- | --- |
| `current` | Recent and complete. It does not mean that the fleet is healthy. |
| `incomplete` | The machine could not read some part. That part is `null`, and `notes` says why. |
| `stale` | Nothing has arrived for 15 minutes. |

## Snapshots

A reader that you write prints one JSON document, and `axo-fleet publish` checks and sends it.
[`fixtures/snapshots.json`](fixtures/snapshots.json) has a full example and the cases that both sides
must accept or refuse.

```sh
my-reader | axo-fleet publish --check
my-reader | axo-fleet publish --url https://fleet.example.com/snapshot --credentials ~/.config/axo-fleet/writer.json
```

Leave out anything you would not store on Cloudflare. Report a part you cannot read as `null` with an
entry in `problems`, never as an empty list. Send on every change and at least every 5 minutes; on macOS,
launchd's `WatchPaths` and `StartInterval` do this without a process of your own.

## Sign-in

[Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/access-controls/) signs in callers,
and the Worker checks Access's signed assertion again. It needs two self-hosted applications on the same
hostname:

| Application path | Policy | Notes |
| --- | --- | --- |
| hostname, no path | Allow, your email only | Turn on [managed OAuth](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/) and allow the redirect URI `https://claude.ai/api/mcp/auth_callback` |
| `/snapshot` | Service Auth, one service token | Used only by the sender |

The sender's credentials file holds that token as `{"client_id": "…", "client_secret": "…"}` with mode 600.
The token can only replace snapshots. It cannot read them.

## Deploy

```sh
npm ci
npm test && npm run check
npx wrangler d1 create fleet-status
cp wrangler.jsonc wrangler.local.jsonc   # ignored by Git; fill in your hostname, database and Access values
npx wrangler d1 migrations apply fleet-status --remote --config wrangler.local.jsonc
npx wrangler deploy --config wrangler.local.jsonc
```
