import { describe, expect, it, vi } from 'vitest';
import { clampTtl, createSupabaseStorage, DEFAULT_SIGNED_URL_TTL_SECONDS, isNamespacedKey, MAX_TTL_SECONDS } from '../server/storage.js';

/**
 * Private storage (SEC-005): no anonymous path, keys namespaced by workspace, links short-lived.
 *
 * The Storage API is replaced by a `fetch` double, so these tests assert the request the server
 * *would* make — including that it always asks for a signed URL rather than a public one.
 */

const WORKSPACE = '6b1f8a1e-3d47-4b1a-9d8e-2f6a5c4b9e10';
const OTHER_WORKSPACE = '00000000-0000-4000-8000-000000000000';

describe('object key namespacing', () => {
  it('accepts only keys under the caller’s workspace', () => {
    expect(isNamespacedKey(WORKSPACE, `${WORKSPACE}/12/source/take.wav`)).toBe(true);
    expect(isNamespacedKey(WORKSPACE, `${OTHER_WORKSPACE}/12/source/take.wav`)).toBe(false);
    expect(isNamespacedKey(WORKSPACE, `../${WORKSPACE}/12/source/take.wav`)).toBe(false);
    expect(isNamespacedKey(WORKSPACE, `${WORKSPACE}//12/source/take.wav`)).toBe(false);
    expect(isNamespacedKey(WORKSPACE, 'take.wav')).toBe(false);
  });
});

describe('signed URL policy', () => {
  it('clamps a requested TTL into the allowed window', () => {
    expect(clampTtl(undefined)).toBe(DEFAULT_SIGNED_URL_TTL_SECONDS);
    expect(clampTtl(10)).toBe(30);
    expect(clampTtl(60)).toBe(60);
    expect(clampTtl(86_400)).toBe(MAX_TTL_SECONDS);
    expect(clampTtl(Number.NaN)).toBe(DEFAULT_SIGNED_URL_TTL_SECONDS);
  });

  it('asks the provider for a signature instead of building a public URL', async () => {
    const fetch = vi.fn(async () =>
      new Response(JSON.stringify({ signedURL: '/object/sign/media/abc?token=t' }), { status: 200 }),
    );
    const storage = createSupabaseStorage({
      supabaseUrl: 'https://project.supabase.co',
      serviceRoleKey: 'service-role',
      fetch: fetch as unknown as typeof globalThis.fetch,
    });

    const signed = await storage.signDownload({ bucket: 'media', objectKey: `${WORKSPACE}/12/source/a.wav`, ttlSeconds: 60 });

    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe(`https://project.supabase.co/storage/v1/object/sign/media/${WORKSPACE}/12/source/a.wav`);
    expect(init.method).toBe('POST');
    expect(JSON.parse(String(init.body))).toEqual({ expiresIn: 60 });
    expect(signed.url).toContain('/storage/v1/object/sign/');
    expect(signed.ttlSeconds).toBe(60);
    expect(new Date(signed.expiresAt).getTime()).toBeGreaterThan(Date.now());
  });

  it('surfaces a provider refusal instead of returning an unsigned URL', async () => {
    const fetch = vi.fn(async () => new Response(JSON.stringify({ error: 'Object not found' }), { status: 404 }));
    const storage = createSupabaseStorage({
      supabaseUrl: 'https://project.supabase.co',
      serviceRoleKey: 'service-role',
      fetch: fetch as unknown as typeof globalThis.fetch,
    });

    await expect(storage.signDownload({ bucket: 'media', objectKey: `${WORKSPACE}/12/source/a.wav` })).rejects.toThrow(
      /Storage request failed \(404\)/,
    );
  });

  it('refuses to construct without credentials', () => {
    expect(() => createSupabaseStorage({ supabaseUrl: '', serviceRoleKey: '' })).toThrow(/requires SUPABASE_URL/);
  });
});
