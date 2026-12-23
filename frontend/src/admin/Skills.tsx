import { useState } from 'react';
import { adminApi } from '../api/endpoints';
import type { SkillInfo } from '../api/types';
import { EmptyState, ErrorState, Loading } from '../components/States';
import { useToast } from '../components/Toast';
import { useApi } from '../lib/hooks';

export function Skills() {
  const { toast } = useToast();
  const skills = useApi(() => adminApi.skills(), []);
  const [busy, setBusy] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);

  const toggle = async (skill: SkillInfo) => {
    setBusy(skill.name);
    try {
      const next = await adminApi.setSkillEnabled(skill.name, !skill.enabled);
      toast(next.enabled ? `已启用「${next.title}」` : `已停用「${next.title}」`);
      skills.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '技能操作失败', 'error');
    } finally {
      setBusy(null);
    }
  };

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <div className="admin-card">
        <h2>原版技能包</h2>
        <p style={{ margin: '8px 0 0', color: 'var(--muted)', fontSize: 13, lineHeight: 1.8 }}>
          <code>backend/skills</code> 下的技能都会出现在这里（每个技能是 <code>backend/skills/&lt;name&gt;/SKILL.md</code>）。
          带 <code>kind: persona</code> 的是讲解员基础人设：多轮对话用 <code>guide-persona/SKILL.md</code>，
          单轮 <code>/ask</code> 用同目录 <code>ask.md</code>；其余启用的技能作为人设风格补充追加。
          它不会执行脚本，也不会替代景区知识库。
        </p>
        <p style={{ margin: '6px 0 0', color: 'var(--muted)', fontSize: 12.5, lineHeight: 1.8 }}>
          <code>juan</code> 已复制到 <code>backend/skills/juan</code>，并会同时加载它
          <code>active.md</code> 指向的 profile / quotes / corrections / memory 资料。
          原版含私人档案与原话，仅本机管理员可查看，不要截图外传。
        </p>
      </div>

      {skills.loading ? (
        <Loading />
      ) : skills.error ? (
        <ErrorState message={skills.error} onRetry={skills.reload} />
      ) : !(skills.data ?? []).length ? (
        <EmptyState title="还没有技能包" hint="在 backend/skills 下新建 <name>/SKILL.md 后刷新。" />
      ) : (
        (skills.data ?? []).map((skill) => (
          <section className="admin-card" key={skill.name}>
            <div className="toolbar">
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <h2 style={{ margin: 0 }}>{skill.title}</h2>
                <span className="chip muted">{skill.name}</span>
                {skill.kind === 'persona' && <span className="chip gold">基础人设</span>}
                <span className={`chip ${skill.enabled ? 'gold' : 'muted'}`}>{skill.enabled ? '已启用' : '未启用'}</span>
              </div>
              <span className="grow" />
              <button
                type="button"
                className="admin-btn admin-btn-sm"
                onClick={() => setExpanded((name) => (name === skill.name ? null : skill.name))}
              >
                {expanded === skill.name ? '收起内容' : '查看内容'}
              </button>
              <button
                type="button"
                className={`admin-btn admin-btn-sm ${skill.enabled ? '' : 'primary'}`}
                disabled={busy === skill.name}
                onClick={() => void toggle(skill)}
              >
                {busy === skill.name ? '处理中…' : skill.enabled ? '停用' : '启用'}
              </button>
            </div>
            <p style={{ margin: '10px 0 0', color: 'var(--muted)', fontSize: 13, lineHeight: 1.8 }}>
              {skill.description || '（没有填写说明）'}
            </p>
            <div style={{ marginTop: 8, fontSize: 12, color: 'var(--muted)' }}>正文 {skill.char_count} 字</div>
            {expanded === skill.name ? (
              <pre
                style={{
                  margin: '14px 0 0',
                  padding: 14,
                  borderRadius: 12,
                  background: 'rgba(2, 6, 23, .55)',
                  border: '1px solid rgba(148, 163, 184, .18)',
                  whiteSpace: 'pre-wrap',
                  lineHeight: 1.75,
                  fontSize: 12.5,
                  overflow: 'auto',
                  maxHeight: 520,
                }}
              >
                {skill.content || '（没有正文）'}
              </pre>
            ) : null}
          </section>
        ))
      )}
    </div>
  );
}
