# Packaging the native foundation

Current preparation: [M7 release preparation](M7_RELEASE_PREPARATION.md) and [dependency/source inventory](M7_DEPENDENCY_INVENTORY.md). Foundation is preserved; the commands below include historical foundation qualification and are not instructions to overwrite that installed branch.

The source manifest now targets **GNOME 51** and requires `timelapse-render`. The tracked `TimelapseMaker-0.5.1.flatpak` is an older release artifact and is unchanged. This foundation build is a development candidate, not a completed M1 or a new release.

## Dependency build

`packaging/native-dependencies.json` pins official source archives and SHA-256 hashes for FFmpeg 8.1.3, x264 commit `0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee`, and x265 4.2. FFmpeg is built as private shared libraries under `/app/lib/timelapse-maker/ffmpeg`; x264/x265 are explicit library build dependencies under `/app/lib`. VP9 uses GNOME 51's libvpx. Decoder, filter, encoder, muxer and file-protocol allowlists are explicit; automatic optional-library detection is disabled. No HandBrake code or source archive is included.

The worker uses those libraries directly. Managed ICC export additionally links runtime LittleCMS (2.19 in the tested GNOME 51 build); no host color library is copied into the package. Its transitive private-library resolution is checked with `ldd` inside the runtime. FFmpeg executables are disabled in this library build; the restricted headless fallback still uses the runtime's FFmpeg CLI; native framing/playback requires the worker. Native export and still-preview tests run with an empty executable search path to catch accidental CLI dependence. PNG encoding and the image2pipe muxer are explicitly enabled for bounded 16-bit still-preview output; the current delivery catalog is shared across GUI, CLI and MCP.

The standard manifest builds CPU processing (`cuda=disabled`, `hip=disabled`). The local foundation candidate additionally includes the [optional CUDA preview module and verified app-scope containment](FLATPAK_GPU.md). GPU startup requires a real bounded cgroup with zero swap; the manifest exposes its kernel controller files read-only without host-execution or systemd D-Bus permissions. CPU remains the default. Portable GPU toolchain/driver packaging and actual AMD qualification remain release gates.

The tested GNOME 51 SDK/platform contains GTK 4.24.1 and libadwaita 1.10.0. `packaging/gtk.json` supplies app-private GTK 4.24.2 from the official SHA-256-pinned source archive, including introspection data and upstream license files. It preserves the runtime backend ABI, while application startup and sandbox permissions remain Wayland-only. The host toolkit is unchanged. Remove this module and requalify once GNOME 51 supplies GTK 4.24.2 or newer; until then, check GTK security/patch releases as well as runtime updates. `packaging/runtime-baseline.json` records the exact tested SDK/platform commits. The manifest pins the GNOME major branch; CI follows its updates. For historical reproduction, install the recorded commits in a separate Flatpak installation rather than downgrading a shared user runtime. Source hashes plus those commits identify the tested dependency inputs; bit-for-bit reproducibility has not been established.

## Build and CPU checks

Install Flatpak, Flatpak Builder, AppStream Compose and desktop-file-utils. Then:

```sh
flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user -y flathub org.gnome.Platform//51 org.gnome.Sdk//51
sh packaging/check-native.sh
```

The script builds into ignored `build-native-foundation/app`, uses `flatpak build --readonly` for SDK checks without an auxiliary rofiles-fuse mount, creates an isolated test venv using pinned test-only packages, requires the native binary, verifies the loaded GTK/libadwaita versions and runs the CPU integration suite inside the SDK. It deliberately disables the display for this CI run; GPU/display skips are explicit. `.github/workflows/native.yml` runs the same command on pushes and pull requests with read-only repository permissions. Hosted CI execution requires pushing the changes and is not implied by a local pass.

The build excludes local build trees, source photos and old Flatpak bundles from the application source copy. Tests use disposable fixtures. Native decoder coverage includes JPEG, PNG, TIFF and WebP; delivery tests cover every advertised codec, high precision, preflight, corruption, cancellation, short writes and preservation of previous outputs.

Inspect the package:

```sh
flatpak build --readonly build-native-foundation/app /app/bin/timelapse-render --capabilities
flatpak build --readonly build-native-foundation/app ldd /app/bin/timelapse-render
```

## Installed Wayland check

GNOME 51's Glycin image loader needs a real application portal session. `flatpak-builder --run` cannot provide that session here (`run-environ` missing); do not disable image-loader isolation or add host-execution permissions to hide the failure. Test an installed development branch instead:

```sh
flatpak build-export build-native-foundation/repo build-native-foundation/app foundation
flatpak build-bundle build-native-foundation/repo build-native-foundation/TimelapseMaker-foundation.flatpak io.github.reelmesh.PyTimelapseMaker foundation
flatpak install --user -y build-native-foundation/TimelapseMaker-foundation.flatpak
flatpak run --user io.github.reelmesh.PyTimelapseMaker//foundation
```

The branch coexists with the older `master` build; it does not overwrite the tracked release bundle. To run the suite in the installed runtime from the repository:

```sh
flatpak run --user --env=GSETTINGS_BACKEND=memory \
  --env=PTM_TEST_RENDERER=/app/bin/timelapse-render \
  --env=TIMELAPSE_RENDERER=/app/bin/timelapse-render \
  --filesystem="$PWD" --command="$PWD/build-native-foundation/test-env/bin/python" \
  io.github.reelmesh.PyTimelapseMaker//foundation -m pytest -q \
  -k 'not worker_kernel_limits_and_rss_watchdog and not memory_watchdog_failure_cleans_partial_output and not kernel_oom and not scoped_forced_stop'
```

The test venv's Python packages are separate from the application. This run tests the checkout's Python operations against the packaged worker and actual runtime; installed Python-file hashes should also match the build source, and a `/tmp`-cwd import smoke check must resolve `/app`, not the checkout.

## GTK patch validation — 25 November 2026

The app-private GTK 4.24.2 candidate passed **174 SDK tests (20 skipped, 4 deselected)** and **175 installed Wayland tests (19 skipped, 4 deselected)**. The suites overlap. The installed workflow covers import, selection, cropping, save and reopen. A separate smoke imported the installed Python package from `/tmp`, displayed Import/Sequences/Framing, asserted a Wayland display and verified `/app/lib/libgtk-4.so.1.2400.2` alongside runtime libadwaita. Installed Python/assets, worker, GTK and license hashes matched the build; desktop and AppStream validation passed. Existing deprecated ComboBox warnings remain; this is not a full visual/accessibility acceptance pass.

This local build used `--disable-tests`, and pytest excluded `worker_kernel_limits_and_rss_watchdog` and `memory_watchdog_failure_cleans_partial_output`; opt-in cgroup/GPU tests were not enabled. Intentional memory-stop probes were not repeated. Normal CI still runs the native enforcement checks. GTK's own upstream testsuite is not built. Full results and hashes are in `benchmarks/engine/gtk-validation-2026-11-25.json`.

The subsequent [profile qualification](COLOR_AND_MEMORY.md#profile-and-grayscale-qualification-follow-up) rebuild passed 191 SDK tests and 192 installed Wayland tests, with 24/23 skips and four explicit memory-probe deselections. The installed `foundation` branch includes the grayscale unpacking and profile/channel/version rejection fixes. `benchmarks/engine/profile-validation-2026-11-25.json` supersedes the GTK-only artifact for current binary hashes; the earlier validation remains historical.

The subsequent [native still-preview build](NATIVE_RENDERER.md#bounded-native-still-preview) enables PNG/image2pipe and updates the main viewer. It passed 197 SDK tests and 199 installed Wayland tests, with 25/23 skips and four memory-probe deselections. That build is recorded in `benchmarks/engine/still-preview-validation-2026-11-25.json`; previous records remain historical.

The subsequent thumbnail/filmstrip migration reuses the same native binary and private media libraries. `benchmarks/engine/thumbnail-validation-2026-11-25.json` records the updated installed Python modules, tests and source checkpoint. Local validation again excludes intentional memory-stop probes.

The scan/metadata follow-up is recorded in `benchmarks/engine/scan-validation-2026-11-25.json`. It updates Python orchestration and discovery while retaining the native/private-library binaries. Intentional memory-stop probes remain excluded from this local validation.

The virtualized catalog follow-up is recorded in `benchmarks/engine/virtualization-validation-2026-11-25.json`. It changes GTK/Python catalog presentation and CSS without changing the native worker or private media libraries.

## Distribution boundary

This controlled FFmpeg build reports **GPL version 2 or later**; the earlier host-library fixtures reported GPLv3+. Upstream license files are installed under `/app/share/licenses/timelapse-maker`. The application's original MIT source notices remain. A distributed linked build must include the appropriate GPL terms and complete corresponding source/build materials; upstream URLs alone are not the release source package. [FFmpeg licensing guidance](https://ffmpeg.org/legal.html).

For a release, retain the resolved manifest, exact runtime/source revisions, patches (currently none), notices, build instructions and corresponding dependency/application source alongside the binary. Flatpak Builder's `--bundle-sources` can produce source artifacts for review. This development validation has not published a binary or completed that release compliance package.

Release gates also include broader managed-color/display qualification, strict aggregate GPU budgets, packaged GPU tests, accessibility, real-photo acceptance, desktop/AppStream validation and the complete [implementation-plan](IMPLEMENTATION_PLAN.md) checklist. Passing CPU packaging tests does not waive them.

The application module runs three portable-core checks and three real Meson memory-enforcement probes during its normal build. The non-installed test probe explains four additional skips when pytest runs only against installed files; local tests cover those probes and parent cleanup directly. See [COLOR_AND_MEMORY.md](COLOR_AND_MEMORY.md).
