# Direct FFmpeg libraries and Wayland — 25 November 2026

> Historical assessment: the application integration, high-bit-depth and GPU follow-up is now described in [Native renderer development](NATIVE_RENDERER.md). Statements below about the unchanged application renderer describe the original experiment.

## Decision

Proceed with **C++ calling FFmpeg's public libraries**, with controlled shared libraries supplied alongside the application. Keep the existing executable-based renderer until a production-quality replacement passes the same project and output checks. The experiment demonstrates a substantial reduction in intermediate buffering while preserving the tested output.

The user wants an open-source application, bundled FFmpeg libraries, externally installed codec dependencies where possible, and a Wayland-only Linux GUI. The experiment and display-policy changes implement the testable parts of that direction. They do not constitute a new production renderer or a finished installer.

## Results

[Reproduction instructions](../benchmarks/engine/DIRECT_LIBRARIES.md) and [raw results](../benchmarks/engine/direct-results-2026-11-25.json) accompany the source. The comparison uses the same host, exact FFmpeg 8.1.3 libraries, 115 JPEGs at 4592 × 2584, RGB8 assessment transform, six processing workers and two decoder/encoder threads as the earlier assessment. Output is 1920 × 1080, 24 fps, ProRes 422 standard. The CLI baseline includes the input/output queue limits found in the previous assessment.

| Pipeline | Three export times | Median | Highest sampled RAM |
| --- | --- | ---: | ---: |
| Direct libraries, one process | 11.63 / 13.37 / 12.96 s | **12.96 s** | **149.5 MiB** |
| Bounded CLI → C++ → CLI | 12.31 / 14.71 / 14.47 s | 14.47 s | 749.2 MiB |

The median was approximately 10% faster and peak sampled RAM approximately **80% lower**. The memory difference is the stronger result: timing varies on this working laptop, and three trials are not a universal speed guarantee. The direct prototype advances one frame synchronously; the three-process route overlaps work and has additional buffers. This measures the integration architecture, not only library-call overhead.

- The first transformed RGB frame matched the independent CLI/CPU route byte for byte.
- All **115 decoded frame hashes matched across all six exports**, with identical dimensions, rate and pixel format. Container bytes differ slightly; rendered frame content matches.
- A **1,150-frame complete direct export** took **125.78 s**, with **157.5 MiB** peak RSS. Early/late steady samples were **149.66 / 149.78 MiB**.
- Three cooperative cancellations exited with the expected cancellation status in **174–266 ms** after SIGTERM. No final or partial movie remained.
- Existing output preservation, missing/corrupt input rejection, rendering with `PATH=/nonexistent`, and relocation of the application directory all passed.

The long test initially exposed a real boundary issue: a numbered filename pattern spans multiple scanned sequences and gaps. The prototype now accepts the selected source-frame count and explicitly seeks back to its start when repeating the test. It does not rely on the image demuxer's implicit loop range. This supports keeping sequence boundaries in our own engine model.

The RGB8 fixture still does **not** qualify high-bit-depth/linear-light processing, HDR, calibrated lens correction, GPU residency or production interpolation. The direct test is CPU-only; the previous CUDA/HIP results do not automatically qualify a future direct-library GPU pipeline. Memory numbers exclude the benchmark coordinator and OS file cache and are sampled rather than hard allocation limits.

## What “bundled libraries” means here

The isolated application has `bin/ptm-direct` and five FFmpeg shared libraries under `lib/`: `libavcodec`, `libavformat`, `libavutil`, `libswscale`, and the transitive dependency `libswresample`. Together those library files occupy approximately **15.1 MiB**, excluding external dependencies. The loader uses a path relative to the executable, and recorded loader output confirms that those five libraries come from the private directory. The application executable can render when neither `ffmpeg` nor `ffprobe` is reachable through PATH.

This is a practical form of embedding: the application brings its FFmpeg implementation with it. Static linking into a single executable is not necessary to achieve that. Private shared libraries allow controlled replacement and updates without making the user install the FFmpeg command-line application. Static linking was not tested.

For this experiment the libraries are exact copies of the installed distribution build, preserving a fair comparison. External codec and general system dependencies remain installed on the host. This temporary bundle is not a clean-machine or cross-platform installer. The application renderer still uses its existing FFmpeg commands; the prototype lives only in `benchmarks/engine/`.

## Codec and license boundary

FFmpeg includes many codecs inside `libavcodec`; they are not all plugins that can be removed and installed independently. External codecs require a corresponding wrapper enabled when FFmpeg is built. Installing an external codec later cannot activate a wrapper absent from the build. [FFmpeg external-library documentation](https://ffmpeg.org/general.html#External-libraries)

The concrete packaging direction is:

1. Build and bundle a tested FFmpeg library set with an explicit codec/feature list.
2. Retain required built-in import/export codecs inside that library set.
3. Declare selected external codec libraries as package dependencies, with compatible versions. For a normal Linux package, the package manager can install those dependencies alongside the app.
4. For Flatpak, use dependencies inside the sandbox: compatible runtime libraries or defined extensions. A host codec package installed with DNF/APT is not the app's codec dependency mechanism. The installed GNOME 50 runtime declares `org.freedesktop.Platform.codecs-extra`, branch `25.08-extra`; compatibility with a custom bundled FFmpeg build has **not** been established. Do not assume it can extend or replace our chosen library build without testing. [Flatpak dependencies](https://docs.flatpak.org/en/latest/dependencies.html), [extension loading](https://docs.flatpak.org/en/latest/extension.html)

If every codec must be separately installed, `libavcodec` itself would need to become a separately packaged dependency; then that FFmpeg library is no longer embedded with the application. The practical initial direction is bundled core libraries plus explicit external codec dependencies.

Being open source does not remove license obligations, and separating installation does not automatically remove linking obligations. The actual host test build reports **GPL version 3 or later**, rather than LGPL-only. Our own source license remains MIT and was not changed. A release must choose a compatible distribution model and ship the corresponding notices/source/build information. The tested host binaries are **not** adopted as the release dependency build. [FFmpeg licensing and distribution guidance](https://ffmpeg.org/legal.html)

## Wayland-only Linux GUI

The source launcher now calls `Gdk.set_allowed_backends("wayland")` on Linux **before importing/initializing GTK**, restricting the available display backend. Startup checks that a display actually exists and reports how to log into Wayland/remove an X11 override when it does not. The display check matters because this host's GTK initialization check can report success while the default display is absent. An explicit `GDK_BACKEND=x11` invocation was verified to exit with an actionable message rather than constructing the window.

The Flatpak manifest removes both `--socket=fallback-x11` and `--share=ipc`, retaining Wayland and GPU device access. This follows GTK's backend-selection API, which respects the allowed backend set even when an environment override is present. [GDK backend restriction](https://docs.gtk.org/gdk4/func.set_allowed_backends.html)

A real display probe reported `GdkWaylandDisplay`. The existing native import → select → crop → save → reopen test passed on that Wayland display. The regular suite passed **101 tests**, with one display-dependent test skipped in the sandbox; running the workspace tests against the native display passed **both tests**. Existing GTK/GLib deprecation warnings remain.

This policy applies to the Linux GUI. Headless engine/CLI/MCP commands must remain display-independent. Planned Windows and macOS ports use their native display backends and do not require Wayland. The previously built Flatpak binary was not rebuilt or replaced during this assessment.

## Validation and next implementation boundary

The missing ASan/UBSan runtimes were downloaded and extracted under `/tmp`; no system packages were installed. The original C++/Rust small-image suite passed **72 checks** with the additional sanitized C++ executable. The direct-library executable then passed **five ownership/boundary checks under ASan, UBSan and LeakSanitizer**: an exact two-frame interval repeated three times, preservation of an existing output, corrupt-source failure, unavailable-output-directory failure, and cooperative cancellation/partial cleanup. [Direct sanitizer record](../benchmarks/engine/direct-sanitizer-results-2026-11-25.json)

These checks ran outside the tracing sandbox because LeakSanitizer cannot work under that tracer. They instrument our C++ code; the host FFmpeg binaries were not rebuilt with sanitizers. A small passing suite is not proof that all native-library or concurrent failure paths are safe.

The next implementation slice should integrate one bounded direct-library export operation and asynchronous preview through shared job commands, preserving existing `.tlmaker` state and the approved GUI. Keep a working reference renderer while validating precision/color, errors, cancellation and explicit resource budgets. Then connect the same operations to CLI/MCP; do not let display policy leak into the headless engine.

Before shipping: select and reproduce the FFmpeg/codec build, resolve all installer dependencies in a clean environment, validate a real Flatpak build, add high-bit-depth/color fixtures, implement general decoder/encoder draining and job failure handling, and test the supported GPU/OS matrix. Private library bundling makes those dependencies controllable; it does not remove their maintenance cost.
