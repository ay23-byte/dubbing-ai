import { describe, expect, it } from 'vitest';
import { BCP47, LANGUAGE_META } from '../src/lib/dubEngine';

/**
 * Language metadata is consumed by the studio picker, the voice filter and (later) the pipeline's
 * target-language routing. A mismatch between the UI key, the BCP-47 tag and the engine's supported
 * set silently routes a job to the wrong voice or the wrong translation model, so it is asserted
 * here rather than discovered in production.
 */

const BCP47_SHAPE = /^[a-z]{2,3}-[A-Z]{2}$/;

describe('language metadata', () => {
  it('declares every UI language with a well-formed BCP-47 tag', () => {
    const missing = Object.keys(LANGUAGE_META).filter((code) => !BCP47[code]);
    expect(missing).toEqual([]);
    for (const [code, tag] of Object.entries(BCP47)) {
      expect(tag, `${code} -> ${tag}`).toMatch(BCP47_SHAPE);
    }
  });

  it('has no orphan BCP-47 tags without UI metadata', () => {
    const orphans = Object.keys(BCP47).filter((code) => !LANGUAGE_META[code]);
    expect(orphans).toEqual([]);
  });

  it('exposes a display name, native name and flag for each language', () => {
    for (const [code, meta] of Object.entries(LANGUAGE_META)) {
      expect(meta.name, code).toBeTruthy();
      expect(meta.native, code).toBeTruthy();
      expect(meta.flag, code).toMatch(/\p{Regional_Indicator}{2}/u);
    }
  });

  it('includes the source language used by the product', () => {
    expect(LANGUAGE_META.en).toBeDefined();
    expect(BCP47.en).toBe('en-US');
  });
});
