# -*- coding: utf-8 -*-
"""校验大模型配置并做一次最小连通性测试。

用法（在 backend/ 目录下）：
    python scripts/check_llm.py            # 打印配置，并发一句“只回复 OK”验证连通
    python scripts/check_llm.py --status   # 只打印配置与状态，不发请求
    python scripts/check_llm.py --ask "九龙灌浴几点开演" --area lingshan
                                          # 走完整 RAG 链路（检索 + 生成），验证答案与引用

退出码：0 正常；1 已配置但调用失败（--ask 降级成了抽取式回答也算）；2 未配置或缺少密钥。
未配置时不发起网络请求。只读：--ask 只检索知识库，不写 qa_log。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.config import get_config  # noqa: E402
from app.services.llm import (  # noqa: E402
    API_KEY_ENV, generate_answer, is_configured, llm_settings, ping)
from app.services.retrieval import retrieve_for_answer  # noqa: E402


def _mask(key: str) -> str:
    if not key:
        return "（未设置）"
    if len(key) <= 8:
        return "*" * len(key)
    return key[:4] + "*" * (len(key) - 8) + key[-4:]


def main() -> int:
    parser = argparse.ArgumentParser(description="校验大模型配置")
    parser.add_argument("--ask", help="用完整 RAG 链路试问一句")
    parser.add_argument("--area", default="lingshan", help="景区 id，默认 lingshan")
    parser.add_argument("--status", action="store_true",
                        help="只打印配置与状态，不发请求")
    args = parser.parse_args()

    settings = llm_settings()
    # 只判断“密钥来自哪里”，不输出密钥本身
    in_config = bool(str(getattr(get_config().llm, "api_key", "") or "").strip())
    source = "来自 config.yaml" if in_config else f"来自环境变量 {API_KEY_ENV}"
    print(f"[config] api_base : {settings['api_base'] or '（未设置）'}")
    print(f"[config] model    : {settings['model'] or '（未设置）'}")
    print(f"[config] api_key  : {_mask(settings['api_key'])}"
          + (f"（{source}）" if settings["api_key"] else ""))
    print(f"[config] timeout  : {settings['timeout']}s")

    if not is_configured():
        print("\n[check] 尚未配置大模型，问答是抽取式回答。")
        if not (settings["api_base"] and settings["model"]):
            print("        请在 config.yaml 填写 llm.api_base 与 llm.model 后重试。")
        else:
            print(f"        缺少密钥：双击 设置模型密钥.bat，或在 config.yaml 填 llm.api_key、"
                  f"或设置环境变量 {API_KEY_ENV}。")
        print("        DeepSeek: https://api.deepseek.com/v1  / deepseek-chat")
        print("        Qwen    : https://dashscope.aliyuncs.com/compatible-mode/v1 / qwen-plus")
        return 2

    if args.status:
        print(f"\n[status] 已配置：问答由 {settings['model']} 生成（未发请求验证连通）")
        return 0

    if args.ask:
        # 只读打开（mode=ro），和 eval 脚本一样：自检不会往 qa_log 写测试问题
        try:
            conn = sqlite3.connect(
                Path(get_config().app.db_path).resolve().as_uri() + "?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row        # rank() 按列名取向量，需要 Row 而不是元组
            try:
                hits = retrieve_for_answer(conn, args.area, args.ask)
            finally:
                conn.close()
        except sqlite3.OperationalError:
            print("\n[ask] 读不到知识库，请先运行 scripts/seed.py 导入资料。")
            return 1
        if not hits:
            print(f"[ask] 景区 {args.area} 没有检索到知识块：请确认景区 id，"
                  f"或先运行 scripts/seed.py 并审核知识块。")
            return 1
        answer, model = generate_answer(args.ask, hits)
        print(f"\n[ask] 问题：{args.ask}")
        print(f"[ask] 模型：{model}")
        print(f"[ask] 答案：{answer}")
        print(f"[ask] 引用：{[hit['title'] for hit in hits]}")
        if model == "extractive":
            print("[ask] 已配置大模型却降级成了抽取式回答，请看上面的日志排查。")
            return 1
        return 0

    try:
        reply = ping()
    except Exception as exc:  # noqa: BLE001
        print(f"\n[check] 调用失败：{type(exc).__name__}: {exc}")
        print("        检查网络、api_base、模型名与密钥是否正确。")
        return 1
    print(f"\n[check] 连通成功，{settings['model']} 回复：{reply!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
