# Direct FFmpeg library experiment

This follows the Rust/C++ assessment. `direct.cpp` is a Linux-only assessment executable, not the application's renderer. It implements the same radial/crop/bilinear RGB8 fixture and 1080p/24 fps ProRes 422 standard output as the bounded CLI pipeline, using FFmpeg's public C APIs directly from C++.

It owns one decoder context, one encoder context, reusable conversion/processing frames and codec packets. It drains encoder packets before proceeding, without a raw-frame pipe or FFmpeg CLI muxing thread queue. Decode/encode use two threads each; the same six-worker transform still creates threads per frame. A production scheduler, color pipeline and persistent worker pool are outside this test.

## Temporary application bundle

The tested layout is:

```text
ptm-direct-app/
  bin/ptm-direct
  lib/libavcodec.so.62
  lib/libavformat.so.62
  lib/libavutil.so.60
  lib/libswscale.so.9
  lib/libswresample.so.6
```

`libswresample` is included because this distribution's `libavcodec` depends on it, although the test does not process audio. All five files are copies of the exact libraries used by the host FFmpeg 8.1.3 executable; this controls library-version differences in the comparison. Their SHA-256 digests and actual loader paths are recorded in `direct-results-2026-11-25.json`.

The executable uses a relative `$ORIGIN/../lib` runtime search path, including transitive dependencies. It does not spawn `ffmpeg` or `ffprobe`. The Python assessment harness uses those tools for the comparison and independent verification. A direct export also runs with `PATH=/nonexistent`, and another runs after moving the bundle to a different directory.

**This is not a redistributable release bundle.** These are host-built GPL-3.0-or-later FFmpeg libraries, with external codec and system dependencies still resolved from the host. This tests the embedding mechanism, not a clean-machine install or a license-approved release configuration. The application itself remains MIT-licensed; its license was not changed.

## Reproduce the recorded environment

Matching headers were downloaded, not installed. These commands are specific to this Nobara/Fedora 44 host; on other systems use the development headers matching the selected FFmpeg libraries.

```bash
dnf -q --setopt=cachedir=/tmp/ptm-ffmpeg-rpms/cache \
  --setopt=logdir=/tmp/ptm-ffmpeg-rpms/log \
  --repo=nobara --repo=nobara-updates download \
  --destdir=/tmp/ptm-ffmpeg-rpms \
  libavcodec-free-devel-8.1.3-1.fc44.x86_64 \
  libavformat-free-devel-8.1.3-1.fc44.x86_64 \
  libavutil-free-devel-8.1.3-1.fc44.x86_64 \
  libswscale-free-devel-8.1.3-1.fc44.x86_64 \
  libasan.x86_64 libubsan.x86_64
```

Extract the x86_64 RPM payloads with `rpm2cpio`/`cpio` into `/tmp/ptm-ffmpeg-sdk`; copy the five shared libraries above from `/usr/lib64` into `/tmp/ptm-direct-app/lib`, following their symlinks. No system package, compiler configuration or driver is changed. Then:

```bash
bash benchmarks/engine/build_direct.sh /tmp/ptm-ffmpeg-sdk /tmp/ptm-direct-app
python3 benchmarks/engine/direct_benchmark.py \
  --source /path/to/timelapse_test_images \
  --app /tmp/ptm-direct-app \
  --previous-build /tmp/ptm-engine-bench \
  --work /tmp/ptm-direct-runs \
  --results /tmp/direct-results.json
```

Build the earlier CPU comparison executable first using [the original instructions](README.md). The source selector expects the reviewed 115-frame sequence starting at 1290001, 4592 × 2584. The direct prototype's output is fixed at 1920 × 1080, RGB8 processing, 24 fps and ProRes standard; there is no general render-settings parser.

Use a fresh work directory outside source photographs. The script refuses work/results paths inside the photo root. Direct renders refuse an existing destination, create a temporary MOV and publish only after encoder drain/trailer/close succeed. Publication uses a hard link followed by removal of the temporary name to avoid replacing a destination created concurrently; this prototype therefore requires a filesystem supporting hard links. Generated export files are removed by the harness after verification. Allow roughly 2 GiB free workspace for the extended run; temporary media are not committed.

## Measurements and assertions

Three alternating trials compare:

1. Direct `libavformat` → `libavcodec` decode → `libswscale` RGB → identical CPU transform → `libswscale` YUV → `libavcodec` encode → MOV.
2. FFmpeg CLI decode → pipe → original C++ transform → pipe → FFmpeg CLI encode, with filter threads and input/output queues limited as in the previous assessment.

Both use identical source photos, libraries, output geometry/rate/pixel format, transform, encoder/profile and codec thread counts. The pipelines have different scheduling: the direct prototype synchronously advances one frame, while separate CLI processes can overlap work. Benchmarks measure that architectural difference, not only function-call overhead.

Checks include byte-identical transformed RGB, all 115 decoded-frame MD5 hashes across all six exports, ffprobe dimensions/frame count/rate/pixel format, 1,150-frame direct export, three cooperative SIGTERM cancellations with partial-file cleanup, preservation of an existing output, missing/corrupt source failures, an empty executable PATH and relocation of the private-library bundle. RAM is sampled process RSS every 10 ms; see the original methodology for limitations.

Cancellation is checked between frames and after transforms, with FFmpeg interrupt callbacks on format contexts. It is not a guarantee of interruption during every codec operation or a blocked filesystem write. The prototype accepts the selected source-frame count, explicitly seeks back at that boundary for the extended run, and does not implement general delayed-decoder draining, GPU processing, production color management or project commands.

## Sanitizers

The initial assessment lacked sanitizer runtimes. This follow-up extracts matching `libasan`/`libubsan` RPMs into the temporary SDK. Add local `libasan.so → libasan.so.8` and `libubsan.so → libubsan.so.1` symlinks there so the compiler does not use its installed linker scripts pointing at absent system runtime files.

```bash
g++ -O1 -g -std=c++17 -ffp-contract=off -pthread \
  -fsanitize=address,undefined -fno-omit-frame-pointer \
  benchmarks/engine/direct.cpp -I/tmp/ptm-ffmpeg-sdk/usr/include/ffmpeg \
  -L/tmp/ptm-ffmpeg-sdk/usr/lib64 -L/tmp/ptm-direct-app/lib \
  -Wl,--disable-new-dtags '-Wl,-rpath,$ORIGIN/../lib' \
  -Wl,-rpath,/tmp/ptm-ffmpeg-sdk/usr/lib64 \
  -l:libavformat.so.62 -l:libavcodec.so.62 -l:libswscale.so.9 -l:libavutil.so.60 \
  -o /tmp/ptm-direct-app/bin/ptm-direct-sanitized
```

LeakSanitizer cannot run under this environment's tracing sandbox. Run the checks in a normal local shell; do not disable leak detection and then describe the result as a leak check. The C++ assessment source is instrumented; the distribution FFmpeg libraries are not rebuilt with sanitizers.

Native ownership/boundary checks, including ASan/UBSan and leak checking:

```bash
python3 benchmarks/engine/direct_selfcheck.py \
  --binary /tmp/ptm-direct-app/bin/ptm-direct-sanitized \
  --sequence-info /tmp/ptm-engine-bench/sequence.json \
  --results /tmp/direct-sanitizer-results.json
```

The sequence-info file contains `pattern` and `start` for the selected sequence. The check exports the first two frames three times and compares decoded hashes, then exercises existing-output preservation, corrupt input, an unavailable destination directory and cancellation. `direct_benchmark.py --continue-validation` resumes validation from recorded comparison results after an interrupted run; use a fresh directory for a complete new measurement.
