const EMOTION_LABELS: Record<string, string> = {
  happy: '开心',
  sad: '难过',
  angry: '生气',
  surprised: '惊讶',
  fearful: '害怕',
  disgusted: '厌恶',
  neutral: '平静',
};

export function emotionLabel(emotion?: string | null): string {
  if (!emotion) return '平静';
  return EMOTION_LABELS[emotion] ?? emotion;
}

export function formatDate(value?: string | null): string {
  if (!value) return '—';
  return value.replace('T', ' ').slice(0, 16);
}

export function formatBytes(bytes?: number | null): string {
  if (!bytes) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function formatPercent(value?: number | null): string {
  if (value === null || value === undefined) return '—';
  return `${(value * 100).toFixed(0)}%`;
}

export function formatNumber(value?: number | null): string {
  if (value === null || value === undefined) return '—';
  return value.toLocaleString('zh-CN');
}

export interface AnswerPart {
  type: 'text' | 'cite';
  text?: string;
  index?: number;
}

/** 把 `…[1]…` 引用标记拆成可点击的角标。 */
export function splitCitations(answer: string): AnswerPart[] {
  const parts: AnswerPart[] = [];
  const re = /\[(\d{1,2})\]/g;
  let last = 0;
  let match: RegExpExecArray | null;
  while ((match = re.exec(answer)) !== null) {
    if (match.index > last) parts.push({ type: 'text', text: answer.slice(last, match.index) });
    parts.push({ type: 'cite', index: Number(match[1]) });
    last = match.index + match[0].length;
  }
  if (last < answer.length) parts.push({ type: 'text', text: answer.slice(last) });
  return parts;
}

export const ROUTE_TAGS = ['历史文化', '自然风光', '打卡摄影', '亲子', '艺术建筑', '休闲禅意', '演艺表演'];

export function routeTagLabel(tag: string): string {
  return tag || '综合';
}

export function statusLabel(status?: string | null): string {
  const map: Record<string, string> = {
    approved: '已发布',
    pending: '待审核',
    offline: '已下线',
    active: '生效中',
    idle: '待机',
    listening: '聆听中',
    thinking: '思考中',
    speaking: '讲解中',
    ready: '就绪',
    running: '进行中',
    done: '已完成',
    failed: '失败',
    success: '成功',
    paused: '已暂停',
    finished: '已结束',
    locked: '已锁定',
  };
  if (!status) return '—';
  return map[status] ?? status;
}

export function taskStatusClass(status?: string | null): string {
  if (status === 'failed') return 'bad';
  if (status === 'done' || status === 'success' || status === 'active' || status === 'approved') return 'ok';
  return '';
}
