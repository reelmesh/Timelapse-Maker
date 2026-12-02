# M7 isolated upgrade and recovery rehearsal

Latest result: the schema packaging fix is now included in the separate [installed `m7-preferences` candidate](M7_INSTALLED_PREFERENCES.md), with six targeted checks passing. Existing installed branches remain preserved; the records below describe their original qualification slices.

**Result: the disposable same-branch update, schema-7 → 14 project migration, GUI/CLI/MCP recovery workflow and rollback passed.** Two focused installed tests passed in 4.35 seconds. Foundation, `m6-qualification`, `m7-clean`, `master`, the default selection and original configuration file hashes match their pre-rehearsal state. The temporary branch and remote were removed; local evidence remains under `build-native-m7-upgrade/`.

## Packaging defect found and fixed

The original foundation and clean candidate contained the application schema XML, but their compiled GSettings cache omitted it. The root-level `gnome.compile_schemas()` compiled no application schema and did not update the installed cache. Preferences could fall back to defaults but could not persist through the shared operations. The earlier 13-check clean-build smoke did not cover this installation defect.

`meson.build` now uses `gnome.post_install(glib_compile_schemas: true)`. A native-disabled Meson installation into a disposable absolute prefix exercised the actual hook. Compared with the clean candidate, **only `share/glib-2.0/schemas/gschemas.compiled` changed**; application/native/library bytes did not change. The installed regression explicitly loads the `/app` schema cache without fallback: it failed on unchanged `m7-clean` and passed on the corrected temporary candidate, including all eight keys and typed defaults. Persistent keyfile preference writes then passed through installed CLI and MCP.

This fix is in source and the disposable candidate, **not in any preserved installed branch or the existing clean-build bundle**. The next packaged candidate must include it. Meson skips this hook under `DESTDIR`; direct-prefix installation is required for this hook verification, and any distribution staging via `DESTDIR` needs its normal schema compilation/package trigger.

## Rehearsal scope and results

- Re-exported the unchanged foundation payload into a new temporary branch, then performed a real `flatpak update` of that same ref to the clean payload plus the schema-cache fix. Update alone left all seeded project/settings bytes unchanged.
- The old application code created a schema-7 project with two small PNG frames, crop, timing/hold and delivery settings, plus a saved delivery preset. Because its packaged schema is defective, an explicitly compiled private copy of the **old** schema was used to seed legacy settings. This is a controlled older-build migration fixture, not evidence that foundation's out-of-box preferences worked.
- Actual GTK open/save operations, driven by installed stdio MCP, migrated the project to schema 14 with durable clip identity/source baseline. Save As preserved the original bytes and all crop/timing/delivery values. Installed CLI inspected the migrated file.
- A valid external rewrite caused a stale GUI save to fail even with `overwrite=True`, preserving the external bytes. Moving the media folder produced an offline clip; verified relinking recovered it with unchanged identity, source fingerprint and edits. GUI, installed CLI and standalone MCP agreed on the recovered project.
- Old preference values and delivery-preset bytes survived; new preference keys started at their defaults. MCP changes persisted and were visible in a separate CLI process.
- Actual Flatpak rollback restored the old temporary deployment. Restoring the isolated settings backup allowed the older code to reopen/resave the untouched original project. It correctly rejected the schema-14 save. **Rollback requires the old project backup; downgrading does not convert newer project files.**

The old temporary commit was `3b0a426d407f01c099245dbdbb307b2d4f102c68516845cc8a895c550c202e1d`; the corrected candidate was `7ce8d93d50a64346bfd2f49f1e178e3bed66307f29eae0ebb3c1f44f9fad8422`. These identify temporary re-exports, not new public releases.

The same memory/swap, host/GPU/disk reserve and AC guards remained enabled. Successful update peak was 427.34 MiB, installed workflow peak 316.15 MiB; no guard stops or memory-limit/OOM events occurred. Native/media workloads and broad suites were not repeated.

## Harness corrections and limits

Failed reports are retained. Initial staging omitted Flatpak's export directory; the next attempt exposed the genuine missing schema. Flatpak also overrides special XDG environment values during launch: two new rehearsal files initially landed in its default config. Both were moved into the isolated config after checking they were absent from the saved baseline; original configuration hashes were restored exactly. Subsequent test isolation sets XDG values **inside** the sandbox before importing Gio. No existing configuration file was overwritten. Independent review added a required seeded-preset assertion; its condition was checked against the retained fixture after the passing workflow.

This qualifies one controlled foundation-to-candidate Linux upgrade and recovery path with a private keyfile settings backend. It does not qualify every historical release, real-user dconf migration, physical power loss, filesystem ACL/ownership preservation or arbitrary corrupted settings. Existing [M3 media/storage/session limits](M3_FORMAT_STORAGE_SESSION.md), source closure, portable GPU/AMD support, visual/accessibility acceptance and final tagged-release qualification remain open.

Machine-readable evidence: `benchmarks/engine/m7-upgrade-recovery-validation-2026-11-29.json`. Next: carry the schema fix into the next versioned package, then continue the remaining source/distribution and human acceptance gates. Foundation and the installed development builds remain preserved.
