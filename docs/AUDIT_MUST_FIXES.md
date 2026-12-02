# Audit remediation: must-fix findings 1–3

Later installation: [the audited development build](AUDIT_INSTALLED_BUILD.md) now includes these fixes and passes ten installed smoke checks; foundation remains unchanged/default. Results below describe the preceding qualification checkpoint.

The three must-fix findings in [the independent audit](CODE_AUDIT_2026-11-29.md) are fixed in source. **42 targeted checks pass**, including real native media, GUI bridge and SDK MCP coverage. No installation or release was performed.

| Finding | Shared fix | Focused verification |
| --- | --- | --- |
| 1: hard-link-only publication | Python and native Linux publication use `renameat2(RENAME_NOREPLACE)` for new destinations. Only unsupported-operation errors permit an atomic hard-link fallback. Explicit overwrite still uses atomic replacement. The shared output probe now checks publication support before rendering. | Project saves and legacy FFmpeg publishing with links denied; native export under a confirmed EPERM link shim; collisions preserve prior bytes; unsupported publication leaves no partial files. |
| 2: literal `%` in sequence paths | `Sequence.pattern` escapes percent characters in directory/prefix/suffix, preserving the numeric frame token. Export and playback use this pattern; still previews retain literal filenames. | `%`/`%%` path cases, exact RGB16 export, still preview and actual playback cache; distinguishable decoys and originals remain unchanged. |
| 3: project data replacing a video | `ProjectFile.save` requires `.tlmaker` before locks/writes. GUI, CLI and MCP use this guard; the duplicate automation check was removed. | Non-project destinations survive even with explicit overwrite; no lock/file artifacts or binding changes. Valid saves/retries pass across adapters. |

The implementation deliberately retains atomic publication instead of copying bytes into an exclusively created final destination. It also retains loaded-file fingerprint checks: `overwrite=True` does not bypass stale-save protection. Existing competing-writer, deleted-file conflict, explicit-overwrite and failed-save binding checks pass. A narrow independent review checked the new publication paths; the broad audit was not repeated.

The native candidate was rebuilt without rebuilding FFmpeg or changing encoder choices. Qualification used the existing resource guards: compilation peaked at 345.34 MiB and tests at 326.64 MiB charged memory, with no limit/OOM events or guard stops. Tests completed in 5.99 seconds. Existing GTK/GLib deprecation warnings remain. Source and artifact hashes are recorded in `benchmarks/engine/audit-must-fix-validation-2026-11-29.json`.

Physical exFAT/FAT32, removable drives and network volumes were not available for this check; hard-link rejection was simulated. Linux filesystems supporting no-replace rename no longer require hard links. If neither atomic operation is supported, shared export admission fails before encoding; no non-atomic copy fallback is used.

At this checkpoint findings 4–20 remained open. The subsequent [should-fix remediation](AUDIT_SHOULD_FIXES.md) addresses 4–14, including permission preservation, directory sync and deleted-file recreation without weakening changed-file conflicts; findings 15–20 are addressed by the later [final numbered remediation](AUDIT_FINAL_FINDINGS.md). Existing [M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain. The installed `m6-qualification` and foundation builds have not been updated with these fixes.
