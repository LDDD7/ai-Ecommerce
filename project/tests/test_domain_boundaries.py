"""两域边界的守门测试（双域方案 §2）。

不是「风格建议」，是硬规则：

- 分析域（`app/` 下除 `studio/` 以外的一切）要调 Studio，**只能** `import app.studio.ports`；
  直接 import `app.studio.store` / `app.studio.api` 会让两域越缠越紧，最后拆不开。
- Studio 只能依赖 kernel（`core` / `data` / `metrics` / `ingest` / `vision`），
  不许 import `diagnose` / `orchestrator` / `actions` / `query` / `playbook` / `retrieval` /
  `creative` / `insights` / `eval` / `api`。

用 AST 扫（不是正则）：能区分 `import` 与 `from ... import`，也能拿到真实模块名。
`test_scan_is_not_vacuous` 保证「扫到东西了」——否则规则写错时会静默通过。
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"

# Studio 可以依赖的 kernel 包。
KERNEL = {"core", "data", "metrics", "ingest", "vision", "studio"}

# 分析域里「有状态/有业务」的包，Studio 一个都不能碰。
ANALYSIS_ONLY = {
    "diagnose",
    "orchestrator",
    "actions",
    "query",
    "playbook",
    "retrieval",
    "creative",
    "insights",
    "eval",
    "api",
}

# 组合根：只有它需要把 Studio 的路由挂到 FastAPI 上，破例允许 import app.studio.api。
COMPOSITION_ROOT = {"app.main"}

# 分析域访问 Studio 的唯一合法形式。
STUDIO_PORT = "app.studio.ports"


def _python_files() -> list[Path]:
    return sorted(p for p in APP.rglob("*.py") if "__pycache__" not in p.parts)


def _module_name(path: Path) -> str:
    rel = path.relative_to(APP.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(path: Path) -> list[tuple[str, list[str]]]:
    """返回 [(模块名, 该语句里 import 的名字列表)]，只处理绝对导入。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: list[tuple[str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            out.append((node.module, [a.name for a in node.names]))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                out.append((alias.name, []))
    return out


def _violations(path: Path) -> list[str]:
    return _scan_source(path.read_text(encoding="utf-8"), _module_name(path))


def _scan_source(source: str, module: str) -> list[str]:
    """核心规则，抽成纯函数，方便用假源码验证「规则真的会报警」。"""
    in_studio = module == "app.studio" or module.startswith("app.studio.")
    problems: list[str] = []

    tree = ast.parse(source, filename=module)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            pairs = [(node.module, [a.name for a in node.names])]
        elif isinstance(node, ast.Import):
            pairs = [(a.name, []) for a in node.names]
        else:
            continue

        for target, names in pairs:
            if not target.startswith("app."):
                continue
            root = target.split(".")[1]

            if in_studio:
                if root not in KERNEL:
                    problems.append(
                        f"{module}: Studio 不该 import {target}（只允许 kernel：{sorted(KERNEL)}）"
                    )
                continue

            if root != "studio" or module in COMPOSITION_ROOT:
                continue
            # 合法：from app.studio import ports  /  from app.studio.ports import xxx
            if target == "app.studio" and set(names) <= {"ports"}:
                continue
            if target == STUDIO_PORT or target.startswith(STUDIO_PORT + "."):
                continue
            problems.append(
                f"{module}: 分析域只能经 {STUDIO_PORT} 访问 Studio，却 import 了 {target}"
            )

    return problems


def test_analysis_side_only_uses_ports() -> None:
    problems: list[str] = []
    for path in _python_files():
        problems.extend(_violations(path))
    assert not problems, "跨域 import 违规：\n" + "\n".join(problems)


def test_studio_does_not_import_analysis_packages() -> None:
    """单独再断言一次 Studio→分析域方向，报错信息更直白。"""
    problems: list[str] = []
    for path in (APP / "studio").rglob("*.py"):
        module = _module_name(path)
        for target, _names in _imports(path):
            if not target.startswith("app."):
                continue
            root = target.split(".")[1]
            if root in ANALYSIS_ONLY:
                problems.append(f"{module}: Studio 不该 import 分析域的 {target}")
    assert not problems, "Studio 反向依赖：\n" + "\n".join(problems)


def test_scan_is_not_vacuous() -> None:
    files = _python_files()
    assert len(files) > 80, f"只扫到 {len(files)} 个文件，路径大概写错了"
    assert (APP / "studio" / "ports.py").exists()
    # 确认真的解析到了 app.* 导入，而不是 AST 解析失败后静默空转
    hits = sum(
        1
        for path in files
        for target, _ in _imports(path)
        if target.startswith("app.")
    )
    assert hits > 100, f"只解析到 {hits} 条 app.* 导入，扫描逻辑可疑"


def test_rule_engine_flags_known_bad_imports() -> None:
    """规则本身要能抓到违规——否则「全绿」可能只是规则写反了。"""
    bad_analysis = "from app.studio.store import get_brief\n"
    assert _scan_source(bad_analysis, "app.diagnose.foo")

    bad_deep = "from app.studio.api import router\n"
    assert _scan_source(bad_deep, "app.orchestrator.runner")

    bad_studio = "from app.diagnose.diagnosis import build_diagnosis\n"
    assert _scan_source(bad_studio, "app.studio.api")

    # 合法写法一个都不能误报
    assert not _scan_source("from app.studio import ports\n", "app.diagnose.foo")
    assert not _scan_source("from app.studio.ports import request_creative\n", "app.actions.plan")
    assert not _scan_source("from app.studio.api import router\n", "app.main")
    assert not _scan_source("from app.core.config import get_settings\n", "app.studio.ports")
    assert not _scan_source("from app.vision.schema import ISSUE_SPECS\n", "app.studio.api")
