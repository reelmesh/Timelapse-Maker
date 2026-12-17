# Installed audit fixes — 29 November 2026

The `m6-qualification` development branch now includes the source and native audit fixes for findings 1–20. **10 targeted installed smoke checks pass** in 8.42 seconds. Installed commit: `f801d69f06386c408ead7d0d468cd8e658c15a56214b772dfb9dbc8b96966ccc`.

Foundation remains commit `95857d612ff7f82aa1dcfcaea7c90034a68b81e1037dc47b453a09e8b7750c62` and remains the default selection (`x86_64/foundation`). Both were checked before installation and again after smoke tests. Test projects, preferences and media were isolated; original photos were not modified.

The incremental package starts from the previously qualified development runtime and retains its pinned MCP SDK, x265 multilib, private FFmpeg and GPU extensions. It replaces the application package, schema, launcher and the already-qualified native audit candidate. Removing the old package before copying also removes obsolete proxy code. All **4,202 recorded payload files** match the installed deployment by SHA256.

The smoke checks use application code and MCP SDK from `/app`, without injecting source or host SDK paths into installed application subprocesses. They cover:

- Actual GTK import/edit/save through installed stdio MCP, stale revision rejection, scope rejection, external host CLI access and installed CLI project inspection.
- Shared preview resolver identity, absence of the obsolete proxy module, save permission preservation, deleted-file recreation, stale overwrite rejection and extension protection.
- Invalid legacy preset import, empty XDG config fallback and frame-number admission errors through shared operations and installed CLI.
- Native publication with hard links denied, collision preservation, literal percent-path export/still/playback and unchanged source bytes.
- One combined HEVC Main 10 NVENC export with full decoding, plus queued-playback cancellation/lease release under a held decode lock.

Packaging peaked at 513.33 MiB charged memory; smoke checks peaked at 615.98 MiB. Existing guards stayed enabled with no limit/OOM events or guard stops. Existing GTK/GLib deprecation warnings remain. Evidence and hashes: `benchmarks/engine/audit-installed-validation-2026-11-29.json`.

Launch this updated development build explicitly:

```sh
flatpak run --user io.github.reelmesh.PyTimelapseMaker//m6-qualification
```

GUI automation remains opt-in and requires explicit socket/read/write-root configuration; see [bridge setup](M6_GUI_AUTOMATION.md). Normal launch does not enable the bridge.

This is an incremental installed-build smoke gate, not a clean dependency rebuild or public release. No full suite or unchanged broad hardware/soak checks were repeated. [M3 limitations](M3_FORMAT_STORAGE_SESSION.md), [scratch/durability limits](AUDIT_SHOULD_FIXES.md#limits), broader hardware/platform and human/release acceptance remain open.
