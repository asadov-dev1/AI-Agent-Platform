// Validation of the web origin the shell loads. Shared by main.js and the
// build-time config writer so both enforce the same rules.
function resolveAppUrl(raw, { allowInsecureLoopback = false } = {}) {
  if (!raw) throw new Error('AI_AGENT_APP_URL is required (the deployed https origin of the web app).');
  let u;
  try { u = new URL(raw); } catch { throw new Error(`AI_AGENT_APP_URL is not a valid URL: ${raw}`); }
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(u.hostname);
  if (u.protocol === 'https:') return u.origin + u.pathname.replace(/\/$/, '');
  if (u.protocol === 'http:' && loopback && allowInsecureLoopback) return u.origin + u.pathname.replace(/\/$/, '');
  throw new Error('AI_AGENT_APP_URL must be https (plain http is only accepted for loopback in development).');
}

// IPC that reaches the credential store must come from a frame of the app's own origin.
function isTrustedSender(senderUrl, origin) {
  try { return Boolean(origin) && new URL(senderUrl).origin === origin; } catch { return false; }
}
module.exports = { resolveAppUrl, isTrustedSender };
