import { APIError, ConnectionFailed, errorFor } from "./errors.js";
import type { ResolveOutcome, ToolOperation, ToolOperationDetail, ToolOperationStatus } from "./types.js";

/**
 * Operations that need an interactive login rather than an API key, so a
 * leaked key can never perform them: here, resolving uncertain tool
 * operations. Signs in with username and password and holds a short-lived
 * access token.
 */
export interface ManagementClientOptions {
  baseUrl: string;
  /** Per-request timeout in ms (default 30000). */
  timeoutMs?: number;
  fetch?: typeof fetch;
}

export class ManagementClient {
  readonly baseUrl: string;
  readonly toolOperations: ToolOperations;
  private token: string | null = null;
  private readonly timeoutMs: number;
  private readonly fetchImpl: typeof fetch;

  constructor(opts: ManagementClientOptions) {
    this.baseUrl = opts.baseUrl.replace(/\/+$/, "");
    this.timeoutMs = opts.timeoutMs ?? 30_000;
    this.fetchImpl = opts.fetch ?? ((input, init) => fetch(input, init));
    this.toolOperations = new ToolOperations(this);
  }

  async login(username: string, password: string): Promise<void> {
    const tokens = await this.request<{ access_token: string }>("POST", "/api/v1/auth/login", {
      json: { username, password },
    });
    this.token = tokens.access_token;
  }

  /** Revokes the session token; never throws. */
  async logout(): Promise<void> {
    try {
      await this.request("POST", "/api/v1/auth/logout");
    } catch {
      /* best effort */
    }
    this.token = null;
  }

  async request<T = unknown>(
    method: string,
    path: string,
    opts: { json?: unknown; params?: Record<string, string | number | undefined | null>; headers?: Record<string, string> } = {},
  ): Promise<T> {
    const url = new URL(this.baseUrl + path);
    for (const [k, v] of Object.entries(opts.params ?? {})) if (v !== undefined && v !== null) url.searchParams.set(k, String(v));
    const headers: Record<string, string> = { Accept: "application/json", ...opts.headers };
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    let body: string | undefined;
    if (opts.json !== undefined) {
      body = JSON.stringify(opts.json);
      headers["Content-Type"] = "application/json";
    }
    let res: Response;
    try {
      res = await this.fetchImpl(url.toString(), { method, headers, body, redirect: "error", signal: AbortSignal.timeout(this.timeoutMs) });
    } catch (err) {
      throw new ConnectionFailed(err instanceof Error ? `${err.name}: ${err.message}` : String(err));
    }
    if (!res.ok) throw await toError(res);
    if (res.status === 204) return undefined as T;
    return (await res.json()) as T;
  }
}

async function toError(res: Response): Promise<APIError> {
  let code = "http_error";
  let message = res.statusText || "Request failed";
  try {
    const body = (await res.json()) as { error?: unknown; message?: unknown; detail?: unknown };
    if (body.error) code = String(body.error);
    const detail = body.message ?? body.detail;
    if (detail) message = typeof detail === "string" ? detail : JSON.stringify(detail);
  } catch {
    /* non-JSON error body */
  }
  const retry = Number(res.headers.get("retry-after"));
  return errorFor(res.status, code, message, Number.isFinite(retry) && retry > 0 ? retry : null, res.headers.get("x-request-id"));
}

const keyHeader = (idempotencyKey?: string): Record<string, string> | undefined =>
  idempotencyKey ? { "Idempotency-Key": idempotencyKey } : undefined;

/**
 * Owner-only view and resolution of recorded side-effecting tool calls.
 * A final decision is irreversible. Retrying a decision with the same
 * `idempotencyKey` (16-64 chars of [A-Za-z0-9_-]) returns the first answer.
 * The platform does not guarantee exactly-once effects in external systems.
 */
export class ToolOperations {
  constructor(private readonly c: ManagementClient) {}

  list(opts: { status?: ToolOperationStatus; workflowRunId?: number; executionId?: number; beforeId?: number; limit?: number } = {}): Promise<ToolOperation[]> {
    return this.c.request<ToolOperation[]>("GET", "/api/v1/tool-operations", {
      params: { status: opts.status, workflow_run_id: opts.workflowRunId, execution_id: opts.executionId, before_id: opts.beforeId, limit: opts.limit },
    });
  }

  /** With the decision history and the recorded reference. */
  get(id: number): Promise<ToolOperationDetail> {
    return this.c.request<ToolOperationDetail>("GET", `/api/v1/tool-operations/${id}`);
  }

  /**
   * The owner's decision. confirmed_applied / confirmed_not_applied settle it
   * (reported as owner_confirmed, never as verified); unresolved records that
   * the outcome is still unknown.
   */
  resolve(id: number, outcome: ResolveOutcome, opts: { note?: string; idempotencyKey?: string } = {}): Promise<ToolOperationDetail> {
    return this.c.request<ToolOperationDetail>("POST", `/api/v1/tool-operations/${id}/resolve`, {
      json: opts.note === undefined ? { outcome } : { outcome, note: opts.note },
      headers: keyHeader(opts.idempotencyKey),
    });
  }

  /**
   * Asks the external system what happened; never re-executes the call.
   * Settles it as verified when the outcome is established, otherwise
   * records an unresolved check and it stays uncertain.
   */
  reconcile(id: number, opts: { idempotencyKey?: string } = {}): Promise<ToolOperationDetail> {
    return this.c.request<ToolOperationDetail>("POST", `/api/v1/tool-operations/${id}/reconcile`, {
      headers: keyHeader(opts.idempotencyKey),
    });
  }
}
