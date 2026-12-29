# Personal PDF Suite — Bug & Feature Backlog

> **AI agents:** read [AGENTS.md](AGENTS.md) first for the low-token module map, commands, and invariants. Update this file on every work session.

Living tracker of fixed/open bugs and added/planned features so future sessions can pick up items directly without re-auditing the entire codebase.

## Open Bugs

None currently queued. (Minor cleanup candidate: remove unused `compare_pdfs`, `inspect_digital_signatures`, `inspect_security`, `search_and_redact_pdf` imports from `app/ui/main_window.py` after `MS-033`–`MS-036` moved those calls into dedicated dialogs.)

## Planned Features

> **Milestone rule:** All new `feat(...)` tasks are now pulled from [MILESTONES.md](MILESTONES.md) (`MS-001`..`MS-040`, imported as reference from [storytold/pdfcraft](https://github.com/storytold/pdfcraft)).

All tracked milestones `MS-001`..`MS-040` are complete (including `FEAT-040` and `FEAT-041`, resolved in `MS-040` `82ce495`).

## Fixed Bugs (Recent Commits)

- `f3a763e` — `fix(signatures): support inline /V dict and validate ByteRange [BUG-072]`
- `5a03597` — `fix(cli): validate format and dpi before creating output dir [BUG-071]`
- `7535041` — `fix(security): allow unlock_pdf on unencrypted PDF with empty/None password [BUG-070]`
- `e4d3d8a` — `fix(forms): preserve signature widgets during reset_form_fields [BUG-069]`
- `4982015` — `fix(ocr): reuse open document instead of re-opening in ocr_pdf_tesseract [BUG-068]`
- `3e8dc9d` — `fix(compare): guard non-bytes inputs and avoid doc_a leak on error [BUG-067]`
- `e5dddd9` — `fix(redact): match multi-word regex patterns across full lines [BUG-066]`
- `f59f2fe` — `fix(measure): validate positive finite scale in measurement helpers [BUG-065]`
- `39914d9` — `fix(security): read raw /Encrypt /P permissions in inspect_security [BUG-064]`
- `c8d9f68` — `fix(forms): guard invalid rect coords in add_form_field [BUG-063]`

- `dd3e828` — `fix(pages): guard invalid current_page_zero in PageBoxesDialog.__init__ [BUG-062]`
- `447735a` — `fix(pages): guard invalid page args in CropPagesDialog.__init__ [BUG-061]`
- `18c4203` — `fix(forms): escape CR/LF newlines in FDF strings [BUG-060]`
- `56abee1` — `fix(pages): guard non-numeric dimensions in resize_pages [BUG-059]`
- `5f0fbf0` — `fix(print): reject non-string mode in impose_pages [BUG-058]`
- `39900bb` — `fix(pages): guard invalid page_idx in get_page_boxes [BUG-057]`
- `ba39b33` — `fix(forms): guard non-bytes data in import_form_data [BUG-056]`
- `4c9a0d6` — `fix(forms): guard page_idx and max_len in update_form_field_properties [BUG-055]`
- `53883e1` — `fix(pages): guard invalid rect coords in set_page_box [BUG-054]`
- `aa70755` — `fix(notes): persist StickyNote status and replies on save/reopen [BUG-053]`
- `790c8fb` — `fix(metadata): guard non-dict meta in update_metadata [BUG-052]`
- `2ad24dc` — `fix(bates): ignore non-dict config in BatesDialog.__init__ [BUG-050]`
- `b80ebcd` — `fix(bates): guard non-dict input in normalize_bates_config [BUG-051]`
- `2c22400` — `fix(notes): guard non-string args in StickyNoteDialog.__init__ [BUG-049]`
- `60c5655` — `fix(attachments): guard invalid size metadata in list_attachments [BUG-048]`
- `88cf233` — `fix(palette): guard non-string query in CommandPaletteDialog._populate [BUG-047]`
- `1f5bd96` — `fix(optimize): guard invalid numeric params in optimize_pdf [BUG-046]`
- `070ea28` — `fix(attachments): guard non-string name in extract/remove_attachment [BUG-045]`
- `472ca94` — `fix(attachments): guard invalid args in add_attachment [BUG-044]`
- `629cd21` — `fix(split): guard invalid total_pages in SplitDialog.__init__ [BUG-043]`
- `7ed29e4` — `fix(sidebar): guard non-string query in SidebarPanel._filter_list_widget` (**BUG-042**)
- `73be7d4` — `fix(ribbon): fall back to black on invalid color in SelectionPropertiesBar._pick_color` (**BUG-041**)
- `c32ee93` — `fix(ribbon): guard invalid values in _normalize_angle_deg` (**BUG-040**)
- `e3f6b82` — `fix(metadata): guard non-dict meta in MetadataDialog.__init__` (**BUG-039**)
- `ed85022` — `fix(ligatures): guard non-string inputs in heal_pdf_text` (**BUG-038**)
- `389aa2c` — `fix(print): reuse _clean_pdf_stem in PdfPrintDialog._on_print_clicked` (**BUG-037**)
- `b5d9934` — `fix(export): validate page_idx and non-string fmt in export_page_image` (**BUG-036**)
- `0820553` — `fix(security): guard non-string password in encrypt_pdf_aes256` (**BUG-035**)
- `bd7fa83` — `fix(bates): guard non-string fmt_str and prefix in format_bates_label` (**BUG-034**)
- `88e945a` — `fix(dialogs): guard untyped numeric values in Watermark/Stamp/Overlay dialogs` (**BUG-033**)
- `5ab98dd` — `fix(split): guard non-string range_str in parse_page_ranges` (**BUG-032**)
- `13dbae4` — `fix(split): guard non-string base_name in _clean_pdf_stem` (**BUG-031**)
- `6969511` — `fix(signature): guard non-string name and color_hex in render_typed_signature_png` (**BUG-030**)
- `a7349be` — `fix(color): guard non-string inputs in _hex_to_rgb01` (**BUG-029**)
- `421f956` — `fix(bates): reuse normalize_bates_config in BatesDialog.__init__` (**BUG-028**)
- `8bbcf5c` — `fix(icons): guard invalid size and color strings in make_icon` (**BUG-027**)
- `c875536` — `fix(signature): guard invalid threshold values in extract_signature_ink_bytes` (**BUG-026**)
- `8ec69b4` — `fix(dialogs): guard non-finite and invalid values in _norm_dialog_angle` (**BUG-025**)
- `c69f24f` — `fix(bates): guard bool and invalid numeric fields in normalize_bates_config` (**BUG-024**)
- `6de7353` — `fix(split): pass open document name to SplitDialog for filename preview` (**BUG-023**)
- `aeeb497` — `fix(organize): skip malformed TOC entries in organize_pages` (**BUG-022**)
- `8ddfe47` — `fix(split): skip malformed TOC entries in _remap_toc_for_page_range` (**BUG-021**)
- `b02fb4e` — `fix(merge): clamp outline page numbers to each source PDF bounds` (**BUG-020**)
- `2d73139` — `fix(split): validate total_pages is a positive integer in parse_page_ranges` (**BUG-019**)
- `a548db8` — `fix(split): use re.ASCII for digit matching in parse_page_ranges` (**BUG-018**)
- `bd76f6b` — `fix(io): use unique temp file in write_bytes_atomic and guard cleanup` (**BUG-017**)
- `ee7e32b` — `fix(metadata): normalize None values to empty strings in update_metadata` (**BUG-016**)
- `05730aa` — `fix(watermark): guard non-finite opacity/angle and invalid font_size` (**BUG-015**)
- `863fff9` — `fix(export): validate dpi strictly in export_page_image` (**BUG-014**)
- `6d3a17d` — `fix(links): report status warning when opening external link fails` (**BUG-013**)
- `39c6e21` — `fix(split): validate pages_per_file strictly in split_pdf_every_n` (**BUG-012**)
- `d8cd99e` — `fix(tabs): report status warning when Open Containing Folder fails` (**BUG-011**)
- `2070639` — `fix(tabs): guard invalid index in _close_tabs_to_left and _close_tabs_to_right` (**BUG-010**)
- `1acb517` — `fix(signature): support force reload of saved signatures from QSettings` (**BUG-009**)
- `d45e20d` — `fix(zoom): ignore non-positive or non-finite factor in step_zoom` (**BUG-008**)
- `f9886f1` — `fix(print): deduplicate repeated pages in custom print ranges` (**BUG-007**)
- `2548a59` — `fix(signature): log QSettings errors when loading/persisting signatures` (**BUG-006**)
- `e53a378` — `fix(links): guard non-finite target coordinates in _on_link_clicked` (**BUG-005**)
- `fc5370d` — `fix(export): validate image format in export_page_image` (**BUG-004**)
- `2745046` — `fix(ui): fall back to 'document.pdf' for blank name in open_pdf_bytes` (**BUG-003**)
- `2045bf8` — `fix(recent): deduplicate case-insensitive paths in _load_recent_files` (**BUG-002**)
- `046bd7b` — `fix(signature): skip corrupted saved signatures without dropping valid ones` (**BUG-001**)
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

- `82ce495` — `feat(polish): add Organizer extract count and share _safe_qcolor in ribbon [MS-040]`
- `165b148` — `feat(cli): add compare, redact, security, signatures, unlock, crop, resize, impose, ocr-detect [MS-039]`
- `3426665` — `feat(export): add ExportImagesDialog with DPI, format, and scope preview [MS-038]`
- `4d7b155` — `feat(measure): add MeasurementsDialog with scale presets and CSV export [MS-037]`
- `4a9bb65` — `feat(signatures): add SignaturesDialog inspector with jump-to-page [MS-036]`
- `b83cfa2` — `feat(security): add SecurityDialog with unlock action [MS-035]`
- `8c10845` — `feat(compare): add CompareDialog with visual diff and text diff viewer [MS-034]`
- `38a3f8d` — `feat(redact): add SearchRedactDialog with PII presets and preview [MS-033]`
- `237508a` — `feat(mcp): add opt-in local stdio MCP server [MS-032]`
- `56834b0` — `feat(automation): add shared headless tool registry [MS-031]`
- `07d0c76` — `feat(cli): add headless CLI (python -m app.cli) [MS-030]`
- `27e8a07` — `feat(measure): add calibrated 2D measurements and CSV export [MS-029]`
- `015e24f` — `feat(ocr): add scanned-page detection and local Tesseract OCR helper [MS-028]`
- `7fca69d` — `feat(compare): add Compare Two PDFs helper and action [MS-027]`
- `c1bf5d7` — `feat(security): add Security & Permissions inspector and unlock save [MS-026]`
- `d5fa86d` — `feat(signatures): add local PKCS#12 signing hook [MS-025]`
- `a5450d3` — `feat(signatures): add Digital Signature Inspector helper and action [MS-024]`
- `d11206b` — `feat(redact): add search-and-redact regex/text audit helper [MS-023]`
- `98789b7` — `feat(forms): add Reset Form and required-field validation [MS-022]`
- `3b1763c` — `feat(forms): add interactive form field creation helper and dialog [MS-021]`
- `077279d` — `feat(forms): add Form Field Properties inspector dialog [MS-020]`
- `c109aec` — `feat(forms): add JSON/FDF/XFDF form data import and export [MS-019]`
- `4e5ee13` — `feat(print): add 2-up, 4-up, and booklet imposition in PdfPrintDialog [MS-018]`
- `a7209d8` — `feat(pages): add Resize / Scale Pages helper and dialog [MS-017]`
- `2a9beb1` — `feat(pages): add Page Boxes inspector and editor [MS-016]`
- `8eec449` — `feat(pages): add Crop Pages helper and dialog [MS-015]`
- `40f0e0e` — `feat(outline): add Bookmark / Outline tree editor [MS-014]`
- `9542b9e` — `feat(export): ensure explicit annotation appearance streams (/AP) [MS-013]`
- `5cd9dea` — `feat(review): add review status and Notes filtering [MS-012]`
- `acf6c82` — `feat(comments): add threaded comment replies on StickyNote [MS-011]`
- `ee96aad` — `feat(optimize): add Optimize / Compress PDF helper and dialog [MS-010]`
- `2746f34` — `feat(save): add incremental (fearless) save mode [MS-009]`
- `c6605e4` — `feat(security): add Sanitize Document helper and dialog [MS-008]`
- `dde44e1` — `feat(attachments): add embedded file attachments manager [MS-007]`
- `40282c5` — `feat(layers): add OCG Layers panel in SidebarPanel [MS-006]`
- `0197609` — `feat(view): persist zoom fit mode across restarts [MS-005]`
- `017e6dc` — `feat(labels): support logical PDF page labels in engine, sidebar, and ribbon [MS-004]`
- `6305d1c` — `feat(view): add Dark-Page / Inverted reading mode [MS-003]`
- `ade280b` — `feat(view): add Two-Up spread view mode with cover page toggle [MS-002]`
- `f5f89f7` — `feat(palette): add Command Palette dialog (Ctrl+K) [MS-001]`
- `9edac49` — `feat(organizer): show pending rotated count on Reset Rot. button` (**FEAT-039**)
- `bf81c50` — `feat(split): add Reset button and clear button in SplitDialog` (**FEAT-038**)
- `f5bf94a` — `feat(sidebar): show live match count tooltip on filter boxes` (**FEAT-037**)
- `af507db` — `feat(find-replace): sync Swap and Clear enabled states with inputs` (**FEAT-036**)
- `eafa6a4` — `feat(split): drop redundant local import and verify non-string doc_name` (**FEAT-035**)
- `1d73622` — `feat(find-replace): add Swap button to FindReplaceDialog` (**FEAT-034**)
- `9e4214f` — `feat(overlay): add Reset Defaults button in OverlayTransformDialog` (**FEAT-033**)
- `561776b` — `feat(metadata): add Reset Changes button in MetadataDialog` (**FEAT-032**)
- `a301f26` — `feat(bates): add Reset Defaults button in BatesDialog` (**FEAT-031**)
- `6f109df` — `feat(stamp): add Reset Defaults button in StampPropertiesDialog` (**FEAT-030**)
- `8c36baa` — `feat(bates): show first and last page range preview in BatesDialog` (**FEAT-029**)
- `b980056` — `feat(watermark): add Reset Defaults button in WatermarkDialog` (**FEAT-028**)
- `691899f` — `feat(merge): add Reverse Order button to MergeDialog` (**FEAT-027**)
- `1475300` — `feat(metadata): show live modified-field count in MetadataDialog` (**FEAT-026**)
- `0271e4d` — `feat(bates): add compact spec summary label in BatesDialog` (**FEAT-025**)
- `719b60a` — `feat(protect): add live password strength indicator in ProtectDialog` (**FEAT-024**)
- `97e4053` — `feat(pages): navigate to newly inserted blank page with status message` (**FEAT-023**)
- `c872d77` — `feat(metadata): add Clear All Fields button in MetadataDialog` (**FEAT-022**)
- `9a73606` — `feat(overlay): add live transform summary in OverlayTransformDialog` (**FEAT-021**)
- `6b2507b` — `feat(stamp): add live spec summary label in StampPropertiesDialog` (**FEAT-020**)
- `0345ab6` — `feat(watermark): add live spec summary label in WatermarkDialog` (**FEAT-019**)
- `1ce989d` — `feat(split): show sample first output filename preview in SplitDialog` (**FEAT-018**)
- `df8e2a9` — `feat(merge): add Clear All button to MergeDialog` (**FEAT-017**)
- `bbdee49` — `feat(organizer): show keyboard shortcut hint beside status label` (**FEAT-016**)
- `c1e2ddb` — `feat(merge): show total combined file size in MergeDialog summary` (**FEAT-015**)
- `4452115` — `feat(merge): show file size and path tooltips on MergeDialog entries` (**FEAT-014**)
- `b1d8dc9` — `feat(organizer): add Invert Selection shortcut (Ctrl+I)` (**FEAT-013**)
- `769bc15` — `feat(sidebar): add live filter boxes to Outline and Notes tabs` (**FEAT-006**)
- `1072a3d` — `feat(organizer): add Reset Rotations action for pending rotations` (**FEAT-012**)
- `59c29ab` — `feat(tabs): add Save and Save As actions to tab context menu` (**FEAT-011**)
- `6a1641d` — `feat(tabs): restore clamped page after Reload from Disk` (**FEAT-010**)
- `5c5648e` — `feat(tabs): add Close Tabs to the Left to tab context menu` (**FEAT-009**)
- `392122a` — `feat(print): show duplicate-page notice in custom print range status` (**FEAT-008**)
- `61dd9ba` — `feat(tabs): add Reopen Closed Tab to tab context menu` (**FEAT-007**)
- `b95aec2` — `feat(find-replace): add Clear button to FindReplaceDialog` (**FEAT-005**)
- `5bf0872` — `feat(tabs): add Reload from Disk action to tab context menu` (**FEAT-004**)
- `f5f2517` — `feat(welcome): show count on Recent Files header` (**FEAT-003**)
- `e222fb8` — `feat(tabs): report closed tab count in status bar on batch close` (**FEAT-002**)
- `7bebb6f` — `feat(sidebar): show live page count badge on Pages tab` (**FEAT-001**)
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
