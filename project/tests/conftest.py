"""pytest 公共夹具。

注意：本机 %TEMP% 子目录 ACL 异常（见 docs/tech-compat.md），所以测试产物一律放
工作区 `.tmp/` 下，并在运行时把 TMPDIR 指过去。
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TMP = ROOT / ".tmp"
TMP.mkdir(exist_ok=True)
os.environ.setdefault("TMPDIR", str(TMP))
os.environ.setdefault("TEMP", str(TMP))
os.environ.setdefault("TMP", str(TMP))

# 测试绝不打真模型：显式覆盖 .env 里的真 key，否则用例会依赖网络、额度和模型性情。
# 需要真链路的联调放在 tools/ 或 .tmp/ 的脚本里跑，不进 pytest。
os.environ["LLM_MODE"] = "mock"

# 测试默认关掉登录校验：其它 600+ 用例都是「已登录」前提下写的，
# 如果这里不短路，每个请求都会 401。登录/权限本身由 tests/test_auth.py 显式开启后测。
os.environ["AUTH_MODE"] = "off"

# 每个 pytest 进程用独立的库：并行跑测试（比如多 agent 同时跑）时不会互相改到对方的
# action_log / store_state，避免「单跑绿、并行红」的假失败。
TEST_DB = TMP / "pytest" / f"store_test_{os.getpid()}.db"


@pytest.fixture(scope="session")
def db_path() -> Path:
    TEST_DB.parent.mkdir(parents=True, exist_ok=True)
    if not TEST_DB.exists():
        from app.data.generator import build
        from datetime import date

        build(
            TEST_DB,
            sku_count=20,
            days=30,
            orders_target=3000,
            seed=7,
            end=date(2026, 11, 18),
            with_images=False,
        )
    return TEST_DB


@pytest.fixture(scope="session", autouse=True)
def _dispose_test_db(db_path: Path):
    yield
    # 尽力清理：Windows 上若还有连接没关（第三方库、失败的用例），删不掉也不该让整轮变红。
    for suffix in ("-wal", "-shm", ""):
        p = Path(str(db_path) + suffix)
        try:
            p.unlink()
        except (FileNotFoundError, PermissionError):
            pass


@pytest.fixture(scope="session", autouse=True)
def _settings_db(db_path: Path):
    os.environ["DB_PATH"] = str(db_path)
    from app.core.config import get_settings

    get_settings.cache_clear()
    yield


def pytest_runtest_teardown(item, nextitem):  # noqa: ANN001 - pytest 钩子签名
    """每个用例彻底收尾后清一次 Settings 缓存。

    有些用例用 monkeypatch 把 `DB_PATH` 指到临时库、再 `cache_clear()` 让新库生效。
    monkeypatch 会把环境变量还原，但**已经缓存的 Settings 不会自己失效**，
    后面的用例于是继续往那个临时库里写（典型症状：settings 读不到刚写的值、
    素材检查把别的库的图当成真值）。钩子在所有 fixture 收尾之后运行，
    此时环境变量已经还原，清缓存后再重建就指向正确的库。
    """
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        from app.core import runtime

        runtime.refresh()
    except Exception:  # noqa: BLE001 - 清理失败不该把用例染红
        pass


# ---------------------------------------------------------------------------
# 临时产物回收
#
# 很多用例会把 78 MB 的演示库复制到 `.tmp/<模块>/<uuid>/` 再随便改，目录名带随机串，
# 于是一轮全量测试会留下几十份副本、涨到几个 GB（一次约 2~4 GB）。这些副本只用一次，
# 没有理由留在磁盘上。这里做两件事：
#   1. 会话开始前，删掉三天前的残留（异常退出、Ctrl+C 留下的）；
#   2. 会话正常结束后，删掉本次新建的随机目录。失败时保留，方便排查。
# 只处理「名字是 6~32 位十六进制」的目录，脚本、清单、样例等一律不碰。
# ---------------------------------------------------------------------------

_HEX_DIR = re.compile(r"^[0-9a-f]{6,32}$")
_STALE_AFTER_S = 3 * 24 * 3600
_TMP_BASELINE: set[str] = set()


def _walk_dirs(root: Path):
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        path = Path(entry.path)
                        yield path
                        stack.append(path)
        except OSError:
            continue


def _random_dirs() -> list[Path]:
    if not TMP.exists():
        return []
    return [p for p in _walk_dirs(TMP) if _HEX_DIR.match(p.name)]


def _tree_size(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def pytest_sessionstart(session):  # noqa: ANN001 - pytest 钩子签名
    now = time.time()
    freed = 0
    for path in sorted(_random_dirs(), key=lambda p: len(p.parts), reverse=True):
        try:
            if now - path.stat().st_mtime < _STALE_AFTER_S or not path.exists():
                continue
            freed += _tree_size(path)
            shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue
    if freed:
        print(f"\n[tmp] 清理三天前的残留：{freed / 1_048_576:.0f} MB")
    _TMP_BASELINE.clear()
    _TMP_BASELINE.update(str(p) for p in _random_dirs())


def pytest_sessionfinish(session, exitstatus):  # noqa: ANN001 - pytest 钩子签名
    if exitstatus != 0:
        if _TMP_BASELINE or _random_dirs():
            print("\n[tmp] 本轮有失败，保留临时库以便排查（下次成功跑会自动清）")
        return
    removed = 0
    freed = 0
    for path in sorted(_random_dirs(), key=lambda p: len(p.parts), reverse=True):
        if not path.exists() or str(path) in _TMP_BASELINE:
            continue
        freed += _tree_size(path)
        shutil.rmtree(path, ignore_errors=True)
        removed += 1
    if removed:
        print(f"\n[tmp] 回收本次临时产物：{removed} 个目录，{freed / 1_048_576:.0f} MB")
