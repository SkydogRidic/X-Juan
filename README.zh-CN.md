# X-Juan — 景区 AI 数字人导游

[English](README.md) | 简体中文

X-Juan 是一个可本机运行的参考项目：把景区知识库问答、RAG、多轮流式对话、路线规划、语音输入、本机语音合成和 Live2D 数字人讲解整合在一套 FastAPI + React 应用里。

> **支持平台：** Windows 10/11 + WSL2（Ubuntu）+ NVIDIA GPU。启动脚本和本机 TTS 路线按这套环境编写并实测。

## 功能特性

- **多景区 RAG**：每个景区有独立知识库，支持文档上传、切块、审核、版本、检索和引用来源。演示数据包括灵山胜境和拈花湾禅意小镇。
- **流式 AI 对话**：`POST /api/public/ask/stream`（SSE），带会话历史；模型自己决定这一轮要不要查知识库、查什么，再据此作答。
- **单轮问答接口**：`POST /api/public/ask`，用于简单接入和评测。
- **数字人**：Live2D 官方 Haru 接待员模型，带自动眨眼、呼吸、物理、官方动作和由音频驱动的口型。另保留可选的 XMOV 3D 适配器，需要自备凭据。
- **语音输出**：WSL 里的本机 F5-TTS v1 Base worker，支持零样本声音克隆；另可选豆包声音复刻。每条声线独立保存并绑定到景区。
- **语音输入**：浏览器录音 → 本机 faster-whisper large-v3 转写 → 可编辑文本 → 发送。
- **游客端体验**：欢迎页、对话、路线推荐与讲解播放、景点详情和定位助手。
- **管理后台**：模型设置、声音库、技能/人设、知识库、报告、数据大屏和审计等。
- **技能 / 人设**：讲解员的基础系统提示词是 `backend/skills/guide-persona/` 下的普通可编辑文件。

## 架构

```text
浏览器（React + TypeScript + Vite）
  ├─ 游客端：welcome / chat / route / locate / POI
  └─ 管理后台：/admin/*
          │  REST + SSE
          ▼
FastAPI 后端（backend/app/） ───── SQLite（backend/data/xiaojuan.db）
  ├─ 检索 + RAG + 对话编排
  ├─ 大模型：任意 OpenAI 兼容接口（默认 DeepSeek）
  ├─ F5-TTS worker（WSL2 CUDA，http://127.0.0.1:8770）
  ├─ faster-whisper 语音识别（CPU）
  └─ 可选豆包 TTS / XMOV 3D
```

| 部分 | 位置 |
| --- | --- |
| 后端 API | `backend/app/` |
| 前端 | `frontend/src/` |
| 种子数据 | `backend/seed/` |
| 讲解员提示词 | `backend/skills/guide-persona/` |
| 评测 | `backend/eval/` |
| 测试 | `backend/tests/`、`frontend/test/` |

## 环境要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows 10/11 x64 |
| WSL | WSL2 + Ubuntu；WSL 内能跑 NVIDIA 驱动（`wsl -d Ubuntu -- nvidia-smi`） |
| Python | Windows 侧 Python 3.12 x64 |
| Node.js | 20 以上（实测 24.14.1 / npm 11.11.0） |
| 浏览器 | Edge 或 Chrome，支持 WebGL2 |
| 磁盘 | 约 10–15 GB 空余，给模型、WSL 环境和依赖 |
| 网络 | 需要下载 Python/npm 包、模型，并访问外部大模型 API |

本机 F5-TTS worker 需要 WSL 里带 CUDA 的 PyTorch 环境。强烈建议使用 GPU；没有 CUDA 时会很慢。只用文字问答时不依赖语音 worker。

## 安装配置（Windows + WSL2）

以下 PowerShell 命令在项目根目录执行。若 PowerShell 禁止执行脚本，可用 `powershell -ExecutionPolicy Bypass -File ...`，或在当前会话调整执行策略。

### 1. Windows Python 环境

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

`backend/requirements.txt` 包含 FastAPI、OpenAI 客户端、文档解析、`faster-whisper` 和 PyAV `<16`。只有把向量提供方切换为 `bge` 时才需要可选的 `sentence-transformers`。

### 2. 前端依赖

```powershell
cd frontend
npm ci
cd ..
```

只有需要覆盖后端地址或填写可选 XMOV 凭据时，才把 `frontend/.env.example` 复制为 `frontend/.env.local`。

### 3. 模型

模型权重不随仓库提交，需要从上游项目下载并放到以下目录。

#### F5-TTS v1 Base（本机语音合成）

- 代码：<https://github.com/SWivid/F5-TTS>（MIT）
- 权重：<https://huggingface.co/SWivid/F5-TTS> —— `F5TTS_v1_Base/model_1250000.safetensors` 和 `F5TTS_v1_Base/vocab.txt`（权重是 **CC-BY-NC-4.0**，见[许可证](#许可证与第三方声明)）
- ModelScope 镜像：<https://www.modelscope.cn/models/SWivid/F5-TTS_Emilia-ZH-EN>
- Vocos 声码器：<https://huggingface.co/charactr/vocos-mel-24khz>（MIT）

使用 Hugging Face CLI（先在虚拟环境安装 `huggingface_hub`）：

```powershell
.\.venv\Scripts\hf.exe download SWivid/F5-TTS F5TTS_v1_Base/model_1250000.safetensors F5TTS_v1_Base/vocab.txt --local-dir backend\models\f5-tts
Move-Item backend\models\f5-tts\F5TTS_v1_Base\model_1250000.safetensors backend\models\f5-tts\
Move-Item backend\models\f5-tts\F5TTS_v1_Base\vocab.txt backend\models\f5-tts\
Remove-Item backend\models\f5-tts\F5TTS_v1_Base -Recurse
.\.venv\Scripts\hf.exe download charactr/vocos-mel-24khz --local-dir backend\models\f5-tts\vocos-mel-24khz
```

期望的目录结构：

```text
backend/models/f5-tts/
├─ model_1250000.safetensors
├─ vocab.txt
└─ vocos-mel-24khz/
   ├─ config.yaml
   └─ pytorch_model.bin
```

如果 Hugging Face 无法访问，可用上面的 ModelScope 入口或可信的 Hugging Face 镜像；下载后仍按同样路径放置（去掉 `F5TTS_v1_Base/` 前缀）。

#### faster-whisper large-v3（语音识别）

- 模型：<https://huggingface.co/Systran/faster-whisper-large-v3>（MIT；由 `openai/whisper-large-v3` 转换为 CTranslate2 格式）

```powershell
.\.venv\Scripts\hf.exe download Systran/faster-whisper-large-v3 --local-dir backend\models\faster-whisper-large-v3
```

该目录需要 `config.json`、`model.bin`、`tokenizer.json`、`vocabulary.json` 和 `preprocessor_config.json`。如果放在别处，设置 `XJ_ASR_MODEL_PATH` 或 `asr.model_path`。

### 4. 本机 F5-TTS worker（WSL2）

后端通过 `wsl.exe` 启动 worker，默认使用 `/root/f5-venv/bin/python`。下面命令在 WSL Ubuntu 中执行；仓库路径只是示例：

```bash
# 在 WSL 中执行；按你的系统调整 Python 版本 / CUDA 索引。
python3.13 -m venv --system-site-packages /root/f5-venv

# 先装带 CUDA 的 torch / torchaudio。本项目实测环境：
# torch 2.12.0+cu130、torchaudio 2.11.0+cu130、RTX 4060 Laptop 8 GB。
/root/f5-venv/bin/python -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu130

# 再装 F5 推理所需依赖。
/root/f5-venv/bin/python -m pip install -r /mnt/c/path/to/X-Juan/backend/requirements-f5-wsl.txt --no-deps
```

自检：

```bash
/root/f5-venv/bin/python -c "import torch, f5_tts, vocos; print(torch.cuda.is_available())"
```

说明：

- worker 端口是 `8770`，日志在 `/tmp/xj-local-tts.log`。
- `XJ_LOCAL_TTS_PYTHON` 可以覆盖 worker 的 Python 路径；`XJ_LOCAL_TTS_URL` 可以覆盖后端使用的 worker 地址。
- 如果 WSL 发行版不叫 `Ubuntu`，需要改 `start-demo.ps1` 里的 `wsl -d Ubuntu`。
- worker 不可用时，前端和文字对话仍可启动；Live2D 不会有声音。

### 5. 配置

主配置是 `backend/config.yaml`。仓库中的这份文件只含占位值。

- **大模型**：设置 `llm.api_base`、`llm.model`；密钥在后台 `/admin/models` 填写，或通过环境变量 `XJ_LLM_API_KEY` 提供。后台保存会写入 `backend/data/runtime_settings.json`，该文件被 `.gitignore` 忽略，并覆盖 `config.yaml` 中对应项。
- **默认管理员**：`admin / admin`（首次初始化数据库时创建）。正式使用前请修改 `config.yaml` 的 `app.admin_user`、`app.admin_password` 和 `app.secret`。
- **可选豆包声音**：在 `/admin/voices` 配置，或设置 `DOUBAO_TTS_API_KEY` / `DOUBAO_TTS_APP_ID` / `DOUBAO_TTS_ACCESS_TOKEN`。本机 F5 路线不需要豆包。
- **可选 XMOV 3D**：在 `frontend/.env.local` 设置 `VITE_XMOV_APP_ID` 和 `VITE_XMOV_APP_SECRET`（见 `frontend/.env.example`）。该路线是可选功能，本仓库没有做端到端验证。
- **自定义配置路径**：设置 `XJ_CONFIG` 指向另一份 YAML。
- **语音 / ASR 路径**：`asr.model_path` 或 `XJ_ASR_MODEL_PATH` 指定 whisper 模型；`voice.local_url` 或 `XJ_LOCAL_TTS_URL` 指定 worker 地址。

没有配置大模型密钥时，单轮问答接口会退回抽取式回答（根据检索到的片段拼出答案），应用仍可启动。

### 6. 运行

```powershell
powershell -ExecutionPolicy Bypass -File .\start-demo.ps1
```

或者直接双击 `启动演示.bat`。脚本会启动后端、WSL 里的 F5 worker 和 Vite 前端；如果 `backend/data/xiaojuan.db` 不存在，会调用 `backend/scripts/seed.py` 导入 `backend/seed/` 里的示例数据。

首次运行会：

- 在 `backend/data/xiaojuan.db` 创建数据库。
- 导入两个演示景区、两份景区示例文档，以及演示游客行为数据 `景点景区旅游数据行为分析数据.xlsx`（50,000 条游客记录、140,447 条访问记录，包含 `user_nickname`、`age`、`gender` 等字段）。再分发前请确认数据来源与使用条款。
- 仓库中不包含凭据或私人档案。

地址：

| 入口 | URL |
| --- | --- |
| 入口选择页 | <http://127.0.0.1:5174/> |
| 游客端 | <http://127.0.0.1:5174/visitor/welcome> |
| 对话 | <http://127.0.0.1:5174/visitor/chat> |
| 管理后台 | <http://127.0.0.1:5174/admin/login> |
| 后端 API 文档 | <http://127.0.0.1:8765/docs> |
| 技能与人设 | <http://127.0.0.1:5174/admin/skills> |

停止演示：双击 `停止演示.bat`，或运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\stop-demo.ps1
```

手动开发时，可在 `backend/` 运行 `uvicorn app.main:app --host 127.0.0.1 --port 8765`，在 `frontend/` 运行 `npm run dev`；需要语音时，在 WSL 中运行 `bash backend/scripts/local_tts_wsl.sh start`。

## 修改讲解员人设

基础系统提示词是普通的 skill 文件，不在 Python 代码里：

- `backend/skills/guide-persona/SKILL.md`：多轮对话提示词，包含 `{area}` 占位符，会替换为景区名。
- `backend/skills/guide-persona/ask.md`：单轮 `/ask` 提示词。

这两个文件每次请求都会重新读取，改完下一次请求即生效。请保留 `SKILL.md` frontmatter 中的 `kind: persona`。还可以在 `backend/skills/<name>/SKILL.md` 添加自己的本地技能，并在 `/admin/skills` 里启用；启用的技能会作为风格补充追加。私人 `juan` 人设不包含在公开仓库中（已写入 `.gitignore`）。

## 测试

```powershell
# 后端
cd backend
..\.venv\Scripts\python.exe -m pytest -q

# 前端
cd ..\frontend
npm run typecheck
npm test
npm run build
```

`npm test` 运行 Vitest 单元测试（8 项）。`frontend/test/` 里的浏览器验收脚本是可选的，需要演示服务正在运行并安装 Microsoft Edge；截图输出到被忽略的 `frontend/test-output/`。

### 评测

`backend/eval/` 包含评测 harness、金标题和对话脚本：

```powershell
cd backend
..\.venv\Scripts\python.exe scripts\eval_llm.py --show
..\.venv\Scripts\python.exe scripts\eval_chat.py --show
```

这些脚本会调用已配置的真实大模型，不属于离线单元测试。生成的报告由 `.gitignore` 忽略。

## 目录结构

```text
.
├─ README.md / README.zh-CN.md
├─ LICENSE
├─ start-demo.ps1 / stop-demo.ps1 / *.bat
├─ backend/
│  ├─ app/                 FastAPI 应用：路由、服务、schema
│  ├─ scripts/             seed、F5 worker、评测脚本
│  ├─ seed/                景区示例 DOCX + 演示游客行为 XLSX
│  ├─ skills/guide-persona/  可编辑的讲解员基础人设
│  ├─ eval/                评测 harness 与金标
│  ├─ tests/               pytest 用例
│  └─ config.yaml / requirements*.txt
├─ frontend/
│  ├─ src/                 React 页面、API 客户端、数字人和管理后台
│  ├─ public/avatar/       Live2D Haru 模型和资源
│  └─ test/                可选 Playwright 浏览器验收
└─ samples/                本机声音样本（Git 忽略）
```

本机/生成内容（`.venv/`、`backend/data/`、`backend/models/`、`samples/`、`frontend/node_modules/`、`frontend/dist/`、`backend/skills/juan/`）均已写入 `.gitignore`。

## 安全与隐私

本项目遵循开源项目的常规做法：**提交模板，不提交密钥和个人数据。**

- 不要提交 `backend/data/runtime_settings.json`、数据库、上传的声线样本、`.env.local` 或私人人设。它们都在 `.gitignore` 里。
- 密钥可通过 `XJ_LLM_API_KEY` / `DOUBAO_TTS_*` 或管理后台提供；管理后台保存的值写入被忽略的运行时配置文件。
- 如果凭据曾经公开或 push 出去，要视为已泄露：立即撤销并轮换，必要时从 Git 历史中清除（例如 `git filter-repo`）。
- 演示默认账号（`admin / admin`）、进程内限流和输入防护仅适合本地演示，不能当作公网安全加固方案。
- 只克隆你有权使用的录音。仓库内的种子数据是演示数据；再分发前请确认其来源与使用条款。

## 许可证与第三方声明

项目源代码使用 **MIT License**，见 [LICENSE](LICENSE)。Copyright (c) 2026 X-Juan contributors。

该许可证不覆盖第三方组件、模型权重或数据：

| 组件 | 用途 | 许可证 / 来源 |
| --- | --- | --- |
| Live2D Cubism Core 和 Haru 示例模型 | Live2D 数字人 | Live2D Free Material License / Cubism Sample Data Terms；见 `frontend/public/avatar/live2d/haru-greeter/ReadMe.txt` 和 <https://www.live2d.com/en/learn/sample/haru-receptionist/> |
| F5-TTS 代码 | TTS 实现 | MIT — <https://github.com/SWivid/F5-TTS> |
| F5-TTS v1 Base 权重 | 语音合成模型 | **CC-BY-NC-4.0**（非商用）— <https://huggingface.co/SWivid/F5-TTS> |
| Vocos mel-24kHz | 声码器权重 | MIT — <https://huggingface.co/charactr/vocos-mel-24khz> |
| faster-whisper large-v3（Systran CTranslate2 转换） | 语音识别 | MIT — <https://huggingface.co/Systran/faster-whisper-large-v3> |
| 演示种子数据 | 景区文档与游客行为工作簿 | 随附的演示数据；再分发前请确认来源和使用条款 |
| 其他 Python 与 npm 依赖 | 运行时工具 | 各自包的许可证 |

如需商用，请自行核验上游模型和素材的许可；特别是 F5-TTS v1 Base 权重为非商用条款。
