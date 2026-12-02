"""L2 平台直连：配置解析、鉴权注入、翻页、拆行、dry-run 与入库。

全部离线：用 httpx.MockTransport 扮演 Shopify / WooCommerce，不连真店铺。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ingest import store
from app.ingest.remote import client as http_client
from app.ingest.remote import profiles, service, transform

WORK = Path(__file__).resolve().parents[1] / ".tmp" / "remote_tests"


# ---------- 配置 ----------


def test_all_profiles_load_and_validate():
    items = profiles.load_all_strict()
    ids = {item.profile_id for item in items}
    assert {"shopify", "woocommerce"} <= ids
    for item in items:
        assert item.endpoints, item.profile_id
        assert item.base_url.startswith("https://"), item.profile_id
        orders = item.endpoints["orders"]
        assert orders.fields.get("order_id"), item.profile_id
        assert orders.pagination.get("type") in profiles.PAGINATION_TYPES


def test_profile_rejects_unknown_auth_secret():
    raw = {
        "id": "demo",
        "label": "Demo",
        "base_url": "https://demo.example.com",
        "secrets": [{"name": "token", "label": "令牌"}],
        "datasets": {
            "orders": {
                "path": "/orders",
                "auth": {"type": "header", "name": "X-Token", "secret": "other"},
                "fields": {"order_id": "id"},
            }
        },
    }
    with pytest.raises(profiles.ProfileError, match="未声明的密钥"):
        profiles.parse_profile(raw)


def test_profile_rejects_unknown_pagination():
    raw = {
        "id": "demo",
        "label": "Demo",
        "base_url": "https://demo.example.com",
        "datasets": {"orders": {"path": "/o", "pagination": {"type": "telepathy"}, "fields": {"order_id": "id"}}},
    }
    with pytest.raises(profiles.ProfileError, match="pagination.type"):
        profiles.parse_profile(raw)


def test_render_reports_missing_variable():
    with pytest.raises(profiles.ProfileError, match="未提供的变量"):
        profiles.render("https://{shop}/x", {})


# ---------- 映射 ----------


def test_transform_format_composite_key_and_fallback():
    ctx = {
        "item": {"sku": "SKU1", "quantity": 2, "price": "¥19.90"},
        "parent": {"id": 1001, "created_at": "2026-11-01T08:00:00Z", "subtotal_price": "39.80"},
    }
    fields = {
        "order_id": {"format": "{parent.id}-{item.sku}", "fallback_format": "{parent.id}-{item.variant_id}"},
        "dt": {"from": "parent.created_at", "type": "date"},
        "qty": {"from": "item.quantity", "type": "int"},
        "unit_price": {"from": "item.price", "type": "money"},
    }
    row = transform.map_item(ctx, fields)
    assert row["order_id"] == "1001-SKU1"
    assert row["dt"] == "2026-11-01"
    assert row["qty"] == 2
    assert row["unit_price"] == 19.9

    no_sku = {
        "item": {"variant_id": 555, "quantity": 1},
        "parent": {"id": 1002},
    }
    row2 = transform.map_item(no_sku, fields)
    assert row2["order_id"] == "1002-555"


def test_transform_first_non_empty_and_default():
    ctx = {"item": {"a": "", "b": None, "c": "7"}}
    assert transform.apply_field(ctx, {"from": ["a", "b", "c"], "type": "int"}) == 7
    assert transform.apply_field(ctx, {"from": "missing", "type": "int", "default": 1}) == 1
    assert transform.apply_field(ctx, {"const": "paid"}) == "paid"


# ---------- 采集 ----------


def _shopify_page(orders: list[dict], next_url: str | None = None) -> httpx.Response:
    headers = {}
    if next_url:
        headers["link"] = f'<{next_url}>; rel="next"'
    return httpx.Response(200, json={"orders": orders}, headers=headers)


def _order(order_id: int, *, skus=("SKU1",), created="2026-11-01T08:00:00Z") -> dict:
    return {
        "id": order_id,
        "created_at": created,
        "subtotal_price": "39.80",
        "total_discounts": "0.00",
        "line_items": [
            {"sku": sku, "quantity": idx + 1, "price": "19.90"} for idx, sku in enumerate(skus)
        ],
    }


def test_shopify_header_auth_and_link_pagination():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "page_info=2" in str(request.url):
            return _shopify_page([_order(1002, skus=("SKU9",))])
        return _shopify_page(
            [_order(1001, skus=("SKU1", "SKU2"))],
            next_url="https://shop.example.com/admin/api/2024-10/orders.json?page_info=2",
        )

    profile = profiles.load_profile("shopify")
    endpoint = profile.endpoints["orders"]
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        items = list(
            http_client.iter_items(
                client,
                profile,
                endpoint,
                variables={"shop": "shop.example.com"},
                secrets={"access_token": "shpat_secret"},
                max_pages=5,
            )
        )

    assert len(items) == 2
    assert items[0][0]["id"] == 1001
    assert seen[0].headers["X-Shopify-Access-Token"] == "shpat_secret"
    assert items[-1][1].pages == 2
    assert items[-1][1].stopped == "no_next_link"


def test_woocommerce_query_auth_and_page_pagination():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        page = int(request.url.params.get("page", "1"))
        if page == 1:
            return httpx.Response(200, json=[_order(2001), _order(2002)])
        return httpx.Response(200, json=[_order(2003)])

    profile = profiles.load_profile("woocommerce")
    endpoint = profile.endpoints["orders"]
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        items = list(
            http_client.iter_items(
                client,
                profile,
                endpoint,
                variables={"site": "shop.example.com"},
                secrets={"consumer_key": "ck_1", "consumer_secret": "cs_1"},
                max_pages=5,
                page_size=2,
            )
        )

    assert len(items) == 3
    assert seen[0].url.params["consumer_key"] == "ck_1"
    assert seen[0].url.params["consumer_secret"] == "cs_1"
    assert items[-1][1].pages == 2
    assert items[-1][1].stopped == "short_page"


def test_missing_secret_raises_before_request():
    profile = profiles.load_profile("shopify")
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as client:
        with pytest.raises(profiles.ProfileError, match="缺少密钥"):
            list(
                http_client.iter_items(
                    client,
                    profile,
                    profile.endpoints["orders"],
                    variables={"shop": "shop.example.com"},
                    secrets={},
                )
            )


def test_remote_error_on_4xx_is_readable():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text='{"errors":"Invalid API key"}')

    profile = profiles.load_profile("shopify")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(http_client.RemoteError, match="401"):
            list(
                http_client.iter_items(
                    client,
                    profile,
                    profile.endpoints["orders"],
                    variables={"shop": "shop.example.com"},
                    secrets={"access_token": "bad"},
                )
            )


# ---------- 入库 ----------


@pytest.fixture()
def db_copy(db_path: Path):
    WORK.mkdir(parents=True, exist_ok=True)
    root = WORK / uuid.uuid4().hex[:8]
    root.mkdir(parents=True)
    target = root / "store.db"
    shutil.copy2(db_path, target)
    try:
        yield target, root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _count(db: Path, table: str) -> int:
    with sqlite3.connect(db) as conn:
        return conn.execute(f"select count(*) from {table}").fetchone()[0]


def test_pull_dry_run_does_not_write(db_copy, monkeypatch):
    db, root = db_copy
    before = _count(db, "fact_orders")
    monkeypatch.setenv("DB_PATH", str(db))
    from app.core.config import get_settings

    get_settings.cache_clear()
    from app.ingest.remote import secrets as secret_store

    secret_store.set_var(db, "shopify", "shop", "shop.example.com")
    secret_store.set_secret(db, "shopify", "access_token", "shpat_secret")

    def handler(request: httpx.Request) -> httpx.Response:
        return _shopify_page([_order(9001, skus=("SKU7", "SKU8"))])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = service.pull(
            str(db), "shopify", dataset="orders", dry_run=True, root=root, client=client
        )

    assert result["dry_run"] is True
    assert result["fetched"] == 1
    assert result["rows"] == 2  # 一单两个 SKU → 两行
    assert _count(db, "fact_orders") == before
    get_settings.cache_clear()


def test_pull_commits_and_is_idempotent(db_copy):
    db, root = db_copy
    from app.ingest.remote import secrets as secret_store

    secret_store.set_var(db, "shopify", "shop", "shop.example.com")
    secret_store.set_secret(db, "shopify", "access_token", "shpat_secret")

    orders = [_order(9101, skus=("SKU-A",)), _order(9102, skus=("SKU-B",))]

    def handler(request: httpx.Request) -> httpx.Response:
        return _shopify_page(orders)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = service.pull(str(db), "shopify", dataset="orders", dry_run=False, root=root, client=client)
        assert first["committed"] is True
        assert first["run"]["inserted"] == 2

        second = service.pull(str(db), "shopify", dataset="orders", dry_run=False, root=root, client=client)
        assert second["run"]["inserted"] == 0
        assert second["run"]["updated"] == 0
        assert second["run"]["unchanged"] == 2

    with sqlite3.connect(db) as conn:
        rows = conn.execute(
            "select order_id, qty from fact_orders where order_id like '9101%'"
        ).fetchall()
    assert rows and rows[0][0].startswith("9101-")


def test_pull_missing_secret_names_what_to_fill(db_copy):
    db, root = db_copy
    with pytest.raises(service.MissingSecret, match="店铺域名"):
        service.pull(str(db), "shopify", dataset="orders", root=root)


# ---------- HTTP ----------


def test_http_profiles_list_and_config(db_path: Path):
    from app.main import app

    with TestClient(app) as client:
        listed = client.get("/api/ingest/profiles")
        assert listed.status_code == 200
        body = listed.json()
        assert body["count"] == len(body["items"])
        shopify = next(item for item in body["items"] if item["id"] == "shopify")
        assert shopify["datasets"] == ["orders", "products"]
        assert shopify["ready"] is False

        configured = client.put(
            "/api/ingest/profiles/shopify/config",
            json={
                "vars": {"shop": "demo.myshopify.com"},
                "secrets": {"access_token": "shpat_abcdefghijk"},
            },
        )
        assert configured.status_code == 200
        detail = configured.json()
        assert detail["ready"] is True
        token = next(item for item in detail["secrets"] if item["name"] == "access_token")
        assert token["configured"] is True
        assert "shpat_abcdefghijk" != token["masked"]
        assert token["masked"].startswith("shpa")

        cleared = client.put("/api/ingest/profiles/shopify/config", json={"secrets": {"access_token": ""}})
        assert cleared.json()["ready"] is False


def test_http_pull_rejects_missing_secret(db_path: Path):
    from app.main import app

    with TestClient(app) as client:
        client.put("/api/ingest/profiles/shopify/config", json={"secrets": {"access_token": ""}})
        response = client.post("/api/ingest/pull", json={"profile_id": "shopify", "dry_run": True})
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "missing_secret"


def test_http_pull_unknown_profile(db_path: Path):
    from app.main import app

    with TestClient(app) as client:
        response = client.post("/api/ingest/pull", json={"profile_id": "nope"})
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "invalid_profile"
