# X-Juan — AI Scenic-Area Guide with a Digital Human

English | [简体中文](README.zh-CN.md)

X-Juan is a locally runnable reference project for a scenic-area knowledge-base assistant with a Live2D digital-human guide. It combines multi-scenic-area retrieval-augmented generation (RAG), streaming multi-turn chat, route planning, voice input, local text-to-speech and optional cloud services in one FastAPI + React application.

> **Platform:** Windows 10/11 + WSL2 (Ubuntu) + an NVIDIA GPU. The startup scripts and local TTS path are written and tested for this setup.

## Features

- **Multi-area RAG** — independent knowledge bases per scenic area, document upload, chunking, review, versioning, search and source citations. The demo includes 灵山胜境 and 拈花湾禅意小镇.
- **Streaming AI guide** — `POST /api/public/ask/stream` (SSE) with conversation history and model-directed knowledge-base search via a tool call.
- **Single-turn Q&A API** — `POST /api/public/ask` for simple integrations and evaluation.
- **Digital human** — Live2D official Haru receptionist model with automatic blinking, breathing, physics, motions and audio-driven lip sync. An optional XMOV 3D adapter is included for users who bring their own credentials.
- **Voice** — a local F5-TTS v1 Base worker in WSL for zero-shot voice cloning, plus an optional Doubao voice-cloning provider. Voice profiles are stored independently and bound to a scenic area.
- **Speech input** — browser recording → local faster-whisper large-v3 transcription → editable text → send.
- **Visitor experience** — welcome page, chat, route recommendations with guided playback, point-of-interest pages and location helpers.
- **Admin console** — model settings, voice library, skills/persona settings, knowledge management, reports, dashboard and audit views.
- **Skills/persona** — the guide's base system prompts are plain editable files under `backend/skills/guide-persona/`.

## Architecture

```text
Browser (React + TypeScript + Vite)
  ├─ visitor site: welcome / chat / route / locate / POI
  └─ admin console: /admin/*
          │  REST + SSE
          ▼
FastAPI backend (backend/app/) ───── SQLite (backend/data/xiaojuan.db)
  ├─ retrieval + RAG + chat orchestration
  ├─ LLM provider (any OpenAI-compatible API; DeepSeek by default)
  ├─ F5-TTS worker (WSL2 CUDA, http://127.0.0.1:8770)
  ├─ faster-whisper ASR (CPU)
  └─ optional Doubao TTS / XMOV 3D integrations
```

| Part | Location |
| --- | --- |
| Backend API | `backend/app/` |
| Frontend | `frontend/src/` |
| Seed data | `backend/seed/` |
| Guide prompts | `backend/skills/guide-persona/` |
| Evaluation harness | `backend/eval/` |
| Tests | `backend/tests/`, `frontend/test/` |

## Requirements

| Item | Requirement |
| --- | --- |
| OS | Windows 10/11 x64 |
| WSL | WSL2 with Ubuntu; NVIDIA driver visible in WSL (`wsl -d Ubuntu -- nvidia-smi`) |
| Python | 3.12 x64 on Windows |
| Node.js | 20+ (tested with 24.14.1 / npm 11.11.0) |
| Browser | Edge or Chrome with WebGL2 |
| Disk | roughly 10–15 GB free for models, WSL environment and dependencies |
| Network | needed for Python/npm packages, model downloads and an external LLM API |

The local F5-TTS worker needs a CUDA-enabled PyTorch environment inside WSL. A GPU is strongly recommended; without CUDA the worker may be very slow. Text-only features still work without the voice worker.

## Setup (Windows + WSL2)

Run the PowerShell commands below from the repository root. If your PowerShell blocks scripts, use `powershell -ExecutionPolicy Bypass -File ...` or adjust the execution policy for the session.

### 1. Windows Python environment

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```

`backend/requirements.txt` covers FastAPI, the OpenAI client, document parsing, `faster-whisper` and PyAV `<16`. The optional `sentence-transformers` dependency is only needed if you switch the embedding provider to `bge`.

### 2. Frontend dependencies

```powershell
cd frontend
npm ci
cd ..
```

Copy `frontend/.env.example` to `frontend/.env.local` only if you need to override defaults, such as a different backend URL or optional XMOV credentials.

### 3. Models

Model weights are not committed. Download them from their upstream projects and place them at the paths below.

#### F5-TTS v1 Base (local speech synthesis)

- Code: <https://github.com/SWivid/F5-TTS> (MIT)
- Weights: <https://huggingface.co/SWivid/F5-TTS> — `F5TTS_v1_Base/model_1250000.safetensors` and `F5TTS_v1_Base/vocab.txt` (weights are **CC-BY-NC-4.0**, see [License](#license-and-third-party-notices))
- ModelScope mirror: <https://www.modelscope.cn/models/SWivid/F5-TTS_Emilia-ZH-EN>
- Vocos vocoder: <https://huggingface.co/charactr/vocos-mel-24khz> (MIT)

Using the Hugging Face CLI (install `huggingface_hub` in the virtualenv):

```powershell
.\.venv\Scripts\hf.exe download SWivid/F5-TTS F5TTS_v1_Base/model_1250000.safetensors F5TTS_v1_Base/vocab.txt --local-dir backend\models\f5-tts
Move-Item backend\models\f5-tts\F5TTS_v1_Base\model_1250000.safetensors backend\models\f5-tts\
Move-Item backend\models\f5-tts\F5TTS_v1_Base\vocab.txt backend\models\f5-tts\
Remove-Item backend\models\f5-tts\F5TTS_v1_Base -Recurse
.\.venv\Scripts\hf.exe download charactr/vocos-mel-24khz --local-dir backend\models\f5-tts\vocos-mel-24khz
```

Expected layout:

```text
backend/models/f5-tts/
├─ model_1250000.safetensors
├─ vocab.txt
└─ vocos-mel-24khz/
   ├─ config.yaml
   └─ pytorch_model.bin
```

If Hugging Face is unreachable, use the ModelScope link above or a trusted Hugging Face mirror; place the two files at the same paths (the `F5TTS_v1_Base/` prefix is removed).

#### faster-whisper large-v3 (speech recognition)

- Model: <https://huggingface.co/Systran/faster-whisper-large-v3> (MIT; CTranslate2 conversion of `openai/whisper-large-v3`)

```powershell
.\.venv\Scripts\hf.exe download Systran/faster-whisper-large-v3 --local-dir backend\models\faster-whisper-large-v3
```

The directory needs `config.json`, `model.bin`, `tokenizer.json`, `vocabulary.json` and `preprocessor_config.json`. Set `XJ_ASR_MODEL_PATH` or `asr.model_path` if you keep it elsewhere.

### 4. Local F5-TTS worker (WSL2)

The backend starts the worker through `wsl.exe`, using `/root/f5-venv/bin/python` by default. To create that environment (commands run inside WSL Ubuntu; the repo path below is an example):

```bash
# From WSL. Adjust the Python version / CUDA index to match your system.
python3.13 -m venv --system-site-packages /root/f5-venv

# Install a CUDA build of torch and torchaudio first. This project was tested with
# torch 2.12.0+cu130 / torchaudio 2.11.0+cu130 on an RTX 4060 Laptop 8 GB.
/root/f5-venv/bin/python -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu130

# Then install the inference-only F5 dependencies.
/root/f5-venv/bin/python -m pip install -r /mnt/c/path/to/X-Juan/backend/requirements-f5-wsl.txt --no-deps
```

Check the environment with:

```bash
/root/f5-venv/bin/python -c "import torch, f5_tts, vocos; print(torch.cuda.is_available())"
```

Useful details:

- The worker runs on port `8770`; its log is `/tmp/xj-local-tts.log`.
- `XJ_LOCAL_TTS_PYTHON` overrides the worker Python path; `XJ_LOCAL_TTS_URL` overrides the URL used by the backend.
- If your WSL distro is not named `Ubuntu`, update the `wsl -d Ubuntu` calls in `start-demo.ps1`.
- If the worker is not available, the frontend/text chat still starts; Live2D will have no voice.

### 5. Configuration

The main configuration is `backend/config.yaml`. The checked-in file contains placeholders only.

- **LLM**: set `llm.api_base` and `llm.model`, then provide the key through the admin page `/admin/models` or the environment variable `XJ_LLM_API_KEY`. Saving through the admin page writes `backend/data/runtime_settings.json`, which is gitignored and overlays `config.yaml`.
- **Default admin account**: `admin / admin` (created on first database initialisation). Change `app.admin_user`, `app.admin_password` and `app.secret` in `config.yaml` before using it beyond a local demo.
- **Optional Doubao voice**: configure it in `/admin/voices`, or use `DOUBAO_TTS_API_KEY` / `DOUBAO_TTS_APP_ID` / `DOUBAO_TTS_ACCESS_TOKEN`. The local F5 route does not require Doubao.
- **Optional XMOV 3D**: set `VITE_XMOV_APP_ID` and `VITE_XMOV_APP_SECRET` in `frontend/.env.local` (see `frontend/.env.example`). This route is optional and has not been verified end-to-end in this repository.
- **Custom config path**: set `XJ_CONFIG` to point at another YAML file.
- **Voice/ASR paths**: `asr.model_path` or `XJ_ASR_MODEL_PATH` for the whisper model; `voice.local_url` or `XJ_LOCAL_TTS_URL` for the worker.

If no LLM key is configured, the single-turn API falls back to extractive answers built from retrieved snippets; the app still starts.

### 6. Run

```powershell
powershell -ExecutionPolicy Bypass -File .\start-demo.ps1
```

or double-click `启动演示.bat`. The script starts the backend, the WSL F5 worker and the Vite dev server. If `backend/data/xiaojuan.db` is missing it runs `backend/scripts/seed.py` with the sample data in `backend/seed/`.

On first run:

- The database is created at `backend/data/xiaojuan.db`.
- The seed contains two demo scenic areas, the two scenic DOCX datasets and the demo visitor-behaviour workbook `景点景区旅游数据行为分析数据.xlsx` (50,000 tourist rows and 140,447 visit rows, including fields such as `user_nickname`, `age` and `gender`). Review the dataset's provenance and usage terms before redistribution.
- No credentials or private persona files are included in the repository.

URLs:

| What | URL |
| --- | --- |
| Entry chooser | <http://127.0.0.1:5174/> |
| Visitor site | <http://127.0.0.1:5174/visitor/welcome> |
| Chat | <http://127.0.0.1:5174/visitor/chat> |
| Admin console | <http://127.0.0.1:5174/admin/login> |
| Backend API docs | <http://127.0.0.1:8765/docs> |
| Skills and persona | <http://127.0.0.1:5174/admin/skills> |

Stop the demo with `停止演示.bat` or:

```powershell
powershell -ExecutionPolicy Bypass -File .\stop-demo.ps1
```

For manual development start `uvicorn app.main:app --host 127.0.0.1 --port 8765` from `backend/`, `npm run dev` from `frontend/`, and, if wanted, `bash backend/scripts/local_tts_wsl.sh start` inside WSL.

## Customising the guide persona

The base system prompt is an ordinary skill file, not Python code:

- `backend/skills/guide-persona/SKILL.md` — multi-turn chat prompt (contains a `{area}` placeholder, replaced with the scenic-area name).
- `backend/skills/guide-persona/ask.md` — single-turn `/ask` prompt.

The files are re-read on each request, so edits take effect on the next request. Keep the `kind: persona` line in the frontmatter of `SKILL.md`. Additional local skill folders in `backend/skills/<name>/SKILL.md` can be enabled from `/admin/skills`; enabled skills are appended as style supplements. The private `juan` persona is intentionally not part of the public repository (see `.gitignore`).

## Tests

```powershell
# Backend
cd backend
..\.venv\Scripts\python.exe -m pytest -q

# Frontend
cd ..\frontend
npm run typecheck
npm test
npm run build
```

`npm test` runs the Vitest suite (8 tests). The optional browser acceptance scripts in `frontend/test/` expect the demo servers to be running and Microsoft Edge; screenshot output goes to the gitignored `frontend/test-output/` folder.

### Evaluation

`backend/eval/` contains the evaluation harness, golden questions and chat scripts:

```powershell
cd backend
..\.venv\Scripts\python.exe scripts\eval_llm.py --show
..\.venv\Scripts\python.exe scripts\eval_chat.py --show
```

These call a configured real LLM and are not part of the offline unit test suite. Generated reports are ignored by `.gitignore`.

## Repository layout

```text
.
├─ README.md / README.zh-CN.md
├─ LICENSE
├─ start-demo.ps1 / stop-demo.ps1 / *.bat
├─ backend/
│  ├─ app/                 FastAPI app: routers, services, schema
│  ├─ scripts/             seed, F5 worker, evaluation helpers
│  ├─ seed/                demo scenic DOCX files + demo visitor-behaviour XLSX
│  ├─ skills/guide-persona/  editable base persona prompts
│  ├─ eval/                harness and golden data
│  ├─ tests/               pytest suite
│  └─ config.yaml / requirements*.txt
├─ frontend/
│  ├─ src/                 React pages, API client, avatars and admin console
│  ├─ public/avatar/       Live2D Haru model and resources
│  └─ test/                optional Playwright browser checks
└─ samples/                local voice samples (gitignored)
```

Local-only and generated content (`.venv/`, `backend/data/`, `backend/models/`, `samples/`, `frontend/node_modules/`, `frontend/dist/`, `backend/skills/juan/`) is excluded by `.gitignore`.

## Security and privacy

This repository follows the usual open-source rule: **commit templates, not secrets or personal data.**

- Never commit `backend/data/runtime_settings.json`, databases, uploaded voice samples, `.env.local` or private personas. They are all listed in `.gitignore`.
- Keys can be supplied through `XJ_LLM_API_KEY` / `DOUBAO_TTS_*` or the admin console. The admin console writes secrets to the ignored runtime-settings file.
- If a credential was ever published or pushed, treat it as compromised: revoke and rotate it, then remove it from Git history if necessary (for example with `git filter-repo`).
- The demo's authentication defaults (`admin / admin`), per-process rate limits and request guards are suitable for local demos, not as hardened internet-facing security.
- Only clone voices from recordings you have permission to use. The bundled seed data is demo data; review its provenance and usage terms before redistribution.

## License and third-party notices

The project source code is released under the **MIT License**; see [LICENSE](LICENSE). Copyright (c) 2026 X-Juan contributors.

This license does **not** override the terms of third-party components, model weights or data:

| Component | Use | License / source |
| --- | --- | --- |
| Live2D Cubism Core and Haru sample model | Live2D avatar | Live2D Free Material License / Cubism Sample Data Terms — see `frontend/public/avatar/live2d/haru-greeter/ReadMe.txt` and <https://www.live2d.com/en/learn/sample/haru-receptionist/> |
| F5-TTS code | TTS implementation | MIT — <https://github.com/SWivid/F5-TTS> |
| F5-TTS v1 Base weights | Speech synthesis model | **CC-BY-NC-4.0** (non-commercial) — <https://huggingface.co/SWivid/F5-TTS> |
| Vocos mel-24kHz | Vocoder weights | MIT — <https://huggingface.co/charactr/vocos-mel-24khz> |
| faster-whisper large-v3 (Systran CTranslate2 conversion) | Speech recognition | MIT — <https://huggingface.co/Systran/faster-whisper-large-v3> |
| Demo seed data | scenic documents and visitor-behaviour workbook | bundled demo data; check provenance and usage terms before redistribution |
| Other Python and npm dependencies | Runtime tooling | per-package licenses |

If you need commercial use, review the upstream model and asset licenses yourself; in particular, the F5-TTS v1 Base weights are non-commercial.
