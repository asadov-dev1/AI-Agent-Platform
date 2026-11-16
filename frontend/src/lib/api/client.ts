export class ApiClientError extends Error {
  status: number;
  detail: string;
  /** Machine-readable error code from the API (e.g. `mfa_code_required`). */
  code: string | null;

  constructor(status: number, message: string, detail?: string, code?: string | null) {
    super(message);
    this.name = 'ApiClientError';
    this.status = status;
    this.detail = detail ?? message;
    this.code = code ?? null;
  }
}

export type RequestOptions = Omit<RequestInit, 'body'> & {
  body?: BodyInit | null;
  authToken?: string | null;
  json?: unknown;
};

function getApiBaseUrl(): string {
  return (process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8001').replace(/\/$/, '');
}

export function buildApiUrl(path: string): string {
  const normalizedPath = path.startsWith('/') ? path : `/${path}`;
  return `${getApiBaseUrl()}${normalizedPath}`;
}

function getErrorMessage(payload: unknown): string {
  if (typeof payload === 'string' && payload.length > 0) {
    return payload;
  }

  if (payload && typeof payload === 'object') {
    const record = payload as Record<string, unknown>;
    if (typeof record.detail === 'string') {
      return record.detail;
    }

    if (typeof record.message === 'string') {
      return record.message;
    }

    if (typeof record.error === 'string') {
      return record.error;
    }
  }

  return 'The request could not be completed.';
}

export type AuthenticatedRequest = <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { authToken, json, headers, body, ...rest } = options;
  const requestHeaders = new Headers(headers);
  const serializedBody = json !== undefined ? JSON.stringify(json) : body ?? undefined;

  if (json !== undefined) {
    requestHeaders.set('Content-Type', 'application/json');
  }

  if (authToken) {
    requestHeaders.set('Authorization', `Bearer ${authToken}`);
  }

  const response = await fetch(buildApiUrl(path), {
    ...rest,
    body: serializedBody,
    headers: requestHeaders,
    cache: 'no-store',
    next: { revalidate: 0 },
  });

  const text = await response.text();
  let payload: unknown = undefined;

  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = text;
    }
  }

  if (!response.ok) {
    const statusText = getErrorMessage(payload);
    const code = payload && typeof payload === 'object' && typeof (payload as Record<string, unknown>).error === 'string'
      ? ((payload as Record<string, unknown>).error as string)
      : null;
    throw new ApiClientError(response.status, statusText, statusText, code);
  }

  if (response.status === 204 || text.length === 0) {
    return undefined as T;
  }

  return payload as T;
}
