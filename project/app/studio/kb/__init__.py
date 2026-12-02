"""知识库：读文件 → 切块 → 入库 → 带引用问答。

对外只暴露四个名字，掩盖内部三个模块的分工：

- `ingest_document` / `ingest_url`：入库，返回文档信息（含块数）。
- `ask`：问答，返回答案 + 引用（引用一定落在真实块上）。
- `KbError`：所有「这份文件读不了」的失败都抛它，消息直接给用户看。
"""

from app.studio.kb.chunk import CHUNK_OVERLAP, CHUNK_SIZE, Chunk, split_text
from app.studio.kb.extract import (
    MAX_BYTES,
    MAX_PDF_PAGES,
    ExtractResult,
    KbError,
    detect_type,
    extract_document,
    extract_url,
)
from app.studio.kb.service import ask, ingest_document, ingest_url, terms_of

__all__ = [
    "CHUNK_OVERLAP",
    "CHUNK_SIZE",
    "Chunk",
    "ExtractResult",
    "KbError",
    "MAX_BYTES",
    "MAX_PDF_PAGES",
    "ask",
    "detect_type",
    "extract_document",
    "extract_url",
    "ingest_document",
    "ingest_url",
    "split_text",
    "terms_of",
]
