"""PDF text extraction with exact bounding boxes (PRD §3.2, PyMuPDF).

Extracts text blocks together with bbox, representative font size/name, bold
flag, and inferred alignment. Images and vector graphics are inventoried but
never modified — the builder leaves them untouched.
"""

from dataclasses import dataclass, field

import pymupdf

ALIGN_LEFT = "left"
ALIGN_CENTER = "center"
ALIGN_RIGHT = "right"


@dataclass
class TextBlock:
    index: int
    bbox: tuple[float, float, float, float]  # x0, y0, x1, y1
    text: str
    font_size: float
    font_name: str
    is_bold: bool
    align: str
    line_count: int

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]


@dataclass
class PageExtraction:
    page_number: int  # 1-based
    width: float
    height: float
    blocks: list[TextBlock] = field(default_factory=list)
    image_count: int = 0

    @property
    def has_text(self) -> bool:
        return bool(self.blocks)


def _infer_align(bbox: pymupdf.Rect, page_width: float) -> str:
    cx = (bbox.x0 + bbox.x1) / 2
    if bbox.x0 > page_width * 0.15 and abs(cx - page_width / 2) <= page_width * 0.05:
        return ALIGN_CENTER
    if bbox.x1 >= page_width * 0.92 and bbox.x0 > page_width * 0.3:
        return ALIGN_RIGHT
    return ALIGN_LEFT


def extract_page(page: pymupdf.Page) -> PageExtraction:
    """Extract text blocks from one page; leaves the page unmodified."""
    data = page.get_text("dict")
    extraction = PageExtraction(
        page_number=page.number + 1,
        width=page.rect.width,
        height=page.rect.height,
        image_count=len(page.get_images(full=True)),
    )

    for block_index, block in enumerate(data["blocks"]):
        if block.get("type") != 0:  # 1 = image block; skipped by design
            continue

        lines = [
            line for line in block.get("lines", []) if line.get("spans")
        ]
        if not lines:
            continue

        spans = [span for line in lines for span in line["spans"]]
        text = "\n".join(
            "".join(span["text"] for span in line["spans"]) for line in lines
        )
        if not text.strip():
            continue

        # Representative span = largest area (headline vs footnote mixtures).
        main = max(spans, key=lambda s: (s["bbox"][2] - s["bbox"][0]) * s["size"])
        bbox = pymupdf.Rect(block["bbox"])

        extraction.blocks.append(
            TextBlock(
                index=block_index,
                bbox=(bbox.x0, bbox.y0, bbox.x1, bbox.y1),
                text=text,
                font_size=round(float(main["size"]), 2),
                font_name=str(main.get("font", "")),
                is_bold=bool(main.get("flags", 0) & 16)
                or "bold" in str(main.get("font", "")).lower(),
                align=_infer_align(bbox, page.rect.width),
                line_count=len(lines),
            )
        )

    return extraction


def extract_document(path: str) -> list[PageExtraction]:
    """Extract all pages of a PDF; caller must close nothing (doc is local)."""
    with pymupdf.open(path) as doc:
        return [extract_page(page) for page in doc]
