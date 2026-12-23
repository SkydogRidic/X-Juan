import { useMemo, useState } from 'react';
import { adminApi } from '../api/endpoints';
import type { AdminReport } from '../api/types';
import { Chart } from '../components/Chart';
import type { EChartsOption } from 'echarts';
import { Modal } from '../components/Modal';
import { EmptyState, ErrorState, Loading } from '../components/States';
import { useToast } from '../components/Toast';
import { useApi } from '../lib/hooks';
import { formatDate, formatNumber, formatPercent } from '../lib/format';

function isoDaysAgo(days: number): string {
  const date = new Date();
  date.setDate(date.getDate() - days);
  return date.toISOString().slice(0, 10);
}

export function Reports() {
  const { toast } = useToast();
  const areas = useApi(() => adminApi.areas(), []);
  const reports = useApi(() => adminApi.reports(), []);
  const [areaId, setAreaId] = useState('');
  const [startDate, setStartDate] = useState(isoDaysAgo(13));
  const [endDate, setEndDate] = useState(isoDaysAgo(0));
  const [compare, setCompare] = useState(true);
  const [save, setSave] = useState(true);
  const [busy, setBusy] = useState(false);
  const [viewing, setViewing] = useState<AdminReport | null>(null);

  const create = async () => {
    setBusy(true);
    try {
      const report = await adminApi.createReport({
        area_id: areaId || undefined,
        start_date: startDate,
        end_date: endDate,
        compare,
        save,
      });
      toast('报告已生成');
      setViewing(report);
      if (save) reports.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '生成失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <div className="admin-card">
        <div className="toolbar">
          <h2>生成报告</h2>
          <span className="grow" />
          <span style={{ fontSize: 12, color: '#7e93ae' }}>区间最长 92 天；已保存的报告会在下方列表出现。</span>
        </div>
        <div className="toolbar" style={{ marginTop: 12 }}>
          <select className="admin-select" style={{ width: 190 }} value={areaId} onChange={(event) => setAreaId(event.target.value)}>
            <option value="">全部景区</option>
            {(areas.data ?? []).map((area) => (
              <option key={area.id} value={area.id}>
                {area.name}
              </option>
            ))}
          </select>
          <input className="admin-input" style={{ width: 160 }} type="date" value={startDate} onChange={(event) => setStartDate(event.target.value)} />
          <span style={{ color: '#7e93ae' }}>至</span>
          <input className="admin-input" style={{ width: 160 }} type="date" value={endDate} onChange={(event) => setEndDate(event.target.value)} />
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: '#9fb2c9' }}>
            <input type="checkbox" checked={compare} onChange={(event) => setCompare(event.target.checked)} />
            环比
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: '#9fb2c9' }}>
            <input type="checkbox" checked={save} onChange={(event) => setSave(event.target.checked)} />
            保存
          </label>
          <span className="grow" />
          <button type="button" className="admin-btn primary" disabled={busy} onClick={() => void create()}>
            {busy ? '生成中…' : '生成报告'}
          </button>
        </div>
      </div>

      <div className="admin-card" style={{ padding: 0 }}>
        {reports.loading ? (
          <Loading />
        ) : reports.error ? (
          <ErrorState message={reports.error} onRetry={reports.reload} />
        ) : !(reports.data ?? []).length ? (
          <EmptyState title="还没有已保存的报告" hint="生成报告时勾选「保存」即可留档。" />
        ) : (
          <table className="admin-table">
            <thead>
              <tr>
                <th>报告</th>
                <th>景区</th>
                <th>区间</th>
                <th>生成人</th>
                <th>生成时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {(reports.data ?? []).map((report) => (
                <tr key={report.id}>
                  <td>#{report.id}</td>
                  <td>{report.area_id ?? '全部景区'}</td>
                  <td>
                    {report.start_date} ~ {report.end_date}
                  </td>
                  <td>{report.created_by}</td>
                  <td>{formatDate(report.created_at)}</td>
                  <td>
                    <div style={{ display: 'flex', gap: 6 }}>
                      <button type="button" className="admin-btn admin-btn-sm" onClick={() => setViewing(report)}>
                        查看
                      </button>
                      <button type="button" className="admin-btn admin-btn-sm" onClick={() => void adminApi.exportReport(report.id, 'csv').catch((err) => toast(String(err), 'error'))}>
                        CSV
                      </button>
                      <button type="button" className="admin-btn admin-btn-sm" onClick={() => void adminApi.exportReport(report.id, 'json').catch((err) => toast(String(err), 'error'))}>
                        JSON
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {viewing && <ReportModal report={viewing} onClose={() => setViewing(null)} />}
    </div>
  );
}

function ReportModal({ report, onClose }: { report: AdminReport; onClose: () => void }) {
  const payload = report.payload;
  const trendOption = useMemo<EChartsOption>(() => ({
      grid: { left: 40, right: 48, top: 30, bottom: 28 },
      tooltip: { trigger: 'axis' },
      xAxis: { type: 'category', data: (payload.trend ?? []).map((item) => item.date.slice(5)), axisLabel: { color: '#7e93ae' } },
      yAxis: [
        { type: 'value', axisLabel: { color: '#7e93ae' }, splitLine: { lineStyle: { color: 'rgba(255,255,255,0.06)' } } },
        { type: 'value', max: 100, axisLabel: { color: '#7e93ae', formatter: '{value}%' }, splitLine: { show: false } },
      ],
      series: [
        { name: '提问数', type: 'bar', barWidth: 14, itemStyle: { color: '#334155', borderRadius: [3, 3, 0, 0] }, data: (payload.trend ?? []).map((item) => item.questions) },
        {
          name: '满意度',
          type: 'line',
          yAxisIndex: 1,
          smooth: true,
          symbolSize: 6,
          itemStyle: { color: '#34d399' },
          data: (payload.trend ?? []).map((item) => (item.satisfaction_rate == null ? null : Math.round(item.satisfaction_rate * 1000) / 10)),
        },
      ],
    }),
    [payload.trend],
  );

  return (
    <Modal open wide title={`游客洞察报告 · #${report.id}`} sub={`${report.start_date} ~ ${report.end_date} · ${report.area_id ?? '全部景区'}`} onClose={onClose} actions={
      <button type="button" className="admin-btn" onClick={onClose}>
        关闭
      </button>
    }>
      <div style={{ display: 'grid', gap: 14 }}>
        <div className="stat-grid">
          <Stat label="提问数" value={formatNumber(payload.metrics.questions)} />
          <Stat label="会话数" value={formatNumber(payload.metrics.sessions)} />
          <Stat label="满意度" value={formatPercent(payload.metrics.satisfaction_rate)} />
          <Stat label="路线选择" value={formatNumber(payload.metrics.route_selections)} />
          <Stat label="待处理反馈" value={formatNumber(payload.metrics.feedback_pending)} />
        </div>

        {(payload.trend ?? []).length > 0 && <Chart option={trendOption} height={260} />}

        <div className="grid-2">
          <div className="admin-card">
            <h2>知识盲区（分类）</h2>
            <div style={{ display: 'grid', gap: 6, marginTop: 8 }}>
              {payload.categories.map((item) => (
                <div key={item.name} style={{ display: 'flex', gap: 8, fontSize: 12.5 }}>
                  <span style={{ width: 90 }}>{item.name}</span>
                  <div style={{ flex: 1, background: 'rgba(255,255,255,0.06)', borderRadius: 4 }}>
                    <div style={{ width: `${Math.min(100, item.share * 100)}%`, height: 8, background: '#3b82f6', borderRadius: 4 }} />
                  </div>
                  <span style={{ width: 46, textAlign: 'right', color: '#7e93ae' }}>{formatPercent(item.share)}</span>
                </div>
              ))}
            </div>
          </div>
          <div className="admin-card">
            <h2>游客情绪</h2>
            <div style={{ display: 'grid', gap: 6, marginTop: 8 }}>
              {payload.emotions.distribution.map((item) => (
                <div key={item.emotion} style={{ display: 'flex', gap: 8, fontSize: 12.5 }}>
                  <span style={{ width: 70 }}>{item.emotion}</span>
                  <div style={{ flex: 1, background: 'rgba(255,255,255,0.06)', borderRadius: 4 }}>
                    <div style={{ width: `${payload.emotions.total ? (item.count / payload.emotions.total) * 100 : 0}%`, height: 8, background: '#f59e0b', borderRadius: 4 }} />
                  </div>
                  <span style={{ width: 46, textAlign: 'right', color: '#7e93ae' }}>{item.count}</span>
                </div>
              ))}
              <p style={{ fontSize: 12, color: '#7e93ae' }}>负面占比 {formatPercent(payload.emotions.negative_share)}</p>
            </div>
          </div>
        </div>

        <div className="grid-2">
          <div className="admin-card">
            <h2>高频问题</h2>
            <div style={{ display: 'grid', gap: 6, marginTop: 8 }}>
              {payload.hot_questions.slice(0, 10).map((item) => (
                <div key={item.q} style={{ display: 'flex', gap: 8, fontSize: 12.5 }}>
                  <span className="grow">{item.q}</span>
                  <span style={{ color: '#7e93ae' }}>{item.count}</span>
                </div>
              ))}
            </div>
          </div>
          <div className="admin-card">
            <h2>路线偏好</h2>
            <p style={{ fontSize: 12.5, color: '#9fb2c9', marginTop: 8 }}>选择次数：{payload.routes.selected}</p>
            <p style={{ fontSize: 12.5, color: '#9fb2c9' }}>热门路线：{payload.routes.top_titles.join('、') || '—'}</p>
            <p style={{ fontSize: 12.5, color: '#9fb2c9' }}>热门标签：{payload.routes.top_tags.join('、') || '—'}</p>
          </div>
        </div>

        {payload.suggestions?.length ? (
          <div className="admin-card">
            <h2>运营建议</h2>
            <ul style={{ marginTop: 8, paddingLeft: 18, display: 'grid', gap: 6, fontSize: 12.5, color: '#9fb2c9' }}>
              {payload.suggestions.map((text) => (
                <li key={text}>{text}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
    </Modal>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="admin-card" style={{ padding: 12 }}>
      <div className="label">{label}</div>
      <div className="value">{value}</div>
    </div>
  );
}
