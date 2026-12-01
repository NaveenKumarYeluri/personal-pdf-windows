"""Windows font resolution and MuPDF CSS font-face archive utilities."""

from __future__ import annotations

import os
import re
from functools import lru_cache

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore[assignment]

import pymupdf

WINDOWS_FONTS_DIR = r"C:\Windows\Fonts"

# Canonical UI font families -> Windows font filenames (regular, bold, italic, bold_italic)
FONT_CATALOG: dict[str, tuple[str, str, str, str]] = {
    "Calibri": ("calibri.ttf", "calibrib.ttf", "calibrii.ttf", "calibriz.ttf"),
    "Arial": ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    "Times New Roman": ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf"),
    "Cambria": ("cambria.ttc", "cambriab.ttf", "cambriai.ttf", "cambriaz.ttf"),
    "Consolas": ("consola.ttf", "consolab.ttf", "consolai.ttf", "consolaz.ttf"),
    "Courier New": ("cour.ttf", "courbd.ttf", "couri.ttf", "courbi.ttf"),
    "Georgia": ("georgia.ttf", "georgiab.ttf", "georgiai.ttf", "georgiaz.ttf"),
    "Segoe UI": ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf"),
    "Verdana": ("verdana.ttf", "verdanab.ttf", "verdanai.ttf", "verdanaz.ttf"),
    "Tahoma": ("tahoma.ttf", "tahomabd.ttf", "tahoma.ttf", "tahomabd.ttf"),
    "Trebuchet MS": ("trebuc.ttf", "trebucbd.ttf", "trebucit.ttf", "trebucbi.ttf"),
    "Palatino Linotype": ("pala.ttf", "palab.ttf", "palai.ttf", "palabi.ttf"),
    "Comic Sans MS": ("comic.ttf", "comicbd.ttf", "comici.ttf", "comicz.ttf"),
    "Impact": ("impact.ttf", "impact.ttf", "impact.ttf", "impact.ttf"),
}

_EXCLUDED_UI_FAMILIES: frozenset[str] = frozenset(
    {
        "webdings",
        "wingdings",
        "wingdings 2",
        "wingdings 3",
        "symbol",
        "marlett",
        "mt extra",
        "ms reference specialty",
        "bookshelf symbol 7",
        "segoe fluent icons",
        "segoe mdl2 assets",
        "segoe ui symbol",
        "segoe ui emoji",
        "segoe ui historic",
        "hololens mdl2 assets",
        "sans serif collection",
        "cambria math",
    }
)

_REG_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")
_REG_STYLE_RE = re.compile(r"\s+(bold\s+(?:italic|oblique)|bold|italic|oblique|regular)$", re.I)

# Short PostScript / Windows font stems -> installed canonical family names
_POSTSCRIPT_STEMS: dict[str, str] = {
    "bkant": "Book Antiqua",
    "antqua": "Book Antiqua",
    "bookos": "Bookman Old Style",
    "gara": "Garamond",
    "gothic": "Century Gothic",
    "framd": "Franklin Gothic Medium",
    "lucon": "Lucida Console",
    "l10646": "Lucida Sans Unicode",
    "micross": "Microsoft Sans Serif",
    "ariblk": "Arial Black",
    "arialn": "Arial Narrow",
    "arialmt": "Arial",
    "timesnewromanps": "Times New Roman",
    "timesroman": "Times New Roman",
    "couriernewps": "Courier New",
    "courierstd": "Courier New",
    "trebuchetms": "Trebuchet MS",
    "comicsansms": "Comic Sans MS",
    "palatinolinotype": "Palatino Linotype",
}

# Ordered fallback rules for external/non-installed PDF fonts -> best matching installed families
_FONT_ALIASES: list[tuple[re.Pattern[str], tuple[str, ...]]] = [
    (re.compile(r"calibri|carlito", re.I), ("Calibri", "Segoe UI", "Arial")),
    (re.compile(r"cambria|caladea", re.I), ("Cambria", "Georgia", "Times New Roman")),
    (
        re.compile(r"garamond|minion|caslon|sabon|eb\s*garamond", re.I),
        ("Garamond", "Book Antiqua", "Palatino Linotype", "Georgia", "Times New Roman"),
    ),
    (
        re.compile(r"book\s*antiqua|palatino|optima|zapf", re.I),
        ("Book Antiqua", "Palatino Linotype", "Georgia", "Times New Roman"),
    ),
    (
        re.compile(
            r"bookman|century\s*schoolbook|new\s*century|merriweather|pt\s*serif|source\s*serif|liberation\s*serif|dejavu\s*serif|noto\s*serif|charter|cmu?\s*serif|cmr\d|lmroman|nimbusrom|tinos|serif(?<!sans-serif)",
            re.I,
        ),
        ("Bookman Old Style", "Century", "Georgia", "Times New Roman"),
    ),
    (re.compile(r"constantia", re.I), ("Constantia", "Georgia", "Times New Roman")),
    (re.compile(r"times", re.I), ("Times New Roman", "Georgia")),
    (re.compile(r"georgia", re.I), ("Georgia", "Times New Roman")),
    (
        re.compile(r"consolas|cascadia|fira\s*(?:code|mono)|jetbrains|source\s*code|inconsolata|hack|menlo|monaco|sf\s*mono|liberation\s*mono|dejavu.*mono|cousine|cmtt|courier|mono", re.I),
        ("Consolas", "Lucida Console", "Courier New"),
    ),
    (re.compile(r"lucida\s*console", re.I), ("Lucida Console", "Consolas", "Courier New")),
    (re.compile(r"lucida\s*sans", re.I), ("Lucida Sans Unicode", "Tahoma", "Verdana")),
    (
        re.compile(r"century\s*gothic|futura|avant\s*garde|montserrat|poppins|nunito|quicksand|avenir|tw\s*cen", re.I),
        ("Century Gothic", "Verdana", "Arial"),
    ),
    (
        re.compile(r"candara|corbel|gill\s*sans|myriad|frutiger", re.I),
        ("Candara", "Corbel", "Calibri", "Segoe UI"),
    ),
    (
        re.compile(r"franklin|bahnschrift|\bdin\b|oswald|narrow|condensed", re.I),
        ("Franklin Gothic Medium", "Bahnschrift", "Arial Narrow", "Arial"),
    ),
    (
        re.compile(r"roboto|open\s*sans|lato|inter|noto\s*sans|source\s*sans|ubuntu|aptos|segoe", re.I),
        ("Segoe UI", "Calibri", "Arial"),
    ),
    (re.compile(r"verdana", re.I), ("Verdana", "Arial")),
    (re.compile(r"tahoma", re.I), ("Tahoma", "Verdana", "Arial")),
    (re.compile(r"trebuchet", re.I), ("Trebuchet MS", "Arial")),
    (re.compile(r"comic", re.I), ("Comic Sans MS", "Arial")),
    (re.compile(r"impact", re.I), ("Impact", "Arial Black", "Arial")),
    (
        re.compile(r"arial\s*black", re.I),
        ("Arial Black", "Impact", "Arial"),
    ),
    (
        re.compile(r"arial|helvetica|liberation\s*sans|dejavu\s*sans|arimo|nimbus\s*san|sans", re.I),
        ("Arial", "Segoe UI", "Calibri"),
    ),
]


def _resolve_font_path(file_ref: str) -> str:
    return file_ref if os.path.isabs(file_ref) else os.path.join(WINDOWS_FONTS_DIR, file_ref)


def _discover_registry_fonts() -> dict[str, tuple[str, str, str, str]]:
    """Discover installed TrueType/OpenType/TTC font families from Windows Registry."""
    if winreg is None:
        return {}
    buckets: dict[str, list[str | None]] = {}
    reg_path = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            key = winreg.OpenKey(hive, reg_path)
        except OSError:
            continue
        try:
            val_count = winreg.QueryInfoKey(key)[1]
            for i in range(val_count):
                reg_name, reg_val, _ = winreg.EnumValue(key, i)
                if not isinstance(reg_val, str) or not isinstance(reg_name, str):
                    continue
                full_path = _resolve_font_path(reg_val)
                if not full_path.lower().endswith((".ttf", ".otf", ".ttc")):
                    continue
                if not os.path.exists(full_path):
                    continue
                stored_ref = reg_val if not os.path.isabs(reg_val) else full_path
                clean_name = _REG_PAREN_RE.sub("", reg_name).strip()
                for part in clean_name.split(" & "):
                    part = part.strip()
                    if not part:
                        continue
                    m = _REG_STYLE_RE.search(part)
                    slot = 0
                    fam = part
                    if m:
                        fam = part[: m.start()].strip()
                        st = m.group(1).lower()
                        if "bold" in st and ("italic" in st or "oblique" in st):
                            slot = 3
                        elif "bold" in st:
                            slot = 1
                        elif "italic" in st or "oblique" in st:
                            slot = 2
                    if not fam or fam.lower() in _EXCLUDED_UI_FAMILIES or fam.lower() in {"bold", "italic", "regular"}:
                        continue
                    arr = buckets.setdefault(fam, [None, None, None, None])
                    if arr[slot] is None:
                        arr[slot] = stored_ref
        finally:
            winreg.CloseKey(key)

    discovered: dict[str, tuple[str, str, str, str]] = {}
    for fam, (reg, bold, ital, bi) in buckets.items():
        base = reg or bold or ital or bi
        if not base:
            continue
        r_f = reg or base
        b_f = bold or r_f
        i_f = ital or r_f
        bi_f = bi or bold or ital or r_f
        discovered[fam] = (r_f, b_f, i_f, bi_f)
    return discovered


@lru_cache(maxsize=1)
def _all_font_families() -> dict[str, tuple[str, str, str, str]]:
    """Return merged map of installed Windows fonts plus verified curated catalog overrides."""
    merged = _discover_registry_fonts()
    has_win_dir = os.path.isdir(WINDOWS_FONTS_DIR)
    for fam, files in FONT_CATALOG.items():
        if not has_win_dir or os.path.exists(_resolve_font_path(files[0])):
            merged[fam] = files
    if not merged:
        return dict(FONT_CATALOG)
    return merged


@lru_cache(maxsize=1)
def _norm_family_index() -> dict[str, str]:
    """Map lowercase alphanumeric PostScript/family keys to canonical installed UI font names."""
    catalog = _all_font_families()
    idx: dict[str, str] = {}
    for fam in catalog:
        norm = re.sub(r"[^a-z0-9]", "", fam.lower())
        if norm:
            idx[norm] = fam
    for stem, fam in _POSTSCRIPT_STEMS.items():
        if fam in catalog:
            idx.setdefault(stem, fam)
    return idx


def _norm_pdf_lookup_key(name: str) -> str:
    cleaned = re.sub(
        r"[-_,]?(?:bolditalic|boldoblique|semibolditalic|semibold|demibold|demi|heavy|black|bold|italic|oblique|inclined|slanted|regular|roman|medium|light|psmt|mt|ps)+$",
        "",
        name,
        flags=re.I,
    )
    return re.sub(r"[^a-z0-9]", "", cleaned.lower())


def _pick_installed(*candidates: str) -> str:
    catalog = _all_font_families()
    for fam in candidates:
        if fam in catalog:
            return fam
    return next(iter(catalog), "Calibri")


def available_ui_fonts() -> list[str]:
    """Return sorted font families available for editing and PDF creation."""
    return sorted(_all_font_families().keys(), key=str.casefold)


def resolve_pdf_font_name(raw_font_name: str, flags: int = 0) -> tuple[str, bool, bool]:
    """Normalize a PDF font name (and optional MuPDF span flags) into (ui_family, is_bold, is_italic)."""
    name = (raw_font_name or "").strip()
    # Strip PDF 6-letter subset prefix e.g. BCDEEE+Calibri-Bold
    name = re.sub(r"^[A-Z]{6}\+", "", name)
    is_bold = bool(flags & 16) or bool(
        re.search(r"(bold|heavy|semibold|demibold|\bBd\b|MT-Bold|cmbx)", name, re.I)
    )
    is_italic = bool(flags & 2) or bool(
        re.search(r"(italic|oblique|\bIt\b|inclined|slanted|cmti)", name, re.I)
    )

    norm_idx = _norm_family_index()
    full_norm = re.sub(r"[^a-z0-9]", "", name.lower())
    lookup_norm = _norm_pdf_lookup_key(name)
    for probe in (full_norm, lookup_norm):
        if probe and probe in norm_idx:
            return norm_idx[probe], is_bold, is_italic

    # Also detect heavy/black only when it wasn't an exact registered family like "Arial Black"
    if not is_bold and re.search(r"(black|demi)", name, re.I):
        is_bold = True

    for pattern, candidates in _FONT_ALIASES:
        if pattern.search(name):
            return _pick_installed(*candidates), is_bold, is_italic

    # If the PDF uses a proprietary unaliased font, respect PDF serif/monospace span flags cleanly
    if flags & 8:
        return _pick_installed("Consolas", "Lucida Console", "Courier New"), is_bold, is_italic
    if flags & 4:
        return _pick_installed("Book Antiqua", "Garamond", "Bookman Old Style", "Calibri", "Segoe UI"), is_bold, is_italic
    return _pick_installed("Calibri", "Segoe UI", "Arial"), is_bold, is_italic


@lru_cache(maxsize=128)
def _read_font_bytes(file_ref: str) -> bytes | None:
    full_path = _resolve_font_path(file_ref)
    if not os.path.exists(full_path):
        return None
    try:
        with open(full_path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _font_variants_for_family(family: str) -> tuple[str, str, str, str]:
    # Windows calibri.ttf substitutes 'ti' -> U+019F in MuPDF HarfBuzz PDF export;
    # map Calibri PDF export to Segoe UI so exported PDFs stay 100% searchable & clean.
    if family == "Calibri" and os.path.exists(_resolve_font_path("segoeui.ttf")):
        return ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf")
    catalog = _all_font_families()
    return catalog.get(family) or FONT_CATALOG.get(family) or catalog.get("Arial") or FONT_CATALOG["Arial"]


def resolve_mupdf_font(family: str = "Arial", bold: bool = True) -> pymupdf.Font:
    """Resolve a UI font family into a MuPDF Font suitable for TextWriter."""
    catalog = _all_font_families()
    if family in catalog:
        canon = family
        want_bold = bool(bold)
    else:
        canon, parsed_bold, _ = resolve_pdf_font_name(family or "Arial")
        want_bold = bool(bold or parsed_bold)
    reg, b_file, _ital, _bi = _font_variants_for_family(canon)
    buf = _read_font_bytes(b_file if want_bold else reg) or _read_font_bytes(reg)
    if buf:
        try:
            return pymupdf.Font(fontbuffer=buf)
        except Exception:
            pass
    if canon == "Times New Roman":
        return pymupdf.Font("tibo" if want_bold else "tiro")
    if canon in ("Courier New", "Consolas", "Lucida Console"):
        return pymupdf.Font("cobo" if want_bold else "cour")
    return pymupdf.Font("hebo" if want_bold else "helv")


@lru_cache(maxsize=48)
def _build_css_and_archive(families_key: tuple[str, ...]) -> tuple[str, pymupdf.Archive | None]:
    rules: list[str] = [
        "body, p, div, span { margin: 0; padding: 0; }",
        "p { margin-bottom: 3pt; }",
    ]
    catalog = _all_font_families()
    arch = pymupdf.Archive()
    added_arcs: dict[str, str] = {}

    def _add_font_file(file_ref: str) -> str | None:
        arcname = os.path.basename(file_ref)
        if arcname in added_arcs:
            return arcname
        data = _read_font_bytes(file_ref)
        if data is None:
            return None
        arch.add(data, arcname)
        added_arcs[arcname] = file_ref
        return arcname

    for family in families_key:
        if family not in catalog:
            continue
        reg, bold, ital, bold_ital = _font_variants_for_family(family)
        variants = [
            (reg, "normal", "normal"),
            (bold, "bold", "normal"),
            (ital, "normal", "italic"),
            (bold_ital, "bold", "italic"),
        ]
        for file_ref, weight, style in variants:
            arcname = _add_font_file(file_ref)
            if arcname:
                rules.append(
                    f'@font-face {{ font-family: "{family}"; src: url("{arcname}"); '
                    f"font-weight: {weight}; font-style: {style}; }}"
                )

    for generic, target in [
        ("sans-serif", "segoeui.ttf"),
        ("serif", "times.ttf"),
        ("monospace", "consola.ttf"),
    ]:
        arcname = _add_font_file(target)
        if arcname:
            rules.append(f'@font-face {{ font-family: {generic}; src: url("{arcname}"); }}')

    return "\n".join(rules), (arch if added_arcs else None)


def get_font_resources_for_html(html_str: str) -> tuple[str, pymupdf.Archive | None]:
    """Return minimal (css, Archive) containing only the installed fonts referenced by html_str."""
    raw_html = html_str or ""
    lower_html = raw_html.lower()
    catalog = _all_font_families()
    matched: list[str] = []
    for fam in catalog:
        fam_low = fam.lower()
        if fam_low not in lower_html:
            continue
        pat = rf"(?:^|['\":,\s;]|&quot;){re.escape(fam_low)}(?:['\";,\s]|&quot;|$)"
        if re.search(pat, lower_html):
            matched.append(fam)
    return _build_css_and_archive(tuple(sorted(matched)))


@lru_cache(maxsize=1)
def get_windows_font_archive() -> pymupdf.Archive | None:
    """Create a cached in-memory MuPDF Archive containing only the curated catalog fonts."""
    return _build_css_and_archive(tuple(sorted(FONT_CATALOG.keys())))[1]


@lru_cache(maxsize=1)
def build_mupdf_font_css() -> str:
    """Build @font-face rules for MuPDF Story/insert_htmlbox matching Windows fonts."""
    return _build_css_and_archive(tuple(sorted(FONT_CATALOG.keys())))[0]
