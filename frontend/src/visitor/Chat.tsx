import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { publicApi } from '../api/endpoints';
import { streamAsk } from '../api/sse';
import type { AskDone, ChunkDetail, Citation, Hit } from '../api/types';
import { DigitalHumanStage, type SpeakRequest } from '../avatar/DigitalHumanStage';
import type { AvatarState, Emotion } from '../avatar/types';
import { Modal } from '../components/Modal';
import { useToast } from '../components/Toast';
import { useApi } from '../lib/hooks';
import { emotionLabel, splitCitations } from '../lib/format';
import { useVisitor } from './VisitorContext';

interface ChatMsg {
  id: number;
  role: 'user' | 'assistant';
  text: string;
  streaming?: boolean;
  /** 回答已完成、正在等 TTS 音频；此时文本与引用先隐藏，只显示“正在渲染声音”。 */
  rendering?: boolean;
  error?: string;
  speechError?: string;
  qaId?: number;
  citations?: Citation[];
  sources?: Hit[];
  emotion?: string;
  enough?: boolean;
  disclaimer?: string;
}

const QUICK_EMOJIS = ['😊', '😂', '😮', '😢', '💡'];

const EMOJI_TO_EMOTION: Record<string, Emotion> = {
  '😊': 'happy',
  '😂': 'happy',
  '😮': 'surprised',
  '😢': 'sad',
  '💡': 'thinking',
};

let msgSeq = 1;
let speakSeq = 1;

function mapEmotion(emotion?: string): Emotion {
  switch (emotion) {
    case 'happy':
    case 'sad':
    case 'angry':
    case 'surprised':
    case 'neutral':
    case 'thinking':
    case 'shy':
      return emotion;
    case 'fearful':
    case 'disgusted':
      return 'sad';
    default:
      return 'neutral';
  }
}

export function Chat() {
  const { scene, sessionId } = useVisitor();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { toast } = useToast();

  const avatar = scene?.avatar;
  const welcome = avatar?.welcome_text || scene?.welcome_text || '您好，我是您的景区讲解员，有什么想了解的？';

  const [messages, setMessages] = useState<ChatMsg[]>(() => [{ id: msgSeq++, role: 'assistant', text: welcome }]);
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [stageState, setStageState] = useState<AvatarState>('idle');
  const [emotion, setEmotion] = useState<Emotion>('happy');
  const [speakRequest, setSpeakRequest] = useState<SpeakRequest | null>(null);
  const [activeChunk, setActiveChunk] = useState<ChunkDetail | null>(null);
  const [chunkLoading, setChunkLoading] = useState(false);
  const [micOpen, setMicOpen] = useState(false);
  const [micText, setMicText] = useState('');
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [micError, setMicError] = useState('');
  const [recordElapsed, setRecordElapsed] = useState(0);
  const [emojiOpen, setEmojiOpen] = useState(false);
  const [proactive, setProactive] = useState<{ id: number; content: string; name: string } | null>(null);
  const [proactiveBusy, setProactiveBusy] = useState(false);

  const { data: attractions } = useApi(() => (scene ? publicApi.attractions(scene.id) : Promise.resolve([])), [scene?.id]);

  const abortRef = useRef<AbortController | null>(null);
  const sentQueryRef = useRef(false);
  const lastQuestionRef = useRef('');
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const pendingSpeechMsgRef = useRef<number | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const recorderStreamRef = useRef<MediaStream | null>(null);
  const recorderChunksRef = useRef<Blob[]>([]);
  const recorderDiscardRef = useRef(false);
  const recorderTimerRef = useRef<number | null>(null);
  const recordStartRef = useRef(0);
  const speakSpeed = avatar?.speed && avatar.speed > 0 ? avatar.speed : 1;

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [messages]);

  useEffect(() => () => abortRef.current?.abort(), []);

  useEffect(() => () => {
    recorderDiscardRef.current = true;
    try {
      if (recorderRef.current && recorderRef.current.state !== 'inactive') recorderRef.current.stop();
    } catch {
      /* ignore cleanup failure */
    }
    if (recorderTimerRef.current !== null) window.clearInterval(recorderTimerRef.current);
    recorderStreamRef.current?.getTracks().forEach((track) => track.stop());
  }, []);

  useEffect(() => {
    if (!scene) return;
    pendingSpeechMsgRef.current = null;
    setMessages([{ id: msgSeq++, role: 'assistant', text: welcome }]);
    setSpeakRequest(null);
    setBusy(false);
    setStageState('idle');
    setEmotion('happy');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scene?.id]);

  const patch = (id: number, updater: Partial<ChatMsg> | ((msg: ChatMsg) => Partial<ChatMsg>)) => {
    setMessages((prev) => prev.map((msg) => (msg.id === id ? { ...msg, ...(typeof updater === 'function' ? updater(msg) : updater) } : msg)));
  };

  const openChunk = async (chunkId: number) => {
    setChunkLoading(true);
    try {
      const chunk = await publicApi.chunk(chunkId);
      setActiveChunk(chunk);
    } catch (err) {
      toast(err instanceof Error ? err.message : '知识块加载失败', 'error');
    } finally {
      setChunkLoading(false);
    }
  };

  const send = async (raw: string) => {
    const question = raw.trim();
    if (!question || !scene || !sessionId || busy) return;
    lastQuestionRef.current = question;
    pendingSpeechMsgRef.current = null;
    const assistantId = msgSeq++;
    setMessages((prev) => [
      ...prev,
      { id: msgSeq++, role: 'user', text: question },
      { id: assistantId, role: 'assistant', text: '', streaming: true },
    ]);
    setInput('');
    setBusy(true);
    setStageState('thinking');
    setEmotion('thinking');
    setEmojiOpen(false);

    const controller = new AbortController();
    abortRef.current = controller;
    let failed = false;

    const fail = (message: string) => {
      failed = true;
      patch(assistantId, { streaming: false, rendering: false, error: message });
      setStageState('idle');
      setBusy(false);
      toast(message, 'error');
    };

    try {
      await streamAsk(
        { q: question, area_id: scene.id, session_id: sessionId, top_k: 5 },
        {
          onMeta: (meta) => {
            setMessages((prev) => prev.map((msg) => (msg.id === assistantId ? { ...msg, qaId: meta.qa_id } : msg)));
          },
          onSearch: () => setStageState('thinking'),
          onReset: () => patch(assistantId, { text: '' }),
          onDelta: (text) => {
            patch(assistantId, (msg) => ({ text: msg.text + text }));
          },
          onDone: (done: AskDone) => {
            const willSpeak = Boolean(done.answer);
            patch(assistantId, {
              text: done.answer || '（未生成回答）',
              streaming: false,
              rendering: willSpeak,
              citations: done.citations,
              sources: done.sources,
              emotion: done.emotion?.emotion,
              enough: done.enough,
              disclaimer: done.disclaimer,
            });
            setEmotion(mapEmotion(done.emotion?.emotion));
            if (willSpeak) {
              pendingSpeechMsgRef.current = assistantId;
              setStageState('rendering');
              setSpeakRequest({ id: speakSeq++, text: done.answer, speed: speakSpeed });
            } else {
              setStageState('idle');
              setBusy(false);
            }
          },
          onError: (message) => fail(message),
        },
        controller.signal,
      );
      if (!failed) {
        // 流结束时若没有 done 事件（异常断开），兜底收尾
        if (pendingSpeechMsgRef.current === null) {
          setBusy(false);
          setStageState((prev) => (prev === 'thinking' ? 'idle' : prev));
        }
      }
    } catch (err) {
      if ((err as Error)?.name === 'AbortError') return;
      fail(err instanceof Error ? err.message : '问答服务暂时不可用');
    } finally {
      abortRef.current = null;
    }
  };

  /** 适配器真正开始播放音频时才揭开文本；文本与声音同步出现。 */
  const handleSpeakStart = () => {
    const pendingId = pendingSpeechMsgRef.current;
    if (pendingId !== null) {
      patch(pendingId, { rendering: false, speechError: undefined });
      pendingSpeechMsgRef.current = null;
    }
    setStageState('speaking');
    setBusy(false);
  };

  /** 音频渲染失败时仍然显示文本，避免用户一直看着“正在渲染声音”。 */
  const handleSpeakError = (message: string) => {
    const pendingId = pendingSpeechMsgRef.current;
    if (pendingId !== null) {
      patch(pendingId, { rendering: false, speechError: message });
      pendingSpeechMsgRef.current = null;
    }
    setStageState('idle');
    setBusy(false);
    toast(`声音暂时不可用：${message}（已先显示文字）`, 'error');
  };

  useEffect(() => {
    const preset = searchParams.get('q');
    if (!preset || !scene || sentQueryRef.current) return;
    sentQueryRef.current = true;
    navigate('/visitor/chat', { replace: true });
    void send(preset);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams, scene?.id]);

  const lastAssistant = useMemo(() => [...messages].reverse().find((msg) => msg.role === 'assistant' && !msg.streaming), [messages]);

  const reaction = async (kind: string, emoji?: string) => {
    if (!scene) return;
    try {
      await publicApi.reaction({ reaction: kind, area_id: scene.id, qa_id: lastAssistant?.qaId ?? null, session_id: sessionId, emoji });
      toast(kind === 'dislike' ? '收到，会继续改进讲解' : '感谢反馈');
    } catch (err) {
      toast(err instanceof Error ? err.message : '反馈失败', 'error');
    }
  };

  const speakAgain = (speed: number) => {
    if (!lastAssistant?.text) return;
    pendingSpeechMsgRef.current = null;
    setStageState('rendering');
    setBusy(true);
    setSpeakRequest({ id: speakSeq++, text: lastAssistant.text, speed });
  };

  const triggerProactive = async () => {
    if (!scene || proactiveBusy) return;
    setProactiveBusy(true);
    try {
      const res = await publicApi.proactiveTrigger({
        area_id: scene.id,
        session_id: sessionId,
        attraction_id: attractions?.[0]?.id,
        dwell_sec: 45,
      });
      if (res.triggered && res.id && res.content) {
        setProactive({ id: res.id, content: res.content, name: res.attraction_name || '' });
      } else {
        toast(res.reason === 'cooldown' ? '主动讲解太频繁啦，稍后再试' : '暂无合适的主动讲解', 'error');
      }
    } catch (err) {
      toast(err instanceof Error ? err.message : '主动讲解暂不可用', 'error');
    } finally {
      setProactiveBusy(false);
    }
  };

  const respondProactive = async (action: 'accepted' | 'dismissed') => {
    if (!proactive) return;
    try {
      await publicApi.proactiveRespond(proactive.id, action);
      if (action === 'accepted') {
        setSpeakRequest({ id: speakSeq++, text: proactive.content, speed: speakSpeed });
        setStageState('rendering');
        setBusy(true);
      }
      setProactive(null);
    } catch (err) {
      toast(err instanceof Error ? err.message : '操作失败', 'error');
    }
  };

  const clearRecorderTimer = () => {
    if (recorderTimerRef.current !== null) {
      window.clearInterval(recorderTimerRef.current);
      recorderTimerRef.current = null;
    }
  };

  const releaseRecorderTracks = () => {
    recorderStreamRef.current?.getTracks().forEach((track) => track.stop());
    recorderStreamRef.current = null;
  };

  const stopRecording = (discard = false) => {
    recorderDiscardRef.current = discard;
    const recorder = recorderRef.current;
    if (recorder && recorder.state !== 'inactive') {
      try {
        recorder.stop();
      } catch {
        releaseRecorderTracks();
        clearRecorderTimer();
        setRecording(false);
      }
    } else {
      releaseRecorderTracks();
      clearRecorderTimer();
      setRecording(false);
    }
  };

  const openMic = () => {
    setMicOpen(true);
    setMicText('');
    setMicError('');
    setRecordElapsed(0);
  };

  const closeMic = () => {
    if (recording) stopRecording(true);
    else if (transcribing) setTranscribing(false);
    setRecording(false);
    clearRecorderTimer();
    setMicOpen(false);
    setMicError('');
  };

  const startRecording = async () => {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setMicError('当前浏览器不支持麦克风录音，请改用文字输入。');
      return;
    }
    setMicError('');
    setMicText('');
    setRecordElapsed(0);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      recorderStreamRef.current = stream;
      const recorder = new MediaRecorder(stream);
      recorderRef.current = recorder;
      recorderChunksRef.current = [];
      recorderDiscardRef.current = false;
      recordStartRef.current = Date.now();
      recorder.ondataavailable = (event) => {
        if (event.data.size > 0) recorderChunksRef.current.push(event.data);
      };
      recorder.onstop = () => {
        clearRecorderTimer();
        releaseRecorderTracks();
        setRecording(false);
        if (recorderDiscardRef.current) return;
        const blob = new Blob(recorderChunksRef.current, { type: recorder.mimeType || 'audio/webm' });
        if (!blob.size) {
          setMicError('没有录到有效音频，请再试一次。');
          return;
        }
        const mime = blob.type || recorder.mimeType || 'audio/webm';
        const ext = mime.includes('ogg') ? 'ogg' : mime.includes('mp4') ? 'm4a' : mime.includes('wav') ? 'wav' : 'webm';
        setTranscribing(true);
        void publicApi
          .transcribe(blob, `question.${ext}`)
          .then((res) => {
            setMicText(res.text);
            if (!res.text.trim()) setMicError('没有识别到清晰语音，请重新录音或直接用文字输入。');
          })
          .catch((err: unknown) => setMicError(err instanceof Error ? err.message : '语音识别失败，请重试或改用文字输入。'))
          .finally(() => setTranscribing(false));
      };
      recorder.start(250);
      setRecording(true);
      recorderTimerRef.current = window.setInterval(() => {
        const seconds = (Date.now() - recordStartRef.current) / 1000;
        setRecordElapsed(seconds);
        if (seconds >= 30 && recorder.state === 'recording') recorder.stop();
      }, 250);
    } catch (err) {
      releaseRecorderTracks();
      clearRecorderTimer();
      setRecording(false);
      setMicError(err instanceof Error ? `无法使用麦克风：${err.message}` : '无法使用麦克风，请检查浏览器权限。');
    }
  };

  const sendMic = () => {
    const question = micText.trim();
    if (!question) return;
    setMicOpen(false);
    setMicText('');
    setMicError('');
    void send(question);
  };

  if (!scene) return null;

  const citations = lastAssistant?.citations ?? [];
  const captionText = (() => {
    const last = messages[messages.length - 1];
    if (!last) return welcome;
    if (last.role === 'assistant') {
      if (last.streaming) return '正在思考中…';
      if (last.rendering) return '正在渲染声音…';
      return last.text || welcome;
    }
    return `关于「${last.text.slice(0, 24)}」，正在查找资料…`;
  })();
  const stateChip = stageState === 'thinking'
    ? '检索中'
    : stageState === 'rendering'
      ? '渲染声音中'
      : stageState === 'speaking'
        ? '讲解中'
        : '在线';
  const isPendingMessage = (msg: ChatMsg) =>
    msg.role === 'assistant' && Boolean(msg.streaming || msg.rendering);

  return (
    <div>
      <div className="chat-grid">
        <div>
          <DigitalHumanStage
            scene={{
              areaId: scene.id,
              areaName: scene.name,
              avatarName: avatar?.name ?? '景区讲解员',
              welcomeText: welcome,
              appearance: avatar?.appearance,
              outfit: avatar?.outfit,
              voice: avatar?.voice ?? null,
            }}
            state={stageState}
            emotion={emotion}
            speakRequest={speakRequest}
            onSpeakEnd={() => setStageState('idle')}
            onSpeakStart={handleSpeakStart}
            onSpeakError={handleSpeakError}
            caption={captionText}
            className="stage-frame"
          />
          <div className="card" style={{ padding: 16, marginTop: 14, display: 'grid', gap: 8 }}>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <span className="chip">讲解人 · {avatar?.name ?? '—'}</span>
              <span className="chip muted">情绪 · {emotionLabel(emotion)}</span>
            </div>
            <p style={{ fontSize: 12.5, color: 'var(--muted)' }}>
              {avatar?.appearance || '形象配置来自管理端数字人档案。'}
              {avatar?.outfit ? ` · ${avatar.outfit}` : ''}
            </p>
            <button type="button" className="btn btn-sm btn-ghost" onClick={triggerProactive} disabled={proactiveBusy}>
              ✦ 主动讲解一处
            </button>
          </div>
        </div>

        <section className="card chat-panel">
          <div className="chat-panel-head">
            <div>
              <h2>与{avatar?.name ?? '讲解员'}对话</h2>
              <p style={{ fontSize: 12, color: 'var(--muted)' }}>{scene.name} · 基于景区知识库</p>
            </div>
            <span className="chip">{stateChip}</span>
          </div>

          <div className="messages">
            {messages.map((msg) => (
              <div className={`msg ${msg.role}`} key={msg.id}>
                <span className="msg-role">{msg.role === 'user' ? '你' : avatar?.name ?? '讲解员'}</span>
                <div className={`bubble ${isPendingMessage(msg) ? 'streaming' : ''}`}>
                  {isPendingMessage(msg) ? (
                    msg.rendering ? '正在渲染声音…' : '正在思考中…'
                  ) : msg.role === 'assistant' && msg.citations?.length
                    ? splitCitations(msg.text).map((part, index) =>
                        part.type === 'text' ? (
                          <span key={index}>{part.text}</span>
                        ) : (
                          <button
                            key={index}
                            type="button"
                            className="cite"
                            title={msg.citations?.[(part.index ?? 1) - 1]?.title || '查看引用'}
                            onClick={() => {
                              const citation = msg.citations?.[(part.index ?? 1) - 1];
                              if (citation) void openChunk(citation.chunk_id);
                            }}
                          >
                            {part.index}
                          </button>
                        ),
                      )
                    : msg.text || ''}
                </div>
                {msg.role === 'assistant' && !isPendingMessage(msg) && msg.error ? <span style={{ fontSize: 12, color: 'var(--bad)' }}>{msg.error}</span> : null}
                {msg.role === 'assistant' && !isPendingMessage(msg) && msg.speechError ? (
                  <span style={{ fontSize: 12, color: 'var(--bad)' }}>声音未生成：{msg.speechError}（文字已显示）</span>
                ) : null}
                {msg.role === 'assistant' && !isPendingMessage(msg) && msg.disclaimer ? (
                  <span style={{ fontSize: 11.5, color: 'var(--muted)' }}>{msg.disclaimer}</span>
                ) : null}
                {msg.role === 'assistant' && !isPendingMessage(msg) && msg.sources?.length ? (
                  <div className="msg-sources">
                    {msg.sources.slice(0, 4).map((source) => (
                      <button
                        key={source.chunk_id}
                        type="button"
                        className="source-chip"
                        title={source.title || source.doc_name || `知识块 ${source.chunk_id}`}
                        onClick={() => void openChunk(source.chunk_id)}
                      >
                        {source.title || source.doc_name || `知识块 #${source.chunk_id}`}
                      </button>
                    ))}
                  </div>
                ) : null}
                {msg.role === 'assistant' && !isPendingMessage(msg) && msg.enough === false ? (
                  <span className="chip muted" style={{ alignSelf: 'flex-start' }}>
                    知识库里没有找到直接答案
                  </span>
                ) : null}
              </div>
            ))}

            {proactive ? (
              <div className="msg assistant">
                <span className="msg-role">主动讲解</span>
                <div className="bubble" style={{ borderColor: 'rgba(185,138,60,.4)', background: 'var(--gold-soft)' }}>
                  {proactive.name ? <b>{proactive.name}：</b> : null}
                  {proactive.content}
                  <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
                    <button type="button" className="btn btn-sm btn-gold" onClick={() => respondProactive('accepted')}>
                      听听看
                    </button>
                    <button type="button" className="btn btn-sm btn-ghost" onClick={() => respondProactive('dismissed')}>
                      下次吧
                    </button>
                  </div>
                </div>
              </div>
            ) : null}
            <div ref={bottomRef} />
          </div>

          <div className="quickbar">
            <button type="button" disabled={busy || !lastAssistant} onClick={() => reaction('like')}>
              👍 有帮助
            </button>
            <button type="button" disabled={busy || !lastAssistant} onClick={() => reaction('dislike')}>
              👎 不准确
            </button>
            <button
              type="button"
              disabled={busy || !lastQuestionRef.current}
              onClick={() => {
                const q = lastQuestionRef.current;
                if (q) void send(`请换一种更简短的讲法回答：${q}`);
              }}
            >
              ↻ 换一条
            </button>
            <button type="button" disabled={busy || !lastAssistant?.text} onClick={() => speakAgain(speakSpeed * 0.75)}>
              🐢 慢一点讲
            </button>
            <button
              type="button"
              disabled={busy || !lastQuestionRef.current}
              onClick={() => {
                const q = lastQuestionRef.current;
                if (q) void send(`请用三句话以内概括回答：${q}`);
              }}
            >
              ✂ 简洁点
            </button>
            <button type="button" disabled={busy || !lastAssistant} onClick={() => setEmojiOpen((open) => !open)}>
              ☺ 表情
            </button>
            {emojiOpen && (
              <span style={{ display: 'inline-flex', gap: 4 }}>
                {QUICK_EMOJIS.map((emoji) => (
                  <button
                    key={emoji}
                    type="button"
                    onClick={() => {
                      setEmotion(EMOJI_TO_EMOTION[emoji] ?? 'happy');
                      void reaction('emoji', emoji);
                      setEmojiOpen(false);
                    }}
                    style={{ minWidth: 36, justifyContent: 'center' }}
                  >
                    {emoji}
                  </button>
                ))}
              </span>
            )}
          </div>

          <div className="composer">
            <button type="button" className="mic-btn" onClick={openMic} aria-label="语音提问" disabled={busy}>
              🎙
            </button>
            <textarea
              className="textarea"
              rows={1}
              placeholder={`想问${avatar?.name ?? '讲解员'}什么？`}
              value={input}
              disabled={busy}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault();
                  void send(input);
                }
              }}
            />
            <button type="button" className="btn btn-primary send-btn" disabled={busy || !input.trim()} onClick={() => void send(input)}>
              发送
            </button>
          </div>
          <div className="composer-hint">
            <span>回答基于景区知识库，[1] 角标可查看原文。</span>
            <span>{sessionId ? `会话 ${sessionId.slice(0, 8)}` : ''}</span>
          </div>
        </section>
      </div>

      <Modal open={!!activeChunk || chunkLoading} title={activeChunk?.title || '知识块原文'} sub={activeChunk ? `${activeChunk.doc_name ?? ''} · 知识块 #${activeChunk.id}` : '正在加载…'} onClose={() => setActiveChunk(null)} wide>
        {chunkLoading ? (
          <p style={{ color: 'var(--muted)' }}>加载中…</p>
        ) : (
          <p style={{ whiteSpace: 'pre-wrap', fontSize: 14, lineHeight: 1.8 }}>{activeChunk?.content}</p>
        )}
      </Modal>

      <Modal
        open={micOpen}
        title="语音提问"
        sub="按钮录音 → 本机 faster-whisper → 识别为可编辑文字后发送。录音不上传云端，最多 30 秒。"
        onClose={closeMic}
        actions={
          <>
            <button type="button" className="btn btn-ghost btn-sm" onClick={closeMic}>
              取消
            </button>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={!micText.trim() || recording || transcribing || busy}
              onClick={sendMic}
            >
              作为问题发送
            </button>
          </>
        }
      >
        <div className="field">
          <label>录音</label>
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <button
              type="button"
              className={`btn btn-sm ${recording ? 'btn-primary' : 'btn-ghost'}`}
              disabled={transcribing}
              onClick={() => (recording ? stopRecording(false) : void startRecording())}
            >
              {recording ? '■ 停止并识别' : transcribing ? '正在识别…' : '● 开始录音'}
            </button>
            <span style={{ fontSize: 12.5, color: 'var(--muted)' }}>
              {recording
                ? `录音中 ${recordElapsed.toFixed(1)} 秒 / 30 秒`
                : transcribing
                  ? '本机模型正在转写，首次识别可能要等一会…'
                  : '点击开始后请对着麦克风说话'}
            </span>
          </div>
          {micError ? <p role="alert" style={{ margin: '10px 0 0', color: 'var(--bad)', fontSize: 12.5 }}>{micError}</p> : null}
        </div>
        <div className="field">
          <label>识别结果（可以修改，确认后再发送）</label>
          <textarea
            className="textarea"
            placeholder="点击“开始录音”，识别出的文字会出现在这里…"
            value={micText}
            disabled={recording || transcribing}
            onChange={(event) => setMicText(event.target.value)}
          />
        </div>
      </Modal>
    </div>
  );
}
