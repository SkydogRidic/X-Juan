import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { adminApi } from '../api/endpoints';
import type { DashboardData } from '../api/types';
import type { EChartsOption } from 'echarts';
import { Chart } from '../components/Chart';
import { ErrorState, Loading } from '../components/States';
import { useApi, useNow } from '../lib/hooks';
import { formatNumber, formatPercent } from '../lib/format';

const MUTED = '#7e8fa8';
const GRID_LINE = 'rgba(255,255,255,0.06)';

function fmtClock(date: Date): string {
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

export function Screen() {
  const areas = useApi(() => adminApi.areas(), []);
  const [areaId, setAreaId] = useState('');
  const [days, setDays] = useState(7);
  const now = useNow(1000);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const timer = window.setInterval(() => setTick((value) => value + 1), 60_000);
    return () => window.clearInterval(timer);
  }, []);

  const data = useApi(() => adminApi.dashboard(areaId || undefined, days), [areaId, days, tick]);

  const trendOption = useMemo<EChartsOption>(() => {
    const rows = data.data?.trend ?? [];
    return {
      grid: { left: 44, right: 46, top: 36, bottom: 26 },
      tooltip: { trigger: 'axis' },
      legend: { textStyle: { color: MUTED }, right: 8, top: 2 },
      xAxis: { type: 'category', data: rows.map((row) => row.date.slice(5)), axisLabel: { color: MUTED }, axisLine: { lineStyle: { color: GRID_LINE } } },
      yAxis: [
        { type: 'value', name: '访问', nameTextStyle: { color: MUTED }, axisLabel: { color: MUTED }, splitLine: { lineStyle: { color: GRID_LINE } } },
        { type: 'value', name: '满意度', max: 100, nameTextStyle: { color: MUTED }, axisLabel: { color: MUTED, formatter: '{value}%' }, splitLine: { show: false } },
      ],
      series: [
        {
          name: '提问',
          type: 'line',
          smooth: true,
          symbolSize: 5,
          lineStyle: { width: 2, color: '#22d3ee' },
          areaStyle: { color: 'rgba(34, 211, 238, 0.18)' },
          data: rows.map((row) => row.questions),
        },
        {
          name: '会话',
          type: 'line',
          smooth: true,
          symbolSize: 4,
          lineStyle: { width: 1.5, color: '#818cf8', type: 'dashed' },
          data: rows.map((row) => row.sessions),
        },
        {
          name: '满意度',
          type: 'bar',
          yAxisIndex: 1,
          barWidth: 8,
          itemStyle: { color: 'rgba(52, 211, 153, 0.35)', borderRadius: [2, 2, 0, 0] },
          data: rows.map((row) => (row.satisfaction_rate == null ? null : Math.round(row.satisfaction_rate * 1000) / 10)),
        },
      ],
    };
  }, [data.data]);

  const emotionOption = useMemo<EChartsOption>(() => {
    const rows = data.data?.emotions.distribution ?? [];
    return {
      grid: { left: 40, right: 20, top: 20, bottom: 24 },
      tooltip: {},
      xAxis: { type: 'category', data: rows.map((row) => row.emotion), axisLabel: { color: MUTED, fontSize: 10 }, axisLine: { lineStyle: { color: GRID_LINE } } },
      yAxis: { type: 'value', axisLabel: { color: MUTED, fontSize: 10 }, splitLine: { lineStyle: { color: GRID_LINE } } },
      series: [{ type: 'bar', barWidth: 14, itemStyle: { color: '#f59e0b', borderRadius: [3, 3, 0, 0] }, data: rows.map((row) => row.count) }],
    };
  }, [data.data]);

  const categoryOption = useMemo<EChartsOption>(() => {
    const rows = data.data?.categories ?? [];
    return {
      grid: { left: 76, right: 26, top: 12, bottom: 22 },
      tooltip: {},
      xAxis: { type: 'value', axisLabel: { color: MUTED, fontSize: 10 }, splitLine: { lineStyle: { color: GRID_LINE } } },
      yAxis: { type: 'category', data: rows.map((row) => row.name), axisLabel: { color: MUTED, fontSize: 10 }, axisLine: { lineStyle: { color: GRID_LINE } } },
      series: [{ type: 'bar', barWidth: 10, itemStyle: { color: '#60a5fa', borderRadius: [0, 3, 3, 0] }, data: rows.map((row) => row.count) }],
    };
  }, [data.data]);

  const dashboard: DashboardData | null = data.data ?? null;

  return (
    <div className="screen-root">
      <div className="screen-head">
        <h1>景区智搜 · 运营大屏</h1>
        <span className="time">数据更新 {dashboard ? new Date(dashboard.generated_at).toLocaleTimeString('zh-CN', { hour12: false }) : '—'}</span>
        <span className="time">· {fmtClock(now)}</span>
        <span className="grow" />
        <select className="admin-select" style={{ width: 160 }} value={areaId} onChange={(event) => setAreaId(event.target.value)}>
          <option value="">全部景区</option>
          {(areas.data ?? []).map((area) => (
            <option key={area.id} value={area.id}>
              {area.name}
            </option>
          ))}
        </select>
        <select className="admin-select" style={{ width: 96 }} value={days} onChange={(event) => setDays(Number(event.target.value))}>
          {[7, 14, 30].map((value) => (
            <option key={value} value={value}>
              近 {value} 天
            </option>
          ))}
        </select>
        <button type="button" className="admin-btn admin-btn-sm" onClick={() => void document.documentElement.requestFullscreen?.()}>
          全屏
        </button>
        <Link to="/admin/dashboard" className="admin-btn admin-btn-sm">
          返回后台
        </Link>
      </div>

      {data.error ? (
        <ErrorState message={data.error} onRetry={data.reload} />
      ) : !dashboard ? (
        <Loading label="正在接入数据…" />
      ) : (
        <div className="screen-grid">
          <div className="admin-card stat span-3">
            <div className="label">本期提问</div>
            <div className="value">{formatNumber(dashboard.metrics.questions)}</div>
            <div className="hint">会话 {formatNumber(dashboard.metrics.sessions)} · 周期 {days} 天</div>
          </div>
          <div className="admin-card stat span-3">
            <div className="label">满意度</div>
            <div className="value">{formatPercent(dashboard.metrics.satisfaction_rate)}</div>
            <div className="hint">已评价 {formatNumber(dashboard.metrics.rated)} 次</div>
          </div>
          <div className="admin-card stat span-3">
            <div className="label">会话数</div>
            <div className="value">{formatNumber(dashboard.metrics.sessions)}</div>
            <div className="hint">独立问题 {formatNumber(dashboard.metrics.distinct_questions)}</div>
          </div>
          <div className="admin-card stat span-3">
            <div className="label">平均响应</div>
            <div className="value">{dashboard.metrics.avg_latency_ms == null ? '—' : `${Math.round(dashboard.metrics.avg_latency_ms)}ms`}</div>
            <div className="hint">待处理反馈 {formatNumber(dashboard.metrics.feedback_pending)}</div>
          </div>

          <div className="admin-card span-12">
            <h2>咨询走势</h2>
            <Chart option={trendOption} height={240} />
          </div>

          <div className="admin-card span-8">
            <h2>知识盲区分布</h2>
            <Chart option={categoryOption} height={200} />
          </div>
          <div className="admin-card span-4">
            <h2>游客情绪</h2>
            <Chart option={emotionOption} height={200} />
          </div>

          <div className="admin-card span-4">
            <h2>热门问题</h2>
            <div style={{ display: 'grid', gap: 7, marginTop: 10 }}>
              {dashboard.hot_questions.slice(0, 8).map((row, index) => (
                <div key={row.q} style={{ display: 'flex', gap: 8, fontSize: 12.5, alignItems: 'baseline' }}>
                  <span style={{ color: index < 3 ? '#fbbf24' : MUTED, width: 16 }}>{index + 1}</span>
                  <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{row.q}</span>
                  <span style={{ color: MUTED }}>{row.count}</span>
                </div>
              ))}
              {!dashboard.hot_questions.length && <span style={{ color: MUTED, fontSize: 12 }}>暂无数据</span>}
            </div>
          </div>
          <div className="admin-card span-4">
            <h2>景区对比</h2>
            <table className="admin-table" style={{ marginTop: 8 }}>
              <thead>
                <tr>
                  <th>景区</th>
                  <th>提问</th>
                  <th>满意度</th>
                </tr>
              </thead>
              <tbody>
                {dashboard.areas.slice(0, 6).map((row) => (
                  <tr key={row.id}>
                    <td>{row.name}</td>
                    <td className="num">{formatNumber(row.questions)}</td>
                    <td className="num">{row.rated ? formatPercent(row.positive / row.rated) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="admin-card span-4">
            <h2>知识流水线</h2>
            <div style={{ display: 'grid', gap: 8, marginTop: 10, fontSize: 12.5 }}>
              {[
                ['文档', dashboard.pipeline.docs],
                ['已发布知识块', dashboard.pipeline.approved_chunks],
                ['待审核', dashboard.pipeline.pending_chunks],
                ['已下线', dashboard.pipeline.offline_chunks],
                ['待处理反馈', dashboard.pipeline.pending_feedback],
              ].map(([label, value]) => (
                <div key={label as string} style={{ display: 'flex' }}>
                  <span style={{ flex: 1, color: MUTED }}>{label}</span>
                  <b>{formatNumber(value as number)}</b>
                </div>
              ))}
            </div>
          </div>
          <div className="admin-card span-12">
            <h2>路线偏好</h2>
            <div style={{ display: 'flex', gap: 26, marginTop: 10, fontSize: 12.5, flexWrap: 'wrap', color: '#9fb2c9' }}>
              <span>选择次数：<b>{formatNumber(dashboard.routes.selected)}</b></span>
              <span>热门路线：{dashboard.routes.top_titles.join('、') || '—'}</span>
              <span>热门标签：{dashboard.routes.top_tags.join('、') || '—'}</span>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
