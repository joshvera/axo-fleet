/** What the tools say about a snapshot. Pure, so staleness can be tested with a fixed clock. */
import type { Job, Snapshot } from "./snapshot";

/** Three missed 5-minute sends. */
export const STALE_SECONDS = 15 * 60;

const seconds = (now: number, then: string) => Math.max(0, Math.floor((now - Date.parse(then)) / 1000));

export function freshness(s: Snapshot, now: number) {
  const age = seconds(now, s.taken_at);
  const stale = age > STALE_SECONDS;
  const notes = [...s.problems];
  if (stale) {
    notes.unshift(`Last heard from at ${s.taken_at}. Everything here may be out of date; do not treat it as healthy.`);
  }
  // "current" only says that the data is recent and complete, never that the fleet is well.
  const data = stale ? "stale" : s.problems.length > 0 ? "incomplete" : "current";
  return { fleet: s.fleet, data, snapshot_at: s.taken_at, age_seconds: age, notes };
}

export function status(s: Snapshot, now: number) {
  const open = (wanted: string | undefined) => s.jobs?.filter((job) => job.history.at(-1)?.status === wanted) ?? null;
  const entered = (job: Job) => ({ id: job.id, kind: job.kind, since: job.history.at(-1)!.at });
  return {
    ...freshness(s, now),
    listener: s.listener,
    untaken: open(undefined)?.map((job) => ({
      id: job.id,
      kind: job.kind,
      queued_at: job.queued_at,
      age_seconds: seconds(now, job.queued_at),
    })) ?? null,
    running: open("taken")?.map(entered) ?? null,
    parked: open("parked")?.map(entered) ?? null,
    unread_wakes: s.wakes?.map((wake) => ({ ...wake, age_seconds: seconds(now, wake.received_at) })) ?? null,
  };
}

export function jobReport(s: Snapshot, id: string, now: number) {
  const found = s.jobs?.find((job) => job.id === id);
  const outcome = found ? "found" : s.jobs === null ? "unreadable" : "not_in_snapshot";
  const report = freshness(s, now);
  if (outcome === "not_in_snapshot") {
    report.notes.push(`${id} is not in the last snapshot. A machine may leave out older finished jobs, so this does not mean that the job never existed.`);
  }
  return { ...report, outcome, job: found ?? null };
}
