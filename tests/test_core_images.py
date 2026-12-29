import io

import pytest
from PIL import Image, ImageDraw

from helpers import pixel
from scansnap.core.images import is_blank, paper_box, process, rotate, whiten
from scansnap.core.pdf import jpegs_to_pdf


def scan_like(
    w: int = 652,
    h: int = 922,
    box: tuple[int, int, int, int] = (20, 13, 640, 895),
    paper: int = 252,
    background: int = 238,
) -> Image.Image:
    """Synthetic scan as from the iX1500: light background, shadow edge, paper with text."""
    im = Image.new("L", (w, h), background)
    d = ImageDraw.Draw(im)
    x0, y0, x1, y1 = box
    d.rectangle((x0 - 3, y0 - 3, x1 + 2, y1 + 2), fill=225)  # shadow
    d.rectangle((x0, y0, x1 - 1, y1 - 1), fill=paper)
    for y in range(y0 + 40, y1 - 40, 24):  # text lines
        d.rectangle((x0 + 60, y, x1 - 60, y + 8), fill=30)
    return im.convert("RGB")


def jpeg_bytes(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def test_paper_box_finds_paper_despite_text() -> None:
    box = paper_box(scan_like())
    assert box is not None
    x0, y0, x1, y1 = box
    assert 20 <= x0 <= 28 and 13 <= y0 <= 21 and 632 <= x1 <= 640 and 887 <= y1 <= 895


def card_like(*, fill_at_end: bool = True, shadow: bool = True) -> Image.Image:
    """Synthetic scan of a playing card as from the iX1500: card as bright as the background, soft shadow
    on three sides, the rest of the scan area filled with flat gray."""
    im = Image.new("L", (652, 1100), 128)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, 651, 299), fill=235)
    if shadow:
        for i, v in enumerate((230, 228, 223, 216, 209, 199, 187)):
            o = 7 - i
            d.rectangle((230 - o, 20, 419 + o, 279 + o), fill=v)
    d.rectangle((230, 20, 419, 279), fill=236)
    d.rectangle((260, 55, 389, 240), fill=90)  # picture
    if not fill_at_end:
        im = im.transpose(Image.Transpose.ROTATE_180)
    return im.convert("RGB")


@pytest.mark.parametrize("scale", [1, 2, 4])
def test_paper_box_finds_card_by_its_shadow(scale: int) -> None:
    im = card_like()
    box = paper_box(im.resize((im.width * scale, im.height * scale)))
    assert box is not None
    for found, expected in zip(box, (230, 20, 420, 280), strict=True):
        assert abs(found / scale - expected) <= 3


def test_paper_box_finds_card_with_fill_at_the_start() -> None:
    box = paper_box(card_like(fill_at_end=False))
    assert box is not None
    for found, expected in zip(box, (232, 820, 422, 1080), strict=True):
        assert abs(found - expected) <= 3


def test_print_close_to_the_edge_is_not_cut_off() -> None:
    im = card_like()
    ImageDraw.Draw(im).rectangle((236, 26, 413, 240), fill=(90, 90, 90))  # picture 2 mm from the edge
    for page in (im, im.transpose(Image.Transpose.ROTATE_180)):
        box = paper_box(page)
        assert box is not None and 256 <= box[3] - box[1] <= 266


def test_print_without_shadow_is_not_taken_for_a_card() -> None:
    box = paper_box(card_like(shadow=False))
    assert box is not None
    x0, y0, x1, y1 = box
    assert (x0, y0, x1) == (0, 0, 652)  # only the gray fill is gone
    assert 290 <= y1 <= 300


def test_flat_gray_page_is_left_alone() -> None:
    assert paper_box(Image.new("RGB", (652, 1100), (128, 128, 128))) is None


def test_no_crop_without_contrast() -> None:
    assert paper_box(scan_like(paper=240, background=238)) is None


def test_process_crops_rotates_and_sets_dpi() -> None:
    out = Image.open(io.BytesIO(process(jpeg_bytes(scan_like()), 75)))
    assert 600 <= out.width <= 620 and 860 <= out.height <= 882
    assert out.info["dpi"] == (75, 75)


def test_process_without_crop_keeps_size() -> None:
    out = Image.open(io.BytesIO(process(jpeg_bytes(scan_like()), 75, crop=False)))
    assert out.size == (652, 922)


def test_rotate_90_clockwise() -> None:
    im = Image.new("RGB", (60, 30), "white")
    im.paste((255, 0, 0), (0, 0, 15, 15))  # red at the top left
    out = Image.open(io.BytesIO(rotate(jpeg_bytes(im), 90)))
    assert out.size == (30, 60)
    r, g, _ = pixel(out, (25, 5))  # clockwise → top right
    assert r > 200 and g < 80


def test_is_blank() -> None:
    empty = Image.new("L", (600, 800), 250)
    assert is_blank(jpeg_bytes(empty))
    text = empty.copy()
    ImageDraw.Draw(text).rectangle((100, 300, 400, 330), fill=20)
    assert not is_blank(jpeg_bytes(text))


def test_pdf_with_per_page_dpi() -> None:
    page = jpeg_bytes(Image.new("L", (300, 300), 255))
    pdf = jpegs_to_pdf([page, page], [300, 150])
    assert b"/MediaBox [0 0 72.00 72.00]" in pdf and b"/MediaBox [0 0 144.00 144.00]" in pdf


def test_whiten_makes_tinted_paper_white_and_keeps_text() -> None:
    im = Image.new("RGB", (400, 560), (246, 240, 222))  # yellowish paper
    ImageDraw.Draw(im).rectangle((60, 200, 340, 230), fill=(40, 40, 40))
    out = whiten(im)
    assert all(v >= 254 for v in pixel(out, (20, 20)))
    assert max(pixel(out, (200, 215))) < 60


def test_whiten_leaves_dark_images_alone() -> None:
    im = Image.new("RGB", (200, 200), (90, 120, 60))
    assert whiten(im).getpixel((10, 10)) == (90, 120, 60)
