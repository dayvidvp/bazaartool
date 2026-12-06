"""Generate assets/bazaar_helper.ico (multi-size) and a PNG preview.

Design: dark rounded tile (app background #0d1117) with a gold coin and a
bold "B". Run with the project venv:  .venv\\Scripts\\python.exe launcher\\make_icon.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT_ICO = ROOT / "assets" / "bazaar_helper.ico"
OUT_PNG = ROOT / "assets" / "bazaar_helper.png"
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\seguibl.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\georgiab.ttf",
]

S = 1024  # draw large, downscale for crisp edges


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _radial(size: int, inner: tuple[int, int, int], outer: tuple[int, int, int]) -> Image.Image:
    """Radial gradient disc, lighter toward the upper-left."""
    img = Image.new("RGB", (size, size))
    px = img.load()
    cx, cy = size * 0.38, size * 0.33
    maxd = size * 0.85
    for y in range(size):
        for x in range(size):
            d = min(1.0, ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 / maxd)
            px[x, y] = tuple(int(inner[i] + (outer[i] - inner[i]) * d) for i in range(3))
    return img


def build() -> Image.Image:
    base = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # Rounded tile with a subtle vertical gradient.
    tile = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    grad = Image.new("RGB", (1, S))
    for y in range(S):
        t = y / (S - 1)
        grad.putpixel((0, y), (int(30 - 14 * t), int(37 - 14 * t), int(52 - 22 * t)))
    grad = grad.resize((S, S))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((24, 24, S - 24, S - 24), radius=210, fill=255)
    tile.paste(grad, (0, 0), mask)
    base.alpha_composite(tile)

    # Coin shadow.
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse((170, 200, S - 150, S - 120), fill=(0, 0, 0, 150))
    base.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(28)))

    # Coin: outer rim, inner face.
    coin_box = (150, 150, S - 150, S - 150)
    coin_size = coin_box[2] - coin_box[0]
    rim = _radial(coin_size, (255, 226, 130), (176, 112, 20))
    rim_mask = Image.new("L", (coin_size, coin_size), 0)
    ImageDraw.Draw(rim_mask).ellipse((0, 0, coin_size - 1, coin_size - 1), fill=255)
    base.paste(rim, coin_box[:2], rim_mask)

    inset = 62
    face_size = coin_size - 2 * inset
    face = _radial(face_size, (250, 205, 90), (196, 132, 28))
    face_mask = Image.new("L", (face_size, face_size), 0)
    ImageDraw.Draw(face_mask).ellipse((0, 0, face_size - 1, face_size - 1), fill=255)
    fx, fy = coin_box[0] + inset, coin_box[1] + inset
    # Dark groove between rim and face.
    ImageDraw.Draw(base).ellipse(
        (fx - 10, fy - 10, fx + face_size + 10, fy + face_size + 10), fill=(120, 72, 10, 255)
    )
    base.paste(face, (fx, fy), face_mask)

    # The "B", with an engraved look (dark offset + light highlight).
    font = _font(470)
    text = "B"
    draw = ImageDraw.Draw(base)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (S - tw) / 2 - bbox[0]
    ty = (S - th) / 2 - bbox[1] + 6
    draw.text((tx + 10, ty + 12), text, font=font, fill=(110, 64, 6, 255))
    draw.text((tx - 4, ty - 4), text, font=font, fill=(255, 240, 190, 255))
    draw.text((tx, ty), text, font=font, fill=(150, 92, 12, 255))

    # Soft shine on the upper-left of the coin.
    shine = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(shine).ellipse((250, 210, 560, 400), fill=(255, 255, 255, 70))
    base.alpha_composite(shine.filter(ImageFilter.GaussianBlur(40)))
    return base


def main() -> None:
    OUT_ICO.parent.mkdir(parents=True, exist_ok=True)
    img = build()
    img.resize((256, 256), Image.LANCZOS).save(OUT_PNG)
    img.save(
        OUT_ICO,
        format="ICO",
        sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Geschreven: {OUT_ICO}")


if __name__ == "__main__":
    main()
