/**
 * Language metadata used by the pickers and voice filters.
 *
 * This is the *shipped* catalogue, and it must equal the engine's capability matrix — the set the
 * translation and voice registries actually implement, exported by the worker into
 * `server/translation-capabilities.json` and `server/tts-capabilities.json`. Phase 12 found the two sets
 * disagreed: this file offered Dutch, Turkish and Indonesian (no engine implements them) and was missing
 * Hinglish, Bengali, Tamil and Telugu, which are implemented. A picker that offers a language the pipeline
 * cannot translate is worse than a shorter list, and a count that includes those three is a false claim in
 * the hero. `tests/language-metadata.test.ts` now asserts equality with the generated capability files.
 */

export const BCP47: Record<string, string> = {
  en: 'en-US',
  hi: 'hi-IN',
  // Hinglish is Hindi written in Latin script: a real BCP-47 language-plus-script tag, not a nickname.
  'hi-Latn': 'hi-Latn',
  es: 'es-ES',
  ja: 'ja-JP',
  fr: 'fr-FR',
  de: 'de-DE',
  pt: 'pt-BR',
  ko: 'ko-KR',
  ar: 'ar-SA',
  bn: 'bn-IN',
  ta: 'ta-IN',
  te: 'te-IN',
  // Voice-only: Italian has licensed voices but no translation model, so it is not a dubbing target.
  it: 'it-IT',
};

export interface LanguageMeta {
  name: string;
  native: string;
  flag: string;
}

export const LANGUAGE_META: Record<string, LanguageMeta> = {
  en: { name: 'English', native: 'English', flag: '🇺🇸' },
  hi: { name: 'Hindi', native: 'हिन्दी', flag: '🇮🇳' },
  'hi-Latn': { name: 'Hinglish', native: 'Hinglish', flag: '🇮🇳' },
  es: { name: 'Spanish', native: 'Español', flag: '🇪🇸' },
  ja: { name: 'Japanese', native: '日本語', flag: '🇯🇵' },
  fr: { name: 'French', native: 'Français', flag: '🇫🇷' },
  de: { name: 'German', native: 'Deutsch', flag: '🇩🇪' },
  pt: { name: 'Portuguese', native: 'Português', flag: '🇧🇷' },
  ko: { name: 'Korean', native: '한국어', flag: '🇰🇷' },
  ar: { name: 'Arabic', native: 'العربية', flag: '🇸🇦' },
  bn: { name: 'Bengali', native: 'বাংলা', flag: '🇧🇩' },
  ta: { name: 'Tamil', native: 'தமிழ்', flag: '🇮🇳' },
  te: { name: 'Telugu', native: 'తెలుగు', flag: '🇮🇳' },
};

/**
 * Languages the voice library can *speak* but the translation registry cannot produce.
 *
 * Keeping these separate is the point: a voice in the library is an asset; a dubbing target is a claim. Label
 * them (so a card never shows a bare `it`), and never count them as target languages.
 */
export const VOICE_ONLY_LANGUAGE_META: Record<string, LanguageMeta> = {
  it: { name: 'Italian', native: 'Italiano', flag: '🇮🇹' },
};

export const SOURCE_LANGUAGE = 'en';

/**
 * The languages this build can dub *into*: every catalogue language except the source.
 *
 * Derived, never typed. The landing page used to render `targetLanguages.length || 12`, where the 12 was a
 * magic number guarding the first paint (the API has not answered yet). A fallback that coincidentally
 * matches the real count still has to be maintained by hand, and a fallback that stops matching is a lie
 * in the hero. This constant is the number.
 */
export const TARGET_LANGUAGE_CODES: readonly string[] = Object.keys(LANGUAGE_META).filter(
  (code) => code !== SOURCE_LANGUAGE,
);

export const TARGET_LANGUAGE_COUNT = TARGET_LANGUAGE_CODES.length;

export function languageLabel(code: string): string {
  const meta = LANGUAGE_META[code];
  return meta ? `${meta.flag} ${meta.name}` : code;
}
