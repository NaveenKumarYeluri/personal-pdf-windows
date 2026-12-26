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
- [ ] **MS-021** **Interactive Form Authoring** — `app/ui/page_widget.py`, `app/ui/ribbon.py`
  Place new text fields, checkboxes, radio groups, dropdowns, push buttons, and signature fields directly on pages.
- [ ] **MS-022** **Reset Form & Required-Field Validation** — `app/core/pdf_engine.py`, `app/ui/main_window.py`
  One-click reset of all interactive fields to default values and visual highlight for empty required fields.

## M6 — Deep Security, Redaction & Digital Signatures

- [ ] **MS-023** **Search-and-Redact & Multi-Phase Audit** — `app/core/document_ops.py`, `app/ui/dialogs.py`
  Find all text/regex hits (e.g., emails, SSNs, phone numbers) across pages, preview and mark redactions, remove underlying text/images/vectors + hidden info, and rewrite with garbage collection.
- [ ] **MS-024** **Digital Signature Inspector & Verification** — `app/core/document_ops.py`, `app/ui/dialogs.py`
  Detect `/Sig` widgets, display signer subject, timestamp, byte-range coverage, and modification status since signing.
- [ ] **MS-025** **Local PKCS#12 (`.pfx`) Digital Signing** — `app/core/document_ops.py`, `app/ui/dialogs.py`
  Sign PDFs offline using a user-supplied local certificate with visible or invisible signature field (requires opt-in crypto dependency check).
- [ ] **MS-026** **Security & Permissions Inspector / Unlock Save** — `app/core/document_ops.py`, `app/ui/dialogs.py`
  Show encryption scheme, owner/user protection state, and permission flags; allow authenticated save-without-password decryption.

## M7 — Compare, Local OCR & Calibrated Measurements

- [ ] **MS-027** **Compare Two PDFs Dialog** — `app/core/document_ops.py`, `app/ui/dialogs.py`
  Extract text diffs and rasterized visual page-pair diffs between two PDFs with summary counts and jump-to-change navigation.
- [ ] **MS-028** **Local Offline OCR (Tesseract Backend)** — `app/core/document_ops.py`, `app/ui/dialogs.py`
  Detect scanned/image-only pages, run opt-in local OCR with progress/cancel, and embed a searchable invisible text layer.
- [ ] **MS-029** **Calibrated 2D Measurement Tools & CSV Export** — `app/core/models.py`, `app/ui/page_widget.py`, `app/ui/dialogs.py`
  Distance, perimeter, and area measurements with user-calibrated scale ratio (e.g., `1 in = 10 ft`) and CSV export.

## M8 — Headless CLI & Local Automation

- [ ] **MS-030** **Headless CLI (`python -m app.cli`)** — `app/cli.py`
  Expose core engine/document ops (`inspect`, `search`, `split`, `merge`, `rotate`, `watermark`, `bates`, `redact`, `metadata`, `export-images`, `export-text`) with JSON output option.
- [ ] **MS-031** **Shared Automation Tool Registry** — `app/core/automation.py`
  Central schema/tool table decoupled from Qt widgets so CLI and optional agent control channels share validated operations.
- [ ] **MS-032** **Opt-In Local MCP Server** — `app/mcp_server.py`
  Stdio Model Context Protocol server exposing the local automation tool table for local AI agents (strictly opt-in, offline, zero telemetry).
