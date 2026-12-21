import { createRemoteJWKSet, type JWTVerifyGetKey } from "jose";
import { createApp } from "./app";

// Kept between requests so that Access's public keys are not fetched for each one.
const cache = new Map<string, JWTVerifyGetKey>();

function accessKeys(teamDomain: string): JWTVerifyGetKey {
  let keys = cache.get(teamDomain);
  if (!keys) {
    keys = createRemoteJWKSet(new URL("/cdn-cgi/access/certs", teamDomain));
    cache.set(teamDomain, keys);
  }
  return keys;
}

export default createApp(accessKeys);
