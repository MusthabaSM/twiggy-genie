import { useCallback, useEffect, useRef, useState } from 'react';
import { speechAvailable, type SpeechLocale } from './speech';

export function useReadAloud(scope: string, locale: SpeechLocale) {
  const [speaking, setSpeaking] = useState<{
    id: string;
    scope: string;
    locale: SpeechLocale;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const active = useRef<SpeechSynthesisUtterance | null>(null);
  const available = speechAvailable();

  const cancel = useCallback(() => {
    if (!active.current) return;
    active.current = null;
    window.speechSynthesis.cancel();
  }, []);

  const stop = useCallback(() => {
    cancel();
    setSpeaking(null);
  }, [cancel]);

  useEffect(() => () => cancel(), [cancel, locale, scope]);

  function read(id: string, text: string) {
    if (!available) return;
    const alreadySpeaking = Boolean(active.current && speaking?.id === id);
    stop();
    setError(null);
    if (alreadySpeaking) return;
    try {
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.lang = locale;
      utterance.voice =
        window.speechSynthesis
          .getVoices()
          .find((voice) => voice.lang.toLowerCase() === locale.toLowerCase()) ?? null;
      active.current = utterance;
      function finish(failed: boolean) {
        if (active.current !== utterance) return;
        active.current = null;
        setSpeaking(null);
        if (failed)
          setError('Read aloud is unavailable for this response. You can still read it here.');
      }
      utterance.onend = () => finish(false);
      utterance.onerror = () => finish(true);
      setSpeaking({ id, scope, locale });
      window.speechSynthesis.speak(utterance);
    } catch {
      active.current = null;
      setSpeaking(null);
      setError('Read aloud is unavailable. You can still read the response.');
    }
  }

  return {
    available,
    speaking: speaking?.scope === scope && speaking.locale === locale ? speaking.id : null,
    error,
    read,
    stop,
  };
}
