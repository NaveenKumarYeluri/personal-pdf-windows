# Personal PDF Suite — Bug & Feature Backlog

Living tracker of fixed/open bugs and added/planned features so future sessions can pick up items directly without re-auditing the entire codebase.

## Open Bugs

- [ ] **BUG-001** `app/ui/dialogs.py` (`SignatureDialog._load_saved_signatures`): One corrupted base64 entry in `QSettings` causes the outer `try/except` to abort and skip all remaining valid saved signatures.
- [ ] **BUG-002** `app/ui/main_window.py` (`MainWindow._load_recent_files`): Paths differing only in case on Windows are not deduplicated when loaded from `QSettings`.
- [ ] **BUG-003** `app/ui/main_window.py` (`MainWindow.open_pdf_bytes`): Blank or whitespace-only `name` creates an unlabeled tab and `" — Personal PDF Suite"` window title.
- [ ] **BUG-004** `app/core/document_ops.py` (`export_page_image`): Unrecognized `fmt` values are passed straight to PyMuPDF without validating against supported formats (`png`, `jpg`, `jpeg`).
- [ ] **BUG-005** `app/ui/main_window.py` (`MainWindow._on_link_clicked`): Internal jump links with non-finite `to` coordinates (`NaN`/`inf`) are not guarded before calling `scroll_to_rect`.
- [ ] **BUG-006** `app/ui/dialogs.py` (`SignatureDialog._persist_saved_signatures`): Swallows `QSettings` errors silently with no debug logging or fallback notification.

## Planned Features

- [ ] **FEAT-001** `app/ui/sidebar.py` (`SidebarPanel.refresh_thumbnails`): Show live page count badge on the `Pages` tab (`Pages (N)`), matching `Outline (N)` and `Notes (N)`.
- [ ] **FEAT-002** `app/ui/main_window.py` (`MainWindow._close_other_tabs`, `_close_tabs_to_right`): Show status bar feedback reporting how many tabs were closed.
- [ ] **FEAT-003** `app/ui/main_window.py` (`MainWindow._sync_recent_ui`): Display the count on the welcome screen `Recent Files (N)` heading.
- [ ] **FEAT-004** `app/ui/main_window.py` (`MainWindow._on_tab_context_menu`): Add a `Reload from Disk` action for saved tabs whose backing file exists on disk.
- [ ] **FEAT-005** `app/ui/dialogs.py` (`FindReplaceDialog`): Add a `Clear` button or inline clear action to quickly reset Find & Replace inputs.
- [ ] **FEAT-006** `app/ui/sidebar.py` (`SidebarPanel`): Add a live filter box for searching items in the `Outline` and `Notes` tabs on long documents.
- [ ] **FEAT-007** `app/ui/main_window.py` (`MainWindow._on_tab_context_menu`): Add `Reopen Closed Tab (Ctrl+Shift+T)` directly inside the tab context menu when `_closed_file_paths` is non-empty.

## Fixed Bugs (Recent Commits)

- `a82994d` — `fix(dialogs): guard invalid textColor in _RichFormatToolbar._pick_color`
- `b11cc4b` — `fix(engine): prune empty page dicts in remove_in_place_edit`
- `80f19f2` — `fix(engine): clamp TOC page indices to document bounds in get_toc`
- `8c1e46a` — `fix(sidebar): guard locked document in refresh_annotations`
- `bc263e6` — `fix(floating-bar): fall back to black on invalid hex in color picker`
- `0b55829` — `fix(ribbon): keep prev/next buttons consistent for out-of-range page index`
- `8f34f8b` — `fix(print): use clamped page number in preview page label`
- `33ac6b2` — `fix(zoom): clamp displayed zoom label and ignore invalid percentages`
- `8a07aa7` — `fix(metadata): avoid false dirty state when existing metadata field is None`
- `e650b26` — `fix(tabs): stop overwriting rich tab tooltip in _replace_tab_document`
- `54b4b66` — `fix(copy): report healed character count in status bar on Ctrl+C`
- `d38a217` — `fix(bates): guard None start_number and font_size in normalize_bates_config`
- `9848803` — `fix(dialogs): fall back to black on invalid hex in dialog color pickers`
- `ba70058` — `fix(ligatures): preserve literal '?' in URLs and prose during healing`
- `81b5634` — `fix(organizer): preserve multi-selected page order at grid boundaries`
- `b7ccf7a` — `fix(metadata): treat None metadata values as empty strings in MetadataDialog`
- `f01c728` — `fix(ui): use safe document stem for Protect and Extract PDF names`
- `d78b5d4` — `fix(export): align rotated sticky note annotation anchor across PyMuPDF versions`
- `2c63f33` — `fix(dialogs): fall back to black on invalid color strings in _style_color_swatch_btn`
- `f8bcef7` — `fix(ribbon): sync menu Save/Save As/Print/Properties states with open doc`
- `83744ec` — `fix(ribbon): fall back to black on invalid color strings in _make_swatch_icon`
- `3b11134` — `fix(canvas): fall back to black for invalid color strings in _qcolor`

## Added Features (Recent Commits)

- `3e65be7` — `feat(organizer): show total page count in Organize Pages window title`
- `ce76846` — `feat(sidebar): show page dimensions tooltip on Pages thumbnails`
- `1a18808` — `feat(search): show active query tooltip on search match counter`
- `f66f200` — `feat(tabs): add Copy File Name action to tab context menu`
- `3b2d409` — `feat(sidebar): show full title and page tooltips on Outline items`
- `a07b6ba` — `feat(sidebar): show item counts on Outline and Notes tabs`
- `a492ce2` — `feat(tabs): support reopening last closed PDF tab with Ctrl+Shift+T`
- `68782bf` — `feat(organizer): show origin, copy, and rotation details in tooltips`
- `7dfea58` — `feat(sidebar): add Copy Text action to Notes context menu`
- `4bfdb4b` — `feat(tabs): add Open Containing Folder to tab context menu`
- `c6101ae` — `feat(tabs): show page count and unsaved status in document tab tooltips`
- `8beae55` — `feat(window): sync main window title with active document and dirty state`
- `498b4f7` — `feat(tabs): add context menu for Close Other Tabs, Close to Right, and Copy Path`
- `29f575f` — `feat(sidebar): support F2 shortcut to rename selected custom bookmark`
- `6480fae` — `feat(sidebar): support Delete/Backspace shortcut on page thumbnails`
- `d53988b` — `feat(tabs): support middle-click on document tab to close`
- `16ae1d2` — `feat(ui): add Clear Recent Files button to welcome screen`
