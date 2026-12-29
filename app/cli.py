"""Headless CLI for Personal PDF Suite (python -m app.cli) — zero Qt dependency."""

from __future__ import annotations

import argparse
import json
import os
import sys

from app.core.document_ops import (
    PageOp,
    apply_bates_numbering,
    apply_watermark,
    export_page_image,
    extract_clean_text,
    get_metadata,
    inspect_digital_signatures,
    inspect_security,
    list_attachments,
    merge_pdfs,
    optimize_pdf,
    organize_pages,
    sanitize_pdf,
    split_pdf_by_ranges,
    update_metadata,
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
        hits = eng.search_text(args.query)
        payload = [{"page": h.page_idx + 1, "rect": list(h.rect)} for h in hits]
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"{len(payload)} match(es)")
        return 0

    if cmd == "split":
        raw = _read_bytes(args.pdf)
        os.makedirs(args.out_dir, exist_ok=True)
        for fname, part_bytes in split_pdf_by_ranges(raw, args.ranges, os.path.basename(args.pdf)):
            write_bytes_atomic(os.path.join(args.out_dir, fname), part_bytes)
        return 0

    if cmd == "merge":
        merged = merge_pdfs([_read_bytes(p) for p in args.inputs])
        write_bytes_atomic(args.out_pdf, merged)
        return 0

    if cmd == "rotate":
        raw = _read_bytes(args.pdf)
        eng = PDFDocumentEngine(raw)
        ops = [PageOp(original_index=i, rotation_delta=args.degrees) for i in range(eng.page_count)]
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
        os.makedirs(args.out_dir, exist_ok=True)
        for i in range(eng.page_count):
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

    return 1


if __name__ == "__main__":
    sys.exit(main())
