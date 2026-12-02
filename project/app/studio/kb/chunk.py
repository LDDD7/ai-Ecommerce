"""把长文本切成可检索的小块。

切法很朴素，但两个细节决定了检索质量：

1. **按段落优先、句子兜底**：先尽量在空行处切，切不动再按句号/问号/分号切，
   最后才硬切——这样一块里通常是一个完整意思，而不是半句话。
2. **相邻块留重叠**：默认 80 字重叠，避免「答案正好被切在缝上」时两边都检索不到。

块大小 400 字左右是权衡：太小则上下文不够、问答时答非所问；太大则一块里混着
好几个主题，命中率下降。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CHUNK_SIZE = 400
CHUNK_OVERLAP = 80
MIN_CHUNK_CHARS = 30
MAX_CHUNKS = 2000

_SENTENCE = re.compile(r"(?<=[。！？；!?;\.])\s*")


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    text: str

    @property
    def tokens(self) -> int:
        """粗估 token：中文约 1 字 0.6 token，这里用 2 字 1 token 保守估。"""
        return max(1, len(self.text) // 2)


def _split_paragraphs(text: str) -> list[str]:
    parts = [piece.strip() for piece in re.split(r"\n\s*\n", text)]
    return [piece for piece in parts if piece]


def _split_sentences(paragraph: str) -> list[str]:
    pieces = [piece.strip() for piece in _SENTENCE.split(paragraph)]
    return [piece for piece in pieces if piece]


def _pack(units: list[str], *, size: int, overlap: int) -> list[str]:
    """把句子/段落装进不超过 size 的块，块间保留 overlap 个字符的重叠。"""
    chunks: list[str] = []
    buffer = ""
    for unit in units:
        if len(unit) > size:
            # 单句就超长：先冲掉缓冲，再硬切这一句
            if buffer.strip():
                chunks.append(buffer.strip())
                buffer = ""
            step = max(1, size - overlap)
            for start in range(0, len(unit), step):
                piece = unit[start : start + size].strip()
                if piece:
                    chunks.append(piece)
            continue
        candidate = f"{buffer}\n{unit}" if buffer else unit
        if len(candidate) <= size:
            buffer = candidate
            continue
        chunks.append(buffer.strip())
        tail = buffer[-overlap:] if overlap > 0 and len(buffer) > overlap else ""
        buffer = (tail + "\n" + unit).strip() if tail else unit
    if buffer.strip():
        chunks.append(buffer.strip())
    return chunks


def split_text(text: str, *, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[Chunk]:
    """切块入口。空文本返回空列表；过短的碎块并入上一块。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if size < 100:
        raise ValueError("块大小至少 100 字")
    if overlap < 0 or overlap >= size:
        raise ValueError("重叠必须小于块大小")

    units: list[str] = []
    for paragraph in _split_paragraphs(cleaned):
        if len(paragraph) <= size:
            units.append(paragraph)
        else:
            units.extend(_split_sentences(paragraph))

    pieces = _pack(units, size=size, overlap=overlap)
    merged: list[str] = []
    for piece in pieces:
        if merged and len(piece) < MIN_CHUNK_CHARS:
            merged[-1] = f"{merged[-1]}\n{piece}"
        else:
            merged.append(piece)
    return [Chunk(ordinal=index, text=piece) for index, piece in enumerate(merged[:MAX_CHUNKS])]
