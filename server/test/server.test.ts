import { applyD1Migrations, env as testEnv } from "cloudflare:test";
import { createLocalJWKSet, exportJWK, generateKeyPair, SignJWT, type JWTPayload } from "jose";
import { beforeAll, beforeEach, describe, expect, it } from "vitest";
import fixtures from "../fixtures/snapshots.json";
import { createApp, type Env } from "../src/app";
import deployed from "../src/index";
import { MAX_BYTES } from "../src/snapshot";

const env = testEnv as unknown as Env & { TEST_MIGRATIONS: Parameters<typeof applyD1Migrations>[1] };
const origin = "https://fleet.example.com";
const taken = Date.parse(fixtures.base.taken_at);
const minutes = (n: number) => n * 60_000;

let now = taken;
let keys: CryptoKeyPair;
let strangerKeys: CryptoKeyPair;
let app: ReturnType<typeof createApp>;

beforeAll(async () => {
  keys = (await generateKeyPair("RS256")) as CryptoKeyPair;
  strangerKeys = (await generateKeyPair("RS256")) as CryptoKeyPair;
  const jwks = createLocalJWKSet({ keys: [{ ...(await exportJWK(keys.publicKey)), alg: "RS256" }] });
  app = createApp(() => jwks, () => now);
  await applyD1Migrations(env.DB, env.TEST_MIGRATIONS);
});

beforeEach(async () => {
  now = taken;
  await env.DB.exec("DELETE FROM snapshots");
});

interface Identity { claims: JWTPayload; audience: string; issuer?: string; expired?: boolean; key?: CryptoKey }
const reader: Identity = { claims: { email: "reader@example.com" }, audience: "reader-application-audience" };
const writer: Identity = { claims: { common_name: "writer.access", sub: "" }, audience: "writer-application-audience" };

async function headers(who: Identity | null): Promise<Record<string, string>> {
  if (!who) return {};
  const jwt = await new SignJWT(who.claims)
    .setProtectedHeader({ alg: "RS256" })
    .setAudience(who.audience)
    .setIssuer(who.issuer ?? env.TEAM_DOMAIN)
    .setExpirationTime(Math.floor(Date.now() / 1000) + (who.expired ? -3600 : 3600))
    .sign(who.key ?? keys.privateKey);
  return { "cf-access-jwt-assertion": jwt };
}

async function put(value: unknown, who: Identity | null = writer) {
  const body = typeof value === "string" ? value : JSON.stringify(value);
  return app.fetch(new Request(`${origin}/snapshot`, { method: "PUT", body, headers: await headers(who) }), env);
}

async function rpc(method: string, params: object, who: Identity | null = reader, extra: Partial<Env> = {}) {
  return app.fetch(
    new Request(`${origin}/mcp`, {
      method: "POST",
      headers: { ...(await headers(who)), "content-type": "application/json", accept: "application/json, text/event-stream" },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
    }),
    { ...env, ...extra },
  );
}

async function result(response: Response): Promise<any> {
  expect(response.status).toBe(200);
  const text = await response.text();
  const data = text.startsWith("{") ? text : text.split("\n").find((line) => line.startsWith("data: {"))!.slice(6);
  return JSON.parse(data).result;
}

async function call(name: string, args: object) {
  const value = await result(await rpc("tools/call", { name, arguments: args }));
  return { error: value.isError === true, text: value.content[0].text as string };
}
const ask = async (name: string, args: object) => JSON.parse((await call(name, args)).text);

describe("snapshot format", () => {
  it.each(Object.entries(fixtures.valid))("accepts %s", async (_, change) => {
    expect((await put({ ...fixtures.base, ...change })).status).toBe(200);
  });
  it.each(Object.entries(fixtures.invalid))("refuses %s", async (_, change) => {
    expect((await put({ ...fixtures.base, ...change })).status).toBe(400);
  });
  it("refuses text that is not JSON, and oversized bodies", async () => {
    expect((await put("nope")).status).toBe(400);
    expect((await put(" ".repeat(MAX_BYTES + 1))).status).toBe(413);
  });
  it("keeps the newest snapshot and refuses one from the future", async () => {
    await put(fixtures.base);
    expect((await put({ ...fixtures.base, taken_at: "2026-12-21T11:59:00Z", jobs: [] })).status).toBe(409);
    expect((await put({ ...fixtures.base, taken_at: "2026-12-21T12:06:00Z", jobs: [] })).status).toBe(400);
    expect((await ask("fleet_status", { fleet: "demo" })).running).toHaveLength(1);
  });
});

describe("sign-in", () => {
  const refused: [string, Identity | null][] = [
    ["nobody", null],
    ["another person", { ...reader, claims: { email: "someone@example.com" } }],
    ["the sender's token", writer],
    ["the sender's identity in the reader application", { ...writer, audience: reader.audience }],
    ["another application", { ...reader, audience: "other" }],
    ["another team", { ...reader, issuer: "https://other.cloudflareaccess.com" }],
    ["an expired token", { ...reader, expired: true }],
  ];
  it.each(refused)("does not let %s read", async (_, who) => {
    expect((await rpc("tools/list", {}, who)).status).toBe(403);
  });
  it("does not accept a token signed with another key", async () => {
    expect((await rpc("tools/list", {}, { ...reader, key: strangerKeys.privateKey })).status).toBe(403);
  });
  it("does not let the reader write", async () => {
    expect((await put(fixtures.base, reader)).status).toBe(403);
    expect((await put(fixtures.base, { ...reader, audience: writer.audience })).status).toBe(403);
  });
  it.each(["TEAM_DOMAIN", "READER_AUDIENCE", "READER_EMAIL"] as const)("refuses everyone when %s is empty", async (name) => {
    expect((await rpc("tools/list", {}, reader, { [name]: "" })).status).toBe(403);
    expect((await rpc("tools/list", {}, { ...reader, claims: { email: "" } }, { READER_EMAIL: "" })).status).toBe(403);
  });
});

describe("deployed key lookup", () => {
  it.each(["", "not a URL"])("refuses rather than crashes when the team domain is %j", async (domain) => {
    for (const [path, who] of [["/mcp", null], ["/mcp", reader], ["/snapshot", null], ["/snapshot", writer]] as const) {
      const request = new Request(origin + path, { method: "PUT", body: "{}", headers: await headers(who) });
      expect((await deployed.fetch(request, { ...env, TEAM_DOMAIN: domain })).status).toBe(403);
    }
  });
});

describe("tools", () => {
  it("offers exactly two read-only tools", async () => {
    const { tools } = await result(await rpc("tools/list", {}));
    expect(tools.map((tool: any) => [tool.name, tool.annotations.readOnlyHint])).toEqual([
      ["fleet_status", true],
      ["fleet_job", true],
    ]);
  });
  it("completes the handshake of older clients", async () => {
    const value = await result(await rpc("initialize", {
      protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "test", version: "1" },
    }));
    expect(value.serverInfo.name).toBe("axo-fleet-status");
  });
  it("sorts jobs by what they wait for", async () => {
    await put(fixtures.base);
    now = taken + minutes(2);
    expect(await ask("fleet_status", { fleet: "demo" })).toEqual({
      fleet: "demo", data: "current", snapshot_at: fixtures.base.taken_at, age_seconds: 120, notes: [], listener: "running",
      untaken: [{ id: "JOB-4", kind: "push", queued_at: "2026-12-21T11:50:00Z", age_seconds: 720 }],
      running: [{ id: "JOB-2", kind: "build", since: "2026-12-21T11:01:00Z" }],
      parked: [{ id: "JOB-3", kind: "merge", since: "2026-12-21T11:06:00Z" }],
      unread_wakes: [{ ...fixtures.base.wakes[0], age_seconds: 240 }],
    });
  });
  it("says so when the machine has gone quiet", async () => {
    await put({ ...fixtures.base, jobs: [], wakes: [] });
    now = taken + minutes(15);
    expect((await ask("fleet_status", { fleet: "demo" })).data).toBe("current");
    now += 1000;
    const quiet = await ask("fleet_status", { fleet: "demo" });
    expect(quiet.data).toBe("stale");
    expect(quiet.notes[0]).toContain("Last heard from at 2026-12-21T12:00:00Z");
    expect((await ask("fleet_job", { fleet: "demo", job: "JOB-1" })).data).toBe("stale");
  });
  it("does not show an unreadable queue as an empty one", async () => {
    await put({ ...fixtures.base, jobs: null, problems: ["the queue could not be read"] });
    const report = await ask("fleet_status", { fleet: "demo" });
    expect([report.data, report.untaken, report.running, report.parked]).toEqual(["incomplete", null, null, null]);
    expect((await ask("fleet_job", { fleet: "demo", job: "JOB-1" })).outcome).toBe("unreadable");
  });
  it("returns one job's history", async () => {
    await put(fixtures.base);
    expect((await ask("fleet_job", { fleet: "demo", job: "JOB-1" })).job).toEqual(fixtures.base.jobs[0]);
    const missing = await ask("fleet_job", { fleet: "demo", job: "JOB-9" });
    expect(missing).toMatchObject({ outcome: "not_in_snapshot", data: "current", job: null });
    expect(missing.notes).toEqual([expect.stringContaining("does not mean that the job never existed")]);
  });
  it("reports a fleet it has never heard from as an error", async () => {
    const answer = await call("fleet_status", { fleet: "other" });
    expect(answer).toEqual({ error: true, text: 'No snapshot has ever arrived for fleet "other".' });
  });
});
