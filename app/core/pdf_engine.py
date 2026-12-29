"""Core PDF rendering, structural block extraction, true vector text editing, and burn engine."""

from __future__ import annotations

import copy
import html as html_lib
from html.parser import HTMLParser
import io
import math
import os
import re
import tempfile
import uuid
from dataclasses import dataclass

from functools import lru_cache

import pymupdf

from app.core.document_ops import (
    _hex_to_rgb01,
    apply_bates_to_doc,
    normalize_bates_config,
    strip_bates_from_doc,
)
from app.core.fonts import (
    build_mupdf_font_css,
    collect_tounicode_xrefs,
    get_font_resources_for_html,
    get_windows_font_archive,
    repair_pdf_tounicode_cmaps,
    resolve_mupdf_font,
    resolve_pdf_font_name,
)
from app.core.ligatures import heal_pdf_text
from app.core.models import (
    FloatingTextBox,
    InkStroke,
    RedactionBox,
    SearchHit,
    ShapeItem,
    StampItem,
    StickyNote,
    TextBlock,
    TextEditOp,
    TextMarkup,
    WhiteoutBox,
)

SAFE_TOP_MARGIN = 40.0
SAFE_BOTTOM_MARGIN = 36.0
PARA_GAP = 8.0


def compile_text_pattern(query: str, case_sensitive: bool = False, whole_word: bool = False) -> re.Pattern[str]:
    """Compile a literal search regex with optional case sensitivity and whole-word boundaries."""
    escaped = re.escape(query)
    if whole_word:
        escaped = rf"(?<!\w){escaped}(?!\w)"
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(escaped, flags)


_HTML_BLOCK_BREAK_RE = re.compile(
    r"^<\s*(?:/?(?:p|div|li|tr|td|th|h[1-6]|blockquote|pre)|br)\b", re.I
)


def _replace_in_html_text(
    html_str: str,
    pattern: re.Pattern[str],
    replacement: str,
    replace_all: bool = True,
    match_index: int = 0,
) -> tuple[str, int]:
    """Replace regex matches across inline HTML tags while preserving block/line boundaries."""
    tokens = re.split(r"(<[^>]+>)", html_str or "")
    raw_segs: list[str] = []
    plain_segs: list[str] = []
    offsets: list[tuple[int, int]] = []
    joined_parts: list[str] = []
    pos = 0
    for idx, tok in enumerate(tokens):
        if idx % 2 == 1:
            if _HTML_BLOCK_BREAK_RE.match(tok) and pos > 0 and not joined_parts[-1].endswith("\n"):
                joined_parts.append("\n")
                pos += 1
        else:
            raw_segs.append(tok)
            ps = html_lib.unescape(tok).replace("\xa0", " ")
            plain_segs.append(ps)
            offsets.append((pos, pos + len(ps)))
            joined_parts.append(ps)
            pos += len(ps)
    joined = "".join(joined_parts)
    matches = list(pattern.finditer(joined))
    if not matches:
        return html_str, 0
    if not replace_all:
        pick = match_index if 0 <= match_index < len(matches) else 0
        matches = [matches[pick]]

    modified = [False] * len(plain_segs)
    for m in reversed(matches):
        ms, me = m.start(), m.end()
        first_hit = True
        for i, (os_, oe_) in enumerate(offsets):
            if oe_ <= ms or os_ >= me:
                continue
            rel_s = max(0, ms - os_)
            rel_e = min(oe_ - os_, me - os_)
            seg_txt = plain_segs[i]
            if first_hit:
                plain_segs[i] = seg_txt[:rel_s] + replacement + seg_txt[rel_e:]
                first_hit = False
            else:
                plain_segs[i] = seg_txt[:rel_s] + seg_txt[rel_e:]
            modified[i] = True

    out_tokens: list[str] = []
    for idx, tok in enumerate(tokens):
        if idx % 2 == 1:
            out_tokens.append(tok)
        else:
            seg_i = idx // 2
            out_tokens.append(html_lib.escape(plain_segs[seg_i]) if modified[seg_i] else tok)
    return "".join(out_tokens), len(matches)


def _html_to_plain_text(html_str: str) -> str:
    """Extract space-separated plain text from HTML while preserving paragraph boundaries."""
    tokens = re.split(r"(<[^>]+>)", html_str or "")
    parts: list[str] = []
    for idx, tok in enumerate(tokens):
        if idx % 2 == 1:
            if re.match(r"^<\s*(?:/(?:p|div|li|h[1-6]|tr)|br\b)", tok, re.I):
                parts.append(" ")
        elif tok:
            parts.append(html_lib.unescape(tok))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def qt_html_to_clean_html(
    raw_html: str,
    default_font: str = "Calibri",
    default_size_pt: float = 12.0,
    default_color: str = "#000000",
    line_height_ratio: float = 1.25,
) -> str:
    """
    Convert Qt QTextEdit HTML into clean, compact HTML+CSS suitable for MuPDF's Story/htmlbox
    while preserving bold, italic, underline, strikethrough, colors, font sizes, and alignment.
    """
    body_match = re.search(r"<body([^>]*)>(.*)</body>", raw_html or "", re.S | re.I)
    body_attrs = body_match.group(1) if body_match else ""
    inner = body_match.group(2).strip() if body_match else (raw_html or "").strip()

    extra_body_css = ""
    if re.search(r"font-weight\s*:\s*(?:bold|[6-9]\d{2})\b", body_attrs, re.I):
        extra_body_css += "font-weight:bold;"
    if re.search(r"font-style\s*:\s*italic\b", body_attrs, re.I):
        extra_body_css += "font-style:italic;"
    dec_parts = [
        kw
        for dec_m in re.finditer(r"text-decoration\s*:\s*([^;\"']+)", body_attrs, re.I)
        for kw in ("underline", "line-through")
        if re.search(rf"\b{kw}\b", dec_m.group(1), re.I)
    ]
    if dec_parts:
        extra_body_css += f"text-decoration:{' '.join(dict.fromkeys(dec_parts))};"

    # Strip Qt-specific inline CSS properties and huge default <p> margins
    inner = re.sub(r"-qt-[a-zA-Z0-9-]+\s*:[^;\"]*;?", "", inner)
    inner = re.sub(r"margin-(?:top|bottom|left|right)\s*:\s*\d+(?:\.\d+)?px\s*;?", "", inner)
    inner = re.sub(r"text-indent\s*:\s*0(?:px|pt)?\s*;?", "", inner)
    # Never allow double quotes (or &quot; entities) inside double-quoted style="..." attributes
    inner = re.sub(r'font-family\s*:\s*(?:"|&quot;)([^"&]+?)(?:"|&quot;)', r"font-family:'\1'", inner)
    # Replace nbsp-only paragraphs with explicit blank spacer
    inner = re.sub(r"<p([^>]*)>\s*(?:<br\s*/?>)?\s*</p>", r"<p\1>&nbsp;</p>", inner, flags=re.I)

    return (
        f'<div style="font-family:\'{html_lib.escape(default_font)}\',sans-serif;'
        f'font-size:{default_size_pt:.1f}pt;color:{html_lib.escape(default_color)};'
        f'line-height:{line_height_ratio:.2f};{extra_body_css}">{inner}</div>'
    )


@lru_cache(maxsize=512)
def _measure_html_height_cached(clean_html: str, width_tenths: int) -> float:
    css, arch = get_font_resources_for_html(clean_html)
    story = pymupdf.Story(html=clean_html, user_css=css, archive=arch)
    rect = pymupdf.Rect(0, 0, max(30.0, width_tenths / 10.0), 100000.0)
    _more, filled = story.place(rect)
    if filled[3] <= filled[1]:
        return 14.0
    return float(filled[3] - filled[1]) + 2.0


def measure_html_height(clean_html: str, width_pt: float) -> float:
    """Measure the exact height in PDF points required to render clean_html at width_pt."""
    if not clean_html or not clean_html.strip():
        return 14.0
    return _measure_html_height_cached(clean_html, int(round(max(30.0, width_pt) * 10.0)))


_BLOCK_TAGS = frozenset({"p", "ul", "ol", "div", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "table"})
_VOID_HTML_TAGS = frozenset({"br", "hr", "img", "input", "meta", "link", "wbr"})


class _TopLevelBlockSplitter(HTMLParser):
    """Split an HTML fragment into top-level block elements without stripping styling."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.blocks: list[str] = []
        self._tag_stack: list[str] = []
        self._current: list[str] = []
        self._stray: list[str] = []

    def _flush_stray(self) -> None:
        text = "".join(self._stray).strip()
        self._stray.clear()
        if text:
            self.blocks.append(f"<p>{text}</p>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tl = tag.lower()
        raw = self.get_starttag_text() or f"<{tag}>"
        if not self._tag_stack and tl in _BLOCK_TAGS:
            self._flush_stray()
            self._tag_stack.append(tl)
            self._current = [raw]
            return
        if self._tag_stack:
            self._current.append(raw)
            if tl not in _VOID_HTML_TAGS:
                self._tag_stack.append(tl)
        else:
            if tl == "br":
                self._flush_stray()
            elif tl in _VOID_HTML_TAGS:
                self._stray.append(raw)
            else:
                self._stray.append(raw)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raw = self.get_starttag_text() or f"<{tag}/>"
        if self._tag_stack:
            self._current.append(raw)
        else:
            self._stray.append(raw)

    def handle_endtag(self, tag: str) -> None:
        tl = tag.lower()
        if self._tag_stack:
            self._current.append(f"</{tag}>")
            for idx in range(len(self._tag_stack) - 1, -1, -1):
                if self._tag_stack[idx] == tl:
                    del self._tag_stack[idx:]
                    break
            if not self._tag_stack:
                self.blocks.append("".join(self._current))
                self._current = []
        else:
            self._stray.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if self._tag_stack:
            self._current.append(data)
        else:
            self._stray.append(data)

    def handle_entityref(self, name: str) -> None:
        self.handle_data(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.handle_data(f"&#{name};")

    def close(self) -> None:
        super().close()
        if self._current:
            for tag in reversed(self._tag_stack):
                self._current.append(f"</{tag}>")
            self.blocks.append("".join(self._current))
            self._current = []
            self._tag_stack.clear()
        self._flush_stray()


class _InlineHTMLTokenizer(HTMLParser):
    """Tokenize inline HTML into (open_tag_stack, raw_token, is_break, is_ws) entries."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.tokens: list[tuple[tuple[tuple[str, str], ...], str, bool, bool]] = []
        self._stack: list[tuple[str, str]] = []
        self._buf: list[str] = []

    def _flush_buf(self) -> None:
        if not self._buf:
            return
        chunk = "".join(self._buf)
        self._buf.clear()
        stack_snap = tuple(self._stack)
        for piece in re.findall(r"[^ \t\r\n]+[ \t\r\n]*|[ \t\r\n]+", chunk):
            if piece:
                self.tokens.append((stack_snap, piece, False, piece.strip(" \t\r\n") == ""))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._flush_buf()
        tl = tag.lower()
        raw = self.get_starttag_text() or f"<{tag}>"
        if tl in _VOID_HTML_TAGS:
            self.tokens.append((tuple(self._stack), raw, tl == "br", False))
        else:
            self._stack.append((tl, raw))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._flush_buf()
        tl = tag.lower()
        raw = self.get_starttag_text() or f"<{tag}/>"
        self.tokens.append((tuple(self._stack), raw, tl == "br", False))

    def handle_endtag(self, tag: str) -> None:
        self._flush_buf()
        tl = tag.lower()
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == tl:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        self._buf.append(data)

    def handle_entityref(self, name: str) -> None:
        self._buf.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self._buf.append(f"&#{name};")

    def close(self) -> None:
        super().close()
        self._flush_buf()


def _parse_top_level_blocks(html_fragment: str) -> list[str]:
    splitter = _TopLevelBlockSplitter()
    splitter.feed(html_fragment or "")
    splitter.close()
    return splitter.blocks


def _extract_outer_html_wrapper(
    clean_html: str,
    default_font: str,
    default_size_pt: float,
    default_color: str,
    line_height_ratio: float,
) -> tuple[str, str, str]:
    default_open = (
        f"<div style=\"font-family:'{html_lib.escape(default_font)}',sans-serif;"
        f'font-size:{default_size_pt:.1f}pt;color:{html_lib.escape(default_color)};'
        f'line-height:{line_height_ratio:.2f};">'
    )
    raw = (clean_html or "").strip()
    top = _parse_top_level_blocks(raw)
    if len(top) == 1:
        m = re.match(r"^(<div\b[^>]*>)(.*)(</div>)$", top[0], re.S | re.I)
        if m:
            return m.group(1), m.group(3), m.group(2)
    return default_open, "</div>", raw


def _render_inline_tokens(
    tokens: list[tuple[tuple[tuple[str, str], ...], str, bool, bool]],
    *,
    trim_start: bool = False,
    trim_end: bool = False,
) -> str:
    start = 0
    end = len(tokens)
    if trim_start:
        while start < end and (tokens[start][2] or tokens[start][3]):
            start += 1
    if trim_end:
        while end > start and (tokens[end - 1][2] or tokens[end - 1][3]):
            end -= 1
    sliced = list(tokens[start:end])
    if not sliced:
        return ""
    if trim_start:
        st0, piece0, br0, ws0 = sliced[0]
        if not br0:
            sliced[0] = (st0, piece0.lstrip(" \t\r\n"), br0, ws0)
    if trim_end:
        stl, piecel, brl, wsl = sliced[-1]
        if not brl:
            sliced[-1] = (stl, piecel.rstrip(" \t\r\n"), brl, wsl)

    out: list[str] = []
    open_stack: list[tuple[str, str]] = []
    for stack, piece, _is_br, _is_ws in sliced:
        common = 0
        limit = min(len(open_stack), len(stack))
        while common < limit and open_stack[common] == stack[common]:
            common += 1
        while len(open_stack) > common:
            tag_name, _ = open_stack.pop()
            out.append(f"</{tag_name}>")
        while common < len(stack):
            item = stack[common]
            out.append(item[1])
            open_stack.append(item)
            common += 1
        out.append(piece)
    while open_stack:
        tag_name, _ = open_stack.pop()
        out.append(f"</{tag_name}>")
    return "".join(out)


def _split_inline_html_block(
    prefix_blocks: list[str],
    blk_open: str,
    blk_close: str,
    inner_html: str,
    wrap_open: str,
    wrap_close: str,
    width_pt: float,
    avail_height_pt: float,
) -> tuple[str, str]:
    tok = _InlineHTMLTokenizer()
    tok.feed(inner_html or "")
    tok.close()
    tokens = tok.tokens
    if not tokens:
        return "", f"{blk_open}{inner_html}{blk_close}" if (inner_html or "").strip() else ""

    prefix_joined = "".join(prefix_blocks)
    lo, hi, best = 0, len(tokens), 0
    while lo <= hi:
        mid = (lo + hi) // 2
        fit_inner = _render_inline_tokens(tokens[:mid], trim_end=True) if mid > 0 else ""
        if not fit_inner:
            if mid == 0:
                lo = mid + 1
                continue
            cand_html = f"{wrap_open}{prefix_joined}{wrap_close}"
        else:
            cand_html = f"{wrap_open}{prefix_joined}{blk_open}{fit_inner}{blk_close}{wrap_close}"
        if measure_html_height(cand_html, width_pt) <= avail_height_pt:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1

    fit_inner = _render_inline_tokens(tokens[:best], trim_end=True) if best > 0 else ""
    over_inner = _render_inline_tokens(tokens[best:], trim_start=True) if best < len(tokens) else ""
    fit_blk = f"{blk_open}{fit_inner}{blk_close}" if fit_inner else ""
    over_blk = f"{blk_open}{over_inner}{blk_close}" if over_inner else ""
    return fit_blk, over_blk


class _TagElementExtractor(HTMLParser):
    """Extract top-level balanced <target_tag>...</target_tag> elements even when nested."""

    def __init__(self, target_tag: str) -> None:
        super().__init__(convert_charrefs=False)
        self._target = target_tag.lower()
        self.items: list[str] = []
        self._depth = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tl = tag.lower()
        raw = self.get_starttag_text() or f"<{tag}>"
        if self._depth == 0:
            if tl == self._target:
                self._depth = 1
                self._buf = [raw]
            return
        self._buf.append(raw)
        if tl == self._target and tl not in _VOID_HTML_TAGS:
            self._depth += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._depth > 0:
            self._buf.append(self.get_starttag_text() or f"<{tag}/>")

    def handle_endtag(self, tag: str) -> None:
        if self._depth == 0:
            return
        self._buf.append(f"</{tag}>")
        if tag.lower() == self._target:
            self._depth -= 1
            if self._depth == 0:
                self.items.append("".join(self._buf))
                self._buf = []

    def handle_data(self, data: str) -> None:
        if self._depth > 0:
            self._buf.append(data)

    def handle_entityref(self, name: str) -> None:
        if self._depth > 0:
            self._buf.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        if self._depth > 0:
            self._buf.append(f"&#{name};")

    def close(self) -> None:
        super().close()
        if self._depth > 0 and self._buf:
            self._buf.append(f"</{self._target}>" * self._depth)
            self.items.append("".join(self._buf))
            self._buf = []
            self._depth = 0


def _extract_balanced_elements(html_str: str, tag_name: str) -> list[str]:
    ext = _TagElementExtractor(tag_name)
    ext.feed(html_str or "")
    ext.close()
    return ext.items


def _split_single_block_to_fit(
    prefix_blocks: list[str],
    block_html: str,
    wrap_open: str,
    wrap_close: str,
    width_pt: float,
    avail_height_pt: float,
) -> tuple[str, str]:
    list_m = re.match(r"^(<(ul|ol)\b[^>]*>)(.*)(</\2>)$", block_html.strip(), re.S | re.I)
    if list_m:
        list_open, _list_tag, list_inner, list_close = list_m.groups()
        li_items = _extract_balanced_elements(list_inner, "li")
        if li_items:
            fit_lis: list[str] = []
            for idx, li in enumerate(li_items):
                cand_list = f"{list_open}{''.join(fit_lis + [li])}{list_close}"
                cand_html = f"{wrap_open}{''.join(prefix_blocks)}{cand_list}{wrap_close}"
                if measure_html_height(cand_html, width_pt) <= avail_height_pt:
                    fit_lis.append(li)
                else:
                    li_m = re.match(r"^(<li\b[^>]*>)(.*)(</li>)$", li, re.S | re.I)
                    fit_li, over_li = ("", li)
                    if li_m and not re.search(r"<(?:ul|ol)\b", li_m.group(2), re.I):
                        fit_li, over_li = _split_inline_html_block(
                            [],
                            li_m.group(1),
                            li_m.group(3),
                            li_m.group(2),
                            f"{wrap_open}{''.join(prefix_blocks)}{list_open}{''.join(fit_lis)}",
                            f"{list_close}{wrap_close}",
                            width_pt,
                            avail_height_pt,
                        )
                    fit_all_lis = list(fit_lis) + ([fit_li] if fit_li else [])
                    fit_part = f"{list_open}{''.join(fit_all_lis)}{list_close}" if fit_all_lis else ""
                    over_lis = ([over_li] if over_li else []) + li_items[idx + 1 :]
                    over_part = f"{list_open}{''.join(over_lis)}{list_close}" if over_lis else ""
                    return fit_part, over_part
            return f"{list_open}{''.join(fit_lis)}{list_close}", ""

    tbl_m = re.match(r"^(<table\b[^>]*>)(.*)(</table>)$", block_html.strip(), re.S | re.I)
    if tbl_m:
        tbl_open, tbl_inner, tbl_close = tbl_m.groups()
        thead_m = re.search(r"<thead\b[^>]*>.*?</thead>", tbl_inner, re.S | re.I)
        thead_html = thead_m.group(0) if thead_m else ""
        body_src = tbl_inner.replace(thead_html, "") if thead_html else tbl_inner
        rows = _extract_balanced_elements(body_src, "tr")
        if rows:
            fit_rows: list[str] = []
            for idx, tr in enumerate(rows):
                cand_tbl = f"{tbl_open}{thead_html}<tbody>{''.join(fit_rows + [tr])}</tbody>{tbl_close}"
                cand_html = f"{wrap_open}{''.join(prefix_blocks)}{cand_tbl}{wrap_close}"
                if measure_html_height(cand_html, width_pt) <= avail_height_pt:
                    fit_rows.append(tr)
                else:
                    fit_part = (
                        f"{tbl_open}{thead_html}<tbody>{''.join(fit_rows)}</tbody>{tbl_close}"
                        if fit_rows
                        else ""
                    )
                    rem_rows = rows[idx:]
                    over_part = (
                        f"{tbl_open}{thead_html}<tbody>{''.join(rem_rows)}</tbody>{tbl_close}"
                        if rem_rows
                        else ""
                    )
                    return fit_part, over_part
            return f"{tbl_open}{thead_html}<tbody>{''.join(fit_rows)}</tbody>{tbl_close}", ""

    div_m = re.match(r"^(<div\b[^>]*>)(.*)(</div>)$", block_html.strip(), re.S | re.I)
    if div_m:
        sub_blocks = _parse_top_level_blocks(div_m.group(2))
        if len(sub_blocks) > 1:
            return _split_block_list_to_fit(
                sub_blocks,
                f"{wrap_open}{''.join(prefix_blocks)}{div_m.group(1)}",
                f"{div_m.group(3)}{wrap_close}",
                width_pt,
                avail_height_pt,
                outer_wrap_for_return=(div_m.group(1), div_m.group(3)),
            )
        return _split_inline_html_block(
            prefix_blocks, div_m.group(1), div_m.group(3), div_m.group(2), wrap_open, wrap_close, width_pt, avail_height_pt
        )

    blk_m = re.match(
        r"^(<(?:p|h[1-6]|blockquote|pre)\b[^>]*>)(.*)(</(?:p|h[1-6]|blockquote|pre)>)$",
        block_html.strip(),
        re.S | re.I,
    )
    if blk_m:
        return _split_inline_html_block(
            prefix_blocks, blk_m.group(1), blk_m.group(3), blk_m.group(2), wrap_open, wrap_close, width_pt, avail_height_pt
        )
    return _split_inline_html_block(
        prefix_blocks, "<p>", "</p>", block_html, wrap_open, wrap_close, width_pt, avail_height_pt
    )


def _split_block_list_to_fit(
    blocks: list[str],
    wrap_open: str,
    wrap_close: str,
    width_pt: float,
    avail_height_pt: float,
    outer_wrap_for_return: tuple[str, str] | None = None,
) -> tuple[str, str]:
    ret_open, ret_close = outer_wrap_for_return or (wrap_open, wrap_close)
    fitting_blocks: list[str] = []
    for idx, blk in enumerate(blocks):
        cand_html = f"{wrap_open}{''.join(fitting_blocks + [blk])}{wrap_close}"
        if measure_html_height(cand_html, width_pt) <= avail_height_pt:
            fitting_blocks.append(blk)
            continue
        fit_blk, over_blk = _split_single_block_to_fit(
            fitting_blocks, blk, wrap_open, wrap_close, width_pt, avail_height_pt
        )
        fit_parts = list(fitting_blocks)
        if fit_blk:
            fit_parts.append(fit_blk)
        over_parts: list[str] = []
        if over_blk:
            over_parts.append(over_blk)
        over_parts.extend(blocks[idx + 1 :])
        return (
            f"{ret_open}{''.join(fit_parts)}{ret_close}" if fit_parts else "",
            f"{ret_open}{''.join(over_parts)}{ret_close}" if over_parts else "",
        )
    return f"{ret_open}{''.join(fitting_blocks)}{ret_close}" if fitting_blocks else "", ""


def split_html_to_fit(
    clean_html: str,
    plain_text: str,
    width_pt: float,
    avail_height_pt: float,
    default_font: str,
    default_size_pt: float,
    default_color: str,
    line_height_ratio: float,
) -> tuple[str, str]:
    """
    Split HTML/text cleanly into (fitting_html, overflow_html) when content exceeds
    available page height. Splits at block, list-item, or inline word boundaries while
    preserving inline formatting, line breaks, alignment, and background styling.
    """
    if avail_height_pt < default_size_pt * 1.1:
        return "", clean_html
    if clean_html and clean_html.strip() and measure_html_height(clean_html, width_pt) <= avail_height_pt:
        return clean_html, ""

    wrap_open, wrap_close, body_inner = _extract_outer_html_wrapper(
        clean_html, default_font, default_size_pt, default_color, line_height_ratio
    )
    blocks = _parse_top_level_blocks(body_inner)
    if blocks:
        return _split_block_list_to_fit(blocks, wrap_open, wrap_close, width_pt, avail_height_pt)

    p_fit, p_over = _split_plain_words(
        plain_text, width_pt, avail_height_pt, default_font, default_size_pt, default_color, line_height_ratio
    )
    return (
        f"{wrap_open}<p>{html_lib.escape(p_fit)}</p>{wrap_close}" if p_fit else "",
        f"{wrap_open}<p>{html_lib.escape(p_over)}</p>{wrap_close}" if p_over else "",
    )


def _split_plain_words(
    text: str,
    width_pt: float,
    avail_h: float,
    font: str,
    size_pt: float,
    color: str,
    line_ratio: float,
) -> tuple[str, str]:
    tokens = re.findall(r"\S+\s*|\s+", text or "")
    if not tokens:
        return "", ""
    lo, hi, best = 0, len(tokens), 0
    while lo <= hi:
        mid = (lo + hi) // 2
        cand_txt = "".join(tokens[:mid]).rstrip()
        cand_html = (
            f"<div style=\"font-family:'{html_lib.escape(font)}',sans-serif;"
            f'font-size:{size_pt:.1f}pt;color:{html_lib.escape(color)};'
            f'line-height:{line_ratio:.2f};"><p>{html_lib.escape(cand_txt)}</p></div>'
        )
        if not cand_txt or measure_html_height(cand_html, width_pt) <= avail_h:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    fit = "".join(tokens[:best]).strip()
    over = "".join(tokens[best:]).strip()
    return fit, over


def create_blank_pdf_bytes(width: float = 595.28, height: float = 841.89) -> bytes:
    """Create a clean single-page blank PDF document (default A4 portrait)."""
    doc = pymupdf.open()
    try:
        doc.new_page(width=width, height=height)
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def create_sample_pdf_bytes() -> bytes:
    """Generate a crisp sample multi-page PDF for quick testing and welcome flow."""
    doc = pymupdf.open()
    try:
        p1 = doc.new_page(width=595.28, height=841.89)
        p1.insert_text((44, 56), "Personal PDF Suite — Windows Edition", fontname="hebo", fontsize=20, color=(0.91, 0.18, 0.25))
        p1.insert_text((44, 88), "Vector In-Place Text Editing & Professional PDF Toolkit", fontname="helv", fontsize=12, color=(0.3, 0.35, 0.42))
        p1.insert_htmlbox(
            pymupdf.Rect(44, 114, 550, 260),
            "<p>Click any paragraph in <b>Edit &amp; Watermark</b> mode to modify text directly in place. "
            "Formatting such as <b>bold</b>, <i>italic</i>, <u>underline</u>, and "
            "<span style='color:#2563eb'>custom colors</span> is preserved as sharp vector text.</p>"
            "<p>If you add multiple paragraphs, lower content automatically reflows downward and cascades "
            "cleanly onto Page 2 without clipping or pixel blur.</p>",
        )
        p1.insert_text((44, 290), "Key Capabilities:", fontname="hebo", fontsize=14, color=(0.06, 0.09, 0.16))
        p1.insert_htmlbox(
            pymupdf.Rect(44, 312, 550, 460),
            "<p>• Native Qt6 High-DPI Continuous Viewer with Search &amp; Bookmarks</p>"
            "<p>• Vector Redactions, Whiteout, AES-256 Encryption &amp; Signatures</p>"
            "<p>• Visual Page Organizer, Split, Merge, Watermarks &amp; Bates Numbering</p>",
        )

        p2 = doc.new_page(width=595.28, height=841.89)
        p2.insert_text((44, 60), "Page 2 — Reflow & Multi-Page Workspace", fontname="hebo", fontsize=16, color=(0.06, 0.09, 0.16))
        p2.insert_htmlbox(
            pymupdf.Rect(44, 92, 550, 220),
            "<p>Content overflowing from Page 1 cascades cleanly above this paragraph while keeping "
            "all margins, fonts, and vector crispness intact.</p>",
        )
        return doc.tobytes(deflate=True, garbage=3)
    finally:
        doc.close()


def _detect_html_align(html_str: str, fallback: str = "left") -> str:
    """Detect explicit paragraph horizontal alignment from HTML/CSS attributes."""
    low = (html_str or "").lower()
    m = re.search(r"(?:text-align\s*:\s*|align\s*=\s*['\"]?)(center|right|justify|left)\b", low)
    return m.group(1) if m else fallback


@dataclass
class _PlacedFlowItem:
    kind: str  # "html" or "image"
    x0: float
    y0: float
    x1: float
    y1: float
    html: str = ""
    plain_text: str = ""
    font_family: str = "Calibri"
    font_size: float = 12.0
    color_hex: str = "#000000"
    line_height_ratio: float = 1.25
    align: str = "left"
    image_bytes: bytes | None = None
    base_page_idx: int = -1
    base_block_id: str = ""
    base_rect: tuple[float, float, float, float] | None = None
    full_edit_html: str | None = None
    full_edit_text: str | None = None
    is_new_block: bool = False


def ensure_annotation_appearance_streams(doc: pymupdf.Document) -> int:
    """Ensure every annotation in doc has an explicit normal appearance stream (/AP)."""
    updated = 0
    for page in doc:
        for annot in list(page.annots() or []):
            try:
                kind, _val = doc.xref_get_key(annot.xref, "AP/N")
                if kind == "null":
                    annot.update()
                    updated += 1
            except Exception:
                continue
    return updated


class PDFDocumentEngine:
    """Manages base PDF bytes, live vector preview builds, text blocks, and annotations."""

    def __init__(self, pdf_bytes: bytes | None = None, name: str = "document.pdf", file_path: str | None = None):
        self.base_pdf_bytes: bytes = pdf_bytes or b""
        self.name: str = name
        self.file_path: str | None = file_path
        self.needs_password: bool = False
        self._password: str | None = None
        self._encryption_perms: int | None = None

        # Non-destructive overlay state (all coordinates in PDF points)
        self.in_place_edits: dict[int, dict[str, TextEditOp]] = {}  # page_idx -> {block_id: TextEditOp}
        self.ink_strokes: dict[int, list[InkStroke]] = {}
        self.shapes: dict[int, list[ShapeItem]] = {}
        self.markups: dict[int, list[TextMarkup]] = {}
        self.sticky_notes: dict[int, list[StickyNote]] = {}
        self.text_boxes: dict[int, list[FloatingTextBox]] = {}
        self.stamps: dict[int, list[StampItem]] = {}
        self.whiteouts: dict[int, list[WhiteoutBox]] = {}
        self.redactions: dict[int, list[RedactionBox]] = {}
        self.custom_bookmarks: list[tuple[str, int]] = []  # (title, page_idx)
        self.form_values: dict[tuple[int, int], object] = {}  # (page_idx, widget_idx) -> value
        self.bates_config: dict | None = None

        self._working_bytes_cache: bytes | None = None
        self._working_doc: pymupdf.Document | None = None
        self._text_blocks_cache: dict[int, list[TextBlock]] = {}
        self._preview_flow_blocks: dict[int, list[TextBlock]] = {}
        self._preview_bates_boxes: dict[int, tuple[str, tuple[float, float, float, float]]] = {}
        self._base_revision: int = 0
        self._edit_revision: int = 0
        self._modified_pages: set[int] = set()

        if self.base_pdf_bytes:
            self._open_base_check()

    def _lift_bates_from_doc(self, doc: pymupdf.Document) -> bool:
        """Extract saved PersonalPDF Bates layer into self.bates_config so base stays Bates-free."""
        extracted = strip_bates_from_doc(doc)
        if extracted is not None:
            self.bates_config = extracted
            return True
        return False

    def _lift_sticky_notes_from_doc(self, doc: pymupdf.Document) -> bool:
        """Lift native PDF Text annotations into editable StickyNote overlays cleanly."""
        lifted_any = False
        for pno, page in enumerate(doc):
            rot_m = page.rotation_matrix if (page.rotation % 360) else None
            annots = list(page.annots() or [])
            for annot in annots:
                if not annot.type or annot.type[0] != pymupdf.PDF_ANNOT_TEXT:
                    continue
                r = annot.rect * rot_m if rot_m is not None else annot.rect
                info = annot.info or {}
                colors = annot.colors or {}
                rgb = colors.get("stroke") or colors.get("fill")
                if isinstance(rgb, (list, tuple)) and len(rgb) >= 3:
                    hex_col = (
                        f"#{max(0, min(255, int(round(float(rgb[0]) * 255)))):02x}"
                        f"{max(0, min(255, int(round(float(rgb[1]) * 255)))):02x}"
                        f"{max(0, min(255, int(round(float(rgb[2]) * 255)))):02x}"
                    )
                else:
                    hex_col = "#facc15"
                status = "None"
                replies: list[dict[str, str]] = []
                try:
                    m_kind, m_val = doc.xref_get_key(annot.xref, "PersonalPDFNoteMeta")
                    if m_kind == "string" and m_val:
                        import json as _json

                        parsed = _json.loads(m_val)
                        if isinstance(parsed, dict):
                            raw_st = str(parsed.get("status") or "None")
                            if raw_st:
                                status = raw_st
                            raw_rep = parsed.get("replies")
                            if isinstance(raw_rep, list):
                                replies = [dict(r) for r in raw_rep if isinstance(r, dict)]
                except Exception:
                    pass
                note = StickyNote(
                    page_idx=pno,
                    x=float(r.x0),
                    y=float(r.y0),
                    text=str(info.get("content") or ""),
                    author=str(info.get("title") or "Author"),
                    color_hex=hex_col,
                    locked=bool(annot.flags & pymupdf.PDF_ANNOT_IS_LOCKED),
                    status=status,
                    replies=replies,
                )
                self.sticky_notes.setdefault(pno, []).append(note)
                page.delete_annot(annot)
                lifted_any = True
        return lifted_any

    def _open_base_check(self) -> None:
        doc = pymupdf.open(stream=self.base_pdf_bytes, filetype="pdf")
        try:
            if not doc.is_pdf:
                raise ValueError("The selected file is not a valid PDF document.")
            self.needs_password = bool(doc.needs_pass)
            if not self.needs_password:
                changed = self._lift_bates_from_doc(doc)
                changed = self._lift_sticky_notes_from_doc(doc) or changed
                if changed:
                    self.base_pdf_bytes = doc.tobytes(deflate=True, garbage=3)
        finally:
            doc.close()

    def authenticate(self, password: str) -> bool:
        doc = pymupdf.open(stream=self.base_pdf_bytes, filetype="pdf")
        try:
            if not doc.is_pdf:
                return False
            if not doc.needs_pass:
                self.needs_password = False
                return True
            ok = bool(doc.authenticate(password))
            if ok:
                # Normalize to decrypted in-memory bytes so editing/saving works smoothly
                pt, pv = doc.xref_get_key(-1, "Encrypt/P")
                self._encryption_perms = int(pv) if pt == "int" else int(doc.permissions)
                self._lift_bates_from_doc(doc)
                self._lift_sticky_notes_from_doc(doc)
                self.base_pdf_bytes = doc.tobytes(deflate=True, garbage=3)
                self._password = password
                self.needs_password = False
                self._base_revision += 1
                self.invalidate_cache()
            return ok
        finally:
            doc.close()

    def invalidate_cache(self) -> None:
        self._working_bytes_cache = None
        if self._working_doc is not None:
            self._working_doc.close()
            self._working_doc = None
        self._text_blocks_cache.clear()
        self._preview_flow_blocks.clear()
        self._preview_bates_boxes.clear()
        self._modified_pages.clear()
        self._edit_revision += 1

    def close(self) -> None:
        """Close any cached PyMuPDF working document handle."""
        if self._working_doc is not None:
            self._working_doc.close()
            self._working_doc = None
        self._working_bytes_cache = None

    def set_bates_config(self, cfg: dict | None) -> None:
        """Set or remove non-destructive document Bates numbering configuration."""
        self.bates_config = normalize_bates_config(cfg)
        self._base_revision += 1
        self.invalidate_cache()

    def export_snapshot(self) -> dict:
        """Capture base PDF bytes and all pending edits/annotations for undo/redo."""
        return {
            "base_pdf_bytes": self.base_pdf_bytes,
            "in_place_edits": copy.deepcopy(self.in_place_edits),
            "ink_strokes": copy.deepcopy(self.ink_strokes),
            "shapes": copy.deepcopy(self.shapes),
            "markups": copy.deepcopy(self.markups),
            "sticky_notes": copy.deepcopy(self.sticky_notes),
            "text_boxes": copy.deepcopy(self.text_boxes),
            "stamps": copy.deepcopy(self.stamps),
            "whiteouts": copy.deepcopy(self.whiteouts),
            "redactions": copy.deepcopy(self.redactions),
            "custom_bookmarks": list(self.custom_bookmarks),
            "form_values": dict(self.form_values),
            "bates_config": copy.deepcopy(self.bates_config),
            "_password": self._password,
            "_encryption_perms": self._encryption_perms,
        }

    def restore_snapshot(self, snap: dict) -> None:
        """Restore engine state from a previously exported snapshot."""
        self.base_pdf_bytes = snap["base_pdf_bytes"]
        self.in_place_edits = copy.deepcopy(snap["in_place_edits"])
        self.ink_strokes = copy.deepcopy(snap["ink_strokes"])
        self.shapes = copy.deepcopy(snap["shapes"])
        self.markups = copy.deepcopy(snap["markups"])
        self.sticky_notes = copy.deepcopy(snap["sticky_notes"])
        self.text_boxes = copy.deepcopy(snap["text_boxes"])
        self.stamps = copy.deepcopy(snap["stamps"])
        self.whiteouts = copy.deepcopy(snap["whiteouts"])
        self.redactions = copy.deepcopy(snap["redactions"])
        self.custom_bookmarks = list(snap["custom_bookmarks"])
        self.form_values = dict(snap["form_values"])
        self.bates_config = copy.deepcopy(snap.get("bates_config"))
        self._password = snap.get("_password")
        self._encryption_perms = snap.get("_encryption_perms")
        self.needs_password = False
        self._base_revision += 1
        self.invalidate_cache()

    def get_page_render_revision(self, page_idx: int) -> int:
        """Return page render revision combining base snapshots and page-level edits."""
        has_text_edits = any(v for v in self.in_place_edits.values())
        if not has_text_edits and not self.form_values:
            return self._base_revision * 1_000_000
        self._get_preview_doc()
        edit_rev = self._edit_revision if page_idx in self._modified_pages else 0
        return self._base_revision * 1_000_000 + edit_rev

    def has_pending_edits_or_annotations(self) -> bool:
        return any(
            [
                any(v for v in self.in_place_edits.values()),
                any(v for v in self.ink_strokes.values()),
                any(v for v in self.shapes.values()),
                any(v for v in self.markups.values()),
                any(v for v in self.sticky_notes.values()),
                any(v for v in self.text_boxes.values()),
                any(v for v in self.stamps.values()),
                any(v for v in self.whiteouts.values()),
                any(v for v in self.redactions.values()),
                bool(self.custom_bookmarks),
                bool(self.form_values),
                bool(self.bates_config),
            ]
        )

    def _apply_form_values_to_doc(self, doc: pymupdf.Document) -> None:
        """Apply pending interactive form widget values onto an open MuPDF document."""
        if not self.form_values:
            return
        by_page: dict[int, list[tuple[int, object]]] = {}
        for (p_idx, w_idx), val in self.form_values.items():
            by_page.setdefault(p_idx, []).append((w_idx, val))
        for p_idx, updates in by_page.items():
            if not (0 <= p_idx < len(doc)):
                continue
            page = doc[p_idx]
            widgets = list(page.widgets())
            for w_idx, val in updates:
                if 0 <= w_idx < len(widgets):
                    w = widgets[w_idx]
                    w.field_value = val
                    w.update()
                    self._modified_pages.add(p_idx)

    def _get_preview_doc(self) -> pymupdf.Document:
        """
        Return the MuPDF document reflecting base PDF + any committed in-place text edits/reflows
        (Vector WYSIWYG!). Annotations/stamps/textboxes remain editable overlays until Save/Export.
        """
        if self._working_doc is not None:
            return self._working_doc
        if any(v for v in self.in_place_edits.values()):
            self._working_bytes_cache = self.build_bytes_with_text_edits(self.base_pdf_bytes)
        else:
            self._working_bytes_cache = self.base_pdf_bytes
        doc = pymupdf.open(stream=self._working_bytes_cache, filetype="pdf")
        if self.form_values:
            self._apply_form_values_to_doc(doc)
        if self.bates_config:
            self._preview_bates_boxes = apply_bates_to_doc(doc, **self.bates_config)
        self._working_doc = doc
        return self._working_doc

    def get_base_doc(self) -> pymupdf.Document:
        return pymupdf.open(stream=self.base_pdf_bytes, filetype="pdf")

    @property
    def page_count(self) -> int:
        if not self.base_pdf_bytes or self.needs_password:
            return 0
        return len(self._get_preview_doc())

    def get_page_size(self, page_idx: int) -> tuple[float, float]:
        doc = self._get_preview_doc()
        p = doc[max(0, min(page_idx, len(doc) - 1))]
        return float(p.rect.width), float(p.rect.height)

    def get_page_labels(self) -> list[str]:
        """Return logical PDF page labels (e.g. 'i', 'ii', '1', 'A-1'), empty string if unset."""
        if not self.base_pdf_bytes or self.needs_password:
            return []
        doc = self._get_preview_doc()
        labels: list[str] = []
        for page in doc:
            try:
                labels.append(str(page.get_label() or "").strip())
            except Exception:
                labels.append("")
        return labels

    def get_layers(self) -> list[dict]:
        """Return PDF Optional Content layer UI entries ([{number, text, on, locked, depth}])."""
        if not self.base_pdf_bytes or self.needs_password:
            return []
        doc = self._get_preview_doc()
        try:
            return list(doc.layer_ui_configs() or [])
        except Exception:
            return []

    def set_layer_visible(self, layer_number: int, visible: bool) -> bool:
        """Toggle an Optional Content layer's visibility on the preview document."""
        if not self.base_pdf_bytes or self.needs_password:
            return False
        doc = self._get_preview_doc()
        try:
            doc.set_layer_ui_config(int(layer_number), action=0 if visible else 2)
        except Exception:
            return False
        self._base_revision += 1
        return True

    def render_page_rgb(
        self, page_idx: int, zoom: float = 1.0, rotation: int = 0
    ) -> tuple[bytes, int, int, int]:
        """Render page composited onto solid white paper (RGB888) so transparent areas never turn grey."""
        doc = self._get_preview_doc()
        page = doc[max(0, min(page_idx, len(doc) - 1))]
        mat = pymupdf.Matrix(zoom, zoom).prerotate(rotation % 360)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        return pix.samples, pix.width, pix.height, pix.stride

    def render_page_rgba(
        self, page_idx: int, zoom: float = 1.0, rotation: int = 0
    ) -> tuple[bytes, int, int]:
        doc = self._get_preview_doc()
        page = doc[max(0, min(page_idx, len(doc) - 1))]
        mat = pymupdf.Matrix(zoom, zoom).prerotate(rotation % 360)
        pix = page.get_pixmap(matrix=mat, alpha=True)
        return pix.samples, pix.width, pix.height

    def render_thumbnail_rgb(
        self, page_idx: int, max_width: int = 150, rotation: int = 0
    ) -> tuple[bytes, int, int, int]:
        doc = self._get_preview_doc()
        page = doc[max(0, min(page_idx, len(doc) - 1))]
        rot = rotation % 360
        disp_w = page.rect.height if rot in (90, 270) else page.rect.width
        zoom = max_width / max(1.0, disp_w)
        mat = pymupdf.Matrix(zoom, zoom).prerotate(rot)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        return pix.samples, pix.width, pix.height, pix.stride

    def render_thumbnail_rgba(self, page_idx: int, max_width: int = 150) -> tuple[bytes, int, int]:
        doc = self._get_preview_doc()
        page = doc[max(0, min(page_idx, len(doc) - 1))]
        zoom = max_width / max(1.0, page.rect.width)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=True)
        return pix.samples, pix.width, pix.height

    def get_toc(self) -> list[tuple[int, str, int]]:
        """Return outline entries as (level, title, zero_based_page_idx)."""
        if not self.base_pdf_bytes or self.needs_password:
            return []
        doc = self._get_preview_doc()
        raw_toc = doc.get_toc(simple=True) or []
        max_idx = max(0, len(doc) - 1)
        return [(lvl, title, min(max(0, pno - 1), max_idx)) for lvl, title, pno in raw_toc]

    @staticmethod
    def _find_healed_line_hits(
        page: pymupdf.Page,
        pat: re.Pattern[str],
    ) -> list[tuple[float, float, float, float]]:
        """Find matches in healed reading-order lines to catch broken-CMap ligatures."""
        words = page.get_text("words") or []
        if not words:
            return []

        lines_by_key: dict[tuple[int, int], list[tuple]] = {}
        for w in words:
            lines_by_key.setdefault((int(w[5]), int(w[6])), []).append(w)

        found: list[tuple[float, float, float, float]] = []
        for _key, wlist in lines_by_key.items():
            wlist.sort(key=lambda w: (int(w[7]), float(w[0])))
            parts: list[str] = []
            spans: list[tuple[int, int, tuple[float, float, float, float]]] = []
            pos = 0
            for w in wlist:
                hw = heal_pdf_text(str(w[4]))
                if not hw:
                    continue
                if parts:
                    parts.append(" ")
                    pos += 1
                end = pos + len(hw)
                parts.append(hw)
                spans.append((pos, end, (float(w[0]), float(w[1]), float(w[2]), float(w[3]))))
                pos = end
            if not spans:
                continue
            line_txt = "".join(parts)
            for m in pat.finditer(line_txt):
                ms, me = m.start(), m.end()
                if me <= ms:
                    continue
                bx0 = by0 = float("inf")
                bx1 = by1 = float("-inf")
                for cs, ce, (wx0, wy0, wx1, wy1) in spans:
                    if ce <= ms or cs >= me:
                        continue
                    wlen = max(1, ce - cs)
                    sub_s = max(0, ms - cs)
                    sub_e = min(wlen, me - cs)
                    ww = max(1.0, wx1 - wx0)
                    sx0 = wx0 + ww * (sub_s / wlen)
                    sx1 = wx0 + ww * (sub_e / wlen)
                    bx0 = min(bx0, sx0)
                    by0 = min(by0, wy0)
                    bx1 = max(bx1, sx1)
                    by1 = max(by1, wy1)
                if bx0 < bx1 and by0 < by1:
                    found.append((bx0, by0, bx1, by1))
        return found

    def search_text(
        self,
        query: str,
        case_sensitive: bool = False,
        whole_word: bool = False,
    ) -> list[SearchHit]:
        """Find all matching occurrences across all pages, including ligature-healed text."""
        q = (query or "").strip()
        if not q or not self.base_pdf_bytes or self.needs_password:
            return []
        doc = self._get_preview_doc()
        case_pat = re.compile(re.escape(q)) if case_sensitive else None
        word_pat = compile_text_pattern(q, case_sensitive=case_sensitive, whole_word=True) if whole_word else None
        line_pat = compile_text_pattern(q, case_sensitive=case_sensitive, whole_word=whole_word)
        q_has_space = any(ch.isspace() for ch in q)
        hits: list[SearchHit] = []
        for pno, page in enumerate(doc):
            words = page.get_text("words") or [] if (case_sensitive or whole_word) else []
            rot_m = page.rotation_matrix if (page.rotation % 360) else None
            page_rects: list[pymupdf.Rect] = []
            for r in page.search_for(q):
                if case_pat is not None:
                    box = pymupdf.Rect(r.x0 - 1.5, r.y0 - 1.5, r.x1 + 1.5, r.y1 + 1.5)
                    box_txt = re.sub(r"\s+", " ", heal_pdf_text(page.get_textbox(box) or ""))
                    if not case_pat.search(box_txt):
                        continue
                if word_pat is not None:
                    ry_pad = min(2.0, max(0.2, (r.y1 - r.y0) * 0.15))
                    r_inner = pymupdf.Rect(r.x0 + 0.2, r.y0 + ry_pad, max(r.x0 + 0.4, r.x1 - 0.2), max(r.y0 + ry_pad + 0.2, r.y1 - ry_pad))
                    w_hits = [heal_pdf_text(str(w[4])) for w in words if pymupdf.Rect(w[:4]).intersects(r_inner)]
                    joined_w = " ".join(w_hits)
                    if w_hits and not word_pat.search(joined_w):
                        if not q_has_space:
                            continue
                        first_tok = q.split()[0]
                        last_tok = q.split()[-1]
                        if not (
                            re.search(rf"(?<!\w){re.escape(first_tok)}$", joined_w, 0 if case_sensitive else re.IGNORECASE)
                            or re.search(rf"^{re.escape(last_tok)}(?!\w)", joined_w, 0 if case_sensitive else re.IGNORECASE)
                        ):
                            continue
                page_rects.append(pymupdf.Rect(r))

            for cand_tuple in self._find_healed_line_hits(page, line_pat):
                cand = pymupdf.Rect(cand_tuple)
                if any(
                    not (ex & cand).is_empty
                    and (ex & cand).get_area() / max(1e-3, min(ex.get_area(), cand.get_area())) >= 0.35
                    for ex in page_rects
                ):
                    continue
                page_rects.append(cand)

            if rot_m is not None:
                page_rects = [pymupdf.Rect(r) * rot_m for r in page_rects]
            page_rects.sort(key=lambda r: (round(r.y0 / 4.0), r.x0))
            for r in page_rects:
                hits.append(SearchHit(page_idx=pno, rect=(r.x0, r.y0, r.x1, r.y1), snippet=q))
        return hits

    def get_page_links(self, page_idx: int) -> list[dict]:
        """Return MuPDF hyperlink descriptors on page_idx."""
        if not self.base_pdf_bytes or self.needs_password:
            return []
        doc = self._get_preview_doc()
        if not (0 <= page_idx < len(doc)):
            return []
        page = doc[page_idx]
        return list(page.get_links() or [])

    def find_link_at(self, page_idx: int, pt_x: float, pt_y: float) -> dict | None:
        """Return the PDF link containing (pt_x, pt_y) in PDF points, if any."""
        pt = pymupdf.Point(pt_x, pt_y)
        for lnk in self.get_page_links(page_idx):
            rect = lnk.get("from")
            if rect is not None and pymupdf.Rect(rect).contains(pt):
                return lnk
        return None

    def get_form_widgets(self, page_idx: int) -> list[dict]:
        """Return interactive AcroForm widget descriptors for page_idx."""
        if not self.base_pdf_bytes or self.needs_password:
            return []
        doc = self._get_preview_doc()
        if not (0 <= page_idx < len(doc)):
            return []
        page = doc[page_idx]
        rot_m = page.rotation_matrix if (page.rotation % 360) else None
        out: list[dict] = []
        for idx, w in enumerate(page.widgets()):
            r = w.rect * rot_m if rot_m is not None else w.rect
            try:
                on_state = w.on_state()
            except Exception:
                on_state = None
            out.append(
                {
                    "idx": idx,
                    "rect": (float(r.x0), float(r.y0), float(r.x1), float(r.y1)),
                    "field_type": int(w.field_type),
                    "field_name": w.field_name or f"field_{idx}",
                    "value": w.field_value,
                    "on_state": on_state,
                    "choices": list(w.choice_values or []),
                    "field_flags": int(w.field_flags),
                    "is_readonly": bool(w.field_flags & pymupdf.PDF_FIELD_IS_READ_ONLY),
                }
            )
        return out

    def find_form_widget_at(self, page_idx: int, pt_x: float, pt_y: float) -> dict | None:
        """Locate the interactive form widget containing (pt_x, pt_y) in PDF points."""
        pt = pymupdf.Point(pt_x, pt_y)
        for w in self.get_form_widgets(page_idx):
            if pymupdf.Rect(w["rect"]).contains(pt):
                return w
        return None

    def set_form_value(self, page_idx: int, widget_idx: int, value: object) -> None:
        key = (page_idx, widget_idx)
        self.form_values.pop(key, None)
        self.form_values[key] = value
        self.invalidate_cache()

    def remove_form_value(self, page_idx: int, widget_idx: int) -> None:
        self.form_values.pop((page_idx, widget_idx), None)
        self.invalidate_cache()

    def extract_text_blocks(self, page_idx: int, use_base: bool = False) -> list[TextBlock]:
        """Extract clean structural paragraph/heading blocks with healed text and rich HTML."""
        if not use_base and page_idx in self._text_blocks_cache:
            return self._text_blocks_cache[page_idx]

        # Ensure preview build has populated _preview_flow_blocks when edits exist
        if not use_base and any(v for v in self.in_place_edits.values()):
            self._get_preview_doc()
            if page_idx in self._preview_flow_blocks:
                mapped = self._preview_flow_blocks[page_idx]
                self._text_blocks_cache[page_idx] = mapped
                return mapped

        doc = self.get_base_doc() if use_base else self._get_preview_doc()
        if page_idx < 0 or page_idx >= len(doc):
            if use_base:
                doc.close()
            return []

        page = doc[page_idx]
        raw_dict = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)
        rot_m = page.rotation_matrix if (page.rotation % 360) else None
        rot_lin = (
            pymupdf.Matrix(rot_m.a, rot_m.b, rot_m.c, rot_m.d, 0, 0)
            if rot_m is not None
            else None
        )
        page_w, bg_fills, page_links = self._extract_page_visual_meta(page)
        if use_base:
            doc.close()

        blocks: list[TextBlock] = []
        for b_idx, blk in enumerate(raw_dict.get("blocks", [])):
            if blk.get("type") != 0:
                continue
            lines = [
                ln for ln in blk.get("lines", []) if self._is_horizontal_line(ln, rot_lin)
            ]
            if not lines:
                continue
            if rot_m is not None:
                lines = self._transform_dict_lines_to_display(lines, rot_m)

            # Split block if a line inside it jumps dramatically in font size (heading vs body)
            sub_groups = self._split_block_on_heading_change(lines)
            for s_idx, group_lines in enumerate(sub_groups):
                tb = self._build_text_block(
                    page_idx,
                    f"p{page_idx}_b{b_idx}_{s_idx}",
                    group_lines,
                    page_width=page_w,
                    bg_fills=bg_fills,
                    page_links=page_links,
                )
                if tb is not None:
                    if not use_base and page_idx in self._preview_bates_boxes:
                        b_label, b_rect = self._preview_bates_boxes[page_idx]
                        if tb.plain_text.strip() == b_label.strip() and pymupdf.Rect(tb.rect).intersects(
                            pymupdf.Rect(b_rect)
                        ):
                            continue
                    blocks.append(tb)

        if rot_m is not None:
            blocks.sort(key=lambda b: (round(b.rect[1] / 4.0), b.rect[0]))

        if not use_base:
            self._text_blocks_cache[page_idx] = blocks
        return blocks

    @staticmethod
    def _transform_dict_lines_to_display(lines: list[dict], rm: pymupdf.Matrix) -> list[dict]:
        mapped: list[dict] = []
        for ln in lines:
            nl = dict(ln)
            lb = pymupdf.Rect(ln["bbox"]) * rm
            nl["bbox"] = (float(lb.x0), float(lb.y0), float(lb.x1), float(lb.y1))
            new_spans: list[dict] = []
            for sp in ln.get("spans", []):
                ns = dict(sp)
                sb = sp.get("bbox")
                if sb:
                    sr = pymupdf.Rect(sb) * rm
                    ns["bbox"] = (float(sr.x0), float(sr.y0), float(sr.x1), float(sr.y1))
                new_spans.append(ns)
            nl["spans"] = new_spans
            mapped.append(nl)
        mapped.sort(key=lambda l: (round(float(l["bbox"][1]) / 3.0), float(l["bbox"][0])))
        return mapped

    @staticmethod
    def _is_horizontal_line(ln: dict, rot_lin: pymupdf.Matrix | None = None) -> bool:
        d = ln.get("dir", (1.0, 0.0))
        pt = pymupdf.Point(float(d[0]), float(d[1]))
        if rot_lin is not None:
            pt = pt * rot_lin
        return pt.x >= 0.7 and abs(pt.y) < 0.5

    def _split_block_on_heading_change(self, lines: list[dict]) -> list[list[dict]]:
        def _line_text(ln: dict) -> str:
            return "".join(s.get("text", "") for s in ln.get("spans", [])).strip()

        def _line_size(ln: dict) -> float:
            sizes = [float(s.get("size", 12.0)) for s in ln.get("spans", []) if s.get("text", "").strip()]
            return max(sizes) if sizes else 12.0

        non_empty = [ln for ln in lines if _line_text(ln)]
        if len(non_empty) <= 1:
            return [non_empty] if non_empty else []

        groups: list[list[dict]] = [[non_empty[0]]]
        prev_size = _line_size(non_empty[0])
        for ln in non_empty[1:]:
            cur_size = _line_size(ln)
            if abs(cur_size - prev_size) >= 1.8:
                groups.append([ln])
            else:
                groups[-1].append(ln)
            prev_size = cur_size
        return groups

    @staticmethod
    def _hex_luminance(hex_color: str) -> float:
        c = (hex_color or "#000000").strip().lstrip("#")
        if len(c) != 6:
            return 0.0
        try:
            r = int(c[0:2], 16) / 255.0
            g = int(c[2:4], 16) / 255.0
            b = int(c[4:6], 16) / 255.0
            return 0.299 * r + 0.587 * g + 0.114 * b
        except ValueError:
            return 0.0

    @classmethod
    def _extract_page_visual_meta(
        cls, page: pymupdf.Page
    ) -> tuple[
        float,
        list[tuple[tuple[float, float, float, float], str]],
        list[tuple[tuple[float, float, float, float], str]],
    ]:
        """Collect page width, non-white filled background rects, and URI link boxes."""
        page_w = float(page.rect.width)
        rot_m = page.rotation_matrix if (page.rotation % 360) else None
        bg_fills: list[tuple[tuple[float, float, float, float], str]] = []
        try:
            for d in page.get_drawings():
                fill = d.get("fill")
                r = d.get("rect")
                if not fill or r is None or len(fill) < 3:
                    continue
                if rot_m is not None:
                    r = pymupdf.Rect(r) * rot_m
                if float(r.width) < 10.0 or float(r.height) < 6.0:
                    continue
                hx = "#{:02x}{:02x}{:02x}".format(
                    max(0, min(255, int(round(float(fill[0]) * 255)))),
                    max(0, min(255, int(round(float(fill[1]) * 255)))),
                    max(0, min(255, int(round(float(fill[2]) * 255)))),
                )
                if cls._hex_luminance(hx) < 0.85:
                    bg_fills.append(((float(r.x0), float(r.y0), float(r.x1), float(r.y1)), hx))
        except Exception:
            pass
        page_links: list[tuple[tuple[float, float, float, float], str]] = []
        try:
            for lk in page.get_links():
                uri = lk.get("uri")
                fr = lk.get("from")
                if uri and fr is not None:
                    page_links.append(((float(fr.x0), float(fr.y0), float(fr.x1), float(fr.y1)), str(uri)))
        except Exception:
            pass
        return page_w, bg_fills, page_links

    def _build_text_block(
        self,
        page_idx: int,
        block_id: str,
        lines: list[dict],
        *,
        page_width: float = 0.0,
        bg_fills: list[tuple[tuple[float, float, float, float], str]] | None = None,
        page_links: list[tuple[tuple[float, float, float, float], str]] | None = None,
    ) -> TextBlock | None:
        all_spans: list[dict] = []
        x0 = y0 = float("inf")
        x1 = y1 = float("-inf")
        plain_lines: list[str] = []
        line_boxes: list[tuple[float, float, float, float]] = []

        for ln in lines:
            lx0, ly0, lx1, ly1 = ln["bbox"]
            line_chars = "".join(s.get("text", "") for s in ln.get("spans", []))
            if not line_chars.strip():
                continue
            x0 = min(x0, lx0)
            y0 = min(y0, ly0)
            x1 = max(x1, lx1)
            y1 = max(y1, ly1)
            line_boxes.append((float(lx0), float(ly0), float(lx1), float(ly1)))
            plain_lines.append(heal_pdf_text(line_chars).strip())
            for sp in ln.get("spans", []):
                if sp.get("text"):
                    all_spans.append(sp)

        if not all_spans or not plain_lines:
            return None

        # Preserve explicit line breaks for monospace code blocks or multi-line structured text
        mono_chars = 0
        all_chars = 0
        for sp in all_spans:
            n_ch = len(sp.get("text", "").strip())
            all_chars += n_ch
            sp_fam, _, _ = resolve_pdf_font_name(sp.get("font", ""), int(sp.get("flags", 0)))
            if (int(sp.get("flags", 0)) & 8) or sp_fam.lower() in {
                "consolas",
                "courier new",
                "lucida console",
                "cascadia code",
                "cascadia mono",
                "source code pro",
                "fira code",
                "dejavu sans mono",
            }:
                mono_chars += n_ch
        is_mono_block = all_chars > 0 and (mono_chars / all_chars) >= 0.60
        blk_w = max(1.0, float(x1 - x0))
        short_internal = (
            sum(1 for lb in line_boxes[:-1] if (lb[2] - x0) < blk_w * 0.72)
            if len(line_boxes) >= 2
            else 0
        )
        preserve_lines = is_mono_block or short_internal >= 1

        # Join wrapped lines into paragraph string (or keep newlines when line breaks are intentional)
        if preserve_lines:
            joined_plain = "\n".join(plain_lines)
        else:
            joined_plain = ""
            for part in plain_lines:
                if not joined_plain:
                    joined_plain = part
                elif joined_plain.endswith(("-", "–", "—")):
                    joined_plain += part
                else:
                    joined_plain += " " + part

        # Compute dominant font, size, weight, italic, and color weighted by char count
        font_weights: dict[str, int] = {}
        color_weights: dict[str, int] = {}
        size_weights: dict[float, int] = {}
        bold_chars = italic_chars = total_chars = 0

        for sp in all_spans:
            t = heal_pdf_text(sp.get("text", "")).strip()
            ln_len = len(t)
            if not ln_len:
                continue
            total_chars += ln_len
            flags = int(sp.get("flags", 0))
            fam, is_b, is_i = resolve_pdf_font_name(sp.get("font", ""), flags)
            if flags & 16:
                is_b = True
            if flags & 2:
                is_i = True
            if is_b:
                bold_chars += ln_len
            if is_i:
                italic_chars += ln_len
            font_weights[fam] = font_weights.get(fam, 0) + ln_len
            c_int = int(sp.get("color", 0))
            c_hex = f"#{c_int:06x}"
            color_weights[c_hex] = color_weights.get(c_hex, 0) + ln_len
            sz = round(float(sp.get("size", 12.0)), 1)
            size_weights[sz] = size_weights.get(sz, 0) + ln_len

        dom_font = max(font_weights, key=font_weights.get) if font_weights else "Calibri"
        dom_color = max(color_weights, key=color_weights.get) if color_weights else "#000000"
        dom_size = max(size_weights, key=size_weights.get) if size_weights else 12.0
        dom_bold = total_chars > 0 and (bold_chars / total_chars) >= 0.5
        dom_italic = total_chars > 0 and (italic_chars / total_chars) >= 0.5

        # Line spacing ratio
        steps = [
            lines[i]["bbox"][1] - lines[i - 1]["bbox"][1]
            for i in range(1, len(lines))
            if (lines[i]["bbox"][1] - lines[i - 1]["bbox"][1]) > 0
        ]
        if steps and dom_size > 0:
            med_step = sorted(steps)[len(steps) // 2]
            lh_ratio = max(1.05, min(1.85, med_step / dom_size))
        else:
            lh_ratio = 1.22

        # Detect horizontal block alignment relative to page width
        dom_align = "left"
        if page_width > 0 and line_boxes:
            all_mid_centered = all(
                abs(((lb[0] + lb[2]) / 2.0) - (page_width / 2.0)) <= 22.0
                and lb[0] > page_width * 0.14
                and (page_width - lb[2]) > page_width * 0.14
                for lb in line_boxes
            )
            if all_mid_centered:
                if len(line_boxes) == 1:
                    dom_align = "center"
                else:
                    x0_spread = max(lb[0] for lb in line_boxes) - min(lb[0] for lb in line_boxes)
                    x1_spread = max(lb[2] for lb in line_boxes) - min(lb[2] for lb in line_boxes)
                    if not (x0_spread < 2.0 and x1_spread > 12.0):
                        dom_align = "center"
            if dom_align == "left" and all(
                lb[0] > page_width * 0.50 and (page_width - lb[2]) < page_width * 0.14
                for lb in line_boxes
            ):
                if len(line_boxes) == 1 or (max(lb[2] for lb in line_boxes) - min(lb[2] for lb in line_boxes)) < 6.0:
                    dom_align = "right"

        # Detect dark background fill behind block so light-colored text remains visible
        bg_color_hex = ""
        if bg_fills:
            blk_rect = pymupdf.Rect(x0, y0, x1, y1)
            blk_area = max(1.0, blk_rect.get_area())
            area_by_hex: dict[str, float] = {}
            for f_rect, f_hex in bg_fills:
                inter = blk_rect & pymupdf.Rect(f_rect)
                if not inter.is_empty:
                    area_by_hex[f_hex] = area_by_hex.get(f_hex, 0.0) + inter.get_area()
            if area_by_hex:
                best_hex, best_area = max(area_by_hex.items(), key=lambda kv: kv[1])
                dom_light = self._hex_luminance(dom_color) > 0.78
                bg_dark = self._hex_luminance(best_hex) < 0.55
                if (bg_dark and best_area >= 0.30 * blk_area) or (
                    dom_light and bg_dark and best_area >= 0.12 * blk_area
                ):
                    bg_color_hex = best_hex

        # Build rich inline HTML preserving bold/italic/color/link runs; merge adjacent matching spans first
        html_runs: list[str] = []
        for ln in lines:
            merged_spans: list[tuple[bool, bool, str, str, list[str]]] = []
            for sp in ln.get("spans", []):
                sp_txt = sp.get("text", "")
                if not sp_txt:
                    continue
                flags = int(sp.get("flags", 0))
                _fam, is_b, is_i = resolve_pdf_font_name(sp.get("font", ""), flags)
                is_b = is_b or bool(flags & 16)
                is_i = is_i or bool(flags & 2)
                c_hex = f"#{int(sp.get('color', 0)):06x}".lower()
                sp_uri = ""
                if page_links:
                    sb = sp.get("bbox")
                    if sb:
                        cx = (float(sb[0]) + float(sb[2])) / 2.0
                        cy = (float(sb[1]) + float(sb[3])) / 2.0
                        for lr, luri in page_links:
                            if lr[0] <= cx <= lr[2] and lr[1] <= cy <= lr[3]:
                                sp_uri = luri
                                break
                if merged_spans and merged_spans[-1][:4] == (is_b, is_i, c_hex, sp_uri):
                    merged_spans[-1][4].append(sp_txt)
                else:
                    merged_spans.append((is_b, is_i, c_hex, sp_uri, [sp_txt]))

            line_html = []
            for is_b, is_i, c_hex, sp_uri, parts in merged_spans:
                raw_txt = heal_pdf_text("".join(parts))
                if not raw_txt:
                    continue
                frag = html_lib.escape(raw_txt)
                if preserve_lines and "  " in raw_txt:
                    frag = re.sub(r" {2,}", lambda m: "&nbsp;" * (len(m.group(0)) - 1) + " ", frag)
                if is_b != dom_bold:
                    frag = f"<b>{frag}</b>" if is_b else f'<span style="font-weight:normal;">{frag}</span>'
                if is_i != dom_italic:
                    frag = f"<i>{frag}</i>" if is_i else f'<span style="font-style:normal;">{frag}</span>'
                if sp_uri:
                    frag = f'<a href="{html_lib.escape(sp_uri)}" style="color:{c_hex};">{frag}</a>'
                elif c_hex != dom_color.lower():
                    frag = f'<span style="color:{c_hex};">{frag}</span>'
                line_html.append(frag)
            joined_line = "".join(line_html).strip()
            if joined_line:
                if html_runs:
                    if preserve_lines:
                        html_runs.append("<br/>")
                    elif not html_runs[-1].endswith("-"):
                        html_runs.append(" ")
                html_runs.append(joined_line)

        inner_html = "".join(html_runs)
        if dom_bold:
            inner_html = f"<b>{inner_html}</b>"
        if dom_italic:
            inner_html = f"<i>{inner_html}</i>"
        p_styles: list[str] = []
        if dom_align != "left":
            p_styles.append(f"text-align:{dom_align};")
        if bg_color_hex:
            p_styles.append(f"background-color:{bg_color_hex};")
        p_attr = f' style="{"".join(p_styles)}"' if p_styles else ""
        div_extra = f"background-color:{bg_color_hex};" if bg_color_hex else ""
        rich_html = (
            f"<div style=\"font-family:'{html_lib.escape(dom_font)}',sans-serif;"
            f'font-size:{dom_size:.1f}pt;color:{dom_color};line-height:{lh_ratio:.2f};{div_extra}">'
            f"<p{p_attr}>{inner_html}</p></div>"
        )

        return TextBlock(
            block_id=block_id,
            page_idx=page_idx,
            rect=(float(x0), float(y0), float(x1), float(y1)),
            plain_text=joined_plain,
            html=rich_html,
            font_family=dom_font,
            font_size=dom_size,
            is_bold=dom_bold,
            is_italic=dom_italic,
            color_hex=dom_color,
            line_height_ratio=lh_ratio,
            align=dom_align,
            base_page_idx=page_idx,
            base_block_id=block_id,
            base_rect=(float(x0), float(y0), float(x1), float(y1)),
        )

    def _block_to_clean_html(self, blk: TextBlock) -> str:
        return blk.html

    def find_block_at(self, page_idx: int, pt_x: float, pt_y: float) -> TextBlock | None:
        """Locate the text block containing or closest to (pt_x, pt_y) in PDF points."""
        blocks = self.extract_text_blocks(page_idx)
        best: TextBlock | None = None
        best_key: tuple[int, int, float, int] | None = None
        for idx, blk in enumerate(blocks):
            x0, y0, x1, y1 = blk.rect
            if (x0 - 6) <= pt_x <= (x1 + 6) and (y0 - 4) <= pt_y <= (y1 + 4):
                exact = 1 if (x0 <= pt_x <= x1 and y0 <= pt_y <= y1) else 0
                is_new = 1 if getattr(blk, "is_new_block", False) else 0
                area = max(1.0, (x1 - x0) * (y1 - y0))
                key = (exact, is_new, -area, idx)
                if best_key is None or key > best_key:
                    best = blk
                    best_key = key
        return best

    def set_in_place_edit(self, edit: TextEditOp) -> None:
        prev = self.in_place_edits.get(edit.page_idx, {}).get(edit.block_id)
        if not edit.is_new_block and ((prev is not None and prev.is_new_block) or edit.block_id.startswith("new_")):
            edit.is_new_block = True
        self.in_place_edits.setdefault(edit.page_idx, {})[edit.block_id] = edit
        self.invalidate_cache()

    def remove_in_place_edit(self, page_idx: int, block_id: str) -> TextEditOp | None:
        page_map = self.in_place_edits.get(page_idx)
        if not page_map or block_id not in page_map:
            return None
        removed = page_map.pop(block_id)
        if not page_map:
            self.in_place_edits.pop(page_idx, None)
        self.invalidate_cache()
        return removed

    def count_block_matches(
        self, query: str, case_sensitive: bool = False, whole_word: bool = False
    ) -> int:
        """Count editable occurrences of query across all PDF text blocks."""
        q = query or ""
        if not q.strip() or not self.base_pdf_bytes or self.needs_password:
            return 0
        pat = compile_text_pattern(q, case_sensitive=case_sensitive, whole_word=whole_word)
        total = 0
        for pno in range(self.page_count):
            for blk in self.extract_text_blocks(pno):
                txt = blk.full_edit_text if blk.full_edit_text is not None else blk.plain_text
                total += len(pat.findall((txt or "").replace("\xa0", " ")))
        return total

    def replace_text_in_blocks(
        self,
        query: str,
        replacement: str,
        case_sensitive: bool = False,
        whole_word: bool = False,
        replace_all: bool = True,
        start_page: int = 0,
        target_rect: tuple[float, float, float, float] | None = None,
        match_index: int = 0,
    ) -> tuple[list[tuple[TextEditOp, TextEditOp | None]], int]:
        """
        Replace vector text occurrences inside structural TextBlocks while preserving
        formatting and reflow. Returns ([(new_op, prev_op), ...], replacement_count).
        """
        q = query or ""
        if not q or not self.base_pdf_bytes or self.needs_password:
            return [], 0
        total_pages = self.page_count
        if total_pages <= 0:
            return [], 0

        pat = compile_text_pattern(q, case_sensitive=case_sensitive, whole_word=whole_word)
        start = max(0, min(start_page, total_pages - 1))
        page_order = list(range(start, total_pages)) + list(range(0, start))

        planned: list[tuple[TextEditOp, TextEditOp | None]] = []
        seen_keys: set[tuple[int, str]] = set()
        total_count = 0

        for pno in page_order:
            blocks = self.extract_text_blocks(pno)
            t_rect = pymupdf.Rect(target_rect) if (not replace_all and target_rect is not None and pno == start) else None
            if t_rect is not None:
                blocks = sorted(blocks, key=lambda b: (0 if pymupdf.Rect(b.rect).intersects(t_rect) else 1))
            for blk in blocks:
                target_page_idx = blk.base_page_idx if blk.base_page_idx >= 0 else pno
                target_block_id = blk.base_block_id or blk.block_id
                if (target_page_idx, target_block_id) in seen_keys:
                    continue
                src_html = blk.full_edit_html if blk.full_edit_html is not None else blk.html
                src_text = blk.full_edit_text if blk.full_edit_text is not None else blk.plain_text
                use_match_idx = (
                    match_index
                    if (t_rect is not None and pymupdf.Rect(blk.rect).intersects(t_rect))
                    else 0
                )
                new_html, n_hits = _replace_in_html_text(
                    src_html, pat, replacement, replace_all=replace_all, match_index=use_match_idx
                )
                if n_hits <= 0:
                    continue
                seen_keys.add((target_page_idx, target_block_id))
                new_plain = _html_to_plain_text(new_html)
                target_base_rect = blk.base_rect or blk.rect
                prev_op = self.in_place_edits.get(target_page_idx, {}).get(target_block_id)
                is_new = bool(
                    blk.is_new_block
                    or (prev_op is not None and prev_op.is_new_block)
                    or target_block_id.startswith("new_")
                )
                op = TextEditOp(
                    edit_id=uuid.uuid4().hex[:10],
                    page_idx=target_page_idx,
                    orig_rect=target_base_rect,
                    target_rect=target_base_rect,
                    original_text=prev_op.original_text if prev_op is not None else src_text,
                    original_html=prev_op.original_html if prev_op is not None else src_html,
                    new_text=new_plain,
                    new_html=new_html,
                    font_family=blk.font_family,
                    font_size=blk.font_size,
                    color_hex=blk.color_hex,
                    line_height_ratio=blk.line_height_ratio,
                    reflow_enabled=True,
                    is_new_block=is_new,
                    block_id=target_block_id,
                )
                planned.append((op, prev_op))
                total_count += n_hits
                if not replace_all:
                    break
            if not replace_all and planned:
                break

        if planned:
            for op, _prev in planned:
                self.in_place_edits.setdefault(op.page_idx, {})[op.block_id] = op
            self.invalidate_cache()
        return planned, total_count

    @staticmethod
    def _get_page_images_display_info(page: pymupdf.Page) -> list[dict]:
        """Return page.get_image_info(xrefs=True) with bbox converted to display coordinates."""
        infos = page.get_image_info(xrefs=True)
        rot = int(page.rotation or 0) % 360
        if not rot or not infos:
            return infos
        rot_m = page.rotation_matrix
        out: list[dict] = []
        for info in infos:
            copy_info = dict(info)
            ib = info.get("bbox")
            if ib and len(ib) >= 4:
                r = pymupdf.Rect(ib) * rot_m
                copy_info["bbox"] = (float(r.x0), float(r.y0), float(r.x1), float(r.y1))
            out.append(copy_info)
        return out

    @staticmethod
    def _render_text_edit_items_on_page(
        target_page: pymupdf.Page,
        page_h: float,
        p_idx: int,
        untouched_blocks: list[TextBlock],
        moved_image_payloads: list[tuple[pymupdf.Rect, bytes, pymupdf.Rect]],
        placed_items: list[_PlacedFlowItem],
    ) -> list[TextBlock]:
        """Render moved images and flowed HTML/image items onto target_page in display coords."""
        for _, img_bytes, new_rect in moved_image_payloads:
            if img_bytes:
                target_page.insert_image(new_rect, stream=img_bytes)

        preview_list: list[TextBlock] = list(untouched_blocks)
        for item in placed_items:
            if item.kind == "image" and item.image_bytes:
                target_page.insert_image(pymupdf.Rect(item.x0, item.y0, item.x1, item.y1), stream=item.image_bytes)
            elif item.kind == "html" and item.html.strip():
                w = max(40.0, item.x1 - item.x0)
                h = max(16.0, (item.y1 - item.y0) + 8.0)
                target = pymupdf.Rect(item.x0, item.y0, item.x0 + w, min(page_h - 8.0, item.y0 + h))
                item_css, item_arch = get_font_resources_for_html(item.html)
                target_page.insert_htmlbox(target, item.html, css=item_css, archive=item_arch)
                if item.base_block_id:
                    preview_list.append(
                        TextBlock(
                            block_id=item.base_block_id,
                            page_idx=p_idx,
                            rect=(item.x0, item.y0, item.x0 + w, min(page_h - 8.0, item.y1)),
                            plain_text=item.full_edit_text or item.plain_text,
                            html=item.full_edit_html or item.html,
                            font_family=item.font_family,
                            font_size=item.font_size,
                            is_bold=False,
                            is_italic=False,
                            color_hex=item.color_hex,
                            line_height_ratio=item.line_height_ratio,
                            align=_detect_html_align(item.full_edit_html or item.html, fallback=item.align),
                            base_page_idx=item.base_page_idx if item.base_page_idx >= 0 else p_idx,
                            base_block_id=item.base_block_id,
                            base_rect=item.base_rect or (item.x0, item.y0, item.x1, item.y1),
                            full_edit_html=item.full_edit_html,
                            full_edit_text=item.full_edit_text,
                            is_new_block=item.is_new_block,
                        )
                    )
        return preview_list

    def build_bytes_with_text_edits(self, src_bytes: bytes) -> bytes:
        """
        Apply all committed in-place text edits using true vector PDF redactions,
        rich HTML rendering (insert_htmlbox), downward column reflow, and clean
        multi-page overflow cascades.
        """
        doc = pymupdf.open(stream=src_bytes, filetype="pdf")
        pre_tounicode_xrefs = collect_tounicode_xrefs(doc)
        self._preview_flow_blocks.clear()
        self._modified_pages.clear()

        incoming_queue: list[_PlacedFlowItem] = []
        p_idx = 0

        while p_idx < len(doc) or incoming_queue:
            if p_idx >= len(doc):
                ref_rect = doc[-1].rect if len(doc) else pymupdf.Rect(0, 0, 595.28, 841.89)
                doc.new_page(width=ref_rect.width, height=ref_rect.height)

            page = doc[p_idx]
            rot = int(page.rotation or 0) % 360
            derot_m = page.derotation_matrix if rot else None
            page_w = float(page.rect.width)
            page_h = float(page.rect.height)
            safe_bottom = page_h - SAFE_BOTTOM_MARGIN

            page_edits = dict(self.in_place_edits.get(p_idx, {}))
            has_incoming = bool(incoming_queue)
            if not page_edits and not has_incoming:
                if p_idx < self.get_base_page_count():
                    self._preview_flow_blocks[p_idx] = self.extract_text_blocks(p_idx, use_base=True)
                p_idx += 1
                continue
            self._modified_pages.add(p_idx)

            # Extract original text blocks and images on this page BEFORE mutating it
            orig_blocks = self.extract_text_blocks(p_idx, use_base=True) if p_idx < self.get_base_page_count() else []
            orig_images = self._get_page_images_display_info(page)

            placed_items: list[_PlacedFlowItem] = []
            untouched_blocks: list[TextBlock] = []
            redact_text_rects: list[pymupdf.Rect] = []
            moved_image_payloads: list[tuple[pymupdf.Rect, bytes, pymupdf.Rect]] = []

            # Compute base incoming shift
            incoming_placed_height = 0.0
            cursor_y = SAFE_TOP_MARGIN
            next_incoming: list[_PlacedFlowItem] = []

            if has_incoming:
                for idx_in, item in enumerate(incoming_queue):
                    if item.kind == "image":
                        ih = item.y1 - item.y0
                        if cursor_y + ih <= safe_bottom:
                            placed_items.append(
                                _PlacedFlowItem(
                                    kind="image",
                                    x0=item.x0,
                                    y0=cursor_y,
                                    x1=item.x1,
                                    y1=cursor_y + ih,
                                    image_bytes=item.image_bytes,
                                )
                            )
                            cursor_y += ih + PARA_GAP
                        else:
                            next_incoming.extend(incoming_queue[idx_in:])
                            break
                    else:
                        w = max(40.0, item.x1 - item.x0)
                        h = measure_html_height(item.html, w)
                        if cursor_y + h <= safe_bottom:
                            placed_items.append(
                                _PlacedFlowItem(
                                    kind="html",
                                    x0=item.x0,
                                    y0=cursor_y,
                                    x1=item.x1,
                                    y1=cursor_y + h,
                                    html=item.html,
                                    plain_text=item.plain_text,
                                    font_family=item.font_family,
                                    font_size=item.font_size,
                                    color_hex=item.color_hex,
                                    line_height_ratio=item.line_height_ratio,
                                    align=item.align,
                                    base_page_idx=item.base_page_idx,
                                    base_block_id=item.base_block_id,
                                    base_rect=item.base_rect,
                                    full_edit_html=item.full_edit_html or item.html,
                                    full_edit_text=item.full_edit_text or item.plain_text,
                                    is_new_block=item.is_new_block,
                                )
                            )
                            cursor_y += h + PARA_GAP
                        else:
                            avail = safe_bottom - cursor_y
                            fit_h, over_h = split_html_to_fit(
                                item.html,
                                item.plain_text,
                                w,
                                avail,
                                item.font_family,
                                item.font_size,
                                item.color_hex,
                                item.line_height_ratio,
                            )
                            if fit_h:
                                fh = measure_html_height(fit_h, w)
                                placed_items.append(
                                    _PlacedFlowItem(
                                        kind="html",
                                        x0=item.x0,
                                        y0=cursor_y,
                                        x1=item.x1,
                                        y1=cursor_y + fh,
                                        html=fit_h,
                                        plain_text=item.plain_text,
                                        font_family=item.font_family,
                                        font_size=item.font_size,
                                        color_hex=item.color_hex,
                                        line_height_ratio=item.line_height_ratio,
                                        align=item.align,
                                        base_page_idx=item.base_page_idx,
                                        base_block_id=item.base_block_id,
                                        base_rect=item.base_rect,
                                        full_edit_html=item.full_edit_html or item.html,
                                        full_edit_text=item.full_edit_text or item.plain_text,
                                        is_new_block=item.is_new_block,
                                    )
                                )
                            if over_h:
                                next_incoming.append(
                                    _PlacedFlowItem(
                                        kind="html",
                                        x0=item.x0,
                                        y0=0.0,
                                        x1=item.x1,
                                        y1=0.0,
                                        html=over_h,
                                        plain_text=item.plain_text,
                                        font_family=item.font_family,
                                        font_size=item.font_size,
                                        color_hex=item.color_hex,
                                        line_height_ratio=item.line_height_ratio,
                                        align=item.align,
                                        base_page_idx=item.base_page_idx,
                                        base_block_id=item.base_block_id,
                                        base_rect=item.base_rect,
                                        full_edit_html=item.full_edit_html or item.html,
                                        full_edit_text=item.full_edit_text or item.plain_text,
                                        is_new_block=item.is_new_block,
                                    )
                                )
                            next_incoming.extend(incoming_queue[idx_in + 1 :])
                            break

                incoming_placed_height = cursor_y - SAFE_TOP_MARGIN

            # Determine how much existing page content must shift due to incoming items
            y_candidates = [b.rect[1] for b in orig_blocks] + [float(img["bbox"][1]) for img in orig_images]
            orig_min_y = min(y_candidates) if y_candidates else SAFE_TOP_MARGIN
            incoming_shift = max(0.0, (cursor_y + PARA_GAP) - orig_min_y) if (has_incoming and incoming_placed_height > 0) else 0.0

            # Measure edits and map each original block -> matched edit (if any)
            matched_edits: dict[str, TextEditOp] = {}
            new_blocks_ops: list[TextEditOp] = []
            for op in page_edits.values():
                if op.is_new_block:
                    new_blocks_ops.append(op)
                else:
                    matched_edits[op.block_id] = op

            def _expand_block_bounds(
                rect: tuple[float, float, float, float],
                align: str,
                html_str: str,
                font_size: float,
                block_id: str,
                orig_text: str = "",
            ) -> tuple[float, float]:
                tx0, ty0, tx1, ty1 = rect
                eff_align = _detect_html_align(html_str, fallback=align)
                if (tx1 - tx0) >= page_w * 0.65 or (eff_align == "left" and "\n" in (orig_text or "")):
                    return tx0, max(tx0 + 40.0, tx1)
                right_limit = page_w - 36.0
                left_limit = 36.0
                for ob in orig_blocks:
                    if ob.block_id == block_id:
                        continue
                    if ob.rect[3] >= ty0 - 2.0 and ob.rect[1] <= ty1 + 2.0:
                        if ob.rect[0] >= tx1 - 2.0:
                            right_limit = min(right_limit, ob.rect[0] - 8.0)
                        if ob.rect[2] <= tx0 + 2.0:
                            left_limit = max(left_limit, ob.rect[2] + 8.0)
                for img_info in orig_images:
                    ib = img_info["bbox"]
                    if float(ib[3]) >= ty0 - 2.0 and float(ib[1]) <= ty1 + 2.0:
                        if float(ib[0]) >= tx1 - 2.0:
                            right_limit = min(right_limit, float(ib[0]) - 8.0)
                        if float(ib[2]) <= tx0 + 2.0:
                            left_limit = max(left_limit, float(ib[2]) + 8.0)
                if eff_align == "center":
                    want_pad = max(28.0, float(font_size) * 1.8)
                    pad = min(want_pad, max(0.0, tx0 - left_limit), max(0.0, right_limit - tx1))
                    return tx0 - pad, max(tx0 - pad + 40.0, tx1 + pad)
                if eff_align == "right":
                    want_pad = max(24.0, float(font_size) * 1.5)
                    eff_x0 = max(left_limit, tx0 - want_pad) if left_limit < tx0 else tx0
                    return eff_x0, max(eff_x0 + 40.0, tx1)
                want_pad = max(24.0, float(font_size) * 1.2)
                eff_x1 = min(right_limit, tx1 + want_pad) if right_limit > tx1 else tx1
                return tx0, max(tx0 + 40.0, eff_x1)

            def _effective_edit_bounds(op: TextEditOp) -> tuple[float, float]:
                return _expand_block_bounds(
                    op.target_rect,
                    "left",
                    op.new_html,
                    op.font_size,
                    op.block_id,
                    op.original_text or "",
                )

            def _next_downstream_y0(op: TextEditOp) -> float | None:
                ex0, ex1, ey1 = op.orig_rect[0], op.orig_rect[2], op.orig_rect[3]
                wide = (ex1 - ex0) > (page_w * 0.5)
                candidates = (
                    [ob.rect for ob in orig_blocks if ob.block_id != op.block_id]
                    + [img_info["bbox"] for img_info in orig_images]
                    + [
                        nb.target_rect
                        for nb in new_blocks_ops
                        if nb.block_id != op.block_id and nb.new_text.strip()
                    ]
                )
                nearest: float | None = None
                for cr in candidates:
                    cx0, cy0, cx1 = float(cr[0]), float(cr[1]), float(cr[2])
                    if cy0 >= ey1 - 4.0 and (wide or not (cx1 < ex0 - 20.0 or cx0 > ex1 + 20.0)):
                        nearest = cy0 if nearest is None else min(nearest, cy0)
                return nearest

            # Build vertical shift map from edited blocks
            shift_events: list[tuple[float, float, float, float]] = []  # (orig_x0, orig_x1, orig_y1, delta_y)
            eff_bounds_by_id: dict[str, tuple[float, float]] = {}
            for op in matched_edits.values():
                eff_x0, eff_x1 = _effective_edit_bounds(op)
                eff_bounds_by_id[op.block_id] = (eff_x0, eff_x1)
                if not op.new_text.strip():
                    continue
                w = max(40.0, eff_x1 - eff_x0)
                orig_h = max(12.0, op.orig_rect[3] - op.orig_rect[1])
                new_h = measure_html_height(op.new_html, w)
                if not op.reflow_enabled:
                    continue
                next_y0 = _next_downstream_y0(op)
                if next_y0 is None:
                    continue
                orig_gap = max(0.0, next_y0 - op.orig_rect[3])
                keep_gap = min(PARA_GAP, max(2.0, orig_gap))
                # Subtract ~3pt trailing <p> margin from measure_html_height when checking collision
                visual_bottom = op.target_rect[1] + max(orig_h, new_h - 3.0)
                needed_delta = (visual_bottom + keep_gap) - next_y0
                if needed_delta > 0.5:
                    shift_events.append((op.orig_rect[0], op.orig_rect[2], op.orig_rect[3], needed_delta))

            def _cumulative_shift(x0: float, x1: float, y0: float) -> float:
                total = incoming_shift
                for ex0, ex1, ey1, dy in shift_events:
                    if y0 >= ey1 - 4.0:
                        # Same column or wide paragraph (>50% page width)
                        wide = (ex1 - ex0) > (page_w * 0.5)
                        horiz_overlap = not (x1 < ex0 - 20.0 or x0 > ex1 + 20.0)
                        if wide or horiz_overlap:
                            total += dy
                return total

            # Assemble page items in top-to-bottom visual order
            native_items: list[tuple[float, str, object]] = []
            for blk in orig_blocks:
                native_items.append((blk.rect[1], "block", blk))
            for img_info in orig_images:
                ib = img_info["bbox"]
                native_items.append((float(ib[1]), "image", img_info))
            for op in new_blocks_ops:
                native_items.append((op.target_rect[1], "new_op", op))
            native_items.sort(key=lambda item: item[0])

            def _place_or_split(flow_item: _PlacedFlowItem, w: float) -> None:
                nonlocal overflow_triggered
                if overflow_triggered or flow_item.y0 >= safe_bottom - 14.0:
                    overflow_triggered = True
                    next_incoming.append(flow_item)
                elif flow_item.y1 <= safe_bottom:
                    placed_items.append(flow_item)
                else:
                    avail = safe_bottom - flow_item.y0
                    fit_h, over_h = split_html_to_fit(
                        flow_item.html,
                        flow_item.plain_text,
                        w,
                        avail,
                        flow_item.font_family,
                        flow_item.font_size,
                        flow_item.color_hex,
                        flow_item.line_height_ratio,
                    )
                    if fit_h:
                        fh = measure_html_height(fit_h, w)
                        placed_items.append(
                            _PlacedFlowItem(
                                kind="html",
                                x0=flow_item.x0,
                                y0=flow_item.y0,
                                x1=flow_item.x1,
                                y1=flow_item.y0 + fh,
                                html=fit_h,
                                plain_text=flow_item.plain_text,
                                font_family=flow_item.font_family,
                                font_size=flow_item.font_size,
                                color_hex=flow_item.color_hex,
                                line_height_ratio=flow_item.line_height_ratio,
                                align=flow_item.align,
                                base_page_idx=flow_item.base_page_idx,
                                base_block_id=flow_item.base_block_id,
                                base_rect=flow_item.base_rect,
                                full_edit_html=flow_item.full_edit_html,
                                full_edit_text=flow_item.full_edit_text,
                                is_new_block=flow_item.is_new_block,
                            )
                        )
                    if over_h:
                        overflow_triggered = True
                        next_incoming.append(
                            _PlacedFlowItem(
                                kind="html",
                                x0=flow_item.x0,
                                y0=0.0,
                                x1=flow_item.x1,
                                y1=0.0,
                                html=over_h,
                                plain_text=flow_item.plain_text,
                                font_family=flow_item.font_family,
                                font_size=flow_item.font_size,
                                color_hex=flow_item.color_hex,
                                line_height_ratio=flow_item.line_height_ratio,
                                align=flow_item.align,
                                base_page_idx=flow_item.base_page_idx,
                                base_block_id=flow_item.base_block_id,
                                base_rect=flow_item.base_rect,
                                full_edit_html=flow_item.full_edit_html,
                                full_edit_text=flow_item.full_edit_text,
                                is_new_block=flow_item.is_new_block,
                            )
                        )

            overflow_triggered = bool(next_incoming)
            consumed_edit_ids: set[str] = set()
            for _, kind, payload in native_items:
                if kind == "block":
                    blk: TextBlock = payload
                    op = matched_edits.get(blk.block_id)
                    if op is None:
                        # Match by proximity if base block IDs differ
                        for cand_op in matched_edits.values():
                            if (
                                abs(cand_op.orig_rect[0] - blk.rect[0]) < 8
                                and abs(cand_op.orig_rect[1] - blk.rect[1]) < 8
                            ):
                                op = cand_op
                                break
                    if op is not None:
                        consumed_edit_ids.add(op.block_id)

                    shift = _cumulative_shift(blk.rect[0], blk.rect[2], blk.rect[1])
                    is_edited = op is not None
                    if not is_edited and shift <= 0.5 and not overflow_triggered:
                        untouched_blocks.append(blk)
                        continue  # Leave untouched block completely native on page!

                    # Either edited or shifted -> redact original position
                    redact_text_rects.append(pymupdf.Rect(blk.rect))
                    if op is not None and not op.new_text.strip():
                        continue
                    if op is not None:
                        tx0, tx1 = eff_bounds_by_id.get(op.block_id, (op.target_rect[0], op.target_rect[2]))
                    else:
                        tx0, tx1 = _expand_block_bounds(
                            blk.rect,
                            blk.align,
                            blk.html,
                            blk.font_size,
                            blk.block_id,
                            blk.plain_text,
                        )
                    ty0 = (op.target_rect[1] if op else blk.rect[1]) + shift
                    w = max(40.0, tx1 - tx0)
                    h_html = op.new_html if op else blk.html
                    h_plain = op.new_text if op else blk.plain_text
                    h_font = op.font_family if op else blk.font_family
                    h_size = op.font_size if op else blk.font_size
                    h_color = op.color_hex if op else blk.color_hex
                    h_ratio = op.line_height_ratio if op else blk.line_height_ratio
                    h_align = _detect_html_align(h_html, fallback="left" if op is not None else blk.align)

                    flow_item = _PlacedFlowItem(
                        kind="html",
                        x0=tx0,
                        y0=ty0,
                        x1=tx1,
                        y1=ty0 + measure_html_height(h_html, w),
                        html=h_html,
                        plain_text=h_plain,
                        font_family=h_font,
                        font_size=h_size,
                        color_hex=h_color,
                        line_height_ratio=h_ratio,
                        align=h_align,
                        base_page_idx=p_idx,
                        base_block_id=blk.block_id,
                        base_rect=blk.rect,
                        full_edit_html=h_html,
                        full_edit_text=h_plain,
                    )
                    _place_or_split(flow_item, w)

                elif kind == "image":
                    img_info = payload
                    ib = img_info["bbox"]
                    ix0, iy0, ix1, iy1 = float(ib[0]), float(ib[1]), float(ib[2]), float(ib[3])
                    shift = _cumulative_shift(ix0, ix1, iy0)
                    if shift <= 0.5 and not overflow_triggered:
                        continue
                    img_bytes = _extract_image_png_bytes(doc, page, img_info)
                    if not img_bytes:
                        continue
                    old_rect = pymupdf.Rect(ix0, iy0, ix1, iy1)
                    ih = iy1 - iy0
                    new_y0 = iy0 + shift
                    if overflow_triggered or (new_y0 + ih) > safe_bottom:
                        overflow_triggered = True
                        moved_image_payloads.append((old_rect, b"", old_rect))  # mark for removal only
                        next_incoming.append(
                            _PlacedFlowItem(
                                kind="image",
                                x0=ix0,
                                y0=0.0,
                                x1=ix1,
                                y1=ih,
                                image_bytes=img_bytes,
                            )
                        )
                    else:
                        new_rect = pymupdf.Rect(ix0, new_y0, ix1, new_y0 + ih)
                        moved_image_payloads.append((old_rect, img_bytes, new_rect))

                elif kind == "new_op":
                    op: TextEditOp = payload
                    if not op.new_text.strip():
                        continue
                    shift = _cumulative_shift(op.target_rect[0], op.target_rect[2], op.target_rect[1])
                    w = max(40.0, op.target_rect[2] - op.target_rect[0])
                    h = measure_html_height(op.new_html, w)
                    ty0 = op.target_rect[1] + shift
                    flow_item = _PlacedFlowItem(
                        kind="html",
                        x0=op.target_rect[0],
                        y0=ty0,
                        x1=op.target_rect[2],
                        y1=ty0 + h,
                        html=op.new_html,
                        plain_text=op.new_text,
                        font_family=op.font_family,
                        font_size=op.font_size,
                        color_hex=op.color_hex,
                        line_height_ratio=op.line_height_ratio,
                        align=_detect_html_align(op.new_html),
                        base_page_idx=op.page_idx,
                        base_block_id=op.block_id,
                        base_rect=op.orig_rect,
                        full_edit_html=op.new_html,
                        full_edit_text=op.new_text,
                        is_new_block=True,
                    )
                    _place_or_split(flow_item, w)

            # Render any unmatched edits (and redact any edited blocks that didn't match an extracted dict block directly)
            for op in matched_edits.values():
                r = pymupdf.Rect(op.orig_rect)
                if not any(abs(r.y0 - rr.y0) < 2 and abs(r.x0 - rr.x0) < 2 for rr in redact_text_rects):
                    redact_text_rects.append(r)
                if op.block_id not in consumed_edit_ids and op.new_text.strip():
                    w = max(40.0, op.target_rect[2] - op.target_rect[0])
                    h = measure_html_height(op.new_html, w)
                    shift = _cumulative_shift(op.target_rect[0], op.target_rect[2], op.target_rect[1])
                    ty0 = op.target_rect[1] + shift
                    _place_or_split(
                        _PlacedFlowItem(
                            kind="html",
                            x0=op.target_rect[0],
                            y0=ty0,
                            x1=op.target_rect[2],
                            y1=ty0 + h,
                            html=op.new_html,
                            plain_text=op.new_text,
                            font_family=op.font_family,
                            font_size=op.font_size,
                            color_hex=op.color_hex,
                            line_height_ratio=op.line_height_ratio,
                            align=_detect_html_align(op.new_html),
                            base_page_idx=op.page_idx,
                            base_block_id=op.block_id,
                            base_rect=op.orig_rect,
                            full_edit_html=op.new_html,
                            full_edit_text=op.new_text,
                            is_new_block=op.is_new_block,
                        ),
                        w,
                    )

            # 1. Remove moved images from old positions first
            if moved_image_payloads:
                for old_rect, _, _ in moved_image_payloads:
                    rr = old_rect * derot_m if derot_m is not None else old_rect
                    page.add_redact_annot(rr)
                page.apply_redactions(
                    images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                    graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                )

            # 2. Redact replaced/shifted text glyphs (keeping graphics/images intact!)
            if redact_text_rects:
                for rr in redact_text_rects:
                    raw_rr = rr * derot_m if derot_m is not None else rr
                    page.add_redact_annot(raw_rr)
                page.apply_redactions(
                    images=pymupdf.PDF_REDACT_IMAGE_NONE,
                    graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                )

            # 3-4. Draw shifted images and rich HTML items in display coords (composited when rotated)
            has_draw_items = any(bool(img_b) for _, img_b, _ in moved_image_payloads) or any(
                (it.kind == "image" and bool(it.image_bytes)) or (it.kind == "html" and bool(it.html.strip()))
                for it in placed_items
            )
            if rot and has_draw_items:
                disp = page.rect
                td = pymupdf.open()
                try:
                    tp = td.new_page(width=disp.width, height=disp.height)
                    preview_list = self._render_text_edit_items_on_page(
                        tp, page_h, p_idx, untouched_blocks, moved_image_payloads, placed_items
                    )
                    page.show_pdf_page(disp * derot_m, td, 0, rotate=rot)
                finally:
                    td.close()
            else:
                preview_list = self._render_text_edit_items_on_page(
                    page, page_h, p_idx, untouched_blocks, moved_image_payloads, placed_items
                )
            self._preview_flow_blocks[p_idx] = preview_list

            incoming_queue = next_incoming
            p_idx += 1

        try:
            doc.subset_fonts()
        except Exception:
            pass
        edited_source_text = "\n".join(
            f"{op.new_text}\n{html_lib.unescape(re.sub(r'<[^>]+>', ' ', op.new_html))}"
            for ops in self.in_place_edits.values()
            for op in ops.values()
        )
        repair_pdf_tounicode_cmaps(doc, source_text=edited_source_text, skip_xrefs=pre_tounicode_xrefs)
        out = doc.tobytes(deflate=True, garbage=3)
        doc.close()
        return out

    def get_base_page_count(self) -> int:
        doc = pymupdf.open(stream=self.base_pdf_bytes, filetype="pdf")
        try:
            return len(doc)
        finally:
            doc.close()

    @staticmethod
    def _apply_redactions_to_page(page: pymupdf.Page, redacts: list[RedactionBox]) -> None:
        """Apply RedactionBox rectangles in display coords onto a PyMuPDF page."""
        if not redacts:
            return
        rot = int(page.rotation or 0) % 360
        derot_m = page.derotation_matrix if rot else None
        for rb in redacts:
            rr = pymupdf.Rect(rb.rect) * derot_m if derot_m is not None else pymupdf.Rect(rb.rect)
            page.add_redact_annot(rr, fill=(0, 0, 0))
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
        )

    def _render_page_overlays_on_page(self, target_page: pymupdf.Page, page_idx: int) -> None:
        """Render display-coordinate whiteouts, markups, ink, shapes, text boxes, and stamps."""
        # Whiteout rectangles
        for wb in self.whiteouts.get(page_idx, []):
            target_page.draw_rect(pymupdf.Rect(wb.rect), color=(1, 1, 1), fill=(1, 1, 1))

        # Text markups (highlight, underline, strikethrough)
        for mk in self.markups.get(page_idx, []):
            col = _hex_to_rgb01(mk.color_hex)
            for r in mk.rects:
                rect = pymupdf.Rect(r)
                if mk.markup_type == "highlight":
                    target_page.draw_rect(rect, color=None, fill=col, fill_opacity=mk.opacity)
                elif mk.markup_type == "underline":
                    y = rect.y1 - 1.5
                    target_page.draw_line((rect.x0, y), (rect.x1, y), color=col, width=1.6)
                elif mk.markup_type == "strikethrough":
                    y = (rect.y0 + rect.y1) / 2.0
                    target_page.draw_line((rect.x0, y), (rect.x1, y), color=col, width=1.6)

        # Ink & highlighter strokes
        for st in self.ink_strokes.get(page_idx, []):
            if len(st.points) < 2:
                continue
            col = _hex_to_rgb01(st.color_hex)
            pts = [pymupdf.Point(px, py) for px, py in st.points]
            shape = target_page.new_shape()
            shape.draw_polyline(pts)
            shape.finish(
                color=col,
                width=st.stroke_width,
                stroke_opacity=st.opacity,
                lineCap=1,
                lineJoin=1,
            )
            shape.commit()

        # Geometric shapes
        for sh in self.shapes.get(page_idx, []):
            col = _hex_to_rgb01(sh.color_hex)
            r = pymupdf.Rect(sh.rect)
            shape = target_page.new_shape()
            if sh.shape_type == "rect":
                shape.draw_rect(r)
            elif sh.shape_type == "ellipse":
                shape.draw_oval(r)
            elif sh.shape_type in ("line", "arrow"):
                p0 = pymupdf.Point(sh.rect[0], sh.rect[1])
                p1 = pymupdf.Point(sh.rect[2], sh.rect[3])
                shape.draw_line(p0, p1)
                if sh.shape_type == "arrow":
                    ang = math.atan2(p1.y - p0.y, p1.x - p0.x)
                    head_len = max(8.0, sh.stroke_width * 3.2)
                    for sign in (-1, 1):
                        hx = p1.x - head_len * math.cos(ang + sign * 0.45)
                        hy = p1.y - head_len * math.sin(ang + sign * 0.45)
                        shape.draw_line(p1, pymupdf.Point(hx, hy))
            shape.finish(color=col, width=sh.stroke_width, stroke_opacity=sh.opacity)
            shape.commit()

        # Floating typewriter rich text boxes
        for tb in self.text_boxes.get(page_idx, []):
            r = pymupdf.Rect(tb.rect)
            html_str = qt_html_to_clean_html(
                tb.html,
                default_font=tb.font_family,
                default_size_pt=tb.font_size,
                default_color=tb.color_hex,
            )
            tb_css, tb_arch = get_font_resources_for_html(html_str)
            target_page.insert_htmlbox(r, html_str, css=tb_css, archive=tb_arch)

        # Stamps, signatures, and inserted images
        for stp in self.stamps.get(page_idx, []):
            r = pymupdf.Rect(stp.rect)
            if stp.kind == "image" and stp.image_bytes:
                rot_deg = float(getattr(stp, "rotation", 0.0) or 0.0)
                opac = max(0.05, min(1.0, float(getattr(stp, "opacity", 1.0))))
                rem90 = abs(rot_deg % 90.0)
                if (rem90 <= 1e-3 or abs(rem90 - 90.0) <= 1e-3) and opac >= 0.999:
                    # Qt rotates clockwise whereas MuPDF insert_image(rotate=...) rotates counter-clockwise
                    mupdf_rot = (-int(round(rot_deg / 90.0) * 90)) % 360
                    target_r = r
                    if mupdf_rot in (90, 270):
                        cx, cy = (r.x0 + r.x1) / 2.0, (r.y0 + r.y1) / 2.0
                        target_r = pymupdf.Rect(
                            cx - r.height / 2.0,
                            cy - r.width / 2.0,
                            cx + r.height / 2.0,
                            cy + r.width / 2.0,
                        )
                    target_page.insert_image(target_r, stream=stp.image_bytes, rotate=mupdf_rot, keep_proportion=False)
                else:
                    img_stream, target_r = _transform_image_overlay(stp.image_bytes, r, rot_deg, opac)
                    target_page.insert_image(target_r, stream=img_stream, keep_proportion=False)
            elif stp.kind in ("stamp", "watermark") and stp.text:
                col = _hex_to_rgb01(stp.color_hex)
                cx = (r.x0 + r.x1) / 2.0
                cy = (r.y0 + r.y1) / 2.0
                theta = math.radians(stp.rotation)
                cos_t, sin_t = math.cos(theta), math.sin(theta)
                if stp.kind == "stamp":
                    hw, hh = max(4.0, r.width / 2.0), max(4.0, r.height / 2.0)
                    corners = [
                        pymupdf.Point(cx + lx * cos_t - ly * sin_t, cy + lx * sin_t + ly * cos_t)
                        for lx, ly in [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
                    ]
                    shape = target_page.new_shape()
                    shape.draw_polyline(corners)
                    shape.finish(color=col, width=2.5, stroke_opacity=stp.opacity, closePath=True)
                    shape.commit()
                tw = pymupdf.TextWriter(target_page.rect)
                font = resolve_mupdf_font(getattr(stp, "font_family", "Arial"), bold=True)
                fsize = max(6.0, float(stp.font_size))
                text_w = font.text_length(stp.text, fontsize=fsize)
                max_w = max(12.0, r.width - (10.0 if stp.kind == "stamp" else 4.0))
                while text_w > max_w and fsize > 6.0:
                    fsize = max(6.0, fsize - 1.0)
                    text_w = font.text_length(stp.text, fontsize=fsize)
                lx = -(text_w / 2.0)
                ly = fsize * 0.35
                origin = pymupdf.Point(
                    cx + lx * cos_t - ly * sin_t,
                    cy + lx * sin_t + ly * cos_t,
                )
                mat = pymupdf.Matrix(cos_t, -sin_t, sin_t, cos_t, 0, 0)
                tw.append(origin, stp.text, font=font, fontsize=fsize)
                tw.write_text(target_page, color=col, opacity=stp.opacity, morph=(origin, mat))

    def build_final_pdf_bytes(self, *, incremental: bool = False) -> bytes:
        """
        Bake ALL edits (in-place text edits/reflow, ink, shapes, markups, sticky notes,
        text boxes, stamps, signatures, whiteouts, true redactions, bookmarks)
        into a crisp, selectable vector PDF ready to save to disk.
        """
        out_bytes, _used_inc = self._build_final_pdf_bytes_internal(incremental=incremental)
        return out_bytes

    def build_incremental_pdf_bytes(self) -> tuple[bytes, bool]:
        """Save changes incrementally (appending bytes) when safe; returns (bytes, used_incremental)."""
        return self._build_final_pdf_bytes_internal(incremental=True)

    def _build_final_pdf_bytes_internal(self, *, incremental: bool = False) -> tuple[bytes, bool]:
        has_text_edits = any(v for v in self.in_place_edits.values())
        has_redactions = any(v for v in self.redactions.values())
        working_bytes = (
            self.build_bytes_with_text_edits(self.base_pdf_bytes)
            if has_text_edits
            else self.base_pdf_bytes
        )
        try_inc = incremental and not has_text_edits and not has_redactions
        tmp_inc_path: str | None = None
        if try_inc:
            fd, tmp_inc_path = tempfile.mkstemp(suffix=".pdf")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(working_bytes)
                doc = pymupdf.open(tmp_inc_path)
            except Exception:
                try:
                    if tmp_inc_path and os.path.exists(tmp_inc_path):
                        os.remove(tmp_inc_path)
                except OSError:
                    pass
                tmp_inc_path = None
                doc = pymupdf.open(stream=working_bytes, filetype="pdf")
        else:
            doc = pymupdf.open(stream=working_bytes, filetype="pdf")
        try:
            pre_tounicode_xrefs = collect_tounicode_xrefs(doc)
            if self.form_values:
                self._apply_form_values_to_doc(doc)

            for page_idx in range(len(doc)):
                page = doc[page_idx]
                rot = int(page.rotation or 0) % 360
                derot_m = page.derotation_matrix if rot else None

                # 1. Permanent true redactions (remove underlying text & images in box)
                self._apply_redactions_to_page(page, self.redactions.get(page_idx, []))

                # 2-7. Vector/rich overlays drawn in display coords (composited when rotated)
                has_overlays = any(
                    bool(bucket.get(page_idx))
                    for bucket in (
                        self.whiteouts,
                        self.markups,
                        self.ink_strokes,
                        self.shapes,
                        self.text_boxes,
                        self.stamps,
                    )
                )
                if has_overlays:
                    if rot:
                        disp = page.rect
                        td = pymupdf.open()
                        try:
                            tp = td.new_page(width=disp.width, height=disp.height)
                            self._render_page_overlays_on_page(tp, page_idx)
                            page.show_pdf_page(disp * derot_m, td, 0, rotate=rot)
                        finally:
                            td.close()
                    else:
                        self._render_page_overlays_on_page(page, page_idx)

                # 8. Sticky notes (native PDF Text annotations)
                for note in self.sticky_notes.get(page_idx, []):
                    note_pt = (
                        pymupdf.Point(note.x, note.y) * derot_m
                        if derot_m is not None
                        else pymupdf.Point(note.x, note.y)
                    )
                    annot = page.add_text_annot(note_pt, note.text, icon="Comment")
                    if rot:
                        cur_disp = annot.rect * page.rotation_matrix
                        dx_d = note.x - float(cur_disp.x0)
                        dy_d = note.y - float(cur_disp.y0)
                        if abs(dx_d) > 1.0 or abs(dy_d) > 1.0:
                            page.delete_annot(annot)
                            corr_pt = pymupdf.Point(note.x + dx_d, note.y + dy_d) * derot_m
                            annot = page.add_text_annot(corr_pt, note.text, icon="Comment")
                    annot.set_info(title=note.author, content=note.text)
                    if note.color_hex:
                        annot.set_colors(stroke=_hex_to_rgb01(note.color_hex))
                    if getattr(note, "locked", False):
                        annot.set_flags(annot.flags | pymupdf.PDF_ANNOT_IS_LOCKED)
                    annot.update()
                    note_status = str(getattr(note, "status", "None") or "None")
                    note_replies = list(getattr(note, "replies", None) or [])
                    if note_status != "None" or note_replies:
                        import json as _json

                        meta_payload = _json.dumps(
                            {"status": note_status, "replies": note_replies},
                            ensure_ascii=True,
                        )
                        escaped = meta_payload.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
                        doc.xref_set_key(annot.xref, "PersonalPDFNoteMeta", f"({escaped})")
                ensure_annotation_appearance_streams(doc)

            if self.bates_config:
                apply_bates_to_doc(doc, **self.bates_config)

            # Append custom bookmarks to TOC safely (ensuring monotonic valid TOC levels)
            if self.custom_bookmarks:
                raw_toc = doc.get_toc(simple=True) or []
                for title, p_idx in self.custom_bookmarks:
                    if 0 <= p_idx < len(doc):
                        raw_toc.append([1, title, p_idx + 1])
                norm_toc: list[list] = []
                prev_lvl = 0
                for entry in raw_toc:
                    if not isinstance(entry, (list, tuple)) or len(entry) < 3:
                        continue
                    lvl = max(1, int(entry[0]))
                    lvl = 1 if not norm_toc else min(lvl, prev_lvl + 1)
                    norm_toc.append([lvl, str(entry[1]), max(1, min(len(doc), int(entry[2])))])
                    prev_lvl = lvl
                if norm_toc:
                    doc.set_toc(norm_toc)

            if tmp_inc_path is not None:
                try:
                    if doc.can_save_incrementally():
                        doc.saveIncr()
                        doc.close()
                        with open(tmp_inc_path, "rb") as f:
                            inc_bytes = f.read()
                        return inc_bytes, True
                except Exception:
                    pass

            try:
                doc.subset_fonts()
            except Exception:
                pass
            overlay_source_text = "\n".join(
                [
                    html_lib.unescape(re.sub(r"<[^>]+>", " ", f"{getattr(tb, 'plain_text', '')} {getattr(tb, 'html', '')}"))
                    for tbs in self.text_boxes.values()
                    for tb in tbs
                ]
                + [getattr(st, "text", "") for stps in self.stamps.values() for st in stps]
            )
            repair_pdf_tounicode_cmaps(doc, source_text=overlay_source_text, skip_xrefs=pre_tounicode_xrefs)
            return doc.tobytes(deflate=True, garbage=3), False
        finally:
            try:
                doc.close()
            except Exception:
                pass
            if tmp_inc_path is not None:
                try:
                    if os.path.exists(tmp_inc_path):
                        os.remove(tmp_inc_path)
                except OSError:
                    pass

    def apply_pending_redactions(self) -> int:
        """
        Permanently burn all pending RedactionBox areas into base_pdf_bytes while preserving
        unrelated annotations and restoring cleanly on snapshot Undo. Returns count applied.
        """
        total = sum(len(v) for v in self.redactions.values())
        if total <= 0 or not self.base_pdf_bytes:
            return 0

        needs_text_bake = False
        if any(v for v in self.in_place_edits.values()):
            self._get_preview_doc()
            for pno, rbs in self.redactions.items():
                if not rbs:
                    continue
                if pno in self._modified_pages:
                    needs_text_bake = True
                    break
                edits = self.in_place_edits.get(pno, {})
                if any(
                    pymupdf.Rect(op.target_rect or op.orig_rect).intersects(pymupdf.Rect(rb.rect))
                    for rb in rbs
                    for op in edits.values()
                ):
                    needs_text_bake = True
                    break

        src_bytes = self.base_pdf_bytes
        if needs_text_bake:
            src_bytes = self.build_bytes_with_text_edits(self.base_pdf_bytes)
            self.in_place_edits.clear()

        doc = pymupdf.open(stream=src_bytes, filetype="pdf")
        try:
            for page_idx, redacts in self.redactions.items():
                if not redacts or not (0 <= page_idx < len(doc)):
                    continue
                self._apply_redactions_to_page(doc[page_idx], redacts)

            out = doc.tobytes(deflate=True, garbage=3)
        finally:
            doc.close()
        self.base_pdf_bytes = out
        self.redactions.clear()
        self._base_revision += 1
        self.invalidate_cache()
        return total


def _transform_image_overlay(
    raw_bytes: bytes, rect: pymupdf.Rect, rot_deg: float, opacity: float
) -> tuple[bytes, pymupdf.Rect]:
    """Render arbitrary CW rotation and opacity for an image/signature overlay."""
    from PIL import Image

    im = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
    scale = min(4.0, max(2.0, 900.0 / max(rect.width, rect.height, 1.0)))
    tw = max(4, int(round(rect.width * scale)))
    th = max(4, int(round(rect.height * scale)))
    im = im.resize((tw, th), Image.Resampling.LANCZOS)
    if opacity < 0.999:
        r_ch, g_ch, b_ch, a_ch = im.split()
        a_ch = a_ch.point(lambda p: int(round(p * opacity)))
        im = Image.merge("RGBA", (r_ch, g_ch, b_ch, a_ch))
    if abs(rot_deg) > 1e-3:
        im = im.rotate(-rot_deg, resample=Image.Resampling.BICUBIC, expand=True)
    w_exp = im.width / scale
    h_exp = im.height / scale
    cx = (rect.x0 + rect.x1) / 2.0
    cy = (rect.y0 + rect.y1) / 2.0
    target_r = pymupdf.Rect(cx - w_exp / 2.0, cy - h_exp / 2.0, cx + w_exp / 2.0, cy + h_exp / 2.0)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue(), target_r


@dataclass
class WordFlowDocument:
    """Structured Word-Flow payload retaining block anchors, images, and reading order."""

    initial_html: str
    blocks: list[TextBlock]
    image_resources: dict[str, bytes]
    image_order: list[str]
    landmark_order: list[tuple[str, object]] | None = None


def _extract_image_png_bytes(doc: pymupdf.Document, page: pymupdf.Page, info: dict) -> bytes | None:
    """Convert an embedded PDF image placement into valid PNG bytes, flattening CMYK and applying SMask."""
    xref = int(info.get("xref") or 0)
    if xref > 0:
        try:
            pix = pymupdf.Pixmap(doc, xref)
            smask_xref = int(info.get("smask") or 0)
            if not smask_xref:
                kind, sval = doc.xref_get_key(xref, "SMask")
                if kind == "xref" and sval:
                    try:
                        smask_xref = int(sval.split()[0])
                    except (ValueError, IndexError):
                        pass
            if pix.colorspace is not None and pix.colorspace.n > 3:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            if smask_xref > 0:
                try:
                    mask = pymupdf.Pixmap(doc, smask_xref)
                    if mask.width == pix.width and mask.height == pix.height:
                        pix = pymupdf.Pixmap(pix, mask)
                except Exception:
                    pass
            raw_png = pix.tobytes("png")
            rot = int(page.rotation or 0) % 360
            if rot:
                from PIL import Image

                with Image.open(io.BytesIO(raw_png)) as im:
                    rotated = im.rotate(-rot, expand=True)
                    out_buf = io.BytesIO()
                    rotated.save(out_buf, format="PNG")
                    return out_buf.getvalue()
            return raw_png
        except Exception:
            pass
    bbox = info.get("bbox")
    if bbox:
        try:
            clip = pymupdf.Rect(bbox) & page.rect
            if not clip.is_empty and clip.width >= 4.0 and clip.height >= 4.0:
                return page.get_pixmap(clip=clip, dpi=150).tobytes("png")
        except Exception:
            pass
    return None


def build_word_flow_document(engine: PDFDocumentEngine) -> WordFlowDocument:
    """
    Extract continuous reading-order Word-Flow HTML across all pages while preserving
    block anchors, embedded diagrams/images, dark code boxes, line breaks, and links.
    """
    doc = engine._get_preview_doc()
    all_blocks: list[TextBlock] = []
    seen_block_keys: set[tuple[int, str]] = set()
    image_resources: dict[str, bytes] = {}
    image_order: list[str] = []
    landmark_order: list[tuple[str, object]] = []
    html_fragments: list[str] = []

    for p_idx in range(engine.page_count):
        if p_idx >= len(doc):
            break
        page = doc[p_idx]
        page_w = float(page.rect.width)
        page_h = float(page.rect.height)
        max_img_w = max(120.0, page_w - 88.0)
        max_img_h = max(140.0, page_h - 108.0)

        page_items: list[tuple[float, float, int, tuple[str, object], str]] = []

        # Collect embedded raster images cleanly in reading order
        seen_boxes: list[tuple[float, float, float, float]] = []
        img_counter = 0
        for info in PDFDocumentEngine._get_page_images_display_info(page):
            bbox = info.get("bbox")
            if not bbox or len(bbox) < 4:
                continue
            bx0, by0, bx1, by1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
            rw = bx1 - bx0
            rh = by1 - by0
            if rw < 8.0 or rh < 8.0:
                continue
            if any(
                abs(bx0 - sx0) < 2.0 and abs(by0 - sy0) < 2.0 and abs(bx1 - sx1) < 2.0 and abs(by1 - sy1) < 2.0
                for sx0, sy0, sx1, sy1 in seen_boxes
            ):
                continue
            seen_boxes.append((bx0, by0, bx1, by1))
            png_bytes = _extract_image_png_bytes(doc, page, info)
            if not png_bytes:
                continue
            scale = min(1.0, max_img_w / rw, max_img_h / rh)
            disp_w = max(12, int(round(rw * scale)))
            disp_h = max(12, int(round(rh * scale)))
            img_name = f"wf_img_p{p_idx}_{img_counter}.png"
            img_counter += 1
            image_resources[img_name] = png_bytes
            page_items.append(
                (
                    round(by0, 1),
                    round(bx0, 1),
                    1,
                    ("img", img_name),
                    f'<p><img src="{img_name}" width="{disp_w}" height="{disp_h}" /></p>',
                )
            )

        for blk in engine.extract_text_blocks(p_idx):
            bkey = (blk.base_page_idx, blk.base_block_id) if (blk.base_page_idx >= 0 and blk.base_block_id) else None
            if bkey is not None:
                if bkey in seen_block_keys:
                    continue
                seen_block_keys.add(bkey)
            blk_idx = len(all_blocks)
            all_blocks.append(blk)
            anchored = re.sub(
                r"(<p\b[^>]*>)",
                rf'\1<a name="wf_blk_{blk_idx}"></a>',
                blk.html,
                count=1,
                flags=re.IGNORECASE,
            )
            if anchored == blk.html:
                anchored = f'<p><a name="wf_blk_{blk_idx}"></a>{blk.html}</p>'
            page_items.append(
                (round(float(blk.rect[1]), 1), round(float(blk.rect[0]), 1), 0, ("blk", blk_idx), anchored)
            )

        page_items.sort(key=lambda it: (it[0], it[1], it[2]))
        for _y, _x, _k, lm, frag in page_items:
            if lm[0] == "img":
                image_order.append(str(lm[1]))
            landmark_order.append(lm)
            html_fragments.append(frag)

    return WordFlowDocument(
        initial_html="".join(html_fragments),
        blocks=all_blocks,
        image_resources=image_resources,
        image_order=image_order,
        landmark_order=landmark_order,
    )


def _prepare_word_flow_html_and_archive(
    clean_html: str,
    page_size: tuple[float, float],
    image_resources: dict[str, bytes] | None,
) -> tuple[str, str, pymupdf.Archive | None]:
    """Prepare Story HTML, image Archive assets, image scaling, and light-ink contrast protection."""
    import base64
    from PIL import Image

    base_css, arch = get_font_resources_for_html(clean_html)
    w, h = page_size
    max_w = max(80.0, w - 88.0)
    max_h = max(80.0, h - 96.0)

    resolved_imgs: dict[str, bytes] = dict(image_resources or {})
    data_counter = 0

    def _rewrite_img_tag(m: re.Match[str]) -> str:
        nonlocal data_counter
        attrs = m.group(1)
        src_m = re.search(r"""src\s*=\s*(["'])([^"']+)\1""", attrs, re.IGNORECASE)
        if not src_m:
            return m.group(0)
        src_val = src_m.group(2)
        if src_val.startswith("data:image/"):
            dm = re.match(r"data:image/([a-zA-Z0-9+.-]+);base64,(.+)", src_val, re.DOTALL | re.IGNORECASE)
            if dm:
                ext = dm.group(1).lower().replace("jpeg", "jpg").split("+")[0]
                key = f"_wf_data_{data_counter}.{ext}"
                data_counter += 1
                try:
                    resolved_imgs[key] = base64.b64decode(re.sub(r"\s+", "", dm.group(2)))
                    attrs = attrs[: src_m.start(2)] + key + attrs[src_m.end(2) :]
                    src_val = key
                except Exception:
                    pass

        raw_img = resolved_imgs.get(src_val)
        wm = re.search(r"""\bwidth\s*=\s*(["']?)(\d+(?:\.\d+)?)\1""", attrs, re.IGNORECASE)
        hm = re.search(r"""\bheight\s*=\s*(["']?)(\d+(?:\.\d+)?)\1""", attrs, re.IGNORECASE)
        cur_w = float(wm.group(2)) if wm else None
        cur_h = float(hm.group(2)) if hm else None
        if raw_img and (cur_w is None or cur_h is None):
            try:
                with Image.open(io.BytesIO(raw_img)) as im:
                    iw, ih = im.size
                if cur_w is None and cur_h is None:
                    cur_w, cur_h = iw * 0.75, ih * 0.75
                elif cur_w is None:
                    cur_h_val = max(1.0, cur_h or 1.0)
                    cur_w = cur_h_val * (iw / max(1, ih))
                elif cur_h is None:
                    cur_h = max(1.0, cur_w) * (ih / max(1, iw))
            except Exception:
                pass
        if cur_w and cur_h:
            scale = min(1.0, max_w / cur_w, max_h / cur_h)
            nw = max(8, int(round(cur_w * scale)))
            nh = max(8, int(round(cur_h * scale)))
            attrs = re.sub(r"""\s*\b(?:width|height)\s*=\s*(["']?)\d+(?:\.\d+)?\1""", "", attrs, flags=re.IGNORECASE)
            attrs = f'{attrs.rstrip()} width="{nw}" height="{nh}"'
        return f"<img{attrs}>"

    out_html = re.sub(r"<img\b([^>]*)>", _rewrite_img_tag, clean_html, flags=re.IGNORECASE)

    if resolved_imgs:
        used_srcs = {m.group(1) for m in re.finditer(r"""<img\b[^>]*\bsrc\s*=\s*["']([^"']+)["']""", out_html, re.IGNORECASE)}
        to_embed = {k: v for k, v in resolved_imgs.items() if k in used_srcs}
        if to_embed:
            if arch is None:
                arch = pymupdf.Archive()
            for img_name, img_bytes in to_embed.items():
                arch.add(img_bytes, img_name)

    def _protect_block(pm: re.Match[str]) -> str:
        tag, p_attrs, inner = pm.group(1), pm.group(2), pm.group(3)
        bg_m = re.search(r"background-color\s*:\s*(#[0-9a-fA-F]{6})", p_attrs, re.IGNORECASE)
        if bg_m and PDFDocumentEngine._hex_luminance(bg_m.group(1)) < 0.55:
            if "padding" not in p_attrs.lower():
                if 'style="' in p_attrs.lower():
                    p_attrs = re.sub(r'(style\s*=\s*")', r"\1padding:6pt 8pt; ", p_attrs, count=1, flags=re.IGNORECASE)
                else:
                    p_attrs = f'{p_attrs} style="padding:6pt 8pt;"'
            return f"<{tag}{p_attrs}>{inner}</{tag}>"

        def _darken_span_color(cm: re.Match[str]) -> str:
            hx = cm.group(2)
            return f"{cm.group(1)}#1e293b" if PDFDocumentEngine._hex_luminance(hx) > 0.82 else cm.group(0)

        # Only darken very light text on white background when not wrapped inside its own dark background style
        def _clean_span(sm: re.Match[str]) -> str:
            st = sm.group(0)
            s_bg = re.search(r"background-color\s*:\s*(#[0-9a-fA-F]{6})", st, re.IGNORECASE)
            if s_bg and PDFDocumentEngine._hex_luminance(s_bg.group(1)) < 0.55:
                return st
            return re.sub(r"(?<![a-z-])(color\s*:\s*)(#[0-9a-fA-F]{6})", _darken_span_color, st, flags=re.IGNORECASE)

        fixed_inner = re.sub(r"<span\b[^>]*>", _clean_span, inner, flags=re.IGNORECASE)
        return f"<{tag}{p_attrs}>{fixed_inner}</{tag}>"

    out_html = re.sub(r"<(p|li)\b([^>]*)>(.*?)</\1>", _protect_block, out_html, flags=re.DOTALL | re.IGNORECASE)
    css = (
        base_css
        + "\nbody { margin: 0; }\np { margin-bottom: 6pt; }\n"
        + "ul, ol { margin: 2pt 0 4pt 14pt; padding-left: 10pt; }\nli { margin-bottom: 2pt; }\n"
        + "a { text-decoration: underline; }"
    )
    return out_html, css, arch


def _parse_qt_body_chunks(qt_html: str) -> list[dict]:
    """Parse top-level blocks inside <body> of QTextEdit HTML into structured chunk dicts."""
    from html.parser import HTMLParser

    void_tags = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    class _Parser(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=False)
            self.in_body = False
            self.depth = 0
            self.cur_buf: list[str] = []
            self.cur_anchors: list[int] = []
            self.cur_imgs: list[str] = []
            self.cur_text: list[str] = []
            self.chunks: list[dict] = []

        @staticmethod
        def _fmt_attrs(attrs: list[tuple[str, str | None]]) -> str:
            parts: list[str] = []
            styles: list[str] = []
            for k, v in attrs:
                if k.lower() == "style" and v is not None:
                    s_clean = v.strip().rstrip(";")
                    if s_clean:
                        styles.append(s_clean)
                elif v is None:
                    parts.append(k)
                else:
                    parts.append(f'{k}="{html_lib.escape(v, quote=True)}"')
            if styles:
                parts.append(f'style="{html_lib.escape("; ".join(styles) + ";", quote=True)}"')
            return (" " + " ".join(parts)) if parts else ""

        def _flush(self) -> None:
            raw_html = "".join(self.cur_buf).strip()
            if raw_html:
                anchor_free = re.sub(
                    r'<a\b[^>]*name=["\']wf_blk_\d+["\'][^>]*>\s*</a>',
                    "",
                    raw_html,
                    flags=re.IGNORECASE,
                )
                self.chunks.append(
                    {
                        "raw_html": raw_html,
                        "anchor_free_html": anchor_free,
                        "anchors": list(self.cur_anchors),
                        "img_srcs": list(self.cur_imgs),
                        "plain_text": "".join(self.cur_text).strip(),
                    }
                )
            self.cur_buf.clear()
            self.cur_anchors.clear()
            self.cur_imgs.clear()
            self.cur_text.clear()

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            tl = tag.lower()
            if tl == "body":
                self.in_body = True
                return
            if not self.in_body:
                return
            attr_dict = {k.lower(): (v or "") for k, v in attrs}
            if tl == "a":
                am = re.fullmatch(r"wf_blk_(\d+)", attr_dict.get("name", ""))
                if am:
                    self.cur_anchors.append(int(am.group(1)))
            elif tl == "img":
                src = attr_dict.get("src", "")
                if src:
                    self.cur_imgs.append(src)
            elif tl == "br":
                self.cur_text.append("\n")

            if self.depth == 0:
                if tl in void_tags:
                    self.cur_buf.append(f"<{tag}{self._fmt_attrs(attrs)} />")
                    self._flush()
                    return
                self.depth = 1
                self.cur_buf.append(f"<{tag}{self._fmt_attrs(attrs)}>")
                return

            self.cur_buf.append(f"<{tag}{self._fmt_attrs(attrs)}>")
            if tl not in void_tags:
                self.depth += 1

        def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if not self.in_body:
                return
            tl = tag.lower()
            attr_dict = {k.lower(): (v or "") for k, v in attrs}
            if tl == "img":
                src = attr_dict.get("src", "")
                if src:
                    self.cur_imgs.append(src)
            elif tl == "br":
                self.cur_text.append("\n")
            frag = f"<{tag}{self._fmt_attrs(attrs)} />"
            if self.depth == 0:
                self.cur_buf.append(frag)
                self._flush()
            else:
                self.cur_buf.append(frag)

        def handle_endtag(self, tag: str) -> None:
            tl = tag.lower()
            if tl == "body":
                if self.cur_buf:
                    self._flush()
                self.in_body = False
                return
            if not self.in_body or tl in void_tags:
                return
            if self.depth > 0:
                self.cur_buf.append(f"</{tag}>")
                self.depth -= 1
                if self.depth == 0:
                    self._flush()

        def handle_data(self, data: str) -> None:
            if not self.in_body:
                return
            if self.depth > 0:
                self.cur_buf.append(data)
                self.cur_text.append(data)

        def handle_entityref(self, name: str) -> None:
            if not self.in_body or self.depth == 0:
                return
            self.cur_buf.append(f"&{name};")
            self.cur_text.append(html_lib.unescape(f"&{name};"))

        def handle_charref(self, name: str) -> None:
            if not self.in_body or self.depth == 0:
                return
            self.cur_buf.append(f"&#{name};")
            self.cur_text.append(html_lib.unescape(f"&#{name};"))

    body_in = qt_html if "<body" in qt_html.lower() else f"<body>{qt_html}</body>"
    parser = _Parser()
    parser.feed(body_in)
    parser.close()
    return parser.chunks


def plan_word_flow_edits(
    baseline_qt_html: str,
    final_qt_html: str,
    wf_doc: WordFlowDocument,
    existing_edits: dict[int, dict[str, TextEditOp]] | None = None,
) -> list[tuple[TextEditOp, TextEditOp | None]] | None:
    """
    Map diffed Word-Flow edits back to non-destructive in-place TextEditOps.

    Returns a list of (new_op, prev_op) changes when images/reading order stayed
    structurally compatible, or None when full Story rebuild is required.
    """
    blocks = wf_doc.blocks
    if not blocks:
        return None

    base_chunks = _parse_qt_body_chunks(baseline_qt_html)
    final_chunks = _parse_qt_body_chunks(final_qt_html)
    if not final_chunks:
        return None

    final_imgs = [src for ch in final_chunks for src in ch["img_srcs"]]
    if final_imgs != wf_doc.image_order:
        return None

    # Disallow image+text merged inside the same paragraph chunk or unexpected non-wf images
    for ch in final_chunks:
        if ch["img_srcs"] and (len(ch["img_srcs"]) > 1 or ch["plain_text"]):
            return None

    # Record baseline HTML for every block index 0..len(blocks)-1
    base_by_blk: dict[int, dict] = {}
    for ch in base_chunks:
        if len(ch["anchors"]) == 1:
            base_by_blk[ch["anchors"][0]] = ch

    landmarks = wf_doc.landmark_order or [("blk", i) for i in range(len(blocks))]
    lm_pos_map = {lm: pos for pos, lm in enumerate(landmarks)}

    # Identify kept chunk->landmark pins cleanly in document order
    pinned: list[tuple[int, int]] = []  # (chunk_idx, lm_pos)
    merged_clears: set[int] = set()
    img_cursor = 0
    prev_lm_pos = -1

    for c_idx, ch in enumerate(final_chunks):
        if ch["img_srcs"]:
            img_lm = ("img", ch["img_srcs"][0])
            pos = lm_pos_map.get(img_lm, -1)
            if pos <= prev_lm_pos:
                return None
            pinned.append((c_idx, pos))
            prev_lm_pos = pos
            img_cursor += 1
        elif ch["anchors"]:
            anchors = ch["anchors"]
            # Anchors within one chunk must be strictly increasing and belong between the same image barriers
            if any(anchors[j] <= anchors[j - 1] for j in range(1, len(anchors))):
                return None
            first_lm = ("blk", anchors[0])
            pos0 = lm_pos_map.get(first_lm, -1)
            if pos0 <= prev_lm_pos:
                return None
            for extra_b in anchors[1:]:
                p_extra = lm_pos_map.get(("blk", extra_b), -1)
                if p_extra <= pos0:
                    return None
                # Ensure no image landmark lies between merged anchors
                if any(landmarks[m][0] == "img" for m in range(pos0 + 1, p_extra)):
                    return None
                merged_clears.add(extra_b)
            pinned.append((c_idx, pos0))
            prev_lm_pos = lm_pos_map[("blk", anchors[-1])]

    if img_cursor != len(wf_doc.image_order):
        return None

    # Map chunks to block indices across gaps between pinned landmarks
    assigned_chunks: dict[int, list[dict]] = {}
    cleared_blks: set[int] = set(merged_clears)

    if not pinned:
        # Only unambiguous if there is a single text block in the whole document
        blk_indices = [int(lm[1]) for lm in landmarks if lm[0] == "blk"]
        if len(blk_indices) == 1:
            assigned_chunks[blk_indices[0]] = final_chunks
        else:
            return None
    else:
        # Handle preamble chunks before the first pinned landmark (e.g. if block 0 lost its anchor)
        first_c, first_pos = pinned[0]
        pre_blks = [int(landmarks[p][1]) for p in range(0, first_pos) if landmarks[p][0] == "blk"]
        pre_chunks = final_chunks[0:first_c]
        if pre_blks:
            if len(pre_blks) == 1 and pre_chunks:
                assigned_chunks[pre_blks[0]] = pre_chunks
            elif not pre_chunks:
                cleared_blks.update(pre_blks)
            elif len(pre_chunks) == len(pre_blks):
                for b_id, ch in zip(pre_blks, pre_chunks):
                    assigned_chunks[b_id] = [ch]
            else:
                return None
        elif pre_chunks:
            # User typed new paragraph above anchored Block 0; attach onto Block 0 if Block 0 is a blk
            if landmarks[first_pos][0] == "blk":
                first_b = int(landmarks[first_pos][1])
                assigned_chunks.setdefault(first_b, []).extend(pre_chunks)
            else:
                return None

        for p_idx, (c_idx, lm_pos) in enumerate(pinned):
            kind, lm_val = landmarks[lm_pos]
            next_c = pinned[p_idx + 1][0] if p_idx + 1 < len(pinned) else len(final_chunks)
            next_pos = pinned[p_idx + 1][1] if p_idx + 1 < len(pinned) else len(landmarks)

            # Adjust start of unowned block gap past merged anchors belonging to c_idx
            start_gap_pos = lm_pos + 1
            if kind == "blk" and len(final_chunks[c_idx]["anchors"]) > 1:
                last_a = final_chunks[c_idx]["anchors"][-1]
                start_gap_pos = lm_pos_map[("blk", last_a)] + 1

            gap_blks = [int(landmarks[p][1]) for p in range(start_gap_pos, next_pos) if landmarks[p][0] == "blk"]
            trailing_chunks = final_chunks[c_idx + 1 : next_c]

            if kind == "blk":
                cur_b = int(lm_val)
                cur_chunks = assigned_chunks.setdefault(cur_b, [])
                cur_chunks.append(final_chunks[c_idx])
                if not gap_blks:
                    cur_chunks.extend(trailing_chunks)
                else:
                    # Gap blocks lost their anchors (e.g. full-block overwrite or deletion between pinned items)
                    cur_unchanged = (
                        len(cur_chunks) == 1
                        and cur_b in base_by_blk
                        and cur_chunks[0]["anchor_free_html"] == base_by_blk[cur_b]["anchor_free_html"]
                    )
                    if len(gap_blks) == 1 and cur_unchanged:
                        if trailing_chunks:
                            assigned_chunks[gap_blks[0]] = trailing_chunks
                        else:
                            cleared_blks.add(gap_blks[0])
                    elif len(gap_blks) == len(trailing_chunks):
                        for b_id, ch in zip(gap_blks, trailing_chunks):
                            assigned_chunks[b_id] = [ch]
                    elif not trailing_chunks:
                        cleared_blks.update(gap_blks)
                    else:
                        return None
            else:
                # Current pinned landmark is an image; trailing chunks belong to gap blocks before next landmark
                if not gap_blks:
                    if trailing_chunks:
                        return None
                elif len(gap_blks) == 1:
                    if trailing_chunks:
                        assigned_chunks[gap_blks[0]] = trailing_chunks
                    else:
                        cleared_blks.add(gap_blks[0])
                elif len(gap_blks) == len(trailing_chunks):
                    for b_id, ch in zip(gap_blks, trailing_chunks):
                        assigned_chunks[b_id] = [ch]
                elif not trailing_chunks:
                    cleared_blks.update(gap_blks)
                else:
                    return None

    changes: list[tuple[TextEditOp, TextEditOp | None]] = []
    for b_id in range(len(blocks)):
        blk = blocks[b_id]
        base_entry = base_by_blk.get(b_id)
        if b_id in cleared_blks:
            new_text = ""
            new_html = f"<div style=\"font-family:'{html_lib.escape(blk.font_family)}',sans-serif;font-size:{blk.font_size:.1f}pt;\"><p>&nbsp;</p></div>"
        else:
            ch_list = assigned_chunks.get(b_id)
            if not ch_list:
                continue
            if (
                base_entry is not None
                and len(ch_list) == 1
                and ch_list[0]["anchor_free_html"] == base_entry["anchor_free_html"]
            ):
                continue
            combined_anchor_free = "\n".join(c["anchor_free_html"] for c in ch_list)
            plain_parts = [c["plain_text"] for c in ch_list if c["plain_text"]]
            new_text = "\n".join(plain_parts).strip()
            if not new_text:
                new_html = f"<div style=\"font-family:'{html_lib.escape(blk.font_family)}',sans-serif;font-size:{blk.font_size:.1f}pt;\"><p>&nbsp;</p></div>"
            else:
                new_html = qt_html_to_clean_html(
                    combined_anchor_free,
                    default_font=blk.font_family,
                    default_size_pt=blk.font_size,
                    default_color=blk.color_hex,
                    line_height_ratio=blk.line_height_ratio,
                )

        prev_op = None
        if existing_edits:
            prev_raw = existing_edits.get(blk.base_page_idx, {}).get(blk.base_block_id)
            if prev_raw is not None:
                prev_op = copy.deepcopy(prev_raw)

        op = TextEditOp(
            edit_id=f"wf_{uuid.uuid4().hex[:8]}",
            page_idx=blk.base_page_idx,
            orig_rect=blk.base_rect,
            target_rect=blk.base_rect,
            original_text=prev_op.original_text if prev_op is not None else blk.plain_text,
            original_html=prev_op.original_html if prev_op is not None else blk.html,
            new_text=new_text,
            new_html=new_html,
            font_family=blk.font_family,
            font_size=blk.font_size,
            color_hex=blk.color_hex,
            line_height_ratio=blk.line_height_ratio,
            reflow_enabled=True,
            is_new_block=blk.is_new_block,
            block_id=blk.base_block_id,
        )
        changes.append((op, prev_op))

    return changes


def build_pdf_from_word_flow_html(
    raw_html: str,
    page_size: tuple[float, float] = (595.28, 841.89),
    image_resources: dict[str, bytes] | None = None,
) -> bytes:
    """
    Create a crisp multi-page vector PDF from continuous Word-Flow rich HTML
    using MuPDF's Story pagination engine, preserving images, links, and contrast.
    """
    clean = qt_html_to_clean_html(raw_html)
    prepared_html, css, arch = _prepare_word_flow_html_and_archive(clean, page_size, image_resources)
    story = pymupdf.Story(html=prepared_html, user_css=css, archive=arch)

    w, h = page_size
    mediabox = pymupdf.Rect(0, 0, w, h)
    content_rect = pymupdf.Rect(42, 42, w - 42, h - 42)
    out_stream = io.BytesIO()
    writer = pymupdf.DocumentWriter(out_stream)
    more = True
    pages_written = 0
    while more and pages_written < 200:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(content_rect)
        story.draw(dev, None)
        writer.end_page()
        pages_written += 1
    writer.close()

    res_doc = pymupdf.open(stream=out_stream.getvalue(), filetype="pdf")
    try:
        try:
            res_doc.subset_fonts()
        except Exception:
            pass
        plain_source = html_lib.unescape(re.sub(r"<[^>]+>", " ", prepared_html))
        repair_pdf_tounicode_cmaps(res_doc, source_text=plain_source)
        return res_doc.tobytes(deflate=True, garbage=3)
    finally:
        res_doc.close()
