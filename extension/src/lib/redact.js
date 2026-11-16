// Client-side sensitive-data filter. Mirrors app/extension/redaction.py: the
// platform filters again, this pass makes the preview the user approves show
// exactly what will be sent, and keeps secrets off the wire entirely.

const PATTERNS = [
  ['private_key', /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/g],
  ['jwt', /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b/g],
  ['api_key', /\b(?:aap_[0-9a-f]{8}_[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9_-]{16,}|sk_(?:live|test)_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35})\b/g],
  ['bearer_token', /\bbearer\s+[A-Za-z0-9._~+/=-]{16,}/gi],
  ['credential_assignment', /\b(pass(?:word|wd)?|secret|api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)\b(\s*[:=]\s*)(?:"[^"\n]{1,200}"|'[^'\n]{1,200}'|[^\s"',;]{1,200})/gi],
  ['us_ssn', /\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b/g],
  ['iban', /\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,4})?\b/g],
];
const CARD = /\b(?:\d[ -]?){13,19}\b/g;

function luhn(digits) {
  let total = 0;
  let alt = false;
  for (let i = digits.length - 1; i >= 0; i -= 1) {
    let d = Number(digits[i]);
    if (alt) { d *= 2; if (d > 9) d -= 9; }
    total += d;
    alt = !alt;
  }
  return total % 10 === 0;
}

export function redact(text) {
  const counts = {};
  const bump = (kind) => { counts[kind] = (counts[kind] ?? 0) + 1; };
  let out = String(text ?? '').replaceAll('\u0000', '');
  for (const [kind, pattern] of PATTERNS) {
    out = out.replace(pattern, (...m) => {
      bump(kind);
      return kind === 'credential_assignment' ? `${m[1]}${m[2]}[redacted:${kind}]` : `[redacted:${kind}]`;
    });
  }
  out = out.replace(CARD, (match) => {
    const digits = match.replace(/\D/g, '');
    if (digits.length >= 13 && digits.length <= 19 && luhn(digits)) { bump('payment_card'); return '[redacted:payment_card]'; }
    return match;
  });
  return { text: out, counts };
}

export const totalRedactions = (counts) => Object.values(counts).reduce((a, b) => a + b, 0);
