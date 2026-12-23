# -*- coding: utf-8 -*-
"""游客感受度报告与运营数据大屏（SRS FR-09 / FR-10、UC-07 / UC-08）。

指标口径只有这一份：大屏、报告、导出都调用 _metrics()，避免两个页面各算一套。
数据来自真实运行日志（qa_log / feedback / emotion_log / route_plan），不编造样本。
区间内问答少于 10 条时明确提示“数据量不足，结论仅供参考”（UC-07 异常事件流 2b）。
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
from datetime import date, datetime, timedelta

from app.db import rows
from app.services.emotion import emotion_summary

CATEGORIES = (
    ("门票与价格", ("门票", "票价", "多少钱", "价格", "免费", "优惠", "学生", "半价", "收费")),
    ("开放时间", ("几点", "时间", "开放", "营业", "闭馆", "开馆", "开演", "场次")),
    ("交通与停车", ("怎么去", "交通", "公交", "地铁", "停车", "自驾", "入口", "地址", "打车")),
    ("路线与游览", ("路线", "怎么走", "半天", "一天", "小时", "顺序", "游览", "推荐", "逛")),
    ("演出与活动", ("演出", "表演", "灯光秀", "禅行", "吉祥颂", "活动", "仪式")),
    ("餐饮与购物", ("吃饭", "餐厅", "美食", "素面", "购物", "商店", "文创", "特产")),
    ("服务设施", ("厕所", "卫生间", "休息", "轮椅", "母婴", "寄存", "充电", "wifi", "医务")),
    ("历史文化", ("历史", "文化", "佛教", "传说", "典故", "建筑", "由来")),
)
OTHER = "其他"
MIN_SAMPLE = 10


def _category(question: str) -> str:
    for name, keywords in CATEGORIES:
        if any(keyword in question for keyword in keywords):
            return name
    return OTHER


def _clause(area_id: str | None, column: str = "created_at") -> tuple[str, list]:
    where = f"date({column}) BETWEEN date(?) AND date(?)"
    params: list = []
    if area_id:
        where += " AND area_id=?"
        params.append(area_id)
    return where, params


def _metrics(conn: sqlite3.Connection, area_id: str | None,
             start: str, end: str) -> dict:
    where, extra = _clause(area_id)
    params = [start, end] + extra
    row = conn.execute(
        f"""SELECT COUNT(*) AS questions,
                   COUNT(DISTINCT CASE WHEN session_id != '' THEN session_id END) AS sessions,
                   SUM(CASE WHEN satisfied IS NOT NULL THEN 1 ELSE 0 END) AS rated,
                   SUM(CASE WHEN satisfied = 1 THEN 1 ELSE 0 END) AS positive,
                   AVG(CASE WHEN latency_ms > 0 THEN latency_ms END) AS avg_latency,
                   COUNT(DISTINCT TRIM(question)) AS distinct_questions
            FROM qa_log WHERE {where}""", params).fetchone()
    questions = int(row["questions"] or 0)
    rated = int(row["rated"] or 0)
    positive = int(row["positive"] or 0)
    if area_id:
        feedback_pending = conn.execute(
            """SELECT COUNT(*) FROM feedback f LEFT JOIN qa_log q ON q.id=f.qa_id
               WHERE f.status='pending'
                 AND date(f.created_at) BETWEEN date(?) AND date(?)
                 AND q.area_id=?""", (start, end, area_id)).fetchone()[0]
    else:
        feedback_pending = conn.execute(
            """SELECT COUNT(*) FROM feedback WHERE status='pending'
               AND date(created_at) BETWEEN date(?) AND date(?)""",
            (start, end)).fetchone()[0]
    route_clause = ("area_id=? AND " if area_id else "") + \
        "date(COALESCE(selected_at, created_at)) BETWEEN date(?) AND date(?)"
    route_params = ([area_id] if area_id else []) + [start, end]
    route_selected = conn.execute(
        f"""SELECT COUNT(*) FROM route_plan
            WHERE status IN ('selected','completed') AND {route_clause}""",
        route_params).fetchone()[0]
    return {
        "period": {"start": start, "end": end},
        "area_id": area_id or "all",
        "questions": questions,
        "sessions": int(row["sessions"] or 0),
        "distinct_questions": int(row["distinct_questions"] or 0),
        "rated": rated,
        "positive": positive,
        "satisfaction_rate": round(positive / rated, 3) if rated else None,
        "avg_latency_ms": int(row["avg_latency"] or 0),
        "feedback_pending": int(feedback_pending),
        "route_selections": int(route_selected),
        "enough": questions >= MIN_SAMPLE,
    }


def _hot(conn: sqlite3.Connection, area_id: str | None,
         start: str, end: str, limit: int = 10) -> list[dict]:
    where, extra = _clause(area_id)
    return rows(conn, f"""
        SELECT TRIM(question) AS q, COUNT(*) AS count
        FROM qa_log WHERE {where}
        GROUP BY TRIM(question) ORDER BY count DESC, q LIMIT ?
    """, [start, end] + extra + [limit])


def _categories(conn: sqlite3.Connection, area_id: str | None,
                start: str, end: str) -> list[dict]:
    where, extra = _clause(area_id)
    questions = rows(conn, f"SELECT question FROM qa_log WHERE {where}",
                     [start, end] + extra)
    counts: dict[str, int] = {}
    for item in questions:
        name = _category(item["question"])
        counts[name] = counts.get(name, 0) + 1
    total = sum(counts.values()) or 1
    return [{"name": name, "count": count, "share": round(count / total, 3)}
            for name, count in sorted(counts.items(), key=lambda pair: -pair[1])]


def _routes(conn: sqlite3.Connection, area_id: str | None,
            start: str, end: str, limit: int = 5) -> dict:
    where = ("area_id=? AND " if area_id else "") + \
        "status IN ('selected','completed') AND date(COALESCE(selected_at, created_at)) " \
        "BETWEEN date(?) AND date(?)"
    params = ([area_id] if area_id else []) + [start, end]
    titles = rows(conn, f"""
        SELECT title, COUNT(*) AS count FROM route_plan WHERE {where}
        GROUP BY title ORDER BY count DESC, title LIMIT ?
    """, params + [limit])
    tag_counts: dict[str, int] = {}
    for item in rows(conn, f"SELECT tags FROM route_plan WHERE {where}", params):
        for tag in str(item["tags"] or "").replace(",", "、").split("、"):
            tag = tag.strip()
            if tag:
                tag_counts[tag] = tag_counts.get(tag, 0) + 1
    tags = [{"tag": tag, "count": count}
            for tag, count in sorted(tag_counts.items(), key=lambda pair: -pair[1])[:limit]]
    return {"selected": sum(item["count"] for item in titles),
            "top_titles": titles, "top_tags": tags}


def _suggestions(metrics: dict, categories: list[dict], emotions: dict,
                 hot: list[dict]) -> list[str]:
    tips: list[str] = []
    if not metrics["enough"]:
        tips.append("区间内问答少于 10 条，结论仅供参考；建议积累样本后再看趋势。")
    rate = metrics["satisfaction_rate"]
    if rate is not None and rate < 0.7 and metrics["rated"] >= MIN_SAMPLE:
        tips.append(f"满意度 {rate:.0%} 偏低，建议复核高频问题命中的知识块是否准确、完整。")
    if metrics["avg_latency_ms"] > 5000:
        tips.append(f"平均响应 {metrics['avg_latency_ms']} ms 偏高，建议检查检索与模型调用耗时。")
    if emotions.get("negative_share", 0) >= 0.2 and emotions.get("total", 0) >= MIN_SAMPLE:
        tips.append("负面情绪占比超过 20%，建议关注排队、疲劳、找路等现场体验问题。")
    if categories:
        top = categories[0]
        if top["share"] >= 0.3 and top["name"] != OTHER:
            tips.append(f"“{top['name']}”类问题占 {top['share']:.0%}，建议补充该类 FAQ 与讲解词。")
        weak = next((item for item in categories if item["name"] == OTHER
                     and item["share"] >= 0.25), None)
        if weak:
            tips.append("“其他”类占比较高，建议从热词里挑出未归类问题，补充同义表述。")
    if hot and hot[0]["count"] >= 5:
        tips.append(f"高频问题“{hot[0]['q']}”出现 {hot[0]['count']} 次，可考虑做成快捷问答。")
    if not tips:
        tips.append("本期指标平稳，暂未发现需要立即处理的问题。")
    return tips


def _daily_trend(conn: sqlite3.Connection, area_id: str | None,
                 start: str, end: str) -> list[dict]:
    where, extra = _clause(area_id)
    found = rows(conn, f"""
        SELECT date(created_at) AS day,
               COUNT(*) AS questions,
               COUNT(DISTINCT CASE WHEN session_id != '' THEN session_id END) AS sessions,
               SUM(CASE WHEN satisfied = 1 THEN 1 ELSE 0 END) AS positive,
               SUM(CASE WHEN satisfied IS NOT NULL THEN 1 ELSE 0 END) AS rated
        FROM qa_log WHERE {where}
        GROUP BY date(created_at) ORDER BY day
    """, [start, end] + extra)
    return [{
        "date": item["day"], "questions": item["questions"], "sessions": item["sessions"],
        "satisfaction_rate": round(item["positive"] / item["rated"], 3)
        if item["rated"] else None,
    } for item in found]


def build_report(conn: sqlite3.Connection, *, area_id: str | None,
                 start: str, end: str, compare: bool = False) -> dict:
    metrics = _metrics(conn, area_id, start, end)
    hot = _hot(conn, area_id, start, end)
    categories = _categories(conn, area_id, start, end)
    emotions = emotion_summary(conn, area_id=area_id, start=start, end=end)
    routes = _routes(conn, area_id, start, end)
    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "area_id": area_id or "all",
        "metrics": metrics,
        "hot_questions": hot,
        "categories": categories,
        "emotions": emotions,
        "routes": routes,
        "suggestions": _suggestions(metrics, categories, emotions, hot),
        "warning": "" if metrics["enough"] else "数据量不足，结论仅供参考",
    }
    if compare:
        start_day = date.fromisoformat(start)
        end_day = date.fromisoformat(end)
        days = (end_day - start_day).days + 1
        prev_end = start_day - timedelta(days=1)
        prev_start = prev_end - timedelta(days=days - 1)
        previous = _metrics(conn, area_id, prev_start.isoformat(), prev_end.isoformat())
        report["compare"] = {
            "period": previous["period"],
            "questions": previous["questions"],
            "satisfaction_rate": previous["satisfaction_rate"],
            "questions_delta": metrics["questions"] - previous["questions"],
            "satisfaction_delta": (
                None if metrics["satisfaction_rate"] is None
                or previous["satisfaction_rate"] is None
                else round(metrics["satisfaction_rate"] - previous["satisfaction_rate"], 3)),
        }
    return report


def save_report(conn: sqlite3.Connection, report: dict, *, created_by: str = "") -> dict:
    period = report["metrics"]["period"]
    cur = conn.execute(
        """INSERT INTO report_snapshot (area_id, start_date, end_date, payload, created_by)
           VALUES (?, ?, ?, ?, ?)""",
        (None if report["area_id"] == "all" else report["area_id"],
         period["start"], period["end"],
         json.dumps(report, ensure_ascii=False), created_by))
    return {"id": int(cur.lastrowid), **report}


def list_reports(conn: sqlite3.Connection, area_id: str | None = None,
                 limit: int = 20) -> list[dict]:
    clause, params = "", []
    if area_id:
        clause, params = "WHERE area_id=?", [area_id]
    found = rows(conn, f"""
        SELECT id, area_id, start_date, end_date, created_by, created_at
        FROM report_snapshot {clause} ORDER BY id DESC LIMIT ?
    """, params + [limit])
    return found


def get_report(conn: sqlite3.Connection, report_id: int) -> dict:
    found = conn.execute(
        "SELECT * FROM report_snapshot WHERE id=?", (report_id,)).fetchone()
    if not found:
        raise LookupError("报告不存在")
    data = dict(found)
    data["payload"] = json.loads(data["payload"] or "{}")
    return data


def report_csv(conn: sqlite3.Connection, report_id: int) -> str:
    data = get_report(conn, report_id)["payload"]
    metrics = data.get("metrics", {})
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["游客感受度报告", f"{metrics.get('period', {}).get('start')} ~ "
                                     f"{metrics.get('period', {}).get('end')}"])
    writer.writerow(["指标", "数值"])
    for key, label in (("questions", "问答量"), ("sessions", "会话数"),
                       ("distinct_questions", "去重问题数"),
                       ("satisfaction_rate", "满意度"),
                       ("avg_latency_ms", "平均响应(ms)"),
                       ("route_selections", "路线选择次数"),
                       ("feedback_pending", "待处理反馈")):
        writer.writerow([label, metrics.get(key)])
    writer.writerow([])
    writer.writerow(["问题分类", "数量", "占比"])
    for item in data.get("categories", []):
        writer.writerow([item["name"], item["count"], item["share"]])
    writer.writerow([])
    writer.writerow(["高频问题", "次数"])
    for item in data.get("hot_questions", []):
        writer.writerow([item["q"], item["count"]])
    writer.writerow([])
    writer.writerow(["服务建议"])
    for tip in data.get("suggestions", []):
        writer.writerow([tip])
    return buffer.getvalue()


def dashboard(conn: sqlite3.Connection, *, area_id: str | None,
              start: str, end: str) -> dict:
    metrics = _metrics(conn, area_id, start, end)
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "period": {"start": start, "end": end},
        "area_id": area_id or "all",
        "metrics": metrics,
        "trend": _daily_trend(conn, area_id, start, end),
        "hot_questions": _hot(conn, area_id, start, end, limit=8),
        "categories": _categories(conn, area_id, start, end),
        "emotions": emotion_summary(conn, area_id=area_id, start=start, end=end),
        "routes": _routes(conn, area_id, start, end),
        "areas": _area_breakdown(conn, start, end),
        "pipeline": _pipeline(conn),
        "enough": metrics["enough"],
    }


def _area_breakdown(conn: sqlite3.Connection, start: str, end: str) -> list[dict]:
    return rows(conn, """
        SELECT a.id, a.name,
               (SELECT COUNT(*) FROM qa_log q
                 WHERE q.area_id=a.id AND date(q.created_at) BETWEEN date(?) AND date(?)) AS questions,
               (SELECT COUNT(*) FROM qa_log q
                 WHERE q.area_id=a.id AND q.satisfied IS NOT NULL
                   AND date(q.created_at) BETWEEN date(?) AND date(?)) AS rated,
               (SELECT COUNT(*) FROM qa_log q
                 WHERE q.area_id=a.id AND q.satisfied=1
                   AND date(q.created_at) BETWEEN date(?) AND date(?)) AS positive,
               (SELECT COUNT(*) FROM knowledge_chunk c
                 JOIN knowledge_doc d ON d.id=c.doc_id
                 WHERE c.area_id=a.id AND c.status='approved'
                   AND c.chunking_version=d.chunking_version) AS chunks,
               (SELECT COUNT(*) FROM knowledge_chunk c
                 JOIN knowledge_doc d ON d.id=c.doc_id
                 WHERE c.area_id=a.id AND c.status='pending'
                   AND c.chunking_version=d.chunking_version) AS pending
        FROM scenic_area a ORDER BY a.created_at, a.id
    """, (start, end, start, end, start, end))


def _pipeline(conn: sqlite3.Connection) -> dict:
    def count(sql: str) -> int:
        return int(conn.execute(sql).fetchone()[0])
    return {
        "docs": count("SELECT COUNT(*) FROM knowledge_doc"),
        "approved_chunks": count("SELECT COUNT(*) FROM knowledge_chunk WHERE status='approved'"),
        "pending_chunks": count("SELECT COUNT(*) FROM knowledge_chunk WHERE status='pending'"),
        "offline_chunks": count("SELECT COUNT(*) FROM knowledge_chunk WHERE status='offline'"),
        "pending_feedback": count("SELECT COUNT(*) FROM feedback WHERE status='pending'"),
    }
