"""知识库的「读文件」一步：把各种格式变成纯文本。

只做一件事，但有四条硬规矩：

1. **不假装懂**：扫描件（PDF 里没有文字层）、加密 PDF、二进制文件一律明确报错，
   不返回空字符串——空文档进了库，后面检索不到东西会更难查。
2. **有上限**：单文件 10MB、PDF 200 页、URL 10 秒 / 5MB。超了就说超了。
3. **可解释**：返回的 `meta` 写清楚页数 / 字符数 / 用哪种解析器，出问题能追。
4. **不联网解析**：URL 抓取走 httpx，解析全在本地（bs4 / pypdf / python-docx / openpyxl）。
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

MAX_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 200
MAX_URL_BYTES = 5 * 1024 * 1024
URL_TIMEOUT_S = 10.0
MIN_TEXT_CHARS = 20
MAX_TEXT_CHARS = 2_000_000

EXTENSIONS: dict[str, str] = {
    ".md": "md",
    ".markdown": "md",
    ".txt": "txt",
    ".text": "txt",
    ".html": "html",
    ".htm": "html",
    ".pdf": "pdf",
    ".docx": "docx",
    ".csv": "csv",
    ".xlsx": "xlsx",
}


class KbError(ValueError):
    """读文件失败：消息直接给用户看。"""


@dataclass
class ExtractResult:
    text: str
    source_type: str
    title: str
    meta: dict[str, Any] = field(default_factory=dict)


def detect_type(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    source_type = EXTENSIONS.get(suffix)
    if not source_type:
        raise KbError(f"不支持的文件类型：{suffix or '（没有扩展名）'}；支持 md / txt / html / pdf / docx / csv / xlsx")
    return source_type


def _clean(text: str) -> str:
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _ensure_text(text: str, *, what: str) -> str:
    cleaned = _clean(text)
    if len(cleaned) < MIN_TEXT_CHARS:
        raise KbError(
            f"{what}里没有可用的文字（只有 {len(cleaned)} 个字符）。"
            "扫描件 / 纯图片 PDF 需要先做 OCR，这里不做 OCR。"
        )
    return cleaned[:MAX_TEXT_CHARS]


def _check_size(data: bytes, *, limit: int = MAX_BYTES) -> None:
    if len(data) > limit:
        raise KbError(f"文件 {len(data) / 1024 / 1024:.1f}MB，超过 {limit // 1024 / 1024:.0f}MB 上限")


def extract_markdown(data: bytes) -> tuple[str, dict[str, Any]]:
    text = data.decode("utf-8-sig", errors="replace")
    title = ""
    for line in text.splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
            break
    return text, {"parser": "text", "title": title}


def extract_text(data: bytes) -> tuple[str, dict[str, Any]]:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding), {"parser": "text", "encoding": encoding}
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), {"parser": "text", "encoding": "utf-8(replace)"}


def extract_html(data: bytes) -> tuple[str, dict[str, Any]]:
    from bs4 import BeautifulSoup

    html = data.decode("utf-8", errors="replace")
    soup = BeautifulSoup(html, "lxml")
    title = soup.title.get_text(strip=True) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "form"]):
        tag.decompose()
    blocks: list[str] = []
    for element in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "th", "blockquote", "pre"]):
        piece = element.get_text(" ", strip=True)
        if piece:
            blocks.append(piece)
    text = "\n".join(blocks) if blocks else soup.get_text("\n", strip=True)
    return text, {"parser": "bs4+lxml", "title": title}


def extract_pdf(data: bytes) -> tuple[str, dict[str, Any]]:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001 - pypdf 抛的异常类型很杂
        raise KbError(f"PDF 打不开：{type(exc).__name__}") from exc
    if reader.is_encrypted:
        raise KbError("PDF 有密码，先解密再上传")
    pages = len(reader.pages)
    if pages > MAX_PDF_PAGES:
        raise KbError(f"PDF {pages} 页，超过 {MAX_PDF_PAGES} 页上限；先拆分或节选")
    pieces: list[str] = []
    for page in reader.pages:
        try:
            pieces.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - 单页坏了不该整份失败
            pieces.append("")
    text = "\n\n".join(piece for piece in pieces if piece.strip())
    return text, {"parser": "pypdf", "pages": pages, "empty_pages": sum(1 for p in pieces if not p.strip())}


def extract_docx(data: bytes) -> tuple[str, dict[str, Any]]:
    from docx import Document

    try:
        document = Document(io.BytesIO(data))
    except (zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise KbError(f"docx 打不开：{type(exc).__name__}") from exc
    blocks = [paragraph.text for paragraph in document.paragraphs if paragraph.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                blocks.append(" | ".join(cells))
    return "\n".join(blocks), {"parser": "python-docx", "tables": len(document.tables)}


def extract_csv(data: bytes) -> tuple[str, dict[str, Any]]:
    text = data.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise KbError("CSV 是空的")
    header = rows[0]
    lines = [" | ".join(header)]
    for row in rows[1:]:
        pairs = [f"{name}：{value}" for name, value in zip(header, row) if str(value).strip()]
        if pairs:
            lines.append("；".join(pairs))
    return "\n".join(lines), {"parser": "csv", "rows": max(0, len(rows) - 1), "columns": len(header)}


def extract_xlsx(data: bytes) -> tuple[str, dict[str, Any]]:
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise KbError(f"xlsx 打不开：{type(exc).__name__}") from exc
    lines: list[str] = []
    sheet_names: list[str] = []
    for sheet in workbook.worksheets:
        sheet_names.append(sheet.title)
        rows: Iterable[tuple[Any, ...]] = sheet.iter_rows(values_only=True)
        header: list[str] = []
        for index, row in enumerate(rows):
            values = ["" if cell is None else str(cell).strip() for cell in row]
            if not any(values):
                continue
            if index == 0:
                header = values
                lines.append(f"【{sheet.title}】" + " | ".join(values))
                continue
            pairs = [f"{name}：{value}" for name, value in zip(header, values) if value]
            lines.append(f"【{sheet.title}】" + ("；".join(pairs) if pairs else " | ".join(values)))
    workbook.close()
    return "\n".join(lines), {"parser": "openpyxl", "sheets": sheet_names}


_EXTRACTORS = {
    "md": extract_markdown,
    "txt": extract_text,
    "html": extract_html,
    "pdf": extract_pdf,
    "docx": extract_docx,
    "csv": extract_csv,
    "xlsx": extract_xlsx,
}


def extract_document(*, filename: str, data: bytes, source_type: str | None = None) -> ExtractResult:
    """按扩展名（或显式 source_type）解析文件。"""
    _check_size(data)
    kind = source_type or detect_type(filename)
    extractor = _EXTRACTORS.get(kind)
    if extractor is None:
        raise KbError(f"这个类型还不支持解析：{kind}")
    raw, meta = extractor(data)
    text = _ensure_text(raw, what=Path(filename).name)
    title = str(meta.pop("title", "") or "").strip() or Path(filename).stem
    meta["chars"] = len(text)
    meta["bytes"] = len(data)
    return ExtractResult(text=text, source_type=kind, title=title[:80], meta=meta)


def extract_url(url: str, *, client: Any = None, max_bytes: int = MAX_URL_BYTES) -> ExtractResult:
    """抓一个网页并解析成文本。只取 HTML/text，其它类型直接拒绝。"""
    import httpx

    target = (url or "").strip()
    if not target.startswith(("http://", "https://")):
        raise KbError("链接要以 http:// 或 https:// 开头")
    owns_client = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(URL_TIMEOUT_S, connect=5.0), follow_redirects=True)
    try:
        response = http.get(target)
        if response.status_code >= 400:
            raise KbError(f"抓取失败：HTTP {response.status_code}")
        content_type = (response.headers.get("content-type") or "").lower()
        data = response.content
        if len(data) > max_bytes:
            raise KbError(f"页面 {len(data) / 1024 / 1024:.1f}MB，超过 {max_bytes // 1024 / 1024:.0f}MB 上限")
    except KbError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise KbError(f"抓取失败：{type(exc).__name__}") from exc
    finally:
        if owns_client:
            http.close()

    if "pdf" in content_type:
        raw, meta = extract_pdf(data)
        text = _ensure_text(raw, what="这个 PDF")
        meta.update({"chars": len(text), "bytes": len(data), "url": target})
        return ExtractResult(text=text, source_type="url", title=target[:80], meta=meta)
    if "html" not in content_type and "text/" not in content_type:
        raise KbError(f"这个链接返回的是 {content_type or '未知类型'}，只支持网页或文本")
    raw, meta = extract_html(data)
    text = _ensure_text(raw, what="这个网页")
    meta.update({"chars": len(text), "bytes": len(data), "url": target})
    title = str(meta.pop("title", "") or "").strip() or target[:80]
    return ExtractResult(text=text, source_type="url", title=title[:80], meta=meta)
