"""Render Myanmar Unicode into the original bounding boxes (PRD §3.2).

Pipeline per page:
  1. Redact ONLY the text blocks that have translations (images and vector
     graphics are explicitly preserved).
  2. Wrap + Auto Font-Scaling: shrink from the original size in −0.5 pt steps
     (floor: max(6 pt, 60% of original)) until every line fits the box.
  3. Draw line-by-line with the bundled Myanmar Unicode font.

Shaping: MuPDF (embedded in PyMuPDF) performs HarfBuzz-based complex-script
shaping, so Myanmar stacking, ligatures, and reordered vowels render correctly
— verified by the shaping spike in tests (D3 decision, PRD §12).
"""

from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

FONT_DIR = Path(__file__).resolve().parents[2] / "fonts"

FONT_FILES = {
    "noto": {
        False: FONT_DIR / "NotoSansMyanmar-Regular.ttf",
        True: FONT_DIR / "NotoSansMyanmar-Bold.ttf",
    },
    "padauk": {
        False: FONT_DIR / "Padauk-Regular.ttf",
        True: FONT_DIR / "Padauk-Bold.ttf",
    },
}

# Internal font resource names (must be unique per page resource dict).
_FONT_RES = {"noto": ("nsmr", "nsmb"), "padauk": ("pdkr", "pdbk")}

SHRINK_STEP = 0.5
BOX_PADDING = 1.0  # pt of breathing room on each side

# Line-box model for Myanmar text. The font's declared vertical metrics span
# ~2.18 em (room for stacked marks), which is too generous for line spacing —
# real Myanmar typesetting uses ~1.5 em line height with ~1.15 em visual
# ascent, plus 0.5 em reserved below the baseline for descender ink.
LINE_H_FACTOR = 1.5
VISUAL_ASCENT = 1.15
INK_BELOW = 0.5
# Total vertical need for n lines: (n-1) line advances + first-line ascent +
# below-baseline ink = n*LINE_H_FACTOR + FIT_SLACK (per size unit).
FIT_SLACK = VISUAL_ASCENT + INK_BELOW - LINE_H_FACTOR  # = 0.15


@dataclass
class BlockResult:
    page: int
    block: int
    font_size: float
    line_count: int
    truncated: bool = False


@dataclass
class BuildReport:
    results: list[BlockResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _load_fonts(family: str) -> dict[bool, pymupdf.Font]:
    files = FONT_FILES[family]
    return {bold: pymupdf.Font(fontfile=str(path)) for bold, path in files.items()}


def _wrap(text: str, font: pymupdf.Font, size: float, max_width: float) -> list[str]:
    """Greedy word wrap; over-long words hard-break by character.

    Myanmar has no spaces between words — phrase spaces (when present) are
    used, otherwise character-level breaking keeps text inside the box.
    """
    lines: list[str] = []
    for paragraph in text.split("\n"):
        words = paragraph.split(" ")
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip() if current else word
            if font.text_length(candidate, fontsize=size) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            # Word alone still too wide → hard break by characters.
            piece = ""
            for ch in word:
                if font.text_length(piece + ch, fontsize=size) <= max_width:
                    piece += ch
                else:
                    if piece:
                        lines.append(piece)
                    piece = ch
            current = piece
        if current:
            lines.append(current)
        if not paragraph.strip():
            lines.append("")
    return lines or [""]


def _fit_text(
    text: str,
    font: pymupdf.Font,
    box_width: float,
    box_height: float,
    original_size: float,
) -> tuple[float, list[str], bool]:
    """Auto font-scaling: return (size, lines, truncated)."""
    inner_w = max(1.0, box_width - 2 * BOX_PADDING)
    inner_h = max(1.0, box_height - 2 * BOX_PADDING)
    floor = max(6.0, original_size * 0.6)

    size = original_size
    while size > floor:
        lines = _wrap(text, font, size, inner_w)
        total_h = (len(lines) * LINE_H_FACTOR + FIT_SLACK) * size
        if total_h <= inner_h:
            return size, lines, False
        size -= SHRINK_STEP

    # Floor reached: re-check at the exact floor (0.5 steps may skip it),
    # otherwise truncate lines to the available height (PRD §3.2).
    size = floor
    lines = _wrap(text, font, size, inner_w)
    total_h = (len(lines) * LINE_H_FACTOR + FIT_SLACK) * size
    if total_h <= inner_h:
        return size, lines, False
    max_lines = max(
        1, int((inner_h - FIT_SLACK * size) / (LINE_H_FACTOR * size))
    )
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and font.text_length(last + "…", fontsize=size) > inner_w:
            last = last[:-1]
        lines[-1] = last + "…"
        return size, lines, True
    return size, lines, True  # height still over at floor → caller logs


def build_pdf(
    src_path: str,
    dst_path: str,
    translations: dict[int, dict[int, str]],
    *,
    family: str = "noto",
) -> BuildReport:
    """Write a translated copy of `src_path` to `dst_path`.

    translations: {page_number_1_based: {block_index: myanmar_text}}
    Blocks without a translation keep their original text untouched.
    """
    if family not in FONT_FILES:
        raise ValueError(f"Unknown font family: {family!r} (use noto|padauk)")

    fonts = _load_fonts(family)
    regular_res, bold_res = _FONT_RES[family]
    report = BuildReport()

    with pymupdf.open(src_path) as src:
        for page in src:
            page_no = page.number + 1
            page_translations = translations.get(page_no, {})
            if not page_translations:
                continue

            # Inventory blocks by index from a fresh extraction of THIS page.
            from app.services.pdf_extractor import extract_page

            extraction = extract_page(page)
            blocks = {b.index: b for b in extraction.blocks}

            # 1. Redact only translated blocks; keep images/graphics intact.
            for block_index in page_translations:
                block = blocks.get(block_index)
                if block is None:
                    report.warnings.append(
                        f"page {page_no}: block {block_index} not found; skipped"
                    )
                    continue
                page.add_redact_annot(pymupdf.Rect(block.bbox), fill=None)
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_NONE,
                graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            )

            # 2. Draw translations with auto font-scaling.
            for block_index, myanmar in page_translations.items():
                block = blocks.get(block_index)
                if block is None:
                    continue
                if not myanmar.strip():
                    continue  # redacted-only: remove original, draw nothing

                font = fonts[block.is_bold]
                res_name = bold_res if block.is_bold else regular_res
                page.insert_font(
                    fontname=res_name, fontfile=str(FONT_FILES[family][block.is_bold])
                )

                size, lines, truncated = _fit_text(
                    myanmar,
                    font,
                    block.width,
                    block.height,
                    block.font_size,
                )
                if truncated:
                    report.warnings.append(
                        f"page {page_no}: block {block_index} truncated at "
                        f"{size:.1f} pt floor"
                    )

                x0, y0, x1, y1 = block.bbox
                inner_w = block.width - 2 * BOX_PADDING
                line_h = LINE_H_FACTOR * size
                total_h = (len(lines) * LINE_H_FACTOR + FIT_SLACK) * size
                offset = max(0.0, (block.height - total_h) / 2)
                baseline = y0 + offset + BOX_PADDING + VISUAL_ASCENT * size

                for i, line in enumerate(lines):
                    if not line:
                        continue
                    line_w = font.text_length(line, fontsize=size)
                    if block.align == "center":
                        x = x0 + (block.width - line_w) / 2
                    elif block.align == "right":
                        x = x1 - BOX_PADDING - line_w
                    else:
                        x = x0 + BOX_PADDING
                    page.insert_text(
                        pymupdf.Point(x, baseline + i * line_h),
                        line,
                        fontname=res_name,
                        fontsize=size,
                        color=(0, 0, 0),
                    )

                report.results.append(
                    BlockResult(
                        page=page_no,
                        block=block_index,
                        font_size=size,
                        line_count=len(lines),
                        truncated=truncated,
                    )
                )

        src.save(dst_path, garbage=3, deflate=True)

    return report
