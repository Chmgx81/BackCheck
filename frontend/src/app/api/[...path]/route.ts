import { isIP } from "node:net";
import type { NextRequest } from "next/server";

type RouteContext = { params: Promise<{ path: string[] }> };

const FORWARDED_RESPONSE_HEADERS = [
  "cache-control",
  "content-disposition",
  "content-security-policy",
  "content-type",
  "idempotent-replay",
  "retry-after",
] as const;
const MAX_REQUEST_BODY_BYTES = 16_384;

class BodyTooLargeError extends Error {}

async function readBoundedBody(request: Request): Promise<ArrayBuffer | undefined> {
  if (!request.body) return undefined;
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > MAX_REQUEST_BODY_BYTES) {
        await reader.cancel();
        throw new BodyTooLargeError();
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }

  const body = new ArrayBuffer(total);
  const output = new Uint8Array(body);
  let offset = 0;
  for (const chunk of chunks) {
    output.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

async function proxy(request: NextRequest, context: RouteContext): Promise<Response> {
  const { path } = await context.params;
  const apiOrigin = process.env.BACKCHECK_API_URL ?? "http://127.0.0.1:8000";
  let upstreamUrl: URL;
  try {
    const origin = new URL(apiOrigin);
    if (!(["http:", "https:"].includes(origin.protocol)) || origin.username || origin.password) {
      throw new Error("Invalid API origin");
    }
    upstreamUrl = new URL(`/api/${path.map(encodeURIComponent).join("/")}`, origin);
    upstreamUrl.search = request.nextUrl.search;
  } catch {
    return Response.json({ detail: "The API proxy is not configured." }, { status: 503 });
  }

  const headers = new Headers({ accept: request.headers.get("accept") ?? "application/json" });
  const contentType = request.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);
  const declaredLength = Number(request.headers.get("content-length") ?? 0);
  if (declaredLength > MAX_REQUEST_BODY_BYTES) {
    return Response.json({ detail: "The request body is too large." }, { status: 413 });
  }
  const apiToken = process.env.BACKCHECK_API_TOKEN;
  if (apiToken && process.env.BACKCHECK_PROXY_AUTH === "true") {
    headers.set("authorization", `Bearer ${apiToken}`);
  }

  // Fly Proxy overwrites Fly-Client-IP at the public edge; fall back to the
  // first X-Forwarded-For entry on other hosts. The backend only trusts the
  // forwarded value when this server-added bearer token is valid.
  const forwardedFor = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  const clientIp = request.headers.get("fly-client-ip") ?? forwardedFor;
  if (clientIp && isIP(clientIp)) headers.set("x-backcheck-client-ip", clientIp);

  try {
    let body: ArrayBuffer | undefined;
    if (request.method === "POST") {
      try {
        body = await readBoundedBody(request);
      } catch (error) {
        if (error instanceof BodyTooLargeError) {
          return Response.json({ detail: "The request body is too large." }, { status: 413 });
        }
        return Response.json({ detail: "The request body could not be read." }, { status: 400 });
      }
    }
    const upstream = await fetch(upstreamUrl, {
      method: request.method,
      headers,
      body,
      cache: "no-store",
      signal: AbortSignal.timeout(60_000),
    });
    const responseHeaders = new Headers();
    for (const name of FORWARDED_RESPONSE_HEADERS) {
      const value = upstream.headers.get(name);
      if (value) responseHeaders.set(name, value);
    }
    // Recovery data is live run state; never let browsers or shared caches reuse it.
    responseHeaders.set("cache-control", "no-store");
    return new Response(upstream.body, {
      status: upstream.status,
      headers: responseHeaders,
    });
  } catch {
    return Response.json({ detail: "The BackCheck API is unavailable." }, { status: 502 });
  }
}

export const GET = proxy;
export const POST = proxy;
