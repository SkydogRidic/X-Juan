#!/usr/bin/env bash
# 主后端在 Windows 启动时，经 wsl.exe 调用本脚本。
# 服务 = WSL 里的 F5-TTS v1 Base；日志在 /tmp/xj-local-tts.log。
set -u
SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="$(cd "$SCRIPTS/.." && pwd)"
PORT="${XJ_LOCAL_TTS_PORT:-8770}"
SERVER="$SCRIPTS/local_tts_server.py"
LOG="${XJ_LOCAL_TTS_LOG:-/tmp/xj-local-tts.log}"
PIDFILE="${XJ_LOCAL_TTS_PIDFILE:-/tmp/xj-local-tts.pid}"
PYTHON="${XJ_LOCAL_TTS_PYTHON:-/root/f5-venv/bin/python}"

stop_worker() {
  if [ -f "$PIDFILE" ]; then
    local old
    old="$(cat "$PIDFILE" 2>/dev/null || true)"
    if [ -n "${old:-}" ] && kill -0 "$old" 2>/dev/null; then
      kill "$old" 2>/dev/null || true
      for _ in 1 2 3 4 5; do
        kill -0 "$old" 2>/dev/null || break
        sleep 1
      done
      kill -9 "$old" 2>/dev/null || true
    fi
    rm -f "$PIDFILE"
  fi
}

case "${1:-start}" in
  run)
    # 供 start-demo.ps1 用 Start-Process 前台托管：wsl.exe 存活期间 WSL 不会被回收，
    # 后台 nohup 进程不会在 WSL 空闲关机时消失。exec 后 pid 文件里的 PID 就是 Python。
    stop_worker
    echo $$ > "$PIDFILE"
    exec env HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONUNBUFFERED=1 \
      "$PYTHON" "$SERVER" --host 0.0.0.0 --port "$PORT" >> "$LOG" 2>&1
    ;;
  start)
    stop_worker
    nohup env HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONUNBUFFERED=1 \
      "$PYTHON" "$SERVER" --host 0.0.0.0 --port "$PORT" >> "$LOG" 2>&1 &
    echo $! > "$PIDFILE"
    echo "local-tts started pid $(cat "$PIDFILE")"
    ;;
  stop)
    stop_worker
    echo "local-tts stopped"
    ;;
  status)
    if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
      echo "running $(cat "$PIDFILE")"
    else
      echo "stopped"
    fi
    ;;
  *)
    echo "usage: $0 start|run|stop|status" >&2
    exit 2
    ;;
esac
