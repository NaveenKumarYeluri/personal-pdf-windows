"""Shared headless automation tool registry (zero Qt dependency) for CLI and local MCP."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from app.core.document_ops import (
    add_page_margins,
    audit_form_fields,
    audit_image_dpis,
    audit_page_labels,
    audit_page_sizes_bytes,
    audit_pdf_fonts,
    audit_pdf_outline,
    audit_text_density,
    auto_generate_toc,
    build_contact_sheet_pdf,
    burst_pdf_pages,
    classify_page_colors,
    compare_pdfs,
    compute_document_stats,
    compute_keyword_counts,
    compute_pdf_fingerprint,
    convert_pdf_grayscale,
    count_matches_per_page,
    create_template_pdf,
    crop_pages_by_percent,
    delete_pages_by_range,
    detect_blank_pages,
    detect_image_only_pages,
    diff_pdf_text,
    export_annotations_summary,
    export_form_fields_json,
    export_form_summary_csv,
    export_full_audit_report,
    export_images_zip,
    export_links_html,
    export_links_report,
    export_metadata_json,
    export_metadata_markdown,
    export_page_range_text,
    export_page_tables_csv,
    export_pages_as_images_zip,
    export_pages_jsonl,
    export_summary_markdown,
    export_text_blocks_json,
    export_text_markdown,
    export_toc_csv,
    export_toc_html,
    export_toc_json,
    export_toc_markdown,
    extract_clean_text,
    extract_head_tail_pages,
    extract_page_text,
    find_duplicate_pages,
    find_pages_matching,
    flatten_pdf_all,
    get_metadata,
    get_page_dimensions_report,
    get_page_label_rules,
    get_page_word_counts,
    images_to_pdf,
    inspect_digital_signatures,
    inspect_security,
    interleave_pdfs,
    list_attachments,
    list_embedded_images,
    list_links,
    lock_form_fields,
    normalize_outline_hierarchy,
    normalize_page_sizes,
    optimize_pdf,
    remove_blank_pages,
    remove_duplicate_pages,
    reorder_pages_by_list,
    reverse_pdf_pages,
    rotate_pages_by_range,
    run_pdf_preflight,
    sanitize_pdf,
    search_and_redact_pdf,
    search_text_snippets,
    shift_outline_pages,
    split_pdf_into_n_parts,
    split_pdf_odd_even,
    stamp_pages_text,
    strip_pdf_annotations,
    strip_pdf_javascript,
    strip_pdf_links,
    strip_pdf_metadata,
    strip_pdf_outline,
    summarize_pdf_quick,
    verify_pdf_integrity,
    verify_redactions_absent,
    write_bytes_atomic,
)
from app.core.pdf_engine import PDFDocumentEngine


@dataclass(frozen=True)
class ToolSpec:
    """Declarative metadata + callable handler for one local automation tool."""

    name: str
    description: str
    input_schema: dict
    handler: Callable[[dict], dict]


def _read_pdf(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _tool_inspect(args: dict) -> dict:
    raw = _read_pdf(str(args["pdf"]))
    return {
        "path": str(args["pdf"]),
        "metadata": get_metadata(raw),
        "security": inspect_security(raw),
        "attachments": len(list_attachments(raw)),
        "signatures": len(inspect_digital_signatures(raw)),
        "image_only_pages": detect_image_only_pages(raw),
    }


def _tool_search(args: dict) -> dict:
    eng = PDFDocumentEngine(_read_pdf(str(args["pdf"])))
    try:
        hits = eng.search_text(str(args["query"]), case_sensitive=bool(args.get("case_sensitive", False)))
        return {"count": len(hits), "hits": [{"page": h.page_idx + 1, "rect": list(h.rect)} for h in hits]}
    finally:
        eng.close()


def _tool_export_text(args: dict) -> dict:
    return {"text": extract_clean_text(_read_pdf(str(args["pdf"])))}


def _tool_security(args: dict) -> dict:
    return inspect_security(_read_pdf(str(args["pdf"])), password=args.get("password"))


def _tool_signatures(args: dict) -> dict:
    return {"signatures": inspect_digital_signatures(_read_pdf(str(args["pdf"])))}


def _tool_compare(args: dict) -> dict:
    return compare_pdfs(_read_pdf(str(args["pdf_a"])), _read_pdf(str(args["pdf_b"])))


def _tool_sanitize(args: dict) -> dict:
    out, removed = sanitize_pdf(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "removed": removed, "bytes": len(out)}


def _require_int_arg(args: dict, key: str, default: int) -> int:
    val = args.get(key, default)
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"Argument '{key}' must be an integer.")
    return val


def _tool_optimize(args: dict) -> dict:
    out, orig_sz, opt_sz = optimize_pdf(
        _read_pdf(str(args["pdf"])),
        image_dpi=_require_int_arg(args, "dpi", 150),
        jpeg_quality=_require_int_arg(args, "quality", 75),
    )
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "orig_bytes": orig_sz, "opt_bytes": opt_sz}


def _tool_redact(args: dict) -> dict:
    out, hits = search_and_redact_pdf(
        _read_pdf(str(args["pdf"])),
        str(args["pattern"]),
        is_regex=bool(args.get("is_regex", False)),
        case_sensitive=bool(args.get("case_sensitive", False)),
    )
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "hits": hits}


def _tool_ocr_detect(args: dict) -> dict:
    pages = detect_image_only_pages(_read_pdf(str(args["pdf"])))
    return {"image_only_pages": [p + 1 for p in pages], "count": len(pages)}


def _tool_fonts(args: dict) -> dict:
    fonts = audit_pdf_fonts(_read_pdf(str(args["pdf"])))
    return {"count": len(fonts), "fonts": fonts}


def _tool_images(args: dict) -> dict:
    images = list_embedded_images(_read_pdf(str(args["pdf"])))
    return {"count": len(images), "images": images}


def _tool_links(args: dict) -> dict:
    links = list_links(_read_pdf(str(args["pdf"])))
    return {"count": len(links), "links": links}


def _tool_annots(args: dict) -> dict:
    raw_fmt = args.get("format")
    if raw_fmt is None:
        fmt = "list"
    elif isinstance(raw_fmt, str) and raw_fmt.strip():
        fmt = raw_fmt.strip().lower()
    else:
        raise ValueError("Argument 'format' must be a non-empty string.")
    if fmt == "list":
        rows = export_annotations_summary(_read_pdf(str(args["pdf"])), fmt="list")
        return {"count": len(rows), "annotations": rows}
    return {"format": fmt, "summary": export_annotations_summary(_read_pdf(str(args["pdf"])), fmt=fmt)}


def _tool_toc_export(args: dict) -> dict:
    raw_fmt = args.get("format")
    if raw_fmt is None:
        fmt = "json"
    elif isinstance(raw_fmt, str) and raw_fmt.strip():
        fmt = raw_fmt.strip().lower()
    else:
        raise ValueError("Argument 'format' must be a non-empty string.")
    if fmt not in ("json", "markdown", "md"):
        raise ValueError(f"Unsupported TOC export format: {fmt!r}. Use 'json' or 'markdown'.")
    raw = _read_pdf(str(args["pdf"]))
    if fmt in ("markdown", "md"):
        return {"format": "markdown", "content": export_toc_markdown(raw)}
    import json

    return {"format": "json", "entries": json.loads(export_toc_json(raw))}


def _tool_auto_toc(args: dict) -> dict:
    toc = auto_generate_toc(_read_pdf(str(args["pdf"])))
    return {"count": len(toc), "entries": [{"level": e[0], "title": e[1], "page": e[2]} for e in toc]}


def _tool_preflight(args: dict) -> dict:
    return run_pdf_preflight(_read_pdf(str(args["pdf"])))


def _tool_stats(args: dict) -> dict:
    return compute_document_stats(_read_pdf(str(args["pdf"])))


def _tool_blank_pages(args: dict) -> dict:
    pages = detect_blank_pages(_read_pdf(str(args["pdf"])))
    return {"blank_pages": [p + 1 for p in pages], "count": len(pages)}


def _tool_burst(args: dict) -> dict:
    import os

    pdf_path = str(args["pdf"])
    out_dir = str(args["out_dir"])
    parts = burst_pdf_pages(_read_pdf(pdf_path), os.path.basename(pdf_path))
    os.makedirs(out_dir, exist_ok=True)
    for fname, data in parts:
        write_bytes_atomic(os.path.join(out_dir, fname), data)
    return {"out_dir": out_dir, "files": [f for f, _d in parts], "count": len(parts)}


def _tool_interleave(args: dict) -> dict:
    out = interleave_pdfs(
        _read_pdf(str(args["odd_pdf"])),
        _read_pdf(str(args["even_pdf"])),
        reverse_even=bool(args.get("reverse_even", False)),
    )
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_grayscale(args: dict) -> dict:
    dpi = _require_int_arg(args, "dpi", 150)
    out = convert_pdf_grayscale(_read_pdf(str(args["pdf"])), dpi=dpi)
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_reverse(args: dict) -> dict:
    out = reverse_pdf_pages(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_flatten(args: dict) -> dict:
    out = flatten_pdf_all(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_remove_blanks(args: dict) -> dict:
    out, removed = remove_blank_pages(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "removed": removed}


def _tool_stamp(args: dict) -> dict:
    out = stamp_pages_text(
        _read_pdf(str(args["pdf"])),
        str(args["text"]),
        position=str(args.get("position") or "top-right"),
    )
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_images_zip(args: dict) -> dict:
    zbytes, count = export_images_zip(_read_pdf(str(args["pdf"])), as_png=bool(args.get("as_png", False)))
    write_bytes_atomic(str(args["out_zip"]), zbytes)
    return {"out_zip": str(args["out_zip"]), "count": count, "bytes": len(zbytes)}


def _tool_verify(args: dict) -> dict:
    return verify_pdf_integrity(_read_pdf(str(args["pdf"])))


def _tool_margins(args: dict) -> dict:
    pad = float(args.get("padding", 18.0))
    out = add_page_margins(_read_pdf(str(args["pdf"])), left=pad, top=pad, right=pad, bottom=pad)
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_strip_meta(args: dict) -> dict:
    out = strip_pdf_metadata(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_export_md(args: dict) -> dict:
    return {"markdown": export_text_markdown(_read_pdf(str(args["pdf"])))}


def _tool_label_rules(args: dict) -> dict:
    rules = get_page_label_rules(_read_pdf(str(args["pdf"])))
    return {"count": len(rules), "rules": rules}


def _tool_page_info(args: dict) -> dict:
    pages = get_page_dimensions_report(_read_pdf(str(args["pdf"])))
    return {"count": len(pages), "pages": pages}


def _tool_keywords(args: dict) -> dict:
    top_n = _require_int_arg(args, "top_n", 20)
    rows = compute_keyword_counts(_read_pdf(str(args["pdf"])), top_n=top_n)
    return {"count": len(rows), "keywords": rows}


def _tool_find_pages(args: dict) -> dict:
    idxs = find_pages_matching(
        _read_pdf(str(args["pdf"])),
        str(args["pattern"]),
        is_regex=bool(args.get("is_regex", False)),
        case_sensitive=bool(args.get("case_sensitive", False)),
    )
    return {"count": len(idxs), "pages": [i + 1 for i in idxs]}


def _tool_strip_links(args: dict) -> dict:
    out, removed = strip_pdf_links(
        _read_pdf(str(args["pdf"])), external_only=bool(args.get("external_only", True))
    )
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "removed": removed}


def _tool_strip_annots(args: dict) -> dict:
    out, removed = strip_pdf_annotations(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "removed": removed}


def _tool_strip_toc(args: dict) -> dict:
    out, removed = strip_pdf_outline(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "removed": removed}


def _tool_fingerprint(args: dict) -> dict:
    return compute_pdf_fingerprint(_read_pdf(str(args["pdf"])))


def _tool_verify_redact(args: dict) -> dict:
    raw_patterns = args.get("patterns")
    if isinstance(raw_patterns, str):
        patterns = [raw_patterns]
    elif isinstance(raw_patterns, list):
        patterns = [str(p) for p in raw_patterns if isinstance(p, str) and p]
    else:
        raise ValueError("Argument 'patterns' must be a list of strings.")
    return verify_redactions_absent(
        _read_pdf(str(args["pdf"])),
        patterns,
        is_regex=bool(args.get("is_regex", False)),
        case_sensitive=bool(args.get("case_sensitive", False)),
    )


def _tool_audit_outline(args: dict) -> dict:
    return audit_pdf_outline(_read_pdf(str(args["pdf"])))


def _tool_image_dpis(args: dict) -> dict:
    items = audit_image_dpis(_read_pdf(str(args["pdf"])))
    return {"count": len(items), "images": items}


def _tool_range_text(args: dict) -> dict:
    return {"text": export_page_range_text(_read_pdf(str(args["pdf"])), str(args["ranges"]))}


def _tool_summary(args: dict) -> dict:
    return summarize_pdf_quick(_read_pdf(str(args["pdf"])))


def _tool_rotate_range(args: dict) -> dict:
    deg = _require_int_arg(args, "degrees", 90)
    out = rotate_pages_by_range(_read_pdf(str(args["pdf"])), str(args["ranges"]), deg)
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_delete_range(args: dict) -> dict:
    out, deleted = delete_pages_by_range(_read_pdf(str(args["pdf"])), str(args["ranges"]))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "deleted": deleted}


def _tool_export_links(args: dict) -> dict:
    fmt = str(args.get("format") or "json")
    return {"format": fmt, "report": export_links_report(_read_pdf(str(args["pdf"])), fmt=fmt)}


def _tool_tables_csv(args: dict) -> dict:
    csv_txt, count = export_page_tables_csv(_read_pdf(str(args["pdf"])))
    return {"table_count": count, "csv": csv_txt}


def _tool_meta_export(args: dict) -> dict:
    import json

    return {"metadata": json.loads(export_metadata_json(_read_pdf(str(args["pdf"]))))}


def _tool_audit_forms(args: dict) -> dict:
    return audit_form_fields(_read_pdf(str(args["pdf"])))


def _tool_forms_csv(args: dict) -> dict:
    return {"csv": export_form_summary_csv(_read_pdf(str(args["pdf"])))}


def _tool_normalize_sizes(args: dict) -> dict:
    preset = str(args.get("preset") or "A4")
    out = normalize_page_sizes(_read_pdf(str(args["pdf"])), preset=preset)
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "preset": preset, "bytes": len(out)}


def _tool_split_parts(args: dict) -> dict:
    import os

    pdf_path = str(args["pdf"])
    out_dir = str(args["out_dir"])
    parts = _require_int_arg(args, "parts", 2)
    chunks = split_pdf_into_n_parts(_read_pdf(pdf_path), parts, base_name=os.path.basename(pdf_path))
    os.makedirs(out_dir, exist_ok=True)
    for fname, data in chunks:
        write_bytes_atomic(os.path.join(out_dir, fname), data)
    return {"out_dir": out_dir, "files": [f for f, _d in chunks], "count": len(chunks)}


def _tool_full_audit(args: dict) -> dict:
    import json

    raw_fmt = args.get("format")
    fmt = "json" if raw_fmt is None else str(raw_fmt).strip().lower()
    txt = export_full_audit_report(_read_pdf(str(args["pdf"])), fmt=fmt)
    if fmt == "json":
        return {"format": "json", "report": json.loads(txt)}
    return {"format": "markdown", "report": txt}


def _tool_toc_html(args: dict) -> dict:
    return {"html": export_toc_html(_read_pdf(str(args["pdf"])))}


def _tool_text_diff(args: dict) -> dict:
    import os

    pa = str(args["pdf_a"])
    pb = str(args["pdf_b"])
    return diff_pdf_text(
        _read_pdf(pa), _read_pdf(pb), fromfile=os.path.basename(pa), tofile=os.path.basename(pb)
    )


def _tool_normalize_toc(args: dict) -> dict:
    out, stats = normalize_outline_hierarchy(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "stats": stats}


def _tool_images_to_pdf(args: dict) -> dict:
    raw_paths = args.get("images")
    if not isinstance(raw_paths, list) or not raw_paths:
        raise ValueError("Argument 'images' must be a non-empty list of file paths.")
    buffers = [_read_pdf(str(p)) for p in raw_paths]
    preset = args.get("preset")
    out = images_to_pdf(buffers, preset=(str(preset) if preset else None))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "pages": len(buffers), "bytes": len(out)}


def _tool_contact_sheet(args: dict) -> dict:
    cols = _require_int_arg(args, "cols", 3)
    rows = _require_int_arg(args, "rows", 3)
    preset = str(args.get("preset") or "A4")
    out = build_contact_sheet_pdf(_read_pdf(str(args["pdf"])), cols=cols, rows=rows, preset=preset)
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_pages_jsonl(args: dict) -> dict:
    return {"jsonl": export_pages_jsonl(_read_pdf(str(args["pdf"])))}


def _tool_classify_colors(args: dict) -> dict:
    return classify_page_colors(_read_pdf(str(args["pdf"])))


def _tool_links_html(args: dict) -> dict:
    return {"html": export_links_html(_read_pdf(str(args["pdf"])))}


def _tool_find_dups(args: dict) -> dict:
    groups = find_duplicate_pages(_read_pdf(str(args["pdf"])))
    return {"group_count": len(groups), "groups": groups}


def _tool_remove_dups(args: dict) -> dict:
    out, removed = remove_duplicate_pages(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "removed": removed}


def _tool_page_text(args: dict) -> dict:
    page = _require_int_arg(args, "page", 1)
    return {"page": page, "text": extract_page_text(_read_pdf(str(args["pdf"])), page)}


def _tool_count_matches(args: dict) -> dict:
    return count_matches_per_page(
        _read_pdf(str(args["pdf"])),
        str(args["pattern"]),
        is_regex=bool(args.get("is_regex", False)),
        case_sensitive=bool(args.get("case_sensitive", False)),
    )


def _tool_summary_md(args: dict) -> dict:
    import os

    path = str(args["pdf"])
    return {"markdown": export_summary_markdown(_read_pdf(path), name=os.path.basename(path))}


def _tool_split_odd_even(args: dict) -> dict:
    import os

    pdf_path = str(args["pdf"])
    out_dir = str(args["out_dir"])
    stem = os.path.splitext(os.path.basename(pdf_path))[0] or "document"
    odd_b, even_b = split_pdf_odd_even(_read_pdf(pdf_path))
    os.makedirs(out_dir, exist_ok=True)
    files = [f"{stem}_odd.pdf"]
    write_bytes_atomic(os.path.join(out_dir, files[0]), odd_b)
    if even_b is not None:
        files.append(f"{stem}_even.pdf")
        write_bytes_atomic(os.path.join(out_dir, files[1]), even_b)
    return {"out_dir": out_dir, "files": files, "count": len(files)}


def _tool_crop_percent(args: dict) -> dict:
    pct = float(args.get("percent", 5.0))
    out = crop_pages_by_percent(
        _read_pdf(str(args["pdf"])),
        left_pct=float(args.get("left_pct", pct)),
        top_pct=float(args.get("top_pct", pct)),
        right_pct=float(args.get("right_pct", pct)),
        bottom_pct=float(args.get("bottom_pct", pct)),
    )
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_toc_csv(args: dict) -> dict:
    return {"csv": export_toc_csv(_read_pdf(str(args["pdf"])))}


def _tool_page_bytes(args: dict) -> dict:
    return audit_page_sizes_bytes(_read_pdf(str(args["pdf"])))


def _tool_blocks_json(args: dict) -> dict:
    import json

    return json.loads(export_text_blocks_json(_read_pdf(str(args["pdf"]))))


def _tool_audit_labels(args: dict) -> dict:
    return audit_page_labels(_read_pdf(str(args["pdf"])))


def _tool_new_template(args: dict) -> dict:
    kind = str(args.get("kind") or "blank")
    pages = _require_int_arg(args, "pages", 1)
    preset = str(args.get("preset") or "A4")
    out = create_template_pdf(kind=kind, pages=pages, preset=preset)
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "kind": kind, "pages": pages, "bytes": len(out)}


def _tool_search_snippets(args: dict) -> dict:
    hits = search_text_snippets(
        _read_pdf(str(args["pdf"])),
        str(args["pattern"]),
        is_regex=bool(args.get("is_regex", False)),
        case_sensitive=bool(args.get("case_sensitive", False)),
    )
    return {"count": len(hits), "hits": hits}


def _tool_pages_zip(args: dict) -> dict:
    import os

    pdf_path = str(args["pdf"])
    dpi = _require_int_arg(args, "dpi", 120)
    fmt = str(args.get("format") or "png")
    zbytes, count = export_pages_as_images_zip(
        _read_pdf(pdf_path), dpi=dpi, fmt=fmt, base_name=os.path.basename(pdf_path)
    )
    write_bytes_atomic(str(args["out_zip"]), zbytes)
    return {"out_zip": str(args["out_zip"]), "count": count, "bytes": len(zbytes)}


def _tool_page_words(args: dict) -> dict:
    return get_page_word_counts(_read_pdf(str(args["pdf"])))


def _tool_meta_md(args: dict) -> dict:
    return {"markdown": export_metadata_markdown(_read_pdf(str(args["pdf"])))}


def _tool_reorder_pages(args: dict) -> dict:
    out = reorder_pages_by_list(_read_pdf(str(args["pdf"])), str(args["sequence"]))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "bytes": len(out)}


def _tool_shift_toc(args: dict) -> dict:
    offset = _require_int_arg(args, "offset", 0)
    out, shifted = shift_outline_pages(_read_pdf(str(args["pdf"])), offset)
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "shifted": shifted}


def _tool_forms_schema(args: dict) -> dict:
    import json

    rows = json.loads(export_form_fields_json(_read_pdf(str(args["pdf"]))))
    return {"count": len(rows), "fields": rows}


def _tool_lock_forms(args: dict) -> dict:
    out, locked = lock_form_fields(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "locked": locked}


def _tool_head_tail(args: dict) -> dict:
    count = _require_int_arg(args, "count", 1)
    mode = str(args.get("mode") or "head")
    out = extract_head_tail_pages(_read_pdf(str(args["pdf"])), count, mode=mode)
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "mode": mode, "count": count, "bytes": len(out)}


def _tool_text_density(args: dict) -> dict:
    thr = _require_int_arg(args, "threshold", 50)
    return audit_text_density(_read_pdf(str(args["pdf"])), low_char_threshold=thr)


def _tool_strip_js(args: dict) -> dict:
    out, removed = strip_pdf_javascript(_read_pdf(str(args["pdf"])))
    write_bytes_atomic(str(args["out_pdf"]), out)
    return {"out_pdf": str(args["out_pdf"]), "removed": removed}


TOOL_REGISTRY: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec(
            name="pdf_inspect",
            description="Inspect PDF metadata, page count, security, attachments, signatures, and scanned pages.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_inspect,
        ),
        ToolSpec(
            name="pdf_search",
            description="Search for text matches inside a PDF document.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "query": {"type": "string"},
                    "case_sensitive": {"type": "boolean"},
                },
                "required": ["pdf", "query"],
            },
            handler=_tool_search,
        ),
        ToolSpec(
            name="pdf_export_text",
            description="Extract healed plain text in visual reading order.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_export_text,
        ),
        ToolSpec(
            name="pdf_security",
            description="Inspect encryption state and permission flags.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "password": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_security,
        ),
        ToolSpec(
            name="pdf_signatures",
            description="Inspect digital signature fields and ByteRange coverage.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_signatures,
        ),
        ToolSpec(
            name="pdf_compare",
            description="Compare two PDF files by text diff and visual pixel difference.",
            input_schema={
                "type": "object",
                "properties": {"pdf_a": {"type": "string"}, "pdf_b": {"type": "string"}},
                "required": ["pdf_a", "pdf_b"],
            },
            handler=_tool_compare,
        ),
        ToolSpec(
            name="pdf_sanitize",
            description="Strip metadata, attachments, and JavaScript actions with GC rewrite.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_sanitize,
        ),
        ToolSpec(
            name="pdf_optimize",
            description="Compress a PDF via image downsampling, deflate, and GC.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "out_pdf": {"type": "string"},
                    "dpi": {"type": "integer"},
                    "quality": {"type": "integer"},
                },
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_optimize,
        ),
        ToolSpec(
            name="pdf_redact",
            description="Permanently redact text or regex matches across all pages.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "out_pdf": {"type": "string"},
                    "pattern": {"type": "string"},
                    "is_regex": {"type": "boolean"},
                    "case_sensitive": {"type": "boolean"},
                },
                "required": ["pdf", "out_pdf", "pattern"],
            },
            handler=_tool_redact,
        ),
        ToolSpec(
            name="pdf_ocr_detect",
            description="List 1-based page numbers containing only images (no selectable text).",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_ocr_detect,
        ),
        ToolSpec(
            name="pdf_fonts",
            description="Audit fonts used across all pages of a PDF.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_fonts,
        ),
        ToolSpec(
            name="pdf_images",
            description="List embedded image XObjects with dimensions, format, and byte size.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_images,
        ),
        ToolSpec(
            name="pdf_links",
            description="List external URI and internal GoTo links across all pages.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_links,
        ),
        ToolSpec(
            name="pdf_annots",
            description="Summarize PDF annotations as structured records, JSON, Markdown, or CSV.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "format": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_annots,
        ),
        ToolSpec(
            name="pdf_toc_export",
            description="Export PDF bookmarks/outline as JSON or Markdown.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "format": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_toc_export,
        ),
        ToolSpec(
            name="pdf_auto_toc",
            description="Heuristically detect headings to generate outline entries.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_auto_toc,
        ),
        ToolSpec(
            name="pdf_preflight",
            description="Run document health/preflight audit returning pass/warn checks.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_preflight,
        ),
        ToolSpec(
            name="pdf_stats",
            description="Compute page, word, character, reading-time, annotation, image, and font stats.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_stats,
        ),
        ToolSpec(
            name="pdf_blank_pages",
            description="Detect 1-based page numbers that are blank or nearly blank.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_blank_pages,
        ),
        ToolSpec(
            name="pdf_burst",
            description="Split a PDF into single-page PDFs inside out_dir.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_dir": {"type": "string"}},
                "required": ["pdf", "out_dir"],
            },
            handler=_tool_burst,
        ),
        ToolSpec(
            name="pdf_interleave",
            description="Interleave odd-page and even-page PDFs (optional reverse_even).",
            input_schema={
                "type": "object",
                "properties": {
                    "odd_pdf": {"type": "string"},
                    "even_pdf": {"type": "string"},
                    "out_pdf": {"type": "string"},
                    "reverse_even": {"type": "boolean"},
                },
                "required": ["odd_pdf", "even_pdf", "out_pdf"],
            },
            handler=_tool_interleave,
        ),
        ToolSpec(
            name="pdf_grayscale",
            description="Convert PDF pages to grayscale at the given DPI.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}, "dpi": {"type": "integer"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_grayscale,
        ),
        ToolSpec(
            name="pdf_reverse",
            description="Reverse page order while preserving outlines.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_reverse,
        ),
        ToolSpec(
            name="pdf_flatten",
            description="Flatten all interactive widgets and annotations into page content.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_flatten,
        ),
        ToolSpec(
            name="pdf_remove_blanks",
            description="Remove detected blank pages while preserving at least one page.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_remove_blanks,
        ),
        ToolSpec(
            name="pdf_stamp",
            description="Stamp text/token labels ({page}, {total}) at a page corner.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "out_pdf": {"type": "string"},
                    "text": {"type": "string"},
                    "position": {"type": "string"},
                },
                "required": ["pdf", "out_pdf", "text"],
            },
            handler=_tool_stamp,
        ),
        ToolSpec(
            name="pdf_images_zip",
            description="Export deduplicated embedded images as a ZIP archive.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_zip": {"type": "string"}, "as_png": {"type": "boolean"}},
                "required": ["pdf", "out_zip"],
            },
            handler=_tool_images_zip,
        ),
        ToolSpec(
            name="pdf_verify",
            description="Verify PDF catalog, page-tree loadability, and xref integrity.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_verify,
        ),
        ToolSpec(
            name="pdf_margins",
            description="Add uniform white padding margins (pt) around vector PDF pages.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}, "padding": {"type": "number"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_margins,
        ),
        ToolSpec(
            name="pdf_strip_meta",
            description="Clear Info dictionary metadata and XML/XMP stream.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_strip_meta,
        ),
        ToolSpec(
            name="pdf_export_md",
            description="Export healed document text grouped into Markdown page sections.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_export_md,
        ),
        ToolSpec(
            name="pdf_label_rules",
            description="Return raw PDF /PageLabels rule dicts sorted by startpage.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_label_rules,
        ),
        ToolSpec(
            name="pdf_page_info",
            description="Return per-page dimensions (pt, in, mm), orientation, rotation, and label.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_page_info,
        ),
        ToolSpec(
            name="pdf_keywords",
            description="Compute top frequent words across healed PDF text.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "top_n": {"type": "integer"}},
                "required": ["pdf"],
            },
            handler=_tool_keywords,
        ),
        ToolSpec(
            name="pdf_find_pages",
            description="Return 1-based page numbers whose text matches pattern or regex.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "pattern": {"type": "string"},
                    "is_regex": {"type": "boolean"},
                    "case_sensitive": {"type": "boolean"},
                },
                "required": ["pdf", "pattern"],
            },
            handler=_tool_find_pages,
        ),
        ToolSpec(
            name="pdf_strip_links",
            description="Remove external URI links (or all links) across every page.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "out_pdf": {"type": "string"},
                    "external_only": {"type": "boolean"},
                },
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_strip_links,
        ),
        ToolSpec(
            name="pdf_strip_annots",
            description="Remove all non-widget PDF annotations.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_strip_annots,
        ),
        ToolSpec(
            name="pdf_strip_toc",
            description="Clear the PDF bookmarks/outline tree.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_strip_toc,
        ),
        ToolSpec(
            name="pdf_fingerprint",
            description="Compute SHA-256 hash, byte size, PDF version, page count, and trailer /ID presence.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_fingerprint,
        ),
        ToolSpec(
            name="pdf_verify_redact",
            description="Verify sensitive strings or regex patterns no longer appear in text or metadata.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "patterns": {"type": "array"},
                    "is_regex": {"type": "boolean"},
                    "case_sensitive": {"type": "boolean"},
                },
                "required": ["pdf", "patterns"],
            },
            handler=_tool_verify_redact,
        ),
        ToolSpec(
            name="pdf_audit_outline",
            description="Check outline bookmark count, max depth, empty titles, and invalid page targets.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_audit_outline,
        ),
        ToolSpec(
            name="pdf_image_dpis",
            description="Calculate effective rendered DPI of placed images across all pages.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_image_dpis,
        ),
        ToolSpec(
            name="pdf_range_text",
            description="Extract healed reading-order text for a 1-based page range string.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "ranges": {"type": "string"}},
                "required": ["pdf", "ranges"],
            },
            handler=_tool_range_text,
        ),
        ToolSpec(
            name="pdf_summary",
            description="Return lightweight single-open summary (pages, version, size, metadata, counts).",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_summary,
        ),
        ToolSpec(
            name="pdf_rotate_range",
            description="Rotate specified 1-based page ranges by a multiple of 90 degrees.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "ranges": {"type": "string"},
                    "out_pdf": {"type": "string"},
                    "degrees": {"type": "integer"},
                },
                "required": ["pdf", "ranges", "out_pdf"],
            },
            handler=_tool_rotate_range,
        ),
        ToolSpec(
            name="pdf_delete_range",
            description="Delete pages matching a 1-based range string (preserving at least one page).",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "ranges": {"type": "string"},
                    "out_pdf": {"type": "string"},
                },
                "required": ["pdf", "ranges", "out_pdf"],
            },
            handler=_tool_delete_range,
        ),
        ToolSpec(
            name="pdf_export_links",
            description="Export PDF links as JSON, Markdown, or CSV.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "format": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_export_links,
        ),
        ToolSpec(
            name="pdf_tables_csv",
            description="Extract detected PDF tables into RFC-4180 CSV text.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_tables_csv,
        ),
        ToolSpec(
            name="pdf_meta_export",
            description="Export classic PDF metadata dictionary as JSON.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_meta_export,
        ),
        ToolSpec(
            name="pdf_audit_forms",
            description="Summarize interactive PDF form fields by type, required/read-only counts, and missing required.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_audit_forms,
        ),
        ToolSpec(
            name="pdf_forms_csv",
            description="Export interactive PDF form field metadata as RFC-4180 CSV text.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_forms_csv,
        ),
        ToolSpec(
            name="pdf_normalize_sizes",
            description="Scale every PDF page to a preset size while keeping orientation matched.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "out_pdf": {"type": "string"},
                    "preset": {"type": "string"},
                },
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_normalize_sizes,
        ),
        ToolSpec(
            name="pdf_split_parts",
            description="Split a PDF into roughly equal contiguous parts inside out_dir.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "parts": {"type": "integer"},
                    "out_dir": {"type": "string"},
                },
                "required": ["pdf", "parts", "out_dir"],
            },
            handler=_tool_split_parts,
        ),
        ToolSpec(
            name="pdf_full_audit",
            description="Export combined summary, fingerprint, preflight, outline, form audit, and top keywords.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "format": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_full_audit,
        ),
        ToolSpec(
            name="pdf_toc_html",
            description="Render document bookmarks/outline as nested HTML-escaped <ul><li> markup.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_toc_html,
        ),
        ToolSpec(
            name="pdf_text_diff",
            description="Compute a unified line-by-line text diff between two PDFs.",
            input_schema={
                "type": "object",
                "properties": {"pdf_a": {"type": "string"}, "pdf_b": {"type": "string"}},
                "required": ["pdf_a", "pdf_b"],
            },
            handler=_tool_text_diff,
        ),
        ToolSpec(
            name="pdf_normalize_toc",
            description="Repair outline level jumps, clamp page targets, and drop blank bookmarks.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_normalize_toc,
        ),
        ToolSpec(
            name="pdf_images_to_pdf",
            description="Assemble PNG/JPEG image files into a multi-page PDF.",
            input_schema={
                "type": "object",
                "properties": {
                    "images": {"type": "array", "items": {"type": "string"}},
                    "out_pdf": {"type": "string"},
                    "preset": {"type": "string"},
                },
                "required": ["images", "out_pdf"],
            },
            handler=_tool_images_to_pdf,
        ),
        ToolSpec(
            name="pdf_contact_sheet",
            description="Generate a printable contact sheet PDF of scaled page thumbnails.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "out_pdf": {"type": "string"},
                    "cols": {"type": "integer"},
                    "rows": {"type": "integer"},
                    "preset": {"type": "string"},
                },
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_contact_sheet,
        ),
        ToolSpec(
            name="pdf_pages_jsonl",
            description="Export per-page healed text records as newline-delimited JSON (JSONL).",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_pages_jsonl,
        ),
        ToolSpec(
            name="pdf_classify_colors",
            description="Classify each page as color, grayscale, or blank via low-DPI sampling.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_classify_colors,
        ),
        ToolSpec(
            name="pdf_links_html",
            description="Export PDF links as sanitized HTML-escaped markup.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_links_html,
        ),
        ToolSpec(
            name="pdf_find_dups",
            description="Detect identical/duplicate pages via low-DPI pixel + text SHA-256 hashing.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_find_dups,
        ),
        ToolSpec(
            name="pdf_remove_dups",
            description="Remove duplicate pages keeping first occurrence and preserving at least one page.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_remove_dups,
        ),
        ToolSpec(
            name="pdf_page_text",
            description="Extract healed reading-order text for a single 1-based page number.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "page": {"type": "integer"}},
                "required": ["pdf", "page"],
            },
            handler=_tool_page_text,
        ),
        ToolSpec(
            name="pdf_count_matches",
            description="Return per-page match counts and total count for a text or regex query.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "pattern": {"type": "string"},
                    "is_regex": {"type": "boolean"},
                    "case_sensitive": {"type": "boolean"},
                },
                "required": ["pdf", "pattern"],
            },
            handler=_tool_count_matches,
        ),
        ToolSpec(
            name="pdf_summary_md",
            description="Render a concise Markdown summary card combining quick summary, fingerprint, and stats.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_summary_md,
        ),
        ToolSpec(
            name="pdf_split_odd_even",
            description="Split a PDF into odd-page and even-page PDFs inside out_dir.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_dir": {"type": "string"}},
                "required": ["pdf", "out_dir"],
            },
            handler=_tool_split_odd_even,
        ),
        ToolSpec(
            name="pdf_crop_percent",
            description="Crop PDF margins by percentage (0..40%) of each page's own dimensions.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "out_pdf": {"type": "string"},
                    "percent": {"type": "number"},
                },
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_crop_percent,
        ),
        ToolSpec(
            name="pdf_toc_csv",
            description="Export document bookmarks/outline entries (level, title, page) as CSV.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_toc_csv,
        ),
        ToolSpec(
            name="pdf_page_bytes",
            description="Report per-page uncompressed content stream sizes and image counts.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_page_bytes,
        ),
        ToolSpec(
            name="pdf_blocks_json",
            description="Export per-page healed text blocks with bounding boxes as JSON.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_blocks_json,
        ),
        ToolSpec(
            name="pdf_audit_labels",
            description="Detect duplicate logical page labels and summarize raw rules vs labels.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_audit_labels,
        ),
        ToolSpec(
            name="pdf_new_template",
            description="Generate a multi-page blank, lined, or grid template PDF.",
            input_schema={
                "type": "object",
                "properties": {
                    "out_pdf": {"type": "string"},
                    "kind": {"type": "string"},
                    "pages": {"type": "integer"},
                    "preset": {"type": "string"},
                },
                "required": ["out_pdf"],
            },
            handler=_tool_new_template,
        ),
        ToolSpec(
            name="pdf_search_snippets",
            description="Search text or regex and return matching context snippets per page.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "pattern": {"type": "string"},
                    "is_regex": {"type": "boolean"},
                    "case_sensitive": {"type": "boolean"},
                },
                "required": ["pdf", "pattern"],
            },
            handler=_tool_search_snippets,
        ),
        ToolSpec(
            name="pdf_pages_zip",
            description="Render all PDF pages to PNG/JPEG images bundled in a ZIP archive.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "out_zip": {"type": "string"},
                    "dpi": {"type": "integer"},
                    "format": {"type": "string"},
                },
                "required": ["pdf", "out_zip"],
            },
            handler=_tool_pages_zip,
        ),
        ToolSpec(
            name="pdf_page_words",
            description="Return per-page word, character, and line counts plus document totals.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_page_words,
        ),
        ToolSpec(
            name="pdf_meta_md",
            description="Export non-empty classic PDF metadata pairs as a Markdown table.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_meta_md,
        ),
        ToolSpec(
            name="pdf_reorder_pages",
            description="Reorder or subset PDF pages according to a 1-based sequence string.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "sequence": {"type": "string"},
                    "out_pdf": {"type": "string"},
                },
                "required": ["pdf", "sequence", "out_pdf"],
            },
            handler=_tool_reorder_pages,
        ),
        ToolSpec(
            name="pdf_shift_toc",
            description="Shift all bookmark/outline page numbers by a signed offset clamped to bounds.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "offset": {"type": "integer"},
                    "out_pdf": {"type": "string"},
                },
                "required": ["pdf", "offset", "out_pdf"],
            },
            handler=_tool_shift_toc,
        ),
        ToolSpec(
            name="pdf_forms_schema",
            description="Export full interactive form widget metadata schema as structured JSON.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}},
                "required": ["pdf"],
            },
            handler=_tool_forms_schema,
        ),
        ToolSpec(
            name="pdf_lock_forms",
            description="Mark all interactive PDF form widgets read-only without flattening values.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_lock_forms,
        ),
        ToolSpec(
            name="pdf_head_tail",
            description="Extract the first N ('head') or last N ('tail') pages of a PDF.",
            input_schema={
                "type": "object",
                "properties": {
                    "pdf": {"type": "string"},
                    "count": {"type": "integer"},
                    "mode": {"type": "string"},
                    "out_pdf": {"type": "string"},
                },
                "required": ["pdf", "count", "out_pdf"],
            },
            handler=_tool_head_tail,
        ),
        ToolSpec(
            name="pdf_text_density",
            description="Report characters per page, average density, and sparse pages below threshold.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "threshold": {"type": "integer"}},
                "required": ["pdf"],
            },
            handler=_tool_text_density,
        ),
        ToolSpec(
            name="pdf_strip_js",
            description="Strip /JavaScript, /JS, /OpenAction, and /AA action keys cleanly.",
            input_schema={
                "type": "object",
                "properties": {"pdf": {"type": "string"}, "out_pdf": {"type": "string"}},
                "required": ["pdf", "out_pdf"],
            },
            handler=_tool_strip_js,
        ),
    )
}


def list_tools() -> list[dict]:
    """Return MCP-compatible tool schema descriptors."""
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "inputSchema": spec.input_schema,
        }
        for spec in TOOL_REGISTRY.values()
    ]


def execute_tool(name: str, arguments: dict | None = None) -> dict:
    """Validate required arguments and execute a registered automation tool."""
    if not isinstance(name, str) or name not in TOOL_REGISTRY:
        raise KeyError(f"Unknown automation tool: {name!r}")
    spec = TOOL_REGISTRY[name]
    args = arguments if isinstance(arguments, dict) else {}
    props = spec.input_schema.get("properties", {})
    for req in spec.input_schema.get("required", []):
        if req not in args or args[req] is None:
            raise ValueError(f"Missing required argument '{req}' for tool '{name}'.")
        if props.get(req, {}).get("type") == "string":
            if not isinstance(args[req], str) or not args[req].strip():
                raise ValueError(f"Argument '{req}' for tool '{name}' must be a non-empty string.")
    for key, val in args.items():
        if val is None or key not in props:
            continue
        expected = props[key].get("type")
        if expected == "boolean" and not isinstance(val, bool):
            raise ValueError(f"Argument '{key}' for tool '{name}' must be a boolean.")
        if expected == "integer" and (isinstance(val, bool) or not isinstance(val, int)):
            raise ValueError(f"Argument '{key}' for tool '{name}' must be an integer.")
    return spec.handler(args)
