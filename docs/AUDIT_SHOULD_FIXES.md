# Audit remediation: should-fix findings 4–14

Later installation: [the audited development build](AUDIT_INSTALLED_BUILD.md) now includes these fixes and passes ten installed smoke checks; foundation remains unchanged/default. Results below describe the preceding qualification checkpoint.

The should-fix findings in [the independent audit](CODE_AUDIT_2026-11-29.md) are addressed in the shared source. GUI, CLI and MCP retain the same project operations and atomic publication. Installed builds are unchanged.

| Finding | Change and targeted coverage |
| --- | --- |
| 4: legacy preset import | Import uses the bounded, validated preset reader and library writer. Invalid names, malformed/oversized/non-UTF-8 files, symlinks, built-in names and case collisions are skipped; existing presets and original files survive. |
| 5–6: permissions and durability | Atomic saves preserve existing permission bits; new files honor umask. File contents are synced before publication and the parent directory afterwards. A failed directory sync reports that publication occurred but crash durability is unconfirmed. Project bindings retain the published fingerprint without marking the GUI clean. |
| 7: GUI access scope | The GUI owns an explicit startup ceiling through JSON `TIMELAPSE_GUI_READ_ROOTS` and `TIMELAPSE_GUI_WRITE_ROOTS`. Requests cannot expand it; narrower client roots still apply. See [bridge setup](M6_GUI_AUTOMATION.md). |
| 8: stale socket startup | Bridge startup errors leave the GUI usable and show a toast. Existing endpoints are preserved rather than deleted automatically. |
| 9: cancelled pending scan | Cancellation completes the pending bridge operation exactly once; active worker completion retains its existing generation checks. |
| 10: worker log decoding | Invalid UTF-8 is replaced when reading worker output, allowing drain/progress handling to continue. |
| 11: abandoned scratch | Export and combined-curve scratch uses owned, marked, locked directories. Subsequent work reclaims only idle valid markers. One-shot children inherit leases; unmarked/user directories, live workers, symlinks and replacement contents are preserved. Cleanup remains tied to the opened directory inode. |
| 12: deleted saves and duplicates | Deleted bound projects can be recreated atomically without replacing a competing new file. Changed existing files still conflict even with overwrite permission. Duplicate crop/timing references are rejected. |
| 13: empty XDG config | Empty `XDG_CONFIG_HOME` uses the home config directory for crop presets. |
| 14: obsolete APIs | Removed unused direct relinking, redundant edit setters, legacy preset entry points, proxy module, playback flag and missing-path helper. Tests use production edit, verified relinking and delivery-preset operations. |

## Validation

**159 guarded integration checks pass**, with no skips, failures or guard/OOM events; the run took 31.22 seconds and peaked at 392.15 MiB charged memory. Separately, 91 focused preset checks and one Deflicker preset regression pass; these overlap other runs and are not added to the integrated total. Agent checks cover storage, model edits and scratch/worker behavior. Guarded integration uses the existing CPU native candidate, actual GTK window, CLI and official SDK MCP clients. Final counts and source/artifact hashes are recorded in `benchmarks/engine/audit-should-fix-validation-2026-11-29.json`.

The first integrated run caught a Btrfs issue: a directory descriptor opened before child creation could initially return a stale listing. Explicit rewind before enumeration fixes both cleanup and sweep. Regression tests pass on Btrfs and tmpfs; the initial failing logs remain alongside the final qualification artifacts. A tiny real systemd scope probe also confirms inherited scratch descriptors survive the host worker wrapper.

## Limits

Persistent preview workers cannot inherit leases for later requests, so their scratch remains unmarked and is cleaned during normal operation only; crash recovery deliberately leaves it alone. Older unmarked scratch is also retained. A non-cooperating same-user rename precisely between the final identity check and directory removal can remove an empty replacement directory; replacement contents are never traversed.

Directory syncing covers shared project/preset saves, not native/media export publication. Physical power-loss recovery, removable/network filesystem behavior, ACL/ownership preservation and other platforms remain unqualified. Non-cooperating writers can still race replacement after the fingerprint check; explicit overwrite does not waive stale-save detection. See [storage semantics](AUDIT_STORAGE_RECOVERY.md).

No full-suite run, broad audit, installation or release was performed. At this checkpoint findings 15–20 remained open; they are addressed by the subsequent [final numbered remediation](AUDIT_FINAL_FINDINGS.md). Still open: [M3 limitations](M3_FORMAT_STORAGE_SESSION.md), broader hardware/platform qualification and human/release acceptance.
