"""Draw the Eazy Invoice logo (same shapes as eazy-invoice-logo.svg) into a transparent multi-size .ico and .png."""
import os
import sys

from PIL import Image, ImageDraw

TEAL = (3, 94, 87, 255)
CLEAR = (0, 0, 0, 0)
SS = 2048  # supersampled canvas (the SVG uses a 100 x 100 box), scaled down for smooth edges

# "E" whose top bar is a page with a folded corner (coordinates from the SVG viewBox 0 0 100 100)
E_SHAPE = [(18, 10), (64, 10), (82, 28), (82, 30), (40, 30), (40, 42), (72, 42), (72, 58), (40, 58),
           (40, 70), (82, 70), (82, 90), (18, 90)]
FOLD = [(61.5, 14.5), (73.5, 26.5), (61.5, 26.5)]  # cut-out that makes the folded corner


def render():
    k = SS / 100
    tf = lambda pts: [(x * k, y * k) for x, y in pts]
    img = Image.new("RGBA", (SS, SS), CLEAR)
    d = ImageDraw.Draw(img)
    d.polygon(tf(E_SHAPE), fill=TEAL)
    d.polygon(tf(FOLD), fill=CLEAR)
    return img


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    big = render()
    big.resize((512, 512), Image.LANCZOS).save(os.path.join(out, "eazy-invoice-logo.png"))
    sizes = [256, 128, 64, 48, 40, 32, 24, 20, 16]
    frames = [big.resize((s, s), Image.LANCZOS) for s in sizes]
    frames[0].save(os.path.join(out, "eazy-invoice.ico"), format="ICO", sizes=[(s, s) for s in sizes],
                   append_images=frames[1:])
    print("icon written to", out)
