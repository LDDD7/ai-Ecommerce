"""远程采集的编排：拉 → 翻译 → 校验 → 入库（或 dry-run）。"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from app.ingest import canonical, store
from app.ingest.remote import client as http_client
from app.ingest.remote import profiles, secrets as secret_store
from app.ingest.remote import transform

# 让路由层可以从 service 上拿到同一类异常（避免再去 import client）。
RemoteError = http_client.RemoteError

MAX_ROWS = 20_000


class MissingSecret(ValueError):
    """必需密钥/变量没配——错误要直接告诉人去填哪一项。"""


def _profile_or_error(profile_id: str) -> profiles.Profile:
    return profiles.load_profile(profile_id)


def prepare(profile: profiles.Profile, *, db_path: str, variables: dict[str, str]) -> dict[str, str]:
    """把变量与密钥合成一份，缺什么一次性报全。"""
    stored = secret_store.get_secrets(db_path, profile.profile_id)
    stored_vars = secret_store.get_vars(db_path, profile.profile_id)
    merged_vars = {item.name: (variables.get(item.name) or stored_vars.get(item.name) or "").strip() for item in profile.vars}
    missing = [item.label for item in profile.vars if item.required and not merged_vars.get(item.name)]
    missing += [
        item.label for item in profile.secrets if item.required and not (stored.get(item.name) or "").strip()
    ]
    if missing:
        raise MissingSecret(f"还没配置：{'、'.join(missing)}")
    return {**merged_vars, **stored}


def pull(
    db_path: str,
    profile_id: str,
    *,
    dataset: str = "orders",
    variables: dict[str, str] | None = None,
    since: str | None = None,
    until: str | None = None,
    dry_run: bool = False,
    max_pages: int = 20,
    page_size: int | None = None,
    root: Path | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    profile = _profile_or_error(profile_id)
    if dataset not in profile.endpoints:
        raise profiles.ProfileError(f"{profile.label} 还没有配置「{dataset}」这个数据集的采集")

    endpoint = profile.endpoints[dataset]
    values = prepare(profile, db_path=db_path, variables=variables or {})
    root = root or Path(db_path).resolve().parent

    started = time.perf_counter()
    raw_items: list[dict[str, Any]] = []
    meta = http_client.FetchMeta()
    owned = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=True)
    try:
        iterator = http_client.iter_items(
            http,
            profile,
            endpoint,
            variables=values,
            secrets=values,
            since=since,
            until=until,
            max_pages=max_pages,
            page_size=page_size,
        )
        for item, live_meta in iterator:
            meta = live_meta
            raw_items.append(item)
            if len(raw_items) >= MAX_ROWS:
                break
    finally:
        if owned:
            http.close()

    spec = canonical.DATASETS.get(dataset)
    if spec is None:
        raise profiles.ProfileError(f"内部错误：canonical 没有数据集 {dataset}")

    mapping = {field.name: field.name for field in spec.fields}
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    for raw in raw_items:
        for mapped in transform.expand(raw, endpoint.explode, endpoint.fields):
            row, row_errors = canonical.coerce(spec, mapping, mapped)
            if row_errors:
                if len(errors) < 50:
                    errors.append("；".join(row_errors))
                continue
            rows.append(row)

    deduped: dict[tuple, dict[str, Any]] = {}
    for row in rows:
        key = tuple(row.get(name) for name in _keys_for(dataset))
        deduped[key] = row
    rows = list(deduped.values())

    elapsed_ms = (time.perf_counter() - started) * 1000
    summary = {
        "profile": profile.profile_id,
        "profile_label": profile.label,
        "dataset": dataset,
        "since": since,
        "until": until,
        "fetched": len(raw_items),
        "rows": len(rows),
        "dropped": len(errors),
        "errors": errors[:5],
        "pages": meta.pages,
        "requests": meta.requests,
        "stopped": meta.stopped,
        "elapsed_ms": round(elapsed_ms, 1),
        "dry_run": dry_run,
        "sample": rows[:3],
    }
    if dry_run:
        return summary

    if not rows:
        summary["committed"] = False
        summary["reason"] = "没有可写入的行（检查日期范围与字段映射）"
        return summary

    digest = hashlib.sha256(json.dumps(rows[:200], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    result = store.commit(
        db_path,
        dataset,
        rows,
        filename=f"{profile.profile_id}:{dataset}:{date.today().isoformat()}",
        file_sha256=digest,
        report={"source": "remote", "profile": profile.profile_id, **summary},
        mapping=mapping,
        root=Path(root),
        confirm_changes=True,
    )
    summary["committed"] = True
    summary["run"] = result
    return summary


def _keys_for(dataset: str) -> tuple[str, ...]:
    spec = store._SPECS.get(dataset)  # noqa: SLF001 - 同一模块族，复用主键定义
    if spec is None:
        return ("sku_id",)
    return spec.keys


def verify_secret(profile_id: str, db_path: str) -> dict[str, Any]:
    """配置自检：返回每个必需项是否就绪（不发起请求）。"""
    profile = _profile_or_error(profile_id)
    status = secret_store.secret_status(db_path, profile_id, profile.secret_names())
    values = secret_store.get_vars(db_path, profile_id)
    return profiles.describe(profile, secret_state=status, var_values=values)


def configure(
    profile_id: str,
    db_path: str,
    *,
    variables: dict[str, str] | None = None,
    secrets: dict[str, str] | None = None,
) -> dict[str, Any]:
    """保存平台配置：变量存明文、密钥存本机；空字符串表示删除该项。"""
    profile = _profile_or_error(profile_id)
    allowed_vars = set(profile.var_names())
    allowed_secrets = set(profile.secret_names())

    for name, value in (variables or {}).items():
        if name not in allowed_vars:
            raise profiles.ProfileError(f"未知变量：{name}")
        secret_store.set_var(db_path, profile_id, name, value)
    for name, value in (secrets or {}).items():
        if name not in allowed_secrets:
            raise profiles.ProfileError(f"未知密钥：{name}")
        if value.strip():
            secret_store.set_secret(db_path, profile_id, name, value)
        else:
            secret_store.delete_secret(db_path, profile_id, name)
    return verify_secret(profile_id, db_path)


def list_described(db_path: str) -> list[dict[str, Any]]:
    return [verify_secret(item.profile_id, db_path) for item in profiles.list_profiles()]

