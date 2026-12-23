export interface AvatarInfo {
  id: number;
  area_id: string;
  name: string;
  appearance: string;
  outfit: string;
  voice_id: string;
  speed: number;
  welcome_text: string;
  status: string;
  source: string;
  /** 当前绑定到 voice_profile 的公开字段；旧数据若只是普通字符串则为空。 */
  voice?: VoiceInfo | null;
  created_at: string;
  updated_at: string;
}

export interface Scene {
  id: string;
  name: string;
  tag: string;
  intro: string;
  enabled: boolean;
  scene_label: string;
  welcome_text: string;
  avatar: AvatarInfo;
  chunks: number;
}

export interface AreaPublic {
  id: string;
  name: string;
  tag: string;
  intro: string;
  attractions: number;
  chunks: number;
}

export interface Attraction {
  id: string;
  name: string;
  location: string;
  params: string;
  core_function: string;
  culture: string;
  highlights: string;
  performance_info: string;
  remark: string;
}

export interface Hit {
  chunk_id: number;
  doc_id?: number;
  attraction_id?: string | null;
  doc_name?: string;
  title?: string;
  parent_text?: string;
  content?: string;
  score: number;
  semantic?: number;
  keyword?: number;
  strategy?: string;
  chunking_version?: string;
}

export interface Citation {
  chunk_id: number;
  title?: string;
  doc_name?: string;
}

export interface AskDone {
  qa_id: number;
  session_id: string;
  answer: string;
  citations?: Citation[];
  sources?: Hit[];
  emotion?: { emotion: string; expression: string; confidence: number };
  enough?: boolean;
  ai_generated?: boolean;
  disclaimer?: string;
  took_ms?: number;
  [key: string]: unknown;
}

export interface AskPayload {
  q: string;
  area_id: string;
  session_id: string;
  top_k?: number;
  source?: string;
}

export interface Performance {
  show_time: string;
  duration_min: number;
  note: string;
}

export interface RouteStop {
  order: number;
  attraction_id: string;
  name: string;
  stay_min: number;
  score: number;
  reason: string;
  narration_focus: string;
  tags: string[];
  performances: Performance[];
  performance_times: string[];
  location: string;
}

export interface RoutePlan {
  id: string;
  area_id: string;
  title: string;
  tags: string;
  total_minutes: number;
  stops: RouteStop[];
  current_index?: number;
  narration_state?: string;
  status?: string;
}

export interface RecommendResult {
  area_id: string;
  interests: string[];
  duration_min: number;
  routes: RoutePlan[];
}

export interface Narration {
  route_id: string;
  index: number;
  total: number;
  attraction_id: string;
  name: string;
  text: string;
  performance_times: string[];
  citations: Citation[];
  prev: number | null;
  next: number | null;
}

export interface ProgressResult {
  route_id: string;
  action: string;
  state: string;
  status: string;
  current_index: number;
  total: number;
  play: boolean;
  skipped: boolean;
  station: Narration;
}

export interface LocateResult {
  area_id: string;
  mode: string;
  confidence: number;
  attraction: { id: string; name: string } | null;
  fallback: boolean;
  message: string;
}

export interface EmotionResult {
  id?: number;
  emotion: string;
  expression: string;
  confidence: number;
  reply: string;
  should_comfort: boolean;
}

export interface ProactiveLog {
  id: number;
  area_id: string;
  session_id: string;
  attraction_id?: string | null;
  route_id?: string | null;
  message?: string;
  talk?: string;
  status?: string;
  responded?: string | null;
  [key: string]: unknown;
}

/** POST /api/public/proactive/trigger 的返回：未触发时只有 triggered/reason。 */
export interface ProactiveResult {
  triggered: boolean;
  reason?: string;
  id?: number;
  trigger_type?: string;
  attraction_id?: string | null;
  attraction_name?: string;
  content?: string;
  expression?: string;
  cooldown_sec?: number;
  remaining_today?: number;
}

export interface ChunkDetail {
  id: number;
  doc_id: number;
  title: string;
  content: string;
  status: string;
  char_count: number;
  attraction_id?: string | null;
  seq?: number;
  strategy?: string;
  doc_name?: string;
  score?: number;
}

/* ---------------- admin ---------------- */

export interface AdminUser {
  user: string;
  role: string;
}

export interface LoginResponse {
  token: string;
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  user: string;
  role: string;
}

export interface Overview {
  areas: number;
  docs: number;
  chunks: number;
  pending_chunks: number;
  questions: number;
  today_questions: number;
  embedding: { provider: string; model: string; dim: number; message: string };
}

export interface MetricBlock {
  period: { start: string; end: string };
  area_id: string;
  questions: number;
  sessions: number;
  distinct_questions: number;
  rated: number;
  positive: number;
  satisfaction_rate: number | null;
  avg_latency_ms: number | null;
  feedback_pending: number;
  route_selections: number;
  enough: boolean;
}

export interface DashboardData {
  generated_at: string;
  period: { start: string; end: string };
  area_id: string;
  metrics: MetricBlock;
  trend: { date: string; questions: number; sessions: number; satisfaction_rate: number | null }[];
  hot_questions: { q: string; count: number }[];
  categories: { name: string; count: number; share: number }[];
  emotions: {
    total: number;
    distribution: { emotion: string; count: number }[];
    negative_share: number;
  };
  routes: { selected: number; top_titles: string[]; top_tags: string[] };
  areas: { id: string; name: string; questions: number; rated: number; positive: number; chunks: number; pending: number }[];
  pipeline: { docs: number; approved_chunks: number; pending_chunks: number; offline_chunks: number; pending_feedback: number };
  enough: boolean;
}

export interface AdminDoc {
  id: number;
  area_id: string;
  area_name?: string;
  name: string;
  doc_type: string;
  source_file: string;
  file_size: number;
  status: string;
  chunk_count: number;
  note: string;
  uploaded_at: string;
  chunking_version: string;
}

export interface AdminChunk {
  id: number;
  doc_id: number;
  attraction_id?: string | null;
  seq: number;
  title: string;
  content: string;
  char_count: number;
  status: string;
  embed_model: string;
  strategy: string;
  chunking_version: string;
  updated_at: string;
  active: boolean;
}

export interface AdminArea extends AreaPublic {
  level: string;
  docs: number;
  hits: number;
  words: number;
  created_at: string;
  enabled?: number;
  welcome_text?: string;
  scene_label?: string;
}

export interface CloneTask {
  id: number;
  area_id: string;
  task_type: string;
  status: string;
  progress: number;
  message: string;
  authorized: number;
  created_at: string;
  finished_at?: string | null;
  [key: string]: unknown;
}

export interface VoiceInfo {
  id: string;
  name: string;
  provider: string;
  model: string;
  speaker_id: string;
  speaker_kind: string;
  status: string;
  progress: number;
  source: string;
  sample_name?: string;
  sample_sha256?: string;
  sample_bytes?: number;
  sample_attached?: boolean;
  reference_text?: string;
  authorized?: boolean;
  created_by?: string;
  error?: string;
  created_at?: string;
  updated_at?: string;
  xmov_provider?: string;
  /** 仅管理员声音库接口返回：用后台保存的火山 AppID/AccessToken 组成的 HSPro2 provider_config。 */
  xmov_provider_config?: Record<string, string>;
  language?: string;
}

export interface VoiceProviderStatus {
  provider: string;
  model: string;
  base_url: string;
  configured: boolean;
  auth_mode: 'api_key' | 'legacy' | 'none' | string;
  has_api_key: boolean;
  has_legacy_credentials: boolean;
  api_key_hint: string;
  app_id: string;
  env_names: Record<string, string>;
  message: string;
  saved?: boolean;
}

export interface VoiceList {
  items: VoiceInfo[];
  provider: VoiceProviderStatus;
  local: LocalTtsStatus;
}

export interface LocalTtsStatus {
  provider: string;
  engine: string;
  url: string;
  available: boolean;
  loaded: boolean;
  device: string;
  message: string;
}

export interface VoiceSettingsPatch {
  api_key?: string;
  app_id?: string;
  access_token?: string;
  base_url?: string;
  clear_api_key?: boolean;
  clear_legacy?: boolean;
}

export interface LlmSettings {
  api_base: string;
  model: string;
  temperature: number;
  max_tokens: number;
  timeout_sec: number;
  has_key: boolean;
  key_hint: string;
  key_source: 'stored' | 'env' | 'none' | string;
  configured: boolean;
  message: string;
  api_key_env: string;
  saved?: boolean;
}

export interface LlmSettingsPatch {
  api_base?: string;
  model?: string;
  api_key?: string;
  temperature?: number;
  max_tokens?: number;
  timeout_sec?: number;
  clear_api_key?: boolean;
}

export interface LlmTestResult {
  ok: boolean;
  reply: string;
  model: string;
  api_base: string;
  took_ms: number;
}

export interface SkillInfo {
  name: string;
  title: string;
  description: string;
  kind: string;
  enabled: boolean;
  char_count: number;
  content?: string;
}

export interface AsrTranscript {
  text: string;
  language: string;
  duration_sec: number;
  took_ms: number;
}

export interface ReportPayload {
  generated_at: string;
  area_id: string;
  metrics: MetricBlock;
  trend?: DashboardData['trend'];
  hot_questions: { q: string; count: number }[];
  categories: { name: string; count: number; share: number }[];
  emotions: DashboardData['emotions'];
  routes: { selected: number; top_titles: string[]; top_tags: string[] };
  suggestions?: string[];
  pipeline?: DashboardData['pipeline'];
}

export interface AdminReport {
  id: number;
  area_id: string | null;
  start_date: string;
  end_date: string;
  payload: ReportPayload;
  created_by: string;
  created_at: string;
}

export interface AuditEntry {
  id: number;
  actor: string;
  role: string;
  action: string;
  target_type: string;
  target_id: string;
  detail: string;
  ip: string;
  created_at: string;
}

export interface ApiKey {
  id: number;
  client_name: string;
  prefix: string;
  status: string;
  daily_limit: number;
  used_today?: number;
  created_at: string;
  plain_key?: string;
}

export interface SystemUser {
  id: number;
  username: string;
  role: string;
  status: string;
  failed_attempts: number;
  locked_until: string | null;
  created_at: string;
  last_login_at: string | null;
}

export interface MetaInfo {
  embedding: { provider: string; model: string; dim: number; message: string };
  llm: { configured: boolean; model: string; api_base: string; has_key: boolean; message: string };
  doc_types: string[];
  chunk_status: string[];
  strategies: { key: string; name: string }[];
  chunk_defaults: { strategy: string; max_chars: number; pair_sentences: boolean };
  started_at: string;
}

export interface SearchTestResult {
  area_id: string;
  q: string;
  took_ms: number;
  top_score: number;
  hits: (Hit & { parent_text?: string })[];
}

export interface AreaSettings {
  area_id: string;
  enabled: number;
  welcome_text: string;
  scene_label: string;
  updated_at: string;
}
