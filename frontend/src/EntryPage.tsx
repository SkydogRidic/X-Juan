import { Link } from 'react-router-dom';
import { useAuth } from './auth/AuthContext';
import { useTheme } from './lib/theme';

/** 根入口：不再自动跳游客端，让每次打开先明确选择管理员端或游客端。 */
export function EntryPage() {
  useTheme('visitor');
  const { user } = useAuth();
  return (
    <main className="entry-page">
      <div className="entry-card">
        <div className="brand entry-brand">
          <span className="brand-mark">灵</span>
          <span>
            灵山智游
            <small>LINGSHAN · AI GUIDE</small>
          </span>
        </div>
        <div className="entry-kicker">景区智搜 · 数字人 AI 导游</div>
        <h1 className="entry-title">请选择入口</h1>
        <p className="entry-sub">游客端用来体验数字人导览；管理员端配置数字人形象、XMOV 3D、声音与知识库。</p>
        <div className="entry-choices">
          <Link to="/visitor/welcome" className="entry-choice visitor">
            <span className="entry-choice-icon">◉</span>
            <h2>游客端</h2>
            <p>与数字人讲解员对话，规划路线、定位景点，听声音看口型。</p>
            <span className="entry-choice-cta">进入游客端 →</span>
          </Link>
          <Link to={user ? '/admin/dashboard' : '/admin/login'} className="entry-choice admin">
            <span className="entry-choice-icon">⚙</span>
            <h2>管理员端</h2>
            <p>在后台配置数字人形象、XMOV 3D 接入、豆包声线与模型。</p>
            <span className="entry-choice-cta">{user ? '进入管理后台 →' : '管理员登录 →'}</span>
          </Link>
        </div>
        <p className="entry-foot">数字人渲染 · 声音合成 · 景区知识问答</p>
      </div>
    </main>
  );
}
