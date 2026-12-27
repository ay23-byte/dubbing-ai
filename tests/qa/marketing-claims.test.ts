/**
 * Marketing truthfulness (Phase 12).
 *
 * Commercial readiness is not only "the page looks good"; it is that the page does not claim things the
 * product cannot do. Phase 12 found three such claims — "12 languages" with no qualification, a promise
 * that the picker "never promises more than the engine can deliver", and "generated audio is watermarked"
 * when only one provider watermarks and the default does not — and corrected them.
 *
 * This test makes the correction durable: it fails if the copy drifts back to a stronger claim, and it
 * requires the page to keep showing its limitations.
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const landing = readFileSync(new URL('../../src/pages/Landing.tsx', import.meta.url), 'utf8');
const footer = readFileSync(new URL('../../src/components/Footer.tsx', import.meta.url), 'utf8');
const voices = readFileSync(new URL('../../src/pages/VoicesPage.tsx', import.meta.url), 'utf8');
const pricing = readFileSync(new URL('../../src/pages/PricingPage.tsx', import.meta.url), 'utf8');

const surfaces = { landing, footer, voices, pricing };

describe('claims that must not come back', () => {
  it('does not promise a watermark on generated audio', () => {
    // The default Kokoro path has no watermark; rendered files carry a metadata tag.
    for (const [name, source] of Object.entries(surfaces)) {
      expect(source, name).not.toMatch(/generated audio is watermarked/i);
      expect(source, name).not.toMatch(/watermarked and (marked|flagged)/i);
    }
  });

  it('does not claim the picker only offers verified languages', () => {
    expect(landing).not.toMatch(/never promises more than the engine can deliver/i);
    expect(landing).not.toMatch(/the twelve languages listed on this page/i);
  });

  it('does not promise an instant one-click account archive', () => {
    // An account export exists (GET /api/account/export) but it is a JSON download assembled on demand,
    // not a one-click archive of every file. The copy must not oversell it in either direction.
    for (const [name, source] of Object.entries(surfaces)) {
      expect(source, name).not.toMatch(/download all your data|export everything in one click/i);
    }
    expect(landing).not.toMatch(/full-account data export archive is not implemented/i);
  });

  it('does not advertise lip-sync or self-service cloning as available', () => {
    for (const [name, source] of Object.entries(surfaces)) {
      expect(source, name).not.toMatch(/lip[- ]?sync (included|available)|clone your own voice in minutes/i);
    }
  });
});

describe('claims the page must keep making', () => {
  it('states the verified language and links the limits', () => {
    expect(landing).toMatch(/English verified end to end/i);
    expect(landing).toMatch(/target languages/i);
  });

  it('shows a limitations section with the measured weaknesses', () => {
    expect(landing).toContain("data-testid='limitations'");
    expect(landing).toMatch(/What this release does not do/);
    // The three measured failures a buyer must be told about.
    expect(landing).toMatch(/Multi-speaker audio is a weakness/);
    expect(landing).toMatch(/0\.676 against 0\.60/);
    expect(landing).toMatch(/slower than real time/);
  });

  it('quotes measured numbers rather than adjectives', () => {
    expect(landing).toMatch(/word error rate was 0\.315/);
    expect(landing).toMatch(/−14 LUFS/);
  });

  it('describes voice consent accurately in every surface that mentions cloning', () => {
    expect(landing + footer + voices).toMatch(/consent record/i);
    expect(landing + footer + voices).not.toMatch(/clones? (are|is) (free|unlimited)/i);
  });
});
