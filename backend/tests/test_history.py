"""History API tests (PRD §7.3, AC-4.1–4.4)."""

import uuid
from pathlib import Path

from app.config import settings
from app.database import AsyncSessionLocal
from app.models import BookHistory


async def _upload(client, make_text_pdf, tmp_path, name):
    path = make_text_pdf(tmp_path / f"{name}.pdf", ["Some text."])
    data = Path(path).read_bytes()
    resp = await client.post(
        "/api/translate/upload", files={"file": (f"{name}.pdf", data, "application/pdf")}
    )
    assert resp.status_code == 201
    return uuid.UUID(str(resp.json()["book_id"]))


async def test_history_lists_newest_first_with_search_and_pagination(
    client, make_text_pdf, tmp_path
):
    alpha1 = await _upload(client, make_text_pdf, tmp_path, "alpha-one")
    await _upload(client, make_text_pdf, tmp_path, "beta-report")
    alpha2 = await _upload(client, make_text_pdf, tmp_path, "alpha-two")

    # AC-4.1: newest first with page counts / status / date.
    resp = await client.get("/api/history")
    body = resp.json()
    assert body["total"] == 3
    ids = [item["id"] for item in body["items"]]
    assert ids[0] == str(alpha2)  # created last → listed first
    assert ids[-1] == str(alpha1)
    first = body["items"][0]
    for key in (
        "original_filename",
        "total_pages",
        "completed_pages",
        "status",
        "created_at",
        "used_providers",
    ):
        assert key in first

    # AC-4.2: case-insensitive substring search.
    search = await client.get("/api/history", params={"search": "ALPHA"})
    assert search.json()["total"] == 2
    none = await client.get("/api/history", params={"search": "zzz"})
    assert none.json()["total"] == 0

    # Pagination: page_size slices without changing the total.
    page = await client.get("/api/history", params={"page": 1, "page_size": 2})
    assert len(page.json()["items"]) == 2
    assert page.json()["total"] == 3


async def test_history_detail_and_404(client, make_text_pdf, tmp_path):
    book_id = await _upload(client, make_text_pdf, tmp_path, "detail")
    resp = await client.get(f"/api/history/{book_id}")
    assert resp.status_code == 200
    assert resp.json()["id"] == str(book_id)

    missing = await client.get(f"/api/history/{uuid.uuid4()}")
    assert missing.status_code == 404


async def test_preview_and_download_then_404_after_delete(
    client, make_text_pdf, tmp_path
):
    book_id = await _upload(client, make_text_pdf, tmp_path, "readme")
    src_path = Path(settings.pdf_dir) / "uploads" / f"{book_id}_readme.pdf"
    dst_path = Path(settings.pdf_dir) / f"translated/{book_id}_readme_mm.pdf"
    assert src_path.is_file()

    # No translation yet → 404, not a broken stream (AC-4.3).
    assert (await client.get(f"/api/history/{book_id}/preview")).status_code == 404

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_bytes(b"%PDF-1.4 fake")
    # Crash leftover from an in-progress rebuild must not survive delete.
    stale_tmp = dst_path.with_name(dst_path.name + ".tmp")
    stale_tmp.write_bytes(b"half-built")

    preview = await client.get(f"/api/history/{book_id}/preview")
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "application/pdf"
    assert "inline" in preview.headers["content-disposition"]

    # AC-3.4: attachment named [Original_File_Name]_mm.pdf.
    download = await client.get(f"/api/history/{book_id}/download")
    assert download.status_code == 200
    assert 'filename="readme_mm.pdf"' in download.headers["content-disposition"]
    assert "attachment" in download.headers["content-disposition"]

    # Delete removes DB row AND files (PRD §3.4; row last).
    delete = await client.delete(f"/api/history/{book_id}")
    assert delete.status_code == 204
    assert not src_path.exists()
    assert not dst_path.exists()
    assert not stale_tmp.exists()  # rebuild temp cleaned up too

    assert (await client.get(f"/api/history/{book_id}")).status_code == 404
    assert (await client.get(f"/api/history/{book_id}/preview")).status_code == 404
    assert (await client.get(f"/api/history/{book_id}/download")).status_code == 404
    assert (await client.delete(f"/api/history/{book_id}")).status_code == 404

    async with AsyncSessionLocal() as session:
        assert await session.get(BookHistory, book_id) is None


async def test_delete_unknown_history_is_404(client):
    resp = await client.delete(f"/api/history/{uuid.uuid4()}")
    assert resp.status_code == 404
