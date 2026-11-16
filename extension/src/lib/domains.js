// Page-origin handling shared by the background and the confirm window.

/** Hostname of an http(s) page, else null: file:, chrome:, about:, data:,
 * javascript: and extension pages are never forwarded. */
export function hostOf(url) {
  try {
    const u = new URL(url);
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
    return u.hostname.toLowerCase().replace(/\.$/, '') || null;
  } catch {
    return null;
  }
}

/** Rule of the most specific domain covering `host` (example.com covers www.example.com). */
export function matchingRule(host, rules) {
  const labels = host.split('.');
  for (let i = 0; i < labels.length; i += 1) {
    const rule = rules?.[labels.slice(i).join('.')];
    if (rule) return rule;
  }
  return null;
}

/** URL without credentials, query and fragment: they routinely carry tokens. */
export function cleanUrl(url) {
  const u = new URL(url);
  return `${u.protocol}//${u.host}${u.pathname}`.slice(0, 500);
}
