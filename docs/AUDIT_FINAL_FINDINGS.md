# Audit remediation: findings 15–20

Later installation: [the audited development build](AUDIT_INSTALLED_BUILD.md) now includes these fixes and passes ten installed smoke checks; foundation remains unchanged/default. Results below describe the preceding qualification checkpoint.

This slice addresses the six remaining numbered findings from the [independent audit](CODE_AUDIT_2026-11-29.md). Changes stay in shared operations and existing adapters. Atomic publication, stale-file fingerprints and revision checks are retained; no installation or release is performed.

| Finding | Change | Focused coverage |
| --- | --- | --- |
| 15: repeated catalog lookup | Build reference sets, clip-ID indexes and override dictionaries once per operation, without retaining mutable caches across edits. | Large synthetic catalogs, lookup counts and invalid/offline override behavior. |
| 16: duplicated preview resolution | CLI and MCP use `operations.preview_target` for clip and timeline targets. | Invalid/ambiguous targets, offline clips, clip/local frame mapping and combined timeline preview parity. |
| 17: client deadline | Preserve the client's extra second when receiving a response; server request limits remain unchanged. | Delayed dispatch plus handler completion after the old client deadline succeeds once. |
| 18: symlink ancestors | Resolve the parent directory before checking ownership/private mode; retain socket-leaf symlink rejection and endpoint protection. | Alias paths connect, existing endpoints survive, alias retargeting cannot redirect shutdown cleanup. |
| 19: frame-number overflow | Shared scanning rejects image frame numbers above 2147483647 with a filename-specific error before native execution. Non-image files and directories remain ignored. | Maximum boundary, padding, timestamp-sized numbers and shared GUI operation/CLI/MCP service errors. |
| 20: playback close waits for export | Queued preparation waits for the decode lock in cancellable 100 ms intervals and rechecks cancellation after acquisition. | Close releases the playback lease while the simulated export lock remains held, with no cancelled decode; persistent/nonpersistent workers and acquisition race covered. |

**120 guarded checks passed**, including actual GUI playback/export, CLI and official MCP timeline previews, native queued-playback cancellation and save-protection regressions. The run took 19.57 seconds, peaked at 333.18 MiB charged memory and had no guard stops or OOM events. Separately, 126 focused operation/adapter checks and eight frame-number checks passed; counts overlap and are not summed. Initial socket tests were blocked by sandbox bind restrictions and subsequently passed in the guarded environment.

Qualification results and artifact hashes are recorded in `benchmarks/engine/audit-final-validation-2026-11-29.json`. Existing guards remain unchanged. Native source is unchanged; the previously qualified native candidate is reused.

The large-catalog checks verify lookup structure and behavior, not a universal wall-clock performance claim. Symlink-root behavior is simulated on this Linux machine; Fedora Atomic itself is not qualified. The timeout margin reduces the reported deadline mismatch but is not a transaction acknowledgement guarantee if a client disconnects or the GUI stalls indefinitely.

Existing [M3 limitations](M3_FORMAT_STORAGE_SESSION.md), broader hardware/platform and human/release acceptance remain open. [Prior scratch and durability boundaries](AUDIT_SHOULD_FIXES.md#limits) still apply. The audit's three unnumbered observations were outside this slice. No full-suite run, broad audit or new installation was performed.
