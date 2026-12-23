import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { publicApi } from '../api/endpoints';
import type { Narration, ProgressResult, RoutePlan } from '../api/types';
import { useVisitor } from './VisitorContext';
import { useToast } from '../components/Toast';
import { EmptyState, Loading } from '../components/States';
import { ROUTE_TAGS } from '../lib/format';

const DURATIONS = [90, 120, 180, 300, 480];

const PACE_LABELS: Record<string, string> = {
  relaxed: '悠闲慢逛',
  normal: '正常节奏',
  fast: '高效打卡',
};

export function RoutePlanPage() {
  const { scene } = useVisitor();
  const navigate = useNavigate();
  const { toast } = useToast();

  const [duration, setDuration] = useState(180);
  const [pace, setPace] = useState('normal');
  const [interests, setInterests] = useState<string[]>(['历史文化']);
  const [routes, setRoutes] = useState<RoutePlan[] | null>(null);
  const [chosen, setChosen] = useState<RoutePlan | null>(null);
  const [station, setStation] = useState<Narration | null>(null);
  const [busy, setBusy] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [started, setStarted] = useState(false);

  const toggleInterest = (tag: string) => {
    setInterests((prev) => (prev.includes(tag) ? prev.filter((item) => item !== tag) : [...prev, tag]));
  };

  const recommend = async () => {
    if (!scene) return;
    setBusy(true);
    try {
      const res = await publicApi.recommend({ area_id: scene.id, duration_min: duration, pace, interests });
      setRoutes(res.routes);
      setChosen(null);
      setStation(null);
      setPlaying(false);
      setStarted(false);
      if (!res.routes.length) toast('没有匹配到路线，试试放宽偏好', 'error');
    } catch (err) {
      toast(err instanceof Error ? err.message : '推荐失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  const select = async (route: RoutePlan) => {
    setBusy(true);
    try {
      const res = await publicApi.selectRoute(route.id);
      setChosen(res.route);
      setPlaying(false);
      setStarted(false);
      try {
        const narration = await publicApi.narration(route.id);
        setStation(narration);
      } catch {
        setStation(null);
      }
      toast(`已选择「${res.route.title}」`);
    } catch (err) {
      toast(err instanceof Error ? err.message : '选择路线失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  const applyProgress = (res: ProgressResult) => {
    setStation(res.station);
    setChosen((prev) =>
      prev ? { ...prev, current_index: res.current_index, narration_state: res.state, status: res.status } : prev,
    );
    setPlaying(res.play);
  };

  const progress = async (action: string, index?: number) => {
    if (!chosen) return;
    try {
      const res = await publicApi.progress(chosen.id, action, index);
      applyProgress(res);
    } catch (err) {
      toast(err instanceof Error ? err.message : '讲解控制失败', 'error');
    }
  };

  const togglePlay = () => {
    if (playing) {
      progress('pause');
      return;
    }
    progress(started ? 'resume' : 'start');
    setStarted(true);
  };

  if (!scene) return null;

  const currentIndex = chosen?.current_index ?? 0;
  const currentStop = station ? { name: station.name, text: station.text, citations: station.citations } : null;

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>路线规划</h1>
          <p>{scene.name} · 告诉讲解员你有多少时间，会推荐讲得完、看得好的路线。</p>
        </div>
      </div>

      <div className="route-layout">
        <div className="card form-card">
          <div className="field">
            <label>游览时长</label>
            <select className="select" value={duration} onChange={(e) => setDuration(Number(e.target.value))}>
              {DURATIONS.map((item) => (
                <option key={item} value={item}>
                  {item} 分钟
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label>游览节奏</label>
            <div className="tag-picker">
              {Object.entries(PACE_LABELS).map(([key, label]) => (
                <label key={key} className={pace === key ? 'on' : ''}>
                  <input type="radio" name="pace" checked={pace === key} onChange={() => setPace(key)} />
                  {label}
                </label>
              ))}
            </div>
          </div>
          <div className="field">
            <label>兴趣偏好</label>
            <div className="tag-picker">
              {ROUTE_TAGS.map((tag) => (
                <label key={tag} className={interests.includes(tag) ? 'on' : ''}>
                  <input type="checkbox" checked={interests.includes(tag)} onChange={() => toggleInterest(tag)} />
                  {tag}
                </label>
              ))}
            </div>
            <span className="field-hint">可多选，0 个也可以。</span>
          </div>
          <button type="button" className="btn btn-primary" disabled={busy} onClick={recommend}>
            {busy ? '正在规划…' : '生成推荐路线'}
          </button>
        </div>

        <div style={{ display: 'grid', gap: 14 }}>
          {routes === null ? (
            <EmptyState title="还没有推荐结果" hint="设置偏好后点击「生成推荐路线」。" />
          ) : routes.length === 0 ? (
            <EmptyState title="没有匹配的路线" hint="放宽时长或减少兴趣偏好再试试。" />
          ) : (
            routes.map((route) => (
              <div className="card route-card" key={route.id}>
                <header>
                  <div>
                    <h3>{route.title}</h3>
                    <div className="route-meta">
                      <span className="chip">{route.total_minutes} 分钟</span>
                      <span>{route.tags}</span>
                      <span>{route.stops.length} 站</span>
                    </div>
                  </div>
                  <button
                    type="button"
                    className={`btn btn-sm ${chosen?.id === route.id ? 'btn-ghost' : 'btn-primary'}`}
                    disabled={busy}
                    onClick={() => select(route)}
                  >
                    {chosen?.id === route.id ? '已选择' : '选择这条'}
                  </button>
                </header>
                <div className="stops">
                  {route.stops.map((stop) => (
                    <div className={`stop ${chosen?.id === route.id && stop.order === currentIndex + 1 ? 'current' : ''}`} key={`${route.id}-${stop.order}`}>
                      <div className="stop-index">{stop.order}</div>
                      <div>
                        <h4>{stop.name}</h4>
                        <p>{stop.reason || stop.narration_focus}</p>
                      </div>
                      <span className="stay">{stop.stay_min} 分钟</span>
                    </div>
                  ))}
                </div>
              </div>
            ))
          )}
        </div>
      </div>

      {chosen && (
        <div className="card" style={{ marginTop: 20, padding: 20, display: 'grid', gap: 14 }}>
          <div className="page-head" style={{ marginBottom: 0 }}>
            <div>
              <h2 style={{ fontSize: 18 }}>讲解播放器 · {chosen.title}</h2>
              <p style={{ marginTop: 4 }}>
                {chosen.status === 'finished' ? '已结束' : playing ? '讲解中' : '已暂停'} · 第 {currentIndex + 1} 站 / 共 {chosen.stops.length} 站
              </p>
            </div>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => navigate(`/visitor/chat?q=${encodeURIComponent(`请帮我介绍「${chosen.title}」路线上的讲解重点。`)}`)}>
              问讲解员
            </button>
          </div>

          <div className="player">
            <button type="button" className="btn btn-sm btn-primary" onClick={togglePlay}>
              {playing ? '⏸ 暂停' : started ? '▶ 继续' : '▶ 开始讲解'}
            </button>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => progress('prev')}>
              ⏮ 上一站
            </button>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => progress('next')}>
              ⏭ 下一站
            </button>
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => progress('skip')}>
              ≫ 跳过
            </button>
            <span className="now">{currentStop?.name ?? '等待开始'}</span>
            <button type="button" className="btn btn-sm btn-danger" onClick={() => progress('finish')}>
              ■ 结束
            </button>
          </div>

          {currentStop ? (
            <div className="card" style={{ padding: 16, background: 'var(--pine-soft)', borderColor: 'transparent' }}>
              <p style={{ fontSize: 13, color: 'var(--pine-dk)', fontWeight: 700, marginBottom: 4 }}>{currentStop.name}</p>
              <p style={{ fontSize: 14.5 }}>{currentStop.text}</p>
              {currentStop.citations?.length ? (
                <p style={{ fontSize: 12, color: 'var(--muted)', marginTop: 6 }}>引用 {currentStop.citations.length} 条知识块</p>
              ) : null}
            </div>
          ) : (
            <Loading label="正在取讲解词…" />
          )}

          <div className="stops">
            {chosen.stops.map((stop, index) => (
              <div className={`stop ${index === currentIndex ? 'current' : ''}`} key={`player-${stop.order}`}>
                <div className="stop-index">{stop.order}</div>
                <div>
                  <h4>{stop.name}</h4>
                  <p>{stop.narration_focus}</p>
                </div>
                <button type="button" className="btn btn-sm btn-ghost" onClick={() => progress('goto', index)}>
                  去这站
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

    </div>
  );
}
