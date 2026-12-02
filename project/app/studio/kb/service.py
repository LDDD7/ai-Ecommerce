"""知识库的「入库 + 问答」业务层。

两条主线：

- **入库**：文件 → 文本（`extract`）→ 切块（`chunk`）→ 落库（`store`）。同一份文件按
  sha256 去重，重复上传返回原文档，不会多出一份。
- **问答**：问题 → 关键词（中文按二字边）→ 块打分 → 摘句成答案（规则）。
  有 LLM key 时让模型改写得更像人话，但**引用必须落在检索到的块上**，
  模型编出来的编号一律丢弃；模型失败就退回摘句。

为什么不引向量检索：知识库是商家自己上传的几十份文档，关键词 + 摘句足够，
而且能给出「哪一句」这种可核对的引用；向量召回会引入 bge-m3 的 500MB 依赖，
对单机交付是负担。这是取舍，不是做不到。
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from app.core import runtime
from app.studio import store
from app.studio.kb import chunk as chunker
from app.studio.kb import extract as extractor
from app.studio.kb.extract import KbError

MAX_QUESTION = 300
TOP_CHUNKS = 4
ANSWER_MAX_CHARS = 600
STOPWORDS = {
    "的", "了", "是", "在", "和", "与", "有", "没", "吗", "呢", "吧", "啊",
    "怎么", "什么", "如何", "为什么", "哪些", "哪个", "多少", "可以", "需要",
}
_CJK = re.compile(r"[\u4e00-\u9fff]+")
_WORD = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_\-]{1,}")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def terms_of(question: str) -> list[str]:
    """把问题拆成检索词：中文取二字边（两字词也能命中），英文取整词。"""
    text = (question or "").strip()
    terms: list[str] = []
    for run in _CJK.findall(text):
        if len(run) <= 2:
            if run not in STOPWORDS:
                terms.append(run)
            continue
        for index in range(len(run) - 1):
            pair = run[index : index + 2]
            if pair not in STOPWORDS:
                terms.append(pair)
    terms.extend(match.group(0).lower() for match in _WORD.finditer(text))
    seen: list[str] = []
    for term in terms:
        if term and term not in seen:
            seen.append(term)
    return seen[:24]


def ingest_document(
    db_path: str,
    *,
    filename: str,
    data: bytes,
    source_type: str | None = None,
    title: str = "",
    actor: str = "system",
) -> dict[str, Any]:
    """解析并入库一份文件；返回文档信息 + 是否新建。"""
    result = extractor.extract_document(filename=filename, data=data, source_type=source_type)
    digest = _sha256(data)
    previous = store.find_kb_doc_by_sha(db_path, digest)
    existing = store.add_kb_doc(
        db_path,
        title=(title or result.title).strip()[:80],
        source_type=result.source_type,
        sha256=digest,
        source_ref=filename,
        size_bytes=len(data),
        status="pending",
        meta={**result.meta, "actor": actor, "filename": filename},
    )
    created = previous is None
    pieces = chunker.split_text(result.text)
    if not pieces:
        raise KbError("切不出可用的文本块；这份文件可能只有标题")
    store.replace_kb_chunks(db_path, existing["doc_id"], [(piece.text, piece.tokens) for piece in pieces])
    doc = store.get_kb_doc(db_path, existing["doc_id"])
    doc["status"] = "ready"
    conn = store._conn(db_path)  # noqa: SLF001 - 同包内直接改状态，避免再加一个 store 函数
    try:
        conn.execute("UPDATE kb_doc SET status = 'ready' WHERE doc_id = ?", (doc["doc_id"],))
        conn.commit()
    finally:
        conn.close()
    doc["status"] = "ready"
    doc["created"] = created
    doc["chunk_count"] = len(pieces)
    return doc


def ingest_url(db_path: str, url: str, *, title: str = "", actor: str = "system", client: Any = None) -> dict[str, Any]:
    result = extractor.extract_url(url, client=client)
    digest = _sha256((result.text + url).encode("utf-8"))
    previous = store.find_kb_doc_by_sha(db_path, digest)
    existing = store.add_kb_doc(
        db_path,
        title=(title or result.title).strip()[:80],
        source_type="url",
        sha256=digest,
        source_ref=url,
        size_bytes=len(result.text.encode("utf-8")),
        status="pending",
        meta={**result.meta, "actor": actor, "url": url},
    )
    pieces = chunker.split_text(result.text)
    if not pieces:
        raise KbError("这个网页切不出可用的文本块")
    store.replace_kb_chunks(db_path, existing["doc_id"], [(piece.text, piece.tokens) for piece in pieces])
    conn = store._conn(db_path)  # noqa: SLF001
    try:
        conn.execute("UPDATE kb_doc SET status = 'ready' WHERE doc_id = ?", (existing["doc_id"],))
        conn.commit()
    finally:
        conn.close()
    doc = store.get_kb_doc(db_path, existing["doc_id"])
    doc["status"] = "ready"
    doc["chunk_count"] = len(pieces)
    doc["created"] = previous is None
    return doc


def _sentences(text: str) -> list[str]:
    pieces = [piece.strip() for piece in re.split(r"(?<=[。！？；!?;])\s*|\n+", text)]
    return [piece for piece in pieces if piece]


_HEADING_MARK = re.compile(r"^[#>\-\*\s]+")


def _tidy(sentence: str) -> str:
    """去掉 Markdown 记号：标题的 #、列表的 -、加粗的 **，让引用看起来像人话。"""
    cleaned = _HEADING_MARK.sub("", sentence).replace("**", "").replace("`", "").strip()
    return re.sub(r"\s{2,}", " ", cleaned)


def _best_sentence(text: str, terms: list[str]) -> str:
    """挑命中词最多的一句；标题行（Markdown 的 #）只在没别的句子时才用。"""
    lines = [line for line in str(text).splitlines() if line.strip()]
    body: list[str] = []
    headings: list[str] = []
    for line in lines:
        target = headings if line.lstrip().startswith("#") else body
        target.extend(_tidy(piece) for piece in _sentences(line))
    candidates = [item for item in body if item] or [item for item in headings if item]
    if not candidates:
        return _tidy(text)[:160]
    scored: list[tuple[int, int, str]] = []
    for index, sentence in enumerate(candidates):
        lowered = sentence.lower()
        hits = sum(1 for term in terms if term in lowered)
        # 同分时偏向靠后的句子：标题/摘要之后往往是正文
        scored.append((hits, index, sentence))
    scored.sort(key=lambda item: (-item[0], -item[1]))
    best = scored[0]
    return best[2] if best[0] > 0 else candidates[0]


def _extractive(question: str, hits: list[dict[str, Any]], terms: list[str]) -> tuple[str, list[dict[str, Any]]]:
    """摘句：从命中的块里挑信息量最高的一句，拼成「根据《标题》：……」。"""
    lines: list[str] = []
    citations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for hit in hits[:TOP_CHUNKS]:
        quote = _best_sentence(str(hit["text"]), terms)
        if not quote or quote in seen:
            continue
        seen.add(quote)
        index = len(citations) + 1
        citations.append(
            {
                "index": index,
                "doc_id": hit["doc_id"],
                "doc_title": hit["doc_title"],
                "chunk_id": hit["chunk_id"],
                "ordinal": hit["ordinal"],
                "quote": quote[:300],
                "score": round(float(hit["score"]), 3),
            }
        )
        lines.append(f"《{hit['doc_title']}》里提到：{quote}")
        if len("\n".join(lines)) >= ANSWER_MAX_CHARS:
            break
    answer = "\n".join(lines)[:ANSWER_MAX_CHARS]
    return answer, citations


_ASK_SYSTEM = """你在回答商家关于自己上传资料的问题。只能用【资料】里的内容回答，不要编造。
输出 JSON：{"answer": "3 句以内的中文答案，引用处写 [1] [2]", "used": [1, 2]}
规则：
1. 只能引用给定的编号；没有依据就说「资料里没有写这件事」。
2. 不要写「根据资料」这类空话，直接说结论。
3. 数字必须来自资料，不要自己算。"""


def _llm_answer(question: str, citations: list[dict[str, Any]], llm: Any) -> tuple[str | None, str]:
    blocks = "\n".join(f"[{item['index']}] 《{item['doc_title']}》：{item['quote']}" for item in citations)
    messages = [
        {"role": "system", "content": _ASK_SYSTEM},
        {"role": "user", "content": f"【资料】\n{blocks}\n\n【问题】{question}"},
    ]
    try:
        data = llm.chat_json(messages, max_tokens=400)
    except Exception as exc:  # noqa: BLE001 - 模型失败必须能退回摘句
        return None, f"模型不可用（{type(exc).__name__}），已退回摘句"
    text = str(data.get("answer") or "").strip()
    if not text or len(text) > ANSWER_MAX_CHARS:
        return None, "模型答案为空或过长，已退回摘句"
    used = data.get("used") or []
    allowed = {item["index"] for item in citations}
    cited = {int(value) for value in used if isinstance(value, (int, float)) and int(value) in allowed}
    if not cited:
        return None, "模型没有引用任何检索到的段落，已退回摘句"
    return text, ""


def ask(
    db_path: str,
    question: str,
    *,
    evidence_ids: list[str] | None = None,
    llm: Any = None,
    doc_id: str | None = None,
    limit: int = TOP_CHUNKS,
) -> dict[str, Any]:
    """带引用的问答。没检索到任何块时返回 `not_found`，不猜。"""
    text = (question or "").strip()
    if not text:
        raise ValueError("问题不能为空")
    if len(text) > MAX_QUESTION:
        raise ValueError(f"问题太长（{len(text)} 字），请控制在 {MAX_QUESTION} 字以内")
    terms = terms_of(text)
    hits = store.search_kb_chunks(db_path, terms, limit=max(limit, TOP_CHUNKS), doc_id=doc_id)
    if not hits:
        return {
            "status": "not_found",
            "question": text,
            "answer": "知识库里没有找到相关内容。可以先在「知识库」上传尺码表、售后政策、成分说明这类资料。",
            "citations": [],
            "source": "rules",
            "terms": terms,
            "note": "",
        }
    answer, citations = _extractive(text, hits, terms)
    source = "rules"
    note = ""
    if llm is None and runtime.llm_active() == "real":
        try:
            from app.core.llm import get_client

            llm = get_client()
        except Exception:  # noqa: BLE001 - 没配好就当没有模型
            llm = None
    if llm is not None:
        refined, reason = _llm_answer(text, citations, llm)
        if refined:
            answer, source = refined, "llm"
        else:
            note = reason
    return {
        "status": "answered",
        "question": text,
        "answer": answer,
        "citations": citations,
        "source": source,
        "terms": terms,
        "evidence_ids": list(evidence_ids or []),
        "note": note,
    }
