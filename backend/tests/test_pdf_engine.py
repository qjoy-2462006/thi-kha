"""PDF engine tests — PRD P3 verification (AC-2.1 to AC-2.4, D3 shaping spike)."""

import pymupdf
import pytest

from app.services.pdf_builder import build_pdf
from app.services.pdf_extractor import extract_document

MM_TITLE = "အခန်း (၁) — မြန်မာ့သမိုင်း"
MM_SUBTITLE = "နိုင်ငံနှင့် လူမျိုးများအကြောင်းအနှစ်ချုပ်"
MM_BODY = (
    "မြန်မာနိုင်ငံသည် အရှေ့တောင်အာရှတွင် တည်ရှိပြီး သမိုင်းကြောင်း"
    "ရှည်လျားကာ ယဉ်ကျေးမှုများစွာ ရောနှောနေသည်။ ဤစာအုပ်တွင် "
    "မြေပြင်၊ လူမျိုးများနှင့် နိုင်ငံကို ဖွဲ့စည်းခဲ့သော ပုံပြင်များကို "
    "လေ့လာရန်ဖြစ်သည်။ ဗဟုသုတများ ဘယ်လိုကူးဆက်ခဲ့သည်ကို ဖတ်ရှုရမည်ဖြစ်သည်။"
)
MM_HEADING = "နိုင်ငံအဖြစ်မိတ်ဆက်ခြင်း"
MM_TITLE_SOURCE = "Chapter 1: The History of Myanmar"


@pytest.fixture
def sample_pdf(tmp_path) -> str:
    """2-page English PDF: text page (bold title, body, centered heading)
    + image-only page."""
    path = tmp_path / "sample_en.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_textbox(
        pymupdf.Rect(50, 50, 545, 110),
        f"{MM_TITLE_SOURCE}\nA short introduction to the country and its people.",
        fontsize=14,
    )
    page.insert_textbox(
        pymupdf.Rect(50, 130, 545, 320),
        "Myanmar is a country in Southeast Asia with a long and rich history. "
        "Its culture blends many traditions from the region, and its script "
        "has been used for writing for hundreds of years. This book explores "
        "the land, the people, and the stories that shaped the nation. "
        "Readers will discover how ideas travelled across borders and how "
        "everyday life changed over the centuries of kingdoms and colonies.",
        fontsize=10,
    )
    page.insert_textbox(
        pymupdf.Rect(100, 340, 495, 370),
        "INTRODUCTION TO THE NATION",
        fontsize=12,
        align=pymupdf.TEXT_ALIGN_CENTER,
    )

    page2 = doc.new_page(width=595, height=842)
    tmp = pymupdf.open()
    tmp_page = tmp.new_page(width=200, height=200)
    tmp_page.draw_rect(
        pymupdf.Rect(0, 0, 200, 200), color=(0.5, 0.5, 0.5), fill=(0.5, 0.5, 0.5)
    )
    page2.insert_image(pymupdf.Rect(50, 50, 450, 450), pixmap=tmp_page.get_pixmap())
    tmp.close()
    doc.save(str(path))
    doc.close()
    return str(path)


def _translations() -> dict[int, dict[int, str]]:
    return {
        1: {
            0: f"{MM_TITLE}\n{MM_SUBTITLE}",
            1: MM_BODY,
            2: MM_HEADING,
        }
    }


def test_extractor_reports_blocks_bboxes_and_alignment(sample_pdf):
    pages = extract_document(sample_pdf)

    assert len(pages) == 2
    page1, page2 = pages
    assert page1.has_text and not page2.has_text
    assert page2.image_count == 1

    assert len(page1.blocks) == 3
    sizes = [b.font_size for b in page1.blocks]
    assert sizes == [14.0, 10.0, 12.0]
    assert page1.blocks[2].align == "center"
    for block in page1.blocks:
        x0, y0, x1, y1 = block.bbox
        assert x1 > x0 and y1 > y0  # AC-2.1: valid bounding boxes
        assert block.text.strip()


def test_builder_preserves_page_count_and_images(sample_pdf, tmp_path):
    dst = str(tmp_path / "out.pdf")
    build_pdf(sample_pdf, dst, _translations())

    with pymupdf.open(dst) as out, pymupdf.open(sample_pdf) as src:
        assert out.page_count == src.page_count == 2  # AC-2.1
        assert len(out[1].get_images(full=True)) == 1  # image untouched


def test_builder_replaces_english_with_myanmar(sample_pdf, tmp_path):
    dst = str(tmp_path / "out.pdf")
    build_pdf(sample_pdf, dst, _translations())

    with pymupdf.open(dst) as out:
        text = out[0].get_text()
        assert MM_TITLE.split("\n")[0][:10] in text
        assert MM_BODY[:20] in text
        # Original text of translated blocks is redacted (AC-2.1).
        assert MM_TITLE_SOURCE not in text
        assert "INTRODUCTION TO THE NATION" not in text


def test_untranslated_block_keeps_original_text(sample_pdf, tmp_path):
    dst = str(tmp_path / "out.pdf")
    build_pdf(sample_pdf, dst, {1: {0: f"{MM_TITLE}\n{MM_SUBTITLE}"}})

    with pymupdf.open(dst) as out:
        text = out[0].get_text()
        assert MM_TITLE_SOURCE not in text  # block 0 translated
        assert "Myanmar is a country" in text  # block 1 untouched
        assert "INTRODUCTION TO THE NATION" in text  # block 2 untouched


def test_auto_font_scaling_shrinks_oversized_text(sample_pdf, tmp_path):
    dst = str(tmp_path / "out.pdf")
    long_text = MM_BODY * 4  # far more than the 10 pt box can hold
    report = build_pdf(sample_pdf, dst, {1: {1: long_text}})

    result = next(r for r in report.results if r.block == 1)
    # Shrunk below the original 10 pt but not below the 60% floor.
    assert 6.0 <= result.font_size < 10.0
    assert result.line_count >= 3


def test_absurdly_long_text_truncates_with_warning(sample_pdf, tmp_path):
    dst = str(tmp_path / "out.pdf")
    report = build_pdf(sample_pdf, dst, {1: {2: MM_BODY * 10}})

    result = next(r for r in report.results if r.block == 2)
    assert result.truncated
    assert any("truncated" in w for w in report.warnings)  # AC-2.4


def test_missing_block_index_is_reported_not_crashed(sample_pdf, tmp_path):
    dst = str(tmp_path / "out.pdf")
    report = build_pdf(sample_pdf, dst, {1: {99: "စာသား"}})

    assert any("block 99 not found" in w for w in report.warnings)  # AC-2.4
    import os

    assert os.path.exists(dst)


def test_builder_embeds_padauk_family(sample_pdf, tmp_path):
    """family=padauk renders with Padauk instead of the default Noto."""
    dst = str(tmp_path / "padauk.pdf")
    build_pdf(sample_pdf, dst, _translations(), family="padauk")

    doc = pymupdf.open(dst)
    fonts = [
        "|".join(str(part) for part in f)
        for page in doc
        for f in page.get_fonts()
    ]
    doc.close()
    assert any("Padauk" in f for f in fonts)
    assert not any("NotoSansMyanmar" in f for f in fonts)


def test_builder_rejects_unknown_family(sample_pdf, tmp_path):
    with pytest.raises(ValueError, match="Unknown font family"):
        build_pdf(sample_pdf, str(tmp_path / "bad.pdf"), {}, family="arial")
