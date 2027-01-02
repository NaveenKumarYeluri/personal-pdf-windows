# Personal PDF Suite — Feature Milestones (PdfCraft Reference)

Reference repository: [storytold/pdfcraft](https://github.com/storytold/pdfcraft) (pure-Rust, offline-first PDF workbench).

> **Workflow Rule (AI & contributors):** Starting now, every new `feat(...)` task must be pulled from the open **`MS-XXX`** items in this document. When completing an item:
> 1. Change `[ ]` to `[x]` and append the exact local commit hash (e.g. ``(`abc1234`)``).
> 2. Mirror the completed commit into `Added Features (Recent Commits)` in [BACKLOG.md](BACKLOG.md).
> 3. Keep bug fixes tracked in [BACKLOG.md](BACKLOG.md) under `Open Bugs` / `Fixed Bugs`.

---

## Parity Baseline (Already Implemented)

Do **not** re-implement these PdfCraft capabilities; they already exist in Personal PDF Suite:
- Multi-tab PDF viewer, recent files, reopen closed tab, reload from disk, light/dark UI theme & accent colors
- Zoom controls, page navigation, full-text search, vector Find & Replace (`Ctrl+F` / `Ctrl+H` / `F3`)
- Organize Pages visual grid (reorder, rotate, duplicate, blank page, reverse, extract, delete)
- Split (by ranges / every N pages), Merge (with outline preservation), Bates/Header/Footer OCG numbering
- Annotations & markup: freehand ink/highlighter, shapes (rect/ellipse/line/arrow), text highlight/underline/strikethrough, sticky notes (rich text, color, lock), text boxes, stamps, watermarks
- Local Fill & Sign: draw/type/upload signatures with paper background removal and saved signature reuse
- Interactive PDF form filling, link navigation, and form flattening
- True MuPDF redaction boxes, whiteout boxes, AES-256 encryption, metadata editing, print preview & PDF output
- In-place vector text editing, downward reflow, and continuous Word-Flow document editing
- Ligature / broken ToUnicode CMap text healing and clean reading-order text export

## Out of Scope (Matching PdfCraft's Local-First Philosophy)

- Cloud accounts, telemetry, analytics, or online sync
- Cloud e-signature request workflows / shared cloud review servers
- Cloud-only AI assistants (any automation/MCP integration stays strictly local and opt-in)
- WebAssembly / browser port (this repo targets native Windows desktop via Python + PySide6 + PyMuPDF)

---

## M1 — Navigation, Reading Modes & Command Palette

- [x] **MS-001** **Command Palette (`Ctrl+K`)** (`f5f89f7`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Fuzzy-search and execute any tool, mode switch, dialog, or menu command from the keyboard.
- [x] **MS-002** **Two-Up / Spread View Mode** (`ade280b`) — `app/ui/main_window.py`
  Side-by-side two-page viewing with optional Cover Page offset toggle (persisted via `QSettings`).
- [x] **MS-003** **Dark-Page / Inverted Reading Mode** (`6305d1c`) — `app/ui/page_widget.py`, `app/ui/main_window.py`
  Toggleable page-content color inversion for comfortable night reading, independent of the app UI theme.
- [x] **MS-004** **Page Labels Support** (`017e6dc`) — `app/core/pdf_engine.py`, `app/ui/ribbon.py`, `app/ui/sidebar.py`
  Parse and display logical PDF page labels (e.g., `i, ii, 1, 2, A-1`) alongside physical page numbers in navigation, sidebar thumbnails, and ribbon tooltip.
- [x] **MS-005** **Page Fit Mode Persistence** (`0197609`) — `app/ui/main_window.py`
  One-click `Fit Width`, `Fit Page`, and `Actual Size (100%)` modes synced across window resizes and saved in preferences.

## M2 — Document Layers, Attachments & Safe Saving

- [x] **MS-006** **Layers (Optional Content / OCG) Sidebar Panel** (`40282c5`) — `app/core/pdf_engine.py`, `app/ui/sidebar.py`
  List PDF Optional Content Groups, toggle layer visibility on/off, and re-render pages immediately.
- [x] **MS-007** **Embedded File Attachments Panel** (`dde44e1`) — `app/core/document_ops.py`, `app/ui/dialogs.py`, `app/ui/main_window.py`
  Inspect, extract/save, add, and delete embedded files stored inside a PDF.
- [x] **MS-008** **Sanitize Document Dialog** (`c6605e4`) — `app/core/document_ops.py`, `app/ui/dialogs.py`, `app/ui/main_window.py`
  Selectively strip metadata, JavaScript actions, embedded attachments, and optional annotations with garbage-collected rewrite.
- [x] **MS-009** **Incremental (Fearless) Save Mode** (`2746f34`) — `app/core/pdf_engine.py`, `app/ui/main_window.py`
  Support appending changes (`saveIncr()`) so original raw bytes remain untouched when safe, falling back cleanly when full rewrite is required.
- [x] **MS-010** **Optimize / Compress PDF Dialog** (`ee96aad`) — `app/core/document_ops.py`, `app/ui/dialogs.py`, `app/ui/main_window.py`
  Downsample oversized embedded images, apply deflate + garbage collection (`garbage=4`), and preview before/after byte size.

## M3 — Review, Threaded Comments & Outlines

- [x] **MS-011** **Threaded Comment Replies** (`acf6c82`) — `app/core/models.py`, `app/ui/dialogs.py`, `app/ui/sidebar.py`
  Add reply threads to sticky notes with author/timestamp metadata, displayed nested in the note dialog and Notes sidebar.
- [x] **MS-012** **Review Status & Notes Filtering** (`5cd9dea`) — `app/core/models.py`, `app/ui/dialogs.py`, `app/ui/sidebar.py`
  Assign annotation review states (`None`, `Accepted`, `Rejected`, `Cancelled`, `Completed`) and filter the Notes tab by type, author, or status.
- [x] **MS-013** **Explicit Annotation Appearance Streams (`/AP`)** (`9542b9e`) — `app/core/pdf_engine.py`
  Write explicit appearance streams when exporting highlights, ink, shapes, stamps, and notes for faithful rendering in Acrobat/Chrome/Preview.
- [x] **MS-014** **Full Bookmark / Outline Tree Editor** (`40f0e0e`) — `app/core/document_ops.py`, `app/ui/dialogs.py`, `app/ui/main_window.py`
  Create nested child bookmarks, indent/outdent hierarchy, reorder items, and edit target page/destination.

## M4 — Page Geometry & Print Production

- [x] **MS-015** **Crop Pages Tool** (`8eec449`) — `app/core/document_ops.py`, `app/ui/dialogs.py`, `app/ui/main_window.py`
  Numeric margin crop dialog with Apply to Current/Range/All and Reset CropBox.
- [x] **MS-016** **Page Boxes Inspector & Editor** (`2a9beb1`) — `app/core/document_ops.py`, `app/ui/dialogs.py`, `app/ui/main_window.py`
  View and adjust `MediaBox`, `CropBox`, `BleedBox`, `TrimBox`, and `ArtBox` dimensions per page or range.
- [x] **MS-017** **Resize / Scale Pages** (`a7209d8`) — `app/core/document_ops.py`, `app/ui/dialogs.py`, `app/ui/main_window.py`
  Normalize mixed-size documents to standard targets (A4, Letter, Legal, A3, custom pt) with aspect-fit scaling.
- [x] **MS-018** **Booklet & N-Up Imposition** (`4e5ee13`) — `app/core/document_ops.py`, `app/ui/dialogs.py` (`PdfPrintDialog`)
  Support 2-up, 4-up, and folded booklet page imposition in print preview and PDF print output.

## M5 — Interactive Form Authoring & Data Exchange

- [x] **MS-019** **Form Data Import / Export (JSON / FDF / XFDF)** (`c109aec`) — `app/core/document_ops.py`, `app/ui/main_window.py`
  Export interactive form values to JSON/FDF/XFDF and import them back into matching fields.
- [x] **MS-020** **Form Field Properties Inspector** (`077279d`) — `app/core/document_ops.py`, `app/ui/dialogs.py`, `app/ui/main_window.py`
  Inspect and edit field name, tooltip (`/TU`), value, required/read-only flags (`/Ff`), max length (`/MaxLen`), and combo/list options.
- [x] **MS-021** **Interactive Form Authoring** (`3b1763c`) — `app/core/document_ops.py`, `app/ui/dialogs.py`, `app/ui/main_window.py`
  Create new text fields, checkboxes, radio buttons, dropdowns, listboxes, buttons, and signature fields (`AddFormFieldDialog`).
- [x] **MS-022** **Reset Form & Required-Field Validation** (`98789b7`) — `app/core/document_ops.py`, `app/ui/main_window.py`
  One-click reset of interactive fields to defaults (`/DV` or empty) and validation reporting empty required fields.

## M6 — Deep Security, Redaction & Digital Signatures

- [x] **MS-023** **Search-and-Redact & Multi-Phase Audit** (`d11206b`) — `app/core/document_ops.py`, `app/ui/main_window.py`
  Find all text/regex hits (with presets for Email/SSN/Phone/Card) across pages, remove underlying text/images + metadata, and rewrite with garbage collection.
- [x] **MS-024** **Digital Signature Inspector & Verification** (`a5450d3`) — `app/core/document_ops.py`, `app/ui/main_window.py`
  Detect `/Sig` widgets, display signer subject, reason, timestamp, and ByteRange coverage status.
- [x] **MS-025** **Local PKCS#12 (`.pfx`) Digital Signing** (`d5fa86d`) — `app/core/document_ops.py`, `app/ui/main_window.py`
  Offline PKCS#12 signing hook via optional local `pyhanko` backend (zero cloud services).
- [x] **MS-026** **Security & Permissions Inspector / Unlock Save** (`c1bf5d7`) — `app/core/document_ops.py`, `app/ui/main_window.py`
  Show encryption status and permission flags; support authenticated `unlock_pdf` decryption save.

## M7 — Compare, Local OCR & Calibrated Measurements

- [x] **MS-027** **Compare Two PDFs Dialog** (`7fca69d`) — `app/core/document_ops.py`, `app/ui/main_window.py`
  Extract unified text diffs and rasterized visual page-pair diff ratios between two PDFs.
- [x] **MS-028** **Local Offline OCR (Tesseract Backend)** (`015e24f`) — `app/core/document_ops.py`, `app/ui/main_window.py`
  Detect image-only scanned pages and run opt-in local Tesseract OCR embedding an invisible searchable text layer.
- [x] **MS-029** **Calibrated 2D Measurement Tools & CSV Export** (`27e8a07`) — `app/core/models.py`, `app/core/document_ops.py`
  Distance, perimeter, and polygon area calculations with calibrated scale ratios and RFC-4180 CSV export.

## M8 — Headless CLI & Local Automation

- [x] **MS-030** **Headless CLI (`python -m app.cli`)** (`07d0c76`) — `app/cli.py`
  Expose core engine/document ops (`inspect`, `search`, `split`, `merge`, `rotate`, `watermark`, `bates`, `sanitize`, `optimize`, `metadata`, `export-images`, `export-text`) with `--json` output option.
- [x] **MS-031** **Shared Automation Tool Registry** (`56834b0`) — `app/core/automation.py`
  Central schema/tool table decoupled from Qt widgets so CLI and optional agent control channels share validated operations.
- [x] **MS-032** **Opt-In Local MCP Server** (`237508a`) — `app/mcp_server.py`
  Stdio Model Context Protocol server exposing the local automation tool table for local AI agents (strictly opt-in, offline, zero telemetry).

## M9 — Dedicated GUI Dialogs & Workflow Polish

- [x] **MS-033** **Search & Redact Dialog** (`38a3f8d`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Preset patterns (`Custom`, `Email`, `US SSN`, `Phone`, `Credit Card`), regex/case toggles, live preview match count, and metadata-strip option.
- [x] **MS-034** **Compare PDFs Dialog** (`8c10845`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Pick comparison PDF, show changed page summary, per-page visual diff ratio list, and unified text diff viewer.
- [x] **MS-035** **Security & Permissions Dialog** (`b83cfa2`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Tabular encryption/permission view with password-authenticated unlock & decrypt-save action.
- [x] **MS-036** **Digital Signatures Dialog** (`4a9bb65`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Structured `/Sig` field table showing signer, reason, date, ByteRange coverage, and jump-to-page action.
- [x] **MS-037** **Calibrated Measurements Dialog** (`4d7b155`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Add/list/remove calibrated 2D distance/perimeter/area items with scale presets and CSV export.
- [x] **MS-038** **Export Images Dialog** (`3426665`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Configure DPI (`72`–`600`), format (`PNG`/`JPEG`), page scope (`All`/`Current`/`Custom Range`), and filename preview.
- [x] **MS-039** **Extended Headless CLI Subcommands** (`165b148`) — `app/cli.py`
  Add `compare`, `redact`, `security`, `signatures`, `unlock`, `crop`, `resize`, `impose`, and `ocr-detect` subcommands.
- [x] **MS-040** **Organizer Extract Count & Ribbon Color Helper** (`82ce495`) — `app/ui/dialogs.py`, `app/ui/ribbon.py`
  Show selected-page count on Organizer's `Extract Selected` button and share `_safe_qcolor` in `ribbon.py`.

## M10 — Document Auditing, Links, Images, Annotations & Export Reports

- [x] **MS-041** **Font Usage Audit (`audit_pdf_fonts`)** (`9a93b20`) — `app/core/document_ops.py`
  List fonts used across pages with name, type, encoding, embedding status, subset flag, and page indices.
- [x] **MS-042** **Embedded Image Extractor (`list_embedded_images`, `extract_embedded_images`)** (`dcacf81`) — `app/core/document_ops.py`
  Inspect embedded image xrefs (dimensions, colorspace, bpc, size, pages) and extract raw/PNG bytes with deduplication.
- [x] **MS-043** **Hyperlink Inspector & Manager (`list_links`, `add_link`, `remove_link`)** (`5a3c737`) — `app/core/document_ops.py`
  List external URI and internal GoTo links per page, add URI/page links, and delete links by index.
- [x] **MS-044** **Annotation Summary Export (`export_annotations_summary`)** (`2238e0b`) — `app/core/document_ops.py`
  Summarize all PDF annotations (notes, highlights, shapes, redactions, stamps) into structured dicts, Markdown, or RFC-4180 CSV.
- [x] **MS-045** **Bookmark / Outline JSON & Markdown Export/Import** (`3f9e02f`) — `app/core/document_ops.py`
  Export TOC hierarchy to JSON or indented Markdown and import JSON outline trees back into a PDF safely.
- [x] **MS-046** **Auto-Generate Bookmarks from Headings (`auto_generate_toc`)** (`1c03b17`) — `app/core/document_ops.py`
  Detect larger/bold heading spans heuristically across pages and build a hierarchical outline tree.
- [x] **MS-047** **Document Audit & Fonts Inspector Dialog (`DocumentAuditDialog`)** (`87936c1`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Tabbed dialog showing Fonts audit, Embedded Images (with extract-to-folder), and Hyperlinks inspector with jump-to-page.
- [x] **MS-048** **Annotations Summary Export Dialog (`AnnotationSummaryDialog`)** (`de82945`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Preview all document annotations with count by type and export summary as Markdown or CSV.
- [x] **MS-049** **Expand Automation Registry & CLI (`fonts`, `images`, `links`, `annots`, `toc-export`, `auto-toc`)** (`17d540d`) — `app/core/automation.py`, `app/cli.py`
  Expose M10 audit/export/outline operations in both headless CLI (`--json`) and the shared MCP automation tool registry.
- [x] **MS-050** **Redaction Dry-Run Counter & Bates Removal Helper** (`b72e655`) — `app/core/document_ops.py`, `app/ui/dialogs.py`
  Add `list_redaction_hits` dry-run matcher (reused by `SearchRedactDialog._preview_matches` without destructive GC rewrite) and `remove_bates_numbering`.

## M11 — Preflight, Page Labels, Scanner Interleave, Stats & Burst

- [x] **MS-051** **Document Preflight / Health Audit (`run_pdf_preflight`)** (`c439f7e`) — `app/core/document_ops.py`
  Check encryption, unembedded fonts, oversized images, missing metadata, scanned pages, JavaScript actions, and empty outline into a structured pass/warn report.
- [x] **MS-052** **Page Labels Editor (`get_page_labels`, `set_page_labels`)** (`f96fc59`) — `app/core/document_ops.py`
  Read and write PDF `/PageLabels` number trees (decimal, roman, alpha, prefixes like `A-1`, `i, ii, 1, 2`).
- [x] **MS-053** **Interleave / Alternate Merge (`interleave_pdfs`)** (`400da66`) — `app/core/document_ops.py`
  Combine odd-page and even-page scanner captures (with optional reverse-even) into a single ordered PDF.
- [x] **MS-054** **Blank Page Detection & Removal (`detect_blank_pages`, `remove_blank_pages`)** (`82af0e2`) — `app/core/document_ops.py`
  Detect near-blank scanned or empty vector pages using raster ink coverage + text check, preserving the single-page invariant.
- [x] **MS-055** **Document Statistics & Word Count (`compute_document_stats`)** (`86bdd23`) — `app/core/document_ops.py`
  Compute page count, word count, character count, line count, reading-time estimate, annotation count, image count, and font count.
- [x] **MS-056** **Corner / Header-Footer Text Stamp (`stamp_pages_text`)** (`813d37e`) — `app/core/document_ops.py`
  Stamp custom corner or margin labels (`top-left`, `top-right`, `bottom-left`, `bottom-right`) on selected page ranges.
- [x] **MS-057** **Burst PDF to Single Pages (`burst_pdf_pages`)** (`d424c28`) — `app/core/document_ops.py`
  Split a PDF into one single-page PDF per page with zero-padded filenames (`stem_001.pdf`, …) and remapped TOC entries.
- [x] **MS-058** **Document Preflight & Statistics Dialog (`PreflightDialog`)** (`fef04b8`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Display pass/warn preflight checks alongside word/char/reading-time statistics and atomic JSON/Markdown report export.
- [x] **MS-059** **Interleave & Burst PDF UI Workflows (`InterleaveDialog`, `open_burst_pdf_dialog`)** (`c772c9e`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Add `InterleaveDialog` (pick odd/even PDFs + reverse-even toggle) and `open_burst_pdf_dialog` wired into the Command Palette.
- [x] **MS-060** **Expand CLI & Automation Registry (`preflight`, `stats`, `blank-pages`, `burst`, `interleave`)** (`d4b591c`) — `app/core/automation.py`, `app/cli.py`
  Expose M11 preflight, stats, blank-page detection, burst, and interleave operations in headless CLI (`--json`) and the shared MCP tool table.

## M12 — Grayscale, Flatten, Page Utilities, Images ZIP & New Dialogs

- [x] **MS-061** **Convert PDF to Grayscale (`convert_pdf_grayscale`)** (`49ce664`) — `app/core/document_ops.py`
  Render color PDF pages into a compact grayscale PDF at configurable DPI for printing/archiving.
- [x] **MS-062** **Reverse Page Order (`reverse_pdf_pages`)** (`4e0a8ee`) — `app/core/document_ops.py`
  Reverse all pages in a PDF while remapping bookmarks and Bates numbering via `organize_pages`.
- [x] **MS-063** **Flatten All Annotations & Forms (`flatten_pdf_all`)** (`06b5be7`) — `app/core/document_ops.py`
  Bake interactive widgets and annotations permanently into page content so all viewers render identically.
- [x] **MS-064** **Extract Page Subset (`extract_pdf_pages`)** (`a36d633`) — `app/core/document_ops.py`
  Extract specific 0-based page indices into a new PDF with remapped TOC entries.
- [x] **MS-065** **Duplicate Pages (`duplicate_pdf_pages`)** (`816d161`) — `app/core/document_ops.py`
  Duplicate selected pages in-place (`times` copies each) via `organize_pages`.
- [x] **MS-066** **Insert Blank Pages (`insert_blank_pages`)** (`243ab5c`) — `app/core/document_ops.py`
  Insert one or more blank pages at any position matching neighbor page dimensions.
- [x] **MS-067** **Export Embedded Images as ZIP (`export_images_zip`)** (`7a7d3ab`) — `app/core/document_ops.py`
  Bundle deduplicated embedded images (raw or PNG) into an in-memory ZIP archive.
- [x] **MS-068** **Page Labels Editor Dialog (`PageLabelsDialog`)** (`de77f0e`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Inspect and edit PDF `/PageLabels` rules (start page, style, prefix, start number) with live preview.
- [x] **MS-069** **Corner Stamp & Blank-Page Cleanup UI (`CornerStampDialog`, `remove_blank_pages_action`)** (`9f9a3c1`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Add `CornerStampDialog` (`{page}`/`{total}` tokens, position, size, color) and `Remove Blank Pages` action in Command Palette.
- [x] **MS-070** **Expand CLI & Automation Registry (`grayscale`, `reverse`, `flatten`, `remove-blanks`, `stamp`, `images-zip`)** (`cfa79e1`) — `app/core/automation.py`, `app/cli.py`
  Expose M12 operations in headless CLI (`--json`) and the shared MCP automation tool table.

## M13 — Page Label Rules, Margins, Markdown Export, Integrity & Metadata Scrub

- [x] **MS-071** **Read Raw Page Label Rules (`get_page_label_rules`)** (`cd7bc9a`) — `app/core/document_ops.py`
  Return raw `/PageLabels` rule dicts (`[{startpage, style, prefix, firstpagenum}]`) so editors preserve prior ranges.
- [x] **MS-072** **Export PDF Text as Markdown (`export_text_markdown`)** (`64b09cb`) — `app/core/document_ops.py`
  Export healed document text grouped into `## Page <label>` Markdown sections.
- [x] **MS-073** **Add Page Padding Margins (`add_page_margins`)** (`9f7bc28`) — `app/core/document_ops.py`
  Add white padding margins around vector pages using `show_pdf_page` without rasterizing.
- [x] **MS-074** **Strip Metadata & XMP Stream (`strip_pdf_metadata`)** (`8234ec0`) — `app/core/document_ops.py`
  Clear classic Info dictionary fields and XML/XMP metadata stream with garbage-collected rewrite.
- [x] **MS-075** **Text Annotations JSON Import (`import_text_annotations_json`)** (`8e81965`) — `app/core/document_ops.py`
  Re-import sticky-note (`Text`) annotations from JSON records produced by `export_annotations_summary`.
- [x] **MS-076** **Verify PDF Integrity (`verify_pdf_integrity`)** (`2bcb85c`) — `app/core/document_ops.py`
  Validate catalog, page tree loading, and xref count into a structured `{ok, page_count, errors}` report.
- [x] **MS-077** **Extract Pages Dialog (`ExtractPagesDialog`)** (`25462b5`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Enter page ranges (e.g. `1-3, 5`), preview page count, and open extracted subset in a new tab.
- [x] **MS-078** **Add Page Margins Dialog (`AddMarginsDialog`)** (`cda5893`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Add white padding margins (pt) around pages via Command Palette.
- [x] **MS-079** **Verify Integrity & Strip Metadata UI Actions** (`6851c71`) — `app/ui/main_window.py`
  Wire `Verify PDF Integrity` and `Strip Metadata & XMP` actions into the Command Palette.
- [x] **MS-080** **Expand CLI & Automation Registry (`verify`, `margins`, `strip-meta`, `export-md`, `label-rules`)** (`c986d56`) — `app/core/automation.py`, `app/cli.py`
  Expose M13 operations in headless CLI (`--json`) and the shared MCP automation tool table.

## M14 — Page Geometry Report, Keyword Analysis, Cleanup Helpers & Selective Split

- [x] **MS-081** **Per-Page Geometry Report (`get_page_dimensions_report`)** (`3b21978`) — `app/core/document_ops.py`
  Return width/height (pt, in, mm), orientation, rotation, and label for every page.
- [x] **MS-082** **Strip Links (`strip_pdf_links`)** (`8dc4a1f`) — `app/core/document_ops.py`
  Remove external URI links or all links while preserving page content.
- [x] **MS-083** **Strip Annotations (`strip_pdf_annotations`)** (`be0d3e7`) — `app/core/document_ops.py`
  Remove all non-widget PDF annotations cleanly with GC rewrite.
- [x] **MS-084** **Strip Bookmarks / Outline (`strip_pdf_outline`)** (`293c3e2`) — `app/core/document_ops.py`
  Clear the document outline/bookmarks tree cleanly.
- [x] **MS-085** **Top Keywords / Word Frequency (`compute_keyword_counts`)** (`f1f10ec`) — `app/core/document_ops.py`
  Compute top N words across healed PDF text with stop-word exclusion.
- [x] **MS-086** **Find Pages Matching Text/Regex (`find_pages_matching`)** (`6ca0b4e`) — `app/core/document_ops.py`
  Return 0-based page indices whose text matches a query or regex.
- [x] **MS-087** **Page Dimensions & Keywords Dialog (`PageInfoDialog`)** (`bff6682`) — `app/ui/dialogs.py`, `app/ui/main_window.py`
  Tabbed dialog showing per-page dimensions/orientation/rotation and top keywords.
- [x] **MS-088** **Quick Cleanup UI Actions** (`f37183a`) — `app/ui/main_window.py`
  Wire `Strip External Links`, `Strip All Annotations`, and `Strip Bookmarks` into the Command Palette.
- [x] **MS-089** **Split PDF by Matching Keyword (`split_pdf_by_keyword`)** (`17c35c1`) — `app/core/document_ops.py`
  Partition a PDF into matching vs non-matching page buffers for fast triage.
- [x] **MS-090** **Expand CLI & Automation Registry (`page-info`, `keywords`, `find-pages`, `strip-links`, `strip-annots`, `strip-toc`)** (`0522833`) — `app/core/automation.py`, `app/cli.py`
  Expose M14 operations in headless CLI (`--json`) and the shared MCP automation tool table.

## M15 — Fingerprints, Redaction Verification, Outline/DPI Audit & `MS-100`

- [x] **MS-091** **PDF Fingerprint Helper (`compute_pdf_fingerprint`)** (`cced2ce`) — `app/core/document_ops.py`
  Compute SHA-256 hash, byte size, PDF header version, page count, and trailer `/ID` presence.
- [x] **MS-092** **Redaction Verification Audit (`verify_redactions_absent`)** (`1fbc91a`) — `app/core/document_ops.py`
  Verify that specified sensitive strings/regex patterns no longer appear in extracted text or metadata.
- [x] **MS-093** **Bookmark / Outline Integrity Check (`audit_pdf_outline`)** (`9ded9c5`) — `app/core/document_ops.py`
  Report total bookmarks, max nesting depth, empty titles, and out-of-range page targets.
- [x] **MS-094** **Image Effective DPI Audit (`audit_image_dpis`)** (`e3ed99a`) — `app/core/document_ops.py`
  Calculate rendered DPI of placed images to flag low-resolution (<150 DPI) or bloated (>300 DPI) assets.
- [x] **MS-095** **Extract Text by Page Range (`export_page_range_text`)** (`f18348c`) — `app/core/document_ops.py`
  Extract healed reading-order text only for validated 1-based page ranges (e.g. `"1-2, 5"`).
- [x] **MS-096** **PDF Header Version Reader (`get_pdf_version`)** (`8ac04a0`) — `app/core/document_ops.py`
  Safely parse the PDF header version string (`"1.4"`–`"2.0"`) from raw bytes.
- [x] **MS-097** **Text Annotations Extractor (`list_text_annotations`)** (`d9141fe`) — `app/core/document_ops.py`
  Return structured sticky-note (`Text`) annotation dicts (page, author, content, rect).
- [x] **MS-098** **Fingerprint & Version in `PreflightDialog`** (`978e0c7`) — `app/ui/dialogs.py`
  Display PDF version and SHA-256 short fingerprint inside `PreflightDialog` and include in exported reports.
- [x] **MS-099** **Strict MCP Client Compatibility (`resources/list`, `prompts/list`)** (`3bdb748`) — `app/mcp_server.py`
  Handle `resources/list` and `prompts/list` cleanly in the local stdio MCP server.
- [x] **MS-100** **Expand CLI & Automation Registry (`fingerprint`, `verify-redact`, `audit-outline`, `image-dpis`, `range-text`)** (`3a4bbeb`) — `app/core/automation.py`, `app/cli.py`
  Expose M15 verification/audit tools in headless CLI (`--json`) and the shared MCP tool table (`MS-001`–`MS-100`).

## M16 — Table/Link/Metadata Export, Range Rotate/Delete & Quick Summary

- [x] **MS-101** **Table CSV Export (`export_page_tables_csv`)** (`f65adf5`) — `app/core/document_ops.py`
  Extract detected PDF tables using PyMuPDF `find_tables()` into RFC-4180 CSV text.
- [x] **MS-102** **Metadata JSON Export / Import (`export_metadata_json`, `import_metadata_json`)** (`d23a373`) — `app/core/document_ops.py`
  Export classic PDF metadata to JSON and apply JSON updates cleanly back to a PDF.
- [x] **MS-103** **Rotate Pages by Range (`rotate_pages_by_range`)** (`0c16a7a`) — `app/core/document_ops.py`
  Rotate validated 1-based page ranges by a multiple of 90° while preserving metadata and TOC.
- [x] **MS-104** **Single-Open Quick Summary (`summarize_pdf_quick`)** (`9591867`) — `app/core/document_ops.py`
  Compute lightweight pages/version/encrypted/size/title/author/has_toc/annot_count/image_count in one open.
- [x] **MS-105** **Title From Filename Helper (`title_from_filename`)** (`61e9a57`) — `app/core/document_ops.py`
  Derive a readable document title from a PDF filename stem cleanly.
- [x] **MS-106** **Export Hyperlinks Report (`export_links_report`)** (`cb4d4a8`) — `app/core/document_ops.py`
  Export external URI and internal GoTo links to JSON, Markdown, or RFC-4180 CSV.
- [x] **MS-107** **Delete Pages by Range (`delete_pages_by_range`)** (`9e51631`) — `app/core/document_ops.py`
  Delete pages matching a validated 1-based range string while enforcing the single-page invariant.
- [x] **MS-108** **Range Rotate / Delete / Links Report UI Actions** (`3daf7a6`) — `app/ui/main_window.py`
  Wire `Rotate Page Range...`, `Delete Page Range...`, and `Export Links Report...` into the Command Palette.
- [x] **MS-109** **Metadata JSON & Tables CSV Export UI Actions** (`9324525`) — `app/ui/main_window.py`
  Wire `Export Metadata (JSON)...` and `Export Tables (CSV)...` into the Command Palette with atomic saves.
- [x] **MS-110** **Expand CLI & Automation Registry (`summary`, `rotate-range`, `delete-range`, `export-links`, `tables-csv`, `meta-export`)** (`6c5fc72`) — `app/core/automation.py`, `app/cli.py`
  Expose M16 operations in headless CLI (`--json`) and the shared MCP tool table (`MS-001`–`MS-110`).

## M17 — Form Audits, Orientation-Aware Resize, Balanced Split & Full Audit Report

- [x] **MS-111** **Form Fields Audit (`audit_form_fields`)** (`688178e`) — `app/core/document_ops.py`
  Report total widgets, counts by type, required/read-only counts, and missing required field names.
- [x] **MS-112** **Form Summary CSV Export (`export_form_summary_csv`)** (`de95dc3`) — `app/core/document_ops.py`
  Serialize interactive form field metadata into RFC-4180 CSV text.
- [x] **MS-113** **Orientation-Aware Size Normalization (`normalize_page_sizes`)** (`87761f9`) — `app/core/document_ops.py`
  Scale all pages to a target preset (`A4`/`Letter`/`Legal`/`A3`) keeping portrait/landscape orientation matched.
- [x] **MS-114** **Split Into N Balanced Parts (`split_pdf_into_n_parts`)** (`537b873`) — `app/core/document_ops.py`
  Split a PDF into `parts` roughly equal chunks with remapped TOC entries.
- [x] **MS-115** **Cleanup & Optimize Pipeline (`cleanup_and_optimize_pdf`)** (`a1d260f`) — `app/core/document_ops.py`
  Remove blank pages (preserving single-page invariant) and run GC compression reporting deltas.
- [x] **MS-116** **Export Outline as HTML (`export_toc_html`)** (`c29aeff`) — `app/core/document_ops.py`
  Render nested bookmarks as clean HTML-escaped `<ul><li>` markup.
- [x] **MS-117** **Unified Full Audit Report (`export_full_audit_report`)** (`b761a05`) — `app/core/document_ops.py`
  Combine summary, fingerprint, preflight, outline health, form audit, and keywords into JSON or Markdown.
- [x] **MS-118** **Form Audit, Full Audit & Cleanup/Optimize UI Actions** (`c5e0140`) — `app/ui/main_window.py`
  Wire `Audit Form Fields`, `Export Full Audit Report...`, and `Cleanup & Optimize PDF` into Command Palette.
- [x] **MS-119** **Split Into N Parts & Normalize Page Sizes UI Actions** (`7da8d04`) — `app/ui/main_window.py`
  Wire `Split Into N Parts...` and `Normalize Page Sizes...` into Command Palette.
- [x] **MS-120** **Expand CLI & Automation Registry (`audit-forms`, `forms-csv`, `normalize-sizes`, `split-parts`, `full-audit`, `toc-html`)** (`a681638`) — `app/core/automation.py`, `app/cli.py`
  Expose M17 operations in headless CLI (`--json`) and the shared MCP tool table (`MS-001`–`MS-120`).


## M18 — Text Diff, Outline Repair, Contact Sheets, JSONL Export & Color Classification

- [x] **MS-121** **PDF Text Diff (`diff_pdf_text`)** (`2e96596`) — `app/core/document_ops.py`
  Produce a unified line-by-line diff and added/removed line counts between two PDFs.
- [x] **MS-122** **Normalize Outline Hierarchy (`normalize_outline_hierarchy`)** (`461e458`) — `app/core/document_ops.py`
  Repair outline level jumps, clamp out-of-range page numbers, strip control whitespace, and drop blank entries.
- [x] **MS-123** **Batch Image-to-PDF Converter (`images_to_pdf`)** (`6ec0d05`) — `app/core/document_ops.py`
  Assemble one or more image byte buffers into a multi-page PDF sized to each image or an optional preset.
- [x] **MS-124** **Page Thumbnail Contact Sheet (`build_contact_sheet_pdf`)** (`86d555c`) — `app/core/document_ops.py`
  Generate a printable contact sheet PDF laying out `cols x rows` scaled page thumbnails per sheet with page labels.
- [x] **MS-125** **Export Pages as JSONL (`export_pages_jsonl`)** (`af42413`) — `app/core/document_ops.py`
  Export per-page `{page, label, char_count, word_count, text}` records as newline-delimited JSON.
- [x] **MS-126** **Selective Metadata Field Redaction (`redact_metadata_fields`)** (`f88fc1f`) — `app/core/document_ops.py`
  Clear or replace specific classic metadata keys while preserving all other fields.
- [x] **MS-127** **Color vs Grayscale Page Classification (`classify_page_colors`)** (`581f049`) — `app/core/document_ops.py`
  Classify each page as `color`, `grayscale`, or `blank` via low-DPI thumbnail sampling.
- [x] **MS-128** **Text Diff, Contact Sheet & Color Classification UI Actions** (`10db4fe`) — `app/ui/main_window.py`
  Wire `Export Text Diff vs PDF...`, `Build Contact Sheet PDF...`, and `Classify Color / B&W Pages` into Command Palette.
- [x] **MS-129** **Normalize Bookmarks & Export JSONL UI Actions** (`7ce1839`) — `app/ui/main_window.py`
  Wire `Normalize Bookmarks Hierarchy` and `Export Pages (JSONL)...` into Command Palette.
- [x] **MS-130** **Expand CLI & Automation Registry (`text-diff`, `normalize-toc`, `images-to-pdf`, `contact-sheet`, `pages-jsonl`, `classify-colors`)** (`05545d0`) — `app/core/automation.py`, `app/cli.py`
  Expose M18 operations in headless CLI (`--json`) and the shared MCP tool table (`MS-001`–`MS-130`).


## M19 — Duplicate Page Detection, Links HTML, Match Counting & Branding Bundle

- [x] **MS-131** **Export Links as HTML (`export_links_html`)** (`c73c5bd`) — `app/core/document_ops.py`
  Render external URI and internal GoTo links as clean HTML-escaped markup.
- [x] **MS-132** **Find Duplicate Pages (`find_duplicate_pages`)** (`f1f4d71`) — `app/core/document_ops.py`
  Detect identical pages via low-DPI pixel and text SHA-256 hashing and return duplicate groups.
- [x] **MS-133** **Extract Single Page Text (`extract_page_text`)** (`37e2382`) — `app/core/document_ops.py`
  Extract healed reading-order text for a validated 1-based page number.
- [x] **MS-134** **Count Matches Per Page (`count_matches_per_page`)** (`3284c30`) — `app/core/document_ops.py`
  Return per-page match counts `{page, count}` and total count for a text or regex query.
- [x] **MS-135** **Remove Duplicate Pages (`remove_duplicate_pages`)** (`6a2f99d`) — `app/core/document_ops.py`
  Remove duplicate pages keeping first occurrence and preserving the single-page invariant.
- [x] **MS-136** **Export Summary Markdown (`export_summary_markdown`)** (`1fb5475`) — `app/core/document_ops.py`
  Render a concise Markdown summary card combining quick summary, fingerprint, and stats.
- [x] **MS-137** **Branding Bundle Pipeline (`apply_branding_bundle`)** (`930c620`) — `app/core/document_ops.py`
  Apply optional watermark, corner stamp, and metadata updates in a single transformation.
- [x] **MS-138** **Duplicate Pages & Summary Markdown UI Actions** (`0d5e618`) — `app/ui/main_window.py`
  Wire `Find Duplicate Pages`, `Remove Duplicate Pages`, and `Export Summary (Markdown)...` into Command Palette.
- [x] **MS-139** **Export Links HTML & Count Matches UI Actions** (`7b12d04`) — `app/ui/main_window.py`
  Wire `Export Links (HTML)...` and `Count Pattern Matches...` into Command Palette.
- [x] **MS-140** **Expand CLI & Automation Registry (`links-html`, `find-dups`, `remove-dups`, `page-text`, `count-matches`, `summary-md`)** (`7b4fb68`) — `app/core/automation.py`, `app/cli.py`
  Expose M19 operations in headless CLI (`--json`) and the shared MCP tool table (`MS-001`–`MS-140`).


## M20 — Odd/Even Split, Percent Crop, TOC CSV, Heavy Page Audit & `MS-150`

- [x] **MS-141** **Split PDF Odd / Even (`split_pdf_odd_even`)** (`6e8bbd4`) — `app/core/document_ops.py`
  Partition a PDF into odd-numbered and even-numbered page PDFs cleanly.
- [x] **MS-142** **Crop Pages by Percent (`crop_pages_by_percent`)** (`350863d`) — `app/core/document_ops.py`
  Crop margins by percentage (`0..40%`) of each page's dimensions (mixed-size safe).
- [x] **MS-143** **Export Bookmarks as CSV (`export_toc_csv`)** (`a60a890`) — `app/core/document_ops.py`
  Serialize document outline entries (`level, title, page`) into RFC-4180 CSV text.
- [x] **MS-144** **Read Normalized Info Pairs (`get_pdf_info_pairs`)** (`df55a77`) — `app/core/document_ops.py`
  Return sorted non-empty classic Info dictionary `{key, value}` pairs.
- [x] **MS-145** **Audit Page Stream Sizes (`audit_page_sizes_bytes`)** (`c5bfe17`) — `app/core/document_ops.py`
  Report per-page uncompressed content stream bytes and image counts to spot heavy pages.
- [x] **MS-146** **Export Text Blocks as JSON (`export_text_blocks_json`)** (`e4145a0`) — `app/core/document_ops.py`
  Export page-by-page line/block text with bounding boxes as structured JSON.
- [x] **MS-147** **Audit Page Labels (`audit_page_labels`)** (`46aefec`) — `app/core/document_ops.py`
  Detect duplicate logical page labels and summarize raw rules vs resolved labels.
- [x] **MS-148** **Odd/Even Split, Bookmarks CSV & Heavy Pages UI Actions** (`bfead6c`) — `app/ui/main_window.py`
  Wire `Split Odd / Even PDFs...`, `Export Bookmarks (CSV)...`, and `Audit Page Sizes (Bytes)` into Command Palette.
- [x] **MS-149** **Crop by Percent & Audit Page Labels UI Actions** (`536a1bd`) — `app/ui/main_window.py`
  Wire `Crop Pages by Percent...` and `Audit Page Labels` into Command Palette.
- [x] **MS-150** **Expand CLI & Automation Registry (`split-odd-even`, `crop-percent`, `toc-csv`, `page-bytes`, `blocks-json`, `audit-labels`)** (`e550b62`) — `app/core/automation.py`, `app/cli.py`
  Expose M20 operations in headless CLI (`--json`) and the shared MCP tool table (`MS-001`–`MS-150`).


## M21 — Template PDFs, Search Snippets, Page Images ZIP, Word Counts & Reorder

- [x] **MS-151** **Template PDF Generator (`create_template_pdf`)** (`1af05fa`) — `app/core/document_ops.py`
  Generate multi-page blank, lined/ruled, or grid PDFs for `A4`/`Letter`/`Legal`/`A3`.
- [x] **MS-152** **Search Snippets Extractor (`search_text_snippets`)** (`685ca17`) — `app/core/document_ops.py`
  Return `{page, match, context}` snippet records with surrounding context for literal/regex queries.
- [x] **MS-153** **Pages as Images ZIP (`export_pages_as_images_zip`)** (`886727b`) — `app/core/document_ops.py`
  Render selected or all pages to PNG/JPEG at configurable DPI and bundle them into an in-memory ZIP.
- [x] **MS-154** **Per-Page Word Counts (`get_page_word_counts`)** (`1fc3bd2`) — `app/core/document_ops.py`
  Return per-page `{page, label, words, chars, lines}` counts and document totals.
- [x] **MS-155** **Metadata Markdown Export (`export_metadata_markdown`)** (`392dd1c`) — `app/core/document_ops.py`
  Render non-empty classic Info dictionary pairs as a clean Markdown table.
- [x] **MS-156** **Classify Textless Pages (`find_scanned_or_blank_pages`)** (`1391d3a`) — `app/core/document_ops.py`
  Partition textless pages into 1-based `image_only` and `blank` lists.
- [x] **MS-157** **Reorder Pages by Sequence (`reorder_pages_by_list`)** (`c48527f`) — `app/core/document_ops.py`
  Reorder/subset pages from a validated 1-based sequence string (e.g. `"3, 1, 2"`).
- [x] **MS-158** **Template PDF, Search Snippets & Pages ZIP UI Actions** (`92fa469`) — `app/ui/main_window.py`
  Wire `New Template PDF...`, `Search Snippets...`, and `Export Pages as Images (ZIP)...` into Command Palette.
- [x] **MS-159** **Reorder Pages & Metadata Markdown UI Actions** (`1d95d3a`) — `app/ui/main_window.py`
  Wire `Reorder Pages by Sequence...` and `Export Metadata (Markdown)...` into Command Palette.
- [x] **MS-160** **Expand CLI & Automation Registry (`new-template`, `search-snippets`, `pages-zip`, `page-words`, `meta-md`, `reorder-pages`)** (`61df1f2`) — `app/core/automation.py`, `app/cli.py`
  Expose M21 operations in headless CLI (`--json`) and the shared MCP tool table (`MS-001`–`MS-160`).


## M22 — Outline Shifting, Form Locking/Schema, Head/Tail Extract, Text Density & JS Scrubber

- [x] **MS-161** **Reverse Top-Level Bookmarks (`reverse_outline_order`)** (`80e8e48`) — `app/core/document_ops.py`
  Reverse top-level outline groups while keeping nested children under their parent entries.
- [x] **MS-162** **Shift Bookmark Pages (`shift_outline_pages`)** (`8604fc0`) — `app/core/document_ops.py`
  Shift all outline target page numbers by a signed offset clamped to `[1, page_count]`.
- [x] **MS-163** **Export Form Schema JSON (`export_form_fields_json`)** (`8006dcb`) — `app/core/document_ops.py`
  Serialize full interactive widget metadata (type, required, read-only, choices, value, tooltip) as JSON.
- [x] **MS-164** **Lock All Form Fields (`lock_form_fields`)** (`8690628`) — `app/core/document_ops.py`
  Mark all form widgets read-only without flattening/baking values.
- [x] **MS-165** **Extract First / Last N Pages (`extract_head_tail_pages`)** (`2f4b447`) — `app/core/document_ops.py`
  Extract the first `n` (`head`) or last `n` (`tail`) pages into a new PDF.
- [x] **MS-166** **Audit Text Density (`audit_text_density`)** (`e293490`) — `app/core/document_ops.py`
  Report chars per page, average chars/page, and sparse pages below threshold.
- [x] **MS-167** **Strip PDF JavaScript (`strip_pdf_javascript`)** (`23cf3c7`) — `app/core/document_ops.py`
  Remove `/JavaScript`, `/JS`, `/OpenAction`, and `/AA` keys cleanly and return removed count.
- [x] **MS-168** **Lock Forms, Strip JS & Shift Bookmarks UI Actions** (`7e381fc`) — `app/ui/main_window.py`
  Wire `Lock All Form Fields`, `Strip JavaScript Actions`, and `Shift Bookmark Pages...` into Command Palette.
- [x] **MS-169** **Head/Tail Extract & Form Schema UI Actions** (`3a1eff5`) — `app/ui/main_window.py`
  Wire `Extract First / Last N Pages...` and `Export Form Schema (JSON)...` into Command Palette.
- [x] **MS-170** **Expand CLI & Automation Registry (`shift-toc`, `forms-schema`, `lock-forms`, `head-tail`, `text-density`, `strip-js`)** (`3b1bae7`) — `app/core/automation.py`, `app/cli.py`
  Expose M22 operations in headless CLI (`--json`) and the shared MCP tool table (`MS-001`–`MS-170`).
