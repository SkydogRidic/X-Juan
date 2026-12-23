# -*- coding: utf-8 -*-
"""个性化路线推荐与伴随式讲解（SRS FR-03 / FR-04、UC-02）。

路线怎么来：
  1. 把景点按兴趣词命中、必看权重、演艺场次打分；
  2. 在时长预算内按分数挑站，再按景区官方 sort_order 还原成一条可步行路线；
  3. 同一次请求给三条不同取向：经典必看 / 文化深度 / 轻松半日。

讲解文本只取知识库里的结构化字段（文化内涵、详细介绍、游玩亮点、演艺信息）和该景点的
已审核知识块，不生成资料以外的事实。进度（暂停 / 跳过 / 上一站 / 下一站）落在 route_plan
表里，前端刷新后可以用 GET /routes/{id}/state 接回。
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid

from app.db import rows

# 兴趣关键词：游客说“历史/佛教/拍照/带孩子”，分别往这些字段上靠
INTEREST_KEYWORDS: dict[str, tuple[str, ...]] = {
    "历史": ("历史", "千年", "唐代", "古刹", "遗迹", "赵朴初", "佛教东传"),
    "文化": ("文化", "佛教", "禅", "艺术", "非遗", "木雕", "琉璃", "唐卡", "书法"),
    "佛教": ("佛教", "佛陀", "释迦牟尼", "祈福", "礼佛", "禅宗", "藏传", "南传"),
    "建筑": ("建筑", "牌坊", "石柱", "塔", "穹顶", "浮雕", "古建"),
    "自然": ("自然", "湖", "花海", "山林", "绿植", "银杏", "菩提", "水景"),
    "亲子": ("亲子", "孩子", "互动", "体验", "手作", "抄经", "拍照", "喂", "戏"),
    "摄影": ("拍照", "打卡", "同框", "美景", "夜景", "灯光", "花海", "全景"),
    "演艺": ("演出", "表演", "场次", "灯光秀", "禅行", "吉祥颂", "开园仪式"),
    "禅修": ("禅坐", "抄经", "禅茶", "静心", "冥想", "禅意"),
    "休闲": ("休息", "茶", "漫步", "放松", "安静", "座椅", "素面", "美食"),
}
INTEREST_ALIASES = {
    "历史文化": "历史", "人文": "文化", "佛教文化": "佛教", "古建": "建筑",
    "风景": "自然", "孩子": "亲子", "带娃": "亲子", "拍照": "摄影",
    "演出": "演艺", "表演": "演艺", "禅意": "禅修", "放松": "休闲", "美食": "休闲",
}

# 必看权重：没有明确偏好时也要保证游客看到的核心景点
MUST_SEE: dict[str, dict[str, float]] = {
    "lingshan": {"LS-011": 6.0, "LS-006": 5.0, "LS-013": 5.0, "LS-010": 2.5, "LS-014": 2.0},
    "nianhuawan": {"NH-005": 4.0, "NH-001": 3.0, "NH-003": 3.0, "NH-002": 2.5},
}

# 单站建议停留（分钟）。按景点体量人工标定，避免用行为明细里与景区无关的停留时长。
STAY_OVERRIDES = {
    "灵山大佛": 60, "灵山梵宫": 50, "五印坛城": 40, "佛教文化博览馆": 40,
    "九龙灌浴": 30, "祥符禅寺": 30, "五灯湖": 30, "香花月街": 40, "香月花街": 40,
    "梵天花海": 30, "拈花堂": 30, "鹿鸣谷": 30, "无尽意斋": 25, "拈花广场": 20,
    "灵山大照壁": 15, "五明桥": 10, "佛足坛": 15, "五智门": 15, "菩提大道": 15,
    "降魔浮雕": 15, "阿育王柱": 15, "百子戏弥勒": 10, "曼飞龙塔": 15,
}
DEFAULT_STAY = 20
WALK_MINUTES = 5

MODES = {
    "classic": {"title": "经典必看", "pace": "normal", "max_stops": None,
                "weights": {"演艺": 1.4, "摄影": 1.2, "文化": 1.1}},
    "culture": {"title": "文化深度", "pace": "normal", "max_stops": None,
                "weights": {"历史": 1.8, "文化": 1.7, "佛教": 1.6, "建筑": 1.5, "禅修": 1.4,
                            "亲子": 0.4, "演艺": 0.7}},
    "relaxed": {"title": "轻松半日", "pace": "relaxed", "max_stops": 5,
                "weights": {"休闲": 1.8, "自然": 1.6, "亲子": 1.3, "禅修": 1.2,
                            "历史": 0.6, "建筑": 0.6}},
}
PACE_FACTOR = {"relaxed": 1.15, "normal": 1.0, "packed": 0.85}
_TIME_RE = re.compile(r"\b(\d{1,2}:\d{2})\b")


def normalize_interests(values: list[str] | None) -> list[str]:
    result: list[str] = []
    for value in values or []:
        text = (value or "").strip()
        if not text:
            continue
        mapped = INTEREST_ALIASES.get(text, text)
        if mapped in INTEREST_KEYWORDS and mapped not in result:
            result.append(mapped)
    return result


def _attr_text(attr: dict) -> str:
    return " ".join(str(attr.get(key) or "") for key in (
        "name", "location", "core_function", "culture", "detail",
        "highlights", "performance_info", "remark"))


def _hits(attr: dict, interests: list[str]) -> dict[str, int]:
    text = _attr_text(attr)
    return {name: sum(1 for keyword in INTEREST_KEYWORDS[name] if keyword in text)
            for name in interests}


def _stay(attr: dict) -> int:
    return int(STAY_OVERRIDES.get(attr["name"], DEFAULT_STAY))


def _score(attr: dict, interests: list[str], mode: str, area_id: str) -> float:
    hits = _hits(attr, interests)
    weights = MODES[mode]["weights"]
    score = 1.0 + sum(min(count, 3) * 0.8 * weights.get(name, 1.0)
                     for name, count in hits.items())
    score += MUST_SEE.get(area_id, {}).get(attr["id"], 0.0) * (
        1.4 if mode == "classic" else 0.7)
    if attr.get("performance_info"):
        score += 0.4 if mode == "classic" else 0.1
    return round(score, 3)


def _visit_order(attrs: list[dict], start_id: str | None,
                 span: int | None = None) -> list[dict]:
    """按景区官方顺序排站；给了起点就从起点开始，走到头再回到前面。"""
    ordered = sorted(attrs, key=lambda item: (int(item.get("sort_order") or 0), item["id"]))
    if not start_id:
        return ordered
    start = next((item for item in ordered if item["id"] == start_id), None)
    if not start:
        return ordered
    start_key = int(start.get("sort_order") or 0)
    span = max(1, int(span or 0) or
               (max(int(item.get("sort_order") or 0) for item in ordered) + 1))
    return sorted(ordered, key=lambda item: (
        (int(item.get("sort_order") or 0) - start_key) % span, item["id"]))


def _performances(conn: sqlite3.Connection, attraction_id: str) -> list[dict]:
    found = rows(conn, """
        SELECT show_time, duration_min, note FROM performance
        WHERE attraction_id=? ORDER BY show_time
    """, (attraction_id,))
    return found


def _performance_times(attr: dict, performances: list[dict]) -> list[str]:
    if performances:
        return [item["show_time"] for item in performances]
    return _TIME_RE.findall(str(attr.get("performance_info") or ""))[:4]


def _reason(attr: dict, interests: list[str], mode: str) -> str:
    matched = [name for name, count in _hits(attr, interests).items() if count][:2]
    highlight = str(attr.get("highlights") or "").replace("；", "。").split("。")[0].strip()
    prefix = f"符合你对{'、'.join(matched)}的兴趣。" if matched else {
        "classic": "景区经典点位，第一次来值得一看。",
        "culture": "文化内涵深，适合慢慢看。",
        "relaxed": "停留轻松，适合歇脚。",
    }[mode]
    return prefix + (highlight[:60] if highlight else "")


def _build_route(conn: sqlite3.Connection, area_id: str, attractions: list[dict],
                 interests: list[str], duration_min: int, start_id: str | None,
                 mode: str) -> dict | None:
    config = MODES[mode]
    pace = PACE_FACTOR[config["pace"]]
    must_see = MUST_SEE.get(area_id, {})

    def priority(pair: tuple[float, dict]) -> tuple:
        score, attr = pair
        # 经典 / 文化路线先保住必看点（尤其灵山大佛这种大体量景点），再按兴趣分排；
        # 轻松路线不强制爬高，纯按偏好分。
        if mode in ("classic", "culture") and attr["id"] in must_see:
            return (0, -must_see[attr["id"]], -score, int(attr.get("sort_order") or 0))
        return (1, 0.0, -score, int(attr.get("sort_order") or 0))

    scored = sorted(
        ((_score(attr, interests, mode, area_id), attr) for attr in attractions),
        key=priority)
    picked: list[tuple[float, dict]] = []
    used = 0
    for score, attr in scored:
        if config["max_stops"] and len(picked) >= config["max_stops"]:
            break
        stay = int(round(_stay(attr) * pace))
        extra = WALK_MINUTES if picked else 0
        if picked and used + stay + extra > duration_min:
            continue
        picked.append((score, attr))
        used += stay + extra
    # 时长太短时允许少于三站；时长够时保证至少有可看的两三站
    floor = 3 if duration_min >= 120 else (2 if duration_min >= 60 else 1)
    if len(picked) < min(floor, len(attractions)):
        picked = scored[:min(floor, len(attractions))]

    span = max(int(item.get("sort_order") or 0) for item in attractions) + 1
    ordered = _visit_order([attr for _, attr in picked], start_id, span)
    stops = []
    total = 0
    for index, attr in enumerate(ordered):
        stay = int(round(_stay(attr) * pace))
        performances = _performances(conn, attr["id"])
        total += stay + (WALK_MINUTES if index else 0)
        matched = [name for name, count in _hits(attr, interests).items() if count]
        stops.append({
            "order": index,
            "attraction_id": attr["id"],
            "name": attr["name"],
            "stay_min": stay,
            "score": next(score for score, item in picked if item["id"] == attr["id"]),
            "reason": _reason(attr, interests, mode),
            "narration_focus": (str(attr.get("culture") or attr.get("core_function") or "")
                                .strip()[:80]),
            "tags": matched,
            "performances": performances,
            "performance_times": _performance_times(attr, performances),
            "location": str(attr.get("location") or "").strip()[:100],
        })
    if not stops:
        return None
    tag_text = "、".join(interests) if interests else "经典"
    return {
        "id": uuid.uuid4().hex,
        "area_id": area_id,
        "title": f"{_duration_label(duration_min)} · {config['title']}",
        "tags": tag_text,
        "total_minutes": total,
        "stops": stops,
        "status": "offered",
        "current_index": 0,
        "narration_state": "idle",
    }


def _duration_label(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} 分钟"
    hours = minutes / 60
    return f"{hours:g} 小时"


def recommend(conn: sqlite3.Connection, area_id: str, *,
              interests: list[str] | None = None, duration_min: int = 180,
              start_id: str | None = None, pace: str = "normal",
              session_id: str = "", save: bool = True) -> list[dict]:
    """生成 1~3 条路线；默认落库，游客选定后由 select_route 标记。"""
    if pace not in PACE_FACTOR:
        raise ValueError("pace 只能是 relaxed / normal / packed")
    duration_min = max(30, min(600, int(duration_min)))
    interests = normalize_interests(interests)
    attractions = rows(conn, """
        SELECT id, area_id, name, location, params, core_function, culture, detail,
               highlights, performance_info, remark, sort_order
        FROM attraction WHERE area_id=? ORDER BY sort_order, id
    """, (area_id,))
    if not attractions:
        raise LookupError("该景区还没有景点数据，无法规划路线")

    routes: list[dict] = []
    seen: set[tuple] = set()
    for mode in ("classic", "culture", "relaxed"):
        route = _build_route(conn, area_id, attractions, interests,
                             duration_min, start_id, mode)
        if not route:
            continue
        key = tuple(stop["attraction_id"] for stop in route["stops"])
        if key in seen:
            continue
        seen.add(key)
        route["session_id"] = session_id
        routes.append(route)

    if save:
        for route in routes:
            conn.execute(
                """INSERT INTO route_plan
                   (id, area_id, session_id, title, tags, total_minutes, stops_json,
                    status, current_index, narration_state)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'offered', 0, 'idle')""",
                (route["id"], area_id, session_id, route["title"], route["tags"],
                 route["total_minutes"], json.dumps(route["stops"], ensure_ascii=False)))
    return routes


def _route_row(conn: sqlite3.Connection, route_id: str) -> sqlite3.Row:
    found = conn.execute("SELECT * FROM route_plan WHERE id=?", (route_id,)).fetchone()
    if not found:
        raise LookupError("路线不存在")
    return found


def route_payload(found: sqlite3.Row) -> dict:
    data = dict(found)
    data["stops"] = json.loads(data.pop("stops_json") or "[]")
    return data


def get_route(conn: sqlite3.Connection, route_id: str) -> dict:
    return route_payload(_route_row(conn, route_id))


def select_route(conn: sqlite3.Connection, route_id: str) -> dict:
    _route_row(conn, route_id)
    conn.execute(
        """UPDATE route_plan
           SET status='selected', current_index=0, narration_state='active',
               selected_at=COALESCE(selected_at, datetime('now','localtime')),
               updated_at=datetime('now','localtime')
           WHERE id=?""", (route_id,))
    return get_route(conn, route_id)


def _chunks_for(conn: sqlite3.Connection, attraction_id: str) -> list[dict]:
    return rows(conn, """
        SELECT c.id, c.title, c.content
        FROM knowledge_chunk c JOIN knowledge_doc d ON d.id = c.doc_id
        WHERE c.attraction_id=? AND c.status='approved'
          AND c.chunking_version = d.chunking_version
        ORDER BY c.seq, c.id LIMIT 4
    """, (attraction_id,))


def _clean(text: str, limit: int) -> str:
    return re.sub(r"\s+", "", str(text or "")).strip()[:limit]


def narration_for(conn: sqlite3.Connection, route: dict, index: int | None = None) -> dict:
    stops = route["stops"]
    if not stops:
        raise LookupError("这条路线没有站点")
    index = max(0, min(len(stops) - 1, int(route.get("current_index", 0)
                                          if index is None else index)))
    stop = stops[index]
    attr = conn.execute(
        "SELECT * FROM attraction WHERE id=?", (stop["attraction_id"],)).fetchone()
    if not attr:
        raise LookupError("站点对应的景点已不存在")
    attr = dict(attr)
    chunks = _chunks_for(conn, attr["id"])

    parts = [f"我们现在来到{attr['name']}。"]
    for key, prefix in (("core_function", ""), ("culture", "这里的文化内涵是："),
                        ("highlights", "值得留意的是："),
                        ("performance_info", "小提醒：")):
        text = _clean(attr.get(key) or "", 260)
        if text and text not in "".join(parts):
            parts.append(prefix + text)
    if len(parts) == 1 and chunks:
        parts.append(_clean(chunks[0]["content"], 400))
    text = "".join(parts)[:900]

    return {
        "route_id": route["id"],
        "index": index,
        "total": len(stops),
        "attraction_id": attr["id"],
        "name": attr["name"],
        "text": text,
        "performance_times": stop.get("performance_times", []),
        "citations": [{"chunk_id": item["id"], "title": item["title"]} for item in chunks],
        "prev": index > 0,
        "next": index < len(stops) - 1,
    }


ACTIONS = {"start", "pause", "resume", "next", "prev", "skip", "goto", "finish"}


def advance(conn: sqlite3.Connection, route_id: str, action: str,
            index: int | None = None) -> dict:
    """推进讲解状态。返回新的 state + 当前站讲解（暂停时 play=False）。"""
    if action not in ACTIONS:
        raise ValueError(f"action 只能是 {', '.join(sorted(ACTIONS))}")
    found = _route_row(conn, route_id)
    route = route_payload(found)
    stops = route["stops"]
    if not stops:
        raise LookupError("这条路线没有站点")
    last = len(stops) - 1
    current = int(route["current_index"])
    state = route["narration_state"]
    status = route["status"]
    skipped = False

    if action == "start":
        current = max(0, min(last, index if index is not None else current))
        state, status = "active", "selected"
    elif action == "pause":
        state = "paused"
    elif action == "resume":
        state = "active"
    elif action in ("next", "skip"):
        if current >= last:
            current, state, status = last, "finished", "completed"
        else:
            current, state = current + 1, "active"
        skipped = action == "skip"
    elif action == "prev":
        current, state = max(0, current - 1), "active"
    elif action == "goto":
        if index is None or not (0 <= int(index) <= last):
            raise ValueError(f"index 必须在 0~{last} 之间")
        current, state = int(index), "active"
    elif action == "finish":
        current, state, status = last, "finished", "completed"

    conn.execute(
        """UPDATE route_plan
           SET current_index=?, narration_state=?, status=?, updated_at=datetime('now','localtime')
           WHERE id=?""", (current, state, status, route_id))
    route.update({"current_index": current, "narration_state": state, "status": status})
    station = narration_for(conn, route, current)
    return {
        "route_id": route_id, "action": action, "state": state, "status": status,
        "current_index": current, "total": len(stops),
        "play": state == "active", "skipped": skipped, "station": station,
    }


def route_state(conn: sqlite3.Connection, route_id: str) -> dict:
    route = get_route(conn, route_id)
    station = narration_for(conn, route, route["current_index"]) if route["stops"] else None
    return {"route": route, "station": station, "play": route["narration_state"] == "active"}


# ---------------- 弱定位降级（SRS 3.5（2）/ IN-06） ----------------

def _route_current_stop(conn: sqlite3.Connection, route_id: str) -> str | None:
    found = conn.execute(
        "SELECT stops_json, current_index FROM route_plan WHERE id=?", (route_id,)).fetchone()
    if not found:
        return None
    try:
        stops = json.loads(found["stops_json"] or "[]")
        index = max(0, min(len(stops) - 1, int(found["current_index"])))
        return stops[index]["attraction_id"] if stops else None
    except (ValueError, KeyError, IndexError):
        return None


def locate(conn: sqlite3.Connection, area_id: str, *, mode: str = "auto",
           attraction_id: str | None = None, code: str | None = None,
           route_id: str | None = None) -> dict:
    """扫码 / 手动选点 / 按路线顺序的盲导；定位不可用时也能继续讲解。"""
    if mode not in {"auto", "qr", "manual", "route"}:
        raise ValueError("mode 只能是 auto / qr / manual / route")
    resolved_id = attraction_id
    if code:
        # 二维码内容形如 XJ:LS-006 / xj-LS-006 / 直接 LS-006
        token = code.strip()
        if ":" in token:
            token = token.split(":")[-1]
        elif token.lower().startswith("xj-"):
            token = token[3:]
        resolved_id = token
        mode = "qr"
    elif route_id:
        resolved_id = _route_current_stop(conn, route_id)
        mode = "route"
    elif resolved_id:
        mode = "manual"

    if resolved_id:
        attr = conn.execute(
            "SELECT id, name, sort_order FROM attraction WHERE id=? AND area_id=?",
            (resolved_id, area_id)).fetchone()
        if not attr:
            raise LookupError("该点位上没有对应的景点")
        confidence = 1.0 if mode in {"qr", "manual"} else 0.7
        return {
            "area_id": area_id, "mode": mode, "confidence": confidence,
            "attraction": {"id": attr["id"], "name": attr["name"]},
            "fallback": False,
            "message": f"定位到{attr['name']}，可以从这里开始讲。" if confidence >= 0.7
            else f"按你选的路线，现在应该在{attr['name']}附近。",
        }

    # 没有任何定位信息：盲导模式，按景区官方顺序从第一站开始
    first = conn.execute(
        "SELECT id, name FROM attraction WHERE area_id=? ORDER BY sort_order, id LIMIT 1",
        (area_id,)).fetchone()
    if not first:
        raise LookupError("该景区还没有景点数据")
    return {
        "area_id": area_id, "mode": "blind", "confidence": 0.3,
        "attraction": {"id": first["id"], "name": first["name"]},
        "fallback": True,
        "ask_back": "我暂时定位不到你，可以从景区入口或第一站开始，也可以告诉我附近的建筑名字。",
        "message": f"定位不可用，先按游览顺序从{first['name']}讲起。",
    }
