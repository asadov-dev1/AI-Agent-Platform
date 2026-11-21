/**
 * Resolves and validates the API the Playwright suite may drive.
 *
 * The suite creates accounts and data, so pointing it at the live stack
 * pollutes real user data. This refuses to run unless E2E_API_URL is set
 * explicitly to a loopback address on a port that is not the live API's.
 * NEXT_PUBLIC_API_URL (e.g. from frontend/.env.local) is deliberately NOT a
 * fallback: that file points at the live API for local development.
 */
const LOOPBACK = new Set(['localhost', '127.0.0.1', '[::1]', '::1']);
// 8001 is the live Compose API's default host port (docker-compose.yml
// API_HOST_PORT); extend with E2E_FORBIDDEN_API_PORTS=port,port.
const DEFAULT_FORBIDDEN_PORTS = ['8001'];

export function resolveE2eApiUrl(env: Record<string, string | undefined>): string {
  const raw = env.E2E_API_URL?.trim();
  if (!raw) {
    throw new Error(
      'E2E_API_URL is required. Start the isolated stack (scripts/e2e_stack.sh up) and pass the URL it prints. '
      + 'The suite will not fall back to NEXT_PUBLIC_API_URL or a default.',
    );
  }
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    throw new Error(`E2E_API_URL is not a valid URL: ${raw}`);
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    throw new Error(`E2E_API_URL must be http(s): ${raw}`);
  }
  if (!LOOPBACK.has(url.hostname)) {
    throw new Error(`E2E_API_URL must be a loopback address, refusing to run against ${url.hostname}`);
  }
  const port = url.port || (url.protocol === 'https:' ? '443' : '80');
  const forbidden = new Set([
    ...DEFAULT_FORBIDDEN_PORTS,
    ...(env.E2E_FORBIDDEN_API_PORTS ?? '').split(',').map((p) => p.trim()).filter(Boolean),
  ]);
  if (forbidden.has(port)) {
    throw new Error(`E2E_API_URL port ${port} is the live API port; refusing to run against it`);
  }
  return url.origin;
}
