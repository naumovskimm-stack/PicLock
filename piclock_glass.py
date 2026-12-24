"""Liquid-glass look for PicLock's Tk windows - the same style as the splash.

Tk widgets can't be see-through, so the glass is drawn underneath them:
  * Backdrop: a canvas behind each window's widgets, rendered with Pillow -
    the splash's blue/green glow, plus a rounded glass panel (soft shadow,
    bright top rim, inner edge glow) around every "card" frame. A card frame's
    own background is exactly the panel's fill, so the widgets sit seamlessly
    on the glass, and the rounded corners/rim live in the PAD margin around it.
  * ttk theme: buttons, fields, dropdowns, spinboxes and checkboxes made of
    rounded glass images (9-slice image elements).
  * Rounded glass status pills.
"""
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageTk

_keep = []          # PhotoImages used by ttk elements must stay referenced
S = 1.0             # UI scale (1.0 = 96 dpi), set by init()
PAL = {}


def rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def px(v):
    return max(1, int(round(v * S)))


def init(root, palette):
    global S
    PAL.clear()
    PAL.update(palette)
    try:
        S = max(1.0, root.winfo_fpixels("1i") / 96.0)
    except tk.TclError:
        S = 1.0


# ------------------------------------------------------------------ drawing
def rr_mask(size, box, r, ss=3):
    """Anti-aliased rounded-rect mask (supersampled)."""
    w, h = size
    big = Image.new("L", (w * ss, h * ss), 0)
    x0, y0, x1, y1 = box
    if x1 - x0 > 0 and y1 - y0 > 0:
        ImageDraw.Draw(big).rounded_rectangle(
            [x0 * ss, y0 * ss, x1 * ss - 1, y1 * ss - 1], radius=max(0, r) * ss, fill=255)
    return big.resize((w, h), Image.BOX)


def vgrad(size, top, bottom, power=1.0):
    """L image fading from `top` (0..1) at the top to `bottom` at the bottom."""
    w, h = size
    col = Image.linear_gradient("L").resize((1, max(1, h)))
    lut = [int(255 * (bottom + (top - bottom) * (1 - i / 255.0) ** power)) for i in range(256)]
    return col.point(lut).resize((w, h))


def scaled(mask, k):
    return mask.point(lambda a: int(a * k))


def ring(size, outer_mask, r, t):
    w, h = size
    inner = rr_mask(size, (t, t, w - t, h - t), r - t)
    return ImageChops.subtract(outer_mask, inner)


def comp(dst, src, x, y):
    """alpha_composite src onto dst at (x, y), clipped to dst."""
    sx0, sy0 = max(0, -x), max(0, -y)
    dx0, dy0 = max(0, x), max(0, y)
    w = min(src.width - sx0, dst.width - dx0)
    h = min(src.height - sy0, dst.height - dy0)
    if w > 0 and h > 0:
        dst.alpha_composite(src.crop((sx0, sy0, sx0 + w, sy0 + h)), (dx0, dy0))


def solid(size, color, alpha_mask=None):
    img = Image.new("RGBA", size, tuple(color) + (255,))
    if alpha_mask is not None:
        img.putalpha(alpha_mask)
    return img


def glass_panel(w, h, r, fill, rim_top=0.42, rim_bot=0.07, glow=0.07):
    """Rounded glass panel: solid fill, inner edge glow, bright-top rim."""
    size = (w, h)
    m = rr_mask(size, (0, 0, w, h), r)
    img = solid(size, fill, m)
    if glow:
        t = px(4)
        inner = rr_mask(size, (t, t, w - t, h - t), max(1, r - t)).filter(ImageFilter.GaussianBlur(px(2.5)))
        band = ImageChops.multiply(ImageChops.subtract(m, inner), vgrad(size, 1.0, 0.35))
        img.alpha_composite(solid(size, (205, 222, 255), scaled(band, glow)))
    rm = ImageChops.multiply(ring(size, m, r, max(1, round(S))), vgrad(size, rim_top, rim_bot, 2.0))
    img.alpha_composite(solid(size, (255, 255, 255), rm))
    return img


def backdrop_bg(W, H):
    """The splash's dark background with blue/green glows; top edge kept plain
    so it meets the title bar without a seam."""
    q = 4
    sw, sh = max(2, W // q), max(2, H // q)
    bg = rgb(PAL["bg"])
    glow = Image.new("RGB", (sw, sh), (0, 0, 0))
    d = ImageDraw.Draw(glow)
    d.ellipse([-0.18 * sw, 0.02 * sh, 0.55 * sw, 0.78 * sh], fill=(34, 80, 190))     # blue, left
    d.ellipse([0.20 * sw, 0.52 * sh, 0.85 * sw, 1.30 * sh], fill=(18, 96, 66))       # green, low
    d.ellipse([0.62 * sw, 0.05 * sh, 1.25 * sw, 0.60 * sh], fill=(26, 52, 120))      # blue, right
    glow = glow.filter(ImageFilter.GaussianBlur(max(2, 80 * S / q * min(1.0, W / 760.0))))
    img = Image.blend(Image.new("RGB", (sw, sh), bg), glow, 0.85).resize((W, H), Image.BICUBIC)
    fh = px(80)
    col = Image.new("L", (1, H))
    col.putdata([min(255, int(255 * (y / fh) ** 1.5)) for y in range(H)])
    fade = col.resize((W, H))
    return Image.composite(img, Image.new("RGB", (W, H), bg), fade).convert("RGBA")


# ------------------------------------------------------------------ backdrop
class Backdrop:
    """Glass background for a Toplevel. Pack cards into the same window, then
    add() them; the rounded glass panel is drawn PAD px around each card."""

    def __init__(self, win, on_layout=None):
        self.win = win
        self.pad = px(10)
        self.radius = px(18)
        self.cards = []
        self.on_layout = on_layout
        self.cv = tk.Canvas(win, highlightthickness=0, bd=0, bg=PAL["bg"])
        self.cv.place(x=0, y=0, relwidth=1, relheight=1)
        self.cv.tk.call("lower", self.cv._w)     # widget stacking (Canvas.lower is for items)
        self._img_item = self.cv.create_image(0, 0, anchor="nw")
        self._photo = None
        self._sig = None
        self._pending = False
        self._panels = {}
        win.bind("<Configure>", self._cfg, add="+")

    def add(self, *cards):
        for c in cards:
            self.cards.append(c)
            c.bind("<Configure>", lambda e: self.schedule(), add="+")
        self.schedule()

    def _cfg(self, e):
        if e.widget is self.win:
            self.schedule()

    def schedule(self):
        if not self._pending:
            self._pending = True
            self.win.after(8, self.render)

    def text(self, **kw):
        kw.setdefault("fill", PAL["muted"])
        return self.cv.create_text(0, 0, **kw)

    def render(self):
        self._pending = False
        try:
            W, H = self.win.winfo_width(), self.win.winfo_height()
        except tk.TclError:
            return
        if W < 4 or H < 4:
            return
        wx, wy = self.win.winfo_rootx(), self.win.winfo_rooty()
        rects = []
        for c in self.cards:
            if not c.winfo_ismapped():
                continue
            x, y = c.winfo_rootx() - wx, c.winfo_rooty() - wy
            rects.append((x, y, x + c.winfo_width(), y + c.winfo_height()))
        if self.on_layout:
            self.on_layout(W, H)
        sig = (W, H, tuple(rects))
        if sig == self._sig:
            return
        self._sig = sig
        img = backdrop_bg(W, H)
        P, R = self.pad, self.radius
        fill = rgb(PAL["card"])
        for x0, y0, x1, y1 in rects:
            X0, Y0, w, h = x0 - P, y0 - P, x1 - x0 + 2 * P, y1 - y0 + 2 * P
            # soft drop shadow (rendered at half size: it is blurred anyway)
            mg = px(30)
            sw, sh = (w + 2 * mg) // 2, (h + 2 * mg) // 2
            sm = rr_mask((sw, sh), (mg // 2, mg // 2 + px(8) // 2, mg // 2 + w // 2, mg // 2 + px(8) // 2 + h // 2),
                         R // 2, ss=1).filter(ImageFilter.GaussianBlur(px(11)))
            sm = scaled(sm, 0.55).resize((w + 2 * mg, h + 2 * mg), Image.BILINEAR)
            comp(img, solid(sm.size, (0, 0, 0), sm), X0 - mg, Y0 - mg)
            key = (w, h)
            panel = self._panels.get(key)
            if panel is None:
                panel = self._panels[key] = glass_panel(w, h, R, fill)
            comp(img, panel, X0, Y0)
        self._photo = ImageTk.PhotoImage(img)
        self.cv.itemconfigure(self._img_item, image=self._photo)


class CanvasLabel:
    """A transparent label drawn on a Backdrop (only .config(text=) is needed)."""

    def __init__(self, backdrop, **kw):
        self.cv = backdrop.cv
        self.item = backdrop.text(**kw)
        self._text = kw.get("text", "")

    def config(self, text=None, **_):
        if text is not None and text != self._text:
            self._text = text
            self.cv.itemconfigure(self.item, text=text)

    configure = config

    def place_at(self, x, y):
        self.cv.coords(self.item, x, y)

    def width(self):
        box = self.cv.bbox(self.item)
        return box[2] - box[0] if box else 0

    def wrap(self, width):
        """Break the text into lines no wider than width pixels."""
        if width != getattr(self, "_width", None):
            self._width = width
            self.cv.itemconfigure(self.item, width=max(1, width))

    def on_click(self, command, hover_fill):
        """Make the label a link: hand cursor and brighter text on hover."""
        normal = self.cv.itemcget(self.item, "fill")

        def enter(_e):
            self.cv.itemconfigure(self.item, fill=hover_fill)
            self.cv.configure(cursor="hand2")

        def leave(_e):
            self.cv.itemconfigure(self.item, fill=normal)
            self.cv.configure(cursor="")
        self.cv.tag_bind(self.item, "<Enter>", enter)
        self.cv.tag_bind(self.item, "<Leave>", leave)
        self.cv.tag_bind(self.item, "<Button-1>", lambda e: command())


# ------------------------------------------------------------------ pills
_pill_cache = {}
_pill_font = None


def pill_label(parent, parent_bg):
    lbl = tk.Label(parent, text="", bg=parent_bg, fg=PAL["grey"], font=(PAL["_ui"], 9, "bold"),
                   compound="center", bd=0, padx=0, pady=0, highlightthickness=0)
    lbl._glass_bg = parent_bg
    lbl._glass_key = None
    return lbl


def set_pill(lbl, text, fg, bg):
    global _pill_font
    key = (text, fg, bg)
    if lbl._glass_key == key:
        return
    lbl._glass_key = key
    if _pill_font is None:
        _pill_font = tkfont.Font(family=PAL["_ui"], size=9, weight="bold")
    w = _pill_font.measure(text) + px(22)
    h = px(24)
    ik = (w, h, bg, lbl._glass_bg)
    img = _pill_cache.get(ik)
    if img is None:
        base = solid((w, h), rgb(lbl._glass_bg))
        base.alpha_composite(glass_panel(w, h, h // 2, rgb(bg), rim_top=0.34, rim_bot=0.06, glow=0.10))
        img = _pill_cache[ik] = ImageTk.PhotoImage(base)
    lbl.config(text=text, fg=fg, image=img, width=w, height=h)


# ------------------------------------------------------------------ ttk theme
def _photo(img):
    p = ImageTk.PhotoImage(img)
    _keep.append(p)
    return p


def _button_img(w, h, r, top, bot, rim_top, rim_bot, on, focus=None):
    size = (w, h)
    m = rr_mask(size, (0, 0, w, h), r)
    fill = Image.composite(solid(size, top), solid(size, bot), vgrad(size, 1.0, 0.0))
    img = solid(size, on)
    img.paste(fill, (0, 0), m)
    rm = ImageChops.multiply(ring(size, m, r, max(1, round(S))), vgrad(size, rim_top, rim_bot, 1.6))
    img.alpha_composite(solid(size, (255, 255, 255), rm))
    if focus:
        img.alpha_composite(solid(size, rgb(focus), scaled(ring(size, m, r, max(2, round(1.6 * S))), 0.95)))
    return img


def _field_img(w, h, r, fill, border, on):
    size = (w, h)
    m = rr_mask(size, (0, 0, w, h), r)
    img = solid(size, on)
    img.paste(solid(size, border), (0, 0), m)
    t = max(1, round(S))
    inner = rr_mask(size, (t, t, w - t, h - t), r - t)
    img.paste(solid(size, fill), (0, 0), inner)
    # faint light on the lower inner edge: the field looks pressed into the glass
    low = ImageChops.multiply(ring(size, inner, r - t, t), vgrad(size, 0.0, 0.10, 1.0))
    img.alpha_composite(solid(size, (255, 255, 255), low))
    return img


def _chevron(w, h, color, on, up=False, stroke=1.6):
    ss = 4
    img = Image.new("RGBA", (w * ss, h * ss), tuple(on) + (255,))
    d = ImageDraw.Draw(img)
    cx, cy, a = w * ss / 2, h * ss / 2, min(w, h) * ss * 0.22
    dy = a * 0.55 * (-1 if up else 1)
    d.line([(cx - a, cy - dy), (cx, cy + dy), (cx + a, cy - dy)], fill=tuple(color) + (255,),
           width=max(2, int(stroke * S * ss)), joint="curve")
    return img.resize((w, h), Image.LANCZOS)


def _check_img(size, r, gap, on, fill_top=None, fill_bot=None, border=None, check=False, inner_fill=None):
    w = size + gap
    img = solid((w, size), on)
    m = rr_mask((size, size), (0, 0, size, size), r)
    if check:
        box = _button_img(size, size, r, fill_top, fill_bot, 0.45, 0.10, on)
        img.paste(box, (0, 0))
        ss = 4
        ck = Image.new("L", (size * ss, size * ss), 0)
        ImageDraw.Draw(ck).line([(0.26 * size * ss, 0.52 * size * ss), (0.43 * size * ss, 0.69 * size * ss),
                                 (0.75 * size * ss, 0.33 * size * ss)], fill=255,
                                width=max(2, int(2.0 * S * ss)), joint="curve")
        ck = ck.resize((size, size), Image.LANCZOS)
        mark = Image.new("RGBA", (w, size), (255, 255, 255, 0))
        mark.paste(solid((size, size), (255, 255, 255), ck), (0, 0))
        img.alpha_composite(mark)
    else:
        img.paste(_field_img(size, size, r, inner_fill, border, on), (0, 0))
    return img


def setup_theme(style):
    """Glass images for ttk buttons, fields, dropdowns, spinboxes, checkboxes."""
    s = style
    card, field = rgb(PAL["card"]), rgb(PAL["field"])
    r = px(8)
    w, h = px(40), px(30)
    b = r + px(2)

    def btn(name, states):
        imgs = {k: _photo(_button_img(w, h, r, *v[:4], card, focus=v[4] if len(v) > 4 else None))
                for k, v in states.items()}
        s.element_create(name, "image", imgs["normal"],
                         ("disabled", imgs["disabled"]), ("pressed", imgs["pressed"]),
                         ("active", imgs["hover"]), ("focus", imgs["focus"]),
                         border=b, padding=px(2), sticky="nsew")

    btn("Glass.Button.border", {
        "normal": ((48, 54, 65), (37, 42, 51), 0.22, 0.05),
        "hover": ((58, 65, 78), (45, 51, 62), 0.28, 0.06),
        "pressed": ((31, 35, 42), (36, 40, 48), 0.08, 0.04),
        "disabled": ((30, 34, 41), (28, 32, 38), 0.06, 0.02),
        "focus": ((48, 54, 65), (37, 42, 51), 0.22, 0.05, PAL["focus"]),
    })
    btn("Glass.Accent.border", {
        "normal": ((66, 133, 247), (37, 99, 235), 0.48, 0.10),
        "hover": ((86, 150, 250), (48, 112, 240), 0.55, 0.12),
        "pressed": ((29, 78, 216), (33, 88, 226), 0.15, 0.05),
        "disabled": ((30, 34, 41), (28, 32, 38), 0.06, 0.02),
        "focus": ((66, 133, 247), (37, 99, 235), 0.48, 0.10, "#9CC3FF"),
    })
    for style_name, elem in (("TButton", "Glass.Button.border"), ("Accent.TButton", "Glass.Accent.border")):
        s.layout(style_name, [(elem, {"sticky": "nswe", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})]})])

    # fields (entry / combobox / spinbox)
    fr = px(7)
    fw, fh = px(40), px(30)
    f = {k: _photo(_field_img(fw, fh, fr, fill, rgb(bd), card)) for k, fill, bd in (
        ("normal", field, "#343943"), ("hover", field, "#454C58"),
        ("focus", field, PAL["focus"]), ("disabled", card, "#262A31"))}
    s.element_create("Glass.field", "image", f["normal"], ("disabled", f["disabled"]),
                     ("focus", f["focus"]), ("hover", f["hover"]),
                     border=fr + px(1), padding=px(1), sticky="nsew")
    aw = px(24)
    arrow = {k: _photo(_chevron(aw, px(26), rgb(c), field)) for k, c in
             (("normal", PAL["text2"]), ("hover", PAL["bright"]), ("disabled", PAL["disabled"]))}
    s.element_create("Glass.Combobox.downarrow", "image", arrow["normal"],
                     ("disabled", arrow["disabled"]), ("hover", arrow["hover"]), sticky="", padding=0)
    sw_, sh_ = px(20), px(12)
    ups = {k: _photo(_chevron(sw_, sh_, rgb(c), field, up=True, stroke=1.4)) for k, c in
           (("normal", PAL["text2"]), ("pressed", PAL["bright"]), ("disabled", PAL["disabled"]))}
    dns = {k: _photo(_chevron(sw_, sh_, rgb(c), field, stroke=1.4)) for k, c in
           (("normal", PAL["text2"]), ("pressed", PAL["bright"]), ("disabled", PAL["disabled"]))}
    s.element_create("Glass.Spinbox.uparrow", "image", ups["normal"],
                     ("disabled", ups["disabled"]), ("pressed", ups["pressed"]), sticky="e", padding=0)
    s.element_create("Glass.Spinbox.downarrow", "image", dns["normal"],
                     ("disabled", dns["disabled"]), ("pressed", dns["pressed"]), sticky="e", padding=0)

    s.layout("TEntry", [("Glass.field", {"sticky": "nswe", "children": [
        ("Entry.padding", {"sticky": "nswe", "children": [("Entry.textarea", {"sticky": "nswe"})]})]})])
    s.layout("TCombobox", [("Glass.field", {"sticky": "nswe", "children": [
        ("Glass.Combobox.downarrow", {"side": "right", "sticky": "ns"}),
        ("Combobox.padding", {"sticky": "nswe", "children": [("Combobox.textarea", {"sticky": "nswe"})]})]})])
    s.layout("TSpinbox", [("Glass.field", {"sticky": "nswe", "children": [
        ("Glass.Spinbox.arrows", {"side": "right", "sticky": "ns", "children": [
            ("Glass.Spinbox.uparrow", {"side": "top", "sticky": "e"}),
            ("Glass.Spinbox.downarrow", {"side": "bottom", "sticky": "e"})]}),
        ("Spinbox.padding", {"sticky": "nswe", "children": [("Spinbox.textarea", {"sticky": "nswe"})]})]})])

    # checkboxes
    cs, cr, gap = px(18), px(5), px(9)
    acc_t, acc_b = (66, 133, 247), (37, 99, 235)
    ck = {
        "off": _photo(_check_img(cs, cr, gap, card, border=rgb("#4A515D"), inner_fill=field)),
        "hover": _photo(_check_img(cs, cr, gap, card, border=rgb("#6A7280"), inner_fill=field)),
        "on": _photo(_check_img(cs, cr, gap, card, acc_t, acc_b, check=True)),
        "on_hover": _photo(_check_img(cs, cr, gap, card, (86, 150, 250), (48, 112, 240), check=True)),
        "dis": _photo(_check_img(cs, cr, gap, card, border=rgb("#2A2F37"), inner_fill=card)),
    }
    s.element_create("Glass.Checkbutton.indicator", "image", ck["off"],
                     ("disabled", ck["dis"]), ("selected", "active", ck["on_hover"]),
                     ("selected", ck["on"]), ("active", ck["hover"]), sticky="", padding=0)
    s.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
        ("Glass.Checkbutton.indicator", {"side": "left", "sticky": ""}),
        ("Checkbutton.label", {"side": "left", "sticky": "nswe"})]})])
