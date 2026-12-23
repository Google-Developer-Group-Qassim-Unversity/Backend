"""Which way an uploaded magazine opens, judged from its pages (`app/services/magazine_direction.py`)."""

from PIL import Image, ImageDraw

from app.DB.schema import MagazineDirection
from app.services.magazine_direction import detect, edges

ARABIC = "مجلة قوقل لشهر ديسمبر"


def _spread_with_a_ribbon() -> tuple[Image.Image, Image.Image]:
    """Two facing pages cut from one sheet, with a green band across the fold."""
    sheet = Image.new("RGB", (680, 480), "white")
    ImageDraw.Draw(sheet).rectangle((200, 100, 480, 300), fill="#34a853")
    return sheet.crop((0, 0, 340, 480)), sheet.crop((340, 0, 680, 480))


def test_a_drawing_across_the_fold_decides_even_in_an_arabic_magazine():
    cover = Image.new("RGB", (340, 480), "white")
    left, right = _spread_with_a_ribbon()
    assert detect([edges(page) for page in (cover, left, right, cover)], ARABIC) == MagazineDirection.LTR
    assert detect([edges(page) for page in (cover, right, left, cover)], "English") == MagazineDirection.RTL


def test_the_language_decides_when_nothing_crosses_the_fold():
    blank = [edges(Image.new("RGB", (340, 480), "white"))] * 4
    assert detect(blank, ARABIC) == MagazineDirection.RTL
    assert detect(blank, "December issue") == MagazineDirection.LTR
    assert detect(blank, "") == MagazineDirection.RTL
    assert detect(blank[:1], ARABIC) == MagazineDirection.RTL
