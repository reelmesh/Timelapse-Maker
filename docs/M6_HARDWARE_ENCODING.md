# M6 NVIDIA hardware encoding

Later installation: [the audited development build](AUDIT_INSTALLED_BUILD.md) now includes these fixes and passes ten installed smoke checks; foundation remains unchanged/default. Results below describe the preceding qualification checkpoint.

Three explicit delivery profiles use NVIDIA NVENC: `h264_nvenc_mp4` (H.264 High, 8-bit), `h265_nvenc_mp4` (HEVC Main, 8-bit), and `h265_nvenc_10bit_mp4` (HEVC Main 10, 10-bit). GUI, CLI and MCP share the catalog, validation, saved project/preset values and native render planner. Software profiles remain the defaults; an unavailable hardware encoder fails preflight without substituting software.

## Controls and containment

The existing saved `crf` field carries the profile's quality value. The GUI labels it **CQ** for NVIDIA profiles; discovery reports `quality: cq` and `hardware: true`. CQ accepts integers 0–51. CQ and software CRF are different controls: equal numbers do not imply equal visual quality, bitrate or file size. Schema 14 is unchanged; older applications reject unfamiliar codec IDs.

The bounded configuration uses GPU 0, preset P5, VBR with CQ, eight surfaces, zero lookahead and no B-frames. These are fixed delivery choices rather than a new advanced tuning interface. Hardware encoding is independent of image processing: qualification uses CPU image processing and NVIDIA video encoding. Existing CUDA/HIP processing choices retain their separate meaning and qualification limits.

CPU processing with NVENC now requires the same verified cgroup, swap prohibition, RSS watchdog and data-segment limit as existing GPU processing. NVIDIA's driver maps large virtual address ranges; applying the CPU-only address-space limit is inappropriate. Separate and combined jobs carry the encoder choice into containment admission. Hardware encoding requires the native worker; it cannot fall back to an uncontained FFmpeg subprocess. Existing atomic publication and output-preservation rules apply.

`--vram-mib` remains the image-processing allocation budget, not a hard cap on opaque driver/encoder allocations. Fixed surface/lookahead settings bound the chosen buffering configuration. The qualification guard additionally requires 512 MiB free GPU memory throughout; larger dimensions, concurrent GPU loads and other cards require separate qualification.

## Runtime

The pinned FFmpeg 8.1.3 build enables NVENC with official `nv-codec-headers` 13.0.19.1, SHA256 `eab9d02d461035a4baded23d4f2e2834e5b17934820b79cea45baaf0c85383eb`. Existing software encoders and multilib x265 remain enabled. Driver libraries come from the Flatpak NVIDIA driver extension, not the app bundle. Header API requirements do not replace opening and testing the actual encoder during native preflight.

## Qualification scope

The local target is a Quadro RTX 3000, driver 620.70.06, Linux x86_64/Wayland. Tests use small synthetic, ICC-tagged RGB16 images, separate/combined exports, full decode, profile/bit-depth/color metadata, and unavailable-device output preservation. GUI selection/quality labels/history/persistence and real CLI/stdio-MCP delivery are checked through shared operations.

A bounded 960×540, 24-frame textured fixture compares software H.264/HEVC/Main 10 with the corresponding NVENC profiles. Elapsed time includes native preflight and source processing. File sizes and decoded RGB16 PSNR against an FFV1 reference are diagnostics for this fixture, not a perceptual quality ranking or a matched-quality benchmark. No speed threshold or universal hardware advantage is assumed.

**48 distinct guarded checks pass.** The final installed run passes six cases, including active cancellation for all three profiles, a completed Main 10 combined export, real CLI/stdio MCP and GUI selection/history. Earlier repeats are not counted again. Actual-screen comparison confirms the expanded CQ control and NVIDIA profile fit the existing Export composition.

| Encoder | Time (s) | Output KiB | RGB16 PSNR (dB) | Sampled app MiB | GPU-wide MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| `h264_mp4` | 2.00 | 292.8 | 35.35 | 414.4 | 4 |
| `h265_mp4` | 2.31 | 173.8 | 35.47 | 524.8 | 4 |
| `h265_10bit_mp4` | 2.46 | 191.8 | 37.34 | 698.3 | 4 |
| `h264_nvenc_mp4` | 2.29 | 386.3 | 35.25 | 481.2 | 115 |
| `h265_nvenc_mp4` | 2.23 | 456.7 | 35.74 | 484.8 | 110 |
| `h265_nvenc_10bit_mp4` | 2.31 | 397.6 | 37.18 | 493.0 | 120 |

All lossy profiles used quality value 19; these values are **not matched quality settings** across encoders. The small sample shows no consistent NVENC end-to-end speed advantage. Memory columns are sampled peaks within each render/preflight interval (approximately 1 second for app charge, 0.2 seconds for GPU-wide usage), not instantaneous or encoder-only allocations. CPU source processing, Python/test state and preflight contribute to these measurements; the GPU-wide baseline was 4 MiB.

No resource-limit/OOM events or guard stops occurred. The largest application-scope charged peak was 729.41 MiB during compilation; media qualification peaked at 717.29 MiB. An initial test-selector mistake ran no tests. A first media run exposed incorrect diagnostic library isolation; relinking the worker with the installed relative library path and restoring decoder tools' normal libraries resolved it. Both failed and passing reports are retained.

The `m6-qualification` installed branch is now commit `e6e1c36b0b0cf6ec924015aa5208f5a5357e928db1c6e84931d668ec652b285b`. All 4,202 recorded payload files match. Foundation remains unchanged/default. Evidence: `benchmarks/engine/m6-hardware-encoding-validation-2026-11-29.json`. The native worker and private FFmpeg changed; the installed MCP SDK and x265 multilib pins are retained.

## Remaining gates

AMD hardware encoding, Intel/other NVIDIA devices, other drivers/platforms, concurrent GPU loads, larger/longer deliveries and combined GPU image-processing plus hardware-encoding workloads remain unqualified. Human visual/artistic acceptance, accessibility/system dialogs, clean-build/release qualification and [M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain open. Broad review is reserved for the user's other model; no public release or push is part of this slice.
