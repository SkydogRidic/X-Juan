import { api, downloadFile } from './http';
import type {
  AdminArea,
  AdminChunk,
  AdminDoc,
  AdminReport,
  AdminUser,
  ApiKey,
  AreaPublic,
  AreaSettings,
  Attraction,
  AuditEntry,
  AsrTranscript,
  AvatarInfo,
  ChunkDetail,
  CloneTask,
  DashboardData,
  EmotionResult,
  Hit,
  LocateResult,
  LoginResponse,
  LlmSettings,
  LlmSettingsPatch,
  LlmTestResult,
  MetaInfo,
  Narration,
  Overview,
  ProactiveLog,
  ProactiveResult,
  ProgressResult,
  RecommendResult,
  RoutePlan,
  Scene,
  SearchTestResult,
  SkillInfo,
  SystemUser,
  VoiceInfo,
  VoiceList,
  VoiceProviderStatus,
  VoiceSettingsPatch,
} from './types';

export interface VoicePreview {
  text: string;
  voice_id: string;
  speed: number;
  expression: string;
  note: string;
}

export const publicApi = {
  scenes: () => api<Scene[]>('/api/public/scenes'),
  areas: () => api<AreaPublic[]>('/api/public/areas'),
  attractions: (areaId: string) => api<Attraction[]>(`/api/public/areas/${encodeURIComponent(areaId)}/attractions`),
  attraction: (attractionId: string) => api<Attraction>(`/api/public/attractions/${encodeURIComponent(attractionId)}`),
  avatar: (areaId: string) => api<AvatarInfo>(`/api/public/areas/${encodeURIComponent(areaId)}/avatar`),

  recommend: (body: {
    area_id: string;
    session_id?: string;
    interests?: string[];
    duration_min?: number;
    pace?: string;
    start_attraction_id?: string;
  }) => api<RecommendResult>('/api/public/routes/recommend', { method: 'POST', body }),
  selectRoute: (routeId: string) => api<{ route: RoutePlan }>(`/api/public/routes/${routeId}/select`, { method: 'POST' }),
  narration: (routeId: string) => api<Narration>(`/api/public/routes/${routeId}/narration`),
  routeState: (routeId: string) => api<RoutePlan>(`/api/public/routes/${routeId}/state`),
  progress: (routeId: string, action: string, index?: number) =>
    api<ProgressResult>(`/api/public/routes/${routeId}/progress`, {
      method: 'POST',
      body: index === undefined ? { action } : { action, index },
    }),

  locate: (body: { area_id: string; mode?: string; attraction_id?: string | null; code?: string | null; route_id?: string | null }) =>
    api<LocateResult>('/api/public/locate', { method: 'POST', body }),

  chunk: (chunkId: number) => api<ChunkDetail>(`/api/public/chunks/${chunkId}`),
  search: (body: { area_id: string; q: string; top_k?: number }) =>
    api<{ qa_id: number; hits: Hit[] }>('/api/public/search', { method: 'POST', body }),

  emotion: (body: { text: string; area_id?: string; qa_id?: number; session_id?: string }) =>
    api<EmotionResult>('/api/public/emotion/analyze', { method: 'POST', body }),
  feedback: (qaId: number, content: string) => api('/api/public/feedback', { method: 'POST', body: { qa_id: qaId, content } }),
  reaction: (body: { reaction: string; area_id?: string; qa_id?: number | null; session_id: string; emoji?: string }) =>
    api('/api/public/reactions', { method: 'POST', body }),
  voicePreview: (areaId: string, text: string) =>
    api<VoicePreview>('/api/public/voice/preview', { method: 'POST', body: { area_id: areaId, text } }),
  transcribe: (blob: Blob, filename = 'speech.webm') => {
    const form = new FormData();
    form.append('file', blob, filename);
    return api<AsrTranscript>('/api/public/asr/transcribe', { method: 'POST', body: form, auth: false });
  },

  switchScene: (body: { to_area_id: string; from_area_id?: string | null; session_id: string }) =>
    api<{ area: AreaPublic; scene: Scene }>('/api/public/scenes/switch', { method: 'POST', body }),

  proactiveTrigger: (body: { area_id: string; session_id: string; attraction_id?: string; route_id?: string; dwell_sec?: number }) =>
    api<ProactiveResult>('/api/public/proactive/trigger', { method: 'POST', body }),
  proactiveRespond: (logId: number, action: string) =>
    api<{ id: number; status: string }>(`/api/public/proactive/${logId}/respond`, { method: 'POST', body: { action } }),
  proactivePref: () => api<{ enabled: boolean }>('/api/public/proactive/pref'),

  session: (sessionId: string) => api(`/api/public/sessions/${encodeURIComponent(sessionId)}`),
};

export interface DocQuery {
  area_id?: string;
  status?: string;
  q?: string;
  limit?: number;
  offset?: number;
}

function qs(params: Record<string, string | number | undefined | null>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') query.set(key, String(value));
  }
  const text = query.toString();
  return text ? `?${text}` : '';
}

export const adminApi = {
  login: (username: string, password: string) =>
    api<LoginResponse>('/api/admin/login', { method: 'POST', body: { username, password }, auth: false }),
  me: () => api<AdminUser>('/api/admin/me'),
  overview: () => api<Overview>('/api/admin/overview'),
  meta: () => api<MetaInfo>('/api/admin/meta'),
  llmSettings: () => api<LlmSettings>('/api/admin/settings/llm'),
  patchLlmSettings: (body: LlmSettingsPatch) =>
    api<LlmSettings>('/api/admin/settings/llm', { method: 'PATCH', body }),
  testLlmSettings: (body: LlmSettingsPatch) =>
    api<LlmTestResult>('/api/admin/settings/llm/test', { method: 'POST', body }),
  voiceSettings: () => api<VoiceProviderStatus>('/api/admin/settings/voice'),
  patchVoiceSettings: (body: VoiceSettingsPatch) =>
    api<VoiceProviderStatus>('/api/admin/settings/voice', { method: 'PATCH', body }),
  dashboard: (areaId?: string, days?: number) => api<DashboardData>(`/api/admin/dashboard${qs({ area_id: areaId, days })}`),

  docs: (query: DocQuery = {}) => api<AdminDoc[]>(`/api/admin/docs${qs({ ...query })}`),
  uploadDoc: (form: FormData) => api<AdminDoc>('/api/admin/docs', { method: 'POST', body: form }),
  docChunks: (docId: number, limit = 200, offset = 0) =>
    api<AdminChunk[]>(`/api/admin/docs/${docId}/chunks${qs({ limit, offset })}`),
  chunkPreview: (form: FormData) => api<{ chunks: unknown[] }>('/api/admin/chunk/preview', { method: 'POST', body: form }),
  patchChunk: (chunkId: number, body: { status?: string; title?: string; content?: string }) =>
    api<{ chunk: AdminChunk }>(`/api/admin/chunks/${chunkId}`, { method: 'PATCH', body }),
  batchChunks: (ids: number[], status: string) =>
    api<{ updated: number }>('/api/admin/chunks/batch', { method: 'POST', body: { ids, status } }),
  rechunkDoc: (docId: number, body: { strategy?: string; max_chars?: number; pair_sentences?: boolean; activate?: boolean }) =>
    api(`/api/admin/docs/${docId}/rechunk`, { method: 'POST', body }),
  deleteDoc: (docId: number) => api(`/api/admin/docs/${docId}`, { method: 'DELETE' }),

  areas: () => api<AdminArea[]>('/api/admin/areas'),
  createArea: (body: { name: string; tag?: string }) => api<AdminArea>('/api/admin/areas', { method: 'POST', body }),
  areaSettings: (areaId: string) => api<AreaSettings>(`/api/admin/areas/${areaId}/settings`),
  patchAreaSettings: (areaId: string, body: { enabled?: boolean; welcome_text?: string; scene_label?: string }) =>
    api<AreaSettings>(`/api/admin/areas/${areaId}/settings`, { method: 'PATCH', body }),
  searchTest: (areaId: string, q: string, topK = 5) =>
    api<SearchTestResult>('/api/admin/search-test', { method: 'POST', body: { area_id: areaId, q, top_k: topK } }),

  avatars: () => api<AvatarInfo[]>('/api/admin/avatars'),
  createAvatar: (body: Partial<AvatarInfo> & { area_id: string; name: string }) =>
    api<AvatarInfo>('/api/admin/avatars', { method: 'POST', body }),
  patchAvatar: (avatarId: number, body: Partial<AvatarInfo>) =>
    api<AvatarInfo>(`/api/admin/avatars/${avatarId}`, { method: 'PATCH', body }),
  activateAvatar: (avatarId: number) => api(`/api/admin/avatars/${avatarId}/activate`, { method: 'POST' }),
  deleteAvatar: (avatarId: number) => api(`/api/admin/avatars/${avatarId}`, { method: 'DELETE' }),

  voices: () => api<VoiceList>('/api/admin/voices'),
  importVoice: (body: { name: string; speaker_id: string; speaker_kind: string; authorized: boolean }) =>
    api<VoiceInfo>('/api/admin/voices/import', { method: 'POST', body }),
  createLocalVoice: (form: FormData) =>
    api<VoiceInfo>('/api/admin/voices/local', { method: 'POST', body: form }),
  trainVoice: (form: FormData) => api<VoiceInfo>('/api/admin/voices/train', { method: 'POST', body: form }),
  activateVoice: (voiceId: string, areaId: string) =>
    api<{ avatar_id: number; area_id: string; voice_id: string }>(`/api/admin/voices/${encodeURIComponent(voiceId)}/activate`, {
      method: 'POST', body: { area_id: areaId },
    }),
  deleteVoice: (voiceId: string) =>
    api<{ deleted: boolean; id: string; name: string }>(`/api/admin/voices/${encodeURIComponent(voiceId)}`, {
      method: 'DELETE',
    }),
  checkVoice: (voiceId: string) =>
    api<{ id: string; speaker_id: string; status: number | null; model_type?: number; message: string }>(
      `/api/admin/voices/${encodeURIComponent(voiceId)}/check`, { method: 'POST' },
    ),
  previewVoice: async (voiceId: string, text: string): Promise<Blob> => {
    const response = await api<Response>(`/api/admin/voices/${encodeURIComponent(voiceId)}/preview`, {
      method: 'POST', body: { text }, raw: true,
    });
    return response.blob();
  },

  skills: () => api<SkillInfo[]>('/api/admin/skills'),
  setSkillEnabled: (name: string, enabled: boolean) =>
    api<SkillInfo>(`/api/admin/skills/${encodeURIComponent(name)}`, { method: 'PATCH', body: { enabled } }),

  cloneTasks: () => api<CloneTask[]>('/api/admin/clone/tasks'),
  createCloneTask: (form: FormData) => api<CloneTask>('/api/admin/clone/tasks', { method: 'POST', body: form }),
  cancelCloneTask: (taskId: number) => api(`/api/admin/clone/tasks/${taskId}/cancel`, { method: 'POST' }),
  deleteCloneTask: (taskId: number) => api(`/api/admin/clone/tasks/${taskId}`, { method: 'DELETE' }),

  reports: () => api<AdminReport[]>('/api/admin/reports'),
  createReport: (body: { area_id?: string; start_date?: string; end_date?: string; compare?: boolean; save?: boolean }) =>
    api<AdminReport>('/api/admin/reports', { method: 'POST', body }),
  report: (reportId: number) => api<AdminReport>(`/api/admin/reports/${reportId}`),
  exportReport: (reportId: number, format: 'csv' | 'json') =>
    downloadFile(`/api/admin/reports/${reportId}/export?format=${format}`, `report-${reportId}.${format}`),

  statsHot: (limit = 10, areaId?: string) => api<{ total: number; distinct: number; today: number; rows: { q: string; count: number }[] }>(`/api/admin/stats/hot${qs({ limit, area_id: areaId })}`),
  statsQuestions: () => api<unknown[]>('/api/admin/stats/questions'),

  users: () => api<SystemUser[]>('/api/admin/users'),
  createUser: (body: { username: string; password: string; role: string }) => api<SystemUser>('/api/admin/users', { method: 'POST', body }),
  patchUser: (userId: number, body: { role?: string; status?: string; password?: string }) =>
    api<SystemUser>(`/api/admin/users/${userId}`, { method: 'PATCH', body }),
  deleteUser: (userId: number) => api(`/api/admin/users/${userId}`, { method: 'DELETE' }),

  audit: (params: { limit?: number; actor?: string; action?: string } = {}) => api<AuditEntry[]>(`/api/admin/audit${qs(params)}`),

  apiKeys: () => api<ApiKey[]>('/api/admin/api-keys'),
  createApiKey: (body: { client_name: string; daily_limit?: number }) => api<ApiKey>('/api/admin/api-keys', { method: 'POST', body }),
  patchApiKey: (keyId: number, body: { status?: string; daily_limit?: number }) =>
    api<ApiKey>(`/api/admin/api-keys/${keyId}`, { method: 'PATCH', body }),

  feedback: (status?: string, limit = 100) => api<unknown[]>(`/api/admin/feedback${qs({ status, limit })}`),
  patchFeedback: (feedbackId: number, body: { status: string; note?: string }) =>
    api(`/api/admin/feedback/${feedbackId}`, { method: 'PATCH', body }),
};
