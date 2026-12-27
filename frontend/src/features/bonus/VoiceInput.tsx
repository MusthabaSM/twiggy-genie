import { useEffect, useRef, useState } from 'react';
import { Mic, Square } from 'lucide-react';
import { recognitionConstructor, type Recognition, type SpeechLocale } from './speech';

type Status =
  'idle' | 'starting' | 'listening' | 'stopping' | 'ready' | 'denied' | 'unavailable' | 'no-speech';
const notices: Record<Status, string> = {
  idle: 'Dictate a draft. Your browser may process audio online.',
  starting: 'Waiting for your microphone…',
  listening: 'Listening… Stop when you are finished.',
  stopping: 'Finishing transcription…',
  ready: 'Review and edit the transcription before sending.',
  denied: 'Microphone access was denied. Check site permissions or keep typing.',
  unavailable: 'Voice input is unavailable. You can still type.',
  'no-speech': 'No speech was detected. Try again or keep typing.',
};

export function VoiceInput({
  locale,
  disabled,
  scope,
  onTranscript,
  onStart,
  onRecordingChange,
}: {
  locale: SpeechLocale;
  disabled: boolean;
  scope: string;
  onTranscript: (text: string) => void;
  onStart: () => void;
  onRecordingChange?: (recording: boolean) => void;
}) {
  const [status, setStatus] = useState<Status>('idle');
  const active = useRef<Recognition | null>(null);
  const constructor = recognitionConstructor();
  const callbacks = useRef({ onTranscript, onStart });

  useEffect(() => {
    callbacks.current = { onTranscript, onStart };
  }, [onTranscript, onStart]);

  useEffect(
    () => () => {
      const recognition = active.current;
      active.current = null;
      recognition?.abort();
    },
    [scope, locale, disabled],
  );

  const recording = status === 'starting' || status === 'listening' || status === 'stopping';

  useEffect(() => {
    onRecordingChange?.(recording);
    return () => onRecordingChange?.(false);
  }, [onRecordingChange, recording]);

  useEffect(() => {
    if (status !== 'stopping') return;
    const timeout = window.setTimeout(() => {
      const recognition = active.current;
      active.current = null;
      recognition?.abort();
      setStatus('idle');
    }, 2500);
    return () => window.clearTimeout(timeout);
  }, [status]);

  function toggle() {
    if (active.current) {
      if (status === 'starting') {
        const pending = active.current;
        active.current = null;
        pending.abort();
        setStatus('idle');
        return;
      }
      setStatus('stopping');
      try {
        active.current.stop();
      } catch {
        active.current = null;
        setStatus('unavailable');
      }
      return;
    }
    if (!constructor) return;
    callbacks.current.onStart();
    setStatus('starting');
    let recognition: Recognition | undefined;
    try {
      const current = new constructor();
      recognition = current;
      active.current = current;
      current.lang = locale;
      current.continuous = false;
      current.interimResults = false;
      let received = false;
      const used = new Set<number>();
      current.onstart = () => {
        if (active.current === current)
          setStatus((previous) => (previous === 'stopping' ? previous : 'listening'));
      };
      current.onresult = (event) => {
        if (active.current !== current) return;
        const words = [];
        for (let index = event.resultIndex; index < event.results.length; index += 1) {
          const item = event.results[index];
          if (!item?.isFinal || used.has(index)) continue;
          used.add(index);
          const transcript = item[0].transcript.trim();
          if (transcript) words.push(transcript);
        }
        if (words.length) {
          received = true;
          callbacks.current.onTranscript(words.join(' '));
        }
      };
      current.onerror = ({ error }) => {
        if (active.current !== current) return;
        active.current = null;
        setStatus(
          error === 'not-allowed' || error === 'service-not-allowed'
            ? 'denied'
            : error === 'no-speech'
              ? 'no-speech'
              : 'unavailable',
        );
      };
      current.onend = () => {
        if (active.current !== current) return;
        active.current = null;
        setStatus(received ? 'ready' : 'no-speech');
      };
      current.start();
    } catch (error) {
      if (active.current === recognition) active.current = null;
      setStatus(
        error instanceof DOMException && error.name === 'NotAllowedError'
          ? 'denied'
          : 'unavailable',
      );
    }
  }
  return (
    <div className="flex min-w-0 items-center gap-2">
      <button
        type="button"
        aria-label={recording ? 'Stop dictation' : 'Start dictation'}
        aria-pressed={recording}
        disabled={disabled || !constructor || status === 'stopping'}
        onClick={toggle}
        className="flex min-h-10 min-w-10 shrink-0 cursor-pointer items-center justify-center rounded-[12px] border border-border bg-surface text-ink-secondary hover:border-brand-500 aria-pressed:bg-brand-50 aria-pressed:text-brand-800 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {recording ? <Square size={16} aria-hidden="true" /> : <Mic size={17} aria-hidden="true" />}
      </button>
      <span role="status" aria-live="polite" className="text-xs text-ink-muted">
        {notices[constructor ? status : 'unavailable']}
      </span>
    </div>
  );
}
