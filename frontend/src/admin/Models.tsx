import { useEffect, useState } from 'react';
import { adminApi } from '../api/endpoints';
import type { LlmSettings, LlmSettingsPatch, LlmTestResult } from '../api/types';
import { ErrorState, Loading } from '../components/States';
import { useToast } from '../components/Toast';
import { useApi } from '../lib/hooks';

const PRESETS = [
  {
    name: 'DeepSeek',
    api_base: 'https://api.deepseek.com/v1',
    model: 'deepseek-chat',
  },
  {
    name: '通义千问',
    api_base: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    model: 'qwen-plus',
  },
  {
    name: '本机 Ollama',
    api_base: 'http://127.0.0.1:11434/v1',
    model: 'qwen2.5:7b',
  },
];

type ModelForm = {
  api_base: string;
  model: string;
  api_key: string;
  temperature: number;
  max_tokens: number;
  timeout_sec: number;
};

const EMPTY_FORM: ModelForm = {
  api_base: '',
  model: '',
  api_key: '',
  temperature: 0.2,
  max_tokens: 800,
  timeout_sec: 30,
};

function fromSettings(settings: LlmSettings): ModelForm {
  return {
    api_base: settings.api_base,
    model: settings.model,
    api_key: '',
    temperature: settings.temperature,
    max_tokens: settings.max_tokens,
    timeout_sec: settings.timeout_sec,
  };
}

function payloadOf(form: ModelForm): LlmSettingsPatch {
  return {
    api_base: form.api_base.trim(),
    model: form.model.trim(),
    ...(form.api_key.trim() ? { api_key: form.api_key.trim() } : {}),
    temperature: form.temperature,
    max_tokens: form.max_tokens,
    timeout_sec: form.timeout_sec,
  };
}

export function Models() {
  const { toast } = useToast();
  const settings = useApi(() => adminApi.llmSettings(), []);
  const [form, setForm] = useState<ModelForm>(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<LlmTestResult | null>(null);

  useEffect(() => {
    if (settings.data) setForm(fromSettings(settings.data));
  }, [settings.data]);

  const save = async () => {
    if (!form.api_base.trim() || !form.model.trim()) {
      toast('请填写 API 地址和模型名', 'error');
      return;
    }
    setBusy(true);
    try {
      const res = await adminApi.patchLlmSettings(payloadOf(form));
      toast(res.has_key ? '模型配置已保存并生效' : '已保存；当前仍缺少可用密钥，问答会降级为抽取式');
      setForm(fromSettings(res));
      settings.reload();
    } catch (err) {
      toast(err instanceof Error ? err.message : '保存失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  const test = async () => {
    if (!form.api_base.trim() || !form.model.trim()) {
      toast('请先填写 API 地址和模型名', 'error');
      return;
    }
    setTesting(true);
    setTestResult(null);
    try {
      const res = await adminApi.testLlmSettings(payloadOf(form));
      setTestResult(res);
      toast(`连通正常，模型回复：${res.reply || 'OK'}（${res.took_ms}ms）`);
    } catch (err) {
      toast(err instanceof Error ? err.message : '连通测试失败', 'error');
    } finally {
      setTesting(false);
    }
  };

  const clearKey = async () => {
    if (!window.confirm('清除管理后台保存的模型 API Key？如果系统环境变量里另有密钥，仍会继续使用。')) return;
    setBusy(true);
    try {
      const res = await adminApi.patchLlmSettings({ clear_api_key: true });
      setForm(fromSettings(res));
      settings.reload();
      toast('已清除后台保存的密钥');
    } catch (err) {
      toast(err instanceof Error ? err.message : '清除失败', 'error');
    } finally {
      setBusy(false);
    }
  };

  const setField = <K extends keyof ModelForm>(key: K, value: ModelForm[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }));
    setTestResult(null);
  };

  return (
    <div style={{ display: 'grid', gap: 16 }}>
      <div className={`admin-card notice ${settings.data?.configured ? 'notice-ok' : 'notice-warn'}`}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <strong>{settings.data?.configured ? '模型已配置' : '当前没有可用的模型 Key'}</strong>
          <span className={`chip ${settings.data?.configured ? '' : 'gold'}`}>
            {settings.data?.model || '抽取式降级'}
          </span>
          {settings.data?.has_key ? (
            <span className="chip muted">
              密钥 {settings.data.key_hint || '已保存'}
              {settings.data.key_source === 'env' ? ' · 来自环境变量' : ' · 来自后台保存'}
            </span>
          ) : null}
        </div>
        <p style={{ margin: '8px 0 0', fontSize: 12.5, color: 'var(--muted)', lineHeight: 1.7 }}>
          保存后会立即应用到下一次问答，不需要重启。API Key 只保存在后端数据目录的 runtime_settings.json，不回显到页面；
          如配置了环境变量 <code>{settings.data?.api_key_env || 'XJ_LLM_API_KEY'}</code>，未在后台填写时也会自动使用。
        </p>
      </div>

      <div className="grid-2">
        <section className="admin-card">
          <div className="toolbar">
            <h2>切换模型</h2>
            <span className="grow" />
            {PRESETS.map((preset) => (
              <button
                key={preset.name}
                type="button"
                className="admin-btn admin-btn-sm"
                onClick={() => setForm((prev) => ({ ...prev, api_base: preset.api_base, model: preset.model }))}
              >
                {preset.name}
              </button>
            ))}
          </div>
          {settings.loading && !settings.data ? (
            <Loading />
          ) : settings.error && !settings.data ? (
            <ErrorState message={settings.error} onRetry={settings.reload} />
          ) : (
            <div style={{ display: 'grid', gap: 12, marginTop: 12 }}>
              <div>
                <label className="admin-label">API 地址（OpenAI 兼容）</label>
                <input
                  className="admin-input"
                  value={form.api_base}
                  onChange={(event) => setField('api_base', event.target.value)}
                  placeholder="https://api.deepseek.com/v1"
                />
              </div>
              <div>
                <label className="admin-label">模型名</label>
                <input
                  className="admin-input"
                  value={form.model}
                  onChange={(event) => setField('model', event.target.value)}
                  placeholder="deepseek-chat"
                />
              </div>
              <div>
                <label className="admin-label">API Key（留空表示保持已保存的密钥）</label>
                <input
                  className="admin-input"
                  type="password"
                  autoComplete="new-password"
                  value={form.api_key}
                  onChange={(event) => setField('api_key', event.target.value)}
                  placeholder={settings.data?.has_key ? `已配置 ${settings.data.key_hint}，留空不修改` : '粘贴模型服务的 API Key'}
                />
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 10 }}>
                <div>
                  <label className="admin-label">temperature</label>
                  <input className="admin-input" type="number" step={0.05} min={0} max={2} value={form.temperature}
                    onChange={(event) => setField('temperature', Number(event.target.value))} />
                </div>
                <div>
                  <label className="admin-label">max_tokens</label>
                  <input className="admin-input" type="number" step={50} min={16} max={32768} value={form.max_tokens}
                    onChange={(event) => setField('max_tokens', Number(event.target.value))} />
                </div>
                <div>
                  <label className="admin-label">超时（秒）</label>
                  <input className="admin-input" type="number" step={1} min={1} max={120} value={form.timeout_sec}
                    onChange={(event) => setField('timeout_sec', Number(event.target.value))} />
                </div>
              </div>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <button type="button" className="admin-btn primary" disabled={busy || testing} onClick={() => void save()}>
                  {busy ? '保存中…' : '保存并应用'}
                </button>
                <button type="button" className="admin-btn" disabled={busy || testing} onClick={() => void test()}>
                  {testing ? '正在测试…' : '⚡ 测试连通'}
                </button>
                {settings.data?.has_key && settings.data.key_source === 'stored' ? (
                  <button type="button" className="admin-btn danger" disabled={busy || testing} onClick={() => void clearKey()}>
                    清除后台保存的 Key
                  </button>
                ) : null}
              </div>
              {testResult ? (
                <div className="chip" style={{ justifyContent: 'flex-start', padding: '10px 12px', whiteSpace: 'normal', lineHeight: 1.7 }}>
                  连通成功 · {testResult.model} · {testResult.took_ms}ms · 回复：{testResult.reply || 'OK'}
                </div>
              ) : null}
            </div>
          )}
        </section>

        <section className="admin-card">
          <h2>切换模型时注意什么</h2>
          <div style={{ marginTop: 12, color: 'var(--muted)', fontSize: 13, lineHeight: 1.9 }}>
            <p>• 只接 <strong>OpenAI 兼容</strong>的 Chat Completions 接口；地址一般以 <code>/v1</code> 结尾。</p>
            <p>• 换模型后先点一次“测试连通”，确认 Key、地址和模型名都有效，再让游客提问。</p>
            <p>• 模型名必须属于该 Key 所在的项目；例如共用一把 DashScope Key 时，不要误填 DeepSeek 的模型名。</p>
            <p>• 模型只负责“查库后作答”，知识来源和引用仍由现有 RAG 工具提供；换模型不会自动把景区知识塞进提示词。</p>
            <p>• 没有配置或云服务失败时，系统仍可用资料原文抽取式回答，不会让对话卡死。</p>
            <p>• 这个页面的密钥只发给本机后端；请不要在公共电脑上保存，也不要把它截图外传。</p>
          </div>
        </section>
      </div>
    </div>
  );
}
