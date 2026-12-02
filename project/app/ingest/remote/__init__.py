"""L2 通用 HTTP 采集（配置驱动）。

对外只暴露三件事：列平台、拉数据、存密钥。加平台 = 往 ``profiles/`` 放一份 YAML。
"""

from __future__ import annotations

from app.ingest.remote import profiles as _profiles
from app.ingest.remote import secrets as _secrets
from app.ingest.remote.client import FetchMeta, RemoteError, iter_items
from app.ingest.remote.profiles import (
    AUTH_TYPES,
    PAGINATION_TYPES,
    Endpoint,
    Profile,
    ProfileError,
    load_all_strict,
    load_profile,
    list_profiles,
)
from app.ingest.remote.service import MAX_ROWS, MissingSecret, prepare, pull, verify_secret

__all__ = [
    "AUTH_TYPES",
    "PAGINATION_TYPES",
    "Endpoint",
    "FetchMeta",
    "MAX_ROWS",
    "MissingSecret",
    "Profile",
    "ProfileError",
    "RemoteError",
    "iter_items",
    "load_all_strict",
    "load_profile",
    "list_profiles",
    "prepare",
    "pull",
    "verify_secret",
    "_secrets",
    "_profiles",
]
