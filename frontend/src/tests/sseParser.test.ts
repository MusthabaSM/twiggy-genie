import { describe, expect, it } from 'vitest';
import { SseStreamParser } from '../lib/sse/parser';

const enc = new TextEncoder();

function makeEnvelope(seq: number, type: string, extra: Record<string, unknown> = {}) {
  return JSON.stringify({
    conversation_id: '11111111-1111-1111-1111-111111111111',
    turn_id: '22222222-2222-2222-2222-222222222222',
    seq,
    timestamp: '2026-12-25T10:00:00Z',
    type,
    ...extra,
  });
}

describe('SseStreamParser', () => {
  it('decodes multi-byte UTF-8 characters (₹, Tamil, Hindi) split byte-by-byte across chunks', () => {
    const text = 'Found मसाला डोसा (வணக்கம்) for ₹272.00!';
    const payload = makeEnvelope(1, 'text_delta', { text });
    const wire = enc.encode(
      `id: 1\nevent: text_delta\ndata: ${payload}\n\nid: 2\nevent: done\ndata: ${makeEnvelope(2, 'done', { state: 'IDLE', total_latency_ms: 42, tool_calls_count: 1 })}\n\n`,
    );

    const parser = new SseStreamParser();
    const events: string[] = [];
    for (let i = 0; i < wire.length; i += 2) {
      for (const note of parser.push(wire.slice(i, i + 2))) {
        if (note.kind === 'event' && note.event.type === 'text_delta') {
          events.push(note.event.text);
        }
      }
    }
    for (const note of parser.finish()) {
      if (note.kind === 'event' && note.event.type === 'text_delta') {
        events.push(note.event.text);
      }
    }

    expect(events).toEqual([text]);
    expect(parser.sawDone).toBe(true);
  });

  it('handles multiple events per chunk, CRLF split across boundary, comments, and empty frames', () => {
    const ev1 = makeEnvelope(0, 'message_start', { state: 'IDLE', is_new_conversation: true });
    const ev2 = makeEnvelope(1, 'text_delta', { text: 'Hi' });
    const ev3 = makeEnvelope(2, 'done', {
      state: 'IDLE',
      total_latency_ms: 5,
      tool_calls_count: 0,
    });
    const parser = new SseStreamParser();

    const chunk1 = enc.encode(`: keep-alive\r\n\r\n\r\nevent: message_start\r\ndata: ${ev1}\r`);
    const chunk2 = enc.encode(
      `\n\r\nevent: text_delta\ndata: ${ev2}\n\nevent: done\ndata: ${ev3}\n\n`,
    );

    const got = [...parser.push(chunk1), ...parser.push(chunk2), ...parser.finish()];
    expect(got.filter((n) => n.kind === 'comment')).toHaveLength(1);
    const evs = got.filter((n) => n.kind === 'event').map((n) => n.event.type);
    expect(evs).toEqual(['message_start', 'text_delta', 'done']);
    expect(parser.sawDone).toBe(true);
  });

  it('supports multi-line data fields and ignores malformed or unknown events safely', () => {
    const rawJson = makeEnvelope(1, 'text_delta', { text: 'Line 1' });
    const splitIdx = Math.floor(rawJson.length / 2);
    const partA = rawJson.slice(0, splitIdx);
    const partB = rawJson.slice(splitIdx);

    const parser = new SseStreamParser();
    const notes = [
      ...parser.push(enc.encode(`event: text_delta\ndata: ${partA}\ndata: ${partB}\n\n`)),
      ...parser.push(enc.encode(`event: text_delta\ndata: {bad json\n\n`)),
      ...parser.push(
        enc.encode(`event: custom_unknown\ndata: ${makeEnvelope(2, 'custom_unknown')}\n\n`),
      ),
      ...parser.push(
        enc.encode(`event: done\ndata: ${makeEnvelope(3, 'text_delta', { text: 'mismatch' })}\n\n`),
      ),
      ...parser.finish(),
    ];

    // Multi-line data joins with '\n' which is invalid inside a JSON string; verify malformed reported.
    expect(notes).toHaveLength(4);
    expect(notes.every((n) => n.kind === 'malformed')).toBe(true);
    expect(parser.sawDone).toBe(false);
  });

  it('dispatches complete CR-delimited frames immediately without waiting for more input', () => {
    const parser = new SseStreamParser();
    const payload = makeEnvelope(1, 'text_delta', { text: 'Instant' });
    const immediate = parser.push(enc.encode(`event: text_delta\rdata: ${payload}\r\r`));
    const events = immediate.filter((n) => n.kind === 'event');
    expect(events).toHaveLength(1);
    expect(events[0]?.event).toMatchObject({ type: 'text_delta', text: 'Instant' });

    // Split CRLF across chunk boundary must not synthesize an extra blank line separator.
    const parser2 = new SseStreamParser();
    const c1 = parser2.push(enc.encode(`event: text_delta\r\ndata: ${payload}\r`));
    expect(c1.filter((n) => n.kind === 'event')).toHaveLength(0);
    const c2 = parser2.push(enc.encode(`\n\r\n`));
    expect(c2.filter((n) => n.kind === 'event')).toHaveLength(1);
  });

  it('does not synthesize a frame separator at EOF for trailing single newline', () => {
    const parser = new SseStreamParser();
    const incompleteDone = enc.encode(
      `event: done\ndata: ${makeEnvelope(0, 'done', { state: 'IDLE', total_latency_ms: 1, tool_calls_count: 0 })}\n`,
    );
    const notes = [...parser.push(incompleteDone), ...parser.finish()];
    expect(parser.sawDone).toBe(false);
    expect(notes.some((n) => n.kind === 'malformed')).toBe(true);
  });

  it('rejects oversized SSE lines without retaining unbounded buffers', () => {
    const parser = new SseStreamParser();
    const huge = enc.encode(`data: ${'x'.repeat(260_000)}`);
    expect(() => parser.push(huge)).toThrow(/maximum allowed length/i);
  });

  it('deduplicates replayed events with the same (turn_id, seq, type)', () => {
    const payload = makeEnvelope(1, 'text_delta', { text: 'Once' });
    const parser = new SseStreamParser();
    const wire = enc.encode(
      `event: text_delta\ndata: ${payload}\n\nevent: text_delta\ndata: ${payload}\n\n`,
    );
    const evs = [...parser.push(wire), ...parser.finish()].filter((n) => n.kind === 'event');
    expect(evs).toHaveLength(1);
  });

  it('reports incomplete frames and leaves sawDone false when stream ends unexpectedly', () => {
    const parser = new SseStreamParser();
    const partial = enc.encode(`event: text_delta\ndata: {"type":"text_delta"`);
    const notes = [...parser.push(partial), ...parser.finish()];
    expect(parser.sawDone).toBe(false);
    expect(notes.some((n) => n.kind === 'malformed')).toBe(true);
  });
});
