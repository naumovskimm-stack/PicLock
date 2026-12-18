"""PicLock liquid-glass splash artwork.

Renders the 760x440 splash panel with rounded corners, soft shadow, glass rim,
inner edge glow and top sheen, at 100/150/200 % scale.
Outputs per scale:
  splash_<pct>.bin  zlib( '<II' w,h + premultiplied BGRA, top-down )  -> used by the app
  splash_<pct>.png  straight RGBA                                     -> for design/preview
"""
import os, re, struct, sys, zlib
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# usage: python make_splash.py [icon_dir] [out_dir]   (defaults: assets, this folder)
HERE = os.path.dirname(os.path.abspath(__file__))
icon_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "assets")
out_dir = sys.argv[2] if len(sys.argv) > 2 else HERE
# the version pill shows piclock.py's VERSION
VERSION = re.search(r'^VERSION = "([^"]+)"', open(os.path.join(HERE, "piclock.py"), encoding="utf-8").read(), re.M).group(1)
F = "C:/Windows/Fonts/"
W0, H0, R0, M0 = 760, 440, 30, 56          # panel size, corner radius, shadow margin
SS = 4                                     # supersampling for shape edges


def rr_mask(w, h, box, r):
    """Anti-aliased rounded-rect mask (L, w x h). box/r in output pixels (floats ok)."""
    big = Image.new("L", (w * SS, h * SS), 0)
    x0, y0, x1, y1 = [v * SS for v in box]
    ImageDraw.Draw(big).rounded_rectangle([x0, y0, x1 - 1, y1 - 1], radius=r * SS, fill=255)
    return big.resize((w, h), Image.BOX)


def A(img):
    return np.asarray(img, dtype=np.float32) / 255.0


def render(s):
    W, H, R, M = round(W0 * s), round(H0 * s), R0 * s, round(M0 * s)
    CW, CH = W + 2 * M, H + 2 * M
    px = lambda v: v * s

    # ---------- panel content (same layout as before) ----------
    bg = Image.new("RGB", (W, H), (13, 15, 18))
    glow = Image.new("RGB", (W, H), (0, 0, 0))
    g = ImageDraw.Draw(glow)
    g.ellipse([px(-60), px(-40), px(380), px(360)], fill=(30, 72, 170))
    g.ellipse([px(180), px(220), px(520), px(520)], fill=(16, 84, 60))
    g.ellipse([px(520), px(-120), px(900), px(220)], fill=(20, 40, 90))
    glow = glow.filter(ImageFilter.GaussianBlur(px(90)))
    body = Image.blend(bg, glow, 0.6).convert("RGBA")

    isz = round(px(210))
    icon = Image.open(icon_dir + "/PicLock_1024.png").convert("RGBA").resize((isz, isz), Image.LANCZOS)
    ix, iy = round(px(62)), round(px(92))
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh.paste((0, 0, 0, 255), (ix, iy + round(px(14))), icon.getchannel("A").point(lambda a: int(a * 0.6)))
    body.alpha_composite(sh.filter(ImageFilter.GaussianBlur(px(16))))
    body.alpha_composite(icon, (ix, iy))

    dr = ImageDraw.Draw(body)
    tx = px(318)
    dr.text((tx, px(104)), "PicLock", font=ImageFont.truetype(F + "seguisb.ttf", round(px(76))), fill=(244, 246, 248))
    dr.text((tx + px(4), px(210)), "Video sync for Pro Tools",
            font=ImageFont.truetype(F + "segoeui.ttf", round(px(25))), fill=(201, 206, 214))

    # glass status pill
    pf = ImageFont.truetype(F + "seguisb.ttf", round(px(15)))
    label = "v" + VERSION
    pw = dr.textlength(label, font=pf)
    pb = (tx + px(4), px(262), tx + px(48) + pw, px(292))
    pill = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pm = rr_mask(W, H, pb, px(15))
    pring = np.clip(A(pm) - A(rr_mask(W, H, (pb[0] + s, pb[1] + s, pb[2] - s, pb[3] - s), px(15) - s)), 0, 1)
    yy = np.linspace(0, 1, H, dtype=np.float32)[:, None]
    py0, py1 = pb[1] / H, pb[3] / H
    t = np.clip((yy - py0) / (py1 - py0), 0, 1)
    fill = np.zeros((H, W, 4), np.float32)
    fill[..., :3] = (61, 220, 132)
    fill[..., 3] = A(pm) * 0.13 * 255
    pill.alpha_composite(Image.fromarray(fill.astype(np.uint8), "RGBA"))
    rim = np.zeros((H, W, 4), np.float32)
    rim[..., :3] = 255
    rim[..., 3] = pring * (0.10 + 0.30 * (1 - t) ** 2) * 255
    pill.alpha_composite(Image.fromarray(rim.astype(np.uint8), "RGBA"))
    body.alpha_composite(pill)
    dr = ImageDraw.Draw(body)
    cy = (pb[1] + pb[3]) / 2
    dglow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(dglow).ellipse([tx + px(12), cy - px(8), tx + px(28), cy + px(8)], fill=(61, 220, 132, 110))
    body.alpha_composite(dglow.filter(ImageFilter.GaussianBlur(px(4))))
    dr.ellipse([tx + px(16), cy - px(4), tx + px(24), cy + px(4)], fill=(61, 220, 132))
    dr.text((tx + px(32), px(266)), label, font=pf, fill=(61, 220, 132))

    dr.text((px(62), px(386)), "Starting\u2026", font=ImageFont.truetype(F + "segoeui.ttf", round(px(15))),
            fill=(139, 147, 161))

    # ---------- glass shape ----------
    canvas = Image.new("RGBA", (CW, CH), (0, 0, 0, 0))
    panel_box = (M, M, M + W, M + H)
    mask = rr_mask(CW, CH, panel_box, R)

    # shadows: wide soft drop + tight contact shadow
    for dy, blur, op in ((16, 30, 0.50), (3, 5, 0.30)):
        m = rr_mask(CW, CH, (M, M + px(dy), M + W, M + H + px(dy)), R)
        m = m.filter(ImageFilter.GaussianBlur(px(blur))).point(lambda a, op=op: int(a * op))
        layer = Image.new("RGBA", (CW, CH), (0, 0, 0, 0))
        layer.putalpha(m)
        canvas.alpha_composite(layer)

    full_body = Image.new("RGBA", (CW, CH), (0, 0, 0, 0))
    full_body.paste(body, (M, M))
    full_body.putalpha(mask)
    canvas.alpha_composite(full_body)

    m = A(mask)
    Y = np.linspace(-M / H, 1 + M / H, CH, dtype=np.float32)[:, None]     # 0..1 over the panel
    X = np.linspace(-M / W, 1 + M / W, CW, dtype=np.float32)[None, :]
    Yc, Xc = np.clip(Y, 0, 1), np.clip(X, 0, 1)

    def add(rgb, alpha):
        layer = np.zeros((CH, CW, 4), np.float32)
        layer[..., :3] = rgb
        layer[..., 3] = np.clip(alpha, 0, 1) * 255
        canvas.alpha_composite(Image.fromarray(layer.astype(np.uint8), "RGBA"))

    # inner edge glow: light caught in the thickness of the glass
    inner = rr_mask(CW, CH, (M + px(12), M + px(12), M + W - px(12), M + H - px(12)), R - px(12))
    inner = A(inner.filter(ImageFilter.GaussianBlur(px(10))))
    edge = m * (1 - inner)
    add((205, 222, 255), edge * (0.05 + 0.07 * (1 - Yc)))

    # top sheen (curved, like the icon's)
    sheen = Image.new("L", (CW, CH), 0)
    ImageDraw.Draw(sheen).ellipse([M - px(300), M - px(330), M + px(620), M + px(130)], fill=255)
    sheen = A(sheen.filter(ImageFilter.GaussianBlur(px(40))))
    add((255, 255, 255), m * sheen * 0.075)

    # glass rim: bright at top / top-left, faint at the bottom
    inset = 1.25 * s
    ring = np.clip(m - A(rr_mask(CW, CH, (M + inset, M + inset, M + W - inset, M + H - inset), R - inset)), 0, 1)
    add((255, 255, 255), ring * (0.10 + 0.50 * (1 - Yc) ** 2 * (1 - 0.35 * Xc)))

    # refraction line just inside the bottom edge
    i2 = inset + 1.0 * s
    ring2 = np.clip(A(rr_mask(CW, CH, (M + inset, M + inset, M + W - inset, M + H - inset), R - inset))
                    - A(rr_mask(CW, CH, (M + i2, M + i2, M + W - i2, M + H - i2), R - i2)), 0, 1)
    add((170, 205, 255), ring2 * 0.22 * Yc ** 3)

    return canvas


for pct in (100, 150, 200):
    img = render(pct / 100)
    img.save("%s/splash_%d.png" % (out_dir, pct))
    a = np.asarray(img, dtype=np.float32)
    al = a[..., 3:4] / 255.0
    bgra = np.concatenate([a[..., 2:3] * al, a[..., 1:2] * al, a[..., 0:1] * al, a[..., 3:4]], axis=2)
    raw = np.round(bgra).astype(np.uint8).tobytes()
    with open("%s/splash_%d.bin" % (out_dir, pct), "wb") as f:
        f.write(zlib.compress(struct.pack("<II", img.width, img.height) + raw, 9))
    print(pct, img.size)
