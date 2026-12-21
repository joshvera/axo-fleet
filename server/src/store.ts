import { snapshot, type Snapshot } from "./snapshot";

/** Returns false when a newer snapshot is already stored, so a delayed send cannot turn back the clock. */
export async function save(db: D1Database, value: Snapshot): Promise<boolean> {
  const result = await db
    .prepare(
      `INSERT INTO snapshots (fleet, taken_at, body) VALUES (?1, ?2, ?3)
       ON CONFLICT (fleet) DO UPDATE SET taken_at = excluded.taken_at, body = excluded.body
       WHERE excluded.taken_at >= snapshots.taken_at`,
    )
    .bind(value.fleet, value.taken_at, JSON.stringify(value))
    .run();
  return result.meta.changes > 0;
}

export async function load(db: D1Database, fleet: string): Promise<Snapshot | null> {
  const body = await db.prepare("SELECT body FROM snapshots WHERE fleet = ?1").bind(fleet).first<string>("body");
  return body === null ? null : snapshot.parse(JSON.parse(body));
}
