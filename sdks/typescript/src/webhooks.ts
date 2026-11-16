/**
 * Verification of signed webhook deliveries (WebCrypto: Node 18+, browsers, edge runtimes).
 *
 * The platform signs `${timestamp}.${rawBody}` with HMAC-SHA256 and the endpoint secret and sends
 * `X-Webhook-Signature: t=<ts>,v1=<hex>`. Verify against the RAW body (before JSON.parse), reject
 * stale timestamps, and de-duplicate on `X-Webhook-Id` (retries and redeliveries reuse it).
 */
import { AIAgentError } from "./errors.js";

export const DEFAULT_TOLERANCE_SECONDS = 300;

export class WebhookVerificationError extends AIAgentError {}

const enc = new TextEncoder();

async function hmacHex(secret: string, payload: string): Promise<string> {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode(payload)));
  return Array.from(sig, (b) => b.toString(16).padStart(2, "0")).join("");
}

function constantTimeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export async function computeSignature(secret: string, timestamp: number, body: string): Promise<string> {
  return hmacHex(secret, `${timestamp}.${body}`);
}

export async function verifySignature(
  secret: string,
  header: string,
  body: string,
  opts: { toleranceSeconds?: number; now?: number } = {},
): Promise<boolean> {
  const parts: Record<string, string> = {};
  for (const piece of header.split(",")) {
    const i = piece.indexOf("=");
    if (i > 0) parts[piece.slice(0, i)] = piece.slice(i + 1);
  }
  const ts = Number(parts["t"]);
  const candidate = parts["v1"];
  if (!Number.isInteger(ts) || !candidate) return false;
  const now = opts.now ?? Date.now() / 1000;
  if (Math.abs(now - ts) > (opts.toleranceSeconds ?? DEFAULT_TOLERANCE_SECONDS)) return false;
  return constantTimeEqual(await computeSignature(secret, ts, body), candidate);
}

export interface WebhookEvent<T = Record<string, unknown>> {
  id: string;
  type: string;
  created_at: string;
  data: T;
}

/** Verifies and parses a delivery; throws `WebhookVerificationError`. */
export async function constructEvent<T = Record<string, unknown>>(
  secret: string,
  header: string,
  body: string,
  opts?: { toleranceSeconds?: number; now?: number },
): Promise<WebhookEvent<T>> {
  if (!(await verifySignature(secret, header, body, opts))) {
    throw new WebhookVerificationError("Invalid webhook signature or timestamp outside tolerance");
  }
  return JSON.parse(body) as WebhookEvent<T>;
}
