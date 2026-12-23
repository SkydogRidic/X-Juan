-- ============================================================
-- 景区智搜 · 数据底座（SQLite 版）
-- 11 张核心表对应设计方案附B：scenic_area / attraction / performance /
-- knowledge_doc / knowledge_chunk / tourist / visit_record /
-- qa_log / qa_log_chunk / feedback / api_key
-- 文件末尾另有 12 张扩展表（账号权限 / 审计 / 路线讲解 / 情绪 /
-- 主动导览 / 克隆任务 / 报告快照 / 场景设置 / 密钥用量）。
-- 全部 CREATE TABLE IF NOT EXISTS，老库启动时自动补齐。
-- ============================================================

PRAGMA foreign_keys = ON;

-- ---------- 1. 景区 ----------
CREATE TABLE IF NOT EXISTS scenic_area (
    id          TEXT PRIMARY KEY,              -- lingshan / nianhuawan / area_xxx
    name        TEXT NOT NULL UNIQUE,          -- 景区名称
    tag         TEXT    DEFAULT '',            -- 一句话标签（游客端选择页展示）
    level       TEXT    DEFAULT '',            -- 等级，如 国家AAAAA级
    intro       TEXT    DEFAULT '',            -- 简介
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 2. 景点（结构化数据集 22 行 × 11 字段） ----------
CREATE TABLE IF NOT EXISTS attraction (
    id                TEXT PRIMARY KEY,        -- LS-001 / NH-001
    area_id           TEXT NOT NULL REFERENCES scenic_area(id) ON DELETE CASCADE,
    name              TEXT NOT NULL,
    location          TEXT,                    -- 具体位置
    params            TEXT,                    -- 建筑 / 景观参数
    core_function     TEXT,                    -- 核心功能
    culture           TEXT,                    -- 文化内涵
    detail            TEXT,                    -- 详细介绍
    highlights        TEXT,                    -- 游玩亮点
    performance_info  TEXT,                    -- 演艺 / 开放信息
    remark            TEXT,                    -- 备注
    sort_order        INTEGER DEFAULT 0
);

-- ---------- 3. 演出场次 ----------
CREATE TABLE IF NOT EXISTS performance (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    attraction_id TEXT NOT NULL REFERENCES attraction(id) ON DELETE CASCADE,
    show_time     TEXT NOT NULL,               -- '10:00'
    duration_min  INTEGER,                     -- 时长（分钟），可空
    note          TEXT,                        -- 场次说明 / 来源原文
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 4. 原始文档 ----------
CREATE TABLE IF NOT EXISTS knowledge_doc (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    area_id      TEXT NOT NULL REFERENCES scenic_area(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,                -- 文档名
    doc_type     TEXT NOT NULL,                -- long_doc / structured / detail
    source_file  TEXT DEFAULT '',              -- 原始文件名
    file_size    INTEGER DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'approved',  -- approved / pending / offline / error
    chunk_count  INTEGER DEFAULT 0,
    note         TEXT DEFAULT '',
    uploaded_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (area_id, name)
);

-- ---------- 5. 知识块（检索与引用的最小单元） ----------
CREATE TABLE IF NOT EXISTS knowledge_chunk (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id        INTEGER NOT NULL REFERENCES knowledge_doc(id) ON DELETE CASCADE,
    area_id       TEXT NOT NULL REFERENCES scenic_area(id) ON DELETE CASCADE,
    attraction_id TEXT REFERENCES attraction(id) ON DELETE SET NULL,
    seq           INTEGER NOT NULL DEFAULT 0,  -- 文档内块序号
    title         TEXT DEFAULT '',             -- 来源位置：章节 / 景点字段
    content       TEXT NOT NULL,               -- 块正文
    parent_text   TEXT DEFAULT '',             -- 父段落（沿用 lmam 切块元数据）
    vector        BLOB,                        -- 语义向量（首期直接存表内）
    embed_model   TEXT DEFAULT '',             -- 向量化所用模型标识
    char_count    INTEGER DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'pending',  -- pending / approved / offline
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 6. 游客 ----------
CREATE TABLE IF NOT EXISTS tourist (
    id        TEXT PRIMARY KEY,                -- U00001
    nickname  TEXT,
    age       INTEGER,
    gender    TEXT
);

-- ---------- 7. 游览记录（行为明细，17 列去重后的规范化事实表） ----------
CREATE TABLE IF NOT EXISTS visit_record (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    tourist_id         TEXT REFERENCES tourist(id) ON DELETE SET NULL,
    attraction_name    TEXT,
    attraction_type    TEXT,
    visit_date         TEXT,
    stay_duration      REAL,
    ticket_cost        REAL,
    food_cost          REAL,
    shopping_cost      REAL,
    transport_cost     REAL,
    entertainment_cost REAL,
    total_cost         REAL,
    group_size         INTEGER,
    satisfaction       INTEGER
);

-- ---------- 8. 问答日志（网页 / 豆包 / 第三方共用） ----------
CREATE TABLE IF NOT EXISTS qa_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    area_id    TEXT REFERENCES scenic_area(id) ON DELETE CASCADE,
    source     TEXT NOT NULL DEFAULT 'web',    -- web / doubao / api
    ip         TEXT DEFAULT '',
    question   TEXT NOT NULL,
    answer     TEXT,
    model      TEXT DEFAULT '',
    latency_ms INTEGER DEFAULT 0,
    satisfied  INTEGER,                        -- 1 / 0 / NULL 未评价
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 9. 命中关联（答案溯源的实现） ----------
CREATE TABLE IF NOT EXISTS qa_log_chunk (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    qa_id    INTEGER NOT NULL REFERENCES qa_log(id) ON DELETE CASCADE,
    chunk_id INTEGER REFERENCES knowledge_chunk(id) ON DELETE SET NULL,
    rank     INTEGER DEFAULT 0,
    score    REAL DEFAULT 0,
    UNIQUE (qa_id, chunk_id)
);

-- ---------- 10. 纠错反馈 ----------
CREATE TABLE IF NOT EXISTS feedback (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    qa_id       INTEGER REFERENCES qa_log(id) ON DELETE SET NULL,
    content     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending / resolved / rejected
    note        TEXT DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    resolved_at TEXT
);

-- ---------- 11. 接口密钥 ----------
CREATE TABLE IF NOT EXISTS api_key (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    key         TEXT NOT NULL UNIQUE,
    client_name TEXT NOT NULL,                 -- 豆包 / 小程序 / 第三方
    daily_limit INTEGER DEFAULT 1000,
    status      TEXT NOT NULL DEFAULT 'active',-- active / disabled
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    last_used_at TEXT
);

-- ---------- 索引 ----------
CREATE INDEX IF NOT EXISTS idx_attraction_area      ON attraction(area_id);
CREATE INDEX IF NOT EXISTS idx_performance_attr     ON performance(attraction_id);
CREATE INDEX IF NOT EXISTS idx_doc_area             ON knowledge_doc(area_id, status);
CREATE INDEX IF NOT EXISTS idx_chunk_area_status    ON knowledge_chunk(area_id, status);
CREATE INDEX IF NOT EXISTS idx_chunk_doc            ON knowledge_chunk(doc_id, seq);
CREATE INDEX IF NOT EXISTS idx_visit_tourist        ON visit_record(tourist_id);
CREATE INDEX IF NOT EXISTS idx_visit_date           ON visit_record(visit_date);
CREATE INDEX IF NOT EXISTS idx_qa_area_time         ON qa_log(area_id, created_at);
CREATE INDEX IF NOT EXISTS idx_qa_question          ON qa_log(question);
CREATE INDEX IF NOT EXISTS idx_qac_qa               ON qa_log_chunk(qa_id);

-- ============================================================
-- 增补列（建表语句定稿之后新增，不改动上方主体）
-- 由 app/db.py 的 migrate() 在启动时幂等补齐，老库自动升级、新库建表后立即补上：
--   knowledge_chunk.strategy          TEXT NOT NULL DEFAULT ''   切块策略 s0_fixed / s1_structure / s2_table
--   knowledge_chunk.chunking_version  TEXT NOT NULL DEFAULT ''   切块版本，如 v1/500/pair
--   knowledge_chunk.embed_text        TEXT                       算这个向量时实际编码的文本
--   knowledge_doc.chunking_version    TEXT NOT NULL DEFAULT ''   文档当前生效的版本
--   qa_log.session_id                 TEXT NOT NULL DEFAULT ''   多轮对话的会话标识（/ask/stream）
--   索引 idx_chunk_doc_version ON knowledge_chunk(doc_id, chunking_version)
--   索引 idx_qa_session ON qa_log(session_id, id)
-- ============================================================

-- ============================================================
-- 扩展表（对应 SRS FR-03 / FR-04 / FR-05 / FR-08 ~ FR-12 / FR-14）
-- 全部 CREATE TABLE IF NOT EXISTS：新库建表、老库启动时自动补齐，无需手工迁移。
-- ============================================================

-- ---------- 12. 管理端账号与角色（FR-11） ----------
CREATE TABLE IF NOT EXISTS admin_user (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    username        TEXT NOT NULL UNIQUE,
    password_hash   TEXT NOT NULL,                -- PBKDF2-HMAC-SHA256，不存明文
    salt            TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT 'admin',-- super_admin / admin / operator / viewer
    status          TEXT NOT NULL DEFAULT 'active',-- active / disabled
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until    TEXT,                         -- 'YYYY-MM-DD HH:MM:SS'，空表示未锁定
    created_at      TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    last_login_at   TEXT
);

-- ---------- 13. 审计日志（FR-11，只追加） ----------
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    actor       TEXT NOT NULL DEFAULT '',
    role        TEXT DEFAULT '',
    action      TEXT NOT NULL,                    -- login / POST /api/admin/docs / clone.create …
    target_type TEXT DEFAULT '',
    target_id   TEXT DEFAULT '',
    detail      TEXT DEFAULT '',
    ip          TEXT DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 14. 数字人形象与音色配置（FR-08 / UC-12 资产引用） ----------
CREATE TABLE IF NOT EXISTS avatar_config (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    area_id      TEXT NOT NULL REFERENCES scenic_area(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    appearance   TEXT DEFAULT '',                 -- 形象标识 / 资源路径
    outfit       TEXT DEFAULT '',
    voice_id     TEXT DEFAULT '',                 -- TTS 音色 ID 或克隆音色 ID
    speed        REAL NOT NULL DEFAULT 1.0,       -- 0.8 ~ 1.5
    welcome_text TEXT DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'draft',   -- active / inactive / draft
    source       TEXT NOT NULL DEFAULT 'builtin', -- builtin / clone / upload
    created_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 15. 路线方案与讲解进度（FR-03 / FR-04） ----------
CREATE TABLE IF NOT EXISTS route_plan (
    id              TEXT PRIMARY KEY,             -- uuid hex
    area_id         TEXT NOT NULL REFERENCES scenic_area(id) ON DELETE CASCADE,
    session_id      TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL,
    tags            TEXT DEFAULT '',              -- 逗号分隔
    total_minutes   INTEGER NOT NULL DEFAULT 0,
    stops_json      TEXT NOT NULL DEFAULT '[]',   -- 站点数组
    status          TEXT NOT NULL DEFAULT 'offered', -- offered / selected / completed
    current_index   INTEGER NOT NULL DEFAULT 0,
    narration_state TEXT NOT NULL DEFAULT 'idle', -- idle / active / paused / finished
    created_at      TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    selected_at     TEXT,
    updated_at      TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 16. 情绪与快捷反馈（FR-05） ----------
CREATE TABLE IF NOT EXISTS emotion_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    area_id    TEXT REFERENCES scenic_area(id) ON DELETE CASCADE,
    qa_id      INTEGER REFERENCES qa_log(id) ON DELETE SET NULL,
    session_id TEXT DEFAULT '',
    kind       TEXT NOT NULL DEFAULT 'emotion',   -- emotion / reaction
    emotion    TEXT DEFAULT '',                   -- grateful / happy / surprised / confused / unhappy / tired / neutral
    expression TEXT DEFAULT '',                   -- 数字人表情标识
    confidence REAL DEFAULT 0,
    text       TEXT DEFAULT '',                   -- 游客原话（情绪识别时）
    reaction   TEXT DEFAULT '',                   -- like / dislike / emoji
    emoji      TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 17. 主动导览触发记录（FR-12） ----------
CREATE TABLE IF NOT EXISTS proactive_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    area_id       TEXT REFERENCES scenic_area(id) ON DELETE CASCADE,
    session_id    TEXT DEFAULT '',
    attraction_id TEXT REFERENCES attraction(id) ON DELETE SET NULL,
    trigger_type  TEXT DEFAULT '',                -- arrival / dwell / time / emotion / route
    content       TEXT DEFAULT '',
    expression    TEXT DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'sent',   -- sent / accepted / dismissed
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    responded_at  TEXT
);

-- ---------- 18. 游客偏好（主动导览开关，FR-12 业务规则②） ----------
CREATE TABLE IF NOT EXISTS visitor_pref (
    session_id         TEXT NOT NULL,
    area_id            TEXT NOT NULL,
    proactive_enabled  INTEGER NOT NULL DEFAULT 1,
    updated_at         TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    PRIMARY KEY (session_id, area_id)
);

-- ---------- 19. 声纹克隆 / 面容复刻异步任务（FR-14） ----------
CREATE TABLE IF NOT EXISTS clone_task (
    id          TEXT PRIMARY KEY,                 -- uuid hex
    area_id     TEXT REFERENCES scenic_area(id) ON DELETE SET NULL,
    username    TEXT DEFAULT '',
    task_type   TEXT NOT NULL DEFAULT 'voice',    -- voice / face / both
    status      TEXT NOT NULL DEFAULT 'queued',   -- queued / running / succeeded / failed / cancelled
    progress    INTEGER NOT NULL DEFAULT 0,       -- 0 ~ 100
    authorized  INTEGER NOT NULL DEFAULT 0,       -- 是否勾选书面授权
    sample_file TEXT DEFAULT '',
    photo_file  TEXT DEFAULT '',
    result_json TEXT DEFAULT '',                  -- 成功后的音色 / 形象资产 ID
    error       TEXT DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    finished_at TEXT
);

-- ---------- 20. 感受度报告快照（FR-09） ----------
CREATE TABLE IF NOT EXISTS report_snapshot (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    area_id    TEXT,                              -- 空 = 全部景区
    start_date TEXT NOT NULL,
    end_date   TEXT NOT NULL,
    payload    TEXT NOT NULL,                     -- JSON
    created_by TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 21. 场景配置（FR-13 / FR-15 多场景接入） ----------
CREATE TABLE IF NOT EXISTS scene_setting (
    area_id      TEXT PRIMARY KEY REFERENCES scenic_area(id) ON DELETE CASCADE,
    enabled      INTEGER NOT NULL DEFAULT 1,
    welcome_text TEXT DEFAULT '',
    scene_label  TEXT DEFAULT '',                 -- 如“灵山胜境 · 佛教文化”
    updated_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 22. 场景切换记录（FR-13 / UC-11） ----------
CREATE TABLE IF NOT EXISTS scene_switch_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   TEXT DEFAULT '',
    from_area_id TEXT,
    to_area_id   TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- ---------- 23. 接口密钥每日用量（FR-15 / 3.1.4 限流配额） ----------
CREATE TABLE IF NOT EXISTS api_key_usage (
    key_id INTEGER NOT NULL REFERENCES api_key(id) ON DELETE CASCADE,
    day    TEXT NOT NULL,                         -- YYYY-MM-DD
    used   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (key_id, day)
);

-- ---------- 24. 可替换声线库（豆包声音复刻；一条记录代表一个独立音色） ----------
CREATE TABLE IF NOT EXISTS voice_profile (
    id            TEXT PRIMARY KEY,                 -- 本地音色条目 ID，如 voice_xxx
    name          TEXT NOT NULL,
    provider      TEXT NOT NULL DEFAULT 'doubao',   -- 声音供应商
    model         TEXT NOT NULL DEFAULT 'seed-icl-2.0', -- TTS 资源 ID / 产品版本
    speaker_id    TEXT NOT NULL,                    -- 供应商侧真实 speaker（S_... 或 custom_...）
    speaker_kind  TEXT NOT NULL DEFAULT 'slot',     -- slot=预付费槽位 / custom=后付费自定义 ID
    status        TEXT NOT NULL DEFAULT 'ready',    -- training / ready / failed / archived
    progress      INTEGER NOT NULL DEFAULT 100,     -- 训练显示进度；不伪造供应商内部进度
    source        TEXT NOT NULL DEFAULT 'import',   -- import / train
    sample_name   TEXT DEFAULT '',
    sample_file   TEXT DEFAULT '',
    sample_sha256 TEXT DEFAULT '',
    sample_bytes  INTEGER NOT NULL DEFAULT 0,
    reference_text TEXT DEFAULT '',                -- 样本对应的朗读文字（可选；WER 校验用）
    authorized    INTEGER NOT NULL DEFAULT 1,       -- 是否有声音授权
    created_by    TEXT DEFAULT '',
    error         TEXT DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE(provider, speaker_id)
);

-- ---------- 25. 文本技能启停（内容在 backend/skills/<name>/SKILL.md） ----------
CREATE TABLE IF NOT EXISTS skill_setting (
    name       TEXT PRIMARY KEY,
    enabled    INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- 扩展表索引
CREATE INDEX IF NOT EXISTS idx_avatar_area        ON avatar_config(area_id, status);
CREATE INDEX IF NOT EXISTS idx_route_area_time    ON route_plan(area_id, created_at);
CREATE INDEX IF NOT EXISTS idx_route_session      ON route_plan(session_id, id);
CREATE INDEX IF NOT EXISTS idx_emotion_area_time  ON emotion_log(area_id, created_at);
CREATE INDEX IF NOT EXISTS idx_proactive_session  ON proactive_log(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_clone_status       ON clone_task(status, created_at);
CREATE INDEX IF NOT EXISTS idx_report_time        ON report_snapshot(area_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_actor_time   ON audit_log(actor, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_action_time  ON audit_log(action, created_at);
CREATE INDEX IF NOT EXISTS idx_voice_status       ON voice_profile(status);
