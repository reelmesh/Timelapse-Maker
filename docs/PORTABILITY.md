# Early portable-core checks

The release target remains Linux/Wayland. This check keeps the headless editing model and C++ resampling tables buildable independently while Windows/macOS application ports remain future work. Passing it does **not** qualify a Windows/macOS renderer or desktop application.

## What is covered

`.github/workflows/portable-core.yml` runs on Ubuntu 24.04 with Python 3.14. The Windows 2025 and macOS 15 jobs were removed on 17 December 2026: Windows and macOS versions are planned much later. Their first hosted run failed because seven modules import `fcntl` (Windows) and because a preset-name capitalization check does not raise on a case-insensitive filesystem (macOS). Fix both and restore the jobs when porting. Windows requests the MSVC environment through Meson's `vsenv` option; other systems use their default C++ compiler. Actions and test-tool versions are pinned. The Ubuntu job passes on GitHub (first hosted run: 17 December 2026).

The standalone Meson project in `tests/native/portable` compiles the actual `native/resample.hpp` without GTK, FFmpeg, LittleCMS, CUDA, HIP or Linux headers. It checks plugin data-layout assumptions, exact identity/crop indices, bounded finite resampling weights, constant-image preservation during enlargement/reduction, and invalid/overflowing coordinates. Its checks remain active in release builds. The same three checks are registered in the normal native build.

The Python job runs existing project/history, settings/preset serialization, sequence discovery, timing/planning and runner tests. Additional checks prohibit GUI dependencies during core imports, save/reopen and relink real Unicode/dollar-sign paths, preserve crops during Save As, and exchange progress/log messages with a real child process. Two FFmpeg CLI integration tests are explicitly deselected; renderer/GPU/display/controller tests belong to their separate qualification suites. Preset storage-location selection and platform-specific process termination are not qualified by mocked runner/preset tests.

## Reproduce locally

Install test tools into an isolated environment using `packaging/portable-test-requirements.txt`, then run from the repository root:

```sh
meson setup build-native-portable tests/native/portable --buildtype=release -Dvsenv=true
meson compile -C build-native-portable
meson test -C build-native-portable --print-errorlogs
python -m pytest -q tests/test_engine.py tests/test_project.py tests/test_presets.py tests/test_runner.py tests/test_portable.py -k "not slow_retime_keeps_every_source_frame and not curved_retimes_keep_the_requested_duration"
```

On the current Linux host, GCC and Clang release builds each passed all three C++ checks; the UBSan build also passed. All 74 selected Python checks passed. The new invalid-origin case first reproduced signed integer overflow in `origin + x`; the shared `Axis` constructor now rejects any range whose final index would overflow. Existing GPU entry points already validate crop bounds, so normal valid projects were not exposed to that extreme input. Six NVIDIA numerical/stride/budget checks passed after rebuilding the module. No deliberate memory-kill test was rerun for this slice.

Exact hashes, compiler versions and outcomes are in [the portability record](../benchmarks/engine/portable-validation-2026-11-25.json). Linux Clang is not Apple Clang, and neither local compiler run is evidence of MSVC execution. Windows/macOS remain pending the actual hosted jobs.

## Full-renderer boundaries still to port

| Area | Current implementation | Required qualification |
| --- | --- | --- |
| Memory and cancellation | Linux limits, `/proc`, cgroup verification and systemd scopes | Native platform resource enforcement and forced-stop cleanup; no empty/no-op limit implementation |
| File I/O and commit | POSIX `access`, `fseeko`, `ftello`, `fsync`; narrow strings passed to C/FFmpeg | Unicode/wide paths, large-file seeking, flush/replace behavior, output preservation and filesystem errors on each OS |
| GPU loading | `dlopen`/`dlsym`, `.so` names, Linux search paths | Platform loader, symbol exports/ABI, dependency lookup and separately qualified devices/backends |
| Media and color | Linux FFmpeg/LittleCMS builds and color fixtures | Matching platform libraries, compiler ABI, encoder/profile precision and dependency provenance |
| Build/install | GTK/schema installation, Linux private-library RPATH | Platform packaging, dependency paths, signing/distribution and corresponding source |
| GUI and preferences | Wayland requirement and GNOME integration | Separate platform UI/display integration and native settings/cache locations |

The portable target deliberately does not compile the Linux renderer with fake resource controls. It provides an early regression check for shared code, alongside an explicit list of the platform work still required.

Tool references: [Meson Visual Studio environment activation](https://mesonbuild.com/Builtin-options.html#details-for-vsenv), [pinned Python setup action](https://github.com/actions/setup-python/commit/6d4fd22b20465ccc0f7354476588e8df7c9ca0e0).
