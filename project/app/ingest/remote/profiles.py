"""平台配置：一个平台 = 一份 YAML。

设计要点：

1. 配置里**不放密钥**，只声明「需要哪些密钥/变量」；值存在 `ingest_secret` 表里。
2. 配置是数据，不是代码：加一个平台 = 加一份 YAML，引擎不做 if/else。
3. 加载即校验：缺字段、未知翻页类型、未声明变量都在加载时失败，避免拉到一半才报错。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PROFILE_DIR = Path(__file__).resolve().with_name("profiles")

AUTH_TYPES = {"none", "header", "query", "bearer", "basic"}
PAGINATION_TYPES = {"none", "page", "offset", "cursor", "link"}


class ProfileError(ValueError):
    """配置写错了——错误信息要能指到具体字段。"""


@dataclass(frozen=True)
class SecretSpec:
    name: str
    label: str
    required: bool = True


@dataclass(frozen=True)
class VarSpec:
    name: str
    label: str
    required: bool = True
    example: str = ""


@dataclass(frozen=True)
class Endpoint:
    dataset: str
    path: str
    method: str = "GET"
    auth: dict[str, Any] = field(default_factory=lambda: {"type": "none"})
    params: dict[str, Any] = field(default_factory=dict)
    pagination: dict[str, Any] = field(default_factory=lambda: {"type": "none"})
    items_path: str = ""
    explode: dict[str, Any] | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    time_filter: dict[str, Any] | None = None


@dataclass(frozen=True)
class Profile:
    profile_id: str
    label: str
    base_url: str
    note: str = ""
    docs: str = ""
    vars: tuple[VarSpec, ...] = ()
    secrets: tuple[SecretSpec, ...] = ()
    endpoints: dict[str, Endpoint] = field(default_factory=dict)

    def dataset_names(self) -> list[str]:
        return sorted(self.endpoints)

    def secret_names(self) -> list[str]:
        return [item.name for item in self.secrets]

    def var_names(self) -> list[str]:
        return [item.name for item in self.vars]


def _require(mapping: dict[str, Any], key: str, where: str) -> Any:
    if key not in mapping or mapping[key] in (None, ""):
        raise ProfileError(f"{where} 缺少必填项：{key}")
    return mapping[key]


def parse_profile(raw: dict[str, Any], *, source: str = "<memory>") -> Profile:
    if not isinstance(raw, dict):
        raise ProfileError(f"{source} 不是一个对象")

    profile_id = str(_require(raw, "id", source))
    label = str(_require(raw, "label", source))
    base_url = str(_require(raw, "base_url", source)).rstrip("/")

    secrets = tuple(
        SecretSpec(
            name=str(_require(item, "name", f"{source}.secrets")),
            label=str(item.get("label") or item["name"]),
            required=bool(item.get("required", True)),
        )
        for item in (raw.get("secrets") or [])
    )
    profiles_vars = tuple(
        VarSpec(
            name=str(_require(item, "name", f"{source}.vars")),
            label=str(item.get("label") or item["name"]),
            required=bool(item.get("required", True)),
            example=str(item.get("example") or ""),
        )
        for item in (raw.get("vars") or [])
    )

    datasets = raw.get("datasets") or {}
    if not datasets:
        raise ProfileError(f"{source} 没有声明任何 datasets")

    endpoints: dict[str, Endpoint] = {}
    secret_names = {item.name for item in secrets}
    for dataset, spec in datasets.items():
        where = f"{source}.datasets.{dataset}"
        if not isinstance(spec, dict):
            raise ProfileError(f"{where} 不是一个对象")
        auth = dict(spec.get("auth") or {"type": "none"})
        auth_type = auth.get("type", "none")
        if auth_type not in AUTH_TYPES:
            raise ProfileError(f"{where}.auth.type 不支持：{auth_type}")
        if auth_type != "none":
            secret = auth.get("secret")
            if secret not in secret_names:
                raise ProfileError(f"{where}.auth.secret 引用了未声明的密钥：{secret}")

        pagination = dict(spec.get("pagination") or {"type": "none"})
        page_type = pagination.get("type", "none")
        if page_type not in PAGINATION_TYPES:
            raise ProfileError(f"{where}.pagination.type 不支持：{page_type}")

        fields = spec.get("fields") or {}
        if not fields:
            raise ProfileError(f"{where} 没有声明 fields")

        endpoints[dataset] = Endpoint(
            dataset=dataset,
            path=str(_require(spec, "path", where)),
            method=str(spec.get("method") or "GET").upper(),
            auth=auth,
            params=dict(spec.get("params") or {}),
            pagination=pagination,
            items_path=str(spec.get("items_path") or ""),
            explode=dict(spec["explode"]) if spec.get("explode") else None,
            fields=dict(fields),
            time_filter=dict(spec["time_filter"]) if spec.get("time_filter") else None,
        )

    return Profile(
        profile_id=profile_id,
        label=label,
        base_url=base_url,
        note=str(raw.get("note") or ""),
        docs=str(raw.get("docs") or ""),
        vars=profiles_vars,
        secrets=secrets,
        endpoints=endpoints,
    )


def load_profile(profile_id: str, *, directory: Path | None = None) -> Profile:
    directory = directory or PROFILE_DIR
    path = directory / f"{profile_id}.yaml"
    if not path.exists():
        raise ProfileError(f"没有这个平台配置：{profile_id}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:  # 配置语法错误要指到文件
        raise ProfileError(f"{path.name} 不是合法的 YAML：{exc}") from exc
    profile = parse_profile(raw, source=path.name)
    if profile.profile_id != profile_id:
        raise ProfileError(f"{path.name} 里的 id 是 {profile.profile_id}，与文件名不一致")
    return profile


def list_profiles(*, directory: Path | None = None) -> list[Profile]:
    directory = directory or PROFILE_DIR
    if not directory.exists():
        return []
    items: list[Profile] = []
    for path in sorted(directory.glob("*.yaml")):
        try:
            items.append(load_profile(path.stem, directory=directory))
        except ProfileError:
            continue
    return items


def load_all_strict(*, directory: Path | None = None) -> list[Profile]:
    """给测试/自检用：任何一份配置写错都要炸出来，而不是被跳过。"""
    directory = directory or PROFILE_DIR
    return [load_profile(path.stem, directory=directory) for path in sorted(directory.glob("*.yaml"))]


def render(template: str, variables: dict[str, str]) -> str:
    """把 ``{shop}`` 这类占位符换成真实值；缺变量时报清楚缺哪个。"""
    try:
        return template.format(**variables)
    except KeyError as exc:
        raise ProfileError(f"配置里用到了未提供的变量：{exc.args[0]}") from exc


def describe(profile: Profile, *, secret_state: dict[str, dict], var_values: dict[str, str]) -> dict[str, Any]:
    """给前端的描述：平台信息 + 变量/密钥的配置状态（密钥只回掩码）。"""
    missing_vars = [
        item.name for item in profile.vars if item.required and not (var_values.get(item.name) or "").strip()
    ]
    missing_secrets = [
        item.name for item in profile.secrets if item.required and not secret_state.get(item.name, {}).get("configured")
    ]
    return {
        "id": profile.profile_id,
        "label": profile.label,
        "base_url": profile.base_url,
        "note": profile.note,
        "docs": profile.docs,
        "datasets": profile.dataset_names(),
        "vars": [
            {
                "name": item.name,
                "label": item.label,
                "required": item.required,
                "example": item.example,
                "value": var_values.get(item.name, ""),
            }
            for item in profile.vars
        ],
        "secrets": [
            {"name": item.name, "label": item.label, "required": item.required, **(secret_state.get(item.name) or {})}
            for item in profile.secrets
        ],
        "ready": not missing_vars and not missing_secrets,
        "missing": missing_vars + missing_secrets,
    }
