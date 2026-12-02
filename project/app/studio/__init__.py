"""Studio：把「诊断出的问题」变成「能上架的素材与文案」（spec §30 / 双域方案）。

对外只有两样东西：

- `app.studio.api` 的 `/api/studio/*` 路由（在 `app/main.py` 里挂载）；
- `app.studio.ports` 的三个函数，**这是分析域唯一允许 import 的 Studio 模块**。

分期：P0 建表与工单（现在）→ P1 生图 + 质检 → P2 文案 + 上架草稿 → P3 知识库。
"""

from __future__ import annotations

from app.studio import schema as schema
from app.studio import store as store
from app.studio import ports as ports
from app.studio.ports import READY, answer_with_evidence, creative_result, request_creative

__all__ = [
    "READY",
    "answer_with_evidence",
    "creative_result",
    "ports",
    "request_creative",
    "schema",
    "store",
]
