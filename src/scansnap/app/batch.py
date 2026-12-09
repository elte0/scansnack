"""Shared helpers for batch-to-PDF watch modes."""

from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path

from ..core.model import Sheet
from ..core.pdf import jpegs_to_pdf


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def pdf_path(out: Path, when: dt.datetime) -> Path:
    """A free ``scan-YYYY-MM-DD_HH.MM.SS.pdf`` name in ``out`` (``-2``, ``-3`` … on collision)."""
    stem = f"scan-{when:%Y-%m-%d_%H.%M.%S}"
    path = out / f"{stem}.pdf"
    n = 2
    while path.exists():
        path = out / f"{stem}-{n}.pdf"
        n += 1
    return path


def save_pdf(sheets: list[Sheet], out: Path, *, when: dt.datetime | None = None) -> Path:
    """Writes all pages as one PDF, atomically (temp file + rename). Returns the file name."""
    out.mkdir(parents=True, exist_ok=True)
    pages: list[bytes] = []
    dpis: list[int] = []
    for sheet in sheets:
        pages.append(sheet.front)
        dpis.append(sheet.info.dpi_x if sheet.info else 300)
        if sheet.back is not None:
            pages.append(sheet.back)
            dpis.append(sheet.info.dpi_x if sheet.info else 300)
    data = jpegs_to_pdf(pages, dpis)
    path = pdf_path(out, when or dt.datetime.now())
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path
