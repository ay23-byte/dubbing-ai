/**
 * Language metadata used by the pickers and voice filters.
 *
 * The engine's supported-language set must match what the configured providers can actually do; it
 * is validated by tests/language-metadata.test.ts and, once the pipeline exists, by the provider
 * adapter's declared capabilities (DUB-012).
 */

export const BCP47: Record<string, string> = {
  en: 'en-US',
  hi: 'hi-IN',
  es: 'es-ES',
  ja: 'ja-JP',
  fr: 'fr-FR',
  de: 'de-DE',
  pt: 'pt-BR',
  ko: 'ko-KR',
  it: 'it-IT',
  ar: 'ar-SA',
  nl: 'nl-NL',
  tr: 'tr-TR',
  id: 'id-ID',
};

export interface LanguageMeta {
  name: string;
  native: string;
  flag: string;
}

export const LANGUAGE_META: Record<string, LanguageMeta> = {
  en: { name: 'English', native: 'English', flag: '🇺🇸' },
  hi: { name: 'Hindi', native: 'हिन्दी', flag: '🇮🇳' },
  es: { name: 'Spanish', native: 'Español', flag: '🇪🇸' },
  ja: { name: 'Japanese', native: '日本語', flag: '🇯🇵' },
  fr: { name: 'French', native: 'Français', flag: '🇫🇷' },
  de: { name: 'German', native: 'Deutsch', flag: '🇩🇪' },
  pt: { name: 'Portuguese', native: 'Português', flag: '🇧🇷' },
  ko: { name: 'Korean', native: '한국어', flag: '🇰🇷' },
  it: { name: 'Italian', native: 'Italiano', flag: '🇮🇹' },
  ar: { name: 'Arabic', native: 'العربية', flag: '🇸🇦' },
  nl: { name: 'Dutch', native: 'Nederlands', flag: '🇳🇱' },
  tr: { name: 'Turkish', native: 'Türkçe', flag: '🇹🇷' },
  id: { name: 'Indonesian', native: 'Bahasa Indonesia', flag: '🇮🇩' },
};

export const SOURCE_LANGUAGE = 'en';

export function languageLabel(code: string): string {
  const meta = LANGUAGE_META[code];
  return meta ? `${meta.flag} ${meta.name}` : code;
}
