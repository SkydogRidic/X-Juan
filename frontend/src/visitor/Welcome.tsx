import { useNavigate } from 'react-router-dom';
import { DigitalHumanStage } from '../avatar/DigitalHumanStage';
import { useApi } from '../lib/hooks';
import { publicApi } from '../api/endpoints';
import { useVisitor } from './VisitorContext';

export function Welcome() {
  const { scene, scenes, setSceneId } = useVisitor();
  const navigate = useNavigate();
  const { data: attractions } = useApi(() => (scene ? publicApi.attractions(scene.id) : Promise.resolve([])), [scene?.id]);

  if (!scene) return null;

  const sceneInfo = scene;

  return (
    <div>
      <section className="welcome-hero">
        <div>
          <div className="welcome-kicker">LINGSHAN AI GUIDE</div>
          <h1 className="welcome-title">
            一座山的
            <br />
            <em>AI 讲解员</em>
          </h1>
          <p className="welcome-sub">
            {sceneInfo.intro ||
              '用一句话提问，听懂山水背后的故事。基于景区知识库的问答、路线与定点讲解，让每一段旅程都有回应。'}
          </p>
          <div className="welcome-actions">
            <button type="button" className="btn btn-primary" onClick={() => navigate('/visitor/chat')}>
              ◉ 开始对话
            </button>
            <button type="button" className="btn btn-ghost" onClick={() => navigate('/visitor/route')}>
              ⌁ 规划路线
            </button>
          </div>
          <div className="welcome-stats">
            <div>
              <strong>{scenes.filter((item) => item.enabled).length}</strong>
              <span>导览场景</span>
            </div>
            <div>
              <strong>{attractions?.length ?? '—'}</strong>
              <span>解说点</span>
            </div>
            <div>
              <strong>{sceneInfo.chunks}</strong>
              <span>知识块</span>
            </div>
          </div>
        </div>
        <div className="home-stage">
          <DigitalHumanStage
            scene={{
              areaId: sceneInfo.id,
              areaName: sceneInfo.name,
              avatarName: sceneInfo.avatar?.name,
              welcomeText: sceneInfo.welcome_text,
              voice: sceneInfo.avatar?.voice ?? null,
            }}
            state="idle"
            emotion="happy"
            speakRequest={null}
            caption={sceneInfo.welcome_text || '欢迎来到景区，我是您的专属讲解员。'}
            className="stage-frame"
          />
        </div>
      </section>

      <div className="page-head" style={{ marginTop: 18 }}>
        <div>
          <h1 style={{ fontSize: 20 }}>切换导览场景</h1>
          <p>不同景区拥有独立的讲解人设与知识库，切换后问答上下文会分段保留。</p>
        </div>
      </div>
      <div className="scene-grid">
        {scenes.map((item) => (
          <button
            key={item.id}
            type="button"
            className="scene-card"
            disabled={!item.enabled}
            onClick={() => (item.id === sceneInfo.id ? navigate('/visitor/chat') : setSceneId(item.id))}
          >
            <h3>
              {item.name}
              {item.id === sceneInfo.id ? <span className="chip">当前场景</span> : null}
            </h3>
            <p>{item.intro || '该场景暂无简介'}</p>
            <div className="scene-meta">
              <span>讲解人：{item.avatar?.name ?? '—'}</span>
              <span>知识块 {item.chunks}</span>
              {!item.enabled ? <span className="chip muted">维护中</span> : null}
            </div>
          </button>
        ))}
      </div>
    </div>
  );
}
