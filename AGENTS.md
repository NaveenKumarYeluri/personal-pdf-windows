# AGENTS.md — Personal PDF Suite (Windows Edition)

Desktop PDF viewer/editor built with **Python 3.13 + PySide6 (Qt 6) + PyMuPDF**.

## Low-Token Onboarding (Read Order)
1. Read this file first.
2. Read [MILESTONES.md](MILESTONES.md) for planned **`MS-XXX`** features (referenced from [storytold/pdfcraft](https://github.com/storytold/pdfcraft)) — **every new `feat(...)` task must be pulled from `MILESTONES.md`**.
3. Read [BACKLOG.md](BACKLOG.md) for open bugs and recent commit history.
4. Open **only** the target module and line range needed (do not re-audit the whole repo).

## Module Map
- `app/main.py` — entry point launching `MainWindow`.
- `app/cli.py` — headless CLI (`python -m app.cli`, zero Qt dependency).
- `app/mcp_server.py` — opt-in local stdio MCP server exposing the shared automation tool table.
- `app/core/automation.py` — shared headless tool registry decoupled from Qt widgets.
- `app/core/models.py` — dataclasses (`TextBlock`, `TextEditOp`, `InkStroke`, `ShapeItem`, `TextMarkup`, `StickyNote`, `FloatingTextBox`, `StampItem`, etc.).
- `app/core/pdf_engine.py` — `PDFDocumentEngine`: preview/export docs, caching, text extraction/edit/reflow, search, snapshots, TOC.
- `app/core/document_ops.py` — split (`parse_page_ranges`, `split_pdf_by_ranges`, `split_pdf_every_n`), merge, organize (`PageOp`), watermark, Bates OCG, metadata, AES-256 encrypt, flatten forms, image/text export, `write_bytes_atomic`.
- `app/core/ligatures.py` — `heal_pdf_text` (broken ToUnicode CMap/ligature repair; `_BAD_STRICT` excludes literal `?` in greedy rules).
- `app/core/fonts.py` — Windows font discovery & MuPDF font resolution (`available_ui_fonts`, `resolve_mupdf_font`).
- `app/core/signature.py` — paper background removal & typed signature PNG rendering.
- `app/ui/main_window.py` — `MainWindow`, `DocumentTab`, tabs/context menu, shortcuts, undo/redo, recent files, search, zoom, save/reload/print/export, link handling.
- `app/ui/page_widget.py` — `PDFPageWidget` canvas rendering, editing, overlays, selection, drag/rotate/resize.
- `app/ui/ribbon.py` — `RibbonHeader` top bar, inline tabs, zoom/page/search controls, mode toolbars.
- `app/ui/sidebar.py` — `SidebarPanel` (`Pages`, `Outline`, `Notes`, `Layers` tabs with count badges, live filters, tooltips, shortcuts, context menus).
- `app/ui/floating_bar.py` — `FloatingFormatBar` rich-text toolbar for active editors.
- `app/ui/text_editor.py` — `InPlaceTextEditor`.
- `app/ui/dialogs.py` — `OrganizerDialog`, `SignatureDialog`, `WatermarkDialog`, `StampPropertiesDialog`, `OverlayTransformDialog`, `BatesDialog`, `SplitDialog`, `MergeDialog`, `ProtectDialog`, `MetadataDialog`, `StickyNoteDialog`, `WordFlowDialog`, `PdfPrintDialog`, `FindReplaceDialog`, `CommandPaletteDialog`, `AttachmentsDialog`, `SanitizeDialog`, `OptimizeDialog`, `OutlineEditorDialog`, `CropPagesDialog`, `PageBoxesDialog`, `ResizePagesDialog`, `FormFieldPropertiesDialog`, `AddFormFieldDialog`, `SearchRedactDialog`, `CompareDialog`, `SecurityDialog`, `SignaturesDialog`, `MeasurementsDialog`, `ExportImagesDialog`, `DocumentAuditDialog`, `AnnotationSummaryDialog`, `PreflightDialog`, `InterleaveDialog`, `PageLabelsDialog`, `CornerStampDialog`, `ExtractPagesDialog`, `AddMarginsDialog`, `PageInfoDialog`.
- `app/ui/icons.py` — cached HiDPI SVG icons (`make_icon`) and eraser cursor.
- `app/ui/theme.py` — light/dark QSS stylesheet builder.
- `tests/test_core_engine.py` — engine, document ops, ligatures, signature tests.
- `tests/test_gui_app.py` — Qt/offscreen GUI tests (`pytest-qt`).
- `tests/test_text_editing_and_reflow.py` — in-place edit, reflow, Word-Flow, redaction, search tests.

## Commands (Windows PowerShell 5.1)
Use `;` instead of `&&`, and `Select-String` instead of `grep`/`rg`.
- Targeted core test: `pytest -v tests/test_core_engine.py -k "<pattern>"`
- Targeted GUI test: `$env:QT_QPA_PLATFORM='offscreen'; pytest -o faulthandler_timeout=15 -v tests/test_gui_app.py -k "<pattern>"`
- Full suite: `$env:QT_QPA_PLATFORM='offscreen'; pytest -o faulthandler_timeout=30 -v`
- Git health check: `git status --short; git fsck --strict --no-dangling`

## Hard Invariants & Gotchas
- **Do NOT rename/alter `RibbonHeader.context_groups()` labels or titles.**
- **Local commits only** — never push unless explicitly requested.
- **Mocking `QMenu.exec` in PySide6 tests**: `monkeypatch.setattr(QMenu, "exec", ...)` fails silently on overloaded C++ `exec(QPoint)` and hangs offscreen! Always subclass `class _FakeMenu(QMenu): def exec(self, *a, **kw): ...` and patch the importing module (`"app.ui.main_window.QMenu"` or `"app.ui.sidebar.QMenu"`).
- **Hidden sidebar shortcuts**: `SidebarPanel` is hidden by default at startup; call `win.sidebar.show()` and `win.activateWindow()` before sending `QTest.keyClick` to sidebar lists.
- **PyMuPDF cleanup**: always wrap `pymupdf.open(...)` in `try ... finally: doc.close()`.
- **Invalid color strings**: use `_safe_qcolor` in `dialogs.py` (or guard `QColor.isValid()` falling back to `#000000`).
- **Safe document stems**: reuse `MainWindow._document_stem(name)` / `document_ops._clean_pdf_stem(name)` (falls back to `"document"` for blank or `".pdf"`).
- **Tab tooltips**: `MainWindow._set_tab_dirty` updates rich tooltips via `_update_tab_tooltip` (`<path|name> (N page(s)[ • Unsaved changes])`); do not overwrite with raw `setTabToolTip`.
- **Single-page invariant**: never allow deleting the last remaining page in organizer or sidebar.
- **Numeric validation**: guard `bool`, non-finite floats (`math.isfinite`), and `None` metadata fields (`meta.get(k) or ""`).

## Mandatory Session Maintenance
1. Make **small, single-purpose commits** (`fix(...)`, `feat(...)`, `docs(...)`, `test(...)`), each backed by tests.
2. **Every time you finish work**, update [BACKLOG.md](BACKLOG.md) and (for features) [MILESTONES.md](MILESTONES.md):
   - Pull new features from [MILESTONES.md](MILESTONES.md) (`MS-XXX`), mark completed ones `[x]` with commit hash.
   - Move completed items to `Fixed Bugs` / `Added Features` in [BACKLOG.md](BACKLOG.md) with exact commit hashes and IDs.
   - Record any newly discovered bugs under `Open Bugs` in [BACKLOG.md](BACKLOG.md).
3. Update this `AGENTS.md` only when module layout, commands, or hard invariants change (keep it concise).
