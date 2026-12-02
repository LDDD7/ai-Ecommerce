"""Studio P3：知识库（读文件 → 切块 → 检索 → 带引用问答）。

全离线：网页用 `httpx.MockTransport`，PDF 用 reportlab 现场造（没装就跳过），
模型用假客户端。断言的重点不是「有回答」，而是「回答里的引用真的落在检索到的块上」。
"""

from __future__ import annotations

import asyncio
import io
import uuid
from pathlib import Path

import httpx
import pytest

from app.core.config import get_settings
from app.main import create_app
from app.studio import ports, schema, store
from app.studio.kb import chunk as chunker
from app.studio.kb import extract as extractor
from app.studio.kb import service as kb

DB = Path(__file__).resolve().parents[1] / ".tmp" / "studio_kb_tests"

SIZE_DOC = """# 尺码与版型说明

本款连衣裙是微收腰版型，肩宽偏窄，建议按胸围选码。

S 码：胸围 84cm，腰围 66cm，适合身高 155-160cm。
M 码：胸围 88cm，腰围 70cm，适合身高 160-165cm。
L 码：胸围 92cm，腰围 74cm，适合身高 165-170cm。
XL 码：胸围 96cm，腰围 78cm，适合身高 170-175cm。

如果介于两个码之间，建议选大一码，因为雪纺面料没有弹性。
"""

RETURN_DOC = """# 退换货政策

签收后 7 天内可以无理由退货，吊牌剪掉的不退。
质量问题我们承担来回运费；非质量问题买家承担寄回运费。
退款在仓库签收后 48 小时内原路退回。
"""


@pytest.fixture()
def kb_db() -> Path:
    DB.mkdir(parents=True, exist_ok=True)
    path = DB / f"{uuid.uuid4().hex[:8]}.db"
    schema.ensure_schema(path)
    return path


@pytest.fixture()
def api(kb_db: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DB_PATH", str(kb_db))
    get_settings.cache_clear()
    return create_app()


def _call(app, method: str, url: str, **kwargs):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, url, **kwargs)

    return asyncio.run(run())


class FakeLLM:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls: list[list[dict]] = []

    def chat_json(self, messages, **kwargs):
        self.calls.append(messages)
        return self.payload


class BombLLM:
    def chat_json(self, messages, **kwargs):
        raise RuntimeError("模型挂了")


# ---------------------------------------------------------------- 切块


def test_split_prefers_paragraphs_and_keeps_overlap():
    pieces = chunker.split_text("尺码表。" * 120, size=200, overlap=40)
    assert len(pieces) >= 2
    assert all(len(piece.text) <= 240 for piece in pieces)
    assert [piece.ordinal for piece in pieces] == list(range(len(pieces)))
    assert all(piece.text.strip() for piece in pieces)


def test_split_short_text_is_one_chunk():
    pieces = chunker.split_text("尺码偏小，建议选大一码。", size=400, overlap=80)
    assert len(pieces) == 1
    assert pieces[0].ordinal == 0


def test_split_rejects_bad_params():
    with pytest.raises(ValueError):
        chunker.split_text("abc", size=50)
    with pytest.raises(ValueError):
        chunker.split_text("abc", size=200, overlap=200)


def test_terms_use_chinese_bigrams():
    terms = kb.terms_of("尺码怎么选，雪纺面料有弹性吗")
    assert "尺码" in terms
    assert "雪纺" in terms
    assert all(len(term) >= 2 for term in terms)


# ---------------------------------------------------------------- 解析


def test_ingest_markdown_uses_heading_as_title(kb_db: Path):
    doc = kb.ingest_document(kb_db, filename="size.md", data=SIZE_DOC.encode("utf-8"))
    assert doc["title"] == "尺码与版型说明"
    assert doc["status"] == "ready"
    assert doc["chunk_count"] >= 1
    assert doc["created"] is True


def test_ingest_same_file_twice_is_idempotent(kb_db: Path):
    first = kb.ingest_document(kb_db, filename="size.md", data=SIZE_DOC.encode("utf-8"))
    second = kb.ingest_document(kb_db, filename="size-copy.md", data=SIZE_DOC.encode("utf-8"))
    assert first["doc_id"] == second["doc_id"]
    assert second["created"] is False
    assert len(store.list_kb_docs(kb_db)) == 1


def test_ingest_html_strips_script_and_nav(kb_db: Path):
    html = "<html><head><title>售后说明</title></head><body><nav>菜单</nav><script>alert(1)</script><p>七天无理由退货，吊牌剪掉不退。</p><p>质量问题我们承担运费。</p></body></html>"
    doc = kb.ingest_document(kb_db, filename="policy.html", data=html.encode("utf-8"))
    detail = store.get_kb_doc(kb_db, doc["doc_id"])
    text = "\n".join(item["text"] for item in detail["chunks"])
    assert "七天无理由" in text
    assert "alert" not in text
    assert "菜单" not in text


def test_ingest_csv_flattens_rows(kb_db: Path):
    csv_text = "sku,胸围,腰围\nS,84,66\nM,88,70\nL,92,74\n"
    doc = kb.ingest_document(kb_db, filename="size.csv", data=csv_text.encode("utf-8"))
    detail = store.get_kb_doc(kb_db, doc["doc_id"])
    text = "\n".join(item["text"] for item in detail["chunks"])
    assert "胸围：84" in text
    assert "S" in text


def test_ingest_xlsx(kb_db: Path):
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["尺码", "胸围", "建议身高"])
    sheet.append(["S", 84, "155-160"])
    sheet.append(["M", 88, "160-165"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    doc = kb.ingest_document(kb_db, filename="size.xlsx", data=buffer.getvalue())
    detail = store.get_kb_doc(kb_db, doc["doc_id"])
    text = "\n".join(item["text"] for item in detail["chunks"])
    assert "胸围：84" in text


def test_ingest_docx(kb_db: Path):
    from docx import Document

    document = Document()
    document.add_paragraph("退换货政策：签收后 7 天内可以无理由退货，吊牌剪掉的不退。")
    document.add_paragraph("质量问题我们承担来回运费，非质量问题买家承担寄回运费。")
    buffer = io.BytesIO()
    document.save(buffer)
    doc = kb.ingest_document(kb_db, filename="policy.docx", data=buffer.getvalue())
    detail = store.get_kb_doc(kb_db, doc["doc_id"])
    text = "\n".join(item["text"] for item in detail["chunks"])
    assert "七天" in text or "7 天" in text
    assert "运费" in text


def test_ingest_pdf_with_text(kb_db: Path):
    reportlab = pytest.importorskip("reportlab.pdfgen.canvas")
    buffer = io.BytesIO()
    pdf = reportlab.Canvas(buffer, pagesize=(300, 300))
    pdf.drawString(20, 250, "Size chart: S bust 84, M bust 88, L bust 92, XL bust 96.")
    pdf.drawString(20, 230, "If between two sizes choose the larger one, the fabric has no stretch.")
    pdf.save()
    doc = kb.ingest_document(kb_db, filename="size.pdf", data=buffer.getvalue())
    detail = store.get_kb_doc(kb_db, doc["doc_id"])
    text = "\n".join(item["text"] for item in detail["chunks"])
    assert "Size chart" in text
    assert detail["meta"]["pages"] == 1


def test_pdf_without_text_layer_is_rejected(kb_db: Path):
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(extractor.KbError) as excinfo:
        kb.ingest_document(kb_db, filename="scan.pdf", data=buffer.getvalue())
    assert "没有可用的文字" in str(excinfo.value)


def test_oversize_file_is_rejected(kb_db: Path):
    with pytest.raises(extractor.KbError) as excinfo:
        kb.ingest_document(kb_db, filename="big.md", data=b"x" * (extractor.MAX_BYTES + 1))
    assert "超过" in str(excinfo.value)


def test_unsupported_extension_is_rejected(kb_db: Path):
    with pytest.raises(extractor.KbError) as excinfo:
        kb.ingest_document(kb_db, filename="deck.pptx", data=b"not a real file" * 10)
    assert "不支持的文件类型" in str(excinfo.value)


def test_ingest_url_with_mock_transport(kb_db: Path):
    html = "<html><head><title>平台退货规则</title></head><body><p>商家需在 48 小时内处理退货申请。</p><p>超时未处理，平台自动同意退货。</p></body></html>"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=html)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    doc = kb.ingest_url(kb_db, "https://example.com/rule", client=client)
    assert doc["source_type"] == "url"
    assert doc["title"] == "平台退货规则"
    assert doc["chunk_count"] >= 1


def test_ingest_url_rejects_binary(kb_db: Path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNG" * 100)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(extractor.KbError) as excinfo:
        kb.ingest_url(kb_db, "https://example.com/a.png", client=client)
    assert "只支持网页或文本" in str(excinfo.value)


# ---------------------------------------------------------------- 问答


def test_ask_returns_citations_on_real_chunks(kb_db: Path):
    kb.ingest_document(kb_db, filename="size.md", data=SIZE_DOC.encode("utf-8"))
    kb.ingest_document(kb_db, filename="return.md", data=RETURN_DOC.encode("utf-8"))
    result = kb.ask(kb_db, "尺码怎么选")
    assert result["status"] == "answered"
    assert result["citations"], "有资料时必须给出引用"
    quote = result["citations"][0]["quote"]
    assert "尺码" in quote or "胸围" in quote
    assert result["citations"][0]["doc_title"] == "尺码与版型说明"


def test_ask_two_char_query_is_not_empty(kb_db: Path):
    """中文两字词在 FTS5 trigram 上查不出来，这里是回归用例。"""
    kb.ingest_document(kb_db, filename="size.md", data=SIZE_DOC.encode("utf-8"))
    result = kb.ask(kb_db, "胸围")
    assert result["status"] == "answered"
    assert "胸围" in result["answer"]


def test_ask_without_match_says_not_found(kb_db: Path):
    kb.ingest_document(kb_db, filename="size.md", data=SIZE_DOC.encode("utf-8"))
    result = kb.ask(kb_db, "发票怎么开")
    assert result["status"] == "not_found"
    assert result["citations"] == []


def test_ask_rejects_empty_or_long_question(kb_db: Path):
    with pytest.raises(ValueError):
        kb.ask(kb_db, "   ")
    with pytest.raises(ValueError):
        kb.ask(kb_db, "尺" * 400)


def test_ask_llm_refines_answer(kb_db: Path):
    kb.ingest_document(kb_db, filename="size.md", data=SIZE_DOC.encode("utf-8"))
    llm = FakeLLM({"answer": "按胸围选码，S 84cm、M 88cm 依次递增；介于两码之间选大一码 [1]。", "used": [1]})
    result = kb.ask(kb_db, "尺码怎么选", llm=llm)
    assert result["source"] == "llm"
    assert "[1]" in result["answer"]
    assert llm.calls, "模型应该被调用一次"


def test_ask_llm_bad_citation_falls_back(kb_db: Path):
    kb.ingest_document(kb_db, filename="size.md", data=SIZE_DOC.encode("utf-8"))
    llm = FakeLLM({"answer": "我觉得选 L 码 [9]。", "used": [9]})
    result = kb.ask(kb_db, "尺码怎么选", llm=llm)
    assert result["source"] == "rules"
    assert "[9]" not in result["answer"]
    assert "没有引用" in result["note"]


def test_ask_llm_failure_falls_back(kb_db: Path):
    kb.ingest_document(kb_db, filename="size.md", data=SIZE_DOC.encode("utf-8"))
    result = kb.ask(kb_db, "尺码怎么选", llm=BombLLM())
    assert result["source"] == "rules"
    assert "模型不可用" in result["note"]


def test_delete_doc_removes_chunks(kb_db: Path):
    doc = kb.ingest_document(kb_db, filename="size.md", data=SIZE_DOC.encode("utf-8"))
    assert store.kb_stats(kb_db)["chunks"] > 0
    assert store.delete_kb_doc(kb_db, doc["doc_id"]) is True
    assert store.kb_stats(kb_db)["chunks"] == 0
    assert store.delete_kb_doc(kb_db, doc["doc_id"]) is False


# ---------------------------------------------------------------- 跨域与 HTTP


def test_ports_answer_with_evidence(kb_db: Path):
    kb.ingest_document(kb_db, filename="size.md", data=SIZE_DOC.encode("utf-8"))
    result = ports.answer_with_evidence("尺码怎么选", evidence_ids=["ev1"], db_path=kb_db)
    assert result["status"] == "answered"
    assert result["evidence_ids"] == ["ev1"]
    assert result["citations"]


def test_health_reports_p3_and_kb_ready(api):
    response = _call(api, "GET", "/api/studio/health")
    assert response.status_code == 200
    body = response.json()
    assert body["phase"] == "P3"
    assert body["ready"]["kb"] is True
    assert body["status"] == "ready"


def test_http_upload_list_ask_delete(api):
    upload = _call(
        api,
        "POST",
        "/api/studio/kb/docs",
        files={"file": ("size.md", SIZE_DOC.encode("utf-8"), "text/markdown")},
        data={"title": ""},
    )
    assert upload.status_code == 201, upload.text
    doc = upload.json()
    assert doc["chunk_count"] >= 1

    listing = _call(api, "GET", "/api/studio/kb/docs")
    assert listing.status_code == 200
    assert listing.json()["stats"]["docs"] == 1

    detail = _call(api, "GET", f"/api/studio/kb/docs/{doc['doc_id']}")
    assert detail.status_code == 200
    assert detail.json()["chunks"]

    answer = _call(api, "POST", "/api/studio/kb/ask", json={"question": "尺码怎么选"})
    assert answer.status_code == 200
    assert answer.json()["status"] == "answered"

    deleted = _call(api, "DELETE", f"/api/studio/kb/docs/{doc['doc_id']}")
    assert deleted.status_code == 200
    assert _call(api, "GET", f"/api/studio/kb/docs/{doc['doc_id']}").status_code == 404


def test_http_upload_rejects_bad_file(api):
    response = _call(
        api,
        "POST",
        "/api/studio/kb/docs",
        files={"file": ("scan.pdf", b"not a pdf at all", "application/pdf")},
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "kb_rejected"


def test_http_ask_empty_question_is_400(api):
    response = _call(api, "POST", "/api/studio/kb/ask", json={"question": ""})
    # 统一校验处理器把 Pydantic 错误翻成 400，并点名是哪个字段
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "invalid_request"
    assert body["detail"][0]["loc"] == "body.question"
