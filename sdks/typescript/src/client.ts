import { ConnectionFailed, errorFor, APIError } from "./errors.js";
import type {
  Agent, Conversation, Execution, ExecutionEvent, FileText, Goal, GoalBudget, GoalCreate, Me, Message,
  ModelCatalogEntry, PlatformFile, Quota, SendOptions, StreamEvent, ToolCatalogEntry, UsageSummary,
  Workflow, WorkflowRun,
} from "./types.js";

export const SDK_VERSION = "1.0.0";
const RETRY_STATUSES = new Set([502, 503, 504]);
const IDEMPOTENT = new Set(["GET", "HEAD", "DELETE", "PUT"]);

export interface ClientOptions {
  apiKey: string;
  baseUrl?: string;
  /** Per-request timeout in ms (default 30000). Streams are not subject to it. */
  timeoutMs?: number;
  /** Retries for 429 (always) and 502/503/504 + network errors (idempotent methods only). Default 2. */
  maxRetries?: number;
  /** Injectable fetch (tests, proxies, custom agents). */
  fetch?: typeof fetch;
}

interface RequestOptions {
  params?: Record<string, string | number | boolean | undefined | null>;
  json?: unknown;
  form?: FormData;
  headers?: Record<string, string>;
  raw?: boolean;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function retryAfterOf(res: Response): number | null {
  const v = Number(res.headers.get("retry-after"));
  return Number.isFinite(v) && v > 0 ? v : null;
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
  return errorFor(res.status, code, message, retryAfterOf(res), res.headers.get("x-request-id"));
}

export class Client {
  readonly baseUrl: string;
  readonly catalog: Catalog;
  readonly agents: Agents;
  readonly conversations: Conversations;
  readonly executions: Executions;
  readonly workflows: Workflows;
  readonly goals: Goals;
  readonly files: Files;
  readonly usage: Usage;
  private readonly apiKey: string;
  private readonly timeoutMs: number;
  private readonly maxRetries: number;
  private readonly fetchImpl: typeof fetch;

  constructor(opts: ClientOptions) {
    if (!opts.apiKey) throw new Error("An API key is required");
    this.apiKey = opts.apiKey;
    this.baseUrl = (opts.baseUrl ?? "http://localhost:8000").replace(/\/+$/, "");
    this.timeoutMs = opts.timeoutMs ?? 30_000;
    this.maxRetries = opts.maxRetries ?? 2;
    this.fetchImpl = opts.fetch ?? ((input, init) => fetch(input, init));
    this.catalog = new Catalog(this);
    this.agents = new Agents(this);
    this.conversations = new Conversations(this);
    this.executions = new Executions(this);
    this.workflows = new Workflows(this);
    this.goals = new Goals(this);
    this.files = new Files(this);
    this.usage = new Usage(this);
  }

  /** The key's owner and granted scopes. */
  me(): Promise<Me> {
    return this.request<Me>("GET", "/api/v1/public/me");
  }

  private url(path: string, params?: RequestOptions["params"]): string {
    const u = new URL(this.baseUrl + path);
    for (const [k, v] of Object.entries(params ?? {})) if (v !== undefined && v !== null) u.searchParams.set(k, String(v));
    return u.toString();
  }

  private headers(extra?: Record<string, string>): Record<string, string> {
    return { Authorization: `Bearer ${this.apiKey}`, Accept: "application/json", ...extra };
  }

  async request<T = unknown>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
    const headers = this.headers(opts.headers);
    let body: BodyInit | undefined;
    if (opts.json !== undefined) {
      body = JSON.stringify(opts.json);
      headers["Content-Type"] = "application/json";
    } else if (opts.form) {
      body = opts.form; // fetch sets the multipart boundary
    }
    for (let attempt = 0; ; attempt++) {
      let res: Response;
      try {
        res = await this.fetchImpl(this.url(path, opts.params), {
          method, headers, body, redirect: "error", signal: AbortSignal.timeout(this.timeoutMs),
        });
      } catch (err) {
        if (IDEMPOTENT.has(method) && attempt < this.maxRetries) {
          await sleep(this.backoff(attempt, null));
          continue;
        }
        throw new ConnectionFailed(err instanceof Error ? `${err.name}: ${err.message}` : String(err));
      }
      const retry = res.status === 429 || (RETRY_STATUSES.has(res.status) && IDEMPOTENT.has(method));
      if (retry && attempt < this.maxRetries) {
        const wait = this.backoff(attempt, retryAfterOf(res));
        await res.body?.cancel();
        await sleep(wait);
        continue;
      }
      if (!res.ok) throw await toError(res);
      if (opts.raw) return res as unknown as T;
      if (res.status === 204) return undefined as T;
      return (await res.json()) as T;
    }
  }

  private backoff(attempt: number, retryAfter: number | null): number {
    const seconds = retryAfter ?? Math.min(8, 0.5 * 2 ** attempt);
    return Math.min(60, seconds) * 1000 * (1 + Math.random() * 0.1);
  }

  /** Server-Sent Events as an async iterable; ends when the server ends the stream. */
  async *streamSse(path: string, opts: { params?: RequestOptions["params"]; lastEventId?: string; signal?: AbortSignal } = {}): AsyncGenerator<StreamEvent> {
    const headers = this.headers({ Accept: "text/event-stream", ...(opts.lastEventId ? { "Last-Event-ID": opts.lastEventId } : {}) });
    let res: Response;
    try {
      res = await this.fetchImpl(this.url(path, opts.params), { method: "GET", headers, redirect: "error", signal: opts.signal });
    } catch (err) {
      throw new ConnectionFailed(err instanceof Error ? `${err.name}: ${err.message}` : String(err));
    }
    if (!res.ok) throw await toError(res);
    if (!res.body) return;
    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    let event = "message";
    let data: string[] = [];
    let id: string | null = null;
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += value;
        let nl: number;
        while ((nl = buffer.indexOf("\n")) >= 0) {
          const line = buffer.slice(0, nl).replace(/\r$/, "");
          buffer = buffer.slice(nl + 1);
          if (line === "") {
            if (data.length) yield { event, data: parseData(data.join("\n")), id };
            event = "message";
            data = [];
          } else if (!line.startsWith(":")) {
            const c = line.indexOf(":");
            const name = c < 0 ? line : line.slice(0, c);
            const v = c < 0 ? "" : line.slice(c + 1).replace(/^ /, "");
            if (name === "event") event = v;
            else if (name === "data") data.push(v);
            else if (name === "id") id = v;
          }
        }
      }
    } finally {
      await reader.cancel().catch(() => undefined);
    }
  }
}

function parseData(text: string): Record<string, unknown> {
  try {
    const v: unknown = JSON.parse(text);
    return v !== null && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : { value: v };
  } catch {
    return { text };
  }
}

/** Idempotency-Key header: a retried send/run returns the first result instead of acting twice. */
function idem(key: string | undefined): Record<string, string> | undefined {
  return key ? { "Idempotency-Key": key } : undefined;
}

class Resource {
  constructor(protected readonly c: Client) {}
}

class Catalog extends Resource {
  models() { return this.c.request<ModelCatalogEntry[]>("GET", "/api/v1/models"); }
  tools() { return this.c.request<ToolCatalogEntry[]>("GET", "/api/v1/tools"); }
}

class Agents extends Resource {
  list() { return this.c.request<Agent[]>("GET", "/api/v1/agents"); }
}

class Conversations extends Resource {
  create(title?: string, opts: { projectId?: number } = {}) {
    return this.c.request<Conversation>("POST", "/api/v1/conversations", {
      params: { project_id: opts.projectId }, json: { title: title ?? null },
    });
  }
  list(opts: { beforeId?: number; limit?: number; projectId?: number } = {}) {
    return this.c.request<Conversation[]>("GET", "/api/v1/conversations", {
      params: { before_id: opts.beforeId, limit: opts.limit ?? 50, project_id: opts.projectId },
    });
  }
  messages(conversationId: number, opts: { afterId?: number; limit?: number } = {}) {
    return this.c.request<Message[]>("GET", `/api/v1/conversations/${conversationId}/messages`, {
      params: { after_id: opts.afterId ?? 0, limit: opts.limit ?? 50 },
    });
  }
  /** Queues a message and returns the PENDING assistant reply (HTTP 202). */
  send(conversationId: number, content: string, opts: SendOptions = {}) {
    const json: Record<string, unknown> = { content };
    if (opts.model) json.preferred_model = opts.model;
    if (opts.agentId) json.preferred_agent_id = opts.agentId;
    if (opts.fileIds?.length) json.file_ids = opts.fileIds;
    return this.c.request<Message>("POST", `/api/v1/conversations/${conversationId}/messages`, { json, headers: idem(opts.idempotencyKey) });
  }
  /** Polls until the reply is completed or failed (a failed reply is returned; check `.status`). */
  async wait(conversationId: number, messageId: number, opts: { timeoutMs?: number; pollMs?: number } = {}): Promise<Message> {
    const deadline = Date.now() + (opts.timeoutMs ?? 300_000);
    for (;;) {
      const [m] = await this.messages(conversationId, { afterId: messageId - 1, limit: 1 });
      if (m && m.id === messageId && m.status !== "pending") return m;
      if (Date.now() >= deadline) throw new Error(`Reply ${messageId} did not finish in time`);
      await sleep(opts.pollMs ?? 1000);
    }
  }
  /** `send` then `wait`. */
  async chat(conversationId: number, content: string, opts: SendOptions & { timeoutMs?: number; pollMs?: number } = {}): Promise<Message> {
    const pending = await this.send(conversationId, content, opts);
    return this.wait(conversationId, pending.id, opts);
  }
  /** Live conversation events; pass the last event's `id` as `cursor` to resume. */
  stream(conversationId: number, opts: { cursor?: string; signal?: AbortSignal } = {}) {
    return this.c.streamSse(`/api/v1/conversations/${conversationId}/messages/stream`, {
      params: { cursor: opts.cursor }, signal: opts.signal,
    });
  }
  /** Sends a message and yields stream events until its reply finishes. */
  async *chatStream(conversationId: number, content: string, opts: SendOptions & { signal?: AbortSignal } = {}): AsyncGenerator<StreamEvent> {
    const ctl = new AbortController();
    opts.signal?.addEventListener("abort", () => ctl.abort());
    const stream = this.stream(conversationId, { signal: ctl.signal });
    const first = await stream.next(); // stream_ready: the subscription exists before we send
    const pending = await this.send(conversationId, content, opts);
    if (!first.done) yield first.value;
    try {
      for await (const ev of stream) {
        yield ev;
        if (ev.event === "message_update" && ev.data["id"] === pending.id && ["completed", "failed"].includes(String(ev.data["status"]))) return;
      }
    } finally {
      ctl.abort();
    }
  }
}

class Executions extends Resource {
  list(opts: { conversationId?: number; beforeId?: number; limit?: number } = {}) {
    return this.c.request<Execution[]>("GET", "/api/v1/executions", {
      params: { conversation_id: opts.conversationId, before_id: opts.beforeId, limit: opts.limit ?? 50 },
    });
  }
  get(id: number) { return this.c.request<Execution>("GET", `/api/v1/executions/${id}`); }
  events(id: number, opts: { afterSequence?: number; limit?: number } = {}) {
    return this.c.request<ExecutionEvent[]>("GET", `/api/v1/executions/${id}/events`, {
      params: { after_sequence: opts.afterSequence ?? 0, limit: opts.limit ?? 200 },
    });
  }
  cancel(id: number) { return this.c.request<Execution>("POST", `/api/v1/executions/${id}/cancel`); }
}

const TERMINAL_RUN = new Set(["completed", "failed", "cancelled"]);

class Workflows extends Resource {
  /** One page, newest first; pass the last id as `beforeId` for the next page (`limit` max 100). */
  list(opts: { beforeId?: number; limit?: number } = {}) {
    return this.c.request<Workflow[]>("GET", "/api/v1/workflows", { params: { before_id: opts.beforeId, limit: opts.limit } });
  }
  get(id: number) { return this.c.request<Workflow>("GET", `/api/v1/workflows/${id}`); }
  run(id: number, input = "", opts: { idempotencyKey?: string } = {}) {
    return this.c.request<WorkflowRun>("POST", `/api/v1/workflows/${id}/runs`, { json: { input }, headers: idem(opts.idempotencyKey) });
  }
  getRun(id: number) { return this.c.request<WorkflowRun>("GET", `/api/v1/workflow-runs/${id}`); }
  /** One page of runs, newest first. `trigger` is `manual`, `schedule` or `goal`. */
  listRuns(opts: { workflowId?: number; trigger?: "manual" | "schedule" | "goal"; beforeId?: number; limit?: number } = {}) {
    return this.c.request<WorkflowRun[]>("GET", "/api/v1/workflow-runs", {
      params: { workflow_id: opts.workflowId, trigger: opts.trigger, before_id: opts.beforeId, limit: opts.limit },
    });
  }
  cancelRun(id: number) { return this.c.request<WorkflowRun>("POST", `/api/v1/workflow-runs/${id}/cancel`); }
  runGoal(goal: string, opts: {
    projectId?: number; budget?: GoalBudget; requirePlanApproval?: boolean; criticModel?: string;
    verifyOutput?: boolean; idempotencyKey?: string;
  } = {}) {
    return this.c.request<WorkflowRun>("POST", "/api/v1/workflow-runs/goal", {
      headers: idem(opts.idempotencyKey),
      json: {
        goal,
        ...(opts.projectId ? { project_id: opts.projectId } : {}),
        ...(opts.budget ? { budget: opts.budget } : {}),
        ...(opts.requirePlanApproval !== undefined ? { require_plan_approval: opts.requirePlanApproval } : {}),
        ...(opts.criticModel !== undefined ? { critic_model: opts.criticModel } : {}),
        ...(opts.verifyOutput !== undefined ? { verify_output: opts.verifyOutput } : {}),
      },
    });
  }
  async waitForRun(id: number, opts: { timeoutMs?: number; pollMs?: number } = {}): Promise<WorkflowRun> {
    const deadline = Date.now() + (opts.timeoutMs ?? 900_000);
    for (;;) {
      const run = await this.getRun(id);
      if (TERMINAL_RUN.has(run.status)) return run;
      if (Date.now() >= deadline) throw new Error(`Run ${id} still ${run.status}`);
      await sleep(opts.pollMs ?? 2000);
    }
  }
}

class Goals extends Resource {
  /** One page, newest first; pass the last id as `beforeId` for the next page. */
  list(opts: { beforeId?: number; limit?: number } = {}) {
    return this.c.request<Goal[]>("GET", "/api/v1/proactive/goals", { params: { before_id: opts.beforeId, limit: opts.limit } });
  }
  get(id: number) { return this.c.request<Goal>("GET", `/api/v1/proactive/goals/${id}`); }
  create(goal: GoalCreate) { return this.c.request<Goal>("POST", "/api/v1/proactive/goals", { json: goal }); }
  /** `pause`, `resume` or `cancel`. */
  action(id: number, action: "pause" | "resume" | "cancel") {
    return this.c.request<Goal>("POST", `/api/v1/proactive/goals/${id}/${action}`);
  }
}

class Files extends Resource {
  list(projectId: number, opts: { beforeId?: number; limit?: number } = {}) {
    return this.c.request<PlatformFile[]>("GET", `/api/v1/projects/${projectId}/files`, {
      params: { before_id: opts.beforeId, limit: opts.limit ?? 50 },
    });
  }
  /** With an `idempotencyKey` (16-64 chars of A-Za-z0-9_-) a retried upload returns the original file. */
  upload(projectId: number, data: Blob | Uint8Array, filename: string, opts: { contentType?: string; idempotencyKey?: string } = {}) {
    const form = new FormData();
    const blob = data instanceof Blob ? data : new Blob([data as BlobPart], { type: opts.contentType ?? "application/octet-stream" });
    form.append("file", blob, filename);
    return this.c.request<PlatformFile>("POST", `/api/v1/projects/${projectId}/files`, {
      form, headers: opts.idempotencyKey ? { "Idempotency-Key": opts.idempotencyKey } : undefined,
    });
  }
  get(id: number) { return this.c.request<PlatformFile>("GET", `/api/v1/files/${id}`); }
  text(id: number) { return this.c.request<FileText>("GET", `/api/v1/files/${id}/text`); }
  async download(id: number): Promise<Uint8Array> {
    const res = await this.c.request<Response>("GET", `/api/v1/files/${id}/content`, { raw: true });
    return new Uint8Array(await res.arrayBuffer());
  }
  delete(id: number) { return this.c.request<void>("DELETE", `/api/v1/files/${id}`); }
}

class Usage extends Resource {
  summary() { return this.c.request<UsageSummary>("GET", "/api/v1/usage/summary"); }
  quota() { return this.c.request<Quota>("GET", "/api/v1/usage/quota"); }
}
