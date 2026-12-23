import { useMemo, useState } from 'react';
import type { EChartsOption } from 'echarts';
import { adminApi } from '../api/endpoints';
import { Chart } from '../components/Chart';
import { ErrorState, Loading } from '../components/States';
import { useApi } from '../lib/hooks';
import { formatNumber, formatPercent } from '../lib/format';

const AXIS_STYLE = {
  axisLine: { lineStyle: { color: 'rgba(126,147,174,.35)' } },
  axisLabel: { color: '#7e93ae', fontSize: 11 },
  splitLine: { lineStyle: { color: 'rgba(126,147,174,.12)' } },
};

export function Dashboard() {
  const [areaId, setAreaId] = useState('');
  const [days, setDays] = useState(7);
  const areas = useApi(() => adminApi.areas(), []);
  const overview = useApi(() => adminApi.overview(), []);
  const dash = useApi(() => adminApi.dashboard(areaId || undefined, days), [areaId, days]);

  const trendOption = useMemo<EChartsOption>(() => {
    const trend = dash.data?.trend ?? [];
    return {
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis' },
      legend: { textStyle: { color: '#7e93ae' }, top: 0 },
      grid: { left: 40, right: 40, top: 36, bottom: 26 },
      xAxis: { type: 'category', data: trend.map((item) => item.date.slice(5)), ...AXIS_STYLE },
      yAxis: [
        { type: 'value', name: '提问', ...AXIS_STYLE },
        { type: 'value', name: '满意度', max: 1, min: 0, axisLabel: { color: '#7e93ae', formatter: (value: number) => `${Math.round(value * 100)}%` }, splitLine: { show: false } },
      ],
      series: [
        { name: '提问数', type: 'line', smooth: true, data: trend.map((item) => item.questions), itemStyle: { color: '#2be3f5' }, areaStyle: { color: 'rgba(43,227,245,.1)' } },
        { name: '会话数', type: 'line', smooth: true, data: trend.map((item) => item.sessions), itemStyle: { color: '#ffc24b' } },
        { name: '满意度', type: 'line', smooth: true, yAxisIndex: 1, data: trend.map((item) => item.satisfaction_rate), itemStyle: { color: '#3ddc97' } },
      ],
    };
  }, [dash.data]);

  const categoryOption = useMemo<EChartsOption>(() => {
    const rows = dash.data?.categories ?? [];
    return {
      backgroundColor: 'transparent',
      tooltip: { trigger: 'item' },
      legend: { textStyle: { color: '#7e93ae' }, bottom: 0, type: 'scroll' },
      series: [
        {
          type: 'pie',
          radius: ['46%', '70%'],
          center: ['50%', '44%'],
          itemStyle: { borderColor: '#0b1526', borderWidth: 2 },
          label: { color: '#dce7f5', fontSize: 11, formatter: '{b}\n{d}%' },
          data: rows.map((row) => ({ name: row.name, value: row.count })),
        },
      ],
    };
  }, [dash.data]);

  const emotionOption = useMemo<EChartsOption>(() => {
    const rows = dash.data?.emotions.distribution ?? [];
    return {
      backgroundColor: 'transparent',
      tooltip: {},
      grid: { left: 46, right: 16, top: 16, bottom: 26 },
      xAxis: { type: 'category', data: rows.map((row) => row.emotion), ...AXIS_STYLE },
      yAxis: { type: 'value', ...AXIS_STYLE },
      series: [{ type: 'bar', data: rows.map((row) => row.count), barWidth: 22, itemStyle: { color: '#2be3f5', borderRadius: [4, 4, 0, 0] } }],
    };
  }, [dash.data]);

  if (dash.loading && !dash.data) return <Loading label="正在加载运营数据…" />;
  if (dash.error) return <ErrorState message={`运营数据加载失败：${dash.error}`} onRetry={dash.reload} />;
  if (!dash.data) return null;

  const metrics = dash.data.metrics;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 18 }}>
      <div className="toolbar">
        <span className="admin-label" style={{ margin: 0 }}>
          景区
        </span>
        <select className="admin-select" style={{ width: 200 }} value={areaId} onChange={(event) => setAreaId(event.target.value)}>
          <option value="">全部景区</option>
          {(areas.data ?? []).map((area) => (
            <option key={area.id} value={area.id}>
              {area.name}
            </option>
          ))}
        </select>
        <span className="admin-label" style={{ margin: 0 }}>
          周期
        </span>
        <select className="admin-select" style={{ width: 120 }} value={days} onChange={(event) => setDays(Number(event.target.value))}>
          <option value={7}>近 7 天</option>
          <option value={30}>近 30 天</option>
          <option value={90}>近 90 天</option>
        </select>
        <span className="grow" />
        <span className="sub" style={{ fontSize: 12 }}>
          生成于 {dash.data.generated_at} · {dash.data.period.start} ~ {dash.data.period.end}
        </span>
      </div>

      <div className="stat-grid">
        <div className="stat">
          <div className="label">今日提问</div>
          <div className="value">{formatNumber(overview.data?.today_questions ?? 0)}</div>
          <div className="hint">累计 {formatNumber(overview.data?.questions ?? 0)} 次</div>
        </div>
        <div className="stat">
          <div className="label">周期提问</div>
          <div className="value">{formatNumber(metrics.questions)}</div>
          <div className="hint">会话 {formatNumber(metrics.sessions)} · 去重 {formatNumber(metrics.distinct_questions)}</div>
        </div>
        <div className="stat gold">
          <div className="label">满意度</div>
          <div className="value">{formatPercent(metrics.satisfaction_rate)}</div>
          <div className="hint">评价 {formatNumber(metrics.rated)} 条 · 好评 {formatNumber(metrics.positive)}</div>
        </div>
        <div className="stat">
          <div className="label">平均回答耗时</div>
          <div className="value">{metrics.avg_latency_ms == null ? '—' : `${metrics.avg_latency_ms}ms`}</div>
          <div className="hint">路线选择 {formatNumber(metrics.route_selections)} 次</div>
        </div>
        <div className="stat">
          <div className="label">知识库</div>
          <div className="value">{formatNumber(overview.data?.chunks ?? 0)}</div>
          <div className="hint">文档 {formatNumber(overview.data?.docs ?? 0)} · 待审 {formatNumber(overview.data?.pending_chunks ?? 0)}</div>
        </div>
        <div className="stat">
          <div className="label">待处理反馈</div>
          <div className="value">{formatNumber(metrics.feedback_pending)}</div>
          <div className="hint">建议及时分类闭环</div>
        </div>
      </div>

      <div className="grid-2">
        <div className="admin-card">
          <h2>问答趋势</h2>
          <p className="sub">提问 / 会话 / 满意度</p>
          <Chart option={trendOption} height={280} />
        </div>
        <div className="admin-card">
          <h2>问题分类分布</h2>
          <p className="sub">按知识库主题聚合</p>
          <Chart option={categoryOption} height={280} />
        </div>
      </div>

      <div className="grid-3">
        <div className="admin-card">
          <h2>热门问题</h2>
          <p className="sub">TOP 10</p>
          <div style={{ marginTop: 10, display: 'grid', gap: 8 }}>
            {dash.data.hot_questions.slice(0, 10).map((row, index) => (
              <div key={`${row.q}-${index}`} style={{ display: 'flex', gap: 8, fontSize: 12.5, alignItems: 'baseline' }}>
                <span style={{ color: '#2be3f5', width: 18 }}>{index + 1}</span>
                <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{row.q}</span>
                <span style={{ color: '#7e93ae' }}>{row.count}</span>
              </div>
            ))}
            {!dash.data.hot_questions.length && <div className="empty">暂无数据</div>}
          </div>
        </div>
        <div className="admin-card">
          <h2>情绪分布</h2>
          <p className="sub">负向占比 {formatPercent(dash.data.emotions.negative_share)}</p>
          <Chart option={emotionOption} height={220} />
        </div>
        <div className="admin-card">
          <h2>知识加工流水线</h2>
          <p className="sub">文档 → 切片 → 发布</p>
          <div style={{ marginTop: 12, display: 'grid', gap: 10 }}>
            {[
              ['文档', dash.data.pipeline.docs],
              ['已发布知识块', dash.data.pipeline.approved_chunks],
              ['待审核知识块', dash.data.pipeline.pending_chunks],
              ['已下线知识块', dash.data.pipeline.offline_chunks],
              ['待处理反馈', dash.data.pipeline.pending_feedback],
            ].map(([label, value]) => (
              <div key={String(label)} style={{ display: 'flex', justifyContent: 'space-between', fontSize: 13 }}>
                <span style={{ color: '#7e93ae' }}>{label}</span>
                <b style={{ fontVariantNumeric: 'tabular-nums' }}>{formatNumber(Number(value))}</b>
              </div>
            ))}
            {overview.data && (
              <div style={{ fontSize: 11.5, color: '#7e93ae', marginTop: 6 }}>
                向量：{overview.data.embedding.provider} / {overview.data.embedding.model}（{overview.data.embedding.dim} 维）
              </div>
            )}
          </div>
        </div>
      </div>

      <div className="admin-card">
        <h2>路线与景区</h2>
        <p className="sub">路线选择 {formatNumber(dash.data.routes.selected)} 次 · 热门标签 {dash.data.routes.top_tags.join('、') || '—'}</p>
        <table className="admin-table" style={{ marginTop: 10 }}>
          <thead>
            <tr>
              <th>景区</th>
              <th>提问</th>
              <th>评价</th>
              <th>好评</th>
              <th>知识块</th>
              <th>待审</th>
            </tr>
          </thead>
          <tbody>
            {dash.data.areas.map((row) => (
              <tr key={row.id}>
                <td>{row.name}</td>
                <td className="num">{formatNumber(row.questions)}</td>
                <td className="num">{formatNumber(row.rated)}</td>
                <td className="num">{formatNumber(row.positive)}</td>
                <td className="num">{formatNumber(row.chunks)}</td>
                <td className="num">{formatNumber(row.pending)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
