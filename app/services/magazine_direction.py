"""Work out which way a magazine opens: does page 3 sit to the left of page 2, or to its right?

Arabic reads right to left, but the club's Arabic magazines are often laid out
the other way round, with a drawing that runs from page 2 on the left into
page 3 on the right. Opening one of those right to left cuts every such drawing
in half. So the drawings decide, and the language of the text only when no
drawing crosses the fold. Admin can correct the answer.
"""

from PIL import Image

from app.DB.schema import MagazineDirection

# Enough rows to follow a drawing across the fold, few enough to forgive a slightly shifted page.
_ROWS = 120
_ROW_SHIFT = 1
# Colour difference (0-255) below which two spots count as the same ink.
_SAME_COLOUR = 24
# How much better one way must join than the other. The club's own issues score 0.38 and up, or about 0.
_CLEAR = 0.15

_Colour = tuple[int, int, int]
Edges = tuple[list[_Colour], list[_Colour]]


def edges(image: Image.Image) -> Edges:
    """The colours down a page's left and right edge."""
    width, height = image.size
    strip = max(2, round(width * 0.006))
    inset = max(1, round(width * 0.004))  # past the anti-aliased border

    def colours(left: int) -> list[_Colour]:
        column = image.crop((left, 0, left + strip, height)).resize((1, _ROWS), Image.Resampling.BOX).convert("RGB")
        data = column.tobytes()
        return [(data[i], data[i + 1], data[i + 2]) for i in range(0, len(data), 3)]

    return colours(inset), colours(width - strip - inset)


def _distance(a: _Colour, b: _Colour) -> int:
    return max(abs(x - y) for x, y in zip(a, b))


def _join(left_page: Edges, right_page: Edges) -> float:
    """From 1, everything drawn at the fold carries on across it, to -1, everything is cut. 0 is blank paper."""
    here, there = left_page[1], right_page[0]
    white = (255, 255, 255)
    score = 0
    for row, colour in enumerate(here):
        if max(_distance(colour, white), _distance(there[row], white)) < _SAME_COLOUR:
            continue
        nearby = there[max(0, row - _ROW_SHIFT) : row + _ROW_SHIFT + 1]
        score += 1 if min(_distance(colour, other) for other in nearby) < _SAME_COLOUR else -1
    return score / _ROWS


def _reads_right_to_left(text: str) -> bool:
    arabic = sum("\u0600" <= c <= "\u06ff" or "\ufb50" <= c <= "\ufeff" for c in text)
    latin = sum(c.isascii() and c.isalpha() for c in text)
    # Pages made only of pictures have no text. The club writes in Arabic.
    return arabic >= latin


def detect(pages: list[Edges], text: str) -> MagazineDirection:
    # The cover stands alone, so the facing pages are 2-3, 4-5 and so on.
    spreads = [(pages[i], pages[i + 1]) for i in range(1, len(pages) - 1, 2)]
    if spreads:
        lead = sum(_join(first, second) - _join(second, first) for first, second in spreads) / len(spreads)
        if abs(lead) > _CLEAR:
            return MagazineDirection.LTR if lead > 0 else MagazineDirection.RTL
    return MagazineDirection.RTL if _reads_right_to_left(text) else MagazineDirection.LTR
