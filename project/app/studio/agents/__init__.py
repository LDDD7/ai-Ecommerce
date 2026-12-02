"""Studio 的四个「脑细胞」：需求 → 规划 → 出图 → 质检。

它们都是纯函数（输入 dict/dataclass，输出 dict/dataclass），不碰数据库也不碰 HTTP，
这样测试可以直接调，不必起服务。
"""

from app.studio.agents.image import asset_dir, generate_image
from app.studio.agents.planner import FIX_RULES, Plan, plan_brief
from app.studio.agents.requirement import Requirement, classify_angle, parse_brief
from app.studio.agents.review import MAX_TEXT_COVERAGE, flags_of, review_asset

__all__ = [
    "FIX_RULES",
    "MAX_TEXT_COVERAGE",
    "Plan",
    "Requirement",
    "asset_dir",
    "classify_angle",
    "flags_of",
    "generate_image",
    "parse_brief",
    "plan_brief",
    "review_asset",
]
