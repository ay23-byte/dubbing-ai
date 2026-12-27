/**
 * The browser side of the account export: it must produce a file with the server's filename, refuse to
 * pretend a failed export succeeded, and tell the user when the document was capped.
 *
 * `environment: 'node'` in this repo means no DOM, so the three browser APIs the helper touches are stubbed
 * explicitly. That is deliberate: the test states exactly which browser surface the helper depends on.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const clicked: Array<{ href: string; download?: string }> = [];

vi.mock('../../src/lib/auth', () => ({ getAccessToken: async () => 'test-token' }));

const { downloadAccountExport, ApiError, ACCOUNT_EXPORT_PATH } = await import('../../src/lib/api');

function stubBrowser() {
  clicked.length = 0;
  globalThis.document = {
    createElement: () => ({
      href: '',
      download: '',
      click(this: { href: string; download?: string }) {
        clicked.push({ href: this.href, download: this.download });
      },
    }),
    body: {
      appendChild: () => undefined,
      removeChild: () => undefined,
    },
  } as unknown as Document;
  URL.createObjectURL = () => 'blob:dubverse-account';
  URL.revokeObjectURL = () => undefined;
}

const jsonResponse = (body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json', ...headers } });

beforeEach(() => {
  stubBrowser();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('downloadAccountExport', () => {
  it('downloads the document under the filename the server chose', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        jsonResponse(
          { format: 'dubverse-account-export/1', generated_at: '2026-12-27T10:00:00.000Z' },
          {
            'content-disposition': 'attachment; filename="dubverse-account-2026-12-27.json"',
            'x-export-truncated': 'false',
          },
        ),
      ),
    );

    const result = await downloadAccountExport();
    expect(result).toEqual({ filename: 'dubverse-account-2026-12-27.json', truncated: false });
    expect(clicked).toHaveLength(1);
    expect(clicked[0].download).toBe('dubverse-account-2026-12-27.json');
  });

  it('requests the documented path with the bearer token', async () => {
    const fetchMock = vi.fn(async () => jsonResponse({}, { 'content-disposition': 'attachment; filename="x.json"' }));
    vi.stubGlobal('fetch', fetchMock);

    await downloadAccountExport();
    const [path, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(path).toBe(ACCOUNT_EXPORT_PATH);
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer test-token');
  });

  it('reports truncation instead of implying completeness', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        jsonResponse({}, { 'content-disposition': 'attachment; filename="big.json"', 'x-export-truncated': 'true' }),
      ),
    );
    await expect(downloadAccountExport()).resolves.toEqual({ filename: 'big.json', truncated: true });
  });

  it('falls back to a dated filename when the header is absent', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => jsonResponse({})));
    const result = await downloadAccountExport();
    expect(result.filename).toMatch(/^dubverse-account-\d{4}-\d{2}-\d{2}\.json$/);
  });

  it('surfaces the API error code (a rate-limited export is not a silent failure)', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(JSON.stringify({ error: { code: 'RATE_LIMITED', message: 'Too many requests; try again shortly' } }), {
            status: 429,
            headers: { 'content-type': 'application/json' },
          }),
      ),
    );

    await expect(downloadAccountExport()).rejects.toMatchObject({ status: 429, code: 'RATE_LIMITED' });
    expect(clicked).toHaveLength(0);
  });

  it('reports a network failure as one', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    const error = await downloadAccountExport().catch((cause: unknown) => cause);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as InstanceType<typeof ApiError>).code).toBe('NETWORK_ERROR');
  });
});
