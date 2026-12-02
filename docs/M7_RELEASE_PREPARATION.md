# M7 release preparation

Latest result: the schema packaging fix is now included in the separate [installed `m7-preferences` candidate](M7_INSTALLED_PREFERENCES.md), with six targeted checks passing. Existing installed branches remain preserved; the records below describe their original qualification slices.

Subsequent qualification: [isolated upgrade/recovery](M7_UPGRADE_RECOVERY.md) passes, but exposed a missing compiled application-preference schema. Meson packaging is fixed and tested in a disposable candidate; the preserved `m7-clean` installation/bundle does not yet include the fix. The earlier smoke results below remain historical, not complete preference-persistence acceptance.

Subsequent result: [the guarded clean build](M7_CLEAN_BUILD.md) and 13 installed smoke checks now pass in a separate `m7-clean` branch. Foundation and the installed audited development branch are preserved. The preparation records below remain historical.

Next preparation slice: [self-contained offline clean-build inputs and source materials](M7_CLEAN_BUILD_PREPARATION.md) collects the missing GTK/Python/Lensfun materials and records exact runtime inputs. The rehearsal and first snapshot below remain historical artifacts.

M7 preparation is underway; **the Linux release gate is not closed**. No public release, tag, installation or default-branch change is part of this slice. The installed audit build remains the tested application baseline, with foundation preserved.

## Prepared materials

- Updated AppStream descriptions and [development release notes](RELEASE_NOTES_DEVELOPMENT.md), without inventing a final version/date or changing historical release entries. The retained `0.5.1` marker does not identify the modern development payload.
- Refreshed README/user-guide instructions for installed development, current framing/timing, bounded playback, shared CLI/MCP, verified relinking, output replacement and project compatibility.
- [Dependency/source inventory](M7_DEPENDENCY_INVENTORY.md) with machine-readable pins and installed notice hashes. Clean-build recipes now explicitly install the application's MIT notice and original NVIDIA codec headers containing their notices.
- `packaging/prepare-release.py`: deterministic application-source snapshot, embedded/external file manifest and checksums; includes tracked and eligible untracked development files while rejecting symlinks and excluding build/cache/photo/bundle/credential paths. It refuses an existing destination and marks dirty/untagged snapshots as unpublished and not release-ready.
- A local `m7-rehearsal` Flatpak bundle under `build-native-m7/artifacts/`, copied from the installed audited payload with only AppStream metadata and missing notices added. Export/import into a fresh local repository verifies artifact round-trip integrity. Neither installed branch is replaced.
- Available pinned FFmpeg, x264, x265 and NVIDIA-header archives alongside the rehearsal artifact. This is a **partial dependency-source set**, not complete corresponding source. GTK, Python/native-wheel, runtime/extension and calibration reproduction materials remain tracked gaps.

Generate a fresh source snapshot only after freezing the intended tree:

```sh
python packaging/prepare-release.py --output build-native-m7/artifacts/application-source
```

The destination must not already exist. The archive records the actual Git HEAD, dirty status, tags and file hashes; it does not convert an uncommitted tree into a tagged release.

## Targeted checks

Five source-tool checks cover deterministic output, selected untracked files/exclusions, symlink rejection, overwrite refusal and cleanup. AppStream validates offline with the existing uppercase component-ID advisory; desktop metadata validates. A Meson configuration/install with native processing disabled verifies Python/assets and the new application notice without running native memory-stop probes. This is a packaging-layout check, not native/dependency qualification.

The rehearsal payload's application/native/library files remain those from the [ten-check installed audit smoke gate](AUDIT_INSTALLED_BUILD.md); only metadata/notices change. Repeating its media workload would not qualify a clean build. Fresh bundle import verifies all **4,209 payload files**, symlink targets and Flatpak metadata against the exported commit. All application/native/library bytes match the installed audit baseline; only metadata and seven notice files differ. Initial harness attempts required explicit repository initialization and unprivileged OSTree checkout; both failed reports are retained. Source archive hashes and deterministic regeneration are checked separately. Concrete results, artifact identities and guard telemetry are recorded in `benchmarks/engine/m7-preparation-validation-2026-11-29.json`.

## Gates still open

| Gate | Current evidence | Required closure |
| --- | --- | --- |
| Reproducible release identity | Source snapshot and incremental bundle have file hashes; application version remains historical. | Review/checkpoint the complete source, select a release version, tag it and build from that exact revision. |
| Clean build/install/update | Installed audit smoke passes; rehearsal bundle round-trips locally; Python installation layout checked. | Build dependencies and worker from the selected sources without inherited workstation artifacts; verify clean install and update of that artifact. |
| Source/notices | Pins, wheel notices, application/native-header notice recipes and partial archive collection prepared. | Finish dependency/runtime/native-wheel source materials, actual build inputs, Lensfun original XML/extraction recipe and distribution review. |
| Hardware/support scope | Linux CPU and one Quadro RTX 3000/driver combination have recorded qualification. | Resolve portable CUDA packaging; obtain real AMD qualification before claiming AMD support. Other platforms remain M8. |
| Real media/storage/session | Supplied JPEG/MPO catalog and bounded format/session checks recorded. | Complete or explicitly narrow [remaining M3 acceptance](M3_FORMAT_STORAGE_SESSION.md), including physical removable/network storage and longer-session/user feedback. |
| Performance | Historical bounded memory/preview/export baselines exist. | Freeze supported dimensions/hardware and measurable warm/cold targets; verify them in the actual release artifact. The proposed 100 ms feedback/warm playback targets remain targets, not guarantees. |
| Visual/accessibility beta | Approved designs and earlier screen checks exist. | Review every current screen/state at compact/maximized/HiDPI sizes, keyboard/assistive access and real-project artistic behavior with the user. |
| Publication | No release published. | Publish only after the concrete candidate passes agreed technical and visual acceptance. |

The first next technical step is the clean source-build/reproduction gate, including the CPU-manifest versus inherited-CUDA distinction. Human visual/accessibility and physical-device acceptance can proceed independently. [Scratch/durability limits](AUDIT_SHOULD_FIXES.md#limits) remain explicit; audit closure did not waive them. No broad audit, full suite, unchanged soak or destructive memory probe was repeated.
