# M7 installed preferences candidate

**Installed `m7-preferences`; all six targeted checks pass in 8.13 seconds.** This candidate includes the [preferences packaging fix](M7_UPGRADE_RECOVERY.md) without replacing foundation, `m6-qualification`, `m7-clean` or `master`. Foundation remains the default. Existing branch commits and original configuration hashes match before/after records.

Launch the corrected candidate explicitly:

```sh
flatpak run --user io.github.reelmesh.PyTimelapseMaker//m7-preferences
```

Installed commit: `ea17256827f7247677e91eb7730d7a8459220292143b7ba1c4b15b60e03687c1`.

The candidate reuses the clean build's qualified payload and the corrected schema cache produced by the actual Meson post-install hook during upgrade rehearsal. Compared with `m7-clean`, only `share/glib-2.0/schemas/gschemas.compiled` differs. All 5,197 payload file/symlink entries match the staged candidate before and after checks; Flatpak's additional empty `.ref` marker is checked separately. No application/native/library code changed or dependency rebuild was repeated.

The six installed checks cover:

- Actual GTK Preferences edits, persistent reads from a separate installed CLI process, installed stdio MCP reads/updates/stale-revision rejection, and reopened GTK controls showing those values. Project/history remain unchanged.
- The packaged schema cache contains all eight preference keys with correct typed defaults, with no external schema-directory override.
- CPU payload provenance, notices, absent CUDA/HIP processing modules, and agreement between native capabilities and shared CLI delivery profiles.
- Actual GUI import/edit/save driven through installed MCP, external host CLI connection, installed CLI inspection, stale GUI revisions and scope rejection.
- Atomic saves, retained file permissions, deleted-file recreation, stale overwrite rejection and project-extension protection.

Tests used disposable project/config/cache/data directories and a persistent keyfile settings backend. XDG paths were set inside the sandbox before Gio initialization; actual user preferences were not changed. Existing GTK/GLib deprecation warnings remain. Standard memory/swap/reserve/AC safeguards stayed enabled: package peak 674.84 MiB, smoke peak 361.64 MiB, no guard stops or memory-limit/OOM events.

Local bundle: `build-native-m7-preferences/TimelapseMaker-m7-preferences-2026-11-29.flatpak`.
SHA256: `d232fab8a0f5d9d13932a620ee7ba01d0ddf15ee4897440d7d996889dd4e92df`.
Evidence: `benchmarks/engine/m7-installed-preferences-validation-2026-11-29.json`; raw logs and payload hashes are under `build-native-m7-preferences/qualification/`.

This is an incremental development candidate, not a newly tagged public release. Real-user dconf migration, broader historical upgrade paths, source closure, [M3 limitations](M3_FORMAT_STORAGE_SESSION.md), portable GPU/AMD and human visual/accessibility acceptance remain open. No broad media suite or hardware soak was repeated. The next source-built release must retain the corrected Meson schema-install hook.
