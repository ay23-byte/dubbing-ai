import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import {
  BCP47,
  LANGUAGE_META,
  SOURCE_LANGUAGE,
  TARGET_LANGUAGE_CODES,
  TARGET_LANGUAGE_COUNT,
  VOICE_ONLY_LANGUAGE_META,
} from '../src/lib/languages';

const translationCapabilities = JSON.parse(
  readFileSync(new URL('../server/translation-capabilities.json', import.meta.url), 'utf8'),
) as { languages: Array<{ code: string }> };
const voiceCapabilities = JSON.parse(
  readFileSync(new URL('../server/tts-capabilities.json', import.meta.url), 'utf8'),
) as { languages: Array<{ code: string }> };

/**
 * Language metadata is consumed by the studio picker, the voice filter and (later) the pipeline's
 * target-language routing. A mismatch between the UI key, the BCP-47 tag and the engine's supported
 * set silently routes a job to the wrong voice or the wrong translation model, so it is asserted
 * here rather than discovered in production.
 */

/** Language, optional script subtag, optional region: `hi-IN`, `hi-Latn`, `en-US`, `es`. */
const BCP47_SHAPE = /^[a-z]{2,3}(-[A-Z][a-z]{3})?(-[A-Z]{2})?$/;

describe('language metadata', () => {
  it('declares every UI language with a well-formed BCP-47 tag', () => {
    const missing = Object.keys(LANGUAGE_META).filter((code) => !BCP47[code]);
    expect(missing).toEqual([]);
    for (const [code, tag] of Object.entries(BCP47)) {
      expect(tag, `${code} -> ${tag}`).toMatch(BCP47_SHAPE);
    }
  });

  it('has no orphan BCP-47 tags without metadata', () => {
    // Voice-only languages (`it`) are labelled too — a card must never render a bare language code.
    const orphans = Object.keys(BCP47).filter((code) => !LANGUAGE_META[code] && !VOICE_ONLY_LANGUAGE_META[code]);
    expect(orphans).toEqual([]);
  });

  it('never counts a voice-only language as a translation target', () => {
    const overlap = Object.keys(VOICE_ONLY_LANGUAGE_META).filter((code) => LANGUAGE_META[code]);
    expect(overlap).toEqual([]);
    expect(TARGET_LANGUAGE_CODES).not.toContain('it');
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

/**
 * The target-language count is shown in the landing hero, so it is a claim, not a detail. It must come
 * from the catalogue (never a literal) and it must agree with the document a buyer reads.
 */
describe('target-language count', () => {
  const landing = readFileSync(new URL('../src/pages/Landing.tsx', import.meta.url), 'utf8');
  const matrix = readFileSync(new URL('../docs/SUPPORTED_LANGUAGES.md', import.meta.url), 'utf8');

  it('excludes the source language and includes every other catalogue language', () => {
    expect(TARGET_LANGUAGE_CODES).not.toContain(SOURCE_LANGUAGE);
    expect([...TARGET_LANGUAGE_CODES].sort()).toEqual(
      Object.keys(LANGUAGE_META).filter((code) => code !== SOURCE_LANGUAGE).sort(),
    );
    expect(TARGET_LANGUAGE_COUNT).toBe(TARGET_LANGUAGE_CODES.length);
    expect(TARGET_LANGUAGE_COUNT).toBeGreaterThan(0);
  });

  it('is rendered from the constant, with no numeric fallback in the landing page', () => {
    expect(landing).not.toMatch(/targetLanguages\.length\s*\|\|/);
    expect(landing).not.toMatch(/\|\|\s*12\b/);
    expect(landing).toContain('TARGET_LANGUAGE_COUNT');
  });

  it('lists every target language in the published matrix', () => {
    const listed = new Set([...matrix.matchAll(/^\| [^|]+ \| `([a-z]{2}(?:-[A-Za-z]{2,4})?)` \|/gm)].map((match) => match[1]));
    const missing = TARGET_LANGUAGE_CODES.filter(
      (code) => !listed.has(code) && ![...listed].some((entry) => entry.startsWith(`${code}-`)),
    );
    expect(missing, `missing from docs/SUPPORTED_LANGUAGES.md: ${missing.join(', ')}`).toEqual([]);
  });
});

/**
 * The catalogue is not free to hold opinions: it must equal the capability registry the worker generated.
 * Phase 12 found it offering three languages no engine implements (nl, tr, id) while hiding four that are
 * implemented (hi-Latn, bn, ta, te). These assertions are the reason that cannot silently return.
 */
describe('catalogue matches the engine capability registry', () => {
  it('offers exactly the languages the translation registry implements', () => {
    expect(Object.keys(LANGUAGE_META).sort()).toEqual(translationCapabilities.languages.map((row) => row.code).sort());
  });

  it('can label every language the voice registry can speak', () => {
    // Voice codes are BCP-47 (`en-US`, `hi-Latn`); the catalogue keys are the language, plus any script tag.
    const unmapped = voiceCapabilities.languages
      .map((row) => row.code)
      .filter((code) => !LANGUAGE_META[code] && !VOICE_ONLY_LANGUAGE_META[code] && !LANGUAGE_META[code.split('-')[0]]);
    expect(unmapped, `voice languages with no catalogue entry: ${unmapped.join(', ')}`).toEqual([]);
  });
});
