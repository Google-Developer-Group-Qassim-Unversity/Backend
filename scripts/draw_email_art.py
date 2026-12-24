"""Draw the picture at the top of each system email, into ``assets/email``.

Every sign is made from the GDG logo's pieces: thick rounded strokes with a
black outline, on one flat colour. Run it after changing a sign (it needs
``rsvg-convert``), and commit the PNGs:

    uv run python scripts/draw_email_art.py
"""

import subprocess
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "assets" / "email"

BLUE, RED, YELLOW, GREEN = "#4285F4", "#EA4335", "#F9AB00", "#34A853"
INK, WHITE, GREY = "#101114", "#FFFFFF", "#CBD3E1"
OUTLINE = 9


def stroke(path: str, color: str, width: int = 44) -> str:
    common = f'd="{path}" fill="none" stroke-linecap="round" stroke-linejoin="round"'
    return (
        f'<path {common} stroke="{INK}" stroke-width="{width + 2 * OUTLINE}"/>'
        f'<path {common} stroke="{color}" stroke-width="{width}"/>'
    )


def dot(x: int, y: int, radius: int, color: str) -> str:
    return f'<circle cx="{x}" cy="{y}" r="{radius}" fill="{color}" stroke="{INK}" stroke-width="{OUTLINE}"/>'


def calendar(top: str, inside: str) -> str:
    return (
        f'<rect x="-112" y="-84" width="224" height="194" rx="34" fill="{WHITE}" stroke="{INK}" stroke-width="{OUTLINE}"/>'
        f'<path d="M-112 -26V-50A34 34 0 0 1 -78 -84H78A34 34 0 0 1 112 -50V-26Z" fill="{top}" stroke="{INK}" '
        f'stroke-width="{OUTLINE}"/>'
        + stroke("M-54 -104V-70", YELLOW, 20)
        + stroke("M54 -104V-70", YELLOW, 20)
        + inside
    )


# name -> (ground, sign drawn around 0,0 within about 240 x 240)
SIGNS = {
    "new": (YELLOW, stroke("M-88 0H88", BLUE, 50) + stroke("M0 -88V88", RED, 50)),
    "your-turn": (YELLOW, stroke("M92 -80L20 0L92 80", BLUE, 46) + stroke("M-10 -80L-82 0L-10 80", RED, 46)),
    "returned": (
        RED,
        stroke("M-70 88H30A66 66 0 0 0 30 -44H-60", YELLOW, 42) + stroke("M-20 -98L-78 -44L-20 10", WHITE, 42),
    ),
    "ready": (GREEN, stroke("M-92 6L-30 68", YELLOW, 50) + stroke("M-30 68L96 -70", WHITE, 50)),
    "dates": (BLUE, calendar(RED, stroke("M52 42H-46", YELLOW, 28) + stroke("M-14 10L-50 42L-14 74", YELLOW, 28))),
    "details": (
        BLUE,
        stroke("M-104 -52H104", WHITE, 26)
        + dot(46, -52, 38, YELLOW)
        + stroke("M-104 52H104", WHITE, 26)
        + dot(-46, 52, 38, RED),
    ),
    "cancelled": (GREY, stroke("M-74 -74L74 74", RED, 50) + stroke("M74 -74L-74 74", WHITE, 50)),
    "expired": (RED, dot(0, 0, 104, WHITE) + stroke("M0 0L40 34", BLUE, 24) + stroke("M0 0V-58", YELLOW, 24)),
    "taken": (RED, calendar(BLUE, stroke("M-32 10L32 74", RED, 26) + stroke("M32 10L-32 74", RED, 26))),
    "again": (YELLOW, stroke("M-78 34A80 80 0 1 0 -4 -54", BLUE, 36) + stroke("M38 -92L-14 -54L34 -14", RED, 36)),
    "key": (BLUE, stroke("M-20 -6H116V46M54 -6V46", YELLOW, 32) + dot(-74, -6, 70, YELLOW) + dot(-74, -6, 24, WHITE)),
    # These two head emails to members, whose templates are in Admin's ``public/``.
    "accepted": (
        BLUE,
        dot(0, 0, 108, YELLOW)
        + dot(-36, -26, 9, INK)
        + dot(36, -26, 9, INK)
        + stroke("M-50 24A54 54 0 0 0 50 24", RED, 20),
    ),
    "certificate": (
        GREEN,
        stroke("M-34 40L-58 104", BLUE, 42)
        + stroke("M34 40L58 104", RED, 42)
        + dot(0, -24, 84, YELLOW)
        + stroke("M-34 -22L-8 4L36 -46", WHITE, 22),
    ),
}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, (ground, sign) in SIGNS.items():
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="350" viewBox="0 0 1120 350">'
            f'<rect width="1120" height="350" fill="{ground}"/><g transform="translate(560 175) scale(1.08)">{sign}</g></svg>'
        )
        target = OUT / f"{name}.png"
        subprocess.run(["rsvg-convert", "-o", str(target)], input=svg.encode(), check=True)


if __name__ == "__main__":
    main()
