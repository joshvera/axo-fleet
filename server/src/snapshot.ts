/** Snapshot format, version 1. axo_fleet/publish.py checks the same rules; both run fixtures/snapshots.json. */
import { z } from "zod";

export const MAX_BYTES = 512 * 1024;

const time = z.string().regex(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/).refine((value) => !Number.isNaN(Date.parse(value)));
const name = z.string().regex(/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/);
export const fleetName = z.string().regex(/^[a-z][a-z0-9_-]{0,47}$/);
export const jobId = name;

const entry = z.strictObject({
  at: time,
  status: z.enum(["taken", "parked", "done", "failed", "cancelled"]),
  summary: z.string().max(1000),
});

const job = z.strictObject({ id: name, kind: name, queued_at: time, history: z.array(entry).max(100) });

const wake = z.strictObject({ id: name, source: name, kind: name, received_at: time });

export const snapshot = z
  .strictObject({
    version: z.literal(1),
    fleet: fleetName,
    taken_at: time,
    listener: z.enum(["running", "stopped", "unknown"]),
    // null means the reader could not read this part. An empty list means it read it and found nothing.
    jobs: z.array(job).max(1000).nullable(),
    wakes: z.array(wake).max(1000).nullable(),
    problems: z.array(z.string().min(1).max(300)).max(20),
  })
  .refine((s) => (s.jobs !== null && s.wakes !== null && s.listener !== "unknown") || s.problems.length > 0, {
    message: "a missing part needs a problem that explains it",
  })
  .refine((s) => new Set(s.jobs?.map((j) => j.id)).size === (s.jobs?.length ?? 0), { message: "duplicate job ID" });

export type Snapshot = z.infer<typeof snapshot>;
export type Job = z.infer<typeof job>;
