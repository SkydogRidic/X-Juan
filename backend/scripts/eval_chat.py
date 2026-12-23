# -*- coding: utf-8 -*-
"""在几段写好的多轮对话上抽查“AI 导游”（/ask/stream），用来判断提示词或模型的改动是好是坏。

用法（在 backend/ 目录下）：
    python scripts/eval_chat.py                          # 跑 eval/chat_scripts.json 里的全部对话
    python scripts/eval_chat.py --show                   # 逐轮打印对话、导游查了什么、引用了哪块
    python scripts/eval_chat.py --only lingshan-followup nianhuawan-mixed
    python scripts/eval_chat.py --no-report              # 只打印，不写报告文件

会真实调用大模型（每轮一到几次请求）。在真实库的**副本**上跑（scripts/sandbox.py）：
对话日志写进副本，真实库不动。逐条结果写到 eval/chat_report.json。

它量的是“这一环有没有按设计工作”，不是答案的正确率，也没有人工评分：

- 期待：对话脚本给每一轮写的 expect（回答里必须出现的字，一组里出现任意一个就算）、
  forbid / forbid_re（不能出现的字）、ask（该不该反问）。量的是接不接得住指代、记不记得
  游客说过的情况、常识补充有没有写明。
- 格式与依据：Markdown 残留、引用角标越界、回答里的数字在检索到的资料里找不到
  （写明了“不是景区资料”的数字另计，不算问题）。
- 行为：导游查了几次、降级了几次、多久答完、多少轮反问了游客。

像不像导游、问题问得自不自然，要人看 --show 的输出。模型输出带随机性，两次运行的数字会有小幅出入。
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import sqlite3
import statistics
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

ROOT = Path(__file__).resolve().parent.parent          # backend/
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from sandbox import make_sandbox  # noqa: E402

SCRIPTS_PATH = ROOT / "eval" / "chat_scripts.json"
MARKDOWN = re.compile(r"\*\*|^[\t ]*#{1,6}[\t ]|^[\t ]*[-*•][\t ]", re.MULTILINE)
CITATION = re.compile(r"\[(\d{1,2})\]")
LIST_ORDINAL = re.compile(r"^[\t ]*\d+[.、．)][\t ]*", re.MULTILINE)   # “1. ”这样的条目序号
NUMBER = re.compile(r"\d+(?::\d+)?")
QUESTION = ("？", "?")


def parse_sse(text: str) -> list[tuple[str, object]]:
    events = []
    for frame in text.strip().split("\n\n"):
        lines = frame.split("\n")
        name = next(line[len("event: "):] for line in lines if line.startswith("event: "))
        raw = next(line[len("data: "):] for line in lines if line.startswith("data: "))
        events.append((name, json.loads(raw)))
    return events


def converse(client, script: dict) -> dict:
    """按脚本把一段对话从头聊到尾：每轮带着上一轮拿到的 session_id。"""
    session_id, turns = None, []
    for step in script["turns"]:
        body = {"area_id": script["area_id"], "q": step["q"]}
        if session_id:
            body["session_id"] = session_id
        response = client.post("/api/public/ask/stream", json=body)
        if response.status_code != 200:
            raise RuntimeError(f"/ask/stream 返回 {response.status_code}：{response.text[:200]}")
        events = parse_sse(response.text)
        done = next((payload for kind, payload in events if kind == "done"), None)
        if done is None:
            raise RuntimeError(f"流没有正常结束：{[kind for kind, _ in events]}")
        session_id = done["session_id"]
        turns.append({
            "q": step["q"], "qa_id": done["qa_id"], "answer": done["answer"], "model": done["model"],
            "searches": done["searches"], "took_ms": done["took_ms"],
            "resets": sum(1 for kind, _ in events if kind == "reset"),
            "citations": [{"n": source["n"], "chunk_id": source["chunk_id"], "title": source["title"]}
                          for source in done["citations"]],
        })
    return {"id": script["id"], "area_id": script["area_id"], "note": script.get("note", ""),
            "session_id": session_id, "turns": turns}


def last_question(answer: str) -> str:
    """回答里的最后一个问句（去掉首尾空白），用来发现导游反复问同一个问题。"""
    found = re.findall(r"[^。！？?！\n]*[？?]", answer)
    return found[-1].strip() if found else ""


def check_turn(turn: dict, step: dict, db_path: Path, common_sense_mark: str,
               earlier: list[dict]) -> None:
    """给一轮对话打各项检查，结果并进 turn：issues（问题）、missed（没满足的期待）等。

    earlier 是同一段对话里前面的轮次。导游看得到它们的回答，所以那些回答里出现过的数字也算有依据。
    """
    answer = turn["answer"]
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        found = conn.execute(
            """SELECT k.content AS content, k.parent_text AS parent_text
               FROM qa_log_chunk c JOIN knowledge_chunk k ON k.id = c.chunk_id
               WHERE c.qa_id=? ORDER BY c.rank""", (turn["qa_id"],)).fetchall()
    finally:
        conn.close()
    turn["hits"] = len(found)
    told = " ".join(CITATION.sub("", item["answer"]) for item in earlier)
    material = " ".join((row["content"] or "") + " " + (row["parent_text"] or "") for row in found) + " " + told

    issues = []
    if turn["model"] == "extractive":
        issues.append("fell_back")
    if MARKDOWN.search(answer):
        issues.append("markdown")
    if any(int(number) > len(found) for number in CITATION.findall(answer)):
        issues.append("citation_out_of_range")
    turn["common_sense"] = common_sense_mark in answer
    # 回答里的时间、价格等数字应当能在这一轮查到的资料、游客的问题、或者前面对话说过的话里找到。
    # “19 点”和“19:00”算同一个数。数出来的数量（“共 4 场”）也会被标出来，
    # 属于要人工看一眼、不一定是错的那种
    body = LIST_ORDINAL.sub("", CITATION.sub("", answer))
    known = set(NUMBER.findall(material)) | set(NUMBER.findall(turn["q"]))
    hours = {number.split(":")[0] for number in known}
    missing = sorted({number for number in NUMBER.findall(body)
                      if number not in known and not (":" not in number and number in hours)})
    if missing:
        if turn["common_sense"]:
            issues.append("common_sense_numbers:" + ",".join(missing))
        elif not turn["searches"]:
            # 这一轮没查资料，数字也不是这段对话里说过的：多半是模型凭自己的记忆在答景区的事实
            issues.append("answered_from_memory:" + ",".join(missing))
        else:
            issues.append("number_not_in_material:" + ",".join(missing))
    missed = [group for group in step.get("expect", []) if not any(word in answer for word in group)]
    issues += ["forbidden:" + word for word in step.get("forbid", []) if word in answer]
    issues += ["forbidden:/" + pattern + "/" for pattern in step.get("forbid_re", [])
               if re.search(pattern, answer)]
    turn["asks"] = any(mark in answer for mark in QUESTION)
    if "ask" in step and turn["asks"] != step["ask"]:
        issues.append("should_ask" if step["ask"] else "should_not_ask")
    turn["question"] = last_question(answer)
    if turn["question"] and turn["question"] in [item["question"] for item in earlier]:
        issues.append("repeated_question:" + turn["question"])      # 问过、游客没接话，又问了一遍
    # 查到了资料却一处角标都没打：要么模型判断资料不相干（对），要么忘了标来源（要人看一眼）
    if turn["searches"] and found and not CITATION.search(answer):
        issues.append("no_citation_after_search")
    turn.update(issues=issues, missed=missed, expected=len(step.get("expect", [])))


def summarize(conversations: list[dict], info: dict) -> dict:
    turns = [turn for conversation in conversations for turn in conversation["turns"]]
    generated = [turn for turn in turns if turn["model"] != "extractive"]
    latencies = sorted(turn["took_ms"] for turn in generated)
    issues: dict[str, int] = {}
    for turn in turns:
        for issue in turn["issues"]:
            kind = issue.split(":")[0]
            issues[kind] = issues.get(kind, 0) + 1
    return {
        "model": info["model"],
        "conversations": len(conversations), "turns": len(turns),
        "fell_back": sum(1 for turn in turns if turn["model"] == "extractive"),
        "latency_ms": {"median": statistics.median(latencies) if latencies else None,
                       "p90": latencies[int((len(latencies) - 1) * 0.9)] if latencies else None},
        # 导游自己决定查不查：不查（寒暄、接着刚才的话）、查一个词、一次查多个词
        "searches_per_turn": {
            "0": sum(1 for turn in turns if not turn["searches"]),
            "1": sum(1 for turn in turns if len(turn["searches"]) == 1),
            "2+": sum(1 for turn in turns if len(turn["searches"]) >= 2)},
        "asked_back": sum(1 for turn in turns if turn["asks"]),
        "common_sense": sum(1 for turn in turns if turn["common_sense"]),
        "expectations": {"total": sum(turn["expected"] for turn in turns),
                         "missed": sum(len(turn["missed"]) for turn in turns)},
        "issues": issues,
    }


def print_summary(summary: dict, info: dict) -> None:
    latency = summary["latency_ms"]
    print(f"模型 {summary['model']}（{info['api_base']}）  共 {summary['conversations']} 段对话、"
          f"{summary['turns']} 轮")
    print(f"模型作答 {summary['turns'] - summary['fell_back']} / {summary['turns']}，"
          f"调用失败降级 {summary['fell_back']}"
          + (f"，每轮耗时：中位 {latency['median'] / 1000:.1f}s，P90 {latency['p90'] / 1000:.1f}s"
             if latency["median"] is not None else ""))
    searches = summary["searches_per_turn"]
    print(f"导游查资料：没查 {searches['0']} 轮，查一个词 {searches['1']} 轮，"
          f"一次查多个词 {searches['2+']} 轮")
    expected = summary["expectations"]
    print(f"脚本里的期待：{expected['total'] - expected['missed']} / {expected['total']} 组满足"
          f"（没满足的 {expected['missed']} 组，逐条见 --show）")
    print(f"反问游客 {summary['asked_back']} 轮，常识补充（写明不是景区资料）{summary['common_sense']} 轮")
    labels = {"markdown": "Markdown 残留", "citation_out_of_range": "引用角标越界",
              "answered_from_memory": "没查资料却说出资料外的数字（凭记忆答景区事实）",
              "number_not_in_material": "资料里找不到的数字（含数出来的数量，需人工核对）",
              "common_sense_numbers": "常识补充里的数字（资料里本来就没有，不计为问题）",
              "no_citation_after_search": "查了资料却没打角标（需人工核对）",
              "repeated_question": "反复问同一个问题（游客没接话）",
              "forbidden": "出现了不该出现的字",
              "should_ask": "该反问没问", "should_not_ask": "不该反问却问了"}
    print("其他检查：" + ("，".join(
        f"{labels.get(kind, kind)} {count}" for kind, count in sorted(summary["issues"].items()))
        or "未发现问题"))


def print_conversations(conversations: list[dict]) -> None:
    for conversation in conversations:
        print(f"\n━━ {conversation['id']}（{conversation['area_id']}）{conversation['note']}")
        for index, turn in enumerate(conversation["turns"], start=1):
            flags = []
            if turn["issues"]:
                flags.append("问题：" + "；".join(turn["issues"]))
            if turn["missed"]:
                flags.append("没满足的期待：" + json.dumps(turn["missed"], ensure_ascii=False))
            print(f"\n {index} 游客：{turn['q']}")
            if turn["searches"]:
                print(f"   查了：{'、'.join(turn['searches'])}"
                      f"{'（过场话被拦回 ' + str(turn['resets']) + ' 次）' if turn['resets'] else ''}")
            print(f"   导游（{turn['model']}，{turn['took_ms'] / 1000:.1f}s）："
                  + turn["answer"].replace("\n", "\n        "))
            if turn["citations"]:
                print("   来源：" + "  ".join(
                    f"[{source['n']}] {source['title']}" for source in turn["citations"]))
            for flag in flags:
                print(f"   ⚠ {flag}")


def main() -> int:
    parser = argparse.ArgumentParser(description="在多轮对话上抽查 AI 导游（库的副本上跑，会调用大模型）")
    parser.add_argument("--scripts", default=str(SCRIPTS_PATH), help="对话脚本路径")
    parser.add_argument("--only", nargs="*", metavar="ID", help="只跑这几段对话")
    parser.add_argument("--workers", type=int, default=3, help="同时聊几段对话，默认 3")
    parser.add_argument("--show", action="store_true", help="逐轮打印对话、检索词与来源")
    parser.add_argument("--out", default=str(ROOT / "eval" / "chat_report.json"),
                        help="逐条结果写到这个 JSON 文件")
    parser.add_argument("--no-report", action="store_true", help="只打印，不写报告文件")
    args = parser.parse_args()

    scripts = json.loads(Path(args.scripts).read_text(encoding="utf-8"))
    if args.only:
        wanted = set(args.only)
        scripts = [script for script in scripts if script["id"] in wanted]
        missing = wanted - {script["id"] for script in scripts}
        if missing:
            print(f"[eval] 找不到这些对话：{sorted(missing)}")
            return 2

    tmp, _ = make_sandbox("xj_chat_")
    from app.services import chat  # noqa: E402  — 读配置之前先让 XJ_CONFIG 指向副本
    from app.services.llm import is_configured, llm_info  # noqa: E402

    info = llm_info()
    if not is_configured():
        print(f"[eval] {info['message']}；先运行 python scripts/check_llm.py 检查配置。")
        shutil.rmtree(tmp, ignore_errors=True)
        return 2
    from fastapi.testclient import TestClient  # noqa: E402

    from app.main import app  # noqa: E402

    # 进程内客户端会把每一次模型请求、每一条启动日志都打出来，盖住评估结果
    for name in ("httpx", "app.db", "xiaojuan"):
        logging.getLogger(name).setLevel(logging.WARNING)

    print(f"共 {len(scripts)} 段对话、{sum(len(script['turns']) for script in scripts)} 轮，"
          f"在真实库的副本上聊 ...", flush=True)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        conversations = list(pool.map(lambda script: converse(client, script), scripts))
    for conversation, script in zip(conversations, scripts):
        for index, (turn, step) in enumerate(zip(conversation["turns"], script["turns"])):
            check_turn(turn, step, tmp / "sandbox.db", chat.COMMON_SENSE_MARK,
                       conversation["turns"][:index])

    summary = summarize(conversations, info)
    print_summary(summary, info)
    if args.show:
        print_conversations(conversations)
    if args.out and not args.no_report:
        Path(args.out).write_text(json.dumps(
            {"summary": summary, "conversations": conversations}, ensure_ascii=False, indent=1),
            encoding="utf-8")
        print(f"\n逐条结果已写到 {args.out}")
    shutil.rmtree(tmp, ignore_errors=True)
    # 只有“模型调用失败、退回抽取式”才算跑砸了；期待没满足、格式问题都要人看 --show 的输出
    return 1 if summary["fell_back"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
