"""Render the MSIX tile/Store logos from src/icon.ico (with scale-200 variants)."""
import os
import sys

from PIL import Image

SIZES = {  # name: (width, height) at scale-100
    "StoreLogo": (50, 50),
    "Square44x44Logo": (44, 44),
    "Square150x150Logo": (150, 150),
    "Wide310x150Logo": (310, 150),
}


def render(icon: Image.Image, w: int, h: int) -> Image.Image:
    side = int(min(w, h) * (0.66 if w != h else 0.84 if min(w, h) >= 150 else 1.0))
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    canvas.paste(icon.resize((side, side), Image.LANCZOS), ((w - side) // 2, (h - side) // 2))
    return canvas


def main(ico: str, out: str) -> None:
    src = Image.open(ico)
    src.size = max(src.info.get("sizes", {(256, 256)}))
    icon = src.convert("RGBA")
    for name, (w, h) in SIZES.items():
        render(icon, w, h).save(os.path.join(out, f"{name}.png"))
        render(icon, w * 2, h * 2).save(os.path.join(out, f"{name}.scale-200.png"))
    # Taskbar / Start icons without the plated background
    for s in (16, 24, 32, 48, 256):
        render(icon, s, s).save(os.path.join(out, f"Square44x44Logo.targetsize-{s}_altform-unplated.png"))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
