"""Blue Archive look, dark version: deep navy panels, light text, sky-blue / yellow slanted buttons, yellow title underline."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, Optional, Tuple

import customtkinter as ctk
import numpy as np
from PIL import Image, ImageDraw, ImageFont

# ---- Palette (game colours on a dark background) ----
BG = "#0F1726"          # page background
SIDEBAR = "#0A1220"     # left menu
SB_ACTIVE = "#2A4064"
SB_HOVER = "#18273F"
SB_TEXT = "#D7E2F4"
SB_MUTED = "#8FA4C6"
CARD = "#172033"
CARD2 = "#233149"       # secondary surfaces
FIELD = "#0C1322"
BORDER = "#2D3D5A"
TEXT = "#E6EDF8"
NAVY = "#1D2F52"        # dark text on the bright buttons
MUTED = "#8FA2C0"
TEAL = "#4CC2FF"        # sky blue (Confirm button)
TEAL_H = "#2DB0F5"
CYAN = "#59B9F5"        # accent text on dark surfaces
YELLOW = "#FFE44D"      # title underline / Claim button
YELLOW_H = "#FFD52B"
TAG_BLUE = "#3D9BEA"    # "Daily"-style tag
DANGER = "#F0507F"      # "Challenge"-style pink
DANGER_H = "#D93F6E"
GROUP = "#2B4270"       # navy bar (like the active "All" tab)
GROUP_H = "#36508A"
PREVIEW_BG = "#1C273B"
LOG_BG = "#0A101C"
LOG_TEXT = "#DCE6F5"
LOG_COLORS = {"info": "#A9B8D0", "ok": "#5EE0A0", "warn": "#FFD84D", "error": "#FF8FB0"}


def apply_theme() -> None:
    """Dark mode + default widget colours, so widgets created without explicit colours still match."""
    ctk.set_appearance_mode("dark")
    t = ctk.ThemeManager.theme

    def upd(widget: str, **kw) -> None:
        d = t.setdefault(widget, {})
        for k, v in kw.items():
            d[k] = [v, v] if isinstance(v, str) else v

    upd("CTk", fg_color=BG)
    upd("CTkToplevel", fg_color=BG)
    upd("CTkFrame", fg_color=CARD, top_fg_color=CARD2, border_color=BORDER)
    upd("CTkButton", fg_color=CARD2, hover_color=BORDER, border_color=BORDER, text_color=TEXT, text_color_disabled=MUTED)
    upd("CTkLabel", text_color=TEXT)
    upd("CTkEntry", fg_color=FIELD, border_color=BORDER, text_color=TEXT, placeholder_text_color=MUTED)
    upd("CTkCheckBox", fg_color=TEAL, hover_color=TEAL_H, border_color="#5B7299", checkmark_color=NAVY, text_color=TEXT,
        text_color_disabled=MUTED)
    upd("CTkSwitch", fg_color="#3A4A66", progress_color=TEAL, button_color="#F2F6FC", button_hover_color="#FFFFFF",
        text_color=TEXT, text_color_disabled=MUTED)
    upd("CTkTextbox", fg_color=LOG_BG, border_color=BORDER, text_color=LOG_TEXT, scrollbar_button_color="#4A6290",
        scrollbar_button_hover_color="#6A82AE")
    upd("CTkScrollbar", button_color="#3A4D70", button_hover_color="#4A6491")
    upd("CTkScrollableFrame", label_fg_color=CARD2)


# ---- slanted game-style buttons -------------------------------------------------------------------
_KINDS: Dict[str, dict] = {
    "cyan":   dict(top="#9BE0FF", bot="#3DB8FF", htop="#B5E8FF", hbot="#58C7FF", line="#2D9FE6", text=NAVY),
    "yellow": dict(top="#FFF68F", bot="#FFDB2A", htop="#FFFAB0", hbot="#FFE857", line="#E3B400", text=NAVY),
    "pale":   dict(top="#41587F", bot="#2C3F61", htop="#506C9C", hbot="#364B73", line="#1A2740", text="#E4EDFA"),
    "danger": dict(top="#FF9DBA", bot="#F0507F", htop="#FFB4CB", hbot="#F96D96", line="#D13A67", text="#FFFFFF"),
    "navy":   dict(top="#4A689D", bot="#2B4270", htop="#5E7DB4", hbot="#38558C", line="#1D2F52", text="#FFFFFF"),
}
_FONT_FILES = ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf")
_R, _F = 6, 2        # render at 6x, hand over 2x to CTkImage (it scales for the screen DPI)
_cache: Dict[tuple, Tuple[ctk.CTkImage, ctk.CTkImage, int, int]] = {}


def _font(px: int) -> ImageFont.FreeTypeFont:
    dirs = [Path("C:/Windows/Fonts"), Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/truetype/liberation")]
    for name in _FONT_FILES:
        for d in dirs:
            p = d / name
            if p.exists():
                return ImageFont.truetype(str(p), px)
        try:
            return ImageFont.truetype(name, px)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=px)
    except TypeError:
        return ImageFont.load_default()


def _shape(w: int, h: int, slant: int, r: int) -> Image.Image:
    """Parallelogram leaning right ('/'), with rounded corners."""
    m = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(m)
    pts = [(slant + r, r), (w - r, r), (w - slant - r, h - r), (r, h - r)]
    d.polygon(pts, fill=255)
    for i in range(4):
        d.line([pts[i], pts[(i + 1) % 4]], fill=255, width=2 * r)
    for x, y in pts:
        d.ellipse([x - r, y - r, x + r, y + r], fill=255)
    return m


def _hex(c: str) -> np.ndarray:
    return np.array([int(c[i:i + 2], 16) for i in (1, 3, 5)], dtype=np.float32)


def _render(text: str, w: int, h: int, k: dict, hover: bool, font_px: int) -> Image.Image:
    W, H = w * _R, h * _R
    slant, r, b = int(h * 0.2 * _R), int(h * 0.16 * _R), int(1.6 * _R)
    outer = _shape(W, H, slant, r)
    inner_w, inner_h = W - 2 * b, H - 2 * b
    inner = Image.new("L", (W, H), 0)
    inner.paste(_shape(inner_w, inner_h, slant, max(r - b, 1)), (b, b))
    top, bot = _hex(k["htop"] if hover else k["top"]), _hex(k["hbot"] if hover else k["bot"])
    t = np.linspace(0, 1, H, dtype=np.float32)[:, None, None]
    grad = (top * (1 - t) + bot * t) * np.ones((1, W, 1), dtype=np.float32)
    grad_img = Image.fromarray(grad.astype(np.uint8), "RGB").convert("RGBA")
    line_img = Image.new("RGBA", (W, H), k["line"])
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    img.paste(line_img, (0, 0), outer)
    img.paste(grad_img, (0, 0), inner)
    d = ImageDraw.Draw(img)
    f = _font(font_px * _R)
    d.text((W / 2, H / 2 - _R), text, font=f, fill=k["text"], anchor="mm")
    return img.resize((w * _F, h * _F), Image.Resampling.LANCZOS)


def _button_images(text: str, kind: str, height: int, width: Optional[int], font_size: int):
    key = (text, kind, height, width, font_size)
    if key not in _cache:
        k = _KINDS[kind]
        px = int(round(font_size * 1.12))
        if width is None:
            box = _font(px * _R).getbbox(text) if text else (0, 0, 0, 0)
            width = int((box[2] - box[0]) / _R + 2 * 14 + height * 0.2)
        norm = ctk.CTkImage(_render(text, width, height, k, False, px), size=(width, height))
        hov = ctk.CTkImage(_render(text, width, height, k, True, px), size=(width, height))
        _cache[key] = (norm, hov, width, height)
    return _cache[key]


class BAButton(ctk.CTkButton):
    """Slanted gradient button like the game's Confirm / Cancel buttons. kind: cyan, yellow, pale, danger, navy."""

    def __init__(self, master, text: str, command=None, kind: str = "cyan", height: int = 38, width: Optional[int] = None,
                 font_size: int = 13, **kw):
        norm, hov, w, h = _button_images(text, kind, height, width, font_size)
        super().__init__(master, text="", image=norm, width=w, height=h, fg_color="transparent", hover=False, border_width=0,
                         corner_radius=0, border_spacing=0, command=command, cursor="hand2", **kw)
        self._norm, self._hov = norm, hov
        self.bind("<Enter>", lambda e: self.configure(image=self._hov), add="+")
        self.bind("<Leave>", lambda e: self.configure(image=self._norm), add="+")


def page_title(master, text: str, color: str = TEXT, size: int = 26) -> ctk.CTkFrame:
    """Bold title with the yellow underline of the game's dialogs."""
    f = ctk.CTkFrame(master, fg_color="transparent")
    ctk.CTkLabel(f, text=text, font=ctk.CTkFont(size=size, weight="bold"), text_color=color).pack(anchor="w")
    ctk.CTkFrame(f, height=4, fg_color=YELLOW, corner_radius=2).pack(fill="x", pady=(1, 0))
    return f


def tag(master, text: str, color: str = TAG_BLUE) -> ctk.CTkLabel:
    """Small coloured tag like 'Daily' in the Tasks screen."""
    return ctk.CTkLabel(master, text=f"  {text}  ", fg_color=color, text_color="#FFFFFF", corner_radius=5, height=22,
                        font=ctk.CTkFont(size=12, weight="bold"))
