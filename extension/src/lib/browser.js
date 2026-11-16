// One cross-browser handle. Chrome exposes `chrome` (promise APIs in MV3),
// Firefox exposes `browser`. Nothing else in the extension touches either global.
export const api = globalThis.browser ?? globalThis.chrome;
export const isFirefox = typeof globalThis.browser !== 'undefined' && typeof globalThis.chrome?.sidePanel === 'undefined';
