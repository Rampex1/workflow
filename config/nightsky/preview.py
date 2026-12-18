"""See nightsky without a terminal: render a frame as the terminal draws it, to a PNG. Needs Pillow.

  python3 preview.py nightsky png SCENE COLUMNS ROWS OUT.png [T] [NOW]
      SCENE is lake, aurora or seattle; T is seconds into the animation (default 0);
      NOW is the epoch time shown (default a fixed Saturday at 22:00 local, for comparable frames)
  python3 preview.py nightsky hash
      a digest of every scene's frames at fixed sizes and times; run it before and after a change,
      and the same digest means no frame changed
"""
import hashlib, importlib.machinery, importlib.util, random, re, sys

sys.dont_write_bytecode = True
path, mode = sys.argv[1], sys.argv[2]
loader = importlib.machinery.SourceFileLoader("nightsky", path)
ns = importlib.util.module_from_spec(importlib.util.spec_from_loader("nightsky", loader))
loader.exec_module(ns)
NOW = 1795921240.0  # Saturday 28 November 2026, 22:00 in Seattle
EVENTS = [(NOW - 30, "faceless-yt"), (NOW - 9e4, "x")]

if mode == "hash":
    h = hashlib.sha256()
    for name in ns.SCENES:
        for W, R in ((7, 3), (40, 12), (115, 36), (200, 50)):
            ns.base.cache_clear()
            S = ns.scene(name, W, R, NOW, EVENTS)
            meteor = ns.new_meteor(random.Random(1), W, ns.base(name, W, R).hy, 0.0)
            for t in (0.0, .4, 3.7):
                h.update("".join(ns.frame(name, W, R, S, t, meteor)).encode())
    print(h.hexdigest())
    sys.exit()

from PIL import Image, ImageDraw, ImageFont

name, W, R, out = sys.argv[3], int(sys.argv[4]), int(sys.argv[5]), sys.argv[6]
t = float(sys.argv[7]) if len(sys.argv) > 7 else 0.0
now = float(sys.argv[8]) if len(sys.argv) > 8 else NOW
cells = ns.frame(name, W, R, ns.scene(name, W, R, now, EVENTS), t, None)
cw, ch = 8, 16  # a cell in image pixels
img = Image.new("RGB", (W * cw, R * ch))
d = ImageDraw.Draw(img)
font = ImageFont.truetype("/System/Library/Fonts/Menlo.ttc", 13)
masks = {c: m for m, c in ns.OCTANTS.items()}
fg_re, bg_re = re.compile(r"\x1b\[38;2;(\d+);(\d+);(\d+)m"), re.compile(r"\x1b\[48;2;(\d+);(\d+);(\d+)m")
for i, c in enumerate(cells):
    fg, bg = fg_re.search(c), bg_re.search(c)
    fg = tuple(map(int, fg.groups())) if fg else None
    bg = tuple(map(int, bg.groups())) if bg else (0, 0, 0)
    char = bg_re.sub("", fg_re.sub("", c))
    x, y = (i % W) * cw, (i // W) * ch
    d.rectangle([x, y, x + cw - 1, y + ch - 1], fill=bg)
    if char in masks:  # block characters, drawn the way the terminal draws them: 2×4 sub-blocks
        for b in range(8):
            if masks[char] >> b & 1:
                sx, sy = x + b % 2 * cw // 2, y + b // 2 * ch // 4
                d.rectangle([sx, sy, sx + cw // 2 - 1, sy + ch // 4 - 1], fill=fg)
    elif char.strip():
        d.text((x + cw / 2, y + ch / 2), char, font=font, fill=fg, anchor="mm")
img.save(out)
print(out, img.size)
