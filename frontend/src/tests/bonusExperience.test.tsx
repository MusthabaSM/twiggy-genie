import { useState } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { DiscoveryPanel } from '../features/bonus/DiscoveryPanel';
import { VoiceInput } from '../features/bonus/VoiceInput';
import { useReadAloud } from '../features/bonus/useReadAloud';
import type { Recognition } from '../features/bonus/speech';
import { MessageComposer } from '../features/chat/MessageComposer';

class MockRecognition implements Recognition {
  static instances: MockRecognition[] = [];
  lang = '';
  continuous = true;
  interimResults = true;
  onstart: Recognition['onstart'] = null;
  onend: Recognition['onend'] = null;
  onerror: Recognition['onerror'] = null;
  onresult: Recognition['onresult'] = null;
  constructor() {
    MockRecognition.instances.push(this);
  }
  start = vi.fn(() => this.onstart?.());
  stop = vi.fn();
  abort = vi.fn();
}

function latestRecognition() {
  const current = MockRecognition.instances.at(-1);
  if (!current) throw new Error('Dictation did not start');
  return current;
}

afterEach(() => {
  MockRecognition.instances = [];
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('bonus experience', () => {
  it('stops dictation, appends editable final text once and never submits it', () => {
    vi.stubGlobal('webkitSpeechRecognition', MockRecognition);
    const submit = vi.fn();
    function Composer() {
      const [draft, setDraft] = useState('Find');
      return (
        <MessageComposer
          value={draft}
          onChange={setDraft}
          onSubmit={submit}
          voiceControls={
            <VoiceInput
              scope="c-1"
              locale="ta-IN"
              onStart={() => {}}
              disabled={false}
              onTranscript={(text) => setDraft((previous) => previous + ' ' + text)}
            />
          }
        />
      );
    }
    render(<Composer />);
    fireEvent.click(screen.getByRole('button', { name: 'Start dictation' }));
    expect(latestRecognition().lang).toBe('ta-IN');
    expect(screen.getByText(/Listening/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stop dictation' }));
    expect(latestRecognition().stop).toHaveBeenCalledTimes(1);
    act(() => {
      const result = {
        resultIndex: 0,
        results: [{ isFinal: true, 0: { transcript: 'veg dosa' } }],
      };
      latestRecognition().onresult?.(result);
      latestRecognition().onresult?.(result);
      latestRecognition().onend?.();
    });
    const input = screen.getByRole('textbox');
    expect(input).toHaveValue('Find veg dosa');
    expect(submit).not.toHaveBeenCalled();
    fireEvent.change(input, { target: { value: 'Find 2 veg dosa' } });
    expect(input).toHaveValue('Find 2 veg dosa');
    fireEvent.click(screen.getByRole('button', { name: 'Send message to Genie' }));
    expect(submit).toHaveBeenCalledTimes(1);
  });

  it('shows unsupported and denied states and ignores callbacks after teardown', () => {
    const props = {
      scope: 'c-1',
      locale: 'hi-IN' as const,
      onStart: vi.fn(),
      disabled: false,
      onTranscript: vi.fn(),
    };
    vi.stubGlobal('SpeechRecognition', undefined);
    vi.stubGlobal('webkitSpeechRecognition', undefined);
    const view = render(<VoiceInput {...props} />);
    expect(screen.getByRole('button', { name: 'Start dictation' })).toBeDisabled();
    vi.stubGlobal('SpeechRecognition', MockRecognition);
    view.rerender(<VoiceInput {...props} />);
    fireEvent.click(screen.getByRole('button', { name: 'Start dictation' }));
    act(() => latestRecognition().onerror?.({ error: 'not-allowed' }));
    expect(screen.getByRole('status')).toHaveTextContent('Microphone access was denied');
    fireEvent.click(screen.getByRole('button', { name: 'Start dictation' }));
    view.unmount();
    expect(latestRecognition().abort).toHaveBeenCalled();
    latestRecognition().onresult?.({
      resultIndex: 0,
      results: [{ isFinal: true, 0: { transcript: 'stale' } }],
    });
    expect(props.onTranscript).not.toHaveBeenCalled();
  });

  it('cancels a pending microphone prompt and recovers from a missing end event', () => {
    vi.useFakeTimers();
    class SlowRecognition extends MockRecognition {
      start = vi.fn();
    }
    vi.stubGlobal('SpeechRecognition', SlowRecognition);
    const transcript = vi.fn();
    const recording = vi.fn();
    render(
      <VoiceInput
        scope="c"
        locale="en-IN"
        onStart={() => {}}
        disabled={false}
        onTranscript={transcript}
        onRecordingChange={recording}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Start dictation' }));
    expect(recording).toHaveBeenLastCalledWith(true);
    fireEvent.click(screen.getByRole('button', { name: 'Stop dictation' }));
    expect(latestRecognition().abort).toHaveBeenCalled();
    expect(recording).toHaveBeenLastCalledWith(false);
    fireEvent.click(screen.getByRole('button', { name: 'Start dictation' }));
    act(() => latestRecognition().onstart?.());
    fireEvent.click(screen.getByRole('button', { name: 'Stop dictation' }));
    act(() => vi.advanceTimersByTime(2500));
    expect(screen.getByRole('button', { name: 'Start dictation' })).toBeEnabled();
    expect(recording).toHaveBeenLastCalledWith(false);
    expect(transcript).not.toHaveBeenCalled();
  });

  it('reads only after activation, selects the locale and stops on navigation', () => {
    class Utterance {
      lang = '';
      voice: SpeechSynthesisVoice | null = null;
      constructor(public text: string) {}
    }
    const speak = vi.fn();
    const cancel = vi.fn();
    const voice = { lang: 'hi-IN' };
    vi.stubGlobal('SpeechSynthesisUtterance', Utterance);
    vi.stubGlobal('speechSynthesis', { speak, cancel, getVoices: () => [voice] });
    function Read({ scope }: { scope: string }) {
      const speech = useReadAloud(scope, 'hi-IN');
      return (
        <button onClick={() => speech.read('reply', 'Two portions are available.')}>
          {speech.speaking ? 'Stop' : 'Read'}
        </button>
      );
    }
    const view = render(<Read scope="c-1" />);
    expect(speak).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Read' }));
    expect(speak).toHaveBeenCalledWith(expect.objectContaining({ lang: 'hi-IN', voice }));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(cancel).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Read' }));
    view.rerender(<Read scope="c-2" />);
    expect(cancel).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('button', { name: 'Read' })).toBeInTheDocument();
  });

  it('shows only server results, including a no-match state for meal suggestions', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          period: null,
          search: {
            city: 'Bengaluru',
            quantity: 2,
            restaurants: [
              {
                name: 'Dosa Junction',
                matching_dishes: [
                  { id: 'D2114', name: 'Actual dosa', estimated_total: '350.00', eta_minutes: 23 },
                ],
              },
            ],
          },
        }),
      )
      .mockResolvedValueOnce(
        Response.json({
          period: 'late-night',
          search: { city: 'Bengaluru', quantity: 1, restaurants: [] },
        }),
      );
    vi.stubGlobal('fetch', fetchMock);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <DiscoveryPanel token="synthetic" userId="user-1" />
      </QueryClientProvider>,
    );
    expect(fetchMock).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('Example language'), { target: { value: 'Tanglish' } });
    expect(screen.getByLabelText('Find a dish')).toHaveValue(
      '2 veg dosa kaattu, ₹400 kulla, peanuts illama',
    );
    fireEvent.click(screen.getByRole('button', { name: 'Find matches' }));
    expect(await screen.findByText('Actual dosa')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/discovery',
      expect.objectContaining({ method: 'POST' }),
    );
    fireEvent.click(screen.getByRole('button', { name: /Suggestions for now/ }));
    await waitFor(() =>
      expect(screen.getByText('No open matches within your filters.')).toBeInTheDocument(),
    );
    expect(screen.getByText('late-night in Bengaluru')).toBeInTheDocument();
    expect(screen.queryByText('Actual dosa')).toBeNull();
  });
});
