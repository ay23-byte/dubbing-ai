/**
 * Browser speech synthesis, used only to *preview* a marketplace voice's script.
 *
 * This is explicitly NOT the product's voice: the browser's built-in voices cannot represent a
 * licensed or cloned artist. The UI must label it as a browser preview (VOI-003), and the real
 * preview will come from the TTS provider once the pipeline is configured.
 */

export function speakBrowserPreview(text: string, langCode: string, bcp47: Record<string, string>): void {
  try {
    if (!('speechSynthesis' in window)) return;
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = bcp47[langCode] ?? 'en-US';
    utterance.rate = 0.98;
    const match = window.speechSynthesis.getVoices().find((voice) => voice.lang?.toLowerCase().startsWith(langCode.toLowerCase()));
    if (match) utterance.voice = match;
    window.speechSynthesis.speak(utterance);
  } catch {
    /* The browser may refuse without a user gesture; previews are optional. */
  }
}

export function stopBrowserPreview(): void {
  try {
    if ('speechSynthesis' in window) window.speechSynthesis.cancel();
  } catch {
    /* ignore */
  }
}
