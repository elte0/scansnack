"""``scansnap ix500``: how a scan is stored (folder of JPEGs or one PDF)."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw

from helpers import jpeg
from scansnap.app.ix500_cli import _store  # pyright: ignore[reportPrivateUsage]
from scansnap.core.model import Sheet

SHEETS = [Sheet(jpeg(80, 120, "white"), jpeg(80, 120, "gray"), None), Sheet(jpeg(80, 120, "white"), None, None)]


def test_jpg_writes_one_file_per_side(tmp_path: Path) -> None:
    summary = _store(iter(SHEETS), tmp_path, "jpg", 300)
    (folder,) = tmp_path.iterdir()
    assert sorted(f.name for f in folder.iterdir()) == ["page001_back.jpg", "page001_front.jpg", "page002_front.jpg"]
    assert summary.startswith("2 sheet(s)")


def test_pdf_writes_one_file_with_all_sides(tmp_path: Path) -> None:
    summary = _store(iter(SHEETS), tmp_path, "pdf", 300)
    (pdf,) = tmp_path.iterdir()
    data = pdf.read_bytes()
    assert pdf.suffix == ".pdf" and data.startswith(b"%PDF")
    assert data.count(b"/DCTDecode") == 3
    assert summary.startswith("3 page(s)")


def test_pdf_writes_nothing_without_sheets(tmp_path: Path) -> None:
    assert _store(iter([]), tmp_path, "pdf", 300).startswith("Nothing saved")
    assert list(tmp_path.iterdir()) == []


def _text_page() -> bytes:
    im = Image.new("RGB", (400, 600), "white")
    ImageDraw.Draw(im).rectangle((100, 100, 300, 300), fill="black")
    out = io.BytesIO()
    im.save(out, "JPEG")
    return out.getvalue()


def test_skip_blank_leaves_out_blank_sides(tmp_path: Path) -> None:
    sheets = [Sheet(_text_page(), jpeg(400, 600, "white"), None), Sheet(jpeg(400, 600, "white"), _text_page(), None)]
    summary = _store(iter(sheets), tmp_path, "pdf", 300, skip_blank=True)
    (pdf,) = tmp_path.iterdir()
    assert pdf.read_bytes().count(b"/DCTDecode") == 2
    assert summary.startswith("2 page(s)")
    _store(iter(sheets), tmp_path / "jpg", "jpg", 300, skip_blank=True)
    (folder,) = (tmp_path / "jpg").iterdir()
    assert sorted(f.name for f in folder.iterdir()) == ["page001_front.jpg", "page002_back.jpg"]


def test_prefix_goes_in_front_of_the_date(tmp_path: Path) -> None:
    _store(iter(SHEETS), tmp_path, "pdf", 300, prefix="Scan_")
    (pdf,) = tmp_path.iterdir()
    assert pdf.name.startswith("Scan_20") and pdf.suffix == ".pdf"
