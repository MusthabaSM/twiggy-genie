import type { AgentEvent } from '../../types/api';

export const MAX_SSE_LINE_CHARS = 256_000;
export const MAX_SSE_FRAME_CHARS = 512_000;

export class SseLimitError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'SseLimitError';
  }
}

export const CANONICAL_SSE_EVENT_TYPES = new Set<AgentEvent['type']>([
  'message_start',
  'text_delta',
  'tool_call_start',
  'tool_call_result',
  'tool_call_error',
  'cart_updated',
  'clarification_required',
  'order_preview',
  'approval_required',
  'extra_approval_required',
  'order_placed',
  'usage',
  'error',
  'done',
]);

export type SseParseNotification =
  | { kind: 'event'; event: AgentEvent; id: string | null }
  | { kind: 'comment'; value: string }
  | { kind: 'malformed'; reason: string; rawEvent: string | null };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Validate the canonical envelope and discriminator of an AgentEvent without trusting
 * arbitrary payloads. Unknown event names or missing envelope fields are surfaced as
 * malformed notifications rather than silently coerced.
 */
export function validateAgentEvent(
  rawData: string,
  frameEvent: string | null,
): SseParseNotification {
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawData);
  } catch {
    return { kind: 'malformed', reason: 'Invalid JSON payload.', rawEvent: frameEvent };
  }
  if (!isRecord(parsed)) {
    return { kind: 'malformed', reason: 'Event payload must be an object.', rawEvent: frameEvent };
  }
  const typeValue = typeof parsed.type === 'string' ? parsed.type : frameEvent;
  if (!typeValue || !CANONICAL_SSE_EVENT_TYPES.has(typeValue as AgentEvent['type'])) {
    return {
      kind: 'malformed',
      reason: `Unsupported event type: ${String(typeValue ?? 'missing')}.`,
      rawEvent: frameEvent,
    };
  }
  if (frameEvent && typeof parsed.type === 'string' && frameEvent !== parsed.type) {
    return {
      kind: 'malformed',
      reason: 'SSE event header disagrees with payload type.',
      rawEvent: frameEvent,
    };
  }
  if (
    typeof parsed.conversation_id !== 'string' ||
    typeof parsed.turn_id !== 'string' ||
    typeof parsed.seq !== 'number' ||
    !Number.isFinite(parsed.seq) ||
    typeof parsed.timestamp !== 'string'
  ) {
    return {
      kind: 'malformed',
      reason: 'Missing required event envelope fields.',
      rawEvent: frameEvent,
    };
  }
  return {
    kind: 'event',
    event: { ...parsed, type: typeValue } as AgentEvent,
    id: null,
  };
}

/**
 * Incremental UTF-8 SSE stream parser supporting:
 * - Multi-byte UTF-8 characters split across chunks (₹, Tamil, Hindi)
 * - JSON payloads split across multiple chunks
 * - Multiple frames inside one chunk
 * - CRLF, LF, and CR line endings
 * - Multi-line `data:` concatenation per SSE spec
 * - `: keep-alive` comments and empty frames
 * - Bounded line and frame byte sizes (rejects oversized input)
 * - Strict EOF handling (never creates a synthetic blank-line frame separator)
 */
export class SseStreamParser {
  private readonly decoder = new TextDecoder('utf-8', { fatal: false });
  private buffer = '';
  private skipLeadingLf = false;
  private currentId: string | null = null;
  private currentEvent: string | null = null;
  private dataLines: string[] = [];
  private frameChars = 0;
  private seenKeys = new Set<string>();
  public sawDone = false;

  push(chunk: Uint8Array): SseParseNotification[] {
    this.buffer += this.decoder.decode(chunk, { stream: true });
    if (this.buffer.length > MAX_SSE_LINE_CHARS && !/[\r\n]/.test(this.buffer)) {
      throw new SseLimitError('SSE line exceeded maximum allowed length.');
    }
    return this.drainLines(false);
  }

  finish(): SseParseNotification[] {
    this.buffer += this.decoder.decode();
    const out = this.drainLines(true);
    if (this.dataLines.length > 0) {
      out.push({
        kind: 'malformed',
        reason: 'Stream ended with an incomplete SSE frame.',
        rawEvent: this.currentEvent,
      });
      this.resetFrame();
    }
    return out;
  }

  /** Track `(turn_id, seq, type)` tuples so replayed or duplicate events are applied once. */
  shouldEmit(event: AgentEvent): boolean {
    const key = `${event.turn_id}:${event.seq}:${event.type}`;
    if (this.seenKeys.has(key)) return false;
    this.seenKeys.add(key);
    return true;
  }

  private resetFrame() {
    this.currentId = null;
    this.currentEvent = null;
    this.dataLines = [];
    this.frameChars = 0;
  }

  private flushFrame(): SseParseNotification | null {
    if (this.dataLines.length === 0) {
      this.resetFrame();
      return null;
    }
    const rawData = this.dataLines.join('\n');
    const frameId = this.currentId;
    const frameEvent = this.currentEvent;
    this.resetFrame();

    const validated = validateAgentEvent(rawData, frameEvent);
    if (validated.kind !== 'event') return validated;
    if (!this.shouldEmit(validated.event)) return null;
    if (validated.event.type === 'done') {
      this.sawDone = true;
    }
    return { kind: 'event', event: validated.event, id: frameId };
  }

  private processLine(line: string, results: SseParseNotification[]) {
    if (line.length > MAX_SSE_LINE_CHARS) {
      throw new SseLimitError('SSE line exceeded maximum allowed length.');
    }
    if (line === '') {
      const frame = this.flushFrame();
      if (frame) results.push(frame);
      return;
    }
    if (line.startsWith(':')) {
      results.push({ kind: 'comment', value: line.slice(1).trim() });
      return;
    }
    const colonIdx = line.indexOf(':');
    const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
    let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1);
    if (value.startsWith(' ')) {
      value = value.slice(1);
    }
    if (field === 'event') {
      this.currentEvent = value;
    } else if (field === 'id') {
      this.currentId = value;
    } else if (field === 'data') {
      this.frameChars += value.length + 1;
      if (this.frameChars > MAX_SSE_FRAME_CHARS) {
        throw new SseLimitError('SSE frame exceeded maximum allowed size.');
      }
      this.dataLines.push(value);
    }
  }

  private drainLines(isFinal: boolean): SseParseNotification[] {
    const results: SseParseNotification[] = [];
    const text = this.buffer;
    this.buffer = '';
    if (!text) return results;

    let start = 0;
    for (let i = 0; i < text.length; i++) {
      const ch = text.charCodeAt(i);
      if (this.skipLeadingLf) {
        this.skipLeadingLf = false;
        if (ch === 10) {
          start = i + 1;
          continue;
        }
      }
      if (ch === 13 || ch === 10) {
        const line = text.slice(start, i);
        this.processLine(line, results);
        if (ch === 13) {
          if (i + 1 < text.length && text.charCodeAt(i + 1) === 10) {
            i += 1;
          } else {
            this.skipLeadingLf = true;
          }
        }
        start = i + 1;
      }
    }

    const remainder = text.slice(start);
    if (isFinal) {
      // Never fabricate a blank separator at EOF; only report truly incomplete lines.
      if (remainder.length > 0) {
        this.processLine(remainder, results);
        if (this.dataLines.length === 0) {
          results.push({
            kind: 'malformed',
            reason: 'Stream ended with an incomplete SSE line.',
            rawEvent: this.currentEvent,
          });
        }
      }
      return results;
    }

    if (remainder.length > MAX_SSE_LINE_CHARS) {
      throw new SseLimitError('SSE line exceeded maximum allowed length.');
    }
    this.buffer = remainder;
    return results;
  }
}
