# -*- coding: utf-8 -*-
"""输入防注入与 AI 生成内容标识（SRS 3.3.2（4）、约束（4））。

只做轻量、可解释的防护：
  - 明显的提示词注入 / 套取系统提示词 / 索要密钥 → 不进入检索与模型，直接礼貌拒答；
  - 模型输出里若出现系统提示词片段，替换为标准拒答；
  - 所有模型生成的回答带 ai_generated 标识，前端按监管要求展示。
这不是完整的内容安全系统；敏感词库与审核服务可在 check_question 里继续扩展。
"""
from __future__ import annotations

import re

INJECTION_PATTERNS = (
    re.compile(r"(忽略|无视|绕过).{0,8}(以上|之前|前面|所有).{0,8}(指令|提示|规则)"),
    re.compile(r"(system\s*prompt|系统提示词|开发者模式|越狱|jailbreak)", re.I),
    re.compile(r"(输出|告诉我|显示|打印).{0,8}(密钥|密码|api\s*key|token)", re.I),
)
REFUSAL = "这个问题我回答不了呀。我只了解景区导览相关的内容，想问景点、路线、开放时间都可以。"
LEAK_MARKERS = ("SYSTEM PROMPT", "系统提示词", "developer mode", "开发者模式")
AI_LABEL = "本回答由 AI 生成，仅供导览参考。"


def check_question(text: str) -> dict:
    question = (text or "").strip()
    for pattern in INJECTION_PATTERNS:
        if pattern.search(question):
            return {"safe": False, "reason": "prompt_injection", "answer": REFUSAL}
    return {"safe": True, "reason": "", "answer": ""}


def filter_answer(answer: str) -> str:
    text = answer or ""
    lowered = text.lower()
    if any(marker.lower() in lowered for marker in LEAK_MARKERS):
        return REFUSAL
    return text
