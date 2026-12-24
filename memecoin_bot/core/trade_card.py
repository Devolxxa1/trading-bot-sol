"""PNG trade-result cards for Telegram (coin image + big profit/loss %).

Uses Pillow when available and degrades gracefully to None if image rendering
is unavailable, so alerts always deliver as plain text as a fallback.
"""

from __future__ import annotations

import hashlib
import io
import logging
from datetime import datetime, timezone
from typing import Any

import requests

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    HAS_PILLOW = True
except ImportError:  # pragma: no cover - depends on host packages
    Image = ImageDraw = ImageFont = ImageOps = None
    HAS_PILLOW = False

log = logging.getLogger("memecoin.card")

W, H = 900, 540
BG = (13, 17, 27)
PANEL = (22, 28, 43)
BORDER = (42, 52, 74)
WHITE = (240, 244, 252)
MUTED = (148, 160, 184)
GREEN = (46, 213, 115)
RED = (255, 82, 99)
BLUE = (76, 156, 255)

_LOGO_CACHE: dict[str, Any] = {}


def _font(size: int, bold: bool = False):
    candidates = (
        [
            "C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
        if HAS_PILLOW
        else []
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _fit(draw, text: str, font, max_width: int) -> str:
    text = str(text or "")
    if draw.textlength(text, font=font) <= max_width:
        return text
    while text and draw.textlength(text + "...", font=font) > max_width:
        text = text[:-1]
    return text + "..."


def _circular(image, size: int = 108):
    if not HAS_PILLOW:
        return None
    resample = getattr(Image, "Resampling", Image).LANCZOS
    image = ImageOps.fit(image.convert("RGBA"), (size, size), method=resample)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(image, (0, 0), mask)
    return out


def _load_logo(url: str, size: int = 108, timeout: float = 4.0):
    if not HAS_PILLOW or not url or not url.startswith("http"):
        return None
    if url in _LOGO_CACHE:
        return _LOGO_CACHE[url]
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        if len(resp.content) > 6_000_000:
            return None
        img = Image.open(io.BytesIO(resp.content))
        img.load()
        avatar = _circular(img, size)
        if len(_LOGO_CACHE) > 100:
            _LOGO_CACHE.clear()
        _LOGO_CACHE[url] = avatar
        return avatar
    except Exception as exc:
        log.debug("Could not load coin image %s: %s", url, exc)
        return None


def _fallback_logo(symbol: str, mint: str, size: int = 108):
    if not HAS_PILLOW:
        return None
    digest = hashlib.sha256((mint or symbol or "token").encode("utf-8")).digest()
    color = (70 + digest[0] % 140, 70 + digest[1] % 140, 90 + digest[2] % 140)
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((0, 0, size - 1, size - 1), fill=color + (255,), outline=WHITE + (90,), width=3)
    initials = "".join(ch for ch in str(symbol or "?").upper() if ch.isalnum())[:2] or "?"
    font = _font(42, bold=True)
    box = draw.textbbox((0, 0), initials, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    draw.text(((size - tw) / 2, (size - th) / 2 - box[1]), initials, font=font, fill=WHITE)
    return _circular(img, size)


def resolve_image_url(image_url: str = "", mint: str = "", chain: str = "") -> str:
    """Prefer explicit coin icon; fall back to DexScreener's token OG art."""
    if image_url and str(image_url).startswith("http"):
        return str(image_url)
    if mint and chain:
        return f"https://cdn.dexscreener.com/token-images/og/{chain}/{mint}"
    return ""


def fmt_price(value: float | None) -> str:
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        return "-"
    if v <= 0:
        return "-"
    if v >= 1000:
        return f"{v:,.2f}"
    if v >= 1:
        return f"{v:.4f}"
    if v >= 0.001:
        return f"{v:.6f}"
    return f"{v:.10f}"


def build_trade_card(
    *,
    symbol: str = "TOKEN",
    chain: str = "solana",
    side: str = "SELL",
    pnl_pct: float | None = None,
    pnl_usd: float | None = None,
    entry_usd: float | None = None,
    exit_usd: float | None = None,
    amount_usd: float | None = None,
    sold_pct: float | None = None,
    reason: str = "",
    mode: str = "PAPER",
    image_url: str = "",
    mint: str = "",
    quote_symbol: str = "USD",
) -> bytes | None:
    """Return a PNG trade receipt card, or None if Pillow is unavailable."""
    if not HAS_PILLOW:
        return None
    try:
        win = (pnl_usd is not None and pnl_usd >= 0) or (pnl_pct is not None and pnl_pct >= 0)
        is_buy = str(side).upper() == "BUY"
        accent = BLUE if is_buy else (GREEN if win else RED)
        badge = "BOUGHT" if is_buy else ("WIN" if win else "LOSS")

        img = Image.new("RGBA", (W, H), BG)
        draw = ImageDraw.Draw(img)

        # Accent stripe + inner panel
        draw.rectangle((0, 0, W, 8), fill=accent)
        draw.rounded_rectangle((28, 28, W - 28, H - 28), radius=22, fill=PANEL, outline=BORDER, width=2)

        f_small = _font(18)
        f_label = _font(20)
        f_big_sym = _font(42, bold=True)
        f_pct = _font(86, bold=True)
        f_entry = _font(54, bold=True)
        f_val = _font(24, bold=True)

        # Header
        draw.text((56, 50), f"24/7 TRADING BOT  |  {str(mode).upper()} MODE", font=f_small, fill=MUTED)
        badge_text = badge
        badge_w = int(draw.textlength(badge_text, font=f_label)) + 40
        bx = W - 56 - badge_w
        draw.rounded_rectangle((bx, 44, W - 56, 82), radius=12, fill=accent)
        draw.text((bx + 20, 51), badge_text, font=f_label, fill=(10, 14, 22))

        # Coin avatar + symbol
        avatar = _load_logo(resolve_image_url(image_url, mint, chain)) or _fallback_logo(symbol, mint)
        if avatar:
            img.alpha_composite(avatar, (56, 108))
        draw.text((186, 112), _fit(draw, symbol, f_big_sym, 380), font=f_big_sym, fill=WHITE)
        draw.text((188, 166), f"${str(symbol).lstrip('$')}  ·  {str(chain).upper()}", font=f_label, fill=MUTED)

        # Big P/L percentage or ENTRY
        if is_buy:
            headline = "ENTRY"
            sub = "POSITION OPENED"
            headline_font = f_entry
        else:
            headline = f"{pnl_pct:+.2f}%" if pnl_pct is not None else (f"{pnl_usd:+.2f} {quote_symbol}" if pnl_usd is not None else "SOLD")
            sub = "PROFIT" if win else "LOSS"
            headline_font = f_pct
        hw = draw.textlength(headline, font=headline_font)
        draw.text(((W - hw) / 2, 226), headline, font=headline_font, fill=accent)
        sw = draw.textlength(sub, font=f_small)
        draw.text(((W - sw) / 2, 326), sub, font=f_small, fill=MUTED)

        draw.line((56, 368, W - 56, 368), fill=BORDER, width=2)

        def row(y: int, left: str, right: str):
            draw.text((56, y), left, font=f_label, fill=MUTED)
            right = _fit(draw, right, f_val, 520)
            draw.text((W - 56 - draw.textlength(right, font=f_val), y), right, font=f_val, fill=WHITE)

        row(390, "Entry price", fmt_price(entry_usd))
        row(424, "Exit price", fmt_price(exit_usd))
        pnl_text = f"{pnl_usd:+.4f} {quote_symbol}" if pnl_usd is not None else (f"{amount_usd:.4f} {quote_symbol}" if amount_usd is not None else "-")
        draw.text((56, 458), "P/L" if not is_buy else "Amount", font=f_label, fill=MUTED)
        draw.text((W - 56 - draw.textlength(pnl_text, font=f_val), 458), pnl_text, font=f_val, fill=accent if not is_buy else WHITE)

        footer = f"{reason[:60]}  |  {mint[:10] if mint else ''}  |  {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"
        draw.text((56, 495), _fit(draw, footer, f_small, W - 112), font=f_small, fill=MUTED)

        out = io.BytesIO()
        img.convert("RGB").save(out, format="PNG", optimize=True)
        return out.getvalue()
    except Exception as exc:
        log.warning("Trade card render failed: %s", exc)
        return None
