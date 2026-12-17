# M7 guarded clean build

Latest result: the schema packaging fix is now included in the separate [installed `m7-preferences` candidate](M7_INSTALLED_PREFERENCES.md), with six targeted checks passing. Existing installed branches remain preserved; the records below describe their original qualification slices.

Subsequent qualification: [isolated upgrade/recovery](M7_UPGRADE_RECOVERY.md) passes, but exposed a missing compiled application-preference schema. Meson packaging is fixed and tested in a disposable candidate; the preserved `m7-clean` installation/bundle does not yet include the fix. The earlier smoke results below remain historical, not complete preference-persistence acceptance.

This gate builds the frozen M7 application snapshot and declared dependencies using the prepared local inputs. It does not copy application files, private FFmpeg/GTK libraries or CUDA modules from an installed development payload. The exact GNOME 51 SDK/platform are external pinned build/runtime prerequisites; the 28 Python dependencies remain verified prebuilt wheels, with matching sdists collected separately.

The standard manifest enables the native CPU-processing worker, software encoders and NVIDIA NVENC delivery. CUDA/HIP processing is disabled. The separately qualified installed development build retains its optional CUDA processing module. Both foundation and `m6-qualification`, including foundation's default selection, are preserved.

The build uses two jobs, downloads disabled, build-cache reuse disabled and automatic tests disabled. The latter avoids intentional memory-failure probes; targeted installed checks follow separately. MemoryHigh 1280 MiB, MemoryMax 2048 MiB, zero swap, 1536 MiB early stop, host/GPU/disk reserves and AC checks remain enabled. No limits are raised to obtain a pass.

A separate local `m7-clean` branch is used for actual Wayland/portal and installed GUI/CLI/MCP smoke checks. Test preferences/projects/media are isolated. No public release, final version or tag is created; the application retains its historical 0.5.1 marker. Source snapshot identity, dependency pins and the new Flatpak commit distinguish this candidate.

Build, packaging and smoke results are recorded in `benchmarks/engine/m7-clean-build-validation-2026-11-29.json`. **Result: clean build passed in 761.65 seconds; all 13 installed smoke checks passed in 6.42 seconds.** No resource-limit/OOM events or guard stops occurred. Build charged-memory peak was 383.43 MiB; smoke peak was 271.58 MiB. Upstream compiler and existing GTK/GLib deprecation warnings remain in the logs.

Installed `m7-clean` commit: `86e08f60a355777ba5cabf689cbec8606430d7b8f21dccb2157bf68a52c84913`. All 5,066 staged payload files match the deployment; Flatpak additionally creates an empty `.ref` marker. The first verification attempt treated that marker as an unexpected file; the corrected check verified the payload and exact empty marker without rebuilding/reinstalling. The failed harness report is retained.

The 13 checks cover actual GUI import/edit/save through installed MCP, host CLI access, stale revisions and file scope, shared save/preset/frame admission protections, native publication without hard links, percent-path export/still/playback, queued playback cancellation, and fully decoded combined HEVC Main 10 exports with software x265 and NVIDIA NVENC. Installed app/SDK imports resolve under `/app`. Packaging checks confirm the new notices, native encoder catalog and absence of inherited CUDA/HIP processing modules.

Foundation remains `95857d612ff7f82aa1dcfcaea7c90034a68b81e1037dc47b453a09e8b7750c62` and default; `m6-qualification` remains `f801d69f06386c408ead7d0d468cd8e658c15a56214b772dfb9dbc8b96966ccc`. These were checked before building and after smoke tests.

Launch this separate candidate explicitly:

```sh
flatpak run --user io.github.reelmesh.PyTimelapseMaker//m7-clean
```

Local bundle: `build-native-m7-clean/TimelapseMaker-m7-clean-2026-11-29.flatpak`. The build input verifier is intentionally a pre-build check; after compilation the new build/state trees are present. The recorded 563 original input files were separately rechecked unchanged after the build.

## Remaining release gates

This is an application/dependency clean-build check within a pinned SDK, not a rebuild of the entire GNOME runtime or Python binary-wheel toolchains. [Native-wheel/runtime source closure](M7_CLEAN_BUILD_PREPARATION.md), portable GPU processing, real AMD/broader-device qualification, existing M3 limitations, human visual/accessibility/artistic acceptance, tagged release identity and distribution review remain open. First installation of a separate branch does not by itself qualify upgrading an existing released app with real user settings/projects. No full suite, repeated broad soak or destructive memory probe is part of this gate.
