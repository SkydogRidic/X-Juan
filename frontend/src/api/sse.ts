import { apiBase, ApiError, getToken } from './http';
import type { AskDone, AskPayload, Hit } from './types';

export interface SseEvent {
  event: string;
  data: string;
}

/**
 * 增量解析 text/event-stream 帧。
 * 支持 `event:` 与 `data:`（多行 data 用换行拼接），忽略注释与空行。
 */
export function createSseParser(onEvent: (ev: SseEvent) => void) {
  let buffer = '';

  const flushFrame = (frame: string) => {
    let event = 'message';
    const dataLines: string[] = [];
    for (const line of frame.split('\n')) {
      if (line.startsWith('event:')) event = line.slice(6).trim();
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''));
    }
    if (!dataLines.length) return;
    onEvent({ event, data: dataLines.join('\n') });
  };

  return {
    feed(chunk: string) {
      buffer += chunk.replace(/\r\n/g, '\n');
      let idx = buffer.indexOf('\n\n');
      while (idx >= 0) {
        const frame = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        if (frame.trim()) flushFrame(frame);
        idx = buffer.indexOf('\n\n');
      }
    },
    flush() {
      if (buffer.trim()) {
        const frame = buffer;
        buffer = '';
        if (frame.trim()) flushFrame(frame);
      }
    },
    get pending(): string {
      return buffer;
    },
  };
}

export interface AskStreamHandlers {
  onMeta?: (meta: { qa_id: number; session_id: string }) => void;
  onSearch?: (payload: { queries?: string[] }) => void;
  onReset?: () => void;
  onDelta?: (text: string) => void;
  onDone?: (done: AskDone) => void;
  onError?: (message: string) => void;
}

function tryParse(raw: string): unknown {
  try {
    return JSON.parse(raw);
  } catch {
    return raw;
  }
}

export async function streamAsk(
  payload: AskPayload,
  handlers: AskStreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const token = getToken();
  const res = await fetch(`${apiBase()}/api/public/ask/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(payload),
    signal,
  });

  if (!res.ok || !res.body) {
    let message = `问答服务暂时不可用（${res.status}）`;
    try {
      const text = await res.text();
      const data = JSON.parse(text) as { detail?: string };
      if (data.detail) message = data.detail;
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, message);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  const parser = createSseParser(({ event, data }) => {
    const parsed = tryParse(data);
    switch (event) {
      case 'meta':
        handlers.onMeta?.(parsed as { qa_id: number; session_id: string });
        break;
      case 'search':
        handlers.onSearch?.(parsed as { queries?: string[] });
        break;
      case 'reset':
        handlers.onReset?.();
        break;
      case 'delta':
        handlers.onDelta?.(typeof parsed === 'string' ? parsed : String((parsed as { text?: string }).text ?? ''));
        break;
      case 'done':
        handlers.onDone?.(parsed as AskDone);
        break;
      case 'error':
        handlers.onError?.(typeof parsed === 'string' ? parsed : String((parsed as { message?: string }).message ?? '生成失败'));
        break;
      default:
        break;
    }
  });

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      parser.feed(decoder.decode(value, { stream: true }));
    }
    parser.flush();
  } finally {
    try {
      reader.cancel();
    } catch {
      /* ignore */
    }
  }
}

export type { Hit, AskDone };
