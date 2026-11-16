/** Every API failure is an `APIError`; `ConnectionFailed` means no HTTP response arrived. */
export class AIAgentError extends Error {}

export class ConnectionFailed extends AIAgentError {}

export class APIError extends AIAgentError {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
    public readonly retryAfter: number | null = null,
    public readonly requestId: string | null = null,
  ) {
    super(`${status} ${code}: ${message}`);
    this.name = new.target.name;
  }
}

export class AuthenticationError extends APIError {} // 401: missing/invalid/expired/revoked key
export class PermissionDeniedError extends APIError {} // 403: scope missing, or endpoint closed to keys
export class NotFoundError extends APIError {}
export class ConflictError extends APIError {}
export class ValidationError extends APIError {}
export class QuotaExceededError extends APIError {}
export class RateLimitError extends APIError {}
export class ServerError extends APIError {}

export function errorFor(
  status: number,
  code: string,
  message: string,
  retryAfter: number | null,
  requestId: string | null,
): APIError {
  let Cls: typeof APIError = APIError;
  if (status === 401) Cls = AuthenticationError;
  else if (status === 403) Cls = PermissionDeniedError;
  else if (status === 404) Cls = NotFoundError;
  else if (status === 409) Cls = ConflictError;
  else if (status === 400 || status === 413 || status === 422) Cls = ValidationError;
  else if (status === 429) Cls = code.toLowerCase().includes("quota") ? QuotaExceededError : RateLimitError;
  else if (status >= 500) Cls = ServerError;
  return new Cls(status, code, message, retryAfter, requestId);
}
