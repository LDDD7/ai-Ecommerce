"""HTTP 采集：注入鉴权、按配置翻页、遇到限流/5xx 重试。

只做「把原始 JSON 条目取回来」，不做字段翻译（那是 transform.py）也不写库（service.py）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Iterator
from urllib.parse import urljoin

import httpx

from app.ingest.remote.profiles import Endpoint, Profile, ProfileError, render

RETRY_ATTEMPTS = 2
RETRY_BACKOFF_S = 0.4


class RemoteError(RuntimeError):
    """远端返回了无法处理的东西（状态码、缺密钥、配置引用错）。"""


@dataclass
class FetchMeta:
    requests: int = 0
    pages: int = 0
    items: int = 0
    elapsed_ms: float = 0.0
    stopped: str = ""
    statuses: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "pages": self.pages,
            "items": self.items,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "stopped": self.stopped,
            "statuses": list(self.statuses),
        }


def _auth(endpoint: Endpoint, variables: dict[str, str], secrets: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    auth = endpoint.auth or {"type": "none"}
    kind = auth.get("type", "none")
    headers: dict[str, str] = {}
    params: dict[str, str] = {}
    if kind == "none":
        return headers, params

    secret_name = auth.get("secret") or ""
    secret = secrets.get(secret_name, "") if secret_name else ""
    if auth.get("required", True) and secret_name and not secret:
        raise ProfileError(f"缺少密钥：{secret_name}（在「数据导入 → 平台连接」里填写）")

    if kind == "header":
        header_name = str(auth.get("name") or "Authorization")
        template = str(auth.get("value") or "{secret}")
        headers[header_name] = render(template.replace("{secret}", secret), variables)
    elif kind == "query":
        params[str(auth.get("name") or "api_key")] = secret
        # WooCommerce 这类平台要两把：consumer_key + consumer_secret，都放查询串。
        extra = auth.get("extra_secret")
        if extra:
            extra_value = secrets.get(str(extra), "")
            if not extra_value:
                raise ProfileError(f"缺少密钥：{extra}")
            params[str(auth.get("extra_name") or extra)] = extra_value
    elif kind == "bearer":
        headers["Authorization"] = f"Bearer {secret}"
    elif kind == "basic":
        user = variables.get(str(auth.get("user_var") or ""), "")
        if not user:
            raise ProfileError(f"basic 鉴权缺少用户名变量：{auth.get('user_var')}")
        import base64

        token = base64.b64encode(f"{user}:{secret}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"
    else:  # parse_profile 已经拦过，这里只是兜底
        raise ProfileError(f"不支持的鉴权方式：{kind}")
    return headers, params


def _items(payload: Any, path: str) -> list[dict[str, Any]]:
    node = payload
    if path:
        for part in path.split("."):
            if isinstance(node, dict):
                node = node.get(part)
            elif isinstance(node, list):
                try:
                    node = node[int(part)]
                except (ValueError, IndexError):
                    node = None
            else:
                node = None
            if node is None:
                return []
    if isinstance(node, list):
        return [item for item in node if isinstance(item, dict)]
    if isinstance(node, dict):
        return [node]
    return []


def _next_link(header: str | None) -> str | None:
    if not header:
        return None
    for chunk in header.split(","):
        if 'rel="next"' in chunk or "rel=next" in chunk:
            start = chunk.find("<")
            end = chunk.find(">")
            if start != -1 and end > start:
                return chunk[start + 1 : end]
    return None


def _request(client: httpx.Client, method: str, url: str, **kwargs: Any) -> httpx.Response:
    last_error: Exception | None = None
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            response = client.request(method, url, **kwargs)
            if response.status_code >= 500 or response.status_code == 429:
                last_error = RemoteError(f"远端返回 {response.status_code}")
                time.sleep(RETRY_BACKOFF_S * attempt)
                continue
            if response.status_code >= 400:
                snippet = response.text[:200].replace("\n", " ")
                raise RemoteError(f"远端返回 {response.status_code}：{snippet}")
            return response
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = exc
            time.sleep(RETRY_BACKOFF_S * attempt)
    raise RemoteError(f"请求失败（重试 {RETRY_ATTEMPTS} 次）：{last_error}")


def _time_params(endpoint: Endpoint, since: str | None, until: str | None) -> dict[str, str]:
    spec = endpoint.time_filter
    if not spec:
        return {}
    params: dict[str, str] = {}
    key = str(spec.get("param") or "since")
    if since:
        params[key] = since
    end_key = spec.get("until_param")
    if until and end_key:
        params[str(end_key)] = until
    return params


def iter_items(
    client: httpx.Client,
    profile: Profile,
    endpoint: Endpoint,
    *,
    variables: dict[str, str],
    secrets: dict[str, str],
    since: str | None = None,
    until: str | None = None,
    max_pages: int = 20,
    page_size: int | None = None,
) -> Iterator[tuple[dict[str, Any], FetchMeta]]:
    """按配置翻页，逐条产出原始条目。"""
    headers, auth_params = _auth(endpoint, variables, secrets)
    base = render(profile.base_url, variables)
    url = urljoin(base + "/", endpoint.path.lstrip("/"))
    params: dict[str, str] = {str(k): str(v) for k, v in (endpoint.params or {}).items()}
    params.update({str(k): str(v) for k, v in auth_params.items()})
    params.update(_time_params(endpoint, since, until))

    pagination = endpoint.pagination or {"type": "none"}
    kind = pagination.get("type", "none")
    size = int(page_size or pagination.get("page_size") or 100)
    size_param = str(pagination.get("size_param") or ("per_page" if kind == "page" else "limit"))
    page_param = str(pagination.get("page_param") or "page")
    offset_param = str(pagination.get("offset_param") or "offset")
    cursor_param = str(pagination.get("cursor_param") or "cursor")
    cursor_path = str(pagination.get("cursor_path") or "next_cursor")

    meta = FetchMeta()
    started = time.perf_counter()
    page = int(pagination.get("start_page") or 1)
    offset = 0
    cursor: str | None = None
    next_url: str | None = None

    try:
        while meta.pages < max(1, max_pages):
            # link 翻页时 next_url 已经带好查询串，再叠加 params 会把 page_info 传两遍。
            request_params = {} if next_url else dict(params)
            request_url = next_url or url
            if kind == "page":
                request_params[page_param] = str(page)
                request_params[size_param] = str(size)
            elif kind == "offset":
                request_params[offset_param] = str(offset)
                request_params[size_param] = str(size)
            elif kind == "cursor":
                if cursor:
                    request_params[cursor_param] = cursor
                request_params[size_param] = str(size)

            response = _request(
                client,
                endpoint.method,
                request_url,
                # 注意：httpx 里 params={} 会把 url 上已有的查询串整个替掉，
                # link 翻页（next_url 自带 page_info）必须传 None 才能保留。
                params=request_params or None,
                headers=headers,
            )
            meta.requests += 1
            meta.statuses.append(response.status_code)
            try:
                payload = response.json()
            except ValueError as exc:
                raise RemoteError(f"远端返回的不是 JSON：{response.text[:120]}") from exc

            batch = _items(payload, endpoint.items_path)
            meta.pages += 1
            for item in batch:
                meta.items += 1
                yield item, meta

            if kind == "none":
                meta.stopped = "single_page"
                break
            if kind == "page":
                if not batch or len(batch) < size:
                    meta.stopped = "short_page"
                    break
                page += 1
            elif kind == "offset":
                if not batch or len(batch) < size:
                    meta.stopped = "short_page"
                    break
                offset += size
            elif kind == "cursor":
                if not batch:
                    meta.stopped = "empty"
                    break
                node: Any = payload
                for part in cursor_path.split(".") if cursor_path else []:
                    node = node.get(part) if isinstance(node, dict) else None
                cursor = str(node) if node else None
                if not cursor:
                    meta.stopped = "no_cursor"
                    break
            elif kind == "link":
                if not batch:
                    meta.stopped = "empty"
                    break
                nxt = _next_link(response.headers.get("link"))
                if not nxt:
                    meta.stopped = "no_next_link"
                    break
                next_url = urljoin(str(response.url), nxt)
            else:  # 已经校验过
                meta.stopped = "unknown"
                break
        else:
            meta.stopped = "max_pages"
    finally:
        meta.elapsed_ms = (time.perf_counter() - started) * 1000
