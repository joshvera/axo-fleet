/**
 * Cloudflare Access signs in callers before the Worker runs. The Worker checks Access's signed assertion
 * again, so a missing or misconfigured Access application fails closed.
 */
import { jwtVerify, type JWTPayload, type JWTVerifyGetKey } from "jose";

/** Finds Access's public keys for a team domain. */
export type KeysFor = (teamDomain: string) => JWTVerifyGetKey;

export interface AccessConfig {
  TEAM_DOMAIN: string;
  READER_AUDIENCE: string;
  READER_EMAIL: string;
  WRITER_AUDIENCE: string;
  WRITER_CLIENT_ID: string;
}

async function assertion(request: Request, audience: string, env: AccessConfig, keysFor: KeysFor): Promise<JWTPayload | null> {
  const token = request.headers.get("cf-access-jwt-assertion");
  // jose skips the audience and issuer checks when their options are empty.
  if (!token || !audience || !env.TEAM_DOMAIN) return null;
  try {
    const { payload } = await jwtVerify(token, keysFor(env.TEAM_DOMAIN), { audience, issuer: env.TEAM_DOMAIN, algorithms: ["RS256"] });
    return payload;
  } catch {
    return null;
  }
}

export async function isReader(request: Request, env: AccessConfig, keysFor: KeysFor): Promise<boolean> {
  const claims = await assertion(request, env.READER_AUDIENCE, env, keysFor);
  return claims !== null && Boolean(env.READER_EMAIL) && claims.email === env.READER_EMAIL;
}

/** The sender uses an Access service token, whose assertion names the token's client ID and no person. */
export async function isWriter(request: Request, env: AccessConfig, keysFor: KeysFor): Promise<boolean> {
  const claims = await assertion(request, env.WRITER_AUDIENCE, env, keysFor);
  return claims !== null && Boolean(env.WRITER_CLIENT_ID) && claims.common_name === env.WRITER_CLIENT_ID;
}
