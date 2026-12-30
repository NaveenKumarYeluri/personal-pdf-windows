"""Electronic signature creation & adaptive paper background removal."""

from __future__ import annotations

import io
import math
import numpy as np
from PIL import Image, ImageDraw, ImageFont


def extract_signature_ink_bytes(
    image_bytes: bytes,
    remove_bg: bool = True,
    threshold: int = 215,
) -> bytes:
    """
    Extract crisp signature ink from a scanned/photographed paper signature.
    Samples border pixels to estimate paper luminance, strips paper background
    to alpha=0, and enhances blue or dark ink with smooth antialiasing.
    """
    if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
        raise ValueError("Signature image bytes cannot be empty.")
    im = Image.open(io.BytesIO(bytes(image_bytes))).convert("RGBA")
    max_dim = 1400
    if max(im.width, im.height) > max_dim:
        im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    if not remove_bg:
        out = io.BytesIO()
        im.save(out, format="PNG")
        return out.getvalue()

    arr = np.array(im, dtype=np.float32)
    orig_alpha = arr[:, :, 3].copy()
    has_transparent = bool(np.any(orig_alpha < 32))
    if has_transparent and float(np.mean(orig_alpha < 32)) > 0.15 and bool(np.any(orig_alpha > 200)):
        out = io.BytesIO()
        im.save(out, format="PNG")
        return out.getvalue()

    if has_transparent:
        a_norm = orig_alpha[:, :, None] / 255.0
        arr[:, :, :3] = arr[:, :, :3] * a_norm + 255.0 * (1.0 - a_norm)

    h, w, _ = arr.shape
    border_t = max(2, int(min(w, h) * 0.08))

    # Perimeter mask for adaptive paper color estimation
    mask = np.zeros((h, w), dtype=bool)
    mask[:border_t, :] = True
    mask[-border_t:, :] = True
    mask[:, :border_t] = True
    mask[:, -border_t:] = True

    border_pixels = arr[mask][:, :3]
    bg_rgb = border_pixels.mean(axis=0) if len(border_pixels) else np.array([255.0, 255.0, 255.0])
    bg_lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]

    r = arr[:, :, 0]
    g = arr[:, :, 1]
    b = arr[:, :, 2]
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    min_lum = float(lum.min()) if lum.size else 0.0

    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold):
        thresh_val = 215.0
    else:
        thresh_val = max(0.0, min(255.0, float(threshold)))
    sensitivity = max(0.1, min(0.95, (thresh_val - 130.0) / 120.0))
    contrast_range = max(15.0, bg_lum - min_lum)
    cutoff = bg_lum - (contrast_range * (0.04 + (1.0 - sensitivity) * 0.42))
    color_tol = 25.0 * (sensitivity + 0.4)

    color_dist = np.sqrt((r - bg_rgb[0]) ** 2 + (g - bg_rgb[1]) ** 2 + (b - bg_rgb[2]) ** 2)
    is_paper = (lum >= cutoff) | (color_dist < color_tol)

    alpha = np.zeros((h, w), dtype=np.uint8)
    ink_mask = ~is_paper
    if np.any(ink_mask):
        delta = np.clip(cutoff - lum[ink_mask], 0.0, None)
        alpha_ratio = delta / max(10.0, cutoff - min_lum)
        alpha[ink_mask] = np.clip(np.round(255.0 * np.power(alpha_ratio, 0.75)), 0, 255).astype(np.uint8)

        is_blue = ink_mask & (b > r + 15.0) & (b > g + 10.0)
        is_dark = ink_mask & (~is_blue)

        arr[is_blue, 0] = np.minimum(25.0, r[is_blue])
        arr[is_blue, 1] = np.minimum(50.0, g[is_blue])
        arr[is_blue, 2] = np.maximum(120.0, b[is_blue])

        arr[is_dark, 0] = np.clip(r[is_dark] - 60.0, 0.0, 20.0)
        arr[is_dark, 1] = np.clip(g[is_dark] - 60.0, 0.0, 20.0)
        arr[is_dark, 2] = np.clip(b[is_dark] - 60.0, 0.0, 20.0)

    if has_transparent:
        alpha[orig_alpha < 16] = 0
    out_arr = np.dstack([np.clip(arr[:, :, :3], 0, 255).astype(np.uint8), alpha])
    out_im = Image.fromarray(out_arr, mode="RGBA")
    buf = io.BytesIO()
    out_im.save(buf, format="PNG")
    return buf.getvalue()


def render_typed_signature_png(
    name: str,
    color_hex: str = "#000000",
    font_style: str = "script",
) -> bytes:
    """Render a cursive/italic typed signature onto a transparent PNG."""
    text = name.strip() if isinstance(name, str) else ""
    if not text:
        text = "Signature"

    style_map = {
        "script": (
            r"C:\Windows\Fonts\segoesc.ttf",
            r"C:\Windows\Fonts\SCRIPTBL.TTF",
            r"C:\Windows\Fonts\BRUSHSCI.TTF",
            r"C:\Windows\Fonts\georgiai.ttf",
            r"C:\Windows\Fonts\timesi.ttf",
        ),
        "serif": (
            r"C:\Windows\Fonts\georgiai.ttf",
            r"C:\Windows\Fonts\timesi.ttf",
            r"C:\Windows\Fonts\segoesc.ttf",
        ),
        "classic": (
            r"C:\Windows\Fonts\timesi.ttf",
            r"C:\Windows\Fonts\georgiai.ttf",
            r"C:\Windows\Fonts\segoesc.ttf",
        ),
    }
    style_key = font_style.strip().lower() if isinstance(font_style, str) else "script"
    candidates = style_map.get(style_key, style_map["script"])

    font = None
    for candidate in candidates:
        try:
            font = ImageFont.truetype(candidate, 54)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default()

    hex_clean = color_hex.strip().lstrip("#") if isinstance(color_hex, str) else ""
    if len(hex_clean) == 3:
        hex_clean = "".join(ch * 2 for ch in hex_clean)
    try:
        if len(hex_clean) != 6:
            raise ValueError("Invalid hex color length")
        rgb = (int(hex_clean[0:2], 16), int(hex_clean[2:4], 16), int(hex_clean[4:6], 16), 255)
    except ValueError:
        rgb = (0, 0, 0, 255)

    scratch_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1), (0, 0, 0, 0)))
    bbox = scratch_draw.textbbox((0, 0), text, font=font)
    tw = max(1, bbox[2] - bbox[0])
    th = max(1, bbox[3] - bbox[1])
    pad_canvas = 20
    w = max(480, tw + pad_canvas * 2)
    h = max(140, th + pad_canvas * 2)

    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    x = max(pad_canvas, (w - tw) // 2 - bbox[0])
    y = max(8, (h - th) // 2 - bbox[1])
    draw.text((x, y), text, fill=rgb, font=font)

    # Crop tightly around non-transparent pixels
    alpha_bbox = im.getbbox()
    if alpha_bbox:
        pad = 12
        crop_box = (
            max(0, alpha_bbox[0] - pad),
            max(0, alpha_bbox[1] - pad),
            min(w, alpha_bbox[2] + pad),
            min(h, alpha_bbox[3] + pad),
        )
        im = im.crop(crop_box)

    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()
