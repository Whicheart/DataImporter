#!/usr/bin/env python3
"""对比根目录旧数据和 Raw 新数据，自动整理新混淆字段的映射。

直接运行：python tool/FieldMapUpdater.py

只处理混淆字段。旧数据看根目录 ExcelBinOutput 和 FieldMap.json，新数据看
Raw/ExcelBinOutput。结果写根目录的两个文件：
  FieldMap.new.json   新映射；自动确定的已填好，待确认的写 null，等你改
  mapping_report.md   已处理表和待你处理表

不连接数据库，不改根目录旧数据、旧 FieldMap 或 Raw。
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
IMPORTER = ROOT / "importer"
if str(IMPORTER) not in sys.path:
    sys.path.insert(0, str(IMPORTER))

from ExcelConfigDataImporter import SPECS  # noqa: E402

NEW_DIR = ROOT / "Raw"
OLD_MAP = ROOT / "FieldMap.json"
WORK_MAP = ROOT / "FieldMap.new.json"
REPORT = ROOT / "mapping_report.md"

# 这四种写法是 FieldMap 原有的约定；只把明文写进数据库。
PLACEHOLDER_MARKERS = {"aaaaTextMapHash", "aaaaType", "isAaaa"}
OBF_PATTERN = re.compile(r"^[A-Z]{5,}$")

AUTO_MIN_SCORE = 0.84
AUTO_MIN_MARGIN = 0.15
POSSIBLE_MIN_SCORE = 0.50  # 低于这个分数的候选不放进报告，避免拿巧合凑数

MODE_LABELS = {"plaintext": "明文", "drop": "舍弃", "placeholder": "占位", "unchanged": "不变"}
ACTION_LABELS = {
    "carry": "代号未变，沿用旧规则",
    "rename_to_existing_field": "沿用旧明文名",
    "drop": "沿用舍弃规则",
    "placeholder_by_existing_rule": "沿用占位规则",
    "unchanged_by_existing_rule": "沿用不变规则",
    "manual": "人工确认",
}


# ---------------------------------------------------------------------------
# 读取数据与列比较
# ---------------------------------------------------------------------------
def load_records(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig") as f:
        data = json.load(f)
    return data if isinstance(data, list) else [data]


def safe_value_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "list[" + ",".join(sorted({safe_value_type(item) for item in value})) + "]"
    if isinstance(value, dict):
        return "dict"
    return type(value).__name__


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def collect_tokens(records: list[dict], key_name: str | None = None) -> dict[str, dict]:
    """按记录收集一个 JSON 文件里的所有混淆字段。"""
    result: dict[str, dict] = {}

    def visit(node: Any, record_key: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                child_path = path + "." + key if path else key
                if isinstance(key, str) and OBF_PATTERN.fullmatch(key):
                    info = result.setdefault(
                        key,
                        {"count": 0, "shapes": Counter(), "values": Counter(), "by_record": {}, "samples": []},
                    )
                    info["count"] += 1
                    info["shapes"][safe_value_type(child)] += 1
                    text = canonical(child)
                    info["values"][text] += 1
                    info["by_record"].setdefault(record_key, []).append(text)
                    if len(info["samples"]) < 5:
                        shown = text if len(text) <= 150 else text[:149] + "…"
                        if shown not in info["samples"]:
                            info["samples"].append(shown)
                if isinstance(child, (dict, list)):
                    visit(child, record_key, child_path)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    visit(item, record_key, path + "[]")

    for index, record in enumerate(records):
        record_key = index if key_name is None else record.get(key_name, ("__row__", index))
        visit(record, record_key, "")
    return result


def collect_specific_key(records: list[dict], key_name: str | None, target_key: str) -> dict:
    """收集某个普通字段的值；只在查“旧混淆字段是不是变成了明文”时用。"""
    result = {"count": 0, "shapes": Counter(), "values": Counter(), "by_record": {}, "samples": []}

    def visit(node: Any, record_key: Any) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                if key == target_key:
                    result["count"] += 1
                    result["shapes"][safe_value_type(child)] += 1
                    text = canonical(child)
                    result["values"][text] += 1
                    result["by_record"].setdefault(record_key, []).append(text)
                    if len(result["samples"]) < 5:
                        shown = text if len(text) <= 150 else text[:149] + "…"
                        if shown not in result["samples"]:
                            result["samples"].append(shown)
                if isinstance(child, (dict, list)):
                    visit(child, record_key)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    visit(item, record_key)

    for index, record in enumerate(records):
        record_key = index if key_name is None else record.get(key_name, ("__row__", index))
        visit(record, record_key)
    return result


def plain_field_names(records: list[dict]) -> set[str]:
    names: set[str] = set()

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            for key, child in node.items():
                if not OBF_PATTERN.fullmatch(key):
                    names.add(key)
                visit(child)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    for record in records:
        visit(record)
    return names


def scalar_hashable(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool)) and value is not None


def choose_alignment_key(old_records: list[dict], new_records: list[dict], hint: str | None = None) -> str | None:
    """找一列能唯一标识同一条记录的普通主键（优先用入库清单里的 id_key）。"""
    if not old_records or not new_records:
        return None
    if hint and all(scalar_hashable(r.get(hint)) for r in old_records + new_records):
        old_values = [r[hint] for r in old_records]
        new_values = [r[hint] for r in new_records]
        if len(set(old_values)) == len(old_values) and len(set(new_values)) == len(new_values):
            return hint
    candidates = []
    common = set(old_records[0]) & set(new_records[0])
    for key in sorted(common):
        if OBF_PATTERN.fullmatch(key):
            continue
        if not all(scalar_hashable(r.get(key)) for r in old_records + new_records):
            continue
        old_values = [r.get(key) for r in old_records]
        new_values = [r.get(key) for r in new_records]
        if len(set(old_values)) != len(old_values) or len(set(new_values)) != len(new_values):
            continue
        candidates.append((len(set(old_values) & set(new_values)), {"id": 2, "avatarId": 1}.get(key, 0), key))
    if not candidates:
        return None
    return max(candidates)[2]


def counter_jaccard(left: Counter, right: Counter) -> float:
    keys = set(left) | set(right)
    if not keys:
        return 0.0
    union = sum((left | right).values())
    return sum((left & right).values()) / union if union else 0.0


def compare_columns(old_info: dict, new_info: dict, old_present: set, new_present: set) -> dict:
    both = old_present & new_present
    equal_both = sum(
        1 for key in both
        if tuple(old_info["by_record"].get(key, ())) == tuple(new_info["by_record"].get(key, ()))
    )
    presence_union = old_present | new_present
    presence_jaccard = len(both) / len(presence_union) if presence_union else 0.0
    equal_in_both = equal_both / len(both) if both else 0.0
    all_keys = old_present | new_present
    exact_with_absence = (equal_both + len(all_keys - old_present - new_present)) / len(all_keys) if all_keys else 0.0
    type_jaccard = counter_jaccard(Counter(old_info["shapes"]), Counter(new_info["shapes"]))
    shape_jaccard = counter_jaccard(Counter(old_info["shapes"]), Counter(new_info["shapes"]))
    count_similarity = min(old_info["count"], new_info["count"]) / max(old_info["count"], new_info["count"])
    multiset_jaccard = counter_jaccard(old_info["values"], new_info["values"])
    score = (
        0.12 * presence_jaccard
        + 0.38 * equal_in_both
        + 0.25 * multiset_jaccard
        + 0.10 * count_similarity
        + 0.10 * type_jaccard
        + 0.05 * shape_jaccard
    )
    return {
        "score": round(score, 6),
        "old_count": old_info["count"],
        "new_count": new_info["count"],
        "old_present_rows": len(old_present),
        "new_present_rows": len(new_present),
        "both_present_rows": len(both),
        "equal_rows_both_present": equal_both,
        "equal_in_both": round(equal_in_both, 6),
        "type_jaccard": round(type_jaccard, 6),
        "shape_jaccard": round(shape_jaccard, 6),
        "types_same": set(old_info["shapes"]) == set(new_info["shapes"]),
    }


def classify_mapping_value(token: str, value: str) -> dict[str, str]:
    if value == "":
        mode = "drop"
    elif value == token:
        mode = "unchanged"
    elif value in PLACEHOLDER_MARKERS:
        mode = "placeholder"
    else:
        mode = "plaintext"
    return {"map_value": value, "mode": mode}


def suggested_value(new_token: str, old_rule: dict[str, str]) -> str:
    # “不变”是保留新代号自己，不是把旧代号抄过来。
    return new_token if old_rule["mode"] == "unchanged" else old_rule["map_value"]


# ---------------------------------------------------------------------------
# 分析新旧数据
# ---------------------------------------------------------------------------
def analyze() -> dict:
    old_map = json.loads(OLD_MAP.read_text(encoding="utf-8-sig"))
    if not isinstance(old_map, dict) or not all(isinstance(v, str) for v in old_map.values()):
        raise SystemExit("根目录 FieldMap.json 不是 {代号: 字符串} 的映射表。")
    old_rules = {token: classify_mapping_value(token, value) for token, value in old_map.items()}

    tables: dict[str, dict] = {}
    for spec in SPECS:
        old_path = ROOT / spec.path
        new_path = NEW_DIR / spec.path
        old_records = load_records(old_path) if old_path.is_file() else []
        new_records = load_records(new_path) if new_path.is_file() else []
        if not old_records and not new_records:
            continue
        if old_records and new_records:
            key_name = choose_alignment_key(old_records, new_records, spec.id_key)
        else:
            key_name = None
        old_tokens = collect_tokens(old_records, key_name)
        new_tokens = collect_tokens(new_records, key_name)
        if old_records and new_records and key_name is not None:
            old_keys = {r.get(key_name, ("__row__", i)) for i, r in enumerate(old_records)}
            new_keys = {r.get(key_name, ("__row__", i)) for i, r in enumerate(new_records)}
            common_keys = old_keys & new_keys
        else:
            common_keys = set()
        tables[spec.coll] = {
            "spec": spec,
            "path": spec.path,
            "key": key_name,
            "old_records": old_records,
            "new_records": new_records,
            "old_tokens": old_tokens,
            "new_tokens": new_tokens,
            "common_keys": common_keys,
        }

    def merge_global(side: str) -> dict[str, dict]:
        merged: dict[str, dict] = {}
        for coll, table in tables.items():
            for token, info in table[side].items():
                dst = merged.setdefault(
                    token, {"count": 0, "shapes": Counter(), "values": Counter(), "samples": [], "tables": []}
                )
                dst["count"] += info["count"]
                dst["shapes"].update(info["shapes"])
                dst["values"].update(info["values"])
                if coll not in dst["tables"]:
                    dst["tables"].append(coll)
                for sample in info["samples"]:
                    if len(dst["samples"]) < 5 and sample not in dst["samples"]:
                        dst["samples"].append(sample)
        for info in merged.values():
            info["tables"].sort()
        return merged

    old_global = merge_global("old_tokens")
    new_global = merge_global("new_tokens")
    missing_in_old_map = sorted(set(old_global) - set(old_rules))
    if missing_in_old_map:
        raise SystemExit(f"旧版 FieldMap.json 没登记这些旧混淆字段：{missing_in_old_map}")

    # 给新版才出现的代号找旧候选；比较只在同一张表的共同记录中进行。
    unknown_new = sorted(set(new_global) - set(old_rules))
    new_summaries: dict[str, dict] = {}
    for token in unknown_new:
        table_names = new_global[token]["tables"]
        ranked: list[dict] = []
        for old_token in sorted(old_rules):
            common_tables = [
                coll for coll in table_names
                if old_token in tables[coll]["old_tokens"] and tables[coll]["key"] is not None
            ]
            if not common_tables:
                continue
            metrics_by_table = {}
            for coll in common_tables:
                table = tables[coll]
                key_name = table["key"]
                old_info = table["old_tokens"][old_token]
                new_info = table["new_tokens"][token]
                old_present = set(old_info["by_record"]) & table["common_keys"]
                new_present = set(new_info["by_record"]) & table["common_keys"]
                metrics_by_table[coll] = compare_columns(old_info, new_info, old_present, new_present)
            weight_total = sum(tables[coll]["new_tokens"][token]["count"] for coll in common_tables)
            if not weight_total:
                continue
            weighted = sum(
                metrics["score"] * tables[coll]["new_tokens"][token]["count"]
                for coll, metrics in metrics_by_table.items()
            ) / weight_total
            coverage = weight_total / new_global[token]["count"]
            old_tables = set(old_global[old_token]["tables"])
            new_tables = set(table_names)
            table_jaccard = len(old_tables & new_tables) / len(old_tables | new_tables)
            score = round(weighted * (0.8 + 0.2 * table_jaccard) * coverage, 6)
            rule = old_rules[old_token]
            ranked.append(
                {
                    "old_token": old_token,
                    "legacy_map_value": rule["map_value"],
                    "legacy_mode": rule["mode"],
                    "suggested_value": suggested_value(token, rule),
                    "score": score,
                    "equal_both": sum(m["equal_rows_both_present"] for m in metrics_by_table.values()),
                    "both_present": sum(m["both_present_rows"] for m in metrics_by_table.values()),
                    "type_consistent": all(
                        m["types_same"]
                        for m in metrics_by_table.values()
                    ),
                }
            )
        ranked.sort(key=lambda c: (-c["score"], c["old_token"]))
        # 同一个旧写法的多个等价来源合成一个目标，避免把占位/不变等拆成很多假候选。
        by_target: dict[str, dict] = {}
        targets: list[dict] = []
        for candidate in ranked:
            target = candidate["suggested_value"]
            if target not in by_target:
                grouped = dict(candidate)
                grouped["equivalent_old_tokens"] = [candidate["old_token"]]
                by_target[target] = grouped
                targets.append(grouped)
            else:
                by_target[target]["equivalent_old_tokens"].append(candidate["old_token"])
        targets.sort(key=lambda c: (-c["score"], c["old_token"]))
        new_summaries[token] = {
            "count": new_global[token]["count"],
            "distinct_count": len(new_global[token]["values"]),
            "tables": table_names,
            "shapes": dict(new_global[token]["shapes"]),
            "samples": new_global[token]["samples"][:5],
            "candidate_targets": targets,
        }

    # 新版新增了哪些明文字段；只用来提醒“旧混淆字段疑似变明文”，不改它们。
    added_plain: dict[str, dict[str, dict]] = {}
    for coll, table in tables.items():
        if not table["old_records"] or not table["new_records"] or table["key"] is None:
            continue
        added_names = sorted(plain_field_names(table["new_records"]) - plain_field_names(table["old_records"]))
        if added_names:
            added_plain[coll] = {
                name: collect_specific_key(table["new_records"], table["key"], name) for name in added_names
            }

    return {
        "old_map": old_map,
        "old_rules": old_rules,
        "tables": tables,
        "old_global": old_global,
        "new_global": new_global,
        "unknown_new": unknown_new,
        "new_summaries": new_summaries,
        "added_plain": added_plain,
        "old_file_count": sum(1 for t in tables.values() if t["old_records"]),
        "new_file_count": sum(1 for t in tables.values() if t["new_records"]),
    }


# ---------------------------------------------------------------------------
# 自动判断、合并人工已填的值
# ---------------------------------------------------------------------------
def auto_judgments(model: dict) -> dict[str, dict]:
    old_rules = model["old_rules"]
    old_global = model["old_global"]
    provisional: dict[str, dict] = {}
    new_tokens = sorted(model["new_global"])
    for token in new_tokens:
        if token in old_rules:
            old_shapes = set(old_global[token]["shapes"])
            new_shapes = set(model["new_global"][token]["shapes"])
            rule = old_rules[token]
            if old_shapes == new_shapes:
                provisional[token] = {
                    "status": "auto",
                    "record": {
                        "token": token,
                        "old_token": token,
                        "target": suggested_value(token, rule),
                        "mode": rule["mode"],
                        "action": "carry",
                        "confidence": "高",
                        "match": "—",
                        "equivalent_old_tokens": [token],
                    },
                }
            else:
                provisional[token] = {
                    "status": "pending",
                    "kind": "同名但类型变了",
                    "reason": (
                        f"代号和旧版一样，但旧版是{type_text(old_global[token]['shapes'])}，"
                        f"新版是{type_text(model['new_global'][token]['shapes'])}。请确认还能不能沿用旧规则。"
                    ),
                    "old_shapes": old_shapes,
                    "new_shapes": new_shapes,
                    "rule": rule,
                }
            continue

        summary = model["new_summaries"][token]
        candidates = summary["candidate_targets"]
        top = candidates[0] if candidates else None
        second = candidates[1] if len(candidates) > 1 else None
        top_score = top["score"] if top else 0.0
        margin = top_score - (second["score"] if second else 0.0)
        safe = (
            top is not None
            and top_score >= AUTO_MIN_SCORE
            and margin >= AUTO_MIN_MARGIN
            and top["type_consistent"]
        )
        if safe:
            action = {
                "plaintext": "rename_to_existing_field",
                "drop": "drop",
                "placeholder": "placeholder_by_existing_rule",
                "unchanged": "unchanged_by_existing_rule",
            }[top["legacy_mode"]]
            match = f"{top['equal_both']}/{top['both_present']}" if top["both_present"] else "—"
            provisional[token] = {
                "status": "auto",
                "record": {
                    "token": token,
                    "old_token": top["old_token"],
                    "target": top["suggested_value"],
                    "mode": top["legacy_mode"],
                    "action": action,
                    "confidence": "高",
                    "match": match,
                    "equivalent_old_tokens": top["equivalent_old_tokens"],
                },
            }
        else:
            if top is None or top_score < POSSIBLE_MIN_SCORE:
                kind = "新字段或改名不明"
                reason = "旧版找不到可靠的对得上的字段。请确认它是新字段，还是你已经知道它该叫什么、该怎么处理。"
            elif top_score >= AUTO_MIN_SCORE and margin < AUTO_MIN_MARGIN and top["type_consistent"]:
                kind = "多个旧字段难分"
                reason = (
                    f"前两个旧字段的得分太接近（{top['score']:.3f} 和 {second['score']:.3f}），"
                    "工具分不清该用哪个。请对照样本和候选选一个，或者填你认为对的写法。"
                )
            elif top_score >= AUTO_MIN_SCORE and not top["type_consistent"]:
                kind = "匹配来源类型不一致"
                reason = "有旧字段分数很高，但两边的数据类型或形态对不上，不能自动沿用。请确认它是不是同一个字段。"
            else:
                kind = "匹配把握不够"
                reason = (
                    f"最像的旧字段综合分只有 {top_score:.3f}，没到自动采用的把握。"
                    "请对照样本确认它是不是同一个字段；不是就按新字段处理。"
                )
            provisional[token] = {
                "status": "pending",
                "kind": kind,
                "reason": reason,
                "top": top,
                "second": second,
                "margin": margin,
            }
    return provisional


def merge_manual(model: dict, provisional: dict[str, dict], working_old: dict) -> tuple[dict[str, dict], dict[str, str]]:
    """合并上次文件里已经定下的值；null/缺值仍待确认。返回已确认项和待定项原因。"""
    handled: dict[str, dict] = {}
    unresolved: dict[str, str] = {}
    for token in sorted(model["new_global"]):
        info = provisional[token]
        existing = working_old.get(token, None)
        if info["status"] == "auto":
            auto_record = info["record"]
            if isinstance(existing, str) and existing != auto_record["target"]:
                manual_record = make_manual_record(model, token, existing)
                if not manual_record.get("old_token") and auto_record.get("old_token"):
                    manual_record["old_token"] = auto_record["old_token"]
                    manual_record["equivalent_old_tokens"] = auto_record.get("equivalent_old_tokens", [])
                    manual_record["match"] = auto_record.get("match", "—")
                handled[token] = manual_record
            else:
                handled[token] = auto_record
            continue
        if isinstance(existing, str):
            handled[token] = make_manual_record(model, token, existing)
        else:
            if token in working_old and working_old[token] is not None:
                unresolved[token] = "FieldMap.new.json 里这一项不是字符串，请改成映射值。"
            else:
                unresolved[token] = info["reason"]
    return handled, unresolved


def make_manual_record(model: dict, token: str, value: str) -> dict:
    if value == "":
        mode = "drop"
    elif value == token:
        mode = "unchanged"
    elif value in PLACEHOLDER_MARKERS:
        mode = "placeholder"
    else:
        mode = "plaintext"
    old_token = None
    match = "—"
    equivalent_old_tokens: list[str] = []
    if token in model["old_rules"]:
        old_token = token
    elif token in model["new_summaries"]:
        for candidate in model["new_summaries"][token]["candidate_targets"]:
            if candidate["suggested_value"] == value:
                old_token = candidate["old_token"]
                equivalent_old_tokens = candidate.get("equivalent_old_tokens", [old_token])
                match = f"{candidate['equal_both']}/{candidate['both_present']}" if candidate["both_present"] else "—"
                break
    return {
        "token": token,
        "old_token": old_token,
        "target": value,
        "mode": mode,
        "action": "manual",
        "confidence": "人工",
        "match": match,
        "equivalent_old_tokens": equivalent_old_tokens or ([old_token] if old_token else []),
    }


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------
def display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in text)


def markdown_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    """把表格排整齐；报告里只有表格，不放规则说明和长篇解释。"""
    def cell(text: Any) -> str:
        return str(text).replace("|", "\\|").replace("\n", " ")

    clean_rows = [[cell(value) for value in row] for row in rows]
    widths = [
        max([display_width(header), *(display_width(row[i]) for row in clean_rows)])
        for i, header in enumerate(headers)
    ]

    def format_row(values: list[str]) -> str:
        return "| " + " | ".join(value + " " * (width - display_width(value)) for value, width in zip(values, widths)) + " |"

    return [format_row(headers), "|" + "|".join("-" * width for width in widths) + "|", *[format_row(row) for row in clean_rows]]


TYPE_NAMES = {"int": "整数", "str": "字符串", "bool": "布尔值", "float": "小数", "null": "空值", "dict": "对象"}


def type_text(shapes: dict | set | list) -> str:
    items = shapes.items() if isinstance(shapes, dict) else [(item, None) for item in shapes]

    def one(name: str) -> str:
        if name in TYPE_NAMES:
            return TYPE_NAMES[name]
        if name.startswith("list[") and name.endswith("]"):
            inner = name[5:-1]
            return "列表（" + ("、".join(one(x) for x in inner.split(",") if x) or "空") + "）"
        return name

    parts = []
    for name, count in sorted(items, key=lambda pair: str(pair[0])):
        parts.append(one(str(name)) + (f"×{count}" if count is not None else ""))
    return "、".join(parts) or "无"


def samples_text(samples: list[str]) -> str:
    return "；".join(samples[:5]) if samples else "（无）"


def old_rule_text(value: str, old_token: str) -> str:
    if value == "":
        return "舍弃"
    if value == old_token:
        return "不变"
    if value in PLACEHOLDER_MARKERS:
        return f"{value}（占位）"
    return value


def possible_sources_text(candidates: list[dict]) -> str:
    good = [c for c in candidates if c["score"] >= POSSIBLE_MIN_SCORE]
    if not good:
        return "无可靠候选"
    lines = []
    for candidate in good[:3]:
        match = (
            f"，相同 {candidate['equal_both']}/{candidate['both_present']}"
            if candidate["both_present"] else ""
        )
        lines.append(
            f"{candidate['old_token']} → {old_rule_text(candidate['legacy_map_value'], candidate['old_token'])}"
            f"（分数 {candidate['score']:.3f}{match}）"
        )
    return "；".join(lines)


def pending_row_for_new(model: dict, token: str, info: dict, reason: str) -> list[str]:
    summary = model["new_summaries"].get(token)
    if summary is None:
        # 代号原本就在旧映射里，只是这次类型或形态变了。
        g = model["new_global"][token]
        old = model["old_global"][token]
        rule = info["rule"]
        candidates_text = (
            f"同代号旧字段 → {old_rule_text(rule['map_value'], token)}；"
            f"旧版{type_text(old['shapes'])}，新版{type_text(g['shapes'])}"
        )
        return [
            f"`{token}`", info["kind"], "、".join(g["tables"]), str(g["count"]),
            f"{type_text(g['shapes'])}；样本：{samples_text(g['samples'])}",
            candidates_text, info["reason"],
        ]
    count = summary["count"]
    distinct = summary["distinct_count"]
    sample_label = f"{distinct} 种值；样本：{samples_text(summary['samples'])}"
    return [
        f"`{token}`",
        info["kind"],
        "、".join(summary["tables"]),
        str(count),
        f"{type_text(summary['shapes'])}；{sample_label}",
        possible_sources_text(summary["candidate_targets"]),
        reason,
    ]


def anomaly_rows(model: dict, handled: dict[str, dict], unresolved: dict[str, str]) -> list[list[str]]:
    """旧混淆字段消失、疑似变成明文等，也放进同一张待办表。"""
    old_global = model["old_global"]
    new_global = model["new_global"]
    accounted = set(new_global) & set(old_global)  # 代号还在
    # 已经明确改名到某个新代号，或者作为较可信的待确认候选出现过。
    for record in handled.values():
        accounted.update(record.get("equivalent_old_tokens", []))
    for token, summary in model["new_summaries"].items():
        visible = [c for c in summary["candidate_targets"] if c["score"] >= POSSIBLE_MIN_SCORE][:3]
        for candidate in visible:
            accounted.update(candidate.get("equivalent_old_tokens", [candidate["old_token"]]))
    disappeared = sorted(set(old_global) - accounted)
    if not disappeared:
        return []

    rows: list[list[str]] = []
    for old_token in disappeared:
        old_info = old_global[old_token]
        rule = model["old_rules"][old_token]
        # 新版新增的明文字段里，找数值最像的；只做提醒，不把它算作映射结论。
        plain_matches = []
        for coll, name_map in model["added_plain"].items():
            table = model["tables"][coll]
            if old_token not in table["old_tokens"]:
                continue
            old_col = table["old_tokens"][old_token]
            old_present = set(old_col["by_record"]) & table["common_keys"]
            for plain_name, plain_info in name_map.items():
                new_present = set(plain_info["by_record"]) & table["common_keys"]
                metrics = compare_columns(old_col, plain_info, old_present, new_present)
                if metrics["score"] >= AUTO_MIN_SCORE and metrics["types_same"]:
                    plain_matches.append((metrics["score"], coll, plain_name, plain_info, metrics))
        if plain_matches:
            plain_matches.sort(key=lambda item: (-item[0], item[2]))
            score, coll, plain_name, plain_info, metrics = plain_matches[0]
            rows.append(
                [
                    f"`{old_token}`（旧）",
                    "疑似旧混淆变明文",
                    coll,
                    f"旧版 {old_info['count']} 条 / 新版明文字段 {plain_info['count']} 条",
                    f"{type_text(plain_info['shapes'])}；样本：{samples_text(plain_info['samples'])}",
                    f"新增明文字段 `{plain_name}` 与旧字段值高度一致（相同 {metrics['equal_rows_both_present']}/{metrics['both_present_rows']}，分数 {score:.3f}）",
                    "旧混淆代号没再出现，同时出现了数值这么像的明文字段，可能改成明文了。请确认；如果确实已经变明文，这条不用填映射。",
                ]
            )
        else:
            rows.append(
                [
                    f"`{old_token}`（旧）",
                    "旧字段消失",
                    "、".join(old_info["tables"]),
                    f"旧版 {old_info['count']} 条 / 新版 0 条",
                    f"{type_text(old_info['shapes'])}；样本：{samples_text(old_info['samples'])}",
                    f"旧版写法：{old_rule_text(rule['map_value'], old_token)}；新版找不到对应的新混淆代号，也没有发现很像的新增明文字段",
                    "旧混淆代号没再出现，不能确定是被删了还是改名成了别的形式。请确认这是正常的；如果确实删掉了，这条不用填映射。",
                ]
            )
    return rows


def build_report(model: dict, handled: dict[str, dict], unresolved: dict[str, str], provisional: dict[str, dict]) -> str:
    auto_rows: list[list[str]] = []
    ordered_tokens = sorted(
        handled,
        key=lambda token: (
            ["plaintext", "drop", "unchanged", "placeholder:aaaaType", "placeholder:aaaaTextMapHash", "placeholder:isAaaa"].index(
                handled[token]["mode"] if handled[token]["mode"] != "placeholder" else "placeholder:" + handled[token]["target"]
            ) if True else 0,
            list(model["old_map"]).index(handled[token]["old_token"]) if handled[token]["old_token"] in model["old_map"] else 10**9,
            token,
        ),
    )
    for token in ordered_tokens:
        record = handled[token]
        target = record["target"]
        shown = f"`{target}`" if target else "`（舍弃）`"
        auto_rows.append(
            [
                f"`{token}`",
                "、".join(model["new_global"][token]["tables"]),
                f"`{record['old_token']}`" if record["old_token"] else "—",
                shown,
                MODE_LABELS[record["mode"]],
                ACTION_LABELS[record["action"]],
                record["confidence"],
                record["match"],
            ]
        )
    pending_rows = []
    for token in sorted(unresolved, key=lambda t: (-model["new_global"][t]["count"], t)):
        pending_rows.append(pending_row_for_new(model, token, provisional[token], unresolved[token]))
    pending_rows.extend(anomaly_rows(model, handled, unresolved))

    lines = [
        "# 字段映射报告",
        "",
        "对应草案：`FieldMap.new.json`",
        "",
        f"## 已处理（{len(auto_rows)} 个）",
        "",
    ]
    lines += markdown_table(
        ["新代号", "所在集合", "旧版代号", "映射值", "类别", "怎么定的", "把握", "一致行/共同存在行"], auto_rows
    )
    lines += ["", f"## 待你处理（{len(pending_rows)} 项）", ""]
    if pending_rows:
        lines += markdown_table(
            ["待确认字段", "问题类型", "所在集合", "出现条数", "类型和样本", "可能来源", "为什么没定、要你定什么"], pending_rows
        )
    else:
        lines.append("（无）")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 写文件
# ---------------------------------------------------------------------------
def ordered_working_map(model: dict, handled: dict[str, dict], unresolved: dict[str, str]) -> dict[str, str | None]:
    order = ["plaintext", "drop", "unchanged", "placeholder:aaaaType", "placeholder:aaaaTextMapHash", "placeholder:isAaaa"]
    def sort_key(token: str) -> tuple:
        record = handled.get(token)
        if record is None:
            return (len(order), 10**9, token)
        group = record["mode"] if record["mode"] != "placeholder" else "placeholder:" + record["target"]
        old_token = record["old_token"]
        old_pos = list(model["old_map"]).index(old_token) if old_token in model["old_map"] else 10**9
        return (order.index(group), old_pos, token)
    result: dict[str, str | None] = {}
    for token in sorted(model["new_global"], key=sort_key):
        result[token] = handled[token]["target"] if token in handled else None
    return result


def main() -> int:
    if not (ROOT / "ExcelBinOutput").is_dir():
        raise SystemExit(f"找不到旧数据目录：{ROOT / 'ExcelBinOutput'}")
    if not (NEW_DIR / "ExcelBinOutput").is_dir():
        raise SystemExit(f"找不到新数据目录：{NEW_DIR / 'ExcelBinOutput'}")
    working_old: dict = {}
    if WORK_MAP.is_file():
        try:
            working_old = json.loads(WORK_MAP.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f"读取 {WORK_MAP.name} 失败，未覆盖它：{exc}")
        if not isinstance(working_old, dict):
            raise SystemExit(f"{WORK_MAP.name} 应该是 {{代号: 映射值}} 形式，未覆盖它。")

    model = analyze()
    provisional = auto_judgments(model)
    handled, unresolved = merge_manual(model, provisional, working_old)
    working = ordered_working_map(model, handled, unresolved)
    WORK_MAP.write_text(json.dumps(working, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    REPORT.write_text(build_report(model, handled, unresolved, provisional), encoding="utf-8")

    anomalies = len(anomaly_rows(model, handled, unresolved))
    print(f"旧数据：根目录 ExcelBinOutput（{model['old_file_count']} 个文件）+ FieldMap.json")
    print(f"新数据：Raw/ExcelBinOutput（{model['new_file_count']} 个文件）")
    print(f"已处理：{len(handled)} 个混淆字段；其中自动 {sum(1 for x in handled.values() if x['action'] != 'manual')} 个，人工确认 {sum(1 for x in handled.values() if x['action'] == 'manual')} 个")
    print(f"待你处理：{len(unresolved)} 个混淆字段" + (f"，另有 {anomalies} 条异常" if anomalies else ""))
    print(f"已写：{WORK_MAP.name}")
    print(f"已写：{REPORT.name}")
    if unresolved:
        print("请把 FieldMap.new.json 里值为 null 的项补成映射值，再运行一次。")
    else:
        print("新版混淆字段都已经有映射；报告里若还有异常，请按报告确认。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
