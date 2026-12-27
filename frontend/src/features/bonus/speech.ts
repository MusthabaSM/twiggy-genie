export const speechLocales = [
  ['en-IN', 'English (India)'],
  ['hi-IN', 'Hindi (India)'],
  ['ta-IN', 'Tamil (India)'],
] as const;

export type SpeechLocale = (typeof speechLocales)[number][0];

interface RecognitionEvent {
  resultIndex: number;
  results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }>;
}

export interface Recognition {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onstart: (() => void) | null;
  onend: (() => void) | null;
  onresult: ((event: RecognitionEvent) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

export function recognitionConstructor() {
  if (typeof window === 'undefined' || window.isSecureContext === false) return null;
  const browser = window as Window & {
    SpeechRecognition?: new () => Recognition;
    webkitSpeechRecognition?: new () => Recognition;
  };
  return browser.SpeechRecognition ?? browser.webkitSpeechRecognition ?? null;
}

export function speechAvailable() {
  return (
    typeof window !== 'undefined' &&
    Boolean(window.speechSynthesis && typeof window.SpeechSynthesisUtterance === 'function')
  );
}
