// Page capture. `capturePage` is serialised into the tab by
// scripting.executeScript, so it must be fully self-contained (no imports,
// no closure variables). It runs in the extension's ISOLATED world, makes no
// network requests, never touches any credential, and returns plain data
// to the background only. It is invoked solely after an explicit user gesture
// (context-menu click) on the active tab.

export function capturePage(maxChars = 60000, doc = document, win = window) {
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'IFRAME', 'OBJECT', 'EMBED', 'CANVAS',
    'INPUT', 'TEXTAREA', 'SELECT', 'OPTION', 'BUTTON', 'FORM', 'NAV', 'FOOTER', 'HEAD', 'AUDIO', 'VIDEO']);
  const sensitiveAttr = (el) => {
    const ac = (el.getAttribute?.('autocomplete') || '').toLowerCase();
    return /cc-|password|one-time-code/.test(ac) || el.getAttribute?.('type') === 'password'
      || el.isContentEditable === true || el.getAttribute?.('contenteditable') === 'true';
  };
  const hidden = (el) => el.hasAttribute?.('hidden') || el.getAttribute?.('aria-hidden') === 'true'
    || /display:\s*none|visibility:\s*hidden/i.test(el.getAttribute?.('style') || '');

  const root = doc.querySelector('main, article, [role="main"]') || doc.body;
  const parts = [];
  let size = 0;
  let truncated = false;
  const walk = (node) => {
    if (truncated) return;
    if (node.nodeType === 3) {
      const text = node.nodeValue.replace(/\s+/g, ' ').trim();
      if (!text) return;
      if (size + text.length + 1 > maxChars) { parts.push(text.slice(0, Math.max(0, maxChars - size))); truncated = true; return; }
      parts.push(text);
      size += text.length + 1;
      return;
    }
    if (node.nodeType !== 1) return;
    const tag = node.tagName.toUpperCase();
    if (SKIP.has(tag) || hidden(node) || sensitiveAttr(node)) return;
    const block = /^(P|DIV|LI|H[1-6]|TR|SECTION|ARTICLE|BLOCKQUOTE|PRE|BR)$/.test(tag);
    for (const child of node.childNodes) walk(child);
    if (block) parts.push('\n');
  };
  if (root) walk(root);
  const selection = (win.getSelection?.()?.toString() || '').trim();
  return {
    url: win.location.href,
    title: (doc.title || '').slice(0, 500),
    selected_text: selection,
    page_content: parts.join(' ').replace(/ ?\n ?/g, '\n').replace(/\n{3,}/g, '\n\n').trim(),
    truncated,
  };
}
