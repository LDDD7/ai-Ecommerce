"""把「平台返回的 JSON」翻译成 canonical 行。

映射写法（YAML 里 ``fields`` 的值）：可以是一个点路径字符串，也可以是一个对象：

.. code-block:: yaml

    fields:
      order_id: id                          # 直接取值
      dt: {from: [created_at, processed_at], type: date}   # 依次尝试，取第一个非空
      pay_amount: {from: total, type: money}
      status: {const: paid}                 # 常量
      qty: {from: quantity, type: int, default: 1}
      channel_id: {from: source_name, default: 网店}

路径规则：默认相对「当前条目」；``parent.`` 前缀取外层对象（订单拆行时用），
``item.`` 是同义词；数字段按列表下标取值（``line_items.0.sku``）。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

CURRENT = ("item", "parent")


def walk(context: dict[str, Any], path: str) -> Any:
    """按点路径取值，取不到返回 None（不抛异常，映射缺字段是常态）。"""
    if not path:
        return None
    parts = path.split(".")
    root: Any
    if parts[0] in CURRENT:
        root = context.get(parts[0])
        parts = parts[1:]
    else:
        root = context.get("item", context)
    node = root
    for part in parts:
        if node is None:
            return None
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, list):
            try:
                node = node[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return node


def _to_date(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        # 平台常见毫秒/秒时间戳
        stamp = float(value)
        if stamp > 1e11:
            stamp /= 1000.0
        return datetime.fromtimestamp(stamp).date().isoformat()
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y/%m/%d", "%Y-%m-%d"):
        try:
            if fmt is None:
                return datetime.fromisoformat(text).date().isoformat()
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _to_money(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    text = str(value).replace("¥", "").replace(",", "").replace("￥", "").strip()
    if not text:
        return None
    try:
        return round(float(text), 2)
    except ValueError:
        return None


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def cast(value: Any, kind: str | None) -> Any:
    if kind in (None, "", "str", "text"):
        return None if value is None else str(value)
    if kind == "date":
        return _to_date(value)
    if kind in ("money", "float", "number"):
        return _to_money(value)
    if kind == "int":
        return _to_int(value)
    if kind == "bool":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "y", "是"}
    value_text = str(value)
    return value_text


def _format(context: dict[str, Any], template: str) -> str | None:
    """按 ``{path}`` 拼字符串；任何一个占位符取不到值，整体视为取不到。"""
    out: list[str] = []
    index = 0
    while index < len(template):
        start = template.find("{", index)
        if start == -1:
            out.append(template[index:])
            break
        out.append(template[index:start])
        end = template.find("}", start)
        if end == -1:
            out.append(template[start:])
            break
        path = template[start + 1 : end].strip()
        value = walk(context, path)
        if value in (None, "", [], {}):
            return None
        out.append(str(value))
        index = end + 1
    text = "".join(out).strip()
    return text or None


def apply_field(context: dict[str, Any], spec: Any) -> Any:
    """按一条字段声明取值：字符串=路径；对象=取第一个非空 + 类型转换 + 兜底。"""
    if isinstance(spec, dict) and "const" in spec:
        return cast(spec["const"], spec.get("type"))

    if isinstance(spec, dict) and spec.get("format"):
        # 复合主键：订单拆行后 order_id 必须唯一，否则同单多 SKU 会互相覆盖。
        for key in ("format", "fallback_format"):
            template = spec.get(key)
            if not template:
                continue
            text = _format(context, str(template))
            if text is not None:
                return cast(text, spec.get("type") or "str")
        return cast(spec.get("default"), spec.get("type") or "str") if spec.get("default") else None

    if isinstance(spec, str):
        sources = [spec]
        kind = None
        default = None
        scale = 1.0
    else:
        raw_sources = spec.get("from")
        if isinstance(raw_sources, str):
            sources = [raw_sources]
        else:
            sources = list(raw_sources or [])
        kind = spec.get("type")
        default = spec.get("default")
        scale = float(spec.get("scale", 1) or 1)

    value: Any = None
    for path in sources:
        candidate = walk(context, path)
        if candidate not in (None, "", [], {}):
            value = candidate
            break

    if value in (None, "", [], {}):
        return cast(default, kind) if default is not None else None

    if scale != 1.0:
        number = _to_money(value)
        return None if number is None else round(number * scale, 2)

    return cast(value, kind)


def map_item(context: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """按字段声明翻译一条记录；空值留空，交给 canonical 层校验。"""
    row: dict[str, Any] = {}
    for name, spec in fields.items():
        row[name] = apply_field(context, spec)
    return row


def expand(raw: dict[str, Any], explode: dict[str, Any] | None, fields: dict[str, Any]) -> list[dict[str, Any]]:
    """展开订单明细：一个订单 → N 行（每个 line item 一行），订单级字段用 parent. 取。"""
    if not explode:
        return [map_item({"item": raw, "parent": raw}, fields)]

    path = explode.get("path") or ""
    children = walk({"item": raw, "parent": raw}, path)
    if not isinstance(children, list) or not children:
        return []
    limit = int(explode.get("max_items") or 0)
    rows: list[dict[str, Any]] = []
    for child in children[: limit or None]:
        if isinstance(child, dict):
            rows.append(map_item({"item": child, "parent": raw}, fields))
    return rows
