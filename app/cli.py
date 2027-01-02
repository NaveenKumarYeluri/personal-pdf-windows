"""Headless CLI for Personal PDF Suite (python -m app.cli) — zero Qt dependency."""

from __future__ import annotations

import argparse
import json
import os
import sys

from app.core.document_ops import (
    PAGE_SIZE_PRESETS,
    PageOp,
    add_page_margins,
    apply_bates_numbering,
    apply_watermark,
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
    crop_pages,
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
    export_page_image,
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
    impose_pages,
    inspect_digital_signatures,
    inspect_security,
    interleave_pdfs,
    list_attachments,
    list_embedded_images,
    list_links,
    lock_form_fields,
    merge_pdfs,
    normalize_outline_hierarchy,
    normalize_page_sizes,
    optimize_pdf,
    organize_pages,
    remove_blank_pages,
    remove_duplicate_pages,
    reorder_pages_by_list,
    resize_pages,
    reverse_pdf_pages,
    rotate_pages_by_range,
    run_pdf_preflight,
    sanitize_pdf,
    search_and_redact_pdf,
    search_text_snippets,
    shift_outline_pages,
    split_pdf_by_ranges,
    split_pdf_into_n_parts,
    split_pdf_odd_even,
    stamp_pages_text,
    strip_pdf_annotations,
    strip_pdf_javascript,
    strip_pdf_links,
    strip_pdf_metadata,
    strip_pdf_outline,
    summarize_pdf_quick,
    unlock_pdf,
    update_metadata,
    verify_pdf_integrity,
    verify_redactions_absent,
    write_bytes_atomic,
)
from app.core.pdf_engine import PDFDocumentEngine


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pdfsuite-cli", description="Headless PDF operations CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Inspect PDF metadata, pages, security, attachments, signatures")
    p_ins.add_argument("pdf")
    p_ins.add_argument("--json", action="store_true")

    p_srch = sub.add_parser("search", help="Search text in PDF")
    p_srch.add_argument("pdf")
    p_srch.add_argument("query")
    p_srch.add_argument("--json", action="store_true")

    p_spl = sub.add_parser("split", help="Split PDF by page ranges (e.g. '1-2, 3')")
    p_spl.add_argument("pdf")
    p_spl.add_argument("ranges")
    p_spl.add_argument("out_dir")

    p_mrg = sub.add_parser("merge", help="Merge multiple PDFs into one output file")
    p_mrg.add_argument("out_pdf")
    p_mrg.add_argument("inputs", nargs="+")

    p_rot = sub.add_parser("rotate", help="Rotate all pages by degrees")
    p_rot.add_argument("pdf")
    p_rot.add_argument("degrees", type=int)
    p_rot.add_argument("out_pdf")

    p_wm = sub.add_parser("watermark", help="Add text watermark across all pages")
    p_wm.add_argument("pdf")
    p_wm.add_argument("text")
    p_wm.add_argument("out_pdf")
    p_wm.add_argument("--angle", type=int, default=-45)
    p_wm.add_argument("--opacity", type=float, default=0.25)

    p_bt = sub.add_parser("bates", help="Apply Bates/header/footer numbering")
    p_bt.add_argument("pdf")
    p_bt.add_argument("out_pdf")
    p_bt.add_argument("--prefix", default="")
    p_bt.add_argument("--start", type=int, default=1)
    p_bt.add_argument("--fmt", default="Page {page} of {total}")

    p_san = sub.add_parser("sanitize", help="Sanitize metadata, attachments, and JS actions")
    p_san.add_argument("pdf")
    p_san.add_argument("out_pdf")

    p_opt = sub.add_parser("optimize", help="Optimize/compress PDF")
    p_opt.add_argument("pdf")
    p_opt.add_argument("out_pdf")
    p_opt.add_argument("--dpi", type=int, default=150)
    p_opt.add_argument("--quality", type=int, default=75)

    p_txt = sub.add_parser("export-text", help="Extract healed reading-order text")
    p_txt.add_argument("pdf")
    p_txt.add_argument("out_txt", nargs="?")

    p_img = sub.add_parser("export-images", help="Export all pages as PNG/JPEG images")
    p_img.add_argument("pdf")
    p_img.add_argument("out_dir")
    p_img.add_argument("--dpi", type=int, default=150)
    p_img.add_argument("--fmt", default="png")

    p_meta = sub.add_parser("metadata", help="Read or update PDF metadata")
    p_meta.add_argument("pdf")
    p_meta.add_argument("--title")
    p_meta.add_argument("--author")
    p_meta.add_argument("--subject")
    p_meta.add_argument("--keywords")
    p_meta.add_argument("-o", "--out-pdf")
    p_meta.add_argument("--json", action="store_true")

    p_cmp = sub.add_parser("compare", help="Compare two PDFs")
    p_cmp.add_argument("pdf_a")
    p_cmp.add_argument("pdf_b")
    p_cmp.add_argument("--json", action="store_true")

    p_red = sub.add_parser("redact", help="Search and permanently redact text/regex")
    p_red.add_argument("pdf")
    p_red.add_argument("pattern")
    p_red.add_argument("out_pdf")
    p_red.add_argument("--regex", action="store_true")
    p_red.add_argument("--case", action="store_true")

    p_sec = sub.add_parser("security", help="Inspect encryption and permissions")
    p_sec.add_argument("pdf")
    p_sec.add_argument("--password")
    p_sec.add_argument("--json", action="store_true")

    p_sig = sub.add_parser("signatures", help="Inspect digital signature fields")
    p_sig.add_argument("pdf")
    p_sig.add_argument("--json", action="store_true")

    p_unl = sub.add_parser("unlock", help="Decrypt PDF using password")
    p_unl.add_argument("pdf")
    p_unl.add_argument("password")
    p_unl.add_argument("out_pdf")

    p_crp = sub.add_parser("crop", help="Crop all pages by margins (pt)")
    p_crp.add_argument("pdf")
    p_crp.add_argument("out_pdf")
    p_crp.add_argument("--left", type=float, default=0.0)
    p_crp.add_argument("--top", type=float, default=0.0)
    p_crp.add_argument("--right", type=float, default=0.0)
    p_crp.add_argument("--bottom", type=float, default=0.0)

    p_rsz = sub.add_parser("resize", help="Resize all pages to preset (A4/Letter/Legal/A3)")
    p_rsz.add_argument("pdf")
    p_rsz.add_argument("preset", choices=list(PAGE_SIZE_PRESETS.keys()))
    p_rsz.add_argument("out_pdf")

    p_imp = sub.add_parser("impose", help="Impose pages into 2up, 4up, or booklet sheets")
    p_imp.add_argument("pdf")
    p_imp.add_argument("mode", choices=["none", "2up", "4up", "booklet"])
    p_imp.add_argument("out_pdf")

    p_ocr = sub.add_parser("ocr-detect", help="Detect image-only scanned pages")
    p_ocr.add_argument("pdf")
    p_ocr.add_argument("--json", action="store_true")

    p_fnt = sub.add_parser("fonts", help="Audit fonts used in a PDF")
    p_fnt.add_argument("pdf")
    p_fnt.add_argument("--json", action="store_true")

    p_iml = sub.add_parser("images", help="List embedded image XObjects")
    p_iml.add_argument("pdf")
    p_iml.add_argument("--json", action="store_true")

    p_lnk = sub.add_parser("links", help="List external URI and internal GoTo links")
    p_lnk.add_argument("pdf")
    p_lnk.add_argument("--json", action="store_true")

    p_ann = sub.add_parser("annots", help="Export summary of all PDF annotations")
    p_ann.add_argument("pdf")
    p_ann.add_argument("--fmt", choices=["json", "markdown", "md", "csv"], default="json")

    p_tex = sub.add_parser("toc-export", help="Export bookmarks/outline as JSON or Markdown")
    p_tex.add_argument("pdf")
    p_tex.add_argument("--fmt", choices=["json", "markdown", "md"], default="json")

    p_ato = sub.add_parser("auto-toc", help="Heuristically generate bookmarks from headings")
    p_ato.add_argument("pdf")
    p_ato.add_argument("--json", action="store_true")

    p_prf = sub.add_parser("preflight", help="Run document preflight health audit")
    p_prf.add_argument("pdf")
    p_prf.add_argument("--json", action="store_true")

    p_sts = sub.add_parser("stats", help="Compute word/char/reading-time statistics")
    p_sts.add_argument("pdf")
    p_sts.add_argument("--json", action="store_true")

    p_blk = sub.add_parser("blank-pages", help="Detect blank or nearly blank pages")
    p_blk.add_argument("pdf")
    p_blk.add_argument("--json", action="store_true")

    p_brs = sub.add_parser("burst", help="Split PDF into single-page PDFs inside out_dir")
    p_brs.add_argument("pdf")
    p_brs.add_argument("out_dir")

    p_itl = sub.add_parser("interleave", help="Interleave odd-page and even-page PDFs")
    p_itl.add_argument("odd_pdf")
    p_itl.add_argument("even_pdf")
    p_itl.add_argument("out_pdf")
    p_itl.add_argument("--reverse-even", action="store_true")

    p_gry = sub.add_parser("grayscale", help="Convert PDF pages to grayscale")
    p_gry.add_argument("pdf")
    p_gry.add_argument("out_pdf")
    p_gry.add_argument("--dpi", type=int, default=150)

    p_rev = sub.add_parser("reverse", help="Reverse page order")
    p_rev.add_argument("pdf")
    p_rev.add_argument("out_pdf")

    p_flt = sub.add_parser("flatten", help="Flatten all annotations and widgets")
    p_flt.add_argument("pdf")
    p_flt.add_argument("out_pdf")

    p_rmb = sub.add_parser("remove-blanks", help="Remove blank pages (keeping at least 1)")
    p_rmb.add_argument("pdf")
    p_rmb.add_argument("out_pdf")

    p_stm = sub.add_parser("stamp", help="Stamp text label ({page}, {total}) at a corner")
    p_stm.add_argument("pdf")
    p_stm.add_argument("text")
    p_stm.add_argument("out_pdf")
    p_stm.add_argument("--position", default="top-right")

    p_izp = sub.add_parser("images-zip", help="Bundle embedded images into a ZIP archive")
    p_izp.add_argument("pdf")
    p_izp.add_argument("out_zip")
    p_izp.add_argument("--png", action="store_true")

    p_vrf = sub.add_parser("verify", help="Verify PDF catalog, page tree, and xref integrity")
    p_vrf.add_argument("pdf")
    p_vrf.add_argument("--json", action="store_true")

    p_mrg_pad = sub.add_parser("margins", help="Add white padding margins (pt) around vector pages")
    p_mrg_pad.add_argument("pdf")
    p_mrg_pad.add_argument("out_pdf")
    p_mrg_pad.add_argument("--left", type=float, default=18.0)
    p_mrg_pad.add_argument("--top", type=float, default=18.0)
    p_mrg_pad.add_argument("--right", type=float, default=18.0)
    p_mrg_pad.add_argument("--bottom", type=float, default=18.0)

    p_stm_meta = sub.add_parser("strip-meta", help="Clear Info dictionary and XMP metadata")
    p_stm_meta.add_argument("pdf")
    p_stm_meta.add_argument("out_pdf")

    p_emd = sub.add_parser("export-md", help="Export healed text as Markdown page sections")
    p_emd.add_argument("pdf")
    p_emd.add_argument("out_md", nargs="?")

    p_lbl = sub.add_parser("label-rules", help="Inspect raw /PageLabels rule dicts")
    p_lbl.add_argument("pdf")
    p_lbl.add_argument("--json", action="store_true")

    p_pin = sub.add_parser("page-info", help="Report per-page dimensions, orientation, and rotation")
    p_pin.add_argument("pdf")
    p_pin.add_argument("--json", action="store_true")

    p_kws = sub.add_parser("keywords", help="Compute top frequent words across PDF text")
    p_kws.add_argument("pdf")
    p_kws.add_argument("--top", type=int, default=20)
    p_kws.add_argument("--json", action="store_true")

    p_fpg = sub.add_parser("find-pages", help="Find 1-based page numbers matching text/regex")
    p_fpg.add_argument("pdf")
    p_fpg.add_argument("pattern")
    p_fpg.add_argument("--regex", action="store_true")
    p_fpg.add_argument("--case", action="store_true")
    p_fpg.add_argument("--json", action="store_true")

    p_slk = sub.add_parser("strip-links", help="Remove external URI links (or all links)")
    p_slk.add_argument("pdf")
    p_slk.add_argument("out_pdf")
    p_slk.add_argument("--all", action="store_true")

    p_san_a = sub.add_parser("strip-annots", help="Remove all non-widget PDF annotations")
    p_san_a.add_argument("pdf")
    p_san_a.add_argument("out_pdf")

    p_sto = sub.add_parser("strip-toc", help="Clear bookmarks/outline tree")
    p_sto.add_argument("pdf")
    p_sto.add_argument("out_pdf")

    p_fng = sub.add_parser("fingerprint", help="Compute SHA-256 fingerprint, size, and PDF version")
    p_fng.add_argument("pdf")
    p_fng.add_argument("--json", action="store_true")

    p_vrd = sub.add_parser("verify-redact", help="Verify pattern(s) no longer appear in text or metadata")
    p_vrd.add_argument("pdf")
    p_vrd.add_argument("patterns", nargs="+")
    p_vrd.add_argument("--regex", action="store_true")
    p_vrd.add_argument("--case", action="store_true")
    p_vrd.add_argument("--json", action="store_true")

    p_aol = sub.add_parser("audit-outline", help="Audit outline count, depth, and validity")
    p_aol.add_argument("pdf")
    p_aol.add_argument("--json", action="store_true")

    p_idp = sub.add_parser("image-dpis", help="Calculate effective rendered DPI of placed images")
    p_idp.add_argument("pdf")
    p_idp.add_argument("--json", action="store_true")

    p_rtx = sub.add_parser("range-text", help="Extract healed text for 1-based page ranges")
    p_rtx.add_argument("pdf")
    p_rtx.add_argument("ranges")
    p_rtx.add_argument("out_txt", nargs="?")

    p_sum = sub.add_parser("summary", help="Quick single-open summary of a PDF")
    p_sum.add_argument("pdf")
    p_sum.add_argument("--json", action="store_true")

    p_rrg = sub.add_parser("rotate-range", help="Rotate specified 1-based page ranges")
    p_rrg.add_argument("pdf")
    p_rrg.add_argument("ranges")
    p_rrg.add_argument("degrees", type=int)
    p_rrg.add_argument("out_pdf")

    p_drg = sub.add_parser("delete-range", help="Delete pages matching 1-based ranges")
    p_drg.add_argument("pdf")
    p_drg.add_argument("ranges")
    p_drg.add_argument("out_pdf")

    p_elk = sub.add_parser("export-links", help="Export hyperlinks as JSON, Markdown, or CSV")
    p_elk.add_argument("pdf")
    p_elk.add_argument("--fmt", choices=["json", "markdown", "md", "csv"], default="json")

    p_tbl = sub.add_parser("tables-csv", help="Extract detected PDF tables as CSV")
    p_tbl.add_argument("pdf")
    p_tbl.add_argument("out_csv", nargs="?")

    p_mxe = sub.add_parser("meta-export", help="Export PDF metadata dictionary as JSON")
    p_mxe.add_argument("pdf")

    p_afm = sub.add_parser("audit-forms", help="Summarize interactive PDF form fields")
    p_afm.add_argument("pdf")
    p_afm.add_argument("--json", action="store_true")

    p_fcs = sub.add_parser("forms-csv", help="Export interactive PDF form field metadata as CSV")
    p_fcs.add_argument("pdf")

    p_nsz = sub.add_parser("normalize-sizes", help="Scale pages to preset keeping orientation matched")
    p_nsz.add_argument("pdf")
    p_nsz.add_argument("preset", choices=list(PAGE_SIZE_PRESETS.keys()))
    p_nsz.add_argument("out_pdf")

    p_spp = sub.add_parser("split-parts", help="Split PDF into roughly equal contiguous parts")
    p_spp.add_argument("pdf")
    p_spp.add_argument("parts", type=int)
    p_spp.add_argument("out_dir")

    p_fau = sub.add_parser("full-audit", help="Export full combined PDF audit report")
    p_fau.add_argument("pdf")
    p_fau.add_argument("--fmt", choices=["json", "markdown", "md"], default="json")

    p_thl = sub.add_parser("toc-html", help="Export bookmarks/outline as nested HTML markup")
    p_thl.add_argument("pdf")
    p_thl.add_argument("out_html", nargs="?")

    p_tdf = sub.add_parser("text-diff", help="Compute unified text diff between two PDFs")
    p_tdf.add_argument("pdf_a")
    p_tdf.add_argument("pdf_b")
    p_tdf.add_argument("--json", action="store_true")

    p_ntc = sub.add_parser("normalize-toc", help="Repair outline hierarchy, clamp pages, drop blanks")
    p_ntc.add_argument("pdf")
    p_ntc.add_argument("out_pdf")

    p_i2p = sub.add_parser("images-to-pdf", help="Assemble PNG/JPEG images into a multi-page PDF")
    p_i2p.add_argument("out_pdf")
    p_i2p.add_argument("images", nargs="+")
    p_i2p.add_argument("--preset", choices=list(PAGE_SIZE_PRESETS.keys()))

    p_csh = sub.add_parser("contact-sheet", help="Generate printable thumbnail contact sheet PDF")
    p_csh.add_argument("pdf")
    p_csh.add_argument("out_pdf")
    p_csh.add_argument("--cols", type=int, default=3)
    p_csh.add_argument("--rows", type=int, default=3)
    p_csh.add_argument("--preset", choices=list(PAGE_SIZE_PRESETS.keys()), default="A4")

    p_pjl = sub.add_parser("pages-jsonl", help="Export per-page healed text records as JSONL")
    p_pjl.add_argument("pdf")
    p_pjl.add_argument("out_jsonl", nargs="?")

    p_clc = sub.add_parser("classify-colors", help="Classify pages as color, grayscale, or blank")
    p_clc.add_argument("pdf")
    p_clc.add_argument("--json", action="store_true")

    p_lkh = sub.add_parser("links-html", help="Export hyperlinks as sanitized HTML markup")
    p_lkh.add_argument("pdf")
    p_lkh.add_argument("out_html", nargs="?")

    p_fdp = sub.add_parser("find-dups", help="Detect identical/duplicate pages")
    p_fdp.add_argument("pdf")
    p_fdp.add_argument("--json", action="store_true")

    p_rdp = sub.add_parser("remove-dups", help="Remove duplicate pages keeping first occurrence")
    p_rdp.add_argument("pdf")
    p_rdp.add_argument("out_pdf")

    p_ptx = sub.add_parser("page-text", help="Extract healed text for a single 1-based page number")
    p_ptx.add_argument("pdf")
    p_ptx.add_argument("page", type=int)

    p_cmp_m = sub.add_parser("count-matches", help="Count text or regex matches per page")
    p_cmp_m.add_argument("pdf")
    p_cmp_m.add_argument("pattern")
    p_cmp_m.add_argument("--regex", action="store_true")
    p_cmp_m.add_argument("--case", action="store_true")
    p_cmp_m.add_argument("--json", action="store_true")

    p_smd = sub.add_parser("summary-md", help="Export concise Markdown summary card for a PDF")
    p_smd.add_argument("pdf")
    p_smd.add_argument("out_md", nargs="?")

    p_soe = sub.add_parser("split-odd-even", help="Split PDF into odd-page and even-page PDFs")
    p_soe.add_argument("pdf")
    p_soe.add_argument("out_dir")

    p_cpp = sub.add_parser("crop-percent", help="Crop margins by percentage (0..40) per side")
    p_cpp.add_argument("pdf")
    p_cpp.add_argument("out_pdf")
    p_cpp.add_argument("--percent", type=float, default=5.0)

    p_tcs = sub.add_parser("toc-csv", help="Export bookmarks/outline entries as CSV")
    p_tcs.add_argument("pdf")
    p_tcs.add_argument("out_csv", nargs="?")

    p_pby = sub.add_parser("page-bytes", help="Audit per-page content stream sizes and image counts")
    p_pby.add_argument("pdf")
    p_pby.add_argument("--json", action="store_true")

    p_blj = sub.add_parser("blocks-json", help="Export per-page healed text blocks with bboxes as JSON")
    p_blj.add_argument("pdf")
    p_blj.add_argument("out_json", nargs="?")

    p_alb = sub.add_parser("audit-labels", help="Audit logical page labels for duplicates")
    p_alb.add_argument("pdf")
    p_alb.add_argument("--json", action="store_true")

    p_ntp = sub.add_parser("new-template", help="Generate blank, lined, or grid template PDF")
    p_ntp.add_argument("out_pdf")
    p_ntp.add_argument("--kind", choices=["blank", "lined", "grid"], default="blank")
    p_ntp.add_argument("--pages", type=int, default=1)
    p_ntp.add_argument("--preset", choices=list(PAGE_SIZE_PRESETS.keys()), default="A4")

    p_snp = sub.add_parser("search-snippets", help="Search text/regex and emit context snippets")
    p_snp.add_argument("pdf")
    p_snp.add_argument("pattern")
    p_snp.add_argument("--regex", action="store_true")
    p_snp.add_argument("--case", action="store_true")
    p_snp.add_argument("--json", action="store_true")

    p_pzp = sub.add_parser("pages-zip", help="Render PDF pages as PNG/JPEG images in a ZIP archive")
    p_pzp.add_argument("pdf")
    p_pzp.add_argument("out_zip")
    p_pzp.add_argument("--dpi", type=int, default=120)
    p_pzp.add_argument("--fmt", choices=["png", "jpeg", "jpg"], default="png")

    p_pwd = sub.add_parser("page-words", help="Compute per-page word, char, and line counts")
    p_pwd.add_argument("pdf")
    p_pwd.add_argument("--json", action="store_true")

    p_mmd = sub.add_parser("meta-md", help="Export PDF metadata pairs as a Markdown table")
    p_mmd.add_argument("pdf")
    p_mmd.add_argument("out_md", nargs="?")

    p_rop = sub.add_parser("reorder-pages", help="Reorder/subset pages from a 1-based sequence")
    p_rop.add_argument("pdf")
    p_rop.add_argument("sequence")
    p_rop.add_argument("out_pdf")

    p_stc = sub.add_parser("shift-toc", help="Shift bookmark target page numbers by a signed offset")
    p_stc.add_argument("pdf")
    p_stc.add_argument("offset", type=int)
    p_stc.add_argument("out_pdf")

    p_fsc = sub.add_parser("forms-schema", help="Export interactive form widget schema as JSON")
    p_fsc.add_argument("pdf")
    p_fsc.add_argument("out_json", nargs="?")

    p_lfm = sub.add_parser("lock-forms", help="Mark all interactive form widgets read-only")
    p_lfm.add_argument("pdf")
    p_lfm.add_argument("out_pdf")

    p_htl = sub.add_parser("head-tail", help="Extract first N ('head') or last N ('tail') pages")
    p_htl.add_argument("pdf")
    p_htl.add_argument("count", type=int)
    p_htl.add_argument("out_pdf")
    p_htl.add_argument("--mode", choices=["head", "tail"], default="head")

    p_tds = sub.add_parser("text-density", help="Audit chars per page and sparse pages")
    p_tds.add_argument("pdf")
    p_tds.add_argument("--threshold", type=int, default=50)
    p_tds.add_argument("--json", action="store_true")

    p_sjs = sub.add_parser("strip-js", help="Strip /JavaScript, /JS, /OpenAction, and /AA keys")
    p_sjs.add_argument("pdf")
    p_sjs.add_argument("out_pdf")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cmd = args.command

    if cmd == "inspect":
        raw = _read_bytes(args.pdf)
        info = {
            "path": args.pdf,
            "metadata": get_metadata(raw),
            "security": inspect_security(raw),
            "attachments": len(list_attachments(raw)),
            "signatures": len(inspect_digital_signatures(raw)),
        }
        if args.json:
            print(json.dumps(info, indent=2))
        else:
            print(f"{args.pdf}: {info['metadata']['pageCount']} page(s), encrypted={info['security']['is_encrypted']}")
        return 0

    if cmd == "search":
        raw = _read_bytes(args.pdf)
        eng = PDFDocumentEngine(raw)
        try:
            hits = eng.search_text(args.query)
        finally:
            eng.close()
        payload = [{"page": h.page_idx + 1, "rect": list(h.rect)} for h in hits]
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"{len(payload)} match(es)")
        return 0

    if cmd == "split":
        raw = _read_bytes(args.pdf)
        parts = split_pdf_by_ranges(raw, args.ranges, os.path.basename(args.pdf))
        os.makedirs(args.out_dir, exist_ok=True)
        for fname, part_bytes in parts:
            write_bytes_atomic(os.path.join(args.out_dir, fname), part_bytes)
        return 0

    if cmd == "merge":
        merged = merge_pdfs([_read_bytes(p) for p in args.inputs])
        write_bytes_atomic(args.out_pdf, merged)
        return 0

    if cmd == "rotate":
        raw = _read_bytes(args.pdf)
        eng = PDFDocumentEngine(raw)
        try:
            count = eng.page_count
        finally:
            eng.close()
        ops = [PageOp(original_index=i, rotation_delta=args.degrees) for i in range(count)]
        write_bytes_atomic(args.out_pdf, organize_pages(raw, ops))
        return 0

    if cmd == "watermark":
        raw = _read_bytes(args.pdf)
        out = apply_watermark(raw, args.text, angle=args.angle, opacity=args.opacity)
        write_bytes_atomic(args.out_pdf, out)
        return 0

    if cmd == "bates":
        raw = _read_bytes(args.pdf)
        out = apply_bates_numbering(raw, fmt=args.fmt, prefix=args.prefix, start_number=args.start)
        write_bytes_atomic(args.out_pdf, out)
        return 0

    if cmd == "sanitize":
        out, _counts = sanitize_pdf(_read_bytes(args.pdf))
        write_bytes_atomic(args.out_pdf, out)
        return 0

    if cmd == "optimize":
        out, _orig, _opt = optimize_pdf(_read_bytes(args.pdf), image_dpi=args.dpi, jpeg_quality=args.quality)
        write_bytes_atomic(args.out_pdf, out)
        return 0

    if cmd == "export-text":
        txt = extract_clean_text(_read_bytes(args.pdf))
        if args.out_txt:
            write_bytes_atomic(args.out_txt, txt.encode("utf-8"))
        else:
            print(txt)
        return 0

    if cmd == "export-images":
        fmt_val = (args.fmt or "").strip().lower()
        if fmt_val not in ("png", "jpg", "jpeg"):
            raise ValueError(f"Unsupported export image format: {args.fmt!r}. Use 'png', 'jpg', or 'jpeg'.")
        if args.dpi < 1:
            raise ValueError("Export DPI must be 1 or greater.")
        raw = _read_bytes(args.pdf)
        eng = PDFDocumentEngine(raw)
        try:
            count = eng.page_count
        finally:
            eng.close()
        os.makedirs(args.out_dir, exist_ok=True)
        for i in range(count):
            img = export_page_image(raw, i, dpi=args.dpi, fmt=fmt_val)
            write_bytes_atomic(os.path.join(args.out_dir, f"page_{i + 1}.{fmt_val}"), img)
        return 0

    if cmd == "metadata":
        raw = _read_bytes(args.pdf)
        updates = {
            k: v
            for k, v in (
                ("title", args.title),
                ("author", args.author),
                ("subject", args.subject),
                ("keywords", args.keywords),
            )
            if v is not None
        }
        if updates:
            out_path = args.out_pdf or args.pdf
            raw = update_metadata(raw, updates)
            write_bytes_atomic(out_path, raw)
        meta = get_metadata(raw)
        print(json.dumps(meta, indent=2) if args.json else meta)
        return 0

    if cmd == "compare":
        rep = compare_pdfs(_read_bytes(args.pdf_a), _read_bytes(args.pdf_b))
        human_pages = [p + 1 for p in rep["changed_pages"]]
        print(json.dumps(rep, indent=2) if args.json else f"Changed pages: {human_pages}")
        return 0

    if cmd == "redact":
        out, hits = search_and_redact_pdf(
            _read_bytes(args.pdf), args.pattern, is_regex=args.regex, case_sensitive=args.case
        )
        write_bytes_atomic(args.out_pdf, out)
        print(f"Redacted {hits} match(es)")
        return 0

    if cmd == "security":
        info = inspect_security(_read_bytes(args.pdf), password=args.password)
        print(json.dumps(info, indent=2) if args.json else info)
        return 0

    if cmd == "signatures":
        sigs = inspect_digital_signatures(_read_bytes(args.pdf))
        print(json.dumps(sigs, indent=2) if args.json else f"{len(sigs)} signature field(s)")
        return 0

    if cmd == "unlock":
        write_bytes_atomic(args.out_pdf, unlock_pdf(_read_bytes(args.pdf), args.password))
        return 0

    if cmd == "crop":
        out = crop_pages(
            _read_bytes(args.pdf),
            left=args.left,
            top=args.top,
            right=args.right,
            bottom=args.bottom,
        )
        write_bytes_atomic(args.out_pdf, out)
        return 0

    if cmd == "resize":
        tw, th = PAGE_SIZE_PRESETS[args.preset]
        write_bytes_atomic(args.out_pdf, resize_pages(_read_bytes(args.pdf), tw, th))
        return 0

    if cmd == "impose":
        write_bytes_atomic(args.out_pdf, impose_pages(_read_bytes(args.pdf), args.mode))
        return 0

    if cmd == "ocr-detect":
        pages = detect_image_only_pages(_read_bytes(args.pdf))
        print(json.dumps([p + 1 for p in pages]) if args.json else f"Scanned pages: {[p + 1 for p in pages]}")
        return 0

    if cmd == "fonts":
        fonts = audit_pdf_fonts(_read_bytes(args.pdf))
        print(json.dumps(fonts, indent=2) if args.json else f"{len(fonts)} font(s)")
        return 0

    if cmd == "images":
        imgs = list_embedded_images(_read_bytes(args.pdf))
        print(json.dumps(imgs, indent=2) if args.json else f"{len(imgs)} embedded image(s)")
        return 0

    if cmd == "links":
        links = list_links(_read_bytes(args.pdf))
        print(json.dumps(links, indent=2) if args.json else f"{len(links)} link(s)")
        return 0

    if cmd == "annots":
        print(export_annotations_summary(_read_bytes(args.pdf), fmt=args.fmt))
        return 0

    if cmd == "toc-export":
        raw = _read_bytes(args.pdf)
        print(export_toc_markdown(raw) if args.fmt in ("markdown", "md") else export_toc_json(raw))
        return 0

    if cmd == "auto-toc":
        toc = auto_generate_toc(_read_bytes(args.pdf))
        payload = [{"level": e[0], "title": e[1], "page": e[2]} for e in toc]
        print(json.dumps(payload, indent=2) if args.json else f"{len(payload)} heading(s)")
        return 0

    if cmd == "preflight":
        rep = run_pdf_preflight(_read_bytes(args.pdf))
        print(json.dumps(rep, indent=2) if args.json else f"{rep['warnings']} warning(s)")
        return 0

    if cmd == "stats":
        st = compute_document_stats(_read_bytes(args.pdf))
        print(json.dumps(st, indent=2) if args.json else f"{st['words']} word(s), {st['page_count']} page(s)")
        return 0

    if cmd == "blank-pages":
        pages = detect_blank_pages(_read_bytes(args.pdf))
        print(json.dumps([p + 1 for p in pages]) if args.json else f"Blank pages: {[p + 1 for p in pages]}")
        return 0

    if cmd == "burst":
        parts = burst_pdf_pages(_read_bytes(args.pdf), os.path.basename(args.pdf))
        os.makedirs(args.out_dir, exist_ok=True)
        for fname, data in parts:
            write_bytes_atomic(os.path.join(args.out_dir, fname), data)
        return 0

    if cmd == "interleave":
        merged = interleave_pdfs(
            _read_bytes(args.odd_pdf), _read_bytes(args.even_pdf), reverse_even=args.reverse_even
        )
        write_bytes_atomic(args.out_pdf, merged)
        return 0

    if cmd == "grayscale":
        write_bytes_atomic(args.out_pdf, convert_pdf_grayscale(_read_bytes(args.pdf), dpi=args.dpi))
        return 0

    if cmd == "reverse":
        write_bytes_atomic(args.out_pdf, reverse_pdf_pages(_read_bytes(args.pdf)))
        return 0

    if cmd == "flatten":
        write_bytes_atomic(args.out_pdf, flatten_pdf_all(_read_bytes(args.pdf)))
        return 0

    if cmd == "remove-blanks":
        out, removed = remove_blank_pages(_read_bytes(args.pdf))
        write_bytes_atomic(args.out_pdf, out)
        print(f"Removed {removed} blank page(s)")
        return 0

    if cmd == "stamp":
        write_bytes_atomic(args.out_pdf, stamp_pages_text(_read_bytes(args.pdf), args.text, position=args.position))
        return 0

    if cmd == "images-zip":
        zbytes, cnt = export_images_zip(_read_bytes(args.pdf), as_png=args.png)
        write_bytes_atomic(args.out_zip, zbytes)
        print(f"Exported {cnt} image(s)")
        return 0

    if cmd == "verify":
        rep = verify_pdf_integrity(_read_bytes(args.pdf))
        print(json.dumps(rep, indent=2) if args.json else f"ok={rep['ok']} pages={rep['page_count']}")
        return 0

    if cmd == "margins":
        out = add_page_margins(
            _read_bytes(args.pdf),
            left=args.left,
            top=args.top,
            right=args.right,
            bottom=args.bottom,
        )
        write_bytes_atomic(args.out_pdf, out)
        return 0

    if cmd == "strip-meta":
        write_bytes_atomic(args.out_pdf, strip_pdf_metadata(_read_bytes(args.pdf)))
        return 0

    if cmd == "export-md":
        md = export_text_markdown(_read_bytes(args.pdf))
        if args.out_md:
            write_bytes_atomic(args.out_md, md.encode("utf-8"))
        else:
            print(md)
        return 0

    if cmd == "label-rules":
        rules = get_page_label_rules(_read_bytes(args.pdf))
        print(json.dumps(rules, indent=2) if args.json else f"{len(rules)} rule(s)")
        return 0

    if cmd == "page-info":
        pages = get_page_dimensions_report(_read_bytes(args.pdf))
        print(json.dumps(pages, indent=2) if args.json else f"{len(pages)} page(s)")
        return 0

    if cmd == "keywords":
        rows = compute_keyword_counts(_read_bytes(args.pdf), top_n=args.top)
        print(json.dumps(rows, indent=2) if args.json else f"{len(rows)} keyword(s)")
        return 0

    if cmd == "find-pages":
        idxs = find_pages_matching(
            _read_bytes(args.pdf), args.pattern, is_regex=args.regex, case_sensitive=args.case
        )
        one_based = [i + 1 for i in idxs]
        print(json.dumps(one_based) if args.json else f"Matching pages: {one_based}")
        return 0

    if cmd == "strip-links":
        out, removed = strip_pdf_links(_read_bytes(args.pdf), external_only=not args.all)
        write_bytes_atomic(args.out_pdf, out)
        print(f"Removed {removed} link(s)")
        return 0

    if cmd == "strip-annots":
        out, removed = strip_pdf_annotations(_read_bytes(args.pdf))
        write_bytes_atomic(args.out_pdf, out)
        print(f"Removed {removed} annotation(s)")
        return 0

    if cmd == "strip-toc":
        out, removed = strip_pdf_outline(_read_bytes(args.pdf))
        write_bytes_atomic(args.out_pdf, out)
        print(f"Removed {removed} bookmark(s)")
        return 0

    if cmd == "fingerprint":
        fp = compute_pdf_fingerprint(_read_bytes(args.pdf))
        print(json.dumps(fp, indent=2) if args.json else f"{fp['sha256_short']} PDF-{fp['version']} ({fp['bytes']} B)")
        return 0

    if cmd == "verify-redact":
        rep = verify_redactions_absent(
            _read_bytes(args.pdf), args.patterns, is_regex=args.regex, case_sensitive=args.case
        )
        print(json.dumps(rep, indent=2) if args.json else f"clean={rep['clean']} leaks={len(rep['leaks'])}")
        return 0

    if cmd == "audit-outline":
        rep = audit_pdf_outline(_read_bytes(args.pdf))
        print(json.dumps(rep, indent=2) if args.json else f"count={rep['count']} depth={rep['max_depth']} healthy={rep['healthy']}")
        return 0

    if cmd == "image-dpis":
        items = audit_image_dpis(_read_bytes(args.pdf))
        print(json.dumps(items, indent=2) if args.json else f"{len(items)} image placement(s)")
        return 0

    if cmd == "range-text":
        txt = export_page_range_text(_read_bytes(args.pdf), args.ranges)
        if args.out_txt:
            write_bytes_atomic(args.out_txt, txt.encode("utf-8"))
        else:
            print(txt)
        return 0

    if cmd == "summary":
        s = summarize_pdf_quick(_read_bytes(args.pdf))
        print(json.dumps(s, indent=2) if args.json else f"{s['page_count']} page(s), PDF-{s['version']}, {s['bytes']} B")
        return 0

    if cmd == "rotate-range":
        write_bytes_atomic(args.out_pdf, rotate_pages_by_range(_read_bytes(args.pdf), args.ranges, args.degrees))
        return 0

    if cmd == "delete-range":
        out, deleted = delete_pages_by_range(_read_bytes(args.pdf), args.ranges)
        write_bytes_atomic(args.out_pdf, out)
        print(f"Deleted {deleted} page(s)")
        return 0

    if cmd == "export-links":
        print(export_links_report(_read_bytes(args.pdf), fmt=args.fmt))
        return 0

    if cmd == "tables-csv":
        csv_txt, cnt = export_page_tables_csv(_read_bytes(args.pdf))
        if args.out_csv:
            write_bytes_atomic(args.out_csv, csv_txt.encode("utf-8"))
        else:
            print(csv_txt)
        return 0

    if cmd == "meta-export":
        print(export_metadata_json(_read_bytes(args.pdf)))
        return 0

    if cmd == "audit-forms":
        rep = audit_form_fields(_read_bytes(args.pdf))
        print(
            json.dumps(rep, indent=2)
            if args.json
            else f"total={rep['total_fields']} required={rep['required_count']} missing={len(rep['missing_required'])}"
        )
        return 0

    if cmd == "forms-csv":
        print(export_form_summary_csv(_read_bytes(args.pdf)), end="")
        return 0

    if cmd == "normalize-sizes":
        write_bytes_atomic(args.out_pdf, normalize_page_sizes(_read_bytes(args.pdf), preset=args.preset))
        return 0

    if cmd == "split-parts":
        chunks = split_pdf_into_n_parts(_read_bytes(args.pdf), args.parts, base_name=os.path.basename(args.pdf))
        os.makedirs(args.out_dir, exist_ok=True)
        for fname, data in chunks:
            write_bytes_atomic(os.path.join(args.out_dir, fname), data)
        print(f"Wrote {len(chunks)} part(s)")
        return 0

    if cmd == "full-audit":
        print(export_full_audit_report(_read_bytes(args.pdf), fmt=args.fmt))
        return 0

    if cmd == "toc-html":
        html_txt = export_toc_html(_read_bytes(args.pdf))
        if args.out_html:
            write_bytes_atomic(args.out_html, html_txt.encode("utf-8"))
        else:
            print(html_txt, end="")
        return 0

    if cmd == "text-diff":
        rep = diff_pdf_text(
            _read_bytes(args.pdf_a),
            _read_bytes(args.pdf_b),
            fromfile=os.path.basename(args.pdf_a),
            tofile=os.path.basename(args.pdf_b),
        )
        print(json.dumps(rep, indent=2) if args.json else rep["diff"])
        return 0

    if cmd == "normalize-toc":
        out, stats = normalize_outline_hierarchy(_read_bytes(args.pdf))
        write_bytes_atomic(args.out_pdf, out)
        print(f"Normalized {stats['final_count']} bookmark(s)")
        return 0

    if cmd == "images-to-pdf":
        bufs = [_read_bytes(p) for p in args.images]
        write_bytes_atomic(args.out_pdf, images_to_pdf(bufs, preset=args.preset))
        return 0

    if cmd == "contact-sheet":
        write_bytes_atomic(
            args.out_pdf,
            build_contact_sheet_pdf(_read_bytes(args.pdf), cols=args.cols, rows=args.rows, preset=args.preset),
        )
        return 0

    if cmd == "pages-jsonl":
        payload = export_pages_jsonl(_read_bytes(args.pdf))
        if args.out_jsonl:
            write_bytes_atomic(args.out_jsonl, payload.encode("utf-8"))
        else:
            print(payload, end="")
        return 0

    if cmd == "classify-colors":
        rep = classify_page_colors(_read_bytes(args.pdf))
        print(
            json.dumps(rep, indent=2)
            if args.json
            else f"color={len(rep['color_pages'])} grayscale={len(rep['grayscale_pages'])} blank={len(rep['blank_pages'])}"
        )
        return 0

    if cmd == "links-html":
        html_txt = export_links_html(_read_bytes(args.pdf))
        if args.out_html:
            write_bytes_atomic(args.out_html, html_txt.encode("utf-8"))
        else:
            print(html_txt, end="")
        return 0

    if cmd == "find-dups":
        groups = find_duplicate_pages(_read_bytes(args.pdf))
        print(json.dumps({"group_count": len(groups), "groups": groups}, indent=2) if args.json else f"{len(groups)} group(s)")
        return 0

    if cmd == "remove-dups":
        out, removed = remove_duplicate_pages(_read_bytes(args.pdf))
        write_bytes_atomic(args.out_pdf, out)
        print(f"Removed {removed} duplicate page(s)")
        return 0

    if cmd == "page-text":
        print(extract_page_text(_read_bytes(args.pdf), args.page))
        return 0

    if cmd == "count-matches":
        rep = count_matches_per_page(
            _read_bytes(args.pdf), args.pattern, is_regex=args.regex, case_sensitive=args.case
        )
        print(json.dumps(rep, indent=2) if args.json else f"total={rep['total']} pages={len(rep['pages'])}")
        return 0

    if cmd == "summary-md":
        md_txt = export_summary_markdown(_read_bytes(args.pdf), name=os.path.basename(args.pdf))
        if args.out_md:
            write_bytes_atomic(args.out_md, md_txt.encode("utf-8"))
        else:
            print(md_txt, end="")
        return 0

    if cmd == "split-odd-even":
        stem = os.path.splitext(os.path.basename(args.pdf))[0] or "document"
        odd_b, even_b = split_pdf_odd_even(_read_bytes(args.pdf))
        os.makedirs(args.out_dir, exist_ok=True)
        write_bytes_atomic(os.path.join(args.out_dir, f"{stem}_odd.pdf"), odd_b)
        cnt = 1
        if even_b is not None:
            write_bytes_atomic(os.path.join(args.out_dir, f"{stem}_even.pdf"), even_b)
            cnt = 2
        print(f"Wrote {cnt} file(s)")
        return 0

    if cmd == "crop-percent":
        p = args.percent
        write_bytes_atomic(
            args.out_pdf,
            crop_pages_by_percent(_read_bytes(args.pdf), left_pct=p, top_pct=p, right_pct=p, bottom_pct=p),
        )
        return 0

    if cmd == "toc-csv":
        csv_txt = export_toc_csv(_read_bytes(args.pdf))
        if args.out_csv:
            write_bytes_atomic(args.out_csv, csv_txt.encode("utf-8"))
        else:
            print(csv_txt, end="")
        return 0

    if cmd == "page-bytes":
        rep = audit_page_sizes_bytes(_read_bytes(args.pdf))
        print(
            json.dumps(rep, indent=2)
            if args.json
            else f"heaviest={rep['heaviest_page']} total={rep['total_content_bytes']} B"
        )
        return 0

    if cmd == "blocks-json":
        js_txt = export_text_blocks_json(_read_bytes(args.pdf))
        if args.out_json:
            write_bytes_atomic(args.out_json, js_txt.encode("utf-8"))
        else:
            print(js_txt)
        return 0

    if cmd == "audit-labels":
        rep = audit_page_labels(_read_bytes(args.pdf))
        print(
            json.dumps(rep, indent=2)
            if args.json
            else f"healthy={rep['healthy']} duplicates={len(rep['duplicates'])}"
        )
        return 0

    if cmd == "new-template":
        write_bytes_atomic(args.out_pdf, create_template_pdf(kind=args.kind, pages=args.pages, preset=args.preset))
        return 0

    if cmd == "search-snippets":
        hits = search_text_snippets(
            _read_bytes(args.pdf), args.pattern, is_regex=args.regex, case_sensitive=args.case
        )
        print(json.dumps({"count": len(hits), "hits": hits}, indent=2) if args.json else f"{len(hits)} snippet(s)")
        return 0

    if cmd == "pages-zip":
        zbytes, cnt = export_pages_as_images_zip(
            _read_bytes(args.pdf), dpi=args.dpi, fmt=args.fmt, base_name=os.path.basename(args.pdf)
        )
        write_bytes_atomic(args.out_zip, zbytes)
        print(f"Wrote {cnt} page image(s)")
        return 0

    if cmd == "page-words":
        rep = get_page_word_counts(_read_bytes(args.pdf))
        print(json.dumps(rep, indent=2) if args.json else f"pages={rep['page_count']} words={rep['total_words']}")
        return 0

    if cmd == "meta-md":
        md_txt = export_metadata_markdown(_read_bytes(args.pdf))
        if args.out_md:
            write_bytes_atomic(args.out_md, md_txt.encode("utf-8"))
        else:
            print(md_txt, end="")
        return 0

    if cmd == "reorder-pages":
        write_bytes_atomic(args.out_pdf, reorder_pages_by_list(_read_bytes(args.pdf), args.sequence))
        return 0

    if cmd == "shift-toc":
        out, shifted = shift_outline_pages(_read_bytes(args.pdf), args.offset)
        write_bytes_atomic(args.out_pdf, out)
        print(f"Shifted {shifted} bookmark(s)")
        return 0

    if cmd == "forms-schema":
        js_txt = export_form_fields_json(_read_bytes(args.pdf))
        if args.out_json:
            write_bytes_atomic(args.out_json, js_txt.encode("utf-8"))
        else:
            print(js_txt)
        return 0

    if cmd == "lock-forms":
        out, locked = lock_form_fields(_read_bytes(args.pdf))
        write_bytes_atomic(args.out_pdf, out)
        print(f"Locked {locked} field(s)")
        return 0

    if cmd == "head-tail":
        write_bytes_atomic(args.out_pdf, extract_head_tail_pages(_read_bytes(args.pdf), args.count, mode=args.mode))
        return 0

    if cmd == "text-density":
        rep = audit_text_density(_read_bytes(args.pdf), low_char_threshold=args.threshold)
        print(
            json.dumps(rep, indent=2)
            if args.json
            else f"avg={rep['avg_chars_per_page']} low_pages={rep['low_density_pages']}"
        )
        return 0

    if cmd == "strip-js":
        out, removed = strip_pdf_javascript(_read_bytes(args.pdf))
        write_bytes_atomic(args.out_pdf, out)
        print(f"Stripped {removed} action key(s)")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
