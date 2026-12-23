import { useMemo, useRef, useState } from 'react';
import { adminApi } from '../api/endpoints';
import type { AdminChunk, AdminDoc, SearchTestResult } from '../api/types';
import { Modal } from '../components/Modal';
import { EmptyState, ErrorState, Loading } from '../components/States';
import { useToast } from '../components/Toast';
import { useApi } from '../lib/hooks';
import { formatBytes, formatDate, formatNumber } from '../lib/format';

type Tab = 'docs' | 'search' | 'feedback';

interface FeedbackRow {
  id: number;
  qa_id: number;
  content: string;
  status: string;
  note?: string;
  created_at: string;
  question?: string;
  answer?: string;
}

const STATUS_LABEL: Record<string, string> = { approved: '已发布', pending: '待审核', offline: '已下线', resolved: '已解决', rejected: '已驳回' };

export function Knowledge() {
  const { toast } = useToast();
  const [tab, setTab] = useState<Tab>('docs');
  const meta = useApi(() => adminApi.meta(), []);
  const areas = useApi(() => adminApi.areas(), []);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div className="tabs">
        <button type="button" className={tab === 'docs' ? 'active' : ''} onClick={() => setTab('docs')}>
          文档与知识块
        </button>
        <button type="button" className={tab === 'search' ? 'active' : ''} onClick={() => setTab('search')}>
          检索测试
        </button>
        <button type="button" className={tab === 'feedback' ? 'active' : ''} onClick={() => setTab('feedback')}>
          用户反馈
        </button>
      </div>

      {tab === 'docs' && <DocsTab areas={areas.data ?? []} meta={meta.data} onToast={toast} />}
      {tab === 'search' && <SearchTab areas={areas.data ?? []} onToast={toast} />}
      {tab === 'feedback' && <FeedbackTab onToast={toast} />}
    </div>
  );
}

function DocsTab({ areas, meta, onToast }: { areas: { id: string; name: string }[]; meta: import('../api/types').MetaInfo | null; onToast: (text: string, kind?: 'info' | 'error') => void }) {
  const [areaId, setAreaId] = useState('');
  const [status, setStatus] = useState('');
  const [q, setQ] = useState('');
  const docs = useApi(() => adminApi.docs({ area_id: areaId || undefined, status: status || undefined, q: q || undefined }), [areaId, status, q]);

  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadForm, setUploadForm] = useState({ area_id: '', doc_type: 'guide', note: '' });
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);

  const [selectedDoc, setSelectedDoc] = useState<AdminDoc | null>(null);
  const [rechunkDoc, setRechunkDoc] = useState<AdminDoc | null>(null);

  const upload = async () => {
    if (!file || !uploadForm.area_id) {
      onToast('请选择文件与景区', 'error');
      return;
    }
    const form = new FormData();
    form.append('file', file);
    form.append('area_id', uploadForm.area_id);
    form.append('doc_type', uploadForm.doc_type);
    if (uploadForm.note) form.append('note', uploadForm.note);
    setBusy(true);
    try {
      await adminApi.uploadDoc(form);
      onToast('文档已上传，等待切块与审核');
      setUploadOpen(false);
      setFile(null);
      docs.reload();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '上传失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="toolbar">
        <select className="admin-select" style={{ width: 190 }} value={areaId} onChange={(event) => setAreaId(event.target.value)}>
          <option value="">全部景区</option>
          {areas.map((area) => (
            <option key={area.id} value={area.id}>
              {area.name}
            </option>
          ))}
        </select>
        <select className="admin-select" style={{ width: 140 }} value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="">全部状态</option>
          <option value="approved">已发布</option>
          <option value="pending">待审核</option>
          <option value="offline">已下线</option>
        </select>
        <input className="admin-input" style={{ width: 240 }} placeholder="按文档名搜索" value={q} onChange={(event) => setQ(event.target.value)} />
        <span className="grow" />
        <button type="button" className="admin-btn primary" onClick={() => setUploadOpen(true)}>
          ＋ 上传文档
        </button>
      </div>

      <div className="admin-card" style={{ padding: 0 }}>
        {docs.loading && !docs.data ? (
          <Loading label="正在加载文档…" />
        ) : docs.error ? (
          <ErrorState message={docs.error} onRetry={docs.reload} />
        ) : !(docs.data ?? []).length ? (
          <EmptyState title="还没有文档" hint="支持 txt / md / pdf / docx / xlsx / json / csv 等格式。" />
        ) : (
          <table className="admin-table">
            <thead>
              <tr>
                <th>文档</th>
                <th>景区</th>
                <th>类型</th>
                <th>状态</th>
                <th>知识块</th>
                <th>大小</th>
                <th>上传时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {(docs.data ?? []).map((doc) => (
                <tr key={doc.id}>
                  <td>
                    <div style={{ fontWeight: 600 }}>{doc.name}</div>
                    <div style={{ fontSize: 11.5, color: '#7e93ae' }}>{doc.chunking_version || '—'}</div>
                  </td>
                  <td>{doc.area_name ?? doc.area_id}</td>
                  <td>{doc.doc_type}</td>
                  <td>
                    <span className={`chip ${doc.status === 'approved' ? '' : doc.status === 'pending' ? 'gold' : 'muted'}`}>{STATUS_LABEL[doc.status] ?? doc.status}</span>
                  </td>
                  <td className="num">{doc.chunk_count}</td>
                  <td className="num">{formatBytes(doc.file_size)}</td>
                  <td>{formatDate(doc.uploaded_at)}</td>
                  <td>
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                      <button type="button" className="admin-btn admin-btn-sm" onClick={() => setSelectedDoc(doc)}>
                        切片
                      </button>
                      <button type="button" className="admin-btn admin-btn-sm" onClick={() => setRechunkDoc(doc)}>
                        重切
                      </button>
                      <button
                        type="button"
                        className="admin-btn admin-btn-sm danger"
                        onClick={async () => {
                          if (!window.confirm(`删除文档「${doc.name}」？其知识块将一并下线。`)) return;
                          try {
                            await adminApi.deleteDoc(doc.id);
                            onToast('文档已删除');
                            docs.reload();
                          } catch (err) {
                            onToast(err instanceof Error ? err.message : '删除失败', 'error');
                          }
                        }}
                      >
                        删除
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <Modal
        open={uploadOpen}
        title="上传知识文档"
        sub="上传后自动切块，默认进入待审核队列。"
        onClose={() => setUploadOpen(false)}
        actions={
          <>
            <button type="button" className="admin-btn" onClick={() => setUploadOpen(false)}>
              取消
            </button>
            <button type="button" className="admin-btn primary" disabled={busy} onClick={() => void upload()}>
              {busy ? '上传中…' : '上传并切块'}
            </button>
          </>
        }
      >
        <div style={{ display: 'grid', gap: 12 }}>
          <div>
            <label className="admin-label">选择文件</label>
            <input
              className="admin-input"
              type="file"
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
              accept=".txt,.md,.pdf,.docx,.xlsx,.xls,.json,.csv,.html"
            />
          </div>
          <div>
            <label className="admin-label">归属景区</label>
            <select className="admin-select" value={uploadForm.area_id} onChange={(event) => setUploadForm((prev) => ({ ...prev, area_id: event.target.value }))}>
              <option value="">请选择…</option>
              {areas.map((area) => (
                <option key={area.id} value={area.id}>
                  {area.name}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="admin-label">文档类型</label>
            <select className="admin-select" value={uploadForm.doc_type} onChange={(event) => setUploadForm((prev) => ({ ...prev, doc_type: event.target.value }))}>
              {(meta?.doc_types ?? ['guide']).map((type) => (
                <option key={type} value={type}>
                  {type}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="admin-label">备注</label>
            <input className="admin-input" value={uploadForm.note} onChange={(event) => setUploadForm((prev) => ({ ...prev, note: event.target.value }))} />
          </div>
        </div>
      </Modal>

      {selectedDoc && <ChunksModal doc={selectedDoc} onClose={() => setSelectedDoc(null)} onToast={onToast} />}
      {rechunkDoc && (
        <RechunkModal doc={rechunkDoc} defaults={meta?.chunk_defaults} strategies={meta?.strategies ?? []} onClose={() => setRechunkDoc(null)} onToast={onToast} onDone={() => docs.reload()} />
      )}
    </div>
  );
}

function ChunksModal({ doc, onClose, onToast }: { doc: AdminDoc; onClose: () => void; onToast: (text: string, kind?: 'info' | 'error') => void }) {
  const chunks = useApi(() => adminApi.docChunks(doc.id, 200, 0), [doc.id]);
  const [checked, setChecked] = useState<number[]>([]);
  const [editing, setEditing] = useState<AdminChunk | null>(null);
  const [editTitle, setEditTitle] = useState('');
  const [editContent, setEditContent] = useState('');

  const toggle = (chunkId: number) => {
    setChecked((prev) => (prev.includes(chunkId) ? prev.filter((id) => id !== chunkId) : [...prev, chunkId]));
  };

  const batch = async (status: string) => {
    if (!checked.length) return;
    try {
      await adminApi.batchChunks(checked, status);
      onToast(`已批量${status === 'approved' ? '发布' : status === 'offline' ? '下线' : '更新'} ${checked.length} 个知识块`);
      setChecked([]);
      chunks.reload();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '批量操作失败', 'error');
    }
  };

  const openEdit = (chunk: AdminChunk) => {
    setEditing(chunk);
    setEditTitle(chunk.title);
    setEditContent(chunk.content);
  };

  const saveEdit = async () => {
    if (!editing) return;
    try {
      await adminApi.patchChunk(editing.id, { title: editTitle, content: editContent, status: editing.status });
      onToast('知识块已保存');
      setEditing(null);
      chunks.reload();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '保存失败', 'error');
    }
  };

  return (
    <Modal open title={`知识块 · ${doc.name}`} sub={`共 ${chunks.data?.length ?? 0} 个切片（最多展示 200 个）`} onClose={onClose} wide>
      <div className="toolbar" style={{ marginBottom: 12 }}>
        <button type="button" className="admin-btn admin-btn-sm" onClick={() => setChecked((chunks.data ?? []).map((chunk) => chunk.id))}>
          全选
        </button>
        <button type="button" className="admin-btn admin-btn-sm primary" disabled={!checked.length} onClick={() => void batch('approved')}>
          批量发布
        </button>
        <button type="button" className="admin-btn admin-btn-sm danger" disabled={!checked.length} onClick={() => void batch('offline')}>
          批量下线
        </button>
        <span className="grow" />
        <span style={{ fontSize: 12, color: '#7e93ae' }}>已选 {checked.length}</span>
      </div>
      {chunks.loading ? (
        <Loading />
      ) : (
        <div style={{ display: 'grid', gap: 8, maxHeight: '52vh', overflow: 'auto' }}>
          {(chunks.data ?? []).map((chunk) => (
            <div key={chunk.id} className="admin-card" style={{ padding: 12, display: 'grid', gap: 6 }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <input type="checkbox" checked={checked.includes(chunk.id)} onChange={() => toggle(chunk.id)} />
                <b style={{ fontSize: 13 }}>#{chunk.seq}</b>
                <span style={{ flex: 1, fontSize: 13 }}>{chunk.title || '（无标题）'}</span>
                <span className={`chip ${chunk.status === 'approved' ? '' : chunk.status === 'pending' ? 'gold' : 'muted'}`}>{STATUS_LABEL[chunk.status] ?? chunk.status}</span>
                <span style={{ fontSize: 11, color: '#7e93ae' }}>{chunk.char_count} 字</span>
                <button type="button" className="admin-btn admin-btn-sm" onClick={() => openEdit(chunk)}>
                  编辑
                </button>
              </div>
              <p style={{ fontSize: 12, color: '#7e93ae', whiteSpace: 'pre-wrap', maxHeight: 72, overflow: 'hidden' }}>{chunk.content}</p>
            </div>
          ))}
          {!(chunks.data ?? []).length && <EmptyState title="没有切片" hint="可以尝试重新切片。" />}
        </div>
      )}

      {editing && (
        <Modal
          open
          title="编辑知识块"
          onClose={() => setEditing(null)}
          actions={
            <>
              <button type="button" className="admin-btn" onClick={() => setEditing(null)}>
                取消
              </button>
              <button type="button" className="admin-btn primary" onClick={() => void saveEdit()}>
                保存
              </button>
            </>
          }
        >
          <div style={{ display: 'grid', gap: 10 }}>
            <div>
              <label className="admin-label">标题</label>
              <input className="admin-input" value={editTitle} onChange={(event) => setEditTitle(event.target.value)} />
            </div>
            <div>
              <label className="admin-label">内容</label>
              <textarea className="admin-textarea" value={editContent} onChange={(event) => setEditContent(event.target.value)} />
            </div>
            <div>
              <label className="admin-label">状态</label>
              <select className="admin-select" value={editing.status} onChange={(event) => setEditing({ ...editing, status: event.target.value })}>
                <option value="pending">待审核</option>
                <option value="approved">已发布</option>
                <option value="offline">已下线</option>
              </select>
            </div>
          </div>
        </Modal>
      )}
    </Modal>
  );
}

function RechunkModal({
  doc,
  defaults,
  strategies,
  onClose,
  onToast,
  onDone,
}: {
  doc: AdminDoc;
  defaults?: { strategy: string; max_chars: number; pair_sentences: boolean };
  strategies: { key: string; name: string }[];
  onClose: () => void;
  onToast: (text: string, kind?: 'info' | 'error') => void;
  onDone: () => void;
}) {
  const [strategy, setStrategy] = useState(defaults?.strategy ?? 'parent_child');
  const [maxChars, setMaxChars] = useState(defaults?.max_chars ?? 500);
  const [pairSentences, setPairSentences] = useState(defaults?.pair_sentences ?? true);
  const [activate, setActivate] = useState(true);
  const [busy, setBusy] = useState(false);

  const run = async () => {
    setBusy(true);
    try {
      await adminApi.rechunkDoc(doc.id, { strategy, max_chars: maxChars, pair_sentences: pairSentences, activate });
      onToast('已提交重新切片，生成新版本');
      onDone();
      onClose();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '重新切片失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open
      title={`重新切片 · ${doc.name}`}
      sub="会生成新的切片版本；激活后替换线上版本。"
      onClose={onClose}
      actions={
        <>
          <button type="button" className="admin-btn" onClick={onClose}>
            取消
          </button>
          <button type="button" className="admin-btn primary" disabled={busy} onClick={() => void run()}>
            {busy ? '处理中…' : '开始重新切片'}
          </button>
        </>
      }
    >
      <div style={{ display: 'grid', gap: 12 }}>
        <div>
          <label className="admin-label">切片策略</label>
          <select className="admin-select" value={strategy} onChange={(event) => setStrategy(event.target.value)}>
            {(strategies.length ? strategies : [{ key: 'parent_child', name: '父子切片' }]).map((item) => (
              <option key={item.key} value={item.key}>
                {item.name}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="admin-label">单片最大字数</label>
          <input className="admin-input" type="number" min={100} max={4000} value={maxChars} onChange={(event) => setMaxChars(Number(event.target.value))} />
        </div>
        <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 13 }}>
          <input type="checkbox" checked={pairSentences} onChange={(event) => setPairSentences(event.target.checked)} />
          句子配对分块
        </label>
        <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 13 }}>
          <input type="checkbox" checked={activate} onChange={(event) => setActivate(event.target.checked)} />
          生成后立即激活
        </label>
      </div>
    </Modal>
  );
}

function SearchTab({ areas, onToast }: { areas: { id: string; name: string }[]; onToast: (text: string, kind?: 'info' | 'error') => void }) {
  const [areaId, setAreaId] = useState('');
  const [q, setQ] = useState('');
  const [topK, setTopK] = useState(5);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<SearchTestResult | null>(null);
  const runRef = useRef(0);

  const run = async () => {
    if (!areaId || !q.trim()) {
      onToast('请选择景区并输入问题', 'error');
      return;
    }
    const stamp = ++runRef.current;
    setBusy(true);
    try {
      const res = await adminApi.searchTest(areaId, q.trim(), topK);
      if (runRef.current === stamp) setResult(res);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '检索失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'grid', gap: 14 }}>
      <div className="admin-card">
        <div className="toolbar">
          <select className="admin-select" style={{ width: 190 }} value={areaId} onChange={(event) => setAreaId(event.target.value)}>
            <option value="">选择景区…</option>
            {areas.map((area) => (
              <option key={area.id} value={area.id}>
                {area.name}
              </option>
            ))}
          </select>
          <input className="admin-input" style={{ flex: 1, minWidth: 220 }} placeholder="输入一个游客可能会问的问题" value={q} onChange={(event) => setQ(event.target.value)} onKeyDown={(event) => event.key === 'Enter' && void run()} />
          <select className="admin-select" style={{ width: 100 }} value={topK} onChange={(event) => setTopK(Number(event.target.value))}>
            {[3, 5, 8, 10].map((value) => (
              <option key={value} value={value}>
                Top {value}
              </option>
            ))}
          </select>
          <button type="button" className="admin-btn primary" disabled={busy} onClick={() => void run()}>
            {busy ? '检索中…' : '测试检索'}
          </button>
        </div>
      </div>

      {result ? (
        <div className="admin-card">
          <h2>
            命中 {result.hits.length} 条 · {result.took_ms}ms
          </h2>
          <div style={{ display: 'grid', gap: 10, marginTop: 12 }}>
            {result.hits.map((hit) => (
              <div key={hit.chunk_id} className="admin-card" style={{ padding: 12 }}>
                <div style={{ display: 'flex', gap: 10, alignItems: 'baseline', flexWrap: 'wrap' }}>
                  <b style={{ fontSize: 13 }}>{hit.title || `知识块 #${hit.chunk_id}`}</b>
                  <span className="chip dark">score {hit.score?.toFixed(3)}</span>
                  {hit.strategy && <span className="chip">{hit.strategy}</span>}
                  <span style={{ fontSize: 11.5, color: '#7e93ae' }}>
                    {hit.doc_name} · 语义 {hit.semantic?.toFixed(3)} · 关键词 {hit.keyword?.toFixed(3)}
                  </span>
                </div>
                <p style={{ fontSize: 12.5, color: '#9fb2c9', marginTop: 6, whiteSpace: 'pre-wrap' }}>{hit.parent_text || hit.content || ''}</p>
              </div>
            ))}
            {!result.hits.length && <EmptyState title="没有命中" hint="检查文档是否已发布、是否绑定了景区。" />}
          </div>
        </div>
      ) : (
        <EmptyState title="用问题检验检索质量" hint="这里不会调用大模型，便于定位召回问题。" />
      )}
    </div>
  );
}

function FeedbackTab({ onToast }: { onToast: (text: string, kind?: 'info' | 'error') => void }) {
  const [status, setStatus] = useState('pending');
  const list = useApi(() => adminApi.feedback(status || undefined, 100), [status]);
  const [resolving, setResolving] = useState<FeedbackRow | null>(null);
  const [note, setNote] = useState('');
  const rows = (list.data ?? []) as unknown as FeedbackRow[];

  const resolve = async (row: FeedbackRow, next: string) => {
    try {
      await adminApi.patchFeedback(row.id, { status: next, note });
      onToast(next === 'resolved' ? '已标记解决' : '已驳回');
      setResolving(null);
      setNote('');
      list.reload();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '操作失败', 'error');
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="toolbar">
        <select className="admin-select" style={{ width: 150 }} value={status} onChange={(event) => setStatus(event.target.value)}>
          <option value="pending">待处理</option>
          <option value="resolved">已解决</option>
          <option value="rejected">已驳回</option>
          <option value="">全部</option>
        </select>
        <span className="sub" style={{ fontSize: 12 }}>
          用户对回答的纠错与反馈，处理后进入报告闭环。
        </span>
      </div>

      <div className="admin-card" style={{ padding: 0 }}>
        {list.loading && !list.data ? (
          <Loading />
        ) : !rows.length ? (
          <EmptyState title="没有反馈" hint="游客在对话里点「不准确」并提交纠错时会出现在这里。" />
        ) : (
          <table className="admin-table">
            <thead>
              <tr>
                <th>问题</th>
                <th>反馈内容</th>
                <th>状态</th>
                <th>时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.id}>
                  <td style={{ maxWidth: 280 }}>{row.question || `qa#${row.qa_id}`}</td>
                  <td style={{ maxWidth: 360 }}>
                    <div style={{ fontSize: 12.5 }}>{row.content}</div>
                    {row.note ? <div style={{ fontSize: 11.5, color: '#7e93ae', marginTop: 4 }}>备注：{row.note}</div> : null}
                  </td>
                  <td>
                    <span className={`chip ${row.status === 'resolved' ? '' : row.status === 'rejected' ? 'muted' : 'gold'}`}>{STATUS_LABEL[row.status] ?? row.status}</span>
                  </td>
                  <td>{formatDate(row.created_at)}</td>
                  <td>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <button type="button" className="admin-btn admin-btn-sm primary" onClick={() => setResolving(row)}>
                        处理
                      </button>
                      {row.status === 'pending' && (
                        <button type="button" className="admin-btn admin-btn-sm danger" onClick={() => void resolve(row, 'rejected')}>
                          驳回
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <Modal
        open={!!resolving}
        title="处理用户反馈"
        sub={resolving ? `qa#${resolving.qa_id} · ${resolving.question ?? ''}` : ''}
        onClose={() => setResolving(null)}
        actions={
          <>
            <button type="button" className="admin-btn" onClick={() => setResolving(null)}>
              取消
            </button>
            <button type="button" className="admin-btn primary" disabled={!resolving} onClick={() => resolving && void resolve(resolving, 'resolved')}>
              标记已解决
            </button>
          </>
        }
      >
        <div style={{ display: 'grid', gap: 10 }}>
          <p style={{ fontSize: 13, color: '#9fb2c9' }}>{resolving?.content}</p>
          {resolving?.answer ? <p style={{ fontSize: 12, color: '#7e93ae' }}>原回答：{resolving.answer}</p> : null}
          <div>
            <label className="admin-label">处理备注</label>
            <textarea className="admin-textarea" style={{ minHeight: 90 }} value={note} onChange={(event) => setNote(event.target.value)} placeholder="改进了哪个知识块 / 为什么驳回" />
          </div>
        </div>
      </Modal>
    </div>
  );
}
