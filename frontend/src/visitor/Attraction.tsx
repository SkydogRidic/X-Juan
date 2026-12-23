import { Link, useNavigate, useParams } from 'react-router-dom';
import { useApi } from '../lib/hooks';
import { publicApi } from '../api/endpoints';
import { Loading, ErrorState, EmptyState } from '../components/States';
import { useVisitor } from './VisitorContext';

export function Attraction() {
  const { attractionId = '' } = useParams();
  const navigate = useNavigate();
  const { scene } = useVisitor();
  const { data, loading, error, reload } = useApi(() => publicApi.attraction(attractionId), [attractionId]);

  if (loading) return <Loading label="正在翻阅解说点…" />;
  if (error) return <ErrorState message={`解说点加载失败：${error}`} onRetry={reload} />;
  if (!data) return <EmptyState title="没有找到这个解说点" hint="可能已下线，换一条路线逛逛吧。" />;

  const ask = () => {
    const question = `请给我讲讲「${data.name}」的故事。`;
    navigate(`/visitor/chat?q=${encodeURIComponent(question)}`);
  };

  const sections: { title: string; value?: string }[] = [
    { title: '位置', value: data.location },
    { title: '核心功能', value: data.core_function },
    { title: '文化解读', value: data.culture },
    { title: '亮点', value: data.highlights },
    { title: '演出信息', value: data.performance_info },
    { title: '备注', value: data.remark },
  ];

  return (
    <div>
      <div className="page-head">
        <div>
          <p style={{ marginBottom: 4 }}>
            <Link to="/visitor/locate" className="link">
              ← 返回定位
            </Link>
            {scene ? <span style={{ marginLeft: 10 }}>{scene.name}</span> : null}
          </p>
          <h1>{data.name}</h1>
          <p>{data.params}</p>
        </div>
        <button type="button" className="btn btn-primary" onClick={ask}>
          ◉ 问讲解员
        </button>
      </div>

      <div className="attraction-detail">
        {sections
          .filter((item) => item.value)
          .map((item) => (
            <section className="card" key={item.title}>
              <h3>{item.title}</h3>
              <p>{item.value}</p>
            </section>
          ))}
        {!sections.some((item) => item.value) && <EmptyState title="暂无详细资料" hint="可以直接向讲解员提问。" />}
      </div>
    </div>
  );
}
