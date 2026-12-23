import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { publicApi } from '../api/endpoints';
import type { LocateResult } from '../api/types';
import { useApi } from '../lib/hooks';
import { formatPercent } from '../lib/format';
import { useVisitor } from './VisitorContext';
import { useToast } from '../components/Toast';
import { EmptyState } from '../components/States';

type Mode = 'auto' | 'qr' | 'manual' | 'route';

const MODES: { key: Mode; label: string; hint: string }[] = [
  { key: 'auto', label: '自动定位', hint: '演示模式：按当前场景回退到首个解说点' },
  { key: 'qr', label: '扫码定位', hint: '输入解说牌上的二维码内容' },
  { key: 'manual', label: '手动选择', hint: '从解说点列表中选择' },
  { key: 'route', label: '按路线定位', hint: '输入路线 ID，返回当前站点' },
];

export function Locate() {
  const { scene, sessionId } = useVisitor();
  const navigate = useNavigate();
  const { toast } = useToast();
  const { data: attractions } = useApi(() => (scene ? publicApi.attractions(scene.id) : Promise.resolve([])), [scene?.id]);

  const [mode, setMode] = useState<Mode>('auto');
  const [code, setCode] = useState('');
  const [attractionId, setAttractionId] = useState('');
  const [routeId, setRouteId] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<LocateResult | null>(null);

  const modeMeta = useMemo(() => MODES.find((item) => item.key === mode) ?? MODES[0], [mode]);

  const submit = async () => {
    if (!scene) return;
    if (mode === 'qr' && !code.trim()) {
      toast('先填写二维码内容', 'error');
      return;
    }
    if (mode === 'manual' && !attractionId) {
      toast('先选择一个解说点', 'error');
      return;
    }
    if (mode === 'route' && !routeId.trim()) {
      toast('先填写路线 ID', 'error');
      return;
    }
    setBusy(true);
    try {
      const res = await publicApi.locate({
        area_id: scene.id,
        mode,
        attraction_id: mode === 'manual' ? attractionId : null,
        code: mode === 'qr' ? code.trim() : null,
        route_id: mode === 'route' ? routeId.trim() : null,
      });
      setResult(res);
      if (res.attraction) toast(`定位成功：${res.attraction.name}`);
      else toast(res.message || '未能识别当前位置', 'error');
    } catch (err) {
      toast(err instanceof Error ? err.message : '定位失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>我在哪里</h1>
          <p>{scene ? `${scene.name} · 会话 ${sessionId.slice(0, 8)}` : '选择场景后可定位'}</p>
        </div>
      </div>

      <div className="locate-grid">
        <div className="card form-card">
          <div className="field">
            <label>定位方式</label>
            <div className="tag-picker">
              {MODES.map((item) => (
                <label key={item.key} className={mode === item.key ? 'on' : ''}>
                  <input
                    type="radio"
                    name="locate-mode"
                    checked={mode === item.key}
                    onChange={() => {
                      setMode(item.key);
                      setResult(null);
                    }}
                  />
                  {item.label}
                </label>
              ))}
            </div>
            <span className="field-hint">{modeMeta.hint}</span>
          </div>

          {mode === 'qr' && (
            <div className="field">
              <label>二维码内容</label>
              <input className="input" value={code} placeholder="例如 POI-XIANGFA" maxLength={200} onChange={(e) => setCode(e.target.value)} />
            </div>
          )}

          {mode === 'manual' && (
            <div className="field">
              <label>选择解说点</label>
              <select className="select" value={attractionId} onChange={(e) => setAttractionId(e.target.value)}>
                <option value="">请选择…</option>
                {(attractions ?? []).map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </select>
            </div>
          )}

          {mode === 'route' && (
            <div className="field">
              <label>路线 ID</label>
              <input className="input" value={routeId} placeholder="route_xxxxxxxx" onChange={(e) => setRouteId(e.target.value)} />
              <span className="field-hint">可在「路线」页选择路线后复制。</span>
            </div>
          )}

          <button type="button" className="btn btn-primary" disabled={busy || !scene} onClick={submit}>
            {busy ? '定位中…' : '开始定位'}
          </button>
        </div>

        <div>
          {result?.attraction ? (
            <div className="card" style={{ padding: 22, display: 'grid', gap: 12 }}>
              <span className="chip">当前位置 · 置信度 {formatPercent(result.confidence)}</span>
              <h2 style={{ fontSize: 24 }}>{result.attraction.name}</h2>
              <p style={{ color: 'var(--muted)', fontSize: 14 }}>{result.message}</p>
              <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => navigate(`/visitor/poi/${encodeURIComponent(result.attraction!.id)}`)}
                >
                  查看解说点
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={() => navigate(`/visitor/chat?q=${encodeURIComponent(`我现在在「${result.attraction!.name}」，请给我讲解一下。`)}`)}
                >
                  让讲解员讲
                </button>
              </div>
            </div>
          ) : result ? (
            <div className="card" style={{ padding: 22 }}>
              <h3 style={{ fontSize: 16 }}>暂时没定位到</h3>
              <p style={{ color: 'var(--muted)', marginTop: 6 }}>{result.message || '试试扫码或手动选择解说点。'}</p>
            </div>
          ) : (
            <EmptyState title="还没有定位结果" hint="选择定位方式并开始，结果会显示在这里。" />
          )}
        </div>
      </div>
    </div>
  );
}
