"""Draw AgriShield.ico (16-256 px) from the same 3x3 field mosaic as frontend/public/favicon.svg.

uv run --project ../../backend python make_icon.py   (needs Pillow, already a backend dependency)
"""

from pathlib import Path

from PIL import Image, ImageDraw

# (column, row) -> colour, exactly as in favicon.svg (viewBox 28x28, cells 8.5 wide, 1 px gaps, rx 2).
CELLS = {
    (0, 0): "#1c5c38", (1, 0): "#2e8d53", (2, 0): "#4ca96f",
    (0, 1): "#2e8d53", (1, 1): "#c08a2c", (2, 1): "#1c5c38",
    (0, 2): "#4ca96f", (1, 2): "#1c5c38", (2, 2): "#c0392b",
}  # fmt: skip
SIZES = (16, 24, 32, 48, 64, 128, 256)


def draw(size: int) -> Image.Image:
    scale = size / 28
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for (col, row), colour in CELLS.items():
        x, y = col * 9.5 * scale, row * 9.5 * scale
        d.rounded_rectangle(
            (x, y, x + 8.5 * scale, y + 8.5 * scale), radius=max(1, 2 * scale), fill=colour
        )
    return img


if __name__ == "__main__":
    out = Path(__file__).with_name("AgriShield.ico")
    big = draw(256)
    big.save(out, sizes=[(s, s) for s in SIZES], append_images=[draw(s) for s in SIZES[:-1]])
    print(f"wrote {out}")
