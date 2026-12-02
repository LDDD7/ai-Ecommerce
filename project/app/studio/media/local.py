"""本地生图（P1 默认 provider）：PIL 合成，0 成本、确定性、可离线测试。

设计约束（不是审美偏好）：
- **确定性**：同一个 `ImageSpec` 必须画出同一张图（像素级），否则质检分和回归测试都会飘。
- **可复核**：返回的 `meta` 是画的时候量出来的（文字占比、有没有尺码表/水印、场景），
  质检拿这些值反推问题码，而不是相信 provider 自报。
- **不越界**：只画主图，不做视频、不做 OCR、不读数据库——商品信息由调用方传进来。

画风刻意保持「可识别的示意」：真实照片不该由这里伪造，但形状、文字块、尺码表、水印
都画得出来，质检和演示才有意义。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from app.studio.media.base import ImageResult, ImageSpec, MediaError

FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

SCENE_MARKS = {"纯白底": "plain", "室内": "room", "居家": "home", "度假": "beach", "街拍": "street"}


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _rgb(color: str, fallback: tuple[int, int, int] = (138, 111, 95)) -> tuple[int, int, int]:
    text = (color or "").strip().lstrip("#")
    if len(text) == 6:
        try:
            return tuple(int(text[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
        except ValueError:
            pass
    return fallback


def _background(img: Image.Image, draw: ImageDraw.ImageDraw, scene: str, color: str) -> None:
    size = img.size[0]
    mark = SCENE_MARKS.get(scene, "plain")
    base = _rgb(color)
    top = tuple(min(255, int(c * 0.35 + 235)) for c in base)
    bottom = tuple(max(0, int(c * 0.35 + 205)) for c in base)
    for y in range(size):
        ratio = y / max(1, size - 1)
        row = tuple(int(top[i] + (bottom[i] - top[i]) * ratio) for i in range(3))
        draw.line([(0, y), (size, y)], fill=row)

    if mark == "room":
        floor = int(size * 0.74)
        draw.rectangle([0, floor, size, size], fill=tuple(max(0, int(c * 0.55 + 120)) for c in base))
        draw.line([(0, floor), (size, floor)], fill=(255, 255, 255), width=3)
    elif mark == "home":
        floor = int(size * 0.7)
        draw.rectangle([0, floor, size, size], fill=(226, 214, 198))
        draw.rounded_rectangle([size * 0.02, floor - 120, size * 0.3, floor], radius=18, fill=(196, 178, 158))
        draw.rectangle([size * 0.86, floor - 150, size * 0.9, floor - 40], fill=(120, 96, 70))
        draw.ellipse([size * 0.84, floor - 190, size * 0.92, floor - 110], fill=(122, 158, 112))
    elif mark == "beach":
        draw.ellipse([size * 0.74, size * 0.06, size * 0.9, size * 0.22], fill=(250, 208, 120))
        draw.rectangle([0, int(size * 0.5), size, int(size * 0.62)], fill=(126, 182, 204))
        draw.rectangle([0, int(size * 0.62), size, size], fill=(235, 214, 170))
    elif mark == "street":
        for index, x in enumerate((0.04, 0.26, 0.52, 0.78)):
            width = size * (0.18 if index % 2 else 0.14)
            height = size * (0.34 if index % 2 else 0.46)
            draw.rectangle(
                [size * x, size * 0.62 - height, size * x + width, size * 0.62],
                fill=(205 + index * 4, 200 + index * 3, 196 + index * 2),
            )
        draw.rectangle([0, int(size * 0.62), size, size], fill=(214, 210, 204))
        draw.line([(0, int(size * 0.8)), (size, int(size * 0.8))], fill=(255, 255, 255), width=4)


def _product(draw: ImageDraw.ImageDraw, color: str, *, size: int) -> None:
    """一件连衣裙的示意图：头、颈、肩、裙身、手臂、腿、地面阴影。"""
    dress = _rgb(color)
    dark = tuple(max(0, int(c * 0.72)) for c in dress)
    skin = (236, 200, 178)
    cx = int(size * 0.56)
    top = int(size * 0.24)
    waist = int(size * 0.56)
    hem = int(size * 0.86)

    draw.ellipse([cx - 58, top - 10, cx + 58, top + 106], fill=skin)
    draw.rectangle([cx - 14, top + 96, cx + 14, top + 132], fill=skin)
    draw.polygon(
        [
            (cx - 96, top + 128),
            (cx + 96, top + 128),
            (cx + 78, waist),
            (cx + 118, hem),
            (cx - 118, hem),
            (cx - 78, waist),
        ],
        fill=dress,
    )
    draw.polygon([(cx - 96, top + 130), (cx - 118, top + 250), (cx - 84, top + 262), (cx - 74, top + 150)], fill=dress)
    draw.polygon([(cx + 96, top + 130), (cx + 118, top + 250), (cx + 84, top + 262), (cx + 74, top + 150)], fill=dress)
    draw.polygon([(cx - 40, hem - 6), (cx - 10, hem - 6), (cx - 12, size * 0.96), (cx - 42, size * 0.96)], fill=skin)
    draw.polygon([(cx + 10, hem - 6), (cx + 40, hem - 6), (cx + 42, size * 0.96), (cx + 12, size * 0.96)], fill=skin)
    draw.ellipse([cx - 120, size * 0.95, cx + 120, size * 0.985], fill=(226, 220, 210))
    draw.line([(cx - 78, waist), (cx + 78, waist)], fill=dark, width=4)


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for char in str(text):
        trial = current + char
        if draw.textlength(trial, font=font) <= max_w:
            current = trial
        else:
            if current:
                lines.append(current)
            current = char
    if current:
        lines.append(current)
    return lines or [""]


def _text_blocks(
    draw: ImageDraw.ImageDraw, texts: tuple[str, ...], *, size: int, budget: float
) -> tuple[list[tuple[int, int, int, int, list[str], ImageFont.FreeTypeFont]], float]:
    """从上往下排文字，挑「放得下且不超预算」的最大字号。返回 (块, 实测占比)。"""
    max_w = int(size * 0.46)
    for px in (72, 64, 56, 48, 42, 36, 30, 26):
        font = _font(px)
        boxes: list[tuple[int, int, int, int, list[str], ImageFont.FreeTypeFont]] = []
        total = 0
        y = int(size * 0.05)
        fits = True
        for text in texts[:4]:
            lines = _wrap(draw, text, font, max_w)
            width = int(max(draw.textlength(line, font=font) for line in lines)) + 36
            height = len(lines) * (px + 12) + 20
            if y + height > size * 0.62:
                fits = False
                break
            boxes.append((int(size * 0.04), y, width, height, lines, font))
            total += width * height
            y += height + 10
        coverage = total / float(size * size)
        if fits and coverage <= budget and boxes:
            return boxes, coverage
    # 极端情况：字号最小也放不下，只保留第一条
    if not texts:
        return [], 0.0
    font = _font(26)
    lines = _wrap(draw, texts[0], font, max_w)
    width = int(max(draw.textlength(line, font=font) for line in lines)) + 36
    height = len(lines) * 38 + 20
    box = (int(size * 0.04), int(size * 0.05), width, height, lines, font)
    return [box], width * height / float(size * size)


def _draw_text_blocks(draw: ImageDraw.ImageDraw, boxes: list[tuple[int, int, int, int, list[str], ImageFont.FreeTypeFont]]) -> None:
    for x, y, width, height, lines, font in boxes:
        draw.rectangle([x, y, x + width, y + height], fill=(255, 255, 255))
        offset = y + 10
        for line in lines:
            draw.text((x + 18, offset), line, font=font, fill=(28, 28, 30))
            offset += int(font.size) + 12


def _size_chart(draw: ImageDraw.ImageDraw, *, size: int) -> None:
    # 放右上角：那里是空白区，压在模特身上会显得像「贴纸」（第一版就是压在裙子上）。
    left = int(size * 0.68)
    top = int(size * 0.05)
    width = int(size * 0.28)
    height = int(size * 0.34)
    draw.rectangle([left, top, left + width, top + height], fill=(255, 255, 255), outline=(60, 60, 62), width=3)
    title_font = _font(26)
    row_font = _font(20)
    draw.text((left + 14, top + 10), "尺码表", font=title_font, fill=(28, 28, 30))
    for index, (label, chest) in enumerate((("S", 84), ("M", 88), ("L", 92), ("XL", 96))):
        y = top + 46 + index * int(height * 0.2)
        draw.line([(left + 8, y - 6), (left + width - 8, y - 6)], fill=(200, 200, 200), width=1)
        draw.text((left + 16, y), f"{label} 胸围{chest}", font=row_font, fill=(60, 60, 62))


def _watermark(img: Image.Image, *, size: int) -> None:
    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = _font(64)
    draw.text((int(size * 0.45), int(size * 0.82)), "SAMPLE", font=font, fill=(255, 255, 255, 110))
    merged = Image.alpha_composite(img.convert("RGBA"), overlay)
    img.paste(merged.convert("RGB"))


class LocalProvider:
    """PIL 合成。确定性、无网络、无 key。"""

    name = "local"

    def available(self) -> tuple[bool, str]:
        return True, "本地合成（PIL），确定性、0 成本"

    def generate(self, spec: ImageSpec, *, out_path: str | Path) -> ImageResult:
        size = int(spec.size or 800)
        if not 400 <= size <= 1600:
            raise MediaError(f"尺寸不合法：{size}（允许 400~1600）")
        path = Path(out_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        img = Image.new("RGB", (size, size), (250, 250, 252))
        draw = ImageDraw.Draw(img)
        _background(img, draw, spec.scene, spec.color)
        draw = ImageDraw.Draw(img)
        _product(draw, spec.color, size=size)

        boxes, coverage = _text_blocks(draw, tuple(spec.texts), size=size, budget=float(spec.target_coverage))
        _draw_text_blocks(draw, boxes)
        if spec.size_chart:
            _size_chart(draw, size=size)
        if spec.watermark:
            _watermark(img, size=size)

        img.save(path, format="PNG", optimize=False)

        meta: dict[str, Any] = {
            "text_coverage": round(coverage, 4),
            "texts": list(spec.texts),
            "has_size_chart": bool(spec.size_chart),
            "has_watermark": bool(spec.watermark),
            "has_model": True,
            "scene": spec.scene,
            "color": spec.color,
            "target_coverage": float(spec.target_coverage),
        }
        return ImageResult(path=str(path), width=size, height=size, provider=self.name, meta=meta)
