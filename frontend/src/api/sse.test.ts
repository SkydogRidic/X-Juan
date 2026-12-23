import { describe, expect, it } from 'vitest';
import { createSseParser } from '../api/sse';
import type { SseEvent } from '../api/sse';

function collect(): { events: SseEvent[]; parser: ReturnType<typeof createSseParser> } {
  const events: SseEvent[] = [];
  const parser = createSseParser((event) => events.push(event));
  return { events, parser };
}

describe('createSseParser', () => {
  it('解析单个完整帧（event + data）', () => {
    const { events, parser } = collect();
    parser.feed('event: meta\ndata: {"qa_id":1,"session_id":"s"}\n\n');
    expect(events).toHaveLength(1);
    expect(events[0].event).toBe('meta');
    expect(JSON.parse(events[0].data)).toEqual({ qa_id: 1, session_id: 's' });
  });

  it('跨多次 feed 的粘包（帧被拆在两个 chunk）', () => {
    const { events, parser } = collect();
    parser.feed('event: delta\ndata: 你');
    expect(events).toHaveLength(0);
    parser.feed('好\n\n');
    expect(events).toHaveLength(1);
    expect(events[0].data).toBe('你好');
  });

  it('多行 data 用换行拼接', () => {
    const { events, parser } = collect();
    parser.feed('event: delta\ndata: 第一行\ndata: 第二行\n\n');
    expect(events[0].data).toBe('第一行\n第二行');
  });

  it('一次 feed 中的多个帧按顺序解析', () => {
    const { events, parser } = collect();
    parser.feed('event: search\ndata: {"queries":["a"]}\n\nevent: delta\ndata: 答\n\nevent: done\ndata: {"qa_id":1}\n\n');
    expect(events.map((event) => event.event)).toEqual(['search', 'delta', 'done']);
    expect(events[1].data).toBe('答');
  });

  it('CRLF 换行与注释行被忽略', () => {
    const { events, parser } = collect();
    parser.feed(': keep-alive\r\nevent: delta\r\ndata: 嗯\r\n\r\n');
    expect(events).toHaveLength(1);
    expect(events[0].data).toBe('嗯');
  });

  it('没有 data 的帧被丢弃', () => {
    const { events, parser } = collect();
    parser.feed('event: delta\n\n');
    expect(events).toHaveLength(0);
  });

  it('flush 处理没有结尾空行的残留帧', () => {
    const { events, parser } = collect();
    parser.feed('event: error\ndata: {"message":"炸了"}');
    expect(events).toHaveLength(0);
    parser.flush();
    expect(events).toHaveLength(1);
    expect(events[0].event).toBe('error');
  });

  it('保留未完成帧的 pending 内容', () => {
    const { parser } = collect();
    parser.feed('event: delta\ndata: 半');
    expect(parser.pending).toContain('data: 半');
  });
});
