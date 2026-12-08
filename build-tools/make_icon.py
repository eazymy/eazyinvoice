"""Draw the Eazy Invoice logo (same shapes as eazy-invoice-logo.svg) into a multi-size .ico and .png."""
import os
import sys

from PIL import Image, ImageDraw

SS = 2048  # supersampled canvas (the SVG uses a 100 x 100 box), scaled down for smooth edges


def render(ss=SS):
    """Teal rounded square, white "EZ" whose top bar ends in a mint folded corner (SVG viewBox 0 0 100 100)."""
    k = ss / 100
    tf = lambda pts: [(x * k, y * k) for x, y in pts]
    img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([0, 0, ss - 1, ss - 1], radius=31 * k, fill=(2, 90, 93, 255))
    d.polygon(tf([(24, 26), (73.6, 26), (73.6, 34.3), (81.8, 34.3), (63, 62.9), (82, 62.9), (82, 72.1), (46.4, 72.1),
                  (70, 34.3), (26.6, 34.3), (26.6, 44.5), (47.5, 44.5), (47.5, 52.5), (26.6, 52.5), (26.6, 62.9),
                  (48.4, 62.9), (43.1, 72.1), (24, 72.1), (18, 66.1), (18, 32)]), fill=(255, 255, 255, 255))
    d.rounded_rectangle([18 * k, 26 * k, 26.6 * k, 72.1 * k], radius=6 * k, fill=(255, 255, 255, 255))  # round E corners
    d.polygon(tf([(73.6, 26), (81.8, 34.3), (73.6, 34.3)]), fill=(111, 236, 176, 255))  # folded corner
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
