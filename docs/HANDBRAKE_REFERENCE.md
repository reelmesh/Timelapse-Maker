# HandBrake engineering reference

Added 25 November 2026 at the user's request. This is a focused source/documentation review, not a whole-repository audit or benchmark. Links to `master` and `latest` are moving references; record the revision when a future engineering decision relies on specific implementation details.

[HandBrake](https://github.com/HandBrake/HandBrake) is a useful reference for our native renderer, particularly its job pipeline, hardware capability checks and controlled dependency builds. The recommendations below are adaptations for our photo-sequence workload, not claims that similar techniques would automatically improve our performance. The user clarified that the intent is to learn from HandBrake and develop our own implementation; copying its code is outside this scope.

## Relevant ideas

| Area inspected | Observation | Application to Timelapse Maker |
| --- | --- | --- |
| [Job pipeline (`libhb/work.c`)](https://github.com/HandBrake/HandBrake/blob/master/libhb/work.c) | Video stages use queues with explicit capacities; the job also propagates filter format and color metadata. | When overlapping decode/process/encode, budget queues in bytes as well as frame counts. One 8K RGB16 frame is about 190 MiB before padding; fixed frame counts are insufficient for our large stills. Preserve range, transfer, matrix and primaries through each stage. |
| [Hardware abstraction (`libhb/hwaccel.c`)](https://github.com/HandBrake/HandBrake/blob/master/libhb/hwaccel.c) | Hardware backends have capability and frame-upload operations. | Report decoding, image processing and encoding separately. Benchmark transfer costs before keeping frames on a GPU or adding asynchronous work. |
| [NVIDIA encoding documentation](https://handbrake.fr/docs/en/latest/technical/video-nvenc.html) | NVENC can coexist with substantial CPU work; CPU/GPU round trips can defeat hardware-decode benefits. | Keep CUDA crop/resize separate from an NVENC export option. Compare complete jobs, including copies and muxing, rather than kernel speed alone. |
| [AMD encoding documentation](https://handbrake.fr/docs/en/latest/technical/video-vcn.html) | AMD encoding availability depends on hardware, drivers and OS; Linux/Flatpak setup has additional constraints. | HIP processing does not establish AMD hardware-encoding support. Evaluate AMF/VA-API separately for Linux and qualify actual device/driver combinations. |
| [High-bit-depth controls](https://handbrake.fr/docs/en/latest/technical/video-bit-depth.html) | Hardware high-bit-depth encoder choices are exposed when the system supports them. | Export presets should validate codec, bit depth, chroma format, dimensions and device capability before starting a job. An encoder name in a library is insufficient proof of usability. |
| [Process isolation documentation](https://handbrake.fr/docs/en/latest/technical/process-isolation.html) | Worker isolation and simultaneous jobs are documented for Windows/macOS; the published support table excludes Linux. | Retain our existing separate worker. Add simultaneous jobs only after aggregate RAM/VRAM scheduling is enforced; do not assume cross-platform feature parity from another frontend. |
| [FFmpeg build recipe](https://github.com/HandBrake/HandBrake/blob/master/contrib/ffmpeg/module.defs) | FFmpeg source is checksum-pinned and built with an explicit feature list, including disabled command-line programs. | Prioritize our own reproducible library build, codec inventory, notices and source bundle. Select our required image decoders, filters, encoders and muxers independently; HandBrake's configure flags are not a drop-in configuration for our worker. |

## Recommended follow-through

1. Use the dependency recipe as a design reference for the native Flatpak/library packaging milestone. Record source checksums, patches, build flags and actual encoder capabilities.
2. Add export preflight around the real capabilities of the selected encoder/device, shared by GUI, future CLI and MCP. Treat hardware encoding as distinct from the existing CUDA/HIP processing option.
3. Evaluate an overlapping pipeline only against the current sequential worker's measured baseline, with byte-budgeted buffers, cancellation/error propagation and precision tests. Keep the smaller design unless throughput improves without unacceptable memory growth.

These items refine the existing engine roadmap. They do not change the approved interface, add HandBrake as a runtime dependency or implement new encoding features in this review.

## Scope of learning

Study the engineering principles, tradeoffs and failure handling, then implement solutions suited to our photo-sequence engine. Validate each change against our own precision, throughput, cancellation and memory tests. HandBrake remains a reference rather than a code source or runtime dependency.

Its [license notice](https://github.com/HandBrake/HandBrake/blob/master/LICENSE) also illustrates a useful packaging lesson: optional dependencies can change whether a build is distributable. Apply that lesson to our own FFmpeg dependency audit. No HandBrake code or assets were copied.
