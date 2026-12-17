# MailProbe Windows UI parity audit

**Target:** approved desktop mockup, v26. **Baseline:** native Windows build `68a8f23`. This is a UI and responsiveness pass, not an SMTP or MIME redesign. Keep Python/Tk, the current semantics, real filenames, and Windows title bars and native dialogs where appropriate. Do not copy the mockup's demonstration data or simulated delivery results.

## What failed in the baseline

The side-by-side screenshot showed the right controls but a different visual hierarchy: group-box captions instead of panel headings, boxed and center-aligned filenames instead of a list, no frame around Header Editor, jagged input columns, and a status label over a separate progress bar rather than a single footer control. The screenshot used different fixtures and window widths; that explains empty attachments and content values, not the styling differences.

I also opened the actual local Tk build with synthetic mail and disabled networking. At approximately 96 DPI, scripted Advanced resize steps took about **285 ms median with 3 files per list** and **529 ms median with 45** in one run. A separately profiled run measured **310 ms with 12** and **436 ms with 45**. These are event-queue settle times, not frame-rate claims. Most runtime was in Tk/native layout. Fifteen resize steps called the canvas width callback 88–90 times and the region callback 135–137 times. Advanced's two top panels differed by 4 px in both y-position and height at 850×730. Options used a 29 px footer versus 45 px on Quick/Advanced/Log, and Log's content started 4 px higher. At the minimum window with larger Tk fonts, the header viewport shrank to 49 px.

## P0: smooth resizing and fixed frame

- Use one content frame and one footer. Keep nav, content top, footer top, and control heights stable when changing views, toggling Log, or swapping Send for Stop. Validation or a long status must not push the content or footer.
- Separate pixel resize from mode changes and data changes. Bind window resize to the window only; coalesce work, cache the last applied dimensions and wide/narrow mode, and skip no-op geometry writes. Keep scroll gutters stable so showing a scrollbar cannot trigger another layout. Do not rebuild rows or recompute MIME/SMTP on resize. At realistic list sizes, constrain layout/redraw to visible rows if native child windows still dominate after eliminating repeated work.
- Benchmark the same local Windows build, fixtures, and size sequence before and after. Verify drag-like steps within one size band, repeated threshold crossing, vertical-only changes, and return to the original size. Reject visible hitching; aim for ordinary resize steps comfortably below 50 ms on that machine, and investigate anything repeatedly above 100 ms. Report representative median and tail, not the best run only.
- Check default size, minimum size, maximized, and higher text scaling; actual Windows 125/150% is stronger evidence than Tk scaling simulation. Never cover the footer or make the pinned header rows unreachable. Preserve keyboard focus, draft edits, scroll position, and tab order while resizing.

## P1: recreate the reference's visual system

| Area | Required change and check |
| --- | --- |
| Shell and navigation | Consistent ~24 px desktop gutters, coherent spacing between Quick Send, Advanced, and the Options gear, and Save/Load aligned right only in Advanced. Neutral gray surface, thin borders, stronger in-panel headings, comfortable labels. Selected nav gets a pale blue fill/edge, not the keyboard outline. Save lights up blue only when the setup is dirty. |
| Buttons and icons | One rounded treatment and height system for regular, primary, icon, and footer controls. Give gear, save, folder, lock, reset, remove, and search a consistent weight and centered placement. Keep native focus and keyboard behavior. Do not depend on emoji or font fallbacks for essential symbols. |
| Quick Send | Flat Template/From/To rows, no enclosing Message box. Template spans the available width; From and To align on both ends, with Use template adjacent to From. Below, Send history fills the rest in a padded panel with an understated Time / Send / Result heading row and a real empty state. |
| Advanced file panels | Two equally high panels with aligned top and bottom edges, inset headings, consistent row heights, and their own scrollbars. Use plain left-aligned filenames rather than full-width boxed buttons; selected template has a full-row pale-blue fill and blue leading rail, independent of the inclusion checkbox. Keep Weight inputs in one column. Attachments use checkbox, filename, one placement dropdown, and gear, with room for the name and no global routing control. Stack cleanly when too narrow. |
| Header Editor | Frame the complete editor. Put the filename and Header Editor on one line, with an unobtrusive Edited in memory marker that never crowds them. Use a placeholder-style Search headers field, Add standard and Add custom aligned alongside, and an inset divider. Keep the toolbar fixed and scroll only the rows. |
| Header rows | One shared grid for name, value, lock/X, and reset so a long header cannot move the value edge. Use a readable truncation treatment and expose the full name. Give pale blue imported, gray default, and white edited fields enough inset padding; do not rely on color alone. Keep To, From, Subject, Date pinned and permanently non-removable. Show one To field for the selected template, without a batch-wide duplicate. |
| Footer and Log | One bordered status/progress surface with status text inside it; then Log; then one blue Send [quantity] control with the count visually inset and independently focusable. All at the same height with stable anchors. Preserve Quick's fixed 1, the Advanced count, the active send mode, and red Stop / Stopping. Log swaps only the center for the white read-only scrollable surface, with the sending controls unchanged. Keep the Log send context clear without re-sizing the button. |
| Options | Same gray panel surfaces and controls. SMTP on the left, Sending above Diagnostics on the right; Diagnostics fills down to line up with SMTP. File folders spans below. Headings inside their panels, no visible page title/subtitle or File folders helper paragraph. Save/Discard use the same footer height and clear clean/dirty states. Keep Options controls reachable with keyboard at small sizes. |
| Dialogs | Add Standard, Attachment Options, Save, and Load share a compact centered dialog style, calm backdrop, padded fields, and equal action-button sizes. Add Standard has a single search field at the top and scrolls just the results. Attachment Options shows the title and filename, compact two-column fields, always-open header preview, then Reset / Cancel / Apply of equal size with blue Apply. Escape closes; focus returns to the control that opened it. Keep native folder chooser chrome native. |

## P2: evidence required before handoff

1. Compare matched fixture screenshots at the same client size: Quick Send, populated Advanced, Options, Log, Add Standard, Attachment Options, Save, and Load. Include both default and edited headers, long filenames, more files than fit, empty folders, disabled controls, and unsaved setup states.
2. Exercise keyboard-only navigation, focused vs selected visuals, valid and invalid header edits, modal focus return, and scrolling to the final header. Confirm no footer jumps from status messages, Log toggles, or Stop.
3. Run existing offline tests with fake SMTP plus the Windows resize/layout comparison. Report what was measured, what was seen, and what was not verified. Never send real email for this audit.


## Initial candidate review outcome

**Hold.** This local candidate is not approved as a match for the mockup. No candidate release or push.

- Passed on the actual Windows checkout: same content and footer bounds in Quick Send, Advanced, Options, and Log; 24 px desktop gutters, 44 px shared footer, 112 px Send control at 100%; equal Advanced list heights in wide layout; two usable header rows at the higher-scale minimum (125 px viewport at the actual 485×605 minimum with simulated 150% Tk scaling). This verifies layout, not how every pixel looks at actual Windows high DPI.
- Passed: all offline Windows tests (69 discovered, 67 passed, two platform-specific skips). Additional native synthetic checks covered Options alignment and dirty/default state, equal modal action geometry, empty/full/partial Load, Escape/Cancel, restored To, and focus/grab release. Fixed the setup-load identity probe so harmless Windows ctime differences do not mislabel an unchanged file. No SMTP or production settings used.
- Still open: independent mixed-width/height Advanced resize took 155 ms median / 176 ms max with three fixture files per list; 186 / 232 ms with twelve. Standalone same-process isolation with twelve found 162 ms median normally, 116 ms without native header controls, 107 ms without the two lists' native controls, and 63 ms without all three sets; viewport geometry was held constant. This is a distributed Tk paint bottleneck, not SMTP or one misplaced widget.
- Rejected experiments: image-backed rounded chrome regressed native paint; trailing resize debounce deferred work without a net gain; a temporary Canvas sketch retained exact focus/scroll on restore but cut the matched resize burst only 21% (586 to 461 ms including final paint) and introduced interim visual mismatch. None of these experiments is shipped.
- Visual gate still open: re-measure the real native pixels for all views and dialogs at matched size and scaling, not just widget bounds. Native rounded corners, modal backdrop, and focus appearance are not assumed identical to the reference. Current native controls preserve ordinary keyboard navigation and do not add a UI library.


## December 17 follow-up

- Unified neutral field borders, focus treatment, and selection colors. The Windows Tk style check covered 64 field/state combinations and 12 button/state combinations. This does not establish exact pixel parity.
- Reorganized app code under `mailprobe/` and tests under `tests/`. The desktop launch command stays the same; the CLI is now `python -m mailprobe`.
- Advanced To is now per template. Offline tests cover separate To/Cc values, wire and SMTP-envelope behavior, legacy setup migration, and switching drafts without losing edits. No real mail was sent.
- Resize performance still needs a fresh native benchmark. The previous measurements are baseline evidence, not claims about the latest revision.
