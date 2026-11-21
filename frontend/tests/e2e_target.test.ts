import { describe, expect, it } from 'vitest';

import { resolveE2eApiUrl } from './e2e-target';

describe('resolveE2eApiUrl', () => {
  it('requires an explicit E2E_API_URL and ignores NEXT_PUBLIC_API_URL', () => {
    expect(() => resolveE2eApiUrl({})).toThrow(/E2E_API_URL is required/);
    expect(() => resolveE2eApiUrl({ NEXT_PUBLIC_API_URL: 'http://127.0.0.1:8110' })).toThrow(/required/);
  });

  it('refuses the live API port and any extra forbidden port', () => {
    expect(() => resolveE2eApiUrl({ E2E_API_URL: 'http://localhost:8001' })).toThrow(/live API port/);
    expect(() => resolveE2eApiUrl({ E2E_API_URL: 'http://127.0.0.1:9000', E2E_FORBIDDEN_API_PORTS: '9000' }))
      .toThrow(/live API port/);
  });

  it('refuses non-loopback hosts, bad schemes and malformed URLs', () => {
    expect(() => resolveE2eApiUrl({ E2E_API_URL: 'https://api.example.com' })).toThrow(/loopback/);
    expect(() => resolveE2eApiUrl({ E2E_API_URL: 'http://10.0.0.5:8110' })).toThrow(/loopback/);
    expect(() => resolveE2eApiUrl({ E2E_API_URL: 'ftp://127.0.0.1:8110' })).toThrow(/http/);
    expect(() => resolveE2eApiUrl({ E2E_API_URL: 'not a url' })).toThrow(/valid URL/);
  });

  it('accepts an isolated loopback API and normalises to its origin', () => {
    expect(resolveE2eApiUrl({ E2E_API_URL: 'http://127.0.0.1:8110/' })).toBe('http://127.0.0.1:8110');
    expect(resolveE2eApiUrl({ E2E_API_URL: 'http://localhost:8110' })).toBe('http://localhost:8110');
  });
});
