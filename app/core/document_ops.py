"""Document-level PDF operations: split, merge, organize, watermark, Bates, security, export."""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from dataclasses import dataclass

import pymupdf

from app.core.fonts import resolve_mupdf_font
from app.core.ligatures import heal_pdf_text

A4_WIDTH = 595.28
A4_HEIGHT = 841.89


@dataclass
class PageOp:
    """Single page operation for organizer."""

    original_index: int | None  # None means insert blank page (matches neighbor/source size or A4)
    rotation_delta: int = 0


def parse_page_ranges(range_str: str, total_pages: int) -> list[tuple[int, int]]:
    """
    Validate and parse comma-separated 1-based page ranges like '1-3, 5, 7-10'.
    Raises ValueError on malformed or out-of-bounds input.
    """
    if not isinstance(range_str, str) or not range_str.strip():
        raise ValueError("Please enter page ranges (e.g. 1-2, 3-5).")
    if isinstance(total_pages, bool) or not isinstance(total_pages, int) or total_pages <= 0:
        raise ValueError("The PDF document contains no pages.")

    normalized = range_str.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    segments = [seg.strip() for seg in normalized.split(",") if seg.strip()]
    if not segments:
        raise ValueError("Please enter valid page ranges (e.g. 1-2, 3-5).")

    parsed: list[tuple[int, int]] = []
    for seg in segments:
        single_m = re.match(r"^(\d+)$", seg, re.ASCII)
        range_m = re.match(r"^(\d+)\s*-\s*(\d+)$", seg, re.ASCII)
        if not single_m and not range_m:
            raise ValueError(
                f'Invalid page range "{seg}". Use numbers and hyphens (e.g. 1-3, 5).'
            )
        if single_m:
            start = end = int(single_m.group(1))
        else:
            start = int(range_m.group(1))
            end = int(range_m.group(2))

        if start < 1 or end < 1:
            raise ValueError("Page numbers must be 1 or greater.")
        if start > total_pages or end > total_pages:
            raise ValueError(
                f"Range {start}-{end} exceeds document total pages ({total_pages})."
            )
        if start > end:
            raise ValueError(
                f'Invalid range "{seg}": start page ({start}) cannot exceed end page ({end}).'
            )
        parsed.append((start, end))
    return parsed


def _remap_toc_for_page_range(src_toc: list, start0: int, end0: int) -> list[list]:
    """Filter and rebase 1-based TOC entries falling within 0-based [start0, end0]."""
    sub_toc: list[list] = []
    prev_lvl = 0
    for item in src_toc or []:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        try:
            raw_lvl = int(item[0])
            p1 = int(item[2])
        except (TypeError, ValueError):
            continue
        if not (start0 + 1 <= p1 <= end0 + 1):
            continue
        lvl = max(1, raw_lvl)
        safe_lvl = 1 if prev_lvl == 0 else max(1, min(lvl, prev_lvl + 1))
        sub_toc.append([safe_lvl, str(item[1]), p1 - start0])
        prev_lvl = safe_lvl
    return sub_toc


def _clean_pdf_stem(base_name: str) -> str:
    if not isinstance(base_name, str):
        return "document"
    leaf = os.path.basename(base_name.replace("\\", "/").strip())
    clean = re.sub(r"\.pdf$", "", leaf, flags=re.I).strip()
    return clean or "document"


def split_pdf_by_ranges(
    pdf_bytes: bytes, range_str: str, base_name: str = "document"
) -> list[tuple[str, bytes]]:
    """Split PDF into separate PDF byte buffers matching the validated page ranges."""
    src = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        total_pages = len(src)
        ranges = parse_page_ranges(range_str, total_pages)
        src_toc = src.get_toc(simple=True) or []

        outputs: list[tuple[str, bytes]] = []
        clean_base = _clean_pdf_stem(base_name)
        seen_names: dict[str, int] = {}
        for start, end in ranges:
            out_doc = pymupdf.open()
            try:
                out_doc.insert_pdf(src, from_page=start - 1, to_page=end - 1)
                sub_toc = _remap_toc_for_page_range(src_toc, start - 1, end - 1)
                if sub_toc:
                    out_doc.set_toc(sub_toc)
                label = f"page_{start}" if start == end else f"pages_{start}-{end}"
                stem = f"{clean_base}_{label}"
                count = seen_names.get(stem, 0) + 1
                seen_names[stem] = count
                fname = f"{stem}.pdf" if count == 1 else f"{stem}_{count}.pdf"
                outputs.append((fname, out_doc.tobytes(deflate=True, garbage=3)))
            finally:
                out_doc.close()
        return outputs
    finally:
        src.close()


def split_pdf_every_n(
    pdf_bytes: bytes, pages_per_file: int = 1, base_name: str = "document"
) -> list[tuple[str, bytes]]:
    """Split PDF into consecutive chunks of at most pages_per_file pages each."""
    if isinstance(pages_per_file, bool) or not isinstance(pages_per_file, int) or pages_per_file < 1:
        raise ValueError("Pages per split file must be an integer of 1 or greater.")
    n = pages_per_file
    src = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        total_pages = len(src)
        if total_pages <= 0:
            raise ValueError("The PDF document contains no pages.")
        src_toc = src.get_toc(simple=True) or []
        outputs: list[tuple[str, bytes]] = []
        clean_base = _clean_pdf_stem(base_name)
        for start0 in range(0, total_pages, n):
            end0 = min(total_pages - 1, start0 + n - 1)
            out_doc = pymupdf.open()
            try:
                out_doc.insert_pdf(src, from_page=start0, to_page=end0)
                sub_toc = _remap_toc_for_page_range(src_toc, start0, end0)
                if sub_toc:
                    out_doc.set_toc(sub_toc)
                label = f"page_{start0 + 1}" if start0 == end0 else f"pages_{start0 + 1}-{end0 + 1}"
                outputs.append((f"{clean_base}_{label}.pdf", out_doc.tobytes(deflate=True, garbage=3)))
            finally:
                out_doc.close()
        return outputs
    finally:
        src.close()


def merge_pdfs(pdf_bytes_list: list[bytes]) -> bytes:
    """Concatenate multiple PDFs into one document while preserving/offsetting outlines."""
    if not pdf_bytes_list:
        raise ValueError("At least one PDF is required to merge.")
    merged = pymupdf.open()
    try:
        combined_toc: list[list] = []
        for raw in pdf_bytes_list:
            part = pymupdf.open(stream=raw, filetype="pdf")
            try:
                if part.needs_pass:
                    raise ValueError("Password-protected PDFs must be unlocked before combining.")
                page_offset = len(merged)
                part_len = len(part)
                part_toc = part.get_toc(simple=True) or []
                merged.insert_pdf(part)
            finally:
                part.close()
            if part_len <= 0:
                continue
            prev_lvl = 0
            for item in part_toc:
                if not isinstance(item, (list, tuple)) or len(item) < 3:
                    continue
                try:
                    raw_lvl = int(item[0])
                    raw_p1 = int(item[2])
                except (TypeError, ValueError):
                    continue
                lvl = max(1, raw_lvl)
                lvl = 1 if prev_lvl == 0 else min(lvl, prev_lvl + 1)
                safe_p1 = min(max(1, raw_p1), part_len)
                combined_toc.append([lvl, str(item[1]), page_offset + safe_p1])
                prev_lvl = lvl
        if combined_toc:
            merged.set_toc(combined_toc)
        return merged.tobytes(deflate=True, garbage=3)
    finally:
        merged.close()


def organize_pages(pdf_bytes: bytes, operations: list[PageOp]) -> bytes:
    """Rebuild PDF according to reorder, rotation, deletion, duplication, and blank-page ops."""
    src = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    out_doc = pymupdf.open()
    try:
        bates_cfg = strip_bates_from_doc(src)
        old_toc = src.get_toc(simple=True)
        old_to_new: dict[int, int] = {}

        for op in operations:
            if op.original_index is None:
                ref_rect = out_doc[-1].rect if len(out_doc) > 0 else (src[0].rect if len(src) > 0 else None)
                bw = ref_rect.width if ref_rect is not None else A4_WIDTH
                bh = ref_rect.height if ref_rect is not None else A4_HEIGHT
                page = out_doc.new_page(width=bw, height=bh)
                rot_d = 0 if isinstance(op.rotation_delta, bool) or not isinstance(op.rotation_delta, int) else op.rotation_delta
                if rot_d:
                    page.set_rotation(rot_d % 360)
            elif (
                not isinstance(op.original_index, bool)
                and isinstance(op.original_index, int)
                and 0 <= op.original_index < len(src)
            ):
                out_doc.insert_pdf(src, from_page=op.original_index, to_page=op.original_index)
                page = out_doc[-1]
                rot_d = 0 if isinstance(op.rotation_delta, bool) or not isinstance(op.rotation_delta, int) else op.rotation_delta
                if rot_d:
                    page.set_rotation((page.rotation + rot_d) % 360)
                old_to_new.setdefault(op.original_index + 1, len(out_doc))

        if len(out_doc) == 0:
            out_doc.new_page(width=A4_WIDTH, height=A4_HEIGHT)

        if src.metadata:
            out_doc.set_metadata(dict(src.metadata))

        if old_toc and old_to_new:
            remapped_toc: list[list] = []
            prev_lvl = 0
            for item in old_toc:
                if not isinstance(item, (list, tuple)) or len(item) < 3:
                    continue
                try:
                    lvl, p1 = int(item[0]), int(item[2])
                except (TypeError, ValueError):
                    continue
                if p1 not in old_to_new:
                    continue
                safe_lvl = 1 if prev_lvl == 0 else max(1, min(lvl, prev_lvl + 1))
                remapped_toc.append([safe_lvl, str(item[1]), old_to_new[p1]])
                prev_lvl = safe_lvl
            if remapped_toc:
                out_doc.set_toc(remapped_toc)

        if bates_cfg:
            apply_bates_to_doc(out_doc, **bates_cfg)

        return out_doc.tobytes(deflate=True, garbage=3)
    finally:
        out_doc.close()
        src.close()


def _hex_to_rgb01(hex_color: str) -> tuple[float, float, float]:
    if not isinstance(hex_color, str):
        return (0.0, 0.0, 0.0)
    clean = hex_color.strip().lstrip("#")
    if len(clean) == 3:
        clean = "".join(ch * 2 for ch in clean)
    if len(clean) != 6:
        return (0.0, 0.0, 0.0)
    try:
        return (
            int(clean[0:2], 16) / 255.0,
            int(clean[2:4], 16) / 255.0,
            int(clean[4:6], 16) / 255.0,
        )
    except ValueError:
        return (0.0, 0.0, 0.0)


def apply_watermark(
    pdf_bytes: bytes,
    text: str = "CONFIDENTIAL",
    angle: int = 45,
    opacity: float = 0.25,
    font_size: int = 48,
    color_hex: str = "#ff0000",
    font_family: str = "Helvetica",
) -> bytes:
    """Apply a centered vector text watermark across every page of the document."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        label = (text.strip() if isinstance(text, str) else "") or "CONFIDENTIAL"
        rgb = _hex_to_rgb01(color_hex)
        try:
            raw_opac = float(opacity) if not isinstance(opacity, bool) else 0.25
        except (TypeError, ValueError):
            raw_opac = 0.25
        if not math.isfinite(raw_opac):
            raw_opac = 0.25
        opac = max(0.05, min(1.0, raw_opac))

        try:
            raw_angle = float(angle) if not isinstance(angle, bool) else 45.0
        except (TypeError, ValueError):
            raw_angle = 45.0
        if not math.isfinite(raw_angle):
            raw_angle = 45.0

        if isinstance(font_size, bool) or not isinstance(font_size, (int, float)) or not math.isfinite(font_size):
            fsize = 48
        else:
            fsize = max(10, min(160, int(font_size)))

        fam_str = font_family if isinstance(font_family, str) else ""
        font = (
            pymupdf.Font("helv")
            if fam_str.lower() in ("helv", "helvetica")
            else resolve_mupdf_font(fam_str or "Helvetica", bold=True)
        )
        text_w = font.text_length(label, fontsize=fsize)
        text_h = fsize * 0.72

        for page in doc:
            rect = page.rect
            cx = rect.width / 2.0
            cy = rect.height / 2.0
            ctr = pymupdf.Point(cx, cy)
            orig = pymupdf.Point(cx - text_w / 2.0, cy + text_h / 2.0)
            mat = pymupdf.Matrix(raw_angle)
            rot = int(page.rotation or 0) % 360
            if rot == 0:
                tw = pymupdf.TextWriter(page.rect)
                tw.append(orig, label, font=font, fontsize=fsize)
                tw.write_text(page, color=rgb, opacity=opac, morph=(ctr, mat))
            else:
                td = pymupdf.open()
                try:
                    tp = td.new_page(width=rect.width, height=rect.height)
                    tw = pymupdf.TextWriter(tp.rect)
                    tw.append(orig, label, font=font, fontsize=fsize)
                    tw.write_text(tp, color=rgb, opacity=opac, morph=(ctr, mat))
                    page.show_pdf_page(page.mediabox, td, 0, rotate=rot)
                finally:
                    td.close()

        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


BATES_OCG_NAME = "PersonalPDF_Bates"
_BATES_CATALOG_KEY = "PersonalPDFBates"


def _safe_bates_int(value: object, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, float) and not math.isfinite(value):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


_VALID_BATES_POSITIONS: frozenset[str] = frozenset(
    {"bottom-left", "bottom-center", "bottom-right", "top-left", "top-center", "top-right"}
)


def normalize_bates_config(cfg: dict | None) -> dict | None:
    """Return canonical Bates numbering configuration dict, or None."""
    if not isinstance(cfg, dict) or not cfg:
        return None
    raw_fmt = cfg.get("fmt")
    fmt_val = raw_fmt if isinstance(raw_fmt, str) and raw_fmt.strip() else "Page {page} of {total}"
    raw_pos = cfg.get("position")
    pos_key = raw_pos.strip().lower() if isinstance(raw_pos, str) else ""
    pos_val = pos_key if pos_key in _VALID_BATES_POSITIONS else "bottom-center"
    raw_pref = cfg.get("prefix")
    pref_val = raw_pref.strip() if isinstance(raw_pref, str) else ""
    raw_col = cfg.get("color_hex")
    col_val = raw_col.strip() if isinstance(raw_col, str) and raw_col.strip() else "#333333"
    return {
        "fmt": fmt_val,
        "position": pos_val,
        "start_number": max(1, _safe_bates_int(cfg.get("start_number"), 1)),
        "prefix": pref_val,
        "font_size": max(7, min(36, _safe_bates_int(cfg.get("font_size"), 10))),
        "color_hex": col_val,
    }


def _pdf_ascii_string_literal(text: str) -> str:
    raw = text if isinstance(text, str) else str(text or "")
    escaped = _escape_pdf_str(raw)
    return f"({escaped})"


def strip_bates_from_doc(doc: pymupdf.Document) -> dict | None:
    """Remove any existing PersonalPDF Bates OCG markings from doc and return saved config if any."""
    ocgs = doc.get_ocgs() or {}
    oc_xrefs = {xref for xref, info in ocgs.items() if info.get("name") == BATES_OCG_NAME}
    key_type, key_val = doc.xref_get_key(doc.pdf_catalog(), _BATES_CATALOG_KEY)
    extracted: dict | None = None
    if key_type == "string" and key_val:
        try:
            raw_obj = json.loads(key_val)
            if isinstance(raw_obj, dict):
                extracted = normalize_bates_config(raw_obj)
        except Exception:
            extracted = None

    if not oc_xrefs and key_type == "null":
        return None

    if oc_xrefs:
        oc_alt = "|".join(str(x) for x in sorted(oc_xrefs))
        prop_re = re.compile(rf"/([A-Za-z0-9._-]+)\s+(?:{oc_alt})\s+0\s+R\b")
        for page in doc:
            _, props_raw = doc.xref_get_key(page.xref, "Resources/Properties")
            mc_names = prop_re.findall(props_raw or "")
            if not mc_names:
                continue
            mc_pat = b"|".join(re.escape(name.encode("ascii")) for name in mc_names)
            oc_block_re = re.compile(rb"/OC\s*/(" + mc_pat + rb")\s+BDC\b[\s\S]*?\bEMC")
            for c_xref in page.get_contents():
                stream = doc.xref_stream(c_xref)
                if not stream:
                    continue
                cleaned = oc_block_re.sub(b"", stream)
                if cleaned != stream:
                    doc.update_stream(c_xref, cleaned)

        # Unlink our removed Bates OCG cleanly so repeated edits don't accumulate stale layers
        for xref in oc_xrefs:
            try:
                doc.xref_set_key(xref, "Name", "(PersonalPDF_Bates_Old)")
            except Exception:
                pass
        ocp_type, ocp_val = doc.xref_get_key(doc.pdf_catalog(), "OCProperties")
        if ocp_type != "null":
            remaining = {x for x in ocgs if x not in oc_xrefs and ocgs[x].get("name") != "PersonalPDF_Bates_Old"}
            if not remaining:
                doc.xref_set_key(doc.pdf_catalog(), "OCProperties", "null")
            else:
                for x in oc_xrefs:
                    ref_tok = f"{x} 0 R"
                    for subkey in ("OCProperties/OCGs", "OCProperties/D/ON", "OCProperties/D/OFF", "OCProperties/D/Order"):
                        st, sv = doc.xref_get_key(doc.pdf_catalog(), subkey)
                        if st == "array" and ref_tok in sv:
                            updated_arr = re.sub(rf"\b{x}\s+0\s+R\s*", "", sv)
                            doc.xref_set_key(doc.pdf_catalog(), subkey, updated_arr)

    if key_type != "null":
        doc.xref_set_key(doc.pdf_catalog(), _BATES_CATALOG_KEY, "null")
    return extracted


def format_bates_label(fmt_str: str, page_num: int, last_num: int, prefix: str = "") -> str:
    """Render a single Bates/header/footer label from format template and optional prefix."""
    tmpl = fmt_str if isinstance(fmt_str, str) and fmt_str.strip() else "Page {page} of {total}"
    label = tmpl.replace("{page}", str(page_num)).replace("{total}", str(last_num))
    clean_pref = prefix.strip() if isinstance(prefix, str) else ""
    return f"{clean_pref} {label}" if clean_pref else label


def apply_bates_to_doc(
    doc: pymupdf.Document,
    fmt: str = "Page {page} of {total}",
    position: str = "bottom-center",
    start_number: int = 1,
    prefix: str = "",
    font_size: int = 10,
    color_hex: str = "#333333",
) -> dict[int, tuple[str, tuple[float, float, float, float]]]:
    """Strip prior PersonalPDF Bates numbers (if any) and draw crisp vector Bates text onto doc."""
    strip_bates_from_doc(doc)
    cfg = normalize_bates_config(
        {
            "fmt": fmt,
            "position": position,
            "start_number": start_number,
            "prefix": prefix,
            "font_size": font_size,
            "color_hex": color_hex,
        }
    )
    assert cfg is not None

    total = len(doc)
    start_num = cfg["start_number"]
    fsize = cfg["font_size"]
    rgb = _hex_to_rgb01(cfg["color_hex"])
    pref = cfg["prefix"]
    fmt_str = cfg["fmt"]
    pos_str = cfg["position"]
    font = pymupdf.Font("helv")

    oc_xref = doc.add_ocg(BATES_OCG_NAME, on=True)
    doc.xref_set_key(
        doc.pdf_catalog(),
        _BATES_CATALOG_KEY,
        _pdf_ascii_string_literal(json.dumps(cfg, ensure_ascii=True)),
    )

    placed: dict[int, tuple[str, tuple[float, float, float, float]]] = {}
    for idx, page in enumerate(doc):
        num = start_num + idx
        last_num = start_num + total - 1
        label = format_bates_label(fmt_str, num, last_num, pref)
        tw = font.text_length(label, fontsize=fsize)
        w, h = page.rect.width, page.rect.height

        if pos_str == "bottom-left":
            x, y = 35.0, h - 24.0
        elif pos_str == "bottom-right":
            x, y = max(20.0, w - tw - 35.0), h - 24.0
        elif pos_str == "top-left":
            x, y = 35.0, 28.0
        elif pos_str == "top-center":
            x, y = max(20.0, (w - tw) / 2.0), 28.0
        elif pos_str == "top-right":
            x, y = max(20.0, w - tw - 35.0), 28.0
        else:  # bottom-center
            x, y = max(20.0, (w - tw) / 2.0), h - 24.0

        rot = int(page.rotation or 0) % 360
        pt_raw = pymupdf.Point(x, y) * page.derotation_matrix if rot else pymupdf.Point(x, y)
        page.insert_text(pt_raw, label, fontname="helv", fontsize=fsize, color=rgb, rotate=rot, oc=oc_xref)
        placed[idx] = (label, (x - 4.0, y - fsize * 1.4, x + tw + 4.0, y + fsize * 0.6))
    return placed


def apply_bates_numbering(
    pdf_bytes: bytes,
    fmt: str = "Page {page} of {total}",
    position: str = "bottom-center",
    start_number: int = 1,
    prefix: str = "",
    font_size: int = 10,
    color_hex: str = "#333333",
) -> bytes:
    """Apply dynamic header/footer page or Bates numbering to every page without overlapping prior Bates."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        apply_bates_to_doc(
            doc,
            fmt=fmt,
            position=position,
            start_number=start_number,
            prefix=prefix,
            font_size=font_size,
            color_hex=color_hex,
        )
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def get_metadata(pdf_bytes: bytes) -> dict[str, str | int]:
    """Read document metadata dictionary and page count."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        meta = doc.metadata or {}
        return {
            "title": meta.get("title") or "",
            "author": meta.get("author") or "",
            "subject": meta.get("subject") or "",
            "keywords": meta.get("keywords") or "",
            "creator": meta.get("creator") or "",
            "producer": meta.get("producer") or "",
            "pageCount": len(doc),
        }
    finally:
        doc.close()


def update_metadata(pdf_bytes: bytes, meta: dict[str, str]) -> bytes:
    """Update PDF Title, Author, Subject, and Keywords."""
    if not isinstance(meta, dict):
        return pdf_bytes
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        current = dict(doc.metadata or {})
        for key in ("title", "author", "subject", "keywords", "creator"):
            if key in meta:
                val = meta[key]
                current[key] = "" if val is None else str(val)
        doc.set_metadata(current)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def encrypt_pdf_aes256(
    pdf_bytes: bytes,
    password: str,
    allow_print: bool = True,
    allow_copy: bool = True,
) -> bytes:
    """Password-protect a PDF using AES-256 encryption."""
    if not isinstance(password, str) or not password.strip():
        raise ValueError("A non-empty password is required to encrypt the PDF.")
    pw = password
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        perms = pymupdf.PDF_PERM_ACCESSIBILITY
        if allow_print:
            perms |= pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_PRINT_HQ
        if allow_copy:
            perms |= pymupdf.PDF_PERM_COPY
        return doc.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=pw,
            owner_pw=pw,
            permissions=perms,
            deflate=True,
            garbage=3,
        )
    finally:
        doc.close()


def flatten_form_fields(pdf_bytes: bytes) -> tuple[bytes, int]:
    """Bake interactive PDF form widgets permanently into page graphics."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        widget_count = sum(1 for page in doc for _ in page.widgets())
        if widget_count == 0:
            return pdf_bytes, 0
        doc.bake(annots=False, widgets=True)
        return doc.tobytes(deflate=True, garbage=3), widget_count
    finally:
        doc.close()


def export_page_image(
    pdf_bytes: bytes, page_idx: int, dpi: int = 200, fmt: str = "png"
) -> bytes:
    """Render a single PDF page to PNG or JPEG bytes."""
    if isinstance(page_idx, bool) or not isinstance(page_idx, int):
        raise ValueError("Page index must be an integer.")
    if isinstance(dpi, bool) or not isinstance(dpi, int) or dpi < 1:
        raise ValueError("Export DPI must be an integer of 1 or greater.")
    dpi_val = dpi
    fmt_val = fmt.strip().lower() if isinstance(fmt, str) else ""
    if fmt_val not in ("png", "jpg", "jpeg"):
        raise ValueError(f"Unsupported export image format: {fmt!r}. Use 'png', 'jpg', or 'jpeg'.")
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if len(doc) == 0:
            raise ValueError("The PDF document contains no pages.")
        page = doc[max(0, min(page_idx, len(doc) - 1))]
        zoom = dpi_val / 72.0
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes(output=fmt_val)
    finally:
        doc.close()


def _extract_page_clean_text(page: pymupdf.Page) -> str:
    rot = int(page.rotation or 0) % 360
    rm = page.rotation_matrix if rot else None
    raw_blocks = page.get_text("blocks") or []
    text_blocks = [b for b in raw_blocks if len(b) >= 7 and b[6] == 0 and str(b[4]).strip()]
    if text_blocks:
        def _block_key(b: tuple) -> tuple[int, float]:
            r = pymupdf.Rect(b[:4]) * rm if rm is not None else pymupdf.Rect(b[:4])
            return (int(round(float(r.y0) / 4.0)), float(r.x0))

        text_blocks.sort(key=_block_key)
        return "\n\n".join(heal_pdf_text(str(b[4])).strip() for b in text_blocks)
    return heal_pdf_text(page.get_text("text")).strip()


def extract_clean_text(pdf_bytes: bytes) -> str:
    """Extract healed plain text from all pages of the PDF in visual reading order."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        chunks: list[str] = []
        for idx, page in enumerate(doc):
            txt = _extract_page_clean_text(page)
            chunks.append(f"--- Page {idx + 1} ---\n{txt.strip()}\n")
        return "\n".join(chunks)
    finally:
        doc.close()


def write_bytes_atomic(dest_path: str, data: bytes) -> None:
    """Write PDF safely through a unique sibling temp file before replacing the destination."""
    parent = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(parent, exist_ok=True)
    base = os.path.basename(dest_path)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{base}.", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, dest_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def list_attachments(pdf_bytes: bytes) -> list[dict[str, str | int]]:
    """Return embedded file attachment entries ({name, size, desc}) inside pdf_bytes."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        items: list[dict[str, str | int]] = []
        for name in doc.embfile_names() or []:
            info = doc.embfile_info(name) or {}
            raw_sz = info.get("size")
            if raw_sz is None:
                raw_sz = info.get("length")
            items.append(
                {
                    "name": str(name),
                    "size": max(0, _safe_bates_int(raw_sz, 0)),
                    "desc": str(info.get("description") or info.get("desc") or ""),
                }
            )
        return items
    finally:
        doc.close()


def extract_attachment(pdf_bytes: bytes, name: str) -> bytes:
    """Return raw bytes for a named embedded file attachment."""
    if not isinstance(name, str) or not name:
        raise KeyError(f"Attachment not found: {name!r}")
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if name not in (doc.embfile_names() or []):
            raise KeyError(f"Attachment not found: {name}")
        return bytes(doc.embfile_get(name))
    finally:
        doc.close()


def add_attachment(pdf_bytes: bytes, name: str, data: bytes, desc: str = "") -> bytes:
    """Embed a file attachment into pdf_bytes (replacing any existing entry with the same name)."""
    clean_name = os.path.basename(name.strip()) if isinstance(name, str) else ""
    if not clean_name:
        raise ValueError("Attachment filename cannot be empty.")
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("Attachment data must be bytes.")
    clean_desc = desc if isinstance(desc, str) else ""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if clean_name in (doc.embfile_names() or []):
            doc.embfile_del(clean_name)
        doc.embfile_add(clean_name, bytes(data), filename=clean_name, desc=clean_desc)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def remove_attachment(pdf_bytes: bytes, name: str) -> bytes:
    """Remove a named embedded file attachment from pdf_bytes."""
    if not isinstance(name, str) or not name:
        return pdf_bytes
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if name not in (doc.embfile_names() or []):
            return pdf_bytes
        doc.embfile_del(name)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def sanitize_pdf(
    pdf_bytes: bytes,
    *,
    strip_metadata: bool = True,
    strip_attachments: bool = True,
    strip_js: bool = True,
    strip_annots: bool = False,
) -> tuple[bytes, dict[str, int]]:
    """Strip hidden metadata, attachments, JS actions, and optional annotations with GC rewrite."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        removed = {"metadata": 0, "attachments": 0, "actions": 0, "annots": 0}
        if strip_metadata:
            cur_meta = doc.metadata or {}
            removed["metadata"] = sum(1 for v in cur_meta.values() if v)
            doc.set_metadata({})
            try:
                doc.del_xml_metadata()
            except Exception:
                pass
        if strip_attachments:
            names = list(doc.embfile_names() or [])
            for name in names:
                doc.embfile_del(name)
                removed["attachments"] += 1
        if strip_js:
            catalog = doc.pdf_catalog()
            for key in ("OpenAction", "AA", "Names/JavaScript"):
                try:
                    kind, _val = doc.xref_get_key(catalog, key)
                    if kind != "null":
                        doc.xref_set_key(catalog, key, "null")
                        removed["actions"] += 1
                except Exception:
                    pass
            for page in doc:
                try:
                    kind, _val = doc.xref_get_key(page.xref, "AA")
                    if kind != "null":
                        doc.xref_set_key(page.xref, "AA", "null")
                        removed["actions"] += 1
                except Exception:
                    pass
        if strip_annots:
            for page in doc:
                for annot in list(page.annots() or []):
                    page.delete_annot(annot)
                    removed["annots"] += 1
        out_bytes = doc.tobytes(clean=True, garbage=4, deflate=True)
        return out_bytes, removed
    finally:
        doc.close()


def optimize_pdf(
    pdf_bytes: bytes,
    *,
    image_dpi: int = 150,
    jpeg_quality: int = 75,
    garbage: int = 4,
    deflate: bool = True,
) -> tuple[bytes, int, int]:
    """Compress PDF via optional image downsampling, stream deflate, and garbage collection."""
    orig_size = len(pdf_bytes)
    safe_dpi = max(72, min(600, _safe_bates_int(image_dpi, 150)))
    safe_q = max(20, min(100, _safe_bates_int(jpeg_quality, 75)))
    safe_gc = max(0, min(4, _safe_bates_int(garbage, 4)))
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if hasattr(doc, "rewrite_images"):
            try:
                doc.rewrite_images(
                    dpi_threshold=safe_dpi,
                    dpi_target=safe_dpi,
                    quality=safe_q,
                )
            except Exception:
                pass
        opt_bytes = doc.tobytes(clean=True, garbage=safe_gc, deflate=bool(deflate))
        return opt_bytes, orig_size, len(opt_bytes)
    finally:
        doc.close()


def set_toc_entries(pdf_bytes: bytes, entries: list) -> bytes:
    """Replace PDF outline/TOC with normalized monotonic [level, title, page_1based] entries."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        total = max(1, len(doc))
        norm: list[list] = []
        prev_lvl = 0
        for item in entries or []:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            lvl = max(1, _safe_bates_int(item[0], 1))
            lvl = 1 if not norm else min(lvl, prev_lvl + 1)
            title = str(item[1] or "").strip() or "Untitled"
            p1 = max(1, min(total, _safe_bates_int(item[2], 1)))
            norm.append([lvl, title, p1])
            prev_lvl = lvl
        doc.set_toc(norm)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def _safe_margin(val: object) -> float:
    if isinstance(val, bool):
        return 0.0
    try:
        num = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, num) if math.isfinite(num) else 0.0


def crop_pages(
    pdf_bytes: bytes,
    *,
    left: float = 0.0,
    top: float = 0.0,
    right: float = 0.0,
    bottom: float = 0.0,
    page_indices: list[int] | None = None,
    reset: bool = False,
) -> bytes:
    """Apply margin-based CropBox cropping (or reset CropBox to MediaBox) on selected pages."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        targets = (
            [i for i in page_indices if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(doc)]
            if page_indices is not None
            else list(range(len(doc)))
        )
        ml, mt, mr, mb = _safe_margin(left), _safe_margin(top), _safe_margin(right), _safe_margin(bottom)
        for idx in targets:
            page = doc[idx]
            media = page.mediabox
            if reset:
                page.set_cropbox(media)
                continue
            new_rect = pymupdf.Rect(
                media.x0 + ml,
                media.y0 + mt,
                media.x1 - mr,
                media.y1 - mb,
            )
            if new_rect.width < 10.0 or new_rect.height < 10.0:
                raise ValueError(f"Crop margins are too large for page {idx + 1}.")
            page.set_cropbox(new_rect)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


_PAGE_BOX_NAMES: tuple[str, ...] = ("MediaBox", "CropBox", "BleedBox", "TrimBox", "ArtBox")


def get_page_boxes(pdf_bytes: bytes, page_idx: int = 0) -> dict[str, tuple[float, float, float, float]]:
    """Return PDF page geometry boxes (x0, y0, x1, y1) for page_idx."""
    safe_idx = 0 if isinstance(page_idx, bool) or not isinstance(page_idx, int) else page_idx
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if len(doc) == 0:
            raise ValueError("The PDF document contains no pages.")
        page = doc[max(0, min(safe_idx, len(doc) - 1))]
        return {
            "MediaBox": tuple(float(v) for v in page.mediabox),
            "CropBox": tuple(float(v) for v in page.cropbox),
            "BleedBox": tuple(float(v) for v in page.bleedbox),
            "TrimBox": tuple(float(v) for v in page.trimbox),
            "ArtBox": tuple(float(v) for v in page.artbox),
        }
    finally:
        doc.close()


def set_page_box(
    pdf_bytes: bytes,
    box_name: str,
    rect: tuple[float, float, float, float],
    page_indices: list[int] | None = None,
) -> bytes:
    """Update a named PDF page geometry box on selected pages."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if box_name not in _PAGE_BOX_NAMES:
        raise ValueError(f"Unsupported page box: {box_name!r}")
    if not isinstance(rect, (tuple, list)) or len(rect) != 4:
        raise ValueError("Page box rect must contain exactly 4 finite numbers.")
    coords: list[float] = []
    for v in rect:
        if isinstance(v, bool):
            raise ValueError("Page box coordinates must be finite numbers.")
        try:
            fv = float(v)
        except (TypeError, ValueError) as err:
            raise ValueError("Page box coordinates must be finite numbers.") from err
        if not math.isfinite(fv):
            raise ValueError("Page box coordinates must be finite numbers.")
        coords.append(fv)
    r = pymupdf.Rect(coords[0], coords[1], coords[2], coords[3])
    if r.width < 10.0 or r.height < 10.0:
        raise ValueError("Page box dimensions must be at least 10×10 pt.")
    setter_name = f"set_{box_name.lower()}"
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        targets = (
            [i for i in page_indices if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(doc)]
            if page_indices is not None
            else list(range(len(doc)))
        )
        for idx in targets:
            getattr(doc[idx], setter_name)(r)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


PAGE_SIZE_PRESETS: dict[str, tuple[float, float]] = {
    "A4": (595.28, 841.89),
    "Letter": (612.0, 792.0),
    "Legal": (612.0, 1008.0),
    "A3": (841.89, 1190.55),
}


def resize_pages(
    pdf_bytes: bytes,
    target_width: float,
    target_height: float,
    page_indices: list[int] | None = None,
) -> bytes:
    """Scale selected PDF pages to fit target_width × target_height (pt) preserving aspect ratio."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(target_width, bool) or isinstance(target_height, bool):
        raise ValueError("Target page dimensions must be positive numbers.")
    try:
        tw, th = float(target_width), float(target_height)
    except (TypeError, ValueError) as err:
        raise ValueError("Target page dimensions must be finite and at least 36×36 pt.") from err
    if not (math.isfinite(tw) and math.isfinite(th) and tw >= 36.0 and th >= 36.0):
        raise ValueError("Target page dimensions must be finite and at least 36×36 pt.")
    src = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    out = pymupdf.open()
    try:
        targets = (
            {i for i in page_indices if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(src)}
            if page_indices is not None
            else set(range(len(src)))
        )
        for idx in range(len(src)):
            if idx not in targets:
                out.insert_pdf(src, from_page=idx, to_page=idx)
                continue
            sp = src[idx]
            np = out.new_page(width=tw, height=th)
            sr = sp.rect
            scale = min(tw / max(1.0, sr.width), th / max(1.0, sr.height))
            dw, dh = sr.width * scale, sr.height * scale
            dx, dy = (tw - dw) / 2.0, (th - dh) / 2.0
            np.show_pdf_page(pymupdf.Rect(dx, dy, dx + dw, dy + dh), src, idx, keep_proportion=True)
        return out.tobytes(deflate=True, garbage=3)
    finally:
        out.close()
        src.close()


def impose_pages(pdf_bytes: bytes, mode: str = "none") -> bytes:
    """Arrange PDF pages into 2-up, 4-up, or folded booklet imposition sheets."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(mode, str):
        raise ValueError(f"Unsupported imposition mode: {mode!r}. Use 'none', '2up', '4up', or 'booklet'.")
    raw = bytes(pdf_bytes)
    norm = mode.strip().lower()
    if norm in ("none", "1up", ""):
        return raw
    if norm not in ("2up", "4up", "booklet"):
        raise ValueError(f"Unsupported imposition mode: {mode!r}. Use 'none', '2up', '4up', or 'booklet'.")

    src = pymupdf.open(stream=raw, filetype="pdf")
    out = pymupdf.open()
    try:
        n = len(src)
        if n == 0:
            return raw
        ref_w, ref_h = src[0].rect.width, src[0].rect.height
        if norm == "2up":
            sw, sh = ref_h, ref_w
            for i in range(0, n, 2):
                sheet = out.new_page(width=sw, height=sh)
                for col, idx in enumerate((i, i + 1)):
                    if idx >= n:
                        break
                    cell = pymupdf.Rect(col * (sw / 2.0), 0, (col + 1) * (sw / 2.0), sh)
                    sheet.show_pdf_page(cell, src, idx, keep_proportion=True)
        elif norm == "4up":
            sw, sh = ref_w, ref_h
            cw, ch = sw / 2.0, sh / 2.0
            for i in range(0, n, 4):
                sheet = out.new_page(width=sw, height=sh)
                for slot in range(4):
                    idx = i + slot
                    if idx >= n:
                        break
                    r_i, c_i = divmod(slot, 2)
                    cell = pymupdf.Rect(c_i * cw, r_i * ch, (c_i + 1) * cw, (r_i + 1) * ch)
                    sheet.show_pdf_page(cell, src, idx, keep_proportion=True)
        else:  # booklet (folded spreads padded to multiple of 4)
            total = ((n + 3) // 4) * 4
            sw, sh = ref_h, ref_w
            order: list[tuple[int | None, int | None]] = []
            lo, hi = 0, total - 1
            while lo < hi:
                order.append((hi if hi < n else None, lo if lo < n else None))
                lo += 1
                hi -= 1
                if lo < hi:
                    order.append((lo if lo < n else None, hi if hi < n else None))
                    lo += 1
                    hi -= 1
            for left_i, right_i in order:
                sheet = out.new_page(width=sw, height=sh)
                if left_i is not None:
                    sheet.show_pdf_page(pymupdf.Rect(0, 0, sw / 2.0, sh), src, left_i, keep_proportion=True)
                if right_i is not None:
                    sheet.show_pdf_page(pymupdf.Rect(sw / 2.0, 0, sw, sh), src, right_i, keep_proportion=True)
        return out.tobytes(deflate=True, garbage=3)
    finally:
        out.close()
        src.close()


def _escape_pdf_str(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )


def _unescape_pdf_str(value: str) -> str:
    return re.sub(
        r"\\([\\()rn])",
        lambda m: {"r": "\r", "n": "\n"}.get(m.group(1), m.group(1)),
        value,
    )


def export_form_data(pdf_bytes: bytes, fmt: str = "json") -> bytes:
    """Export interactive PDF form field values as JSON, FDF, or XFDF bytes."""
    import xml.etree.ElementTree as ET

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    fmt_val = (fmt or "").strip().lower() if isinstance(fmt, str) else ""
    if fmt_val not in ("json", "fdf", "xfdf"):
        raise ValueError(f"Unsupported form data format: {fmt!r}. Use 'json', 'fdf', or 'xfdf'.")

    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        fields: dict[str, str] = {}
        for page in doc:
            for w in page.widgets() or []:
                fname = str(w.field_name or "").strip()
                if fname:
                    fields[fname] = "" if w.field_value is None else str(w.field_value)
    finally:
        doc.close()

    if fmt_val == "json":
        return json.dumps(fields, indent=2, ensure_ascii=False).encode("utf-8")
    if fmt_val == "xfdf":
        root = ET.Element("xfdf", {"xmlns": "http://ns.adobe.com/xfdf/", "xml:space": "preserve"})
        f_el = ET.SubElement(root, "fields")
        for k, v in fields.items():
            field_el = ET.SubElement(f_el, "field", {"name": k})
            val_el = ET.SubElement(field_el, "value")
            val_el.text = v
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)
    # FDF 1.2
    entries = "".join(f"<< /T ({_escape_pdf_str(k)}) /V ({_escape_pdf_str(v)}) >>\n" for k, v in fields.items())
    fdf = f"%FDF-1.2\n1 0 obj\n<< /FDF << /Fields [\n{entries}] >> >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
    return fdf.encode("latin-1", errors="replace")


def import_form_data(pdf_bytes: bytes, data: bytes, fmt: str = "json") -> tuple[bytes, int]:
    """Import JSON, FDF, or XFDF field values into matching PDF widgets; returns (bytes, updated_count)."""
    import xml.etree.ElementTree as ET

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    fmt_val = (fmt or "").strip().lower() if isinstance(fmt, str) else ""
    if fmt_val not in ("json", "fdf", "xfdf"):
        raise ValueError(f"Unsupported form data format: {fmt!r}. Use 'json', 'fdf', or 'xfdf'.")
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("Form data must be bytes.")

    values: dict[str, str] = {}
    if fmt_val == "json":
        parsed = json.loads(data.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON form data must be an object mapping field names to values.")
        values = {str(k): "" if v is None else str(v) for k, v in parsed.items()}
    elif fmt_val == "xfdf":
        root = ET.fromstring(data.decode("utf-8"))
        for el in root.iter():
            if el.tag.endswith("field") and "name" in el.attrib:
                val_text = ""
                for ch in el:
                    if ch.tag.endswith("value") and ch.text is not None:
                        val_text = ch.text
                        break
                values[el.attrib["name"]] = val_text
    else:  # FDF
        txt = data.decode("latin-1", errors="replace")
        for m in re.finditer(r"/T\s*\(((?:\\.|[^\\)])*)\)\s*/V\s*\(((?:\\.|[^\\)])*)\)", txt):
            key = _unescape_pdf_str(m.group(1))
            val = _unescape_pdf_str(m.group(2))
            values[key] = val

    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        updated = 0
        for page in doc:
            for w in page.widgets() or []:
                fname = str(w.field_name or "").strip()
                if fname in values:
                    w.field_value = values[fname]
                    w.update()
                    updated += 1
        return doc.tobytes(deflate=True, garbage=3), updated
    finally:
        doc.close()


def get_form_field_details(pdf_bytes: bytes) -> list[dict]:
    """Return metadata dicts for all interactive form widgets across all pages."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        fields: list[dict] = []
        for pno, page in enumerate(doc):
            for w in page.widgets() or []:
                flags = int(getattr(w, "field_flags", 0) or 0)
                fields.append(
                    {
                        "page_idx": pno,
                        "name": str(w.field_name or ""),
                        "type": str(getattr(w, "field_type_string", "") or ""),
                        "value": "" if w.field_value is None else str(w.field_value),
                        "tooltip": str(getattr(w, "field_label", "") or ""),
                        "required": bool(flags & getattr(pymupdf, "PDF_FIELD_IS_REQUIRED", 2)),
                        "read_only": bool(flags & getattr(pymupdf, "PDF_FIELD_IS_READ_ONLY", 1)),
                        "max_len": int(getattr(w, "text_maxlen", 0) or 0),
                        "choices": list(getattr(w, "choice_values", None) or []),
                    }
                )
        return fields
    finally:
        doc.close()


def update_form_field_properties(
    pdf_bytes: bytes,
    page_idx: int,
    field_name: str,
    *,
    tooltip: str | None = None,
    value: str | None = None,
    required: bool | None = None,
    read_only: bool | None = None,
    max_len: int | None = None,
    choices: list[str] | None = None,
) -> bytes:
    """Update properties of a named PDF form widget on page_idx."""
    if isinstance(page_idx, bool) or not isinstance(page_idx, int):
        return pdf_bytes
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if not (0 <= page_idx < len(doc)):
            return pdf_bytes
        req_flag = getattr(pymupdf, "PDF_FIELD_IS_REQUIRED", 2)
        ro_flag = getattr(pymupdf, "PDF_FIELD_IS_READ_ONLY", 1)
        changed = False
        safe_max_len: int | None = None
        if max_len is not None:
            safe_max_len = max(0, _safe_bates_int(max_len, 0))
        for w in doc[page_idx].widgets() or []:
            if str(w.field_name or "") != field_name:
                continue
            if tooltip is not None:
                w.field_label = str(tooltip)
            if value is not None:
                w.field_value = str(value)
            flags = int(getattr(w, "field_flags", 0) or 0)
            if required is not None:
                flags = (flags | req_flag) if required else (flags & ~req_flag)
            if read_only is not None:
                flags = (flags | ro_flag) if read_only else (flags & ~ro_flag)
            w.field_flags = flags
            if safe_max_len is not None:
                w.text_maxlen = safe_max_len
            if choices is not None and hasattr(w, "choice_values"):
                try:
                    w.choice_values = [str(c) for c in choices]
                except Exception:
                    pass
            w.update()
            if tooltip is not None:
                doc.xref_set_key(w.xref, "TU", _pdf_ascii_string_literal(str(tooltip)))
            if required is not None or read_only is not None:
                doc.xref_set_key(w.xref, "Ff", str(flags))
            if safe_max_len is not None:
                doc.xref_set_key(w.xref, "MaxLen", str(safe_max_len))
            changed = True
            break
        return doc.tobytes(deflate=True, garbage=3) if changed else pdf_bytes
    finally:
        doc.close()


_FORM_FIELD_TYPE_MAP: dict[str, int] = {
    "text": pymupdf.PDF_WIDGET_TYPE_TEXT,
    "checkbox": pymupdf.PDF_WIDGET_TYPE_CHECKBOX,
    "radio": pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON,
    "dropdown": pymupdf.PDF_WIDGET_TYPE_COMBOBOX,
    "listbox": pymupdf.PDF_WIDGET_TYPE_LISTBOX,
    "button": pymupdf.PDF_WIDGET_TYPE_BUTTON,
    "signature": pymupdf.PDF_WIDGET_TYPE_SIGNATURE,
}


def add_form_field(
    pdf_bytes: bytes,
    page_idx: int,
    field_type: str,
    field_name: str,
    rect: tuple[float, float, float, float],
    *,
    value: str = "",
    choices: list[str] | None = None,
) -> bytes:
    """Create a new interactive PDF form widget on page_idx."""
    ft_key = (field_type or "").strip().lower() if isinstance(field_type, str) else ""
    if ft_key not in _FORM_FIELD_TYPE_MAP:
        raise ValueError(f"Unsupported form field type: {field_type!r}")
    clean_name = field_name.strip() if isinstance(field_name, str) else ""
    if not clean_name:
        raise ValueError("Form field name cannot be empty.")
    if not isinstance(rect, (tuple, list)) or len(rect) != 4:
        raise ValueError("Form field rect must contain exactly 4 finite numbers.")
    r_coords: list[float] = []
    for v in rect:
        if isinstance(v, bool):
            raise ValueError("Form field rect coordinates must be finite numbers.")
        try:
            fv = float(v)
        except (TypeError, ValueError) as err:
            raise ValueError("Form field rect coordinates must be finite numbers.") from err
        if not math.isfinite(fv):
            raise ValueError("Form field rect coordinates must be finite numbers.")
        r_coords.append(fv)
    w_rect = pymupdf.Rect(r_coords[0], r_coords[1], r_coords[2], r_coords[3])
    if w_rect.width < 4.0 or w_rect.height < 4.0:
        raise ValueError("Form field rect must be at least 4×4 pt.")
    safe_idx = 0 if isinstance(page_idx, bool) or not isinstance(page_idx, int) else page_idx
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if not (0 <= safe_idx < len(doc)):
            raise ValueError(f"Page index {safe_idx} out of range.")
        w = pymupdf.Widget()
        w.field_type = _FORM_FIELD_TYPE_MAP[ft_key]
        w.field_name = clean_name
        w.rect = w_rect
        if ft_key == "checkbox":
            w.field_value = value in ("Yes", "true", "True", "1", "On")
        elif value:
            w.field_value = str(value)
        if ft_key in ("dropdown", "listbox") and choices:
            w.choice_values = [str(c) for c in choices]
        doc[safe_idx].add_widget(w)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def reset_form_fields(pdf_bytes: bytes) -> tuple[bytes, int]:
    """Reset interactive PDF form fields to their /DV default value (or empty/unchecked)."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        reset_count = 0
        for page in doc:
            for w in page.widgets() or []:
                dv_kind, dv_val = doc.xref_get_key(w.xref, "DV")
                default_val = dv_val if dv_kind == "string" else None
                if w.field_type == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
                    w.field_value = default_val in ("Yes", "On")
                elif w.field_type in (pymupdf.PDF_WIDGET_TYPE_BUTTON, pymupdf.PDF_WIDGET_TYPE_SIGNATURE):
                    continue
                else:
                    target_val = "" if default_val is None else str(default_val)
                    w.field_value = target_val
                w.update()
                if w.field_type != pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
                    target_val = "" if default_val is None else str(default_val)
                    doc.xref_set_key(w.xref, "V", _pdf_ascii_string_literal(target_val))
                reset_count += 1
        return (doc.tobytes(deflate=True, garbage=3) if reset_count else raw), reset_count
    finally:
        doc.close()


def find_missing_required_fields(pdf_bytes: bytes) -> list[dict]:
    """Return list of required form fields ({page_idx, name, rect}) whose current value is empty."""
    req_flag = getattr(pymupdf, "PDF_FIELD_IS_REQUIRED", 2)
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        missing: list[dict] = []
        for pno, page in enumerate(doc):
            for w in page.widgets() or []:
                flags = int(getattr(w, "field_flags", 0) or 0)
                if not (flags & req_flag):
                    continue
                val = w.field_value
                is_toggle = w.field_type in (
                    pymupdf.PDF_WIDGET_TYPE_CHECKBOX,
                    pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON,
                )
                is_empty = (
                    (val is None)
                    or (isinstance(val, str) and not val.strip())
                    or (val is False)
                    or (is_toggle and str(val) == "Off")
                )
                if is_empty:
                    missing.append(
                        {
                            "page_idx": pno,
                            "name": str(w.field_name or ""),
                            "rect": tuple(float(v) for v in w.rect),
                        }
                    )
        return missing
    finally:
        doc.close()


REDACTION_PATTERN_PRESETS: dict[str, str] = {
    "Email": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    "US SSN": r"\b\d{3}-\d{2}-\d{4}\b",
    "Phone": r"\b(?:\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}\b",
    "Credit Card": r"\b(?:\d{4}[-\s]?){3}\d{4}\b",
}


def search_and_redact_pdf(
    pdf_bytes: bytes,
    pattern: str,
    *,
    is_regex: bool = False,
    case_sensitive: bool = False,
    strip_metadata: bool = True,
) -> tuple[bytes, int]:
    """Find all matching text/regex hits across all pages, redact permanently, and GC-rewrite."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("Redaction search pattern cannot be empty.")
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        compiled = re.compile(pattern if is_regex else re.escape(pattern), flags)
    except re.error as exc:
        raise ValueError(f"Invalid redaction regex: {exc}") from exc

    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        hits = 0
        for page in doc:
            page_hits = 0
            if not is_regex:
                quads = page.search_for(pattern, flags=pymupdf.TEXT_PRESERVE_WHITESPACE)
                for r in quads or []:
                    if not case_sensitive or pattern in page.get_text("text", clip=r):
                        page.add_redact_annot(r, fill=(0, 0, 0))
                        page_hits += 1
            else:
                words_by_line: dict[tuple[int, int], list[tuple]] = {}
                for w in page.get_text("words") or []:
                    words_by_line.setdefault((int(w[5]), int(w[6])), []).append(w)
                for line_words in words_by_line.values():
                    line_words.sort(key=lambda item: (int(item[7]), float(item[0])))
                    parts: list[str] = []
                    spans: list[tuple[int, int, tuple[float, float, float, float]]] = []
                    pos = 0
                    for lw in line_words:
                        tok = str(lw[4])
                        if pos:
                            parts.append(" ")
                            pos += 1
                        parts.append(tok)
                        spans.append((pos, pos + len(tok), (float(lw[0]), float(lw[1]), float(lw[2]), float(lw[3]))))
                        pos += len(tok)
                    line_str = "".join(parts)
                    for m in compiled.finditer(line_str):
                        m_start, m_end = m.span()
                        hit_rects = [pymupdf.Rect(r) for s0, s1, r in spans if s1 > m_start and s0 < m_end]
                        if hit_rects:
                            union = hit_rects[0]
                            for hr in hit_rects[1:]:
                                union |= hr
                            page.add_redact_annot(union, fill=(0, 0, 0))
                            page_hits += 1
            if page_hits:
                page.apply_redactions(images=getattr(pymupdf, "PDF_REDACT_IMAGE_REMOVE", 2))
                hits += page_hits
        if hits and strip_metadata:
            doc.set_metadata({})
            try:
                doc.del_xml_metadata()
            except Exception:
                pass
        return (doc.tobytes(clean=True, garbage=4, deflate=True) if hits else raw), hits
    finally:
        doc.close()


def inspect_digital_signatures(pdf_bytes: bytes) -> list[dict]:
    """Detect PDF /Sig widgets and report signer name, reason, date, and ByteRange coverage."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    file_len = len(raw)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        sigs: list[dict] = []
        for pno, page in enumerate(doc):
            for w in page.widgets() or []:
                if w.field_type != pymupdf.PDF_WIDGET_TYPE_SIGNATURE:
                    continue
                entry: dict = {
                    "page_idx": pno,
                    "field_name": str(w.field_name or ""),
                    "signed": False,
                    "signer": "",
                    "reason": "",
                    "date": "",
                    "byte_range": None,
                    "covers_full_file": False,
                }
                try:
                    vk, vv = doc.xref_get_key(w.xref, "V")
                    if vk == "xref" and vv:
                        sig_xref = int(vv.split()[0])
                        entry["signed"] = True
                        for sk, out_k in (("Name", "signer"), ("Reason", "reason"), ("M", "date")):
                            tk, tv = doc.xref_get_key(sig_xref, sk)
                            if tk == "string" and tv:
                                entry[out_k] = str(tv)
                        bk, bv = doc.xref_get_key(sig_xref, "ByteRange")
                        if bk == "array" and bv:
                            nums = [int(n) for n in re.findall(r"-?\d+", bv)]
                            if len(nums) == 4 and all(n >= 0 for n in nums):
                                entry["byte_range"] = nums
                                entry["covers_full_file"] = (
                                    nums[0] == 0
                                    and nums[2] >= nums[0] + nums[1]
                                    and (nums[2] + nums[3]) == file_len
                                )
                    elif vk == "dict" and vv:
                        entry["signed"] = True
                        for sk, out_k in (("Name", "signer"), ("Reason", "reason"), ("M", "date")):
                            sm = re.search(rf"/{sk}\s*\(((?:\\.|[^\\)])*)\)", vv)
                            if sm:
                                entry[out_k] = _unescape_pdf_str(sm.group(1))
                        bm = re.search(r"/ByteRange\s*\[([^\]]*)\]", vv)
                        if bm:
                            nums = [int(n) for n in re.findall(r"-?\d+", bm.group(1))]
                            if len(nums) == 4 and all(n >= 0 for n in nums):
                                entry["byte_range"] = nums
                                entry["covers_full_file"] = (
                                    nums[0] == 0
                                    and nums[2] >= nums[0] + nums[1]
                                    and (nums[2] + nums[3]) == file_len
                                )
                except Exception:
                    pass
                sigs.append(entry)
        return sigs
    finally:
        doc.close()


def is_pkcs12_signing_available() -> bool:
    """Return True if optional local PKCS#12 signing backend (pyhanko) is installed."""
    import importlib.util

    return importlib.util.find_spec("pyhanko") is not None


def sign_pdf_pkcs12(
    pdf_bytes: bytes,
    pfx_bytes: bytes,
    password: str,
    *,
    field_name: str = "Signature1",
    reason: str = "",
) -> bytes:
    """Sign pdf_bytes offline using a local PKCS#12 (.pfx/.p12) certificate via optional pyhanko."""
    if not isinstance(pfx_bytes, (bytes, bytearray)) or not pfx_bytes:
        raise ValueError("PKCS#12 certificate bytes cannot be empty.")
    if not isinstance(password, str):
        raise ValueError("Certificate password must be a string.")
    if not is_pkcs12_signing_available():
        raise RuntimeError(
            "Local PKCS#12 signing requires optional package 'pyhanko' (pip install pyhanko)."
        )
    import io

    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers

    with tempfile.NamedTemporaryFile(suffix=".pfx", delete=False) as tf:
        tf.write(bytes(pfx_bytes))
        pfx_path = tf.name
    try:
        signer = signers.SimpleSigner.load_pkcs12(
            pfx_file=pfx_path,
            passphrase=password.encode("utf-8"),
        )
        writer = IncrementalPdfFileWriter(io.BytesIO(pdf_bytes))
        meta = signers.PdfSignatureMetadata(field_name=field_name or "Signature1", reason=reason or None)
        out = signers.sign_pdf(writer, meta, signer=signer)
        return out.getvalue()
    finally:
        try:
            if os.path.exists(pfx_path):
                os.remove(pfx_path)
        except OSError:
            pass


def inspect_security(pdf_bytes: bytes, password: str | None = None) -> dict:
    """Return PDF encryption status and permission flags."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        is_enc = bool(doc.is_encrypted)
        needs_pw = bool(doc.needs_pass)
        if needs_pw and isinstance(password, str) and password:
            if doc.authenticate(password):
                needs_pw = False
        perms = int(doc.permissions or 0)
        if is_enc:
            try:
                ek, ev = doc.xref_get_key(-1, "Encrypt")
                if ek == "xref" and ev:
                    pk, pv = doc.xref_get_key(int(ev.split()[0]), "P")
                    if pk == "int":
                        perms = int(pv)
                elif ek == "dict" and ev:
                    pm = re.search(r"/P\s+(-?\d+)", ev)
                    if pm:
                        perms = int(pm.group(1))
            except Exception:
                pass
        return {
            "is_encrypted": is_enc,
            "needs_pass": needs_pw,
            "allow_print": bool(perms & pymupdf.PDF_PERM_PRINT),
            "allow_copy": bool(perms & pymupdf.PDF_PERM_COPY),
            "allow_modify": bool(perms & pymupdf.PDF_PERM_MODIFY),
            "allow_annotate": bool(perms & pymupdf.PDF_PERM_ANNOTATE),
        }
    finally:
        doc.close()


def unlock_pdf(pdf_bytes: bytes, password: str = "") -> bytes:
    """Authenticate an encrypted PDF and return an unencrypted copy."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        if doc.needs_pass:
            if not isinstance(password, str):
                raise ValueError("Password must be a string.")
            if not doc.authenticate(password):
                raise ValueError("Incorrect password.")
        return doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE, deflate=True, garbage=3)
    finally:
        doc.close()


def compare_pdfs(pdf_a: bytes, pdf_b: bytes, *, dpi: int = 72) -> dict:
    """Compare two PDFs page-by-page using text unified diffs and raster pixel-diff ratios."""
    import difflib
    import numpy as np

    if not isinstance(pdf_a, (bytes, bytearray)) or not isinstance(pdf_b, (bytes, bytearray)):
        raise ValueError("PDF inputs must be bytes.")
    safe_dpi = max(36, min(150, _safe_bates_int(dpi, 72)))
    doc_a = pymupdf.open(stream=bytes(pdf_a), filetype="pdf")
    try:
        doc_b = pymupdf.open(stream=bytes(pdf_b), filetype="pdf")
    except Exception:
        doc_a.close()
        raise
    try:
        pages_a, pages_b = len(doc_a), len(doc_b)
        max_p = max(pages_a, pages_b)
        page_diffs: list[dict] = []
        changed_pages: list[int] = []
        for idx in range(max_p):
            ta = _extract_page_clean_text(doc_a[idx]) if idx < pages_a else ""
            tb = _extract_page_clean_text(doc_b[idx]) if idx < pages_b else ""
            text_changed = ta != tb
            diff_lines = list(
                difflib.unified_diff(
                    ta.splitlines(),
                    tb.splitlines(),
                    fromfile=f"A:p{idx + 1}",
                    tofile=f"B:p{idx + 1}",
                    lineterm="",
                )
            )
            if idx < pages_a and idx < pages_b:
                pa = doc_a[idx].get_pixmap(dpi=safe_dpi, alpha=False)
                pb = doc_b[idx].get_pixmap(dpi=safe_dpi, alpha=False)
                if pa.width == pb.width and pa.height == pb.height:
                    aa = np.frombuffer(pa.samples, dtype=np.uint8)
                    ab = np.frombuffer(pb.samples, dtype=np.uint8)
                    vis_ratio = float(np.mean(aa != ab))
                else:
                    vis_ratio = 1.0
            else:
                vis_ratio = 1.0
            if text_changed or vis_ratio > 0.0:
                changed_pages.append(idx)
            page_diffs.append(
                {
                    "page_idx": idx,
                    "text_changed": text_changed,
                    "visual_diff_ratio": round(vis_ratio, 6),
                    "text_diff": "\n".join(diff_lines),
                }
            )
        return {
            "pages_a": pages_a,
            "pages_b": pages_b,
            "changed_pages": changed_pages,
            "page_diffs": page_diffs,
        }
    finally:
        doc_b.close()
        doc_a.close()


def detect_image_only_pages(pdf_bytes: bytes) -> list[int]:
    """Return 0-based indices of pages that contain images (or no selectable text)."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        scanned: list[int] = []
        for idx, page in enumerate(doc):
            has_text = bool(page.get_text("text").strip())
            has_images = bool(page.get_images(full=False))
            if not has_text and has_images:
                scanned.append(idx)
        return scanned
    finally:
        doc.close()


def is_tesseract_available() -> bool:
    """Return True if a local Tesseract OCR binary is available on PATH."""
    import shutil

    return shutil.which("tesseract") is not None


def ocr_pdf_tesseract(
    pdf_bytes: bytes,
    *,
    page_indices: list[int] | None = None,
    lang: str = "eng",
    dpi: int = 200,
) -> tuple[bytes, int]:
    """Run local offline Tesseract OCR on scanned pages and embed searchable text layer."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not is_tesseract_available():
        raise RuntimeError(
            "Local OCR requires Tesseract installed on PATH (https://github.com/tesseract-ocr/tesseract)."
        )
    safe_dpi = max(100, min(400, _safe_bates_int(dpi, 200)))
    safe_lang = lang.strip() if isinstance(lang, str) and lang.strip() else "eng"
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        targets = (
            [i for i in page_indices if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(doc)]
            if page_indices is not None
            else [
                idx
                for idx, page in enumerate(doc)
                if not page.get_text("text").strip() and bool(page.get_images(full=False))
            ]
        )
        processed = 0
        for idx in targets:
            page = doc[idx]
            tp = page.get_textpage_ocr(language=safe_lang, dpi=safe_dpi, full=True)
            txt = tp.extractText().strip()
            if txt:
                page.insert_text(
                    pymupdf.Point(10, 10),
                    txt,
                    fontsize=1,
                    render_mode=3,  # invisible searchable text layer
                )
            processed += 1
        return (doc.tobytes(deflate=True, garbage=3) if processed else raw), processed
    finally:
        doc.close()


def _validate_scale(scale_units_per_pt: float) -> float:
    if isinstance(scale_units_per_pt, bool):
        raise ValueError("Measurement scale must be a positive finite number.")
    try:
        sc = float(scale_units_per_pt)
    except (TypeError, ValueError) as err:
        raise ValueError("Measurement scale must be a positive finite number.") from err
    if not math.isfinite(sc) or sc <= 0.0:
        raise ValueError("Measurement scale must be a positive finite number.")
    return sc


def _validate_point(pt: object) -> tuple[float, float]:
    if not isinstance(pt, (tuple, list)) or len(pt) < 2:
        raise ValueError("Measurement point must be a (x, y) pair of finite numbers.")
    coords: list[float] = []
    for v in (pt[0], pt[1]):
        if isinstance(v, bool):
            raise ValueError("Measurement point coordinates must be finite numbers.")
        try:
            fv = float(v)
        except (TypeError, ValueError) as err:
            raise ValueError("Measurement point coordinates must be finite numbers.") from err
        if not math.isfinite(fv):
            raise ValueError("Measurement point coordinates must be finite numbers.")
        coords.append(fv)
    return (coords[0], coords[1])


def measure_distance(
    p0: tuple[float, float],
    p1: tuple[float, float],
    scale_units_per_pt: float = 1.0 / 72.0,
) -> float:
    """Return calibrated Euclidean distance between two PDF-point coordinates."""
    sc = _validate_scale(scale_units_per_pt)
    x0, y0 = _validate_point(p0)
    x1, y1 = _validate_point(p1)
    return math.hypot(x1 - x0, y1 - y0) * sc


def measure_polyline_perimeter(
    points: list[tuple[float, float]],
    scale_units_per_pt: float = 1.0 / 72.0,
    *,
    closed: bool = False,
) -> float:
    """Return calibrated length/perimeter of a polyline (optionally closing last->first)."""
    sc = _validate_scale(scale_units_per_pt)
    if len(points) < 2:
        return 0.0
    total = sum(measure_distance(points[i], points[i + 1], sc) for i in range(len(points) - 1))
    if closed and len(points) >= 3:
        total += measure_distance(points[-1], points[0], sc)
    return total


def measure_polygon_area(
    points: list[tuple[float, float]],
    scale_units_per_pt: float = 1.0 / 72.0,
) -> float:
    """Return calibrated polygon area (square units) using the shoelace formula."""
    sc = _validate_scale(scale_units_per_pt)
    if len(points) < 3:
        return 0.0
    validated = [_validate_point(pt) for pt in points]
    s = 0.0
    n = len(validated)
    for i in range(n):
        x0, y0 = validated[i]
        x1, y1 = validated[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    area_pt2 = abs(s) * 0.5
    return area_pt2 * sc * sc


def export_measurements_csv(items: list) -> str:
    """Serialize MeasurementItem records to RFC-4180 CSV text."""
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["page", "kind", "label", "value", "unit"])
    for it in items:
        sc = _validate_scale(getattr(it, "scale_units_per_pt", 1.0 / 72.0))
        pts = list(getattr(it, "points", []) or [])
        kind = str(getattr(it, "kind", "distance"))
        unit = str(getattr(it, "unit", "in"))
        if kind == "area":
            val = measure_polygon_area(pts, sc)
            u_str = f"{unit}^2"
        elif kind == "perimeter":
            val = measure_polyline_perimeter(pts, sc, closed=True)
            u_str = unit
        else:
            val = measure_distance(pts[0], pts[1], sc) if len(pts) >= 2 else 0.0
            u_str = unit
        raw_pidx = getattr(it, "page_idx", 0)
        safe_pidx = 0 if isinstance(raw_pidx, bool) or not isinstance(raw_pidx, int) else max(0, raw_pidx)
        writer.writerow([safe_pidx + 1, kind, str(getattr(it, "label", "")), f"{val:.4f}", u_str])
    return buf.getvalue()


def audit_pdf_fonts(pdf_bytes: bytes) -> list[dict]:
    """Return deduplicated font usage records across all pages of a PDF."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        found: dict[tuple[str, str, str], dict] = {}
        for pno, page in enumerate(doc):
            for info in page.get_fonts(full=True) or []:
                xref = int(info[0]) if info else 0
                ext = str(info[1] or "") if len(info) > 1 else ""
                ftype = str(info[2] or "") if len(info) > 2 else ""
                basefont = str(info[3] or "") if len(info) > 3 else ""
                encoding = str(info[5] or "") if len(info) > 5 else ""
                subset = bool(re.match(r"^[A-Z]{6}\+", basefont))
                embedded = xref > 0 and ext.lower() not in ("", "n/a")
                key = (basefont, ftype, encoding)
                rec = found.get(key)
                if rec is None:
                    found[key] = {
                        "name": basefont,
                        "type": ftype,
                        "encoding": encoding,
                        "ext": ext,
                        "embedded": embedded,
                        "subset": subset,
                        "pages": [pno],
                    }
                else:
                    if pno not in rec["pages"]:
                        rec["pages"].append(pno)
                    if embedded:
                        rec["embedded"] = True
        return sorted(found.values(), key=lambda r: (r["name"].lower(), r["type"]))
    finally:
        doc.close()


def list_embedded_images(pdf_bytes: bytes) -> list[dict]:
    """List deduplicated embedded image XObjects across all pages."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        found: dict[int, dict] = {}
        for pno, page in enumerate(doc):
            for info in page.get_images(full=True) or []:
                xref = int(info[0])
                if xref <= 0:
                    continue
                rec = found.get(xref)
                if rec is None:
                    ext = ""
                    size_bytes = 0
                    width = int(info[2]) if len(info) > 2 else 0
                    height = int(info[3]) if len(info) > 3 else 0
                    bpc = int(info[4]) if len(info) > 4 else 0
                    colorspace = str(info[5] or "") if len(info) > 5 else ""
                    try:
                        img_d = doc.extract_image(xref)
                        if img_d:
                            ext = str(img_d.get("ext") or "")
                            raw_b = img_d.get("image") or b""
                            size_bytes = len(raw_b)
                            width = int(img_d.get("width") or width)
                            height = int(img_d.get("height") or height)
                    except Exception:
                        pass
                    found[xref] = {
                        "xref": xref,
                        "width": width,
                        "height": height,
                        "bpc": bpc,
                        "colorspace": colorspace,
                        "ext": ext,
                        "bytes": size_bytes,
                        "pages": [pno],
                    }
                elif pno not in rec["pages"]:
                    rec["pages"].append(pno)
        return list(found.values())
    finally:
        doc.close()


def extract_embedded_images(pdf_bytes: bytes, *, as_png: bool = False) -> list[tuple[str, bytes]]:
    """Extract deduplicated embedded images as (filename, bytes) pairs."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        seen: set[int] = set()
        results: list[tuple[str, bytes]] = []
        idx = 1
        for page in doc:
            for info in page.get_images(full=True) or []:
                xref = int(info[0])
                if xref <= 0 or xref in seen:
                    continue
                seen.add(xref)
                if as_png:
                    try:
                        pix = pymupdf.Pixmap(doc, xref)
                        if pix.n - pix.alpha > 3:
                            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                        results.append((f"image_{idx:03d}.png", pix.tobytes("png")))
                    except Exception:
                        continue
                else:
                    try:
                        img_d = doc.extract_image(xref)
                    except Exception:
                        continue
                    if not img_d or not img_d.get("image"):
                        continue
                    ext = str(img_d.get("ext") or "bin").lower()
                    results.append((f"image_{idx:03d}.{ext}", bytes(img_d["image"])))
                idx += 1
        return results
    finally:
        doc.close()


def list_links(pdf_bytes: bytes) -> list[dict]:
    """List external URI and internal GoTo links across all pages."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        items: list[dict] = []
        for pno, page in enumerate(doc):
            for idx, lk in enumerate(page.get_links() or []):
                kind_code = int(lk.get("kind", pymupdf.LINK_NONE))
                if kind_code == pymupdf.LINK_URI:
                    kind = "uri"
                elif kind_code == pymupdf.LINK_GOTO:
                    kind = "goto"
                elif kind_code == pymupdf.LINK_LAUNCH:
                    kind = "launch"
                elif kind_code == pymupdf.LINK_NAMED:
                    kind = "named"
                else:
                    kind = "other"
                r = lk.get("from")
                rect = tuple(float(v) for v in r) if r is not None else (0.0, 0.0, 0.0, 0.0)
                items.append(
                    {
                        "page_idx": pno,
                        "link_index": idx,
                        "kind": kind,
                        "rect": rect,
                        "uri": str(lk.get("uri") or ""),
                        "target_page": (
                            int(lk["page"])
                            if isinstance(lk.get("page"), int) and not isinstance(lk.get("page"), bool)
                            else None
                        ),
                    }
                )
        return items
    finally:
        doc.close()


def add_link(
    pdf_bytes: bytes,
    page_idx: int,
    rect: tuple[float, float, float, float],
    *,
    uri: str | None = None,
    target_page_idx: int | None = None,
) -> bytes:
    """Add an external URI or internal GoTo link annotation to page_idx."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    has_uri = uri is not None
    if has_uri and target_page_idx is not None:
        raise ValueError("Specify either 'uri' or 'target_page_idx', not both.")
    if not has_uri and target_page_idx is None:
        raise ValueError("Specify either 'uri' or 'target_page_idx'.")
    clean_uri = ""
    if has_uri:
        if not isinstance(uri, str) or not uri.strip():
            raise ValueError("Link uri must be a non-empty string.")
        clean_uri = uri.strip()
    if not isinstance(rect, (tuple, list)) or len(rect) != 4:
        raise ValueError("Link rect must contain 4 finite numbers.")
    coords: list[float] = []
    for v in rect:
        if isinstance(v, bool):
            raise ValueError("Link rect must contain 4 finite numbers.")
        try:
            fv = float(v)
        except (TypeError, ValueError) as err:
            raise ValueError("Link rect must contain 4 finite numbers.") from err
        if not math.isfinite(fv):
            raise ValueError("Link rect must contain 4 finite numbers.")
        coords.append(fv)
    l_rect = pymupdf.Rect(coords[0], coords[1], coords[2], coords[3])
    if l_rect.width <= 0.0 or l_rect.height <= 0.0:
        raise ValueError("Link rect must have positive width and height.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        if isinstance(page_idx, bool) or not isinstance(page_idx, int) or not (0 <= page_idx < len(doc)):
            raise ValueError(f"Page index {page_idx!r} out of range.")
        if has_uri:
            lk = {"kind": pymupdf.LINK_URI, "from": l_rect, "uri": clean_uri}
        else:
            if (
                isinstance(target_page_idx, bool)
                or not isinstance(target_page_idx, int)
                or not (0 <= target_page_idx < len(doc))
            ):
                raise ValueError(f"Target page index {target_page_idx!r} out of range.")
            lk = {"kind": pymupdf.LINK_GOTO, "from": l_rect, "page": target_page_idx, "to": pymupdf.Point(0, 0)}
        doc[page_idx].insert_link(lk)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def remove_link(pdf_bytes: bytes, page_idx: int, link_index: int) -> bytes:
    """Remove the link at link_index on page_idx."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        if isinstance(page_idx, bool) or not isinstance(page_idx, int) or not (0 <= page_idx < len(doc)):
            raise ValueError(f"Page index {page_idx!r} out of range.")
        page = doc[page_idx]
        links = list(page.get_links() or [])
        if isinstance(link_index, bool) or not isinstance(link_index, int) or not (0 <= link_index < len(links)):
            raise ValueError(f"Link index {link_index!r} out of range.")
        page.delete_link(links[link_index])
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def export_annotations_summary(pdf_bytes: bytes, *, fmt: str = "json") -> str | list[dict]:
    """Summarize all PDF annotations as structured dicts, JSON, Markdown, or RFC-4180 CSV."""
    import csv
    import io
    import json

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    fmt_key = (fmt or "json").strip().lower() if isinstance(fmt, str) else "json"
    if fmt_key not in ("list", "json", "markdown", "md", "csv"):
        raise ValueError(f"Unsupported annotations summary format: {fmt!r}")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        records: list[dict] = []
        for pno, page in enumerate(doc):
            for annot in page.annots() or []:
                info = annot.info or {}
                atype = annot.type[1] if annot.type and len(annot.type) > 1 else "Unknown"
                r = annot.rect
                records.append(
                    {
                        "page": pno + 1,
                        "type": str(atype),
                        "author": str(info.get("title") or ""),
                        "content": str(info.get("content") or ""),
                        "subject": str(info.get("subject") or ""),
                        "rect": [round(float(v), 2) for v in (r.x0, r.y0, r.x1, r.y1)],
                    }
                )
    finally:
        doc.close()

    if fmt_key == "list":
        return records
    if fmt_key == "json":
        return json.dumps(records, indent=2)
    if fmt_key in ("markdown", "md"):
        if not records:
            return "# Annotations Summary\n\nNo annotations found.\n"
        lines = ["# Annotations Summary", ""]
        for rec in records:
            author = f" ({rec['author']})" if rec["author"] else ""
            body = re.sub(r"\s+", " ", rec["content"]).strip() or "(no text)"
            lines.append(f"- **Page {rec['page']} — {rec['type']}{author}:** {body}")
        return "\n".join(lines) + "\n"
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["page", "type", "author", "subject", "content"])
    for rec in records:
        writer.writerow([rec["page"], rec["type"], rec["author"], rec["subject"], rec["content"]])
    return buf.getvalue()


def export_toc_json(pdf_bytes: bytes) -> str:
    """Export document outline/bookmarks as formatted JSON array of {level, title, page}."""
    import json

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        entries = []
        for item in doc.get_toc(simple=True) or []:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            if isinstance(item[0], bool) or isinstance(item[2], bool):
                continue
            try:
                lvl = int(item[0])
                pg = int(item[2])
            except (TypeError, ValueError):
                continue
            entries.append({"level": max(1, lvl), "title": str(item[1] or ""), "page": max(1, pg)})
        return json.dumps(entries, indent=2)
    finally:
        doc.close()


def export_toc_markdown(pdf_bytes: bytes) -> str:
    """Export document outline/bookmarks as indented Markdown list."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        toc = doc.get_toc(simple=True) or []
        lines = ["# Bookmarks", ""]
        for item in toc:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            if isinstance(item[0], bool) or isinstance(item[2], bool):
                continue
            try:
                lvl = max(1, int(item[0]))
                pg = max(1, int(item[2]))
            except (TypeError, ValueError):
                continue
            title = re.sub(r"\s+", " ", str(item[1] or "")).strip()
            indent = "  " * (lvl - 1)
            lines.append(f"{indent}- {title} (p.{pg})")
        if len(lines) == 2:
            return "# Bookmarks\n\nNo bookmarks found.\n"
        return "\n".join(lines) + "\n"
    finally:
        doc.close()


def import_toc_json(pdf_bytes: bytes, json_text: str) -> bytes:
    """Import outline/bookmarks from JSON array of {level, title, page} into pdf_bytes."""
    import json

    if not isinstance(json_text, str) or not json_text.strip():
        raise ValueError("TOC JSON text cannot be empty.")
    data = json.loads(json_text)
    if not isinstance(data, list):
        raise ValueError("TOC JSON must be a list of {level, title, page} objects.")
    entries: list[list] = []
    prev_lvl = 0
    for item in data:
        if not isinstance(item, dict):
            continue
        raw_lvl = item.get("level", 1)
        raw_page = item.get("page", 1)
        if isinstance(raw_lvl, bool) or isinstance(raw_page, bool):
            continue
        try:
            lvl = max(1, int(raw_lvl))
            page = max(1, int(raw_page))
        except (TypeError, ValueError):
            continue
        safe_lvl = 1 if prev_lvl == 0 else min(lvl, prev_lvl + 1)
        entries.append([safe_lvl, str(item.get("title") or ""), page])
        prev_lvl = safe_lvl
    return set_toc_entries(pdf_bytes, entries)


def auto_generate_toc(
    pdf_bytes: bytes,
    *,
    min_ratio: float = 1.18,
    max_levels: int = 3,
) -> list[list]:
    """Heuristically detect larger/heading lines across pages and return [level, title, page_1based] entries."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(min_ratio, bool) or not isinstance(min_ratio, (int, float)) or not math.isfinite(float(min_ratio)) or float(min_ratio) <= 1.0:
        raise ValueError("min_ratio must be a finite number greater than 1.0.")
    safe_levels = 3 if isinstance(max_levels, bool) or not isinstance(max_levels, int) else max(1, min(6, max_levels))
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        line_items: list[tuple[float, int, str]] = []
        size_freq: dict[float, int] = {}
        for pno, page in enumerate(doc):
            d = page.get_text("dict") or {}
            for blk in d.get("blocks", []) or []:
                if blk.get("type") != 0:
                    continue
                for line in blk.get("lines", []) or []:
                    spans = line.get("spans", []) or []
                    if not spans:
                        continue
                    text = "".join(str(s.get("text") or "") for s in spans).strip()
                    if not text:
                        continue
                    max_sz = round(max(float(s.get("size") or 0.0) for s in spans), 1)
                    if max_sz <= 0:
                        continue
                    size_freq[max_sz] = size_freq.get(max_sz, 0) + len(text)
                    if len(text) <= 120:
                        line_items.append((max_sz, pno + 1, text))
        if not size_freq:
            return []
        body_sz = max(size_freq.items(), key=lambda kv: kv[1])[0]
        threshold = body_sz * float(min_ratio)
        heading_sizes = sorted({sz for sz, _p, _t in line_items if sz >= threshold}, reverse=True)[:safe_levels]
        if not heading_sizes:
            return []
        size_to_level = {sz: i + 1 for i, sz in enumerate(heading_sizes)}
        toc: list[list] = []
        prev_level = 0
        for sz, pno_1, text in line_items:
            if sz not in size_to_level:
                continue
            lvl = size_to_level[sz]
            if prev_level == 0:
                lvl = 1
            elif lvl > prev_level + 1:
                lvl = prev_level + 1
            toc.append([lvl, text, pno_1])
            prev_level = lvl
        return toc
    finally:
        doc.close()


def list_redaction_hits(
    pdf_bytes: bytes,
    pattern: str,
    *,
    is_regex: bool = False,
    case_sensitive: bool = False,
) -> list[dict]:
    """Dry-run matcher returning [{page_idx, rect, text}] hits without modifying pdf_bytes."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("Redaction search pattern cannot be empty.")
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        compiled = re.compile(pattern if is_regex else re.escape(pattern), flags)
    except re.error as exc:
        raise ValueError(f"Invalid redaction regex: {exc}") from exc

    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        hits: list[dict] = []
        for pno, page in enumerate(doc):
            if not is_regex:
                quads = page.search_for(pattern, flags=pymupdf.TEXT_PRESERVE_WHITESPACE)
                for r in quads or []:
                    raw_snip = page.get_text("text", clip=r)
                    if not case_sensitive or pattern in raw_snip:
                        hits.append({"page_idx": pno, "rect": tuple(float(v) for v in r), "text": raw_snip.strip()})
            else:
                words_by_line: dict[tuple[int, int], list[tuple]] = {}
                for w in page.get_text("words") or []:
                    words_by_line.setdefault((int(w[5]), int(w[6])), []).append(w)
                for line_words in words_by_line.values():
                    line_words.sort(key=lambda item: (int(item[7]), float(item[0])))
                    parts: list[str] = []
                    spans: list[tuple[int, int, tuple[float, float, float, float]]] = []
                    pos = 0
                    for lw in line_words:
                        tok = str(lw[4])
                        if pos:
                            parts.append(" ")
                            pos += 1
                        parts.append(tok)
                        spans.append((pos, pos + len(tok), (float(lw[0]), float(lw[1]), float(lw[2]), float(lw[3]))))
                        pos += len(tok)
                    line_str = "".join(parts)
                    for m in compiled.finditer(line_str):
                        m_start, m_end = m.span()
                        hit_rects = [pymupdf.Rect(r) for s0, s1, r in spans if s1 > m_start and s0 < m_end]
                        if hit_rects:
                            union = hit_rects[0]
                            for hr in hit_rects[1:]:
                                union |= hr
                            hits.append(
                                {
                                    "page_idx": pno,
                                    "rect": tuple(float(v) for v in union),
                                    "text": m.group(0),
                                }
                            )
        return hits
    finally:
        doc.close()


def remove_bates_numbering(pdf_bytes: bytes) -> tuple[bytes, bool]:
    """Remove PersonalPDF Bates/header/footer numbering layer from pdf_bytes if present."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        removed_cfg = strip_bates_from_doc(doc)
        if removed_cfg is None:
            return raw, False
        return doc.tobytes(deflate=True, garbage=3), True
    finally:
        doc.close()


def run_pdf_preflight(pdf_bytes: bytes) -> dict:
    """Run an offline document health/preflight audit returning structured pass/warn checks."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    meta = get_metadata(raw)
    sec = inspect_security(raw)
    fonts = audit_pdf_fonts(raw)
    images = list_embedded_images(raw)
    scanned = detect_image_only_pages(raw)
    unembedded = [f["name"] for f in fonts if not f["embedded"]]
    large_images = [im for im in images if im["width"] >= 2000 or im["height"] >= 2000 or im["bytes"] >= 1_500_000]

    has_js = False
    has_toc = False
    js_re = re.compile(r"/JavaScript\b|/JS[\s(<]")
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        has_toc = bool(doc.get_toc(simple=True))
        for xref in range(1, doc.xref_length()):
            try:
                obj = doc.xref_object(xref, compressed=True) or ""
                if js_re.search(obj):
                    has_js = True
                    break
            except Exception:
                continue
    finally:
        doc.close()

    checks = [
        {
            "id": "encryption",
            "status": "warn" if sec["is_encrypted"] else "pass",
            "message": "Document is encrypted" if sec["is_encrypted"] else "No encryption restrictions",
        },
        {
            "id": "fonts",
            "status": "warn" if unembedded else "pass",
            "message": (
                f"{len(unembedded)} unembedded font(s)" if unembedded else f"All {len(fonts)} font(s) embedded"
            ),
        },
        {
            "id": "images",
            "status": "warn" if large_images else "pass",
            "message": (
                f"{len(large_images)} oversized image(s)" if large_images else f"{len(images)} image(s) within bounds"
            ),
        },
        {
            "id": "metadata",
            "status": "pass" if (meta.get("title") or "").strip() else "warn",
            "message": "Title metadata set" if (meta.get("title") or "").strip() else "Missing document title metadata",
        },
        {
            "id": "scanned_pages",
            "status": "warn" if scanned else "pass",
            "message": (
                f"{len(scanned)} image-only scanned page(s)" if scanned else "No image-only scanned pages"
            ),
        },
        {
            "id": "javascript",
            "status": "warn" if has_js else "pass",
            "message": "Contains embedded JavaScript actions" if has_js else "No JavaScript actions detected",
        },
        {
            "id": "outline",
            "status": "pass" if has_toc else "warn",
            "message": "Bookmarks/outline present" if has_toc else "No bookmarks/outline found",
        },
    ]
    warn_count = sum(1 for c in checks if c["status"] == "warn")
    return {
        "page_count": int(meta.get("pageCount", 0)),
        "warnings": warn_count,
        "checks": checks,
    }


def get_page_labels(pdf_bytes: bytes) -> list[str]:
    """Return resolved logical page labels for every page in pdf_bytes."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        return [str(doc[i].get_label() or str(i + 1)) for i in range(len(doc))]
    finally:
        doc.close()


def set_page_labels(pdf_bytes: bytes, rules: list[dict]) -> bytes:
    """Write PDF /PageLabels rules [{startpage, style, prefix, firstpagenum}] safely."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(rules, list):
        raise ValueError("Page label rules must be a list of dicts.")
    clean_rules: list[dict] = []
    valid_styles = {"D", "R", "r", "A", "a", ""}
    for r in rules:
        if not isinstance(r, dict):
            continue
        sp = r.get("startpage", 0)
        fp = r.get("firstpagenum", 1)
        if isinstance(sp, bool) or not isinstance(sp, int) or sp < 0:
            raise ValueError("Page label 'startpage' must be a non-negative integer.")
        if isinstance(fp, bool) or not isinstance(fp, int) or fp < 1:
            raise ValueError("Page label 'firstpagenum' must be a positive integer.")
        style = str(r.get("style", "D") or "")
        if style not in valid_styles:
            raise ValueError(f"Unsupported page label style: {style!r}. Use D, R, r, A, a, or ''.")
        clean_rules.append(
            {
                "startpage": sp,
                "style": style,
                "prefix": str(r.get("prefix") or ""),
                "firstpagenum": fp,
            }
        )
    deduped: dict[int, dict] = {}
    for item in clean_rules:
        deduped[item["startpage"]] = item
    sorted_rules = [deduped[k] for k in sorted(deduped.keys())]
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        total = len(doc)
        for item in sorted_rules:
            if item["startpage"] >= total:
                raise ValueError(f"Page label startpage {item['startpage']} out of range ({total} page(s)).")
        doc.set_page_labels(sorted_rules)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def interleave_pdfs(
    odd_pdf_bytes: bytes,
    even_pdf_bytes: bytes,
    *,
    reverse_even: bool = False,
) -> bytes:
    """Interleave pages alternately from odd_pdf_bytes and even_pdf_bytes (optional reverse even)."""
    if (
        not isinstance(odd_pdf_bytes, (bytes, bytearray))
        or not odd_pdf_bytes
        or not isinstance(even_pdf_bytes, (bytes, bytearray))
        or not even_pdf_bytes
    ):
        raise ValueError("PDF inputs must be non-empty bytes.")
    doc_a = pymupdf.open(stream=bytes(odd_pdf_bytes), filetype="pdf")
    try:
        doc_b = pymupdf.open(stream=bytes(even_pdf_bytes), filetype="pdf")
    except Exception:
        doc_a.close()
        raise
    out = pymupdf.open()
    try:
        na, nb = len(doc_a), len(doc_b)
        b_indices = list(range(nb - 1, -1, -1)) if reverse_even else list(range(nb))
        for i in range(max(na, nb)):
            if i < na:
                out.insert_pdf(doc_a, from_page=i, to_page=i)
            if i < nb:
                bi = b_indices[i]
                out.insert_pdf(doc_b, from_page=bi, to_page=bi)
        return out.tobytes(deflate=True, garbage=3)
    finally:
        out.close()
        doc_b.close()
        doc_a.close()


def detect_blank_pages(pdf_bytes: bytes, *, ink_threshold: float = 0.002) -> list[int]:
    """Return 0-based indices of pages with no selectable text and negligible non-white pixels."""
    import numpy as np

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(ink_threshold, bool) or not isinstance(ink_threshold, (int, float)) or not math.isfinite(float(ink_threshold)):
        raise ValueError("ink_threshold must be a finite number in [0, 1].")
    thr = float(ink_threshold)
    if thr < 0.0 or thr > 1.0:
        raise ValueError("ink_threshold must be a finite number in [0, 1].")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        blanks: list[int] = []
        for idx, page in enumerate(doc):
            if page.get_text("text").strip():
                continue
            if list(page.widgets() or []) or list(page.annots() or []):
                continue
            pix = page.get_pixmap(dpi=36, colorspace=pymupdf.csGRAY, alpha=False)
            arr = np.frombuffer(pix.samples, dtype=np.uint8)
            if arr.size == 0:
                blanks.append(idx)
                continue
            ink_ratio = float(np.mean(arr < 245))
            if ink_ratio <= thr:
                blanks.append(idx)
        return blanks
    finally:
        doc.close()


def remove_blank_pages(pdf_bytes: bytes, *, ink_threshold: float = 0.002) -> tuple[bytes, int]:
    """Remove detected blank pages while preserving at least one page (single-page invariant)."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    if total <= 1:
        return raw, 0
    blanks = detect_blank_pages(raw, ink_threshold=ink_threshold)
    if not blanks:
        return raw, 0
    blank_set = set(blanks)
    if len(blank_set) >= total:
        # Never delete the last remaining page
        blank_set.discard(min(blank_set))
    keep_ops = [PageOp(original_index=i) for i in range(total) if i not in blank_set]
    removed = total - len(keep_ops)
    if removed == 0:
        return raw, 0
    return organize_pages(raw, keep_ops), removed


def compute_document_stats(pdf_bytes: bytes) -> dict:
    """Compute text, reading-time, annotation, image, and font statistics for a PDF."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        page_count = len(doc)
        annot_count = sum(len(list(p.annots() or [])) for p in doc)
        link_count = sum(len(p.get_links() or []) for p in doc)
        full_parts = [_extract_page_clean_text(p) for p in doc]
    finally:
        doc.close()

    full_text = "\n".join(full_parts)
    words = len(re.findall(r"\S+", full_text))
    chars = len(full_text)
    chars_no_spaces = len(re.sub(r"\s+", "", full_text))
    lines = sum(1 for ln in full_text.splitlines() if ln.strip())
    reading_minutes = round(words / 200.0, 2) if words else 0.0
    fonts = audit_pdf_fonts(raw)
    images = list_embedded_images(raw)
    return {
        "page_count": page_count,
        "words": words,
        "characters": chars,
        "characters_no_spaces": chars_no_spaces,
        "non_empty_lines": lines,
        "reading_time_minutes": reading_minutes,
        "annotations": annot_count,
        "links": link_count,
        "fonts": len(fonts),
        "images": len(images),
    }


def stamp_pages_text(
    pdf_bytes: bytes,
    text: str,
    *,
    position: str = "top-right",
    font_size: float = 10.0,
    color_hex: str = "#334155",
    page_indices: list[int] | None = None,
    margin: float = 24.0,
) -> bytes:
    """Stamp text labels at a page corner/margin position on selected pages."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Stamp text cannot be empty.")
    pos_key = (position or "top-right").strip().lower() if isinstance(position, str) else ""
    valid_positions = ("top-left", "top-right", "bottom-left", "bottom-right")
    if pos_key not in valid_positions:
        raise ValueError(f"Unsupported stamp position: {position!r}. Use {', '.join(valid_positions)}.")
    if isinstance(font_size, bool) or not isinstance(font_size, (int, float)) or not math.isfinite(float(font_size)) or float(font_size) <= 0:
        raise ValueError("Stamp font_size must be a positive finite number.")
    if isinstance(margin, bool) or not isinstance(margin, (int, float)) or not math.isfinite(float(margin)) or float(margin) < 0:
        raise ValueError("Stamp margin must be a non-negative finite number.")
    rgb = _hex_to_rgb01(color_hex)
    fs = float(font_size)
    m = float(margin)
    clean_text = text.strip()
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        targets = (
            [i for i in page_indices if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(doc)]
            if page_indices is not None
            else list(range(len(doc)))
        )
        for idx in targets:
            page = doc[idx]
            r = page.rect
            rendered = clean_text.replace("{page}", str(idx + 1)).replace("{total}", str(len(doc)))
            tw = pymupdf.get_text_length(rendered, fontname="helv", fontsize=fs)
            if pos_key == "top-left":
                x, y = m, m + fs
            elif pos_key == "top-right":
                x, y = max(m, r.width - m - tw), m + fs
            elif pos_key == "bottom-left":
                x, y = m, max(fs, r.height - m)
            else:  # bottom-right
                x, y = max(m, r.width - m - tw), max(fs, r.height - m)
            pt = pymupdf.Point(x, y)
            rot = int(page.rotation or 0) % 360
            if rot:
                pt = pt * page.derotation_matrix
            page.insert_text(pt, rendered, fontsize=fs, fontname="helv", color=rgb, rotate=rot)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def burst_pdf_pages(pdf_bytes: bytes, base_name: str = "document") -> list[tuple[str, bytes]]:
    """Split a PDF into individual single-page PDFs with zero-padded filenames and remapped TOC."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    src = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        total = len(src)
        if total == 0:
            return []
        pad = max(3, len(str(total)))
        stem = _clean_pdf_stem(base_name)
        src_toc = src.get_toc(simple=True) or []
        results: list[tuple[str, bytes]] = []
        for idx in range(total):
            out = pymupdf.open()
            try:
                out.insert_pdf(src, from_page=idx, to_page=idx)
                sub_toc = _remap_toc_for_page_range(src_toc, idx, idx)
                if sub_toc:
                    out.set_toc(sub_toc)
                results.append((f"{stem}_{idx + 1:0{pad}d}.pdf", out.tobytes(deflate=True, garbage=3)))
            finally:
                out.close()
        return results
    finally:
        src.close()


def convert_pdf_grayscale(pdf_bytes: bytes, *, dpi: int = 150) -> bytes:
    """Render every page to grayscale and assemble a compact grayscale PDF preserving page sizes and metadata."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(dpi, bool) or not isinstance(dpi, int) or dpi < 36 or dpi > 600:
        raise ValueError("Grayscale export DPI must be an integer between 36 and 600.")
    src = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    out = pymupdf.open()
    try:
        for page in src:
            r = page.rect
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
            np = out.new_page(width=r.width, height=r.height)
            np.insert_image(np.rect, stream=pix.tobytes("png"))
        if src.metadata:
            out.set_metadata(dict(src.metadata))
        toc = src.get_toc(simple=True) or []
        if toc:
            out.set_toc(toc)
        return out.tobytes(deflate=True, garbage=3)
    finally:
        out.close()
        src.close()


def reverse_pdf_pages(pdf_bytes: bytes) -> bytes:
    """Reverse page order while preserving/remapping outlines and Bates numbering."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    if total <= 1:
        return raw
    ops = [PageOp(original_index=i) for i in range(total - 1, -1, -1)]
    return organize_pages(raw, ops)


def flatten_pdf_all(pdf_bytes: bytes) -> bytes:
    """Flatten all interactive form widgets and annotations permanently into page content."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        doc.bake(annots=True, widgets=True)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def extract_pdf_pages(pdf_bytes: bytes, page_indices: list[int]) -> bytes:
    """Extract specified 0-based page indices into a new PDF (preserving order and remapping TOC)."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(page_indices, (list, tuple)) or not page_indices:
        raise ValueError("Specify at least one page index to extract.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    ops: list[PageOp] = []
    for idx in page_indices:
        if isinstance(idx, bool) or not isinstance(idx, int) or not (0 <= idx < total):
            raise ValueError(f"Page index {idx!r} out of range (0..{total - 1}).")
        ops.append(PageOp(original_index=idx))
    return organize_pages(raw, ops)


def duplicate_pdf_pages(pdf_bytes: bytes, page_indices: list[int], *, copies: int = 1) -> bytes:
    """Duplicate selected 0-based page indices in-place by `copies` extra copies."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(copies, bool) or not isinstance(copies, int) or copies < 1 or copies > 50:
        raise ValueError("copies must be an integer between 1 and 50.")
    if not isinstance(page_indices, (list, tuple)):
        raise ValueError("page_indices must be a list or tuple of page indices.")
    raw = bytes(pdf_bytes)
    if not page_indices:
        return raw
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    dup_set: set[int] = set()
    for idx in page_indices:
        if isinstance(idx, bool) or not isinstance(idx, int) or not (0 <= idx < total):
            raise ValueError(f"Page index {idx!r} out of range (0..{total - 1}).")
        dup_set.add(idx)
    ops: list[PageOp] = []
    for i in range(total):
        ops.append(PageOp(original_index=i))
        if i in dup_set:
            for _ in range(copies):
                ops.append(PageOp(original_index=i))
    return organize_pages(raw, ops)


def insert_blank_pages(pdf_bytes: bytes, position: int = 0, *, count: int = 1) -> bytes:
    """Insert `count` blank pages at 0-based `position` matching neighbor page size."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(position, bool) or not isinstance(position, int) or position < 0:
        raise ValueError("position must be a non-negative integer.")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1 or count > 50:
        raise ValueError("count must be an integer between 1 and 50.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    pos = min(position, total)
    ops = [PageOp(original_index=i) for i in range(pos)]
    ops.extend(PageOp(original_index=None) for _ in range(count))
    ops.extend(PageOp(original_index=i) for i in range(pos, total))
    return organize_pages(raw, ops)


def export_images_zip(pdf_bytes: bytes, *, as_png: bool = False) -> tuple[bytes, int]:
    """Bundle deduplicated embedded images from pdf_bytes into an in-memory ZIP archive."""
    import io
    import zipfile

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    images = extract_embedded_images(bytes(pdf_bytes), as_png=as_png)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, data in images:
            zf.writestr(fname, data)
    return buf.getvalue(), len(images)


def get_page_label_rules(pdf_bytes: bytes) -> list[dict]:
    """Return raw /PageLabels rule dicts sorted by startpage."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        raw = doc.get_page_labels() or []
        rules: list[dict] = []
        for r in raw:
            if not isinstance(r, dict):
                continue
            sp = r.get("startpage", 0)
            fp = r.get("firstpagenum", 1)
            if isinstance(sp, bool) or isinstance(fp, bool):
                continue
            try:
                sp_i = max(0, int(sp))
                fp_i = max(1, int(fp))
            except (TypeError, ValueError):
                continue
            rules.append(
                {
                    "startpage": sp_i,
                    "style": str(r.get("style", "D") or ""),
                    "prefix": str(r.get("prefix", "") or ""),
                    "firstpagenum": fp_i,
                }
            )
        rules.sort(key=lambda x: x["startpage"])
        return rules
    finally:
        doc.close()


def export_text_markdown(pdf_bytes: bytes) -> str:
    """Export healed document text grouped into '## Page <label>' Markdown sections."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        sections: list[str] = []
        for idx, page in enumerate(doc):
            lbl = str(page.get_label() or str(idx + 1))
            body = _extract_page_clean_text(page).strip()
            sections.append(f"## Page {lbl}\n\n{body}\n" if body else f"## Page {lbl}\n")
        return "\n".join(sections)
    finally:
        doc.close()


def add_page_margins(
    pdf_bytes: bytes,
    *,
    left: float = 0.0,
    top: float = 0.0,
    right: float = 0.0,
    bottom: float = 0.0,
    page_indices: list[int] | None = None,
) -> bytes:
    """Add white padding margins (pt) around selected pages while preserving vector content."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    ml, mt, mr, mb = _safe_margin(left), _safe_margin(top), _safe_margin(right), _safe_margin(bottom)
    src = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    out = pymupdf.open()
    try:
        targets = (
            {i for i in page_indices if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(src)}
            if page_indices is not None
            else set(range(len(src)))
        )
        for idx in range(len(src)):
            if idx not in targets:
                out.insert_pdf(src, from_page=idx, to_page=idx)
                continue
            sr = src[idx].rect
            nw, nh = sr.width + ml + mr, sr.height + mt + mb
            np = out.new_page(width=nw, height=nh)
            np.show_pdf_page(pymupdf.Rect(ml, mt, ml + sr.width, mt + sr.height), src, idx)
        if src.metadata:
            out.set_metadata(dict(src.metadata))
        toc = src.get_toc(simple=True) or []
        if toc:
            out.set_toc(toc)
        return out.tobytes(deflate=True, garbage=3)
    finally:
        out.close()
        src.close()


def strip_pdf_metadata(pdf_bytes: bytes) -> bytes:
    """Clear classic Info dictionary fields and XML/XMP metadata stream with GC rewrite."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        doc.set_metadata({})
        try:
            doc.del_xml_metadata()
        except Exception:
            pass
        return doc.tobytes(deflate=True, garbage=4, clean=True)
    finally:
        doc.close()


def import_text_annotations_json(pdf_bytes: bytes, json_text: str) -> tuple[bytes, int]:
    """Import sticky-note ('Text') annotations from JSON records matching export_annotations_summary."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(json_text, str) or not json_text.strip():
        raise ValueError("Annotations JSON text cannot be empty.")
    data = json.loads(json_text)
    if not isinstance(data, list):
        raise ValueError("Annotations JSON must be a list of annotation objects.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        added = 0
        for rec in data:
            if not isinstance(rec, dict):
                continue
            raw_page = rec.get("page", 1)
            if isinstance(raw_page, bool) or not isinstance(raw_page, int):
                continue
            pidx = raw_page - 1
            if not (0 <= pidx < len(doc)):
                continue
            content = str(rec.get("content") or "").strip()
            if not content:
                continue
            rect = rec.get("rect")
            if isinstance(rect, (list, tuple)) and len(rect) >= 2 and not isinstance(rect[0], bool) and not isinstance(rect[1], bool):
                try:
                    x, y = float(rect[0]), float(rect[1])
                except (TypeError, ValueError):
                    x, y = 40.0, 40.0
                if not (math.isfinite(x) and math.isfinite(y)):
                    x, y = 40.0, 40.0
            else:
                x, y = 40.0, 40.0
            annot = doc[pidx].add_text_annot(pymupdf.Point(x, y), content)
            author = str(rec.get("author") or "")
            subject = str(rec.get("subject") or "")
            if author or subject:
                annot.set_info(title=author, subject=subject)
            annot.update()
            added += 1
        return (doc.tobytes(deflate=True, garbage=3) if added else raw), added
    finally:
        doc.close()


def verify_pdf_integrity(pdf_bytes: bytes) -> dict:
    """Validate PDF parsing, catalog presence, page-tree loadability, and xref integrity."""
    errors: list[str] = []
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        return {"ok": False, "page_count": 0, "xref_count": 0, "is_encrypted": False, "errors": ["Empty or non-bytes input"]}
    try:
        doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    except Exception as err:
        return {"ok": False, "page_count": 0, "xref_count": 0, "is_encrypted": False, "errors": [f"Failed to open PDF: {err}"]}
    try:
        is_enc = bool(doc.is_encrypted)
        xref_count = int(doc.xref_length())
        page_count = len(doc)
        if not doc.pdf_catalog():
            errors.append("Missing PDF catalog object")
        if page_count == 0:
            errors.append("PDF contains 0 pages")
        for idx in range(page_count):
            try:
                pg = doc[idx]
                _ = pg.rect
                _ = pg.get_contents()
            except Exception as err:
                errors.append(f"Page {idx + 1} failed to load: {err}")
        return {
            "ok": len(errors) == 0,
            "page_count": page_count,
            "xref_count": xref_count,
            "is_encrypted": is_enc,
            "errors": errors,
        }
    finally:
        doc.close()


def get_page_dimensions_report(pdf_bytes: bytes) -> list[dict]:
    """Return geometry info (pt, in, mm, orientation, rotation, label) for every page."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        report: list[dict] = []
        for idx, page in enumerate(doc):
            w_pt = float(page.rect.width)
            h_pt = float(page.rect.height)
            if abs(w_pt - h_pt) < 1.0:
                orient = "square"
            elif w_pt > h_pt:
                orient = "landscape"
            else:
                orient = "portrait"
            report.append(
                {
                    "page": idx + 1,
                    "label": str(page.get_label() or str(idx + 1)),
                    "width_pt": round(w_pt, 2),
                    "height_pt": round(h_pt, 2),
                    "width_in": round(w_pt / 72.0, 2),
                    "height_in": round(h_pt / 72.0, 2),
                    "width_mm": round(w_pt * 25.4 / 72.0, 1),
                    "height_mm": round(h_pt * 25.4 / 72.0, 1),
                    "orientation": orient,
                    "rotation": int(page.rotation or 0) % 360,
                }
            )
        return report
    finally:
        doc.close()


def strip_pdf_links(pdf_bytes: bytes, *, external_only: bool = True) -> tuple[bytes, int]:
    """Remove external URI links (or all links) across every page of pdf_bytes."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        removed = 0
        for page in doc:
            for lk in list(page.get_links() or []):
                kind_code = int(lk.get("kind", pymupdf.LINK_NONE))
                if external_only and kind_code != pymupdf.LINK_URI:
                    continue
                page.delete_link(lk)
                removed += 1
        return (doc.tobytes(deflate=True, garbage=3) if removed else bytes(pdf_bytes)), removed
    finally:
        doc.close()


def strip_pdf_annotations(pdf_bytes: bytes) -> tuple[bytes, int]:
    """Remove all non-widget PDF annotations across every page with GC rewrite."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        removed = 0
        for page in doc:
            for annot in list(page.annots() or []):
                page.delete_annot(annot)
                removed += 1
        return (doc.tobytes(deflate=True, garbage=4, clean=True) if removed else raw), removed
    finally:
        doc.close()


def strip_pdf_outline(pdf_bytes: bytes) -> tuple[bytes, int]:
    """Clear the document outline/bookmarks tree cleanly and return (bytes, removed_count)."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        old_toc = doc.get_toc(simple=True) or []
        if not old_toc:
            return raw, 0
        doc.set_toc([])
        return doc.tobytes(deflate=True, garbage=3), len(old_toc)
    finally:
        doc.close()


_STOP_WORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
        "have", "has", "had", "not", "but", "you", "your", "can", "will", "all",
        "any", "into", "out", "about", "there", "their", "then", "than", "when",
        "what", "which", "who", "how", "more", "some", "also", "been", "being",
    }
)


def compute_keyword_counts(
    pdf_bytes: bytes,
    *,
    top_n: int = 20,
    min_length: int = 3,
    exclude_stop_words: bool = True,
) -> list[dict]:
    """Return top_n frequent words [{word, count}] across healed document text."""
    from collections import Counter

    safe_top = 20 if isinstance(top_n, bool) or not isinstance(top_n, int) else max(1, min(200, top_n))
    safe_min = 3 if isinstance(min_length, bool) or not isinstance(min_length, int) else max(1, min(30, min_length))
    text = extract_clean_text(pdf_bytes).lower()
    words = [
        w
        for w in re.findall(r"[a-z0-9]+", text)
        if len(w) >= safe_min and (not exclude_stop_words or w not in _STOP_WORDS)
    ]
    return [{"word": w, "count": c} for w, c in Counter(words).most_common(safe_top)]


def find_pages_matching(
    pdf_bytes: bytes,
    pattern: str,
    *,
    is_regex: bool = False,
    case_sensitive: bool = False,
) -> list[int]:
    """Return 0-based indices of pages whose healed text matches pattern."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("Search pattern cannot be empty.")
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        compiled = re.compile(pattern if is_regex else re.escape(pattern), flags)
    except re.error as exc:
        raise ValueError(f"Invalid search regex: {exc}") from exc
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        matches: list[int] = []
        for idx, page in enumerate(doc):
            if compiled.search(_extract_page_clean_text(page)):
                matches.append(idx)
        return matches
    finally:
        doc.close()


def split_pdf_by_keyword(
    pdf_bytes: bytes,
    pattern: str,
    *,
    is_regex: bool = False,
    case_sensitive: bool = False,
) -> tuple[bytes | None, bytes | None, list[int]]:
    """Partition a PDF into (matching_pdf, other_pdf, matching_indices_0based)."""
    matched = find_pages_matching(pdf_bytes, pattern, is_regex=is_regex, case_sensitive=case_sensitive)
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    matched_set = set(matched)
    others = [i for i in range(total) if i not in matched_set]
    match_pdf = extract_pdf_pages(pdf_bytes, matched) if matched else None
    other_pdf = extract_pdf_pages(pdf_bytes, others) if others else None
    return match_pdf, other_pdf, matched


def get_pdf_version(pdf_bytes: bytes) -> str:
    """Safely parse the PDF header version string (e.g. '1.7', '2.0') from raw bytes."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        return ""
    m = re.match(rb"%PDF-(\d+\.\d+)", bytes(pdf_bytes[:32]))
    return m.group(1).decode("ascii") if m else ""


def compute_pdf_fingerprint(pdf_bytes: bytes) -> dict:
    """Compute SHA-256 fingerprint, byte size, PDF header version, page count, and trailer /ID status."""
    import hashlib

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    sha = hashlib.sha256(raw).hexdigest()
    ver = get_pdf_version(raw)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        page_count = len(doc)
        id_kind, _id_val = doc.xref_get_key(-1, "ID")
        has_id = id_kind == "array"
    finally:
        doc.close()
    return {
        "sha256": sha,
        "sha256_short": sha[:12],
        "bytes": len(raw),
        "version": ver,
        "page_count": page_count,
        "has_trailer_id": has_id,
    }


def verify_redactions_absent(
    pdf_bytes: bytes,
    patterns: list[str],
    *,
    is_regex: bool = False,
    case_sensitive: bool = False,
) -> dict:
    """Verify none of the sensitive strings/regex patterns remain in text or classic metadata."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(patterns, (list, tuple)) or not patterns:
        raise ValueError("Provide a non-empty list of patterns to verify.")
    flags = 0 if case_sensitive else re.IGNORECASE
    valid_patterns = [p for p in patterns if isinstance(p, str) and p]
    if not valid_patterns:
        raise ValueError("Provide at least one non-empty string pattern to verify.")
    compiled_items: list[tuple[str, re.Pattern[str]]] = []
    for pat in valid_patterns:
        try:
            compiled_items.append((pat, re.compile(pat if is_regex else re.escape(pat), flags)))
        except re.error as exc:
            raise ValueError(f"Invalid redaction pattern regex {pat!r}: {exc}") from exc
    full_text = extract_clean_text(bytes(pdf_bytes))
    meta = get_metadata(bytes(pdf_bytes))
    meta_blob = " ".join(str(v or "") for k, v in meta.items() if k != "pageCount")
    leaks: list[dict] = []
    for pat, compiled in compiled_items:
        text_hits = len(compiled.findall(full_text))
        meta_hits = len(compiled.findall(meta_blob))
        if text_hits or meta_hits:
            leaks.append({"pattern": pat, "text_hits": text_hits, "metadata_hits": meta_hits})
    return {"clean": len(leaks) == 0, "leaks": leaks}


def audit_pdf_outline(pdf_bytes: bytes) -> dict:
    """Inspect outline/bookmarks for count, max nesting depth, empty titles, invalid pages, and hierarchy jumps."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        total_pages = len(doc)
        toc = doc.get_toc(simple=True) or []
    finally:
        doc.close()

    empty_titles = 0
    invalid_pages = 0
    hierarchy_errors = 0
    max_depth = 0
    prev_lvl = 0
    for item in toc:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        if isinstance(item[0], bool) or isinstance(item[2], bool):
            invalid_pages += 1
            continue
        try:
            lvl = int(item[0])
            pg = int(item[2])
        except (TypeError, ValueError):
            invalid_pages += 1
            continue
        if lvl < 1 or (prev_lvl > 0 and lvl > prev_lvl + 1):
            hierarchy_errors += 1
        prev_lvl = max(1, lvl)
        if lvl > max_depth:
            max_depth = lvl
        if not str(item[1] or "").strip():
            empty_titles += 1
        if pg < 1 or pg > total_pages:
            invalid_pages += 1
    return {
        "count": len(toc),
        "max_depth": max_depth,
        "empty_titles": empty_titles,
        "invalid_pages": invalid_pages,
        "hierarchy_errors": hierarchy_errors,
        "healthy": empty_titles == 0 and invalid_pages == 0 and hierarchy_errors == 0,
    }


def audit_image_dpis(pdf_bytes: bytes) -> list[dict]:
    """Calculate effective rendered DPI of every placed image instance across all pages."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        items: list[dict] = []
        for pno, page in enumerate(doc):
            for info in page.get_images(full=True) or []:
                xref = int(info[0])
                px_w = int(info[2]) if len(info) > 2 else 0
                px_h = int(info[3]) if len(info) > 3 else 0
                if xref <= 0 or px_w <= 0 or px_h <= 0:
                    continue
                for r in page.get_image_rects(xref) or []:
                    if r.width <= 0.5 or r.height <= 0.5:
                        continue
                    dpi_x = px_w / (r.width / 72.0)
                    dpi_y = px_h / (r.height / 72.0)
                    eff = min(dpi_x, dpi_y)
                    status = "low" if eff < 150.0 else ("high" if eff > 300.0 else "ok")
                    items.append(
                        {
                            "page": pno + 1,
                            "xref": xref,
                            "pixel_width": px_w,
                            "pixel_height": px_h,
                            "dpi_x": round(dpi_x, 1),
                            "dpi_y": round(dpi_y, 1),
                            "effective_dpi": round(eff, 1),
                            "status": status,
                        }
                    )
        return items
    finally:
        doc.close()


def export_page_range_text(pdf_bytes: bytes, range_str: str) -> str:
    """Extract healed reading-order text only for validated 1-based page ranges."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        ranges = parse_page_ranges(range_str, len(doc))
        seen: set[int] = set()
        parts: list[str] = []
        for s, e in ranges:
            for pno in range(s - 1, e):
                if pno in seen:
                    continue
                seen.add(pno)
                parts.append(_extract_page_clean_text(doc[pno]))
        return "\n\n".join(parts)
    finally:
        doc.close()


def list_text_annotations(pdf_bytes: bytes) -> list[dict]:
    """Return structured sticky-note ('Text') annotation dicts (page, author, content, rect)."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        items: list[dict] = []
        for pno, page in enumerate(doc):
            for annot in page.annots() or []:
                if not annot.type or annot.type[0] != pymupdf.PDF_ANNOT_TEXT:
                    continue
                info = annot.info or {}
                r = annot.rect
                items.append(
                    {
                        "page": pno + 1,
                        "author": str(info.get("title") or ""),
                        "content": str(info.get("content") or ""),
                        "subject": str(info.get("subject") or ""),
                        "rect": [round(float(v), 2) for v in (r.x0, r.y0, r.x1, r.y1)],
                    }
                )
        return items
    finally:
        doc.close()


def export_page_tables_csv(pdf_bytes: bytes, *, page_indices: list[int] | None = None) -> tuple[str, int]:
    """Extract detected PDF tables using PyMuPDF find_tables() into RFC-4180 CSV text."""
    import csv
    import io

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    buf = io.StringIO()
    writer = csv.writer(buf)
    table_count = 0
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        targets = (
            [i for i in page_indices if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(doc)]
            if page_indices is not None
            else list(range(len(doc)))
        )
        for pno in targets:
            page = doc[pno]
            if not hasattr(page, "find_tables"):
                continue
            finder = page.find_tables()
            for tbl in getattr(finder, "tables", None) or []:
                rows = tbl.extract() or []
                if not rows:
                    continue
                if table_count > 0:
                    writer.writerow([])
                writer.writerow([f"# Page {pno + 1} Table {table_count + 1}"])
                for row in rows:
                    writer.writerow(["" if c is None else re.sub(r"\s+", " ", str(c)).strip() for c in row])
                table_count += 1
    finally:
        doc.close()
    return buf.getvalue(), table_count


def export_metadata_json(pdf_bytes: bytes) -> str:
    """Export classic PDF metadata dictionary as formatted JSON."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    meta = get_metadata(bytes(pdf_bytes))
    return json.dumps(meta, indent=2, ensure_ascii=False)


def import_metadata_json(pdf_bytes: bytes, json_text: str) -> bytes:
    """Apply metadata updates from a JSON object string back into pdf_bytes."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(json_text, str) or not json_text.strip():
        raise ValueError("Metadata JSON text cannot be empty.")
    data = json.loads(json_text)
    if not isinstance(data, dict):
        raise ValueError("Metadata JSON must be a JSON object.")
    allowed = {"title", "author", "subject", "keywords", "creator", "producer"}
    updates = {
        k: ("" if v is None else str(v))
        for k, v in data.items()
        if k in allowed and (v is None or isinstance(v, (str, int, float, bool)))
    }
    return update_metadata(bytes(pdf_bytes), updates)


def rotate_pages_by_range(pdf_bytes: bytes, range_str: str, degrees: int = 90) -> bytes:
    """Rotate specified 1-based page ranges by a multiple of 90 degrees while preserving metadata/TOC."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(degrees, bool) or not isinstance(degrees, int) or degrees % 90 != 0:
        raise ValueError("Rotation degrees must be an integer multiple of 90.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    ranges = parse_page_ranges(range_str, total)
    if degrees % 360 == 0:
        return bytes(pdf_bytes)
    target_set: set[int] = set()
    for s, e in ranges:
        target_set.update(range(s - 1, e))
    ops = [PageOp(original_index=i, rotation_delta=(degrees if i in target_set else 0)) for i in range(total)]
    return organize_pages(bytes(pdf_bytes), ops)


def summarize_pdf_quick(pdf_bytes: bytes) -> dict:
    """Single-open lightweight summary (pages, version, encrypted, size, metadata, counts)."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        meta = doc.metadata or {}
        annot_count = 0
        image_xrefs: set[int] = set()
        for page in doc:
            annot_count += len(list(page.annots() or []))
            for info in page.get_images(full=False) or []:
                if info and int(info[0]) > 0:
                    image_xrefs.add(int(info[0]))
        return {
            "page_count": len(doc),
            "version": get_pdf_version(raw),
            "bytes": len(raw),
            "is_encrypted": bool(doc.is_encrypted),
            "title": str(meta.get("title") or ""),
            "author": str(meta.get("author") or ""),
            "has_toc": bool(doc.get_toc(simple=True)),
            "annot_count": annot_count,
            "image_count": len(image_xrefs),
        }
    finally:
        doc.close()


def title_from_filename(filename: str) -> str:
    """Derive a clean readable document title from a PDF filename stem."""
    stem = _clean_pdf_stem(filename)
    cleaned = re.sub(r"[_-]+", " ", stem)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned.title() if cleaned else "Document"


def export_links_report(pdf_bytes: bytes, *, fmt: str = "json") -> str:
    """Export all external URI and internal GoTo links as JSON, Markdown, or RFC-4180 CSV."""
    import csv
    import io

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    fmt_key = (fmt or "json").strip().lower() if isinstance(fmt, str) else ""
    if fmt_key not in ("json", "markdown", "md", "csv"):
        raise ValueError(f"Unsupported links report format: {fmt!r}. Use 'json', 'markdown', or 'csv'.")
    links = list_links(bytes(pdf_bytes))
    if fmt_key == "json":
        return json.dumps(links, indent=2)
    if fmt_key in ("markdown", "md"):
        if not links:
            return "# Hyperlinks\n\nNo links found.\n"
        lines = ["# Hyperlinks", ""]
        for lk in links:
            raw_dest = lk["uri"] if lk["kind"] == "uri" else (f"Page {lk['target_page'] + 1}" if lk["target_page"] is not None else lk["kind"])
            dest = re.sub(r"\s+", " ", str(raw_dest)).strip()
            lines.append(f"- **Page {lk['page_idx'] + 1} [{lk['kind'].upper()}]:** {dest}")
        return "\n".join(lines) + "\n"
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["page", "kind", "destination"])
    for lk in links:
        dest = lk["uri"] if lk["kind"] == "uri" else (f"Page {lk['target_page'] + 1}" if lk["target_page"] is not None else lk["kind"])
        writer.writerow([lk["page_idx"] + 1, lk["kind"], dest])
    return buf.getvalue()


def delete_pages_by_range(pdf_bytes: bytes, range_str: str) -> tuple[bytes, int]:
    """Delete pages matching a validated 1-based range string while enforcing the single-page invariant."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    ranges = parse_page_ranges(range_str, total)
    drop_set: set[int] = set()
    for s, e in ranges:
        drop_set.update(range(s - 1, e))
    keep_indices = [i for i in range(total) if i not in drop_set]
    if not keep_indices:
        raise ValueError("Cannot delete all pages; at least one page must remain.")
    return extract_pdf_pages(bytes(pdf_bytes), keep_indices), len(drop_set)


def audit_form_fields(pdf_bytes: bytes) -> dict:
    """Summarize interactive PDF form widgets by type, required/read-only counts, and missing required names."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    details = get_form_field_details(raw)
    missing = find_missing_required_fields(raw)
    by_type: dict[str, int] = {}
    required_count = 0
    read_only_count = 0
    for f in details:
        t = str(f.get("type") or "unknown")
        by_type[t] = by_type.get(t, 0) + 1
        if f.get("required"):
            required_count += 1
        if f.get("read_only"):
            read_only_count += 1
    return {
        "total_fields": len(details),
        "by_type": by_type,
        "required_count": required_count,
        "read_only_count": read_only_count,
        "missing_required": [m["name"] for m in missing],
    }


def export_form_summary_csv(pdf_bytes: bytes) -> str:
    """Serialize interactive PDF form field metadata into RFC-4180 CSV text."""
    import csv
    import io

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["page", "name", "type", "required", "read_only", "value", "tooltip"])
    for f in get_form_field_details(bytes(pdf_bytes)):
        writer.writerow(
            [
                int(f["page_idx"]) + 1,
                f["name"],
                f["type"],
                "yes" if f["required"] else "no",
                "yes" if f["read_only"] else "no",
                re.sub(r"\s+", " ", str(f["value"] or "")).strip(),
                re.sub(r"\s+", " ", str(f["tooltip"] or "")).strip(),
            ]
        )
    return buf.getvalue()


def normalize_page_sizes(pdf_bytes: bytes, preset: str = "A4") -> bytes:
    """Scale every page to preset dimensions while keeping landscape/portrait orientation matched."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(preset, str) or preset not in PAGE_SIZE_PRESETS:
        raise ValueError(f"Unsupported page size preset: {preset!r}. Use {', '.join(PAGE_SIZE_PRESETS.keys())}.")
    pw, ph = PAGE_SIZE_PRESETS[preset]
    short_side, long_side = min(pw, ph), max(pw, ph)
    src = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    out = pymupdf.open()
    try:
        for idx, sp in enumerate(src):
            sr = sp.rect
            is_land = sr.width > sr.height
            tw, th = (long_side, short_side) if is_land else (short_side, long_side)
            np = out.new_page(width=tw, height=th)
            scale = min(tw / max(1.0, sr.width), th / max(1.0, sr.height))
            dw, dh = sr.width * scale, sr.height * scale
            dx, dy = (tw - dw) / 2.0, (th - dh) / 2.0
            np.show_pdf_page(pymupdf.Rect(dx, dy, dx + dw, dy + dh), src, idx, keep_proportion=True)
        if src.metadata:
            out.set_metadata(dict(src.metadata))
        toc = src.get_toc(simple=True) or []
        if toc:
            out.set_toc(toc)
        return out.tobytes(deflate=True, garbage=3)
    finally:
        out.close()
        src.close()


def split_pdf_into_n_parts(
    pdf_bytes: bytes,
    parts: int,
    base_name: str = "document",
) -> list[tuple[str, bytes]]:
    """Split a PDF into up to `parts` roughly equal contiguous sub-PDFs with remapped TOC entries."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(parts, bool) or not isinstance(parts, int) or parts < 1:
        raise ValueError("parts must be a positive integer.")
    src = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        total = len(src)
        if total == 0:
            return []
        actual_parts = min(parts, total)
        base_sz, rem = divmod(total, actual_parts)
        src_toc = src.get_toc(simple=True) or []
        stem = _clean_pdf_stem(base_name)
        results: list[tuple[str, bytes]] = []
        cursor = 0
        for p_idx in range(actual_parts):
            sz = base_sz + (1 if p_idx < rem else 0)
            end_i = cursor + sz - 1
            out = pymupdf.open()
            try:
                out.insert_pdf(src, from_page=cursor, to_page=end_i)
                sub_toc = _remap_toc_for_page_range(src_toc, cursor, end_i)
                if sub_toc:
                    out.set_toc(sub_toc)
                results.append((f"{stem}_part_{p_idx + 1}.pdf", out.tobytes(deflate=True, garbage=3)))
            finally:
                out.close()
            cursor += sz
        return results
    finally:
        src.close()


def cleanup_and_optimize_pdf(
    pdf_bytes: bytes,
    *,
    image_dpi: int = 150,
    jpeg_quality: int = 75,
) -> tuple[bytes, dict]:
    """Remove blank pages (preserving single-page invariant) and run GC compression optimization."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    orig_bytes = len(raw)
    cleaned, removed_blanks = remove_blank_pages(raw)
    optimized, _mid_sz, opt_bytes = optimize_pdf(cleaned, image_dpi=image_dpi, jpeg_quality=jpeg_quality)
    return optimized, {
        "orig_bytes": orig_bytes,
        "opt_bytes": opt_bytes,
        "saved_bytes": orig_bytes - opt_bytes,
        "removed_blank_pages": removed_blanks,
    }


def export_toc_html(pdf_bytes: bytes) -> str:
    """Render document bookmarks/outline as clean HTML-escaped nested <ul><li> markup."""
    import html as _html

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        toc = doc.get_toc(simple=True) or []
    finally:
        doc.close()

    valid: list[tuple[int, str, int]] = []
    prev_lvl = 0
    for item in toc:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        try:
            lvl = max(1, int(item[0]))
            pg = max(1, int(item[2]))
        except (TypeError, ValueError):
            continue
        safe_lvl = 1 if prev_lvl == 0 else min(lvl, prev_lvl + 1)
        valid.append((safe_lvl, str(item[1] or ""), pg))
        prev_lvl = safe_lvl

    if not valid:
        return "<ul></ul>\n"
    out: list[str] = ["<ul>"]
    cur_depth = 1
    for i, (lvl, title, pg) in enumerate(valid):
        esc_title = _html.escape(re.sub(r"\s+", " ", title).strip())
        while cur_depth < lvl:
            out.append("<ul>")
            cur_depth += 1
        while cur_depth > lvl:
            out.append("</li></ul>")
            cur_depth -= 1
        if i > 0 and valid[i - 1][0] >= lvl:
            out.append("</li>")
        out.append(f'<li><a href="#page={pg}">{esc_title}</a> (p.{pg})')
    while cur_depth > 1:
        out.append("</li></ul>")
        cur_depth -= 1
    out.append("</li></ul>\n")
    return "\n".join(out)



def export_full_audit_report(pdf_bytes: bytes, *, fmt: str = "json") -> str:
    """Combine summary, fingerprint, preflight, outline, form audit, and top keywords into JSON or Markdown."""
    import json

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    fmt_key = fmt.strip().lower() if isinstance(fmt, str) else ""
    if fmt_key not in ("json", "markdown", "md"):
        raise ValueError(f"Unsupported audit report format: {fmt!r}. Use 'json' or 'markdown'.")
    raw = bytes(pdf_bytes)
    report = {
        "summary": summarize_pdf_quick(raw),
        "fingerprint": compute_pdf_fingerprint(raw),
        "preflight": run_pdf_preflight(raw),
        "outline": audit_pdf_outline(raw),
        "forms": audit_form_fields(raw),
        "keywords": compute_keyword_counts(raw, top_n=10),
    }
    if fmt_key == "json":
        return json.dumps(report, indent=2)
    s = report["summary"]
    fp = report["fingerprint"]
    pf = report["preflight"]
    ol = report["outline"]
    fm = report["forms"]
    lines = [
        "# PDF Full Audit Report",
        "",
        "## Summary",
        f"- **Pages:** {s.get('page_count', 0)}",
        f"- **PDF Version:** {fp.get('version', '')}",
        f"- **Size:** {fp.get('bytes', 0)} bytes",
        f"- **SHA-256:** `{fp.get('sha256_short', '')}`",
        "",
        "## Preflight",
        f"- **Status:** {'PASS' if pf.get('warnings', 0) == 0 else 'WARN'}",
        f"- **Warnings:** {pf.get('warnings', 0)}",
        f"- **Checks:** {len(pf.get('checks') or [])}",
        "",
        "## Outline",
        f"- **Count:** {ol.get('count', 0)}",
        f"- **Max Depth:** {ol.get('max_depth', 0)}",
        f"- **Healthy:** {ol.get('healthy', True)}",
        "",
        "## Forms",
        f"- **Total Fields:** {fm.get('total_fields', 0)}",
        f"- **Required:** {fm.get('required_count', 0)}",
        f"- **Missing Required:** {len(fm.get('missing_required') or [])}",
        "",
        "## Top Keywords",
    ]
    kws = report["keywords"] or []
    if not kws:
        lines.append("- None")
    else:
        for row in kws:
            lines.append(f"- {row['word']}: {row['count']}")
    return "\n".join(lines) + "\n"



def diff_pdf_text(
    pdf_a: bytes,
    pdf_b: bytes,
    *,
    fromfile: str = "a.pdf",
    tofile: str = "b.pdf",
    context_lines: int = 3,
) -> dict:
    """Compute a unified line-by-line healed text diff and added/removed line counts between two PDFs."""
    import difflib

    if not isinstance(pdf_a, (bytes, bytearray)) or not pdf_a:
        raise ValueError("pdf_a must be non-empty bytes.")
    if not isinstance(pdf_b, (bytes, bytearray)) or not pdf_b:
        raise ValueError("pdf_b must be non-empty bytes.")
    ctx = 3 if isinstance(context_lines, bool) or not isinstance(context_lines, int) else max(0, min(20, context_lines))
    lines_a = extract_clean_text(bytes(pdf_a)).splitlines()
    lines_b = extract_clean_text(bytes(pdf_b)).splitlines()
    diff_lines = list(
        difflib.unified_diff(lines_a, lines_b, fromfile=str(fromfile or "a.pdf"), tofile=str(tofile or "b.pdf"), n=ctx, lineterm="")
    )
    added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    return {
        "identical": len(diff_lines) == 0,
        "added_lines": added,
        "removed_lines": removed,
        "diff": "\n".join(diff_lines),
    }



def normalize_outline_hierarchy(pdf_bytes: bytes) -> tuple[bytes, dict]:
    """Repair outline level jumps, clamp out-of-range page targets, normalize whitespace, and drop blank titles."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total_pages = len(doc)
        toc = doc.get_toc(simple=True) or []
        if not toc:
            return raw, {
                "original_count": 0,
                "final_count": 0,
                "dropped_blank": 0,
                "clamped_pages": 0,
                "level_fixes": 0,
            }
        cleaned: list[list] = []
        prev_lvl = 0
        dropped_blank = 0
        clamped_pages = 0
        level_fixes = 0
        for item in toc:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                dropped_blank += 1
                continue
            title = re.sub(r"\s+", " ", str(item[1] or "")).strip()
            if not title:
                dropped_blank += 1
                continue
            if isinstance(item[0], bool) or isinstance(item[2], bool):
                dropped_blank += 1
                continue
            try:
                raw_lvl = int(item[0])
                raw_pg = int(item[2])
            except (TypeError, ValueError):
                dropped_blank += 1
                continue
            safe_lvl = 1 if prev_lvl == 0 else max(1, min(raw_lvl, prev_lvl + 1))
            if safe_lvl != raw_lvl:
                level_fixes += 1
            safe_pg = max(1, min(max(1, total_pages), raw_pg))
            if safe_pg != raw_pg:
                clamped_pages += 1
            cleaned.append([safe_lvl, title, safe_pg])
            prev_lvl = safe_lvl
        doc.set_toc(cleaned)
        return doc.tobytes(deflate=True, garbage=3), {
            "original_count": len(toc),
            "final_count": len(cleaned),
            "dropped_blank": dropped_blank,
            "clamped_pages": clamped_pages,
            "level_fixes": level_fixes,
        }
    finally:
        doc.close()



def images_to_pdf(
    image_buffers: list[bytes],
    *,
    preset: str | None = None,
    margin: float = 0.0,
) -> bytes:
    """Assemble one or more PNG/JPEG image byte buffers into a multi-page PDF."""
    if not isinstance(image_buffers, (list, tuple)) or not image_buffers:
        raise ValueError("Provide a non-empty list of image byte buffers.")
    if preset is not None and (not isinstance(preset, str) or preset not in PAGE_SIZE_PRESETS):
        raise ValueError(f"Unsupported page size preset: {preset!r}. Use {', '.join(PAGE_SIZE_PRESETS.keys())}.")
    pad = _safe_margin(margin)
    out = pymupdf.open()
    try:
        for idx, raw_img in enumerate(image_buffers):
            if not isinstance(raw_img, (bytes, bytearray)) or not raw_img:
                raise ValueError(f"Image buffer at index {idx} must be non-empty bytes.")
            img_bytes = bytes(raw_img)
            pix = pymupdf.Pixmap(img_bytes)
            try:
                iw = max(1.0, float(pix.width))
                ih = max(1.0, float(pix.height))
            finally:
                pix = None  # type: ignore[assignment]
            if preset is None:
                pw, ph = iw + 2.0 * pad, ih + 2.0 * pad
            else:
                base_w, base_h = PAGE_SIZE_PRESETS[preset]
                short_s, long_s = min(base_w, base_h), max(base_w, base_h)
                pw, ph = (long_s, short_s) if iw > ih else (short_s, long_s)
            avail_w = max(1.0, pw - 2.0 * pad)
            avail_h = max(1.0, ph - 2.0 * pad)
            scale = min(avail_w / iw, avail_h / ih)
            dw, dh = iw * scale, ih * scale
            dx, dy = (pw - dw) / 2.0, (ph - dh) / 2.0
            pg = out.new_page(width=pw, height=ph)
            pg.insert_image(pymupdf.Rect(dx, dy, dx + dw, dy + dh), stream=img_bytes)
        return out.tobytes(deflate=True, garbage=3)
    finally:
        out.close()



def build_contact_sheet_pdf(
    pdf_bytes: bytes,
    *,
    cols: int = 3,
    rows: int = 3,
    preset: str = "A4",
    margin: float = 24.0,
    gap: float = 12.0,
) -> bytes:
    """Generate a printable contact sheet PDF laying out cols x rows scaled page thumbnails with labels."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(cols, bool) or not isinstance(cols, int) or cols < 1 or cols > 8:
        raise ValueError("cols must be an integer between 1 and 8.")
    if isinstance(rows, bool) or not isinstance(rows, int) or rows < 1 or rows > 8:
        raise ValueError("rows must be an integer between 1 and 8.")
    if not isinstance(preset, str) or preset not in PAGE_SIZE_PRESETS:
        raise ValueError(f"Unsupported page size preset: {preset!r}. Use {', '.join(PAGE_SIZE_PRESETS.keys())}.")
    pad = _safe_margin(margin)
    cell_gap = _safe_margin(gap)
    pw, ph = PAGE_SIZE_PRESETS[preset]
    label_h = 12.0
    per_sheet = cols * rows
    cell_w = (pw - 2.0 * pad - (cols - 1) * cell_gap) / cols
    cell_h = (ph - 2.0 * pad - (rows - 1) * cell_gap) / rows
    if cell_w <= 10.0 or cell_h <= label_h + 10.0:
        raise ValueError("Margins/gap leave insufficient space for thumbnail cells.")

    src = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    out = pymupdf.open()
    try:
        total = len(src)
        for start in range(0, total, per_sheet):
            sheet = out.new_page(width=pw, height=ph)
            for slot in range(per_sheet):
                pidx = start + slot
                if pidx >= total:
                    break
                r_idx, c_idx = divmod(slot, cols)
                x0 = pad + c_idx * (cell_w + cell_gap)
                y0 = pad + r_idx * (cell_h + cell_gap)
                thumb_h = cell_h - label_h
                sr = src[pidx].rect
                scale = min(cell_w / max(1.0, sr.width), thumb_h / max(1.0, sr.height))
                dw, dh = sr.width * scale, sr.height * scale
                dx = x0 + (cell_w - dw) / 2.0
                dy = y0 + (thumb_h - dh) / 2.0
                box = pymupdf.Rect(dx, dy, dx + dw, dy + dh)
                sheet.show_pdf_page(box, src, pidx, keep_proportion=True)
                sheet.draw_rect(box, color=(0.6, 0.6, 0.6), width=0.5)
                lbl = str(src[pidx].get_label() or str(pidx + 1))
                sheet.insert_text(
                    pymupdf.Point(x0 + 2.0, y0 + thumb_h + 9.0),
                    f"p.{lbl}",
                    fontsize=7.5,
                    color=(0.2, 0.2, 0.2),
                )
        return out.tobytes(deflate=True, garbage=3)
    finally:
        out.close()
        src.close()



def export_pages_jsonl(pdf_bytes: bytes) -> str:
    """Export per-page healed text records ({page, label, char_count, word_count, text}) as JSONL."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        lines: list[str] = []
        for idx, page in enumerate(doc):
            txt = _extract_page_clean_text(page).strip()
            lbl = str(page.get_label() or str(idx + 1))
            rec = {
                "page": idx + 1,
                "label": lbl,
                "char_count": len(txt),
                "word_count": len(txt.split()) if txt else 0,
                "text": txt,
            }
            lines.append(json.dumps(rec, ensure_ascii=False))
        return ("\n".join(lines) + "\n") if lines else ""
    finally:
        doc.close()



def redact_metadata_fields(
    pdf_bytes: bytes,
    fields: list[str],
    *,
    replacement: str = "",
) -> tuple[bytes, list[str]]:
    """Clear or replace specific classic PDF metadata keys while preserving all other fields."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(fields, (list, tuple)) or not fields:
        raise ValueError("Provide a non-empty list of metadata field names.")
    allowed = {"title", "author", "subject", "keywords", "creator", "producer", "creationDate", "modDate"}
    targets = [str(f).strip() for f in fields if isinstance(f, str) and str(f).strip() in allowed]
    if not targets:
        raise ValueError(f"No valid metadata fields specified. Allowed: {', '.join(sorted(allowed))}.")
    repl = "" if replacement is None else str(replacement)
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        meta = dict(doc.metadata or {})
        updated_keys: list[str] = []
        for k in dict.fromkeys(targets):
            if meta.get(k) != repl:
                meta[k] = repl
                updated_keys.append(k)
        doc.set_metadata(meta)
        return doc.tobytes(deflate=True, garbage=3), updated_keys
    finally:
        doc.close()



def classify_page_colors(
    pdf_bytes: bytes,
    *,
    dpi: int = 36,
    chroma_threshold: int = 12,
    blank_ink_threshold: float = 0.002,
    color_ratio_threshold: float = 0.001,
) -> dict:
    """Classify each page as 'color', 'grayscale', or 'blank' using low-DPI thumbnail pixel sampling."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(dpi, bool) or not isinstance(dpi, int) or dpi < 12 or dpi > 150:
        raise ValueError("dpi must be an integer between 12 and 150.")
    if isinstance(chroma_threshold, bool) or not isinstance(chroma_threshold, int) or chroma_threshold < 1 or chroma_threshold > 255:
        raise ValueError("chroma_threshold must be an integer between 1 and 255.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        pages_info: list[dict] = []
        color_pages: list[int] = []
        gray_pages: list[int] = []
        blank_pages: list[int] = []
        for idx, page in enumerate(doc):
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
            data = pix.samples
            n_px = max(1, pix.width * pix.height)
            ink_px = 0
            color_px = 0
            for off in range(0, len(data), 3):
                r, g, b = data[off], data[off + 1], data[off + 2]
                if r < 245 or g < 245 or b < 245:
                    ink_px += 1
                    if max(r, g, b) - min(r, g, b) >= chroma_threshold:
                        color_px += 1
            ink_ratio = ink_px / n_px
            color_ratio = color_px / n_px
            if ink_ratio < blank_ink_threshold and not (page.get_text("text") or "").strip():
                kind = "blank"
                blank_pages.append(idx + 1)
            elif color_ratio >= color_ratio_threshold:
                kind = "color"
                color_pages.append(idx + 1)
            else:
                kind = "grayscale"
                gray_pages.append(idx + 1)
            pages_info.append(
                {
                    "page": idx + 1,
                    "kind": kind,
                    "ink_ratio": round(ink_ratio, 4),
                    "color_ratio": round(color_ratio, 4),
                }
            )
        return {
            "total_pages": len(doc),
            "color_pages": color_pages,
            "grayscale_pages": gray_pages,
            "blank_pages": blank_pages,
            "pages": pages_info,
        }
    finally:
        doc.close()



def export_links_html(pdf_bytes: bytes) -> str:
    """Render external URI and internal GoTo links as clean HTML-escaped markup."""
    import html as _html

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    links = list_links(bytes(pdf_bytes))
    if not links:
        return "<section><h1>Hyperlinks</h1><p>No links found.</p></section>\n"
    out = ["<section>", "<h1>Hyperlinks</h1>", "<ul>"]
    for lk in links:
        pg = int(lk["page_idx"]) + 1
        kind = str(lk.get("kind") or "unknown")
        if kind == "uri":
            uri = str(lk.get("uri") or "").strip()
            esc_uri = _html.escape(uri, quote=True)
            low = uri.lower()
            if low.startswith(("http://", "https://", "mailto:")):
                dest_html = f'<a href="{esc_uri}">{esc_uri}</a>'
            else:
                dest_html = esc_uri
        elif lk.get("target_page") is not None:
            tpg = int(lk["target_page"]) + 1
            dest_html = f'<a href="#page={tpg}">Page {tpg}</a>'
        else:
            dest_html = _html.escape(kind)
        out.append(f"<li><strong>Page {pg} [{_html.escape(kind.upper())}]:</strong> {dest_html}</li>")
    out.extend(["</ul>", "</section>\n"])
    return "\n".join(out)



def find_duplicate_pages(pdf_bytes: bytes, *, dpi: int = 36) -> list[list[int]]:
    """Detect identical pages via low-DPI pixel + text SHA-256 hashing and return 1-based duplicate groups."""
    import hashlib

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(dpi, bool) or not isinstance(dpi, int) or dpi < 12 or dpi > 150:
        raise ValueError("dpi must be an integer between 12 and 150.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        buckets: dict[str, list[int]] = {}
        for idx, page in enumerate(doc):
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
            h = hashlib.sha256()
            h.update(f"{pix.width}x{pix.height}|".encode("ascii"))
            h.update(pix.samples)
            h.update(b"|")
            h.update((page.get_text("text") or "").strip().encode("utf-8", errors="replace"))
            digest = h.hexdigest()
            buckets.setdefault(digest, []).append(idx + 1)
        return [grp for grp in buckets.values() if len(grp) > 1]
    finally:
        doc.close()



def extract_page_text(pdf_bytes: bytes, page_number: int) -> str:
    """Extract healed reading-order text for a validated 1-based page number."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1:
        raise ValueError("page_number must be a positive 1-based integer.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        total = len(doc)
        if page_number > total:
            raise ValueError(f"Page {page_number} out of range (1..{total}).")
        return _extract_page_clean_text(doc[page_number - 1])
    finally:
        doc.close()



def count_matches_per_page(
    pdf_bytes: bytes,
    pattern: str,
    *,
    is_regex: bool = False,
    case_sensitive: bool = False,
) -> dict:
    """Return per-page match counts ({page, count}) and total match count for a text or regex query."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("Search pattern cannot be empty.")
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        compiled = re.compile(pattern if is_regex else re.escape(pattern), flags)
    except re.error as exc:
        raise ValueError(f"Invalid search regex: {exc}") from exc
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        pages: list[dict] = []
        total = 0
        for idx, page in enumerate(doc):
            cnt = len(compiled.findall(_extract_page_clean_text(page)))
            if cnt:
                pages.append({"page": idx + 1, "count": cnt})
                total += cnt
        return {"pattern": pattern, "total": total, "pages": pages}
    finally:
        doc.close()



def remove_duplicate_pages(pdf_bytes: bytes, *, dpi: int = 36) -> tuple[bytes, int]:
    """Remove duplicate pages keeping first occurrence and enforcing the single-page invariant."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    groups = find_duplicate_pages(raw, dpi=dpi)
    if not groups:
        return raw, 0
    drop_zero: set[int] = set()
    for grp in groups:
        for pno in grp[1:]:
            drop_zero.add(pno - 1)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    keep = [i for i in range(total) if i not in drop_zero]
    if not keep:
        keep = [0]
    removed = total - len(keep)
    if removed == 0:
        return raw, 0
    return extract_pdf_pages(raw, keep), removed



def export_summary_markdown(pdf_bytes: bytes, *, name: str = "document.pdf") -> str:
    """Render a concise Markdown summary card combining quick summary, fingerprint, and stats."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    s = summarize_pdf_quick(raw)
    fp = compute_pdf_fingerprint(raw)
    st = compute_document_stats(raw)
    title = (s.get("title") or "").strip() or title_from_filename(name)
    safe_title = re.sub(r"\s+", " ", title).strip()
    author = re.sub(r"\s+", " ", str(s.get("author") or "—")).strip() or "—"
    lines = [
        f"# {safe_title}",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Pages | {s['page_count']} |",
        f"| PDF Version | {fp['version'] or 'unknown'} |",
        f"| File Size | {fp['bytes']} bytes |",
        f"| SHA-256 | `{fp['sha256_short']}` |",
        f"| Encrypted | {'Yes' if s['is_encrypted'] else 'No'} |",
        f"| Author | {author} |",
        f"| Words | {st['words']} |",
        f"| Reading Time | {st['reading_time_minutes']} min |",
        f"| Annotations | {st['annotations']} |",
        f"| Links | {st['links']} |",
        f"| Fonts | {st['fonts']} |",
        f"| Images | {st['images']} |",
        f"| Bookmarks | {'Yes' if s['has_toc'] else 'No'} |",
        "",
    ]
    return "\n".join(lines)



def apply_branding_bundle(
    pdf_bytes: bytes,
    *,
    watermark_text: str | None = None,
    watermark_opacity: float = 0.2,
    stamp_text: str | None = None,
    stamp_position: str = "bottom-right",
    metadata: dict | None = None,
) -> bytes:
    """Apply optional watermark, corner stamp, and metadata updates in a single pipeline."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    data = bytes(pdf_bytes)
    if isinstance(watermark_text, str) and watermark_text.strip():
        data = apply_watermark(data, watermark_text.strip(), opacity=watermark_opacity)
    if isinstance(stamp_text, str) and stamp_text.strip():
        data = stamp_pages_text(data, stamp_text.strip(), position=stamp_position)
    if isinstance(metadata, dict) and metadata:
        data = update_metadata(data, metadata)
    return data



def split_pdf_odd_even(pdf_bytes: bytes) -> tuple[bytes, bytes | None]:
    """Partition a PDF into (odd_pages_pdf, even_pages_pdf_or_None) using 1-based page parity."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    odd_idx = [i for i in range(total) if i % 2 == 0]  # pages 1, 3, 5...
    even_idx = [i for i in range(total) if i % 2 == 1]  # pages 2, 4, 6...
    odd_pdf = extract_pdf_pages(raw, odd_idx)
    even_pdf = extract_pdf_pages(raw, even_idx) if even_idx else None
    return odd_pdf, even_pdf



def crop_pages_by_percent(
    pdf_bytes: bytes,
    *,
    left_pct: float = 0.0,
    top_pct: float = 0.0,
    right_pct: float = 0.0,
    bottom_pct: float = 0.0,
    page_indices: list[int] | None = None,
) -> bytes:
    """Crop margins by percentage (0..40%) of each page's own width/height (mixed-size safe)."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    vals: list[float] = []
    for name, raw_v in (("left_pct", left_pct), ("top_pct", top_pct), ("right_pct", right_pct), ("bottom_pct", bottom_pct)):
        if isinstance(raw_v, bool) or not isinstance(raw_v, (int, float)) or not math.isfinite(float(raw_v)):
            raise ValueError(f"{name} must be a finite number between 0 and 40.")
        fv = float(raw_v)
        if fv < 0.0 or fv > 40.0:
            raise ValueError(f"{name} must be between 0 and 40.")
        vals.append(fv / 100.0)
    lp, tp, rp, bp = vals
    if lp + rp >= 0.9 or tp + bp >= 0.9:
        raise ValueError("Combined horizontal or vertical crop percentages must be < 90%.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        targets = (
            {i for i in page_indices if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(doc)}
            if page_indices is not None
            else set(range(len(doc)))
        )
        for idx in targets:
            page = doc[idx]
            mb = page.mediabox
            w, h = float(mb.width), float(mb.height)
            cb = pymupdf.Rect(mb.x0 + w * lp, mb.y0 + h * tp, mb.x1 - w * rp, mb.y1 - h * bp)
            page.set_cropbox(cb)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()



def export_toc_csv(pdf_bytes: bytes) -> str:
    """Serialize document outline/bookmarks entries (level, title, page) into RFC-4180 CSV text."""
    import csv
    import io

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        toc = doc.get_toc(simple=True) or []
    finally:
        doc.close()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["level", "title", "page"])
    for item in toc:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        if isinstance(item[0], bool) or isinstance(item[2], bool):
            continue
        try:
            lvl = max(1, int(item[0]))
            pg = max(1, int(item[2]))
        except (TypeError, ValueError):
            continue
        title = re.sub(r"\s+", " ", str(item[1] or "")).strip()
        writer.writerow([lvl, title, pg])
    return buf.getvalue()



def get_pdf_info_pairs(pdf_bytes: bytes) -> list[dict]:
    """Return sorted non-empty classic PDF Info dictionary {key, value} pairs."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        meta = doc.metadata or {}
    finally:
        doc.close()
    pairs: list[dict] = []
    for k, v in sorted(meta.items(), key=lambda kv: str(kv[0]).lower()):
        if v is None:
            continue
        val = str(v).strip()
        if val:
            pairs.append({"key": str(k), "value": val})
    return pairs



def audit_page_sizes_bytes(pdf_bytes: bytes) -> dict:
    """Report per-page content stream size (bytes) and image count to spotlight heavy pages."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        rows: list[dict] = []
        for idx, page in enumerate(doc):
            content_bytes = 0
            for xref in page.get_contents() or []:
                try:
                    stream = doc.xref_stream(int(xref)) or b""
                    content_bytes += len(stream)
                except Exception:
                    continue
            img_count = len(page.get_images(full=False) or [])
            rows.append(
                {
                    "page": idx + 1,
                    "content_bytes": content_bytes,
                    "image_count": img_count,
                    "annot_count": len(list(page.annots() or [])),
                }
            )
        heaviest = max(rows, key=lambda r: (r["content_bytes"], r["image_count"]))["page"] if rows else 0
        return {
            "page_count": len(rows),
            "total_content_bytes": sum(r["content_bytes"] for r in rows),
            "heaviest_page": heaviest,
            "pages": rows,
        }
    finally:
        doc.close()



def export_text_blocks_json(pdf_bytes: bytes) -> str:
    """Export per-page text blocks with healed text and bounding boxes as JSON."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        pages_out: list[dict] = []
        for idx, page in enumerate(doc):
            blocks_out: list[dict] = []
            for blk in page.get_text("blocks") or []:
                if len(blk) < 7 or int(blk[6]) != 0:
                    continue
                txt = heal_pdf_text(str(blk[4] or "")).strip()
                if not txt:
                    continue
                blocks_out.append(
                    {
                        "bbox": [round(float(v), 2) for v in blk[:4]],
                        "text": txt,
                    }
                )
            pages_out.append({"page": idx + 1, "blocks": blocks_out})
        return json.dumps({"page_count": len(pages_out), "pages": pages_out}, indent=2, ensure_ascii=False)
    finally:
        doc.close()



def audit_page_labels(pdf_bytes: bytes) -> dict:
    """Detect duplicate logical page labels and summarize raw /PageLabels rules vs resolved labels."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    labels = get_page_labels(raw)
    rules = get_page_label_rules(raw)
    seen: dict[str, list[int]] = {}
    for idx, lbl in enumerate(labels):
        seen.setdefault(lbl, []).append(idx + 1)
    duplicates = {lbl: pgs for lbl, pgs in seen.items() if len(pgs) > 1}
    return {
        "page_count": len(labels),
        "rule_count": len(rules),
        "labels": labels,
        "rules": rules,
        "duplicates": duplicates,
        "healthy": len(duplicates) == 0,
    }



def create_template_pdf(
    *,
    kind: str = "blank",
    pages: int = 1,
    preset: str = "A4",
    spacing: float = 24.0,
) -> bytes:
    """Generate a multi-page blank, lined/ruled, or grid template PDF for a standard page size preset."""
    kind_key = kind.strip().lower() if isinstance(kind, str) else ""
    if kind_key not in ("blank", "lined", "grid"):
        raise ValueError(f"Unsupported template kind: {kind!r}. Use 'blank', 'lined', or 'grid'.")
    if isinstance(pages, bool) or not isinstance(pages, int) or pages < 1 or pages > 100:
        raise ValueError("pages must be an integer between 1 and 100.")
    if not isinstance(preset, str) or preset not in PAGE_SIZE_PRESETS:
        raise ValueError(f"Unsupported page size preset: {preset!r}. Use {', '.join(PAGE_SIZE_PRESETS.keys())}.")
    if isinstance(spacing, bool) or not isinstance(spacing, (int, float)) or not math.isfinite(float(spacing)):
        raise ValueError("spacing must be a finite number between 8 and 144.")
    step = float(spacing)
    if step < 8.0 or step > 144.0:
        raise ValueError("spacing must be between 8 and 144 pt.")
    pw, ph = PAGE_SIZE_PRESETS[preset]
    doc = pymupdf.open()
    try:
        line_color = (0.82, 0.86, 0.92)
        for _ in range(pages):
            pg = doc.new_page(width=pw, height=ph)
            if kind_key in ("lined", "grid"):
                y = step
                while y < ph - step / 2.0:
                    pg.draw_line(pymupdf.Point(step, y), pymupdf.Point(pw - step, y), color=line_color, width=0.5)
                    y += step
            if kind_key == "grid":
                x = step
                while x < pw - step / 2.0:
                    pg.draw_line(pymupdf.Point(x, step), pymupdf.Point(x, ph - step), color=line_color, width=0.5)
                    x += step
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()



def search_text_snippets(
    pdf_bytes: bytes,
    pattern: str,
    *,
    is_regex: bool = False,
    case_sensitive: bool = False,
    context_chars: int = 40,
    max_hits: int = 100,
) -> list[dict]:
    """Return [{page, match, context}] snippet records with surrounding context characters."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("Search pattern cannot be empty.")
    ctx = 40 if isinstance(context_chars, bool) or not isinstance(context_chars, int) else max(0, min(200, context_chars))
    cap = 100 if isinstance(max_hits, bool) or not isinstance(max_hits, int) else max(1, min(1000, max_hits))
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        compiled = re.compile(pattern if is_regex else re.escape(pattern), flags)
    except re.error as exc:
        raise ValueError(f"Invalid search regex: {exc}") from exc
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        hits: list[dict] = []
        for idx, page in enumerate(doc):
            text = re.sub(r"\s+", " ", _extract_page_clean_text(page)).strip()
            for m in compiled.finditer(text):
                s0 = max(0, m.start() - ctx)
                s1 = min(len(text), m.end() + ctx)
                prefix = "…" if s0 > 0 else ""
                suffix = "…" if s1 < len(text) else ""
                hits.append(
                    {
                        "page": idx + 1,
                        "match": m.group(0),
                        "context": f"{prefix}{text[s0:s1]}{suffix}",
                    }
                )
                if len(hits) >= cap:
                    return hits
        return hits
    finally:
        doc.close()



def export_pages_as_images_zip(
    pdf_bytes: bytes,
    *,
    dpi: int = 120,
    fmt: str = "png",
    base_name: str = "document",
    page_indices: list[int] | None = None,
) -> tuple[bytes, int]:
    """Render selected or all pages as PNG/JPEG images bundled in an in-memory ZIP archive."""
    import io
    import zipfile

    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(dpi, bool) or not isinstance(dpi, int) or dpi < 36 or dpi > 400:
        raise ValueError("dpi must be an integer between 36 and 400.")
    fmt_key = fmt.strip().lower() if isinstance(fmt, str) else ""
    if fmt_key not in ("png", "jpeg", "jpg"):
        raise ValueError(f"Unsupported image format: {fmt!r}. Use 'png' or 'jpeg'.")
    ext = "jpg" if fmt_key in ("jpeg", "jpg") else "png"
    pymupdf_fmt = "jpeg" if ext == "jpg" else "png"
    stem = _clean_pdf_stem(base_name)
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        total = len(doc)
        if page_indices is None:
            targets = list(range(total))
        else:
            targets = [i for i in page_indices if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < total]
        pad = max(3, len(str(total)))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx in targets:
                pix = doc[idx].get_pixmap(dpi=dpi, alpha=False)
                zf.writestr(f"{stem}_p{idx + 1:0{pad}d}.{ext}", pix.tobytes(pymupdf_fmt))
        return buf.getvalue(), len(targets)
    finally:
        doc.close()



def get_page_word_counts(pdf_bytes: bytes) -> dict:
    """Return per-page word, character, and non-empty line counts plus document totals."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        rows: list[dict] = []
        tot_w = tot_c = tot_l = 0
        for idx, page in enumerate(doc):
            txt = _extract_page_clean_text(page)
            w = len(re.findall(r"\S+", txt))
            c = len(txt.strip())
            ln = sum(1 for line in txt.splitlines() if line.strip())
            tot_w += w
            tot_c += c
            tot_l += ln
            rows.append(
                {
                    "page": idx + 1,
                    "label": str(page.get_label() or str(idx + 1)),
                    "words": w,
                    "chars": c,
                    "lines": ln,
                }
            )
        return {
            "page_count": len(rows),
            "total_words": tot_w,
            "total_chars": tot_c,
            "total_lines": tot_l,
            "pages": rows,
        }
    finally:
        doc.close()



def export_metadata_markdown(pdf_bytes: bytes) -> str:
    """Render non-empty classic PDF Info dictionary pairs as a clean Markdown table."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    pairs = get_pdf_info_pairs(bytes(pdf_bytes))
    if not pairs:
        return "# PDF Metadata\n\nNo metadata fields set.\n"
    lines = ["# PDF Metadata", "", "| Key | Value |", "| --- | --- |"]
    for p in pairs:
        k = re.sub(r"\s+", " ", str(p["key"])).replace("|", "\\|").strip()
        v = re.sub(r"\s+", " ", str(p["value"])).replace("|", "\\|").strip()
        lines.append(f"| {k} | {v} |")
    return "\n".join(lines) + "\n"



def find_scanned_or_blank_pages(pdf_bytes: bytes) -> dict:
    """Partition textless pages into 1-based 'image_only' and 'blank' page number lists."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    img_only = [i + 1 for i in detect_image_only_pages(raw)]
    blanks = [i + 1 for i in detect_blank_pages(raw) if (i + 1) not in img_only]
    return {
        "image_only": img_only,
        "blank": blanks,
        "total_textless": len(img_only) + len(blanks),
    }



def reorder_pages_by_list(pdf_bytes: bytes, sequence: str) -> bytes:
    """Reorder or subset PDF pages according to a validated 1-based sequence/range string (e.g. '3, 1, 2')."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    ranges = parse_page_ranges(sequence, total)
    order: list[int] = []
    for s, e in ranges:
        order.extend(range(s - 1, e))
    if not order:
        raise ValueError("Page sequence must select at least one page.")
    return extract_pdf_pages(raw, order)



def reverse_outline_order(pdf_bytes: bytes) -> tuple[bytes, int]:
    """Reverse top-level outline/bookmark groups while preserving nested children under each parent."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        toc = doc.get_toc(simple=True) or []
        if not toc:
            return raw, 0
        groups: list[list[list]] = []
        for item in toc:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            if isinstance(item[0], bool) or isinstance(item[2], bool):
                continue
            try:
                lvl = max(1, int(item[0]))
                pg = max(1, int(item[2]))
            except (TypeError, ValueError):
                continue
            entry = [lvl, str(item[1] or ""), pg]
            if lvl == 1 or not groups:
                groups.append([entry])
            else:
                groups[-1].append(entry)
        if not groups:
            return raw, 0
        reordered: list[list] = []
        for grp in reversed(groups):
            reordered.extend(grp)
        doc.set_toc(reordered)
        return doc.tobytes(deflate=True, garbage=3), len(groups)
    finally:
        doc.close()



def shift_outline_pages(pdf_bytes: bytes, offset: int) -> tuple[bytes, int]:
    """Shift all outline/bookmark target page numbers by a signed offset clamped to [1, page_count]."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise ValueError("offset must be an integer.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total = max(1, len(doc))
        toc = doc.get_toc(simple=True) or []
        if not toc or offset == 0:
            return raw, 0
        updated: list[list] = []
        shifted = 0
        for item in toc:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            if isinstance(item[0], bool) or isinstance(item[2], bool):
                continue
            try:
                lvl = max(1, int(item[0]))
                pg = int(item[2])
            except (TypeError, ValueError):
                continue
            new_pg = max(1, min(total, pg + offset))
            if new_pg != pg:
                shifted += 1
            updated.append([lvl, str(item[1] or ""), new_pg])
        if not updated:
            return raw, 0
        doc.set_toc(updated)
        return doc.tobytes(deflate=True, garbage=3), shifted
    finally:
        doc.close()



def export_form_fields_json(pdf_bytes: bytes) -> str:
    """Serialize full interactive form widget metadata into formatted JSON."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    details = get_form_field_details(bytes(pdf_bytes))
    schema = [
        {
            "page": int(f["page_idx"]) + 1,
            "name": f["name"],
            "type": f["type"],
            "value": f["value"],
            "tooltip": f["tooltip"],
            "required": bool(f["required"]),
            "read_only": bool(f["read_only"]),
            "max_len": int(f.get("max_len", 0) or 0),
            "choices": list(f.get("choices") or []),
        }
        for f in details
    ]
    return json.dumps(schema, indent=2, ensure_ascii=False)



def lock_form_fields(pdf_bytes: bytes) -> tuple[bytes, int]:
    """Mark all interactive PDF form widgets read-only without flattening/baking values."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    ro_flag = getattr(pymupdf, "PDF_FIELD_IS_READ_ONLY", 1)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        locked = 0
        for page in doc:
            for w in page.widgets() or []:
                flags = int(getattr(w, "field_flags", 0) or 0)
                if flags & ro_flag:
                    continue
                new_flags = flags | ro_flag
                w.field_flags = new_flags
                w.update()
                doc.xref_set_key(w.xref, "Ff", str(new_flags))
                locked += 1
        return (doc.tobytes(deflate=True, garbage=3) if locked else raw), locked
    finally:
        doc.close()



def extract_head_tail_pages(pdf_bytes: bytes, count: int, *, mode: str = "head") -> bytes:
    """Extract the first `count` ('head') or last `count` ('tail') pages into a new PDF."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("count must be a positive integer.")
    mode_key = mode.strip().lower() if isinstance(mode, str) else ""
    if mode_key not in ("head", "tail"):
        raise ValueError(f"Unsupported mode: {mode!r}. Use 'head' or 'tail'.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        total = len(doc)
    finally:
        doc.close()
    take = min(count, total)
    indices = list(range(take)) if mode_key == "head" else list(range(total - take, total))
    return extract_pdf_pages(raw, indices)



def audit_text_density(pdf_bytes: bytes, *, low_char_threshold: int = 50) -> dict:
    """Report chars per page, average chars/page, and sparse pages below low_char_threshold."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    if isinstance(low_char_threshold, bool) or not isinstance(low_char_threshold, int) or low_char_threshold < 0:
        raise ValueError("low_char_threshold must be a non-negative integer.")
    doc = pymupdf.open(stream=bytes(pdf_bytes), filetype="pdf")
    try:
        rows: list[dict] = []
        low_pages: list[int] = []
        total_chars = 0
        for idx, page in enumerate(doc):
            cnt = len(_extract_page_clean_text(page).strip())
            total_chars += cnt
            is_low = cnt < low_char_threshold
            if is_low:
                low_pages.append(idx + 1)
            rows.append({"page": idx + 1, "chars": cnt, "low_density": is_low})
        avg = round(total_chars / max(1, len(rows)), 1)
        return {
            "page_count": len(rows),
            "total_chars": total_chars,
            "avg_chars_per_page": avg,
            "low_density_pages": low_pages,
            "pages": rows,
        }
    finally:
        doc.close()



def strip_pdf_javascript(pdf_bytes: bytes) -> tuple[bytes, int]:
    """Strip /JavaScript, /JS, /OpenAction, and /AA keys across PDF objects with GC rewrite."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        raise ValueError("PDF input must be non-empty bytes.")
    raw = bytes(pdf_bytes)
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        removed = 0
        for xref in range(1, doc.xref_length()):
            for key in ("JavaScript", "JS", "OpenAction", "AA"):
                try:
                    kind, _val = doc.xref_get_key(xref, key)
                    if kind != "null":
                        doc.xref_set_key(xref, key, "null")
                        removed += 1
                except Exception:
                    continue
        if removed == 0:
            return raw, 0
        return doc.tobytes(deflate=True, garbage=4, clean=True), removed
    finally:
        doc.close()
