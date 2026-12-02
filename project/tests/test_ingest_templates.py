"""映射模板的测试：存一次、复用多次、平台改列名时别乱用。

这里不依赖全量测试库：模板表只在 `templates.ensure_schema()` 时创建，
预览只需要一个能放模板的库，不需要事实表。
"""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.ingest import service, templates

WORK = Path(__file__).resolve().parents[1] / ".tmp" / "ingest_template_tests"

ORDER_HEADERS = ["订单编号", "支付时间", "商品编码", "实付金额", "数量"]
ORDER_MAPPING = {
    "order_id": "订单编号",
    "dt": "支付时间",
    "sku_id": "商品编码",
    "pay_amount": "实付金额",
    "qty": "数量",
}

ORDER_CSV = """订单编号,支付时间,商品编码,实付金额,数量
T20261117001,2026-11-17 10:20:00,SKU0001,199.00,1
T20261117002,2026-11-17 11:05:00,SKU0002,258.00,2
""".encode("utf-8")


@pytest.fixture()
def db(tmp: Path) -> str:
    path = tmp / f"{uuid.uuid4().hex[:8]}.db"
    templates.ensure_schema(str(path))
    return str(path)


@pytest.fixture()
def tmp() -> Path:
    root = WORK / uuid.uuid4().hex[:8]
    root.mkdir(parents=True)
    yield root
    import shutil

    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture()
def root(tmp: Path) -> Path:
    return tmp / "workspace"


# ---------- 存取 ----------


def test_save_and_list(db: str):
    out = templates.save_template(
        db, name="淘宝订单导出", dataset="orders", mapping=ORDER_MAPPING,
        headers=ORDER_HEADERS, actor="admin",
    )
    assert out["created"] is True
    assert out["template_id"].startswith("tpl_")

    items = templates.list_templates(db)
    assert len(items) == 1
    assert items[0]["name"] == "淘宝订单导出"
    assert items[0]["mapping"] == ORDER_MAPPING
    assert items[0]["created_by"] == "admin"


def test_same_name_overwrites(db: str):
    first = templates.save_template(
        db, name="我的模板", dataset="orders", mapping=ORDER_MAPPING, headers=ORDER_HEADERS
    )
    second = templates.save_template(
        db, name="我的模板", dataset="orders",
        mapping={**ORDER_MAPPING, "qty": "购买数量"}, headers=[*ORDER_HEADERS, "购买数量"],
    )
    assert second["created"] is False
    assert second["template_id"] == first["template_id"]
    assert len(templates.list_templates(db)) == 1
    assert templates.get_template(db, first["template_id"])["mapping"]["qty"] == "购买数量"


def test_same_name_different_dataset_is_separate(db: str):
    a = templates.save_template(
        db, name="导出", dataset="orders", mapping=ORDER_MAPPING, headers=ORDER_HEADERS
    )
    b = templates.save_template(
        db, name="导出", dataset="products",
        mapping={"sku_id": "商品编码", "title": "商品名称"}, headers=["商品编码", "商品名称"],
    )
    assert a["template_id"] != b["template_id"]
    assert len(templates.list_templates(db, dataset="orders")) == 1


@pytest.mark.parametrize(
    "kwargs,msg",
    [
        ({"name": "", "dataset": "orders", "mapping": ORDER_MAPPING, "headers": ORDER_HEADERS}, "模板名不能为空"),
        ({"name": "x" * 41, "dataset": "orders", "mapping": ORDER_MAPPING, "headers": ORDER_HEADERS}, "40"),
        ({"name": "n", "dataset": "nope", "mapping": ORDER_MAPPING, "headers": ORDER_HEADERS}, "未知数据集"),
        ({"name": "n", "dataset": "orders", "mapping": {"bad_field": "订单编号"}, "headers": ORDER_HEADERS}, "不属于该数据集"),
        ({"name": "n", "dataset": "orders", "mapping": {}, "headers": ORDER_HEADERS}, "映射不能为空"),
        ({"name": "n", "dataset": "orders", "mapping": ORDER_MAPPING, "headers": []}, "缺少表头"),
    ],
)
def test_validation(db: str, kwargs, msg):
    with pytest.raises(ValueError) as exc:
        templates.save_template(db, **kwargs)
    assert msg in str(exc.value)


def test_delete(db: str):
    out = templates.save_template(
        db, name="临时", dataset="orders", mapping=ORDER_MAPPING, headers=ORDER_HEADERS
    )
    assert templates.delete_template(db, out["template_id"]) is True
    assert templates.delete_template(db, out["template_id"]) is False
    assert templates.list_templates(db) == []


# ---------- 推荐与套用 ----------


def test_suggest_scores_and_filters(db: str):
    templates.save_template(
        db, name="淘宝", dataset="orders", mapping=ORDER_MAPPING, headers=ORDER_HEADERS
    )
    templates.save_template(
        db, name="商品表", dataset="products",
        mapping={"sku_id": "商品编码", "title": "商品名称"}, headers=["商品编码", "商品名称"],
    )
    hits = templates.suggest(db, ORDER_HEADERS, dataset="orders")
    assert [h["name"] for h in hits] == ["淘宝"]
    assert hits[0]["score"] == 1.0
    # 换一组完全不相干的表头，不该乱推荐
    assert templates.suggest(db, ["买家昵称", "留言"]) == []


def test_apply_is_tolerant_to_header_drift(db: str):
    out = templates.save_template(
        db, name="淘宝", dataset="orders", mapping=ORDER_MAPPING, headers=ORDER_HEADERS
    )
    tpl = templates.get_template(db, out["template_id"])
    # 平台把「实付金额」改成「实付金额 」、把数量列删掉
    applied = templates.apply(tpl, ["订单编号", "支付时间", "商品编码", "实付金额 "])
    assert applied == {
        "order_id": "订单编号",
        "dt": "支付时间",
        "sku_id": "商品编码",
        "pay_amount": "实付金额 ",
    }


# ---------- 接进预览 ----------


def test_preview_uses_template(db: str, root: Path):
    out = templates.save_template(
        db, name="淘宝", dataset="orders", mapping=ORDER_MAPPING, headers=ORDER_HEADERS
    )
    preview = service.save_preview(
        ORDER_CSV, "orders.csv", template_id=out["template_id"], db_path=db, root=root
    )
    assert preview["dataset"] == "orders"
    assert preview["template_used"] == {"template_id": out["template_id"], "name": "淘宝"}
    assert preview["mapping"] == ORDER_MAPPING
    assert preview["report"]["verdict"] == "pass"


def test_preview_suggests_template(db: str, root: Path):
    templates.save_template(
        db, name="淘宝", dataset="orders", mapping=ORDER_MAPPING, headers=ORDER_HEADERS
    )
    preview = service.save_preview(ORDER_CSV, "orders.csv", db_path=db, root=root)
    assert [t["name"] for t in preview["templates"]] == ["淘宝"]


def test_preview_rejects_template_of_other_dataset(db: str, root: Path):
    out = templates.save_template(
        db, name="商品表", dataset="products",
        mapping={"sku_id": "商品编码", "title": "商品名称"}, headers=["商品编码", "商品名称"],
    )
    with pytest.raises(service.PreviewError) as exc:
        service.save_preview(
            ORDER_CSV, "orders.csv", template_id=out["template_id"], db_path=db, root=root
        )
    assert "不一致" in str(exc.value)


def test_preview_unknown_template(db: str, root: Path):
    with pytest.raises(service.PreviewError):
        service.save_preview(
            ORDER_CSV, "orders.csv", template_id="tpl_nope", db_path=db, root=root
        )


# ---------- HTTP ----------


def test_http_template_crud(db: str, root: Path):
    from app.core.config import get_settings

    prev = get_settings().db_path
    import os

    from app.main import app

    os.environ["DB_PATH"] = db
    get_settings.cache_clear()
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/ingest/templates",
                json={"name": "淘宝", "dataset": "orders", "mapping": ORDER_MAPPING, "headers": ORDER_HEADERS},
            )
            assert created.status_code == 200, created.text
            tid = created.json()["template_id"]

            listed = client.get("/api/ingest/templates", params={"dataset": "orders"})
            assert listed.status_code == 200
            assert listed.json()["count"] == 1

            bad = client.post(
                "/api/ingest/templates",
                json={"name": "", "dataset": "orders", "mapping": ORDER_MAPPING, "headers": ORDER_HEADERS},
            )
            assert bad.status_code == 400

            resp = client.post(
                "/api/ingest/preview",
                files={"file": ("orders.csv", ORDER_CSV, "text/csv")},
                data={"template_id": tid},
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["template_used"]["name"] == "淘宝"

            deleted = client.delete(f"/api/ingest/templates/{tid}")
            assert deleted.status_code == 200
            assert client.delete(f"/api/ingest/templates/{tid}").status_code == 404
    finally:
        os.environ["DB_PATH"] = prev
        get_settings.cache_clear()
