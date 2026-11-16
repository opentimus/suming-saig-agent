#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 武汉海辞科技有限公司
"""武汉导览 · 线路模式：查询 G1-G9，输出文字行程单并生成同一张单页。

用法:
    python3 query_route.py G1 G2 --out /abs/path/to/workspace/wuhan-guide.html
    python3 query_route.py --days 3      # 3 日游，自动推导为 G1 G2 G3
    python3 query_route.py --find 黄鹤楼  # 按景点名反查所属线路
    python3 query_route.py --all         # 导出全部 9 条线路
    python3 query_route.py --days 2 --exclude 黄鹤楼 --hours 8   # 排除景点并按时长裁剪
    python3 query_route.py G1 G2 --replace 东湖=汉街             # 线路内替换景点（精确名）
    python3 query_route.py --all --area 汉口 --theme 夜景         # 按片区/主题筛选
    python3 query_route.py --days 2 --preselect G1               # 页面默认只预选 G1

与导览模式（show_map.py）共用同一份模板、同一个 ASCII 文件名 wuhan-guide.html，
后者同名覆盖；全景导览零接口，本模式一次接口调用同时产出 stdout 文字行程单与单页。
行程内的景点顺序以接口「排序」字段递增为准（可用 --no-sort 退回接口返回顺序）。

代号表:
    G1 龟蛇主线   G2 内东湖主线 G3 外东湖主线
    G4 武昌主线   G5 汉口主线   G6 汉阳主线
    G7 汉口支线   G8 武昌支线   G9 光谷支线

可选环境变量:
    WUHAN_ROUTE_API_TOKEN 覆盖默认接口 Token
    WUHAN_ROUTE_BASE_URL  覆盖默认服务地址（默认 https://admin.aoaerp.com）
    WUHAN_ROUTE_APP       覆盖默认应用名（默认 SPU）
    WUHAN_ROUTE_TABLE     覆盖默认表名（默认 旅遊线路）
"""

import argparse
import base64
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import guide_common as gc

BASE_URL = os.environ.get("WUHAN_ROUTE_BASE_URL", "https://admin.aoaerp.com")
API_TOKEN = os.environ.get(
    "WUHAN_ROUTE_API_TOKEN",
    "0FpMQZUGcTc2lhOhPEZm_Q3F9i1q1rL73ncfJTMGpqGIWFjwld2K0otOHBFcVR6YO9z42ZvEe7EtyGy3lO2JRcrjKNUYCbHRde_5aZgjPMp-Kgzx_9tk2qPeexJXxUsu",
)
APP_NAME = os.environ.get("WUHAN_ROUTE_APP", "SPU")
TABLE_NAME = os.environ.get("WUHAN_ROUTE_TABLE", "旅遊线路")

# 路径不带 /v1 前缀：/v1/api/lowcode/... 会被 nginx 以 405 拒绝
ENDPOINT = f"{BASE_URL.rstrip('/')}/api/lowcode/normal/dify/app/table/record/page"
PAGE_SIZE = 100

ROUTE_NAMES = {
    "G1": "龟蛇主线",
    "G2": "内东湖主线",
    "G3": "外东湖主线",
    "G4": "武昌主线",
    "G5": "汉口主线",
    "G6": "汉阳主线",
    "G7": "汉口支线",
    "G8": "武昌支线",
    "G9": "光谷支线",
}
NAME_TO_CODE = {v: k for k, v in ROUTE_NAMES.items()}

# 规范衔接链：G1→G2【G9】→G3→G4【G8】→G5【G7】→G6
ROUTE_CHAIN = ["G1", "G2", "G9", "G3", "G4", "G8", "G5", "G7", "G6"]
MAIN_LINES = ["G1", "G2", "G3", "G4", "G5", "G6"]
BRANCH_FILL = ["G9", "G8", "G7"]
# 支线挂靠的主线：G2 后补 G9、G4 后补 G8、G5 后补 G7
BRANCH_HOST = {"G9": "G2", "G8": "G4", "G7": "G5"}


def fetch_records() -> tuple:
    """拉取「旅遊线路」表全量记录。

    该接口的 record 过滤条件在服务端不生效（实测 lt/eq 均返回全量），
    因此这里拉全量，由调用方在客户端按代号筛选。
    """
    payload = {"appName": APP_NAME, "tableName": TABLE_NAME, "record": {}}
    req = urllib.request.Request(
        f"{ENDPOINT}?pageNum=1&pageSize={PAGE_SIZE}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {API_TOKEN}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise SystemExit(f"请求失败 HTTP {e.code}: {body}")
    except urllib.error.URLError as e:
        raise SystemExit(f"请求失败: {e.reason}")

    payload_data = data.get("data") or {}
    rows = payload_data.get("rows") or []
    total = payload_data.get("total")
    if not rows:
        raise SystemExit(f"接口未返回数据: {json.dumps(data, ensure_ascii=False)[:500]}")
    return rows, total


def field_text(fields: list, name: str) -> str:
    """取字段文本，兼容 [{"text": "..."}] 与纯字符串两种形态。"""
    for f in fields:
        if f.get("name") != name:
            continue
        value = f.get("value")
        if isinstance(value, list):
            if not value:
                return ""
            first = value[0]
            return str(first.get("text", "")) if isinstance(first, dict) else str(first)
        return "" if value is None else str(value)
    return ""


def field_url(fields: list, name: str) -> str:
    """取图片类字段 URL，兼容 [{"link","text","type":"url"}] 与纯字符串两种形态。

    优先取 `link`，回落到 `text`；缺失或非 http(s) 时返回空串。
    """
    for f in fields:
        if f.get("name") != name:
            continue
        value = f.get("value")
        if isinstance(value, list):
            if not value:
                return ""
            first = value[0]
            if isinstance(first, dict):
                url = (first.get("link") or first.get("text") or "").strip()
            else:
                url = str(first).strip()
        elif isinstance(value, str):
            url = value.strip()
        else:
            url = ""
        if url.lower().startswith(("http://", "https://")):
            return url
        return ""


def normalize(rows: list) -> list:
    """把接口记录归一化为景点字典，丢弃代号不在 G1-G9 的记录。"""
    records = []
    for idx, row in enumerate(rows):
        fields = row.get("payloadFieldList") or []
        code = field_text(fields, "路线代号").strip().upper()
        if code not in ROUTE_NAMES:
            continue
        records.append(
            {
                "idx": idx,
                "code": code,
                "order": parse_order(field_text(fields, "排序")),
                "spot": field_text(fields, "景点名称").strip(),
                "kind": field_text(fields, "类型").strip(),
                "duration": field_text(fields, "花费时间").strip(),
                "stars": field_text(fields, "推荐指数").strip(),
                "review": field_text(fields, "点评").strip(),
                "area": field_text(fields, "起止片区").strip(),
                "img1": field_url(fields, "图片1"),
                "img2": field_url(fields, "图片2"),
                "img3": field_url(fields, "图片3"),
            }
        )
    return records


def parse_hours(text: str) -> float:
    """从 '0.5h' / '1h' / '2小时' 等文本中提取小时数，无法解析时按 0 计。"""
    m = re.search(r"(\d+(?:\.\d+)?)", text or "")
    return float(m.group(1)) if m else 0.0


def parse_order(text: str):
    """解析「排序」字段为数值（整数或小数），缺失/非数字返回 None。"""
    m = re.search(r"-?\d+(?:\.\d+)?", text or "")
    return float(m.group()) if m else None


def sort_spots(group: list) -> list:
    """同一线路内的景点按「排序」字段递增排列。

    - 排序值相同的（异常数据）保持接口返回顺序。
    - 排序值缺失或非数字的记录排在有值记录之后，相对顺序沿用接口返回顺序，
      在「排序」字段整体不可用时会退化为此前的录入顺序。
    """
    ranked, unranked = [], []
    for pos, record in enumerate(group):
        target = ranked if record.get("order") is not None else unranked
        target.append((pos, record))
    ranked.sort(key=lambda item: (item[1]["order"], item[0]))
    return [record for _, record in ranked] + [record for _, record in unranked]


def image_issues(records: list) -> list:
    """汇总「图片」字段的数据质量问题：全表图片完全相同（占位数据）或某景点缺图。"""
    problems = []
    triples = {}
    missing = []
    for r in records:
        triple = (r.get("img1"), r.get("img2"), r.get("img3"))
        triples.setdefault(triple, 0)
        triples[triple] += 1
        if not any(triple):
            missing.append(r["spot"] or "（未命名景点）")
    distinct = [t for t in triples if any(t)]
    if distinct and len(distinct) == 1 and len(records) > 1:
        problems.append(
            f"全部 {len(records)} 条记录的「图片1/2/3」均为同一组占位图，"
            f"并非按景点区分的真实配图：{distinct[0][0][:60]}…"
        )
    elif missing:
        problems.append(f"缺少图片的景点（{len(missing)} 个）：{'、'.join(missing[:10])}"
                        + (" 等" if len(missing) > 10 else ""))
    return problems


def images_are_placeholder(records: list) -> bool:
    """全表图片为同一组占位图（非按景点区分）时返回 True。

    判定：去重后仅剩 1 组非空图片组合、且记录数 > 1。此时卡片只渲染文字版，
    避免满屏重复图，待后台按景点补齐真实配图后自动恢复嵌图。
    """
    triples = {(r.get("img1"), r.get("img2"), r.get("img3")) for r in records}
    distinct = [t for t in triples if any(t)]
    return bool(distinct) and len(distinct) == 1 and len(records) > 1


def order_issues(records: list) -> list:
    """汇总「排序」字段的数据质量问题（重复值、缺失值），用于 stderr 提示。"""
    problems = []
    for code in ROUTE_CHAIN:
        group = [r for r in records if r["code"] == code]
        if not group:
            continue
        missing = [r["spot"] or "（未命名景点）" for r in group if r["order"] is None]
        seen, dup = {}, []
        for r in group:
            if r["order"] is None:
                continue
            if r["order"] in seen:
                dup.append(f"{r['order']:g}：{seen[r['order']]} / {r['spot']}")
            else:
                seen[r["order"]] = r["spot"]
        if missing:
            problems.append(f"{code} 缺失排序值：{'、'.join(missing)}")
        if dup:
            problems.append(f"{code} 排序值重复：{'；'.join(dup)}")
    return problems


def fmt_hours(total: float) -> str:
    if total <= 0:
        return "0h"
    if abs(total - round(total)) < 1e-9:
        return f"{int(round(total))}h"
    return f"{total:g}h"


def parse_codes(args: list) -> list:
    """解析位置参数为代号列表，支持 G1 / g1 / 龟蛇主线 / 'G1,G2' 等写法。"""
    codes = []
    for raw in args:
        for part in re.split(r"[,，\s]+", raw):
            token = part.strip()
            if not token:
                continue
            upper = token.upper()
            if upper in ROUTE_NAMES:
                codes.append(upper)
            elif token in NAME_TO_CODE:
                codes.append(NAME_TO_CODE[token])
            else:
                raise SystemExit(
                    f"无法识别的线路「{token}」，允许 G1-G9 或线路名"
                    f"（如 龟蛇主线、内东湖主线）"
                )
    return sort_codes(codes)


def sort_codes(codes: list) -> list:
    """按规范衔接链去重排序，保证输出顺序与用户传入顺序无关。"""
    seen = set()
    ordered = []
    for code in ROUTE_CHAIN:
        if code in codes and code not in seen:
            ordered.append(code)
            seen.add(code)
    return ordered


def codes_for_days(days: int) -> list:
    """N 日游推导：<=6 日取前 N 条主线，超出按 G9、G8、G7 顺序补支线。"""
    if days < 1:
        raise SystemExit("--days 需 >= 1")
    if days > len(ROUTE_CHAIN):
        print(
            f"提示：最多支持 {len(ROUTE_CHAIN)} 日，已按全部线路输出",
            file=sys.stderr,
        )
        days = len(ROUTE_CHAIN)
    if days <= len(MAIN_LINES):
        return sort_codes(list(MAIN_LINES[:days]))
    # 补足支线后必须按衔接链重排，否则 G9/G8/G7 会全部堆在末尾
    return sort_codes(list(MAIN_LINES) + list(BRANCH_FILL[: days - len(MAIN_LINES)]))


def find_by_spot(records: list, keyword: str) -> list:
    """按景点名模糊反查其所属线路代号。"""
    hits = [r for r in records if keyword in r["spot"]]
    if not hits:
        raise SystemExit(f"未找到名称包含「{keyword}」的景点")
    return sort_codes({r["code"] for r in hits})


def split_terms(raw_values) -> list:
    """把可重复、逗号/顿号/空格分隔的参数展开为去重关键词（保持顺序）。"""
    terms = []
    for raw in raw_values or []:
        for part in re.split(r"[,，、\s]+", raw or ""):
            token = part.strip()
            if token and token not in terms:
                terms.append(token)
    return terms


def code_of_token(token: str):
    """把 G1/g1/线路名 解析为代号；不是代号时返回 None。"""
    token = (token or "").strip()
    upper = token.upper()
    if upper in ROUTE_NAMES:
        return upper
    return NAME_TO_CODE.get(token)


def spot_names(rows: list) -> list:
    """按出现顺序去重景点名，用于歧义提示与报错文案。"""
    names = []
    for r in rows:
        if r["spot"] not in names:
            names.append(r["spot"])
    return names


def locate_old_spots(result: list, old: str, scope: set) -> tuple:
    """在所选线路内定位被替换景点：精确名优先、子串兜底。

    返回 (命中的记录下标列表, 错误文案)；空列表 + 空错误表示找不到。
    """
    exact = [
        i for i, r in enumerate(result)
        if r["code"] in scope and r["spot"] == old
    ]
    if exact:
        return exact, ""
    loose = [
        i for i, r in enumerate(result)
        if r["code"] in scope and old and old in r["spot"]
    ]
    if not loose:
        return [], ""
    names = spot_names([result[i] for i in loose])
    if len(names) > 1:
        return [], f"--replace「{old}」匹配到多个景点：{'、'.join(names)}，请写完整景点名"
    return loose, ""


def locate_new_spot(all_records: list, new: str, prefer_codes: list) -> tuple:
    """在全量数据中定位替换目标：精确名优先、子串兜底，歧义时报错。

    返回 (记录, 错误文案)；prefer_codes 决定同名景点出现在多条线路时取哪一条。
    """
    pool = [r for r in all_records if r["spot"] == new]
    if not pool:
        pool = [r for r in all_records if new and new in r["spot"]]
        names = spot_names(pool)
        if len(names) > 1:
            return None, (
                f"--replace 目标「{new}」匹配到多个景点：{'、'.join(names)}，请写完整景点名"
            )
    if not pool:
        return None, f"--replace 目标「{new}」不在线路数据中"
    for code in prefer_codes:
        for r in pool:
            if r["code"] == code:
                return r, ""
    return pool[0], ""


def apply_replacements(records: list, all_records: list, specs, target_codes=None) -> tuple:
    """在所选线路内用数据集中已存在的景点替换旧景点，保持位置与所属代号。

    - 只在 target_codes 的线路内替换：卡片只渲染这些线路，改到别处等于没改；
    - 被替换景点按「线路代号 + 精确景点名」定位，精确名找不到才用子串兜底，
      子串命中多个不同景点时按歧义报错，避免「黄鹤楼」这类出现在景点名与点评
      多处时被悄悄改错；
    - 同一景点在多条线路重复出现时全部替换，不再命中第一处就停；
    - 找不到被替换景点或替换目标时直接报错退出，不再提示成功。
    """
    messages, problems = [], []
    if not specs:
        return records, messages
    scope = set(target_codes) if target_codes else {r["code"] for r in records}
    ordered_scope = list(target_codes) if target_codes else sort_codes(scope)
    result = list(records)
    for spec in specs:
        if "=" not in (spec or ""):
            problems.append(f"--replace「{spec}」格式无效，应为「旧=新」")
            continue
        old, new = (s.strip() for s in spec.split("=", 1))
        if not old or not new:
            problems.append(f"--replace「{spec}」格式无效，应为「旧=新」")
            continue
        if old == new:
            messages.append(f"--replace「{old}={new}」新旧景点相同，已跳过")
            continue
        indexes, problem = locate_old_spots(result, old, scope)
        if problem:
            problems.append(problem)
            continue
        if not indexes:
            problems.append(
                f"--replace 未在所选线路（{'、'.join(ordered_scope)}）中找到景点「{old}」"
            )
            continue
        # 同名景点在多条线路都有时，优先取与被替换景点同线路的那条，其余按本次行程顺序
        hit_code = result[indexes[0]]["code"]
        prefer = [hit_code] + [c for c in ordered_scope if c != hit_code]
        new_rec, problem = locate_new_spot(all_records, new, prefer)
        if problem:
            problems.append(problem)
            continue
        # 子串兜底命中时如实回显实际被替换的景点名，避免提示与页面不符
        hit_names = spot_names([result[i] for i in indexes])
        if hit_names == [old]:
            label = old
        else:
            label = f"{old}（实际匹配：{'、'.join(hit_names)}）"
        touched = []
        for i in indexes:
            r = result[i]
            moved = dict(new_rec)
            moved["code"] = r["code"]
            moved["order"] = r["order"]
            moved["idx"] = r["idx"]
            result[i] = moved
            if r["code"] not in touched:
                touched.append(r["code"])
        messages.append(
            f"已将「{label}」替换为「{new_rec['spot']}」"
            f"（{'、'.join(touched)} 共 {len(indexes)} 处）"
        )
    if problems:
        raise SystemExit(
            "--replace 未能生效，未生成页面：\n"
            + "\n".join(f"  - {p}" for p in problems)
        )
    return result, messages


def apply_excludes(codes: list, records: list, terms: list) -> tuple:
    """按线路代号移除线路、按景点名子串剔除记录。"""
    messages = []
    if not terms:
        return codes, records, messages
    drop_codes, name_terms = set(), []
    for term in terms:
        code = code_of_token(term)
        if code:
            drop_codes.add(code)
        else:
            name_terms.append(term)
    new_codes = [c for c in codes if c not in drop_codes]
    for c in sorted(drop_codes):
        if c in codes:
            messages.append(f"已排除线路 {c} {ROUTE_NAMES[c]}")
    new_records = records
    if name_terms:
        kept = [r for r in records if not any(t in r["spot"] for t in name_terms)]
        removed = len(records) - len(kept)
        if removed:
            messages.append(f"已排除 {removed} 个景点（关键词：{'、'.join(name_terms)}）")
        new_records = kept
    return new_codes, new_records, messages


def filter_records(records: list, areas: list, themes: list) -> tuple:
    """按片区子串、主题（类型/景点/点评子串）筛选记录。"""
    messages = []
    out = list(records)
    if areas:
        out = [r for r in out if any(a in r["area"] for a in areas)]
        messages.append(f"按片区筛选：{'、'.join(areas)}")
    if themes:
        out = [
            r for r in out
            if any(t in (r["spot"] + " " + r["kind"] + " " + r["review"]) for t in themes)
        ]
        messages.append(f"按主题筛选：{'、'.join(themes)}")
    return out, messages


def trim_by_hours(codes: list, records: list, budget: float) -> tuple:
    """按规范顺序累计各线时长，保留预算内的线路（至少保留 1 条）。"""
    messages = []
    if budget <= 0:
        messages.append(f"时长预算 {budget:g}h 非正，已忽略")
        return codes, messages
    kept, acc = [], 0.0
    for pos, code in enumerate(codes):
        group = [r for r in records if r["code"] == code]
        if not group:
            continue
        line_hours = sum(parse_hours(r["duration"]) for r in group)
        if kept and acc + line_hours > budget:
            messages.append(
                f"按约 {fmt_hours(budget)} 预算裁剪，保留 {len(kept)} 条线路，"
                f"略去 {'、'.join(codes[pos:])}"
            )
            break
        kept.append(code)
        acc += line_hours
    return (kept or codes[:1]), messages


# ---------------------------------------------------------------------------
# HTML 缩略卡渲染（--cards）：图片经缩放后以 base64 内联，离线可看
# ---------------------------------------------------------------------------
IMAGE_OVERRIDES = [
    ("AGBK3D8tNyRfGHCUQQK58dnYw37oHkJPKPg7_Oq1L928aG1dF8b_gc15CDA8FaItNZvK3RMEnSZusP-oHmeixOpEuctC7NDQ04iV_zcg7BUYPeq-iX-oD-RLc_uA0GHhp6cjSpPcu-UE8TQHZIi94A", "门店实景照（大众点评）", "ok"),
    ("v2-b525d00568199f921fd7a51d184069da", "历史展板照（知乎·汉口水塔/祁万顺史料）", "info"),
    ("add6facb5fdd0f4cfa4b391aa4b78582", "老街水淹历史照（通用怀旧配图）", "warn"),
    ("bc14527d130/260107/51d0e0515476f7391a8681b15c698252", "晴川里·知音秘境装饰柱实景", "ok"),
]
HOST_LABELS = [
    ("qcloud.dpfile.com", "大众点评实景", "ok"),
    ("zhimg.com", "知乎图（展板/史料）", "info"),
    ("bdstatic.com", "通用配图（历史/怀旧）", "warn"),
]


def image_label(url: str):
    """按 URL 片段/域名推断图片来源与可信度，供缩略卡标注。"""
    for frag, lab, rel in IMAGE_OVERRIDES:
        if frag in url:
            return lab, rel
    for host, lab, rel in HOST_LABELS:
        if host in url:
            return lab, rel
    return "接口图片", "muted"


IMAGE_TIMEOUT = 15
# 下载阶段放宽上限：原图再大也会被缩到 THUMB_SIZE，决定 HTML 体积的是缩放结果而非原图。
# 此前 2MB 的上限会误杀约 14% 的大图（实测 198 张中 28 张），故放宽到 10MB。
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
# 仅在无缩放工具（PIL/sips 均不可用）时内联原图的上限
MAX_INLINE_BYTES = 150 * 1024
IMAGE_WORKERS = 8

# 缩略图尺寸与质量：160px/q70 与 220px/q82 肉眼几乎无差，但 base64 体积约减一半
THUMB_SIZE = 160
THUMB_QUALITY = 70

# 缩略图磁盘缓存：命中即跳过下载与缩放，二次生成同一页面从数十秒降到秒级
CACHE_ENV = "WUHAN_GUIDE_CACHE"
CACHE_MAX_BYTES = 300 * 1024 * 1024
CACHE_PRUNE_AT = 5000          # 缓存条目超过该数量时尝试按体积清理


def cache_root() -> str:
    """缓存根目录：优先 WUHAN_GUIDE_CACHE，其次 XDG_CACHE_HOME，最后 ~/.cache。"""
    explicit = os.environ.get(CACHE_ENV)
    if explicit:
        return os.path.expanduser(explicit)
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "wuhan-guide")


def thumb_cache_dir() -> str:
    return os.path.join(cache_root(), "thumbs")


def thumb_cache_key(url: str) -> str:
    """缓存键随尺寸/质量/格式变化，改参数后旧图自动失效。"""
    raw = f"{url}|{THUMB_SIZE}|{THUMB_QUALITY}|jpeg|v1"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_path(key: str) -> str:
    return os.path.join(thumb_cache_dir(), key[:2], key + ".txt")


def cache_get(key: str):
    try:
        with open(_cache_path(key), "r", encoding="ascii") as f:
            data = f.read()
    except OSError:
        return None
    return data if data.startswith("data:image/") else None


def cache_put(key: str, data_uri: str) -> None:
    path = _cache_path(key)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="ascii") as f:
            f.write(data_uri)
        os.replace(tmp, path)
    except OSError as exc:  # 缓存失败不影响主流程
        print(f"缓存写入失败（{type(exc).__name__}: {exc}）：{path}", file=sys.stderr)


# 失败标记：源站 403/超时的 URL 每次都重试会白等十几秒，标记后 TTL 内直接跳过
CACHE_FAIL_MARK = "!fail"
CACHE_FAIL_TTL = 7 * 24 * 3600


def cache_mark_failed(key: str) -> None:
    cache_put(key, CACHE_FAIL_MARK)


def cache_failed_recently(key: str) -> bool:
    path = _cache_path(key)
    try:
        if os.path.getmtime(path) + CACHE_FAIL_TTL < time.time():
            return False
        with open(path, "r", encoding="ascii") as f:
            return f.read() == CACHE_FAIL_MARK
    except OSError:
        return False


def prune_cache(max_bytes: int = CACHE_MAX_BYTES) -> None:
    """缓存超过上限时按访问时间删旧，避免无限膨胀；扫描失败直接放弃。"""
    root = thumb_cache_dir()
    try:
        files = []
        total = 0
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                if not name.endswith(".txt"):
                    continue
                full = os.path.join(dirpath, name)
                try:
                    stat = os.stat(full)
                except OSError:
                    continue
                files.append((stat.st_atime, stat.st_size, full))
                total += stat.st_size
        if total <= max_bytes:
            return
        files.sort()
        for _atime, size, full in files:
            if total <= max_bytes * 0.8:
                break
            try:
                os.remove(full)
                total -= size
            except OSError:
                continue
    except OSError:
        return


def _download(url: str, path: str) -> bool:
    """下载图片到 path，成功返回 True。

    带超时与体积上限，避免网络挂起卡死整个脚本或把超大文件塞进 HTML；
    失败时向 stderr 输出具体原因，便于排查。
    """
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=IMAGE_TIMEOUT) as resp:
            data = resp.read(MAX_DOWNLOAD_BYTES + 1)
    except Exception as e:
        print(f"图片下载失败（{type(e).__name__}: {e}）：{url[:60]}…", file=sys.stderr)
        return False
    if len(data) > MAX_DOWNLOAD_BYTES:
        print(
            f"图片超过 {MAX_DOWNLOAD_BYTES // 1024 // 1024}MB，跳过：{url[:60]}…",
            file=sys.stderr,
        )
        return False
    with open(path, "wb") as f:
        f.write(data)
    return True


def _sniff_mime(path: str) -> str:
    """按文件头判断真实图片类型。

    data URI 的 MIME 与实际内容不符时（如 PNG 内容标成 image/jpeg），
    部分浏览器会直接拒渲染，表现为图片空白。
    """
    with open(path, "rb") as f:
        head = f.read(16)
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def make_thumb(url: str, tmpdir: str, tag: str = "0"):
    """下载图片并缩放到 THUMB_SIZE，返回 data URI；失败返回 None。

    缩放优先 PIL，其次 macOS sips；两者都不可用时，仅当原图小于
    MAX_INLINE_BYTES 才内联原图，避免无缩放工具时产出超大 HTML。
    `tmpdir` 由调用方统一创建与回收；并发调用时必须传入不同的 `tag`，
    否则多个任务会争用同一个临时文件名。
    """
    raw = os.path.join(tmpdir, f"raw_{tag}.bin")
    if not _download(url, raw):
        return None

    try:
        from PIL import Image

        im = Image.open(raw)
        im.thumbnail((THUMB_SIZE, THUMB_SIZE))
        out = os.path.join(tmpdir, f"t_{tag}.jpg")
        im.convert("RGB").save(out, "JPEG", quality=THUMB_QUALITY)
        with open(out, "rb") as f:
            return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()
    except ImportError:
        pass
    except Exception as e:
        print(f"PIL 缩放失败（{type(e).__name__}: {e}）：{url[:60]}…", file=sys.stderr)

    out = os.path.join(tmpdir, f"t_{tag}.jpg")
    if (
        shutil.which("sips")
        and subprocess.run(
            ["sips", "-Z", str(THUMB_SIZE), "-s", "format", "jpeg",
             "-s", "formatOptions", str(THUMB_QUALITY), raw, "--out", out],
            capture_output=True,
        ).returncode == 0
        and os.path.exists(out)
    ):
        with open(out, "rb") as f:
            return "data:image/jpeg;base64," + base64.b64encode(f.read()).decode()

    size = os.path.getsize(raw)
    if size > MAX_INLINE_BYTES:
        print(
            f"无可用缩放工具（PIL/sips）且原图 {size // 1024}KB 超过 "
            f"{MAX_INLINE_BYTES // 1024}KB，跳过内联：{url[:60]}…",
            file=sys.stderr,
        )
        return None
    with open(raw, "rb") as f:
        return f"data:{_sniff_mime(raw)};base64," + base64.b64encode(f.read()).decode()


def build_thumbs(urls: list, tmpdir: str, workers: int = IMAGE_WORKERS,
                 no_cache: bool = False) -> dict:
    """并发下载并缩放，返回 {url: data_uri}；失败的 URL 不出现在结果中。

    先查磁盘缓存（键含 URL/尺寸/质量），命中则完全跳过下载与缩放：
    首次生成全量约 200 张图 40s 量级，二次运行可降到秒级。
    """
    uniq = list(dict.fromkeys(urls))
    if not uniq:
        return {}
    thumbs = {}
    pending = []
    skipped_failed = 0
    for url in uniq:
        if not no_cache:
            key = thumb_cache_key(url)
            cached = cache_get(key)
            if cached:
                thumbs[url] = cached
                continue
            if cache_failed_recently(key):
                skipped_failed += 1
                continue
        pending.append(url)
    hits = len(thumbs)
    if pending:
        print(
            f"正在预取 {len(pending)} 张图片（并发 {min(workers, len(pending))}，"
            f"缓存命中 {hits}/{len(uniq)}，跳过已知失败 {skipped_failed}）…",
            file=sys.stderr,
        )
        written = 0
        with ThreadPoolExecutor(max_workers=min(workers, len(pending))) as pool:
            futures = {
                pool.submit(make_thumb, u, tmpdir, str(i)): u
                for i, u in enumerate(pending)
            }
            for fut in as_completed(futures):
                url = futures[fut]
                try:
                    data = fut.result()
                except Exception as e:
                    print(
                        f"图片处理异常（{type(e).__name__}: {e}）：{url[:60]}…",
                        file=sys.stderr,
                    )
                    continue
                key = thumb_cache_key(url)
                if data:
                    thumbs[url] = data
                    if not no_cache:
                        cache_put(key, data)
                        written += 1
                elif not no_cache:
                    cache_mark_failed(key)
                    written += 1
        if written >= CACHE_PRUNE_AT:
            prune_cache()
    print(
        f"图片预取完成：命中缓存 {hits}，新下载 {len(thumbs) - hits}，"
        f"失败/跳过 {len(uniq) - len(thumbs)}（其中已知失败 {skipped_failed}）",
        file=sys.stderr,
    )
    return thumbs


GUIDE_CARDS_CSS = """
/* 全部选择器作用域到抽屉挂载点 .gd-cards，避免与地图 body / :root / @media 规则冲突 */
.gd-cards{padding:12px 0 4px}
.gd-cards .gc-root{font-family:Inter,"PingFang SC","Microsoft YaHei",sans-serif;color:#19364c}
.gd-cards .gc-root *{box-sizing:border-box}
.gd-cards .gc-sub{font-size:11px;font-weight:600;color:#758b96;line-height:1.55}
/* 每个 G 组 = 一张独立卡片；组内景点是卡片里的紧凑行，不再各占一张卡 */
.gd-cards .gc-route{
  position:relative;margin:0 0 14px;padding:16px 18px 10px;border-radius:18px;
  background:linear-gradient(160deg,rgba(255,255,255,.97),rgba(243,249,251,.92));
  border:1px solid rgba(255,255,255,.98);
  box-shadow:0 12px 30px rgba(31,74,99,.14),inset 0 1px 0 rgba(255,255,255,.98);
}
.gd-cards .gc-route.gc-hidden{display:none}
.gd-cards .gc-day{
  margin:0 0 3px;font-size:15px;font-weight:800;color:#19364c;
  display:flex;align-items:center;gap:9px;
  /* 标题行右侧有「恢复默认 / 清空」两个按钮，窄屏时整行换行而不是挤爆标题 */
  flex-wrap:wrap;row-gap:4px;
}
.gd-cards .gc-day::before{
  content:"";width:4px;height:16px;border-radius:99px;flex:none;
  background-color:var(--gc-accent,#c9741c);
  background-image:linear-gradient(180deg,rgba(255,255,255,.35),rgba(0,0,0,.12));
}
.gd-cards .gc-day-code{
  flex:none;padding:2px 9px;border-radius:99px;
  font-size:10.5px;font-weight:800;letter-spacing:.08em;line-height:1.6;color:#fff;
  background-color:var(--gc-accent,#2b7fb8);
  background-image:linear-gradient(140deg,rgba(255,255,255,.24),rgba(0,0,0,.14));
  box-shadow:0 2px 6px rgba(31,74,99,.24);
}
.gd-cards .gc-day-name{font-size:15px;font-weight:800;color:#19364c}
/* 组卡片右上角「恢复默认」：丢弃本组在页面内的增删与排序，按原始行程重新排布 */
.gd-cards .gc-reset{
  margin-left:auto;flex:none;padding:2px 10px;border-radius:99px;
  border:1px solid rgba(43,127,184,.34);background:rgba(255,255,255,.92);color:#2b7fb8;
  font-family:inherit;font-size:10.5px;font-weight:800;letter-spacing:.06em;line-height:1.7;
  box-shadow:0 2px 8px rgba(31,74,99,.1);cursor:pointer;
  transition:background .22s,color .22s,border-color .22s,opacity .22s;
}
.gd-cards .gc-reset:hover:not(:disabled){
  background:linear-gradient(140deg,rgba(85,182,232,.2),rgba(230,154,50,.14));
  border-color:rgba(43,127,184,.62);color:#1f6c9d;
}
.gd-cards .gc-reset:focus-visible{outline:2px solid #df8e2e;outline-offset:2px}
/* 本组没有页面内改动时禁用：点了也不会有变化 */
.gd-cards .gc-reset:disabled{opacity:.4;cursor:default;box-shadow:none}
.gd-cards .gc-reset.is-done{
  background:#2b7fb8;border-color:#2b7fb8;color:#fff;opacity:1;
}
/* 组卡片右上角「清空」：删掉本组全部景点卡片，橙金警示色与「×」一致 */
.gd-cards .gc-clear{
  margin-left:6px;flex:none;padding:2px 10px;border-radius:99px;
  border:1px solid rgba(201,116,28,.34);background:rgba(255,255,255,.92);color:#c9741c;
  font-family:inherit;font-size:10.5px;font-weight:800;letter-spacing:.06em;line-height:1.7;
  box-shadow:0 2px 8px rgba(31,74,99,.1);cursor:pointer;
  transition:background .22s,color .22s,border-color .22s,opacity .22s;
}
.gd-cards .gc-clear:hover:not(:disabled){background:#c9741c;border-color:#c9741c;color:#fff}
.gd-cards .gc-clear:focus-visible{outline:2px solid #df8e2e;outline-offset:2px}
/* 本组已经没有卡片时禁用 */
.gd-cards .gc-clear:disabled{opacity:.4;cursor:default;box-shadow:none}
/* 清空后组内提示：可用「+ 添加景点」补充或「恢复默认」回退 */
.gd-cards .gc-cleared{
  margin:10px 0 2px;padding:14px 12px;border-radius:11px;text-align:center;
  border:1px dashed rgba(201,116,28,.32);background:rgba(255,255,255,.6);
  font-size:11px;font-weight:600;color:#9aabb4;line-height:1.7;
}
/* 组卡片最下方一行「+ 添加景点」：把未在本组的景点加进来 */
.gd-cards .gc-add{
  margin:10px 0 2px;width:100%;padding:8px 10px;border-radius:11px;
  display:flex;align-items:center;justify-content:center;gap:5px;
  border:1px dashed rgba(43,127,184,.42);background:rgba(255,255,255,.72);color:#2b7fb8;
  font-family:inherit;font-size:11.5px;font-weight:800;letter-spacing:.04em;line-height:1.5;
  cursor:pointer;
  transition:background .22s,color .22s,border-color .22s;
}
.gd-cards .gc-add:hover{
  background:linear-gradient(140deg,rgba(85,182,232,.18),rgba(230,154,50,.12));
  border-color:rgba(43,127,184,.62);color:#1f6c9d;
}
.gd-cards .gc-add:focus-visible{outline:2px solid #df8e2e;outline-offset:2px}
.gd-cards .gc-grid{display:grid;grid-template-columns:1fr;gap:0;margin-top:6px}
.gd-cards .gc-card{
  padding:11px 2px;border-radius:0;
  display:grid;grid-template-columns:minmax(0,1fr) 300px 26px;
  grid-template-areas:"head thumbs act" "meta thumbs act" "review thumbs act";
  column-gap:18px;align-items:start;
  background:none;border:0;border-top:1px solid rgba(25,54,76,.09);
  box-shadow:none;transition:background .22s;
}
.gd-cards .gc-card:first-child{border-top:0}
.gd-cards .gc-card:hover{background:linear-gradient(90deg,rgba(85,182,232,.07),rgba(230,154,50,.05))}
.gd-cards .gc-card-h{grid-area:head;display:flex;align-items:center;gap:9px;margin-bottom:5px}
.gd-cards .gc-num{
  width:23px;height:23px;border-radius:7px;flex:none;
  display:inline-flex;align-items:center;justify-content:center;
  font-size:11px;font-weight:800;color:#fff;text-shadow:0 1px 1px rgba(20,45,60,.42);
  /* 编号底色跟随所在 G 组主题色，与地图编号牌保持一致 */
  background-color:var(--gc-accent,#e69a32);
  background-image:linear-gradient(140deg,rgba(255,255,255,.32),rgba(255,255,255,0) 56%,rgba(0,0,0,.12));
  box-shadow:0 2px 6px rgba(20,45,60,.3);
}
/* 每行左侧拖动把手：拖动切换组内顺序，支持触屏与方向键 */
.gd-cards .gc-drag{
  flex:none;width:16px;height:23px;padding:0;border:0;border-radius:5px;
  display:inline-flex;align-items:center;justify-content:center;
  background:none;color:#9aabb4;cursor:grab;opacity:.55;
  touch-action:none;transition:opacity .2s,color .2s,background .2s;
}
.gd-cards .gc-drag:hover,.gd-cards .gc-drag:focus-visible{opacity:1;color:#2b7fb8;background:rgba(85,182,232,.12)}
.gd-cards .gc-drag:focus-visible{outline:2px solid #df8e2e;outline-offset:1px}
.gd-cards .gc-drag svg{width:10px;height:16px;fill:currentColor;display:block;pointer-events:none}
.gd-cards .gc-card.is-dragging{
  background:linear-gradient(90deg,rgba(85,182,232,.14),rgba(230,154,50,.1));
  border-radius:10px;box-shadow:0 10px 22px rgba(31,74,99,.16);
}
.gd-cards .gc-card.is-dragging .gc-drag{cursor:grabbing;opacity:1;color:#2b7fb8}
.gd-cards .gc-card-h h3{margin:0;font-size:13.5px;font-weight:800;color:#19364c}
/* 每行最右侧的删除图标 */
.gd-cards .gc-del{
  grid-area:act;align-self:center;justify-self:end;flex:none;
  width:24px;height:24px;padding:0;border-radius:8px;
  display:inline-flex;align-items:center;justify-content:center;
  border:1px solid rgba(201,116,28,.28);background:rgba(255,255,255,.9);color:#c9741c;
  font-size:13px;font-weight:700;line-height:1;cursor:pointer;opacity:.5;
  transition:opacity .2s,background .2s,color .2s,border-color .2s;
}
.gd-cards .gc-card:hover .gc-del,.gd-cards .gc-del:focus-visible{opacity:1}
.gd-cards .gc-del:hover{background:#c9741c;border-color:#c9741c;color:#fff}
.gd-cards .gc-meta{grid-area:meta;font-size:10.5px;font-weight:600;color:#758b96;margin-bottom:4px;line-height:1.6}
.gd-cards .gc-review{grid-area:review;font-size:11.5px;line-height:1.7;color:#4d6b7b;margin:0}
.gd-cards .gc-thumbs{grid-area:thumbs;align-self:center;display:flex;flex-direction:row;flex-wrap:nowrap;gap:6px;margin-top:0;max-width:320px}
.gd-cards .gc-thumb{margin:0;flex:0 0 calc((100% - 12px) / 3);min-width:0}
.gd-cards .gc-thumb img{
  width:100%;height:82px;object-fit:cover;display:block;border-radius:7px;
  border:1px solid rgba(255,255,255,.9);box-shadow:0 2px 8px rgba(31,74,99,.12);
}
.gd-cards .gc-nopic{
  font-size:11px;color:#9aabb4;background:rgba(255,255,255,.6);
  border:1px dashed rgba(85,182,232,.4);border-radius:9px;
  padding:10px;text-align:center;margin-top:0;grid-column:2 / 4;grid-row:1 / -1;align-self:center;
}
.gd-cards .gc-foot{font-size:10.5px;line-height:1.7;color:#8aa0aa;margin:6px 0 0}
/* 「+ 添加景点」展开的候选面板：锚在组底部按钮上方，向上展开 */
.gd-cards .gc-picker{
  position:absolute;right:16px;bottom:56px;z-index:6;width:min(320px,88%);
  max-height:290px;display:flex;flex-direction:column;
  border-radius:16px;border:1px solid rgba(255,255,255,.96);
  background:rgba(255,255,255,.98);box-shadow:0 20px 46px rgba(20,52,72,.26);
}
.gd-cards .gc-picker[hidden]{display:none}
.gd-cards .gc-picker-h{
  display:flex;align-items:center;justify-content:space-between;
  padding:10px 12px 6px;font-size:11.5px;font-weight:800;color:#25455c;
}
.gd-cards .gc-picker-x{border:0;background:none;padding:0 2px;color:#8aa0aa;font-size:15px;line-height:1;cursor:pointer}
.gd-cards .gc-picker-x:hover{color:#c9741c}
.gd-cards .gc-picker-q{
  margin:0 12px 8px;padding:7px 10px;border-radius:9px;outline:none;
  font-family:inherit;font-size:11.5px;color:#19364c;
  border:1px solid rgba(85,182,232,.32);background:rgba(255,255,255,.96);
}
.gd-cards .gc-picker-q:focus{border-color:#55b6e8;box-shadow:0 0 0 3px rgba(85,182,232,.16)}
.gd-cards .gc-picker-list{overflow:auto;padding:0 8px 10px;display:flex;flex-direction:column;gap:2px}
.gd-cards .gc-picker-item{
  display:flex;align-items:center;gap:8px;padding:7px 6px;border:0;border-radius:9px;
  background:none;text-align:left;cursor:pointer;
  font-family:inherit;font-size:11.5px;font-weight:600;color:#25455c;
}
.gd-cards .gc-picker-item:hover{background:linear-gradient(90deg,rgba(85,182,232,.14),rgba(230,154,50,.1))}
.gd-cards .gc-picker-code{
  flex:none;padding:1px 6px;border-radius:99px;font-size:9.5px;font-weight:800;letter-spacing:.06em;
  color:#2b7fb8;background:rgba(85,182,232,.16);
}
.gd-cards .gc-picker-name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.gd-cards .gc-empty{margin:0;padding:12px 6px;font-size:11px;color:#9aabb4}
@media(max-width:650px){
 .gd-cards .gc-route{padding:13px 13px 6px;border-radius:15px}
 .gd-cards .gc-card{
   grid-template-columns:minmax(0,1fr) 26px;
   grid-template-areas:"head act" "meta act" "review act" "thumbs act";
   row-gap:6px;padding:10px 0;
 }
 .gd-cards .gc-thumbs,.gd-cards .gc-nopic{grid-column:1;grid-row:auto;max-width:100%;margin-top:6px;align-self:auto}
 .gd-cards .gc-picker{right:10px;bottom:52px;width:min(300px,94%)}
 .gd-cards .gc-reset,.gd-cards .gc-clear{padding:2px 8px;font-size:10px}
}
"""


def render_card_fragment(codes, records, heading, sort=True, show_images=True,
                         no_cache=False) -> tuple:
    """生成 (作用域化 CSS, 行程卡 HTML 片段)，交给 guide_common.render_page 注入单页。

    本函数不写任何文件、不打印预览提示；文字行程单由调用方另行调用 render() 输出。
    每条线路包一层 .gc-route[data-route]，供抽屉脚本按 G1–G9 选择过滤。
    """
    groups = {c: [r for r in records if r["code"] == c] for c in codes}
    if sort:
        groups = {c: sort_spots(g) for c, g in groups.items()}
    # 占位图判定基于全量记录（全局属性），与本次渲染哪些线路无关
    placeholder = images_are_placeholder(records)

    sections = []
    # 所有缩略图复用同一个临时目录，函数结束时由 with 自动回收
    with tempfile.TemporaryDirectory() as tmpdir:
        # 先并发预取本次渲染所需的全部图片，避免逐张串行下载
        need = []
        if show_images and not placeholder:
            for c in codes:
                for r in groups[c]:
                    for u in (r["img1"], r["img2"], r["img3"]):
                        if u and u not in need:
                            need.append(u)
        thumbs = build_thumbs(need, tmpdir, no_cache=no_cache) if need else {}

        for code in codes:
            group = groups[code]
            areas = []
            for r in group:
                if r["area"] and r["area"] not in areas:
                    areas.append(r["area"])
            line_hours = sum(parse_hours(r["duration"]) for r in group)
            cards = []
            for n, r in enumerate(group, start=1):
                urls = [u for u in (r["img1"], r["img2"], r["img3"]) if u]
                seen = set()
                urls = [u for u in urls if not (u in seen or seen.add(u))]
                if not show_images:
                    imgs = '<div class="gc-nopic">本页为轻量模式，未载入配图</div>'
                elif placeholder:
                    imgs = '<div class="gc-nopic">图片待后台补齐（当前为占位图）</div>'
                elif urls:
                    parts = []
                    for u in urls:
                        lab, rel = image_label(u)
                        data = thumbs.get(u)
                        # 合并页是离线单文件：内联失败不再回退外链，避免产生 http(s) 资源请求
                        if not data:
                            continue
                        alt = html.escape(r["spot"])
                        parts.append(
                            '<figure class="gc-thumb"><img src="' + data + '" alt="' + alt +
                            '" loading="lazy" onerror="this.style.display=\'none\'"' +
                            ' title="' + html.escape(lab) + '"></figure>'
                        )
                    imgs = ('<div class="gc-thumbs">' + "".join(parts) + '</div>'
                            if parts else '<div class="gc-nopic">配图暂不可用（离线页面已省略外链）</div>')
                else:
                    imgs = '<div class="gc-nopic">暂无配图（接口未返回图片）</div>'
                # 后台表字段可能含 < > & 等字符，拼进 HTML 前一律转义
                meta = " ｜ ".join(
                    html.escape(x)
                    for x in [
                        ("类型：" + r["kind"]) if r["kind"] else "",
                        ("停留：" + r["duration"]) if r["duration"] else "",
                        ("推荐：" + r["stars"]) if r["stars"] else "",
                        ("片区：" + r["area"]) if r["area"] else "",
                    ]
                    if x
                )
                review = ('<p class="gc-review">' + html.escape(r["review"]) + '</p>') if r["review"] else ""
                drag = ('<button class="gc-drag" type="button" title="拖动排序（↑↓ 也可调整）" '
                        'aria-label="拖动排序：' + html.escape(r["spot"]) + '">'
                        '<svg viewBox="0 0 10 16" aria-hidden="true">'
                        '<circle cx="3" cy="3" r="1.2"/><circle cx="7" cy="3" r="1.2"/>'
                        '<circle cx="3" cy="8" r="1.2"/><circle cx="7" cy="8" r="1.2"/>'
                        '<circle cx="3" cy="13" r="1.2"/><circle cx="7" cy="13" r="1.2"/>'
                        '</svg></button>')
                cards.append(
                    '<article class="gc-card"><div class="gc-card-h">' + drag +
                    '<span class="gc-num">' + str(n) +
                    '</span><h3>' + html.escape(r["spot"]) + '</h3></div><div class="gc-meta">' +
                    meta + '</div>' + review + imgs + '</article>'
                )
            sub = ('<h2 class="gc-day"><span class="gc-day-code">' + code + '</span>' +
                   '<span class="gc-day-name">' + html.escape(ROUTE_NAMES[code]) + '</span>' +
                   '</h2><div class="gc-sub">片区：' + html.escape("、".join(areas)) + ' ｜ 本线时长：' +
                   fmt_hours(line_hours) + ' ｜ ' + str(len(group)) + ' 个景点</div>')
            sections.append(
                '<section class="gc-route" data-route="' + code + '" style="--gc-accent:var(--g' +
                code.lstrip("G") + ')">' +
                sub + '<div class="gc-grid">' + "".join(cards) + '</div></section>'
            )

    aria = ((heading.strip() + " 行程卡片") if heading.strip() else "武汉行程卡片")
    foot = ('<p class="gc-foot">图片来自接口「图片1/2/3」字段，缩放后内联。相同 URL 已自动去重。'
            + ('<br>检测到全表图片为同一组占位图，卡片已隐藏图片，待后台按景点补齐真实配图后自动恢复。'
               if placeholder else '')
            + '</p>')
    fragment = ('<div class="gc-root" role="region" aria-label="' + html.escape(aria) + '">'
                + "".join(sections) + foot + '</div>')
    return GUIDE_CARDS_CSS, fragment





def render(
    codes: list, records: list, heading: str, sort: bool = True, show_images: bool = True
) -> None:
    groups = {c: [r for r in records if r["code"] == c] for c in codes}
    if sort:
        groups = {c: sort_spots(g) for c, g in groups.items()}
    total_hours = sum(
        parse_hours(r["duration"]) for c in codes for r in groups[c]
    )
    total_spots = sum(len(groups[c]) for c in codes)
    # 与 render_cards 保持一致：全表图片为同一组占位图时不输出图片
    placeholder = show_images and images_are_placeholder(records)

    segments = []
    if heading.strip():
        segments.append(heading.strip())
    segments.append("线路 " + "、".join(codes))
    segments.append(f"全程约 {fmt_hours(total_hours)}")
    segments.append(f"共 {total_spots} 个景点")
    print("=" * 60)
    print(" " + "｜".join(segments))
    print("=" * 60)
    if placeholder:
        print("\n注：接口图片当前为同一组占位图，已省略图片输出；待后台按景点补齐后自动恢复。")

    for idx, code in enumerate(codes, start=1):
        group = groups[code]
        if not group:
            print(f"\n── 第{idx}天 · {code} {ROUTE_NAMES[code]} ──")
            print("   （该线路暂无景点记录）")
            continue
        areas = []
        for r in group:
            if r["area"] and r["area"] not in areas:
                areas.append(r["area"])
        line_hours = sum(parse_hours(r["duration"]) for r in group)
        print(f"\n── 第{idx}天 · {code} {ROUTE_NAMES[code]} ──")
        print(f"   片区：{'、'.join(areas) or '—'}｜本线时长：{fmt_hours(line_hours)}｜{len(group)} 个景点")

        for n, r in enumerate(group, start=1):
            print(f"\n   {n}. {r['spot'] or '（未命名景点）'}")
            meta = []
            if r["kind"]:
                meta.append(f"类型：{r['kind']}")
            if r["duration"]:
                meta.append(f"停留：{r['duration']}")
            if r["stars"]:
                meta.append(f"推荐指数：{r['stars']}")
            if r["area"]:
                meta.append(f"片区：{r['area']}")
            if meta:
                print(f"      {' ｜ '.join(meta)}")
            if r["review"]:
                print(f"      点评：{r['review']}")
            if show_images and not placeholder:
                imgs = [r["img1"], r["img2"], r["img3"]]
                imgs = [u for u in imgs if u]
                # 跳过已知外链被拦截的图床（如 zhihu 图床固定 403），避免前端显示裂图
                imgs = [u for u in imgs if "picx.zhimg.com" not in u]
                if imgs:
                    print(
                        "      " + " ".join(f"![{r['spot']}]({u})" for u in imgs)
                    )

    missing = [
        (b, BRANCH_HOST[b]) for b in codes if b in BRANCH_HOST and BRANCH_HOST[b] not in codes
    ]
    if missing:
        tips = "；".join(
            f"{b} {ROUTE_NAMES[b]} 通常衔接在 {h} {ROUTE_NAMES[h]} 之后"
            for b, h in missing
        )
        print(f"\n提示：{tips}。如需连贯行程请一并传入。")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="武汉固定旅游线路查询（G1-G9）",
        add_help=True,
    )
    parser.add_argument(
        "codes",
        nargs="*",
        help="线路代号，可一次传多个，如 G1 G2 或 G1,G2 或 龟蛇主线",
    )
    parser.add_argument("--days", type=int, help="N 日游，自动推导线路组合（1-9）")
    parser.add_argument("--find", metavar="景点", help="按景点名反查所属线路")
    parser.add_argument("--all", action="store_true", help="输出全部 9 条线路")
    parser.add_argument(
        "--exclude",
        action="append",
        metavar="关键词",
        help="排除线路代号（G1-G9/线路名）或景点名子串；可重复或逗号、顿号分隔",
    )
    parser.add_argument(
        "--replace",
        action="append",
        metavar="旧=新",
        help="在所选线路内用数据中已存在的景点替换旧景点；旧景点按精确名匹配"
        "（子串命中多个景点会报错），同名景点在所选线路内全部替换；"
        "可重复，如 --replace 东湖=汉街",
    )
    parser.add_argument(
        "--half",
        action="store_true",
        help="半天行程（等价 --hours 4）",
    )
    parser.add_argument(
        "--hours",
        type=float,
        metavar="小时",
        help="按线路累计时长裁剪到给定小时预算（至少保留一条线路）",
    )
    parser.add_argument(
        "--area",
        action="append",
        metavar="片区",
        help="按起止片区子串筛选，如 汉口；可重复或逗号分隔",
    )
    parser.add_argument(
        "--theme",
        action="append",
        metavar="主题",
        help="按类型/景点/点评子串筛选，如 夜景、美食、博物馆；可重复",
    )
    parser.add_argument(
        "--preselect",
        action="append",
        metavar="代号",
        help="页面打开时默认选中的线路，沿用代号/线路名/逗号顿号分隔；缺省为本次行程线路",
    )
    parser.add_argument(
        "--no-sort",
        action="store_true",
        help="不按「排序」字段重排景点，保留接口返回的原始顺序",
    )
    parser.add_argument(
        "--no-image",
        action="store_true",
        help="不输出景点图片链接",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="不读写缩略图磁盘缓存（默认缓存在 ~/.cache/wuhan-guide/thumbs，"
        "可用 WUHAN_GUIDE_CACHE 改根目录）",
    )
    parser.add_argument(
        "--cards",
        action="store_true",
        help="兼容旧调用保留；合并后线路模式的单页始终生成，此开关不再影响输出",
    )
    parser.add_argument(
        "--out",
        metavar="路径",
        help="单页 HTML 输出路径（默认 ./wuhan-guide.html，与导览模式同名覆盖）；"
        "须为工作区内的绝对路径，写到 /tmp 等临时目录会被预览服务拒绝",
    )
    parser.add_argument(
        "--inline-image",
        action="store_true",
        help="把底图 base64 内联回单文件（默认外置为页面同目录的 wuhan-guide-map.jpg）",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()

    has_selection = bool(args.all or args.days is not None or args.find or args.codes)
    has_filter = bool(
        args.exclude or args.replace or args.area or args.theme
        or args.half or args.hours is not None
    )
    if not has_selection and not has_filter:
        raise SystemExit(
            "用法: query_route.py G1 [G2 ...] | --days 3 | --find 黄鹤楼 | --all | "
            "--exclude/--replace/--half/--hours/--area/--theme"
        )

    # 接口失败时 fetch_records() 抛 SystemExit：非零退出、不写也不覆盖页面，原始错误如实回显
    rows, total = fetch_records()
    records = normalize(rows)
    all_records = list(records)   # 供 --replace 在全量数据中查找替换目标

    if args.all:
        target_codes, heading = list(ROUTE_CHAIN), "武汉全线路 "
    elif args.days is not None:
        target_codes, heading = codes_for_days(args.days), f"武汉{args.days}日游 "
    elif args.find:
        keyword = args.find.strip()
        target_codes = find_by_spot(records, keyword)
        names = "、".join(f"{c} {ROUTE_NAMES[c]}" for c in target_codes)
        print(f"景点「{keyword}」所属线路：{names}\n")
        heading = f"{keyword} 所属线路 "
    elif args.codes:
        target_codes, heading = parse_codes(args.codes), ""
    elif args.half or args.hours is not None:
        # 无基础选择但给了时长预算：默认一日主线再按预算裁剪
        target_codes = codes_for_days(1)
        heading = "武汉半日游 " if args.half else "武汉精选行程 "
    else:
        # 仅有筛选类参数：默认全线路再筛选
        target_codes, heading = list(ROUTE_CHAIN), "武汉全线路 "

    notices = []

    # 0) 先把记录收缩到本次行程线路：页面/行程单只渲染 target_codes 内的景点，
    #    不收缩的话替换与排除会作用在看不见的记录上，提示与实际输出不一致
    scope = set(target_codes)
    records = [r for r in records if r["code"] in scope]

    # 1) 替换（在所选线路内用全量数据中已存在的景点替换旧景点）
    records, msgs = apply_replacements(
        records, all_records, args.replace, target_codes
    )
    notices += msgs

    # 2) 排除线路/景点
    exclude_terms = split_terms(args.exclude)
    target_codes, records, msgs = apply_excludes(
        target_codes, records, exclude_terms
    )
    notices += msgs

    # 3) 片区 / 主题筛选
    records, msgs = filter_records(
        records, split_terms(args.area), split_terms(args.theme)
    )
    notices += msgs

    # 4) 剔除筛选后已无景点的线路
    non_empty = [c for c in target_codes if any(r["code"] == c for r in records)]
    dropped = [c for c in target_codes if c not in non_empty]
    if dropped:
        notices.append("以下线路筛选后无景点已移除：" + "、".join(dropped))
    if not non_empty:
        raise SystemExit(
            "筛选/排除后没有剩余景点，请调整 --exclude/--area/--theme/--hours"
        )
    target_codes = non_empty

    # 5) 时长预算裁剪
    budget = 4.0 if args.half else None
    if args.hours is not None:
        budget = float(args.hours)
    if budget is not None:
        target_codes, msgs = trim_by_hours(target_codes, records, budget)
        notices += msgs

    # 6) 页面预选：--preselect 与最终 target_codes 求交集（缺省回退 target_codes）
    preselect_terms = split_terms(args.preselect)
    if preselect_terms:
        wanted, invalid = set(), []
        for term in preselect_terms:
            code = code_of_token(term)
            if code:
                wanted.add(code)
            else:
                invalid.append(term)
        if invalid:
            print(f"提示：忽略无法识别的 --preselect 代号：{'、'.join(invalid)}", file=sys.stderr)
        selected = [c for c in target_codes if c in wanted]
        if not selected:
            print("提示：--preselect 与本次行程无交集，回退为默认选中全部行程线路", file=sys.stderr)
            selected = list(target_codes)
    else:
        selected = list(target_codes)

    for msg in notices:
        print(f"提示：{msg}", file=sys.stderr)

    css, fragment = render_card_fragment(
        target_codes, records, heading,
        sort=not args.no_sort, show_images=not args.no_image,
        no_cache=args.no_cache,
    )

    # 文字行程单始终打到 stdout；单页在同一次调用中生成，禁止重复拉接口
    render(
        target_codes, records, heading,
        sort=not args.no_sort, show_images=not args.no_image,
    )
    out = Path(os.path.abspath(os.path.expanduser(
        args.out or os.path.join(os.getcwd(), gc.DEFAULT_NAME)
    )))
    # 地图景点：与行程排除项同步过滤，避免交付页面在地图热区/内联数据里残留被排除景点
    exclude_names = [t for t in exclude_terms if not code_of_token(t)]
    map_spots = gc.load_spots()
    if exclude_names:
        map_spots = [s for s in map_spots if not any(t in s["name"] for t in exclude_names)]
    try:
        path = gc.render_page(cards_css=css, cards_html=fragment, mode="route", out=out,
                              inline_image=args.inline_image, selected=selected, spots=map_spots)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"生成武汉导览单页失败：{exc}")
    deliverable = "单文件" if args.inline_image else f"页面 + 同目录 {gc.MAP_IMAGE.name}"
    print(f"\n已生成武汉导览单页（含行程卡片，{deliverable}）：{path}")
    print(gc.preview_hint(Path(path)), file=sys.stderr)
    sys.stdout.flush()
    print(f"\n---\n拉取 {len(rows)} 条 / total={total}", file=sys.stderr)
    if args.no_sort:
        print("已按接口返回顺序输出（--no-sort）", file=sys.stderr)
    else:
        problems = order_issues(records)
        if problems:
            print("排序字段异常，已按可用值递增并在异常处保持接口顺序：", file=sys.stderr)
            for item in problems:
                print(f"  - {item}", file=sys.stderr)
    if not args.no_image:
        for item in image_issues(records):
            print(f"图片字段提示：{item}", file=sys.stderr)


if __name__ == "__main__":
    main()
