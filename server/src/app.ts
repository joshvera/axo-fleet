import { createMcpHandler } from "@modelcontextprotocol/server";
import type { JWTVerifyGetKey } from "jose";
import { isReader, isWriter, type AccessConfig } from "./auth";
import { MAX_BYTES, snapshot } from "./snapshot";
import { save } from "./store";
import { fleetServer } from "./tools";

export interface Env extends AccessConfig {
  DB: D1Database;
}

/** A sender whose clock runs ahead would block later snapshots and hide its own silence. */
const MAX_AHEAD_MS = 5 * 60 * 1000;

const reply = (status: number, message: string) => Response.json({ message }, { status });

async function receive(request: Request, env: Env, now: number): Promise<Response> {
  if (Number(request.headers.get("content-length")) > MAX_BYTES) return reply(413, "snapshot is too large");
  const body = await request.arrayBuffer();
  if (body.byteLength > MAX_BYTES) return reply(413, "snapshot is too large");
  let data: unknown;
  try {
    data = JSON.parse(new TextDecoder().decode(body));
  } catch {
    return reply(400, "snapshot is not JSON");
  }
  const parsed = snapshot.safeParse(data);
  if (!parsed.success) return reply(400, "snapshot does not match version 1");
  if (Date.parse(parsed.data.taken_at) > now + MAX_AHEAD_MS) return reply(400, "snapshot is from the future");
  return (await save(env.DB, parsed.data)) ? reply(200, "stored") : reply(409, "a newer snapshot is already stored");
}

export function createApp(keysFor: (teamDomain: string) => JWTVerifyGetKey, now: () => number = Date.now) {
  return {
    async fetch(request: Request, env: Env): Promise<Response> {
      const { pathname } = new URL(request.url);
      if (pathname === "/snapshot") {
        if (!(await isWriter(request, env, keysFor(env.TEAM_DOMAIN)))) return reply(403, "not allowed");
        return request.method === "PUT" ? receive(request, env, now()) : reply(405, "use PUT");
      }
      if (pathname === "/mcp") {
        if (!(await isReader(request, env, keysFor(env.TEAM_DOMAIN)))) return reply(403, "not allowed");
        return createMcpHandler(() => fleetServer(env.DB, now)).fetch(request);
      }
      return reply(404, "not found");
    },
  };
}
