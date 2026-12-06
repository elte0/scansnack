"""``scansnap ix500``: how a scan is stored (folder of JPEGs or one PDF)."""

from __future__ import annotations

from pathlib import Path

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
    assert summary.startswith("2 sheet(s)")


def test_pdf_writes_nothing_without_sheets(tmp_path: Path) -> None:
    assert _store(iter([]), tmp_path, "pdf", 300).startswith("0 sheet(s)")
    assert list(tmp_path.iterdir()) == []
