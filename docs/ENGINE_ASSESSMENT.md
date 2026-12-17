# Engine assessment — 25 November 2026

## Recommendation

**Follow-up:** the user accepted C++ and authorized [direct FFmpeg-library testing](DIRECT_LIBRARY_ASSESSMENT.md), which now supplies the preferred integration direction and updates the sanitizer findings below.

Use **C++ for the native image-processing core**, retain Python for the approved GTK/libadwaita interface and project/application commands, and keep FFmpeg for the media operations it already handles. This is a recommendation for review, not an implemented migration.

The measurements do **not** establish a meaningful overall speed or memory advantage for C++ over Rust. Both are viable. C++ is recommended because this application's custom processing must reach CUDA and HIP: the assessment shares the actual pixel implementation between C++ CPU, CUDA and HIP, while the Rust host reaches the GPU through a small C ABI. Maintaining one implementation for the native processing path is a practical advantage. With Python already retained for the GUI and project layer, this also avoids adding Rust as a third host language solely to wrap the GPU code. HIP explicitly supplies a C++ runtime API and kernel language ([AMD HIP 7.1 documentation](https://rocm.docs.amd.com/projects/HIP/en/docs-7.1.1/what_is_hip.html)).

Rust remains a credible alternative, especially for a larger scheduler or command service where safe ownership and concurrency are valuable. Its CPU implementation here uses safe slices and scoped threads. Its GPU boundary still requires unsafe foreign-function calls. C++ needs disciplined ownership, sanitizers and failure-path testing; RAII alone does not make it memory safe. Neither language automatically limits queues, prevents decoder buffering, or provides a GPU backend.

Do not rewrite the GUI or replace working FFmpeg operations merely to change language. Do not integrate these benchmark kernels as production image processing.

## Current code findings

- `engine.py` plans FFmpeg commands; heavy export work already runs in native FFmpeg. Python is not looping over export pixels.
- `app.py` calls `GdkPixbuf.Pixbuf.new_from_file` synchronously when changing the selected preview frame. Import thumbnails and filmstrip thumbnails are also loaded in UI code. Moving decode/scan work off the GTK thread, prioritizing the current frame and discarding stale requests are immediate architectural needs independent of Rust/C++.
- `proxy.py` builds PNG frame sequences. Its 5 GiB pruning target runs after successful builds and protects the active preview even if oversized. This is not a hard disk-cache budget during generation.
- Export execution already uses a worker thread and an FFmpeg subprocess with cancellation. It does not yet have a common RAM/VRAM budget across decoding, processing, temporal windows, previews and encoding.
- Project persistence can remain Python and preserve existing `.tlmaker` compatibility. GUI, CLI and MCP should call the same project/job operations; none should own independent image-processing implementations.

## Evidence and reproduction

The source tree contains [benchmark programs and instructions](../benchmarks/engine/README.md), [main measurements](../benchmarks/engine/results-2026-11-25.json) and [additional diagnostics](../benchmarks/engine/diagnostics-2026-11-25.json). No source photographs or project files were modified. Outputs were temporary; no application behavior was changed for this assessment.

Host: Intel i7-10850H, 6 physical/12 logical cores, approximately 31 GiB RAM; Quadro RTX 3000 with 6 GiB VRAM, driver 620.70.06. GCC 16.2.1, Rust 1.100.0 (LLVM 23.1.5), CUDA 13.2.51, HIP 7.1.52802, FFmpeg 8.1.3. Rust was installed only under `/tmp` from checksum-verified official archives. CUDA compilation used the unsupported-host-compiler override; release builds need a supported compiler/toolkit combination ([NVIDIA installation guidance](https://docs.nvidia.com/cuda/cuda-installation-guide-linux/index.html)).

The source inventory contains 19 sequences and 11,023 frames. The measured real sequence has 115 JPEGs at 4592 × 2584. A derived 7680 × 4320 fixture exercises larger buffers; it is an upscaled photo, not an independent high-resolution quality dataset. The full 11,023-frame inventory was not exported.

## Measured results

### Transform only

Median / p95 milliseconds per frame, excluding the first frame of each of three 24-frame trials. Lower is faster.

| Workload | Backend | C++ median / p95 | Rust median / p95 |
| --- | --- | ---: | ---: |
| 12 MP → 1080p | CPU, 1 worker | 60.75 / 65.20 | 59.05 / 62.58 |
| 12 MP → 1080p | CPU, 6 workers | 13.00 / 14.83 | 13.78 / 15.28 |
| 12 MP → 1080p | CPU, 12 workers | 11.54 / 13.11 | 11.02 / 12.79 |
| 12 MP → 1080p | CUDA, transfers included | 6.69 / 11.79 | 5.46 / 9.98 |
| Derived 8K → 4K | CPU, 1 worker | 239.64 / 256.52 | 235.69 / 248.25 |
| Derived 8K → 4K | CPU, 6 workers | 55.52 / 66.72 | 56.99 / 76.56 |
| Derived 8K → 4K | CPU, 12 workers | 46.68 / 57.72 | 46.74 / 53.80 |
| Derived 8K → 4K | CUDA, transfers included | 17.34 / 21.17 | 18.18 / 21.88 |

At 12 MP → 1080p, the CPU worker processes peaked around 44–45 MiB RSS; at derived 8K → 4K, around 123–124 MiB. CUDA worker RSS reached approximately 273 MiB and 351 MiB respectively, including host-side runtime overhead. These are process RAM figures, not VRAM.

### Complete exports

115 real JPEGs → transform → 1080p ProRes 422 standard. Three runs per combination. RAM covers decoder, native worker and encoder together.

| Host / transform | Median seconds | Trial range, seconds | Highest sampled RAM, MiB |
| --- | ---: | ---: | ---: |
| cpp / CPU, 6 workers | 14.08 | 13.97–14.87 | 1049.0 |
| cpp / CUDA | 13.50 | 13.31–14.26 | 1242.2 |
| rust / CPU, 6 workers | 14.05 | 13.90–15.18 | 1022.2 |
| rust / CUDA | 13.86 | 13.05–14.68 | 1253.7 |

The CPU export medians differ by only about 0.2%. The CUDA transform advantage largely disappears in these complete exports. Changing native host language is not the main optimization opportunity in this workload.

### Residency, preview and correctness

| Check | Observation |
| --- | --- |
| cpp, 1,000 cached CPU frames | 15.84 s; early/late RAM 44.33 / 44.34 MiB; peak 44.34 MiB. |
| rust, 1,000 cached CPU frames | 15.55 s; early/late RAM 44.70 / 44.71 MiB; peak 44.71 MiB. |
| GdkPixbuf full decode, 20 frames | Median 78.2 ms; p95 87.1 ms. |
| GdkPixbuf proxy-sized decode, 20 frames | Median 123.5 ms; p95 134.1 ms. |
| CPU/CUDA output comparison | All 8 workload/backend outputs matched the sampled independent reference exactly; Rust/CUDA full outputs were byte-identical to the C++ CPU baseline. |
| Invalid input | Zero dimensions and truncated frames rejected by both hosts. |
| Small-image checks | 48 checks passed: odd/tiny sizes, upscaling, 1/6/64 workers, streaming and invalid input. |
| Complete export checks | All 12 outputs had exactly 115 frames at 1920 × 1080. |

Reduced-size GdkPixbuf loading was slower than full-size loading in this test. These timings support asynchronous decode and prebuilt preview caches; they do not support promising fast scrubbing merely by asking this loader for a smaller output. They are decoder timings, not measured UI input-to-display latency.

The attempted C++ ASan/UBSan build could not link because the host has compiler sanitizer stubs but lacks the corresponding runtime libraries. Sanitizer execution was **not completed in this initial run**; ordinary edge-case and output checks are not a substitute. The [direct-library follow-up](DIRECT_LIBRARY_ASSESSMENT.md#validation-and-next-implementation-boundary) subsequently obtained isolated runtimes and passed targeted sanitizer checks. The existing Python suite passed **99 tests**, with **1 GTK-display-dependent test skipped** and a GLib deprecation warning. No display walkthrough or packaged-app rebuild was performed during this assessment.

### Additional pipeline and GPU diagnostics

| Workload | Median time | Highest sampled RAM |
| --- | ---: | ---: |
| 115 JPEGs decoded to RGB24; no processing/encoding | 5.75 s | 293.7 MiB |
| Current FFmpeg crop/scale → ProRes HQ; contextual baseline | 7.87 s | 298.8 MiB |
| Prototype CPU export; one filter thread per FFmpeg | 14.00 s | 1014.6 MiB |
| Prototype CUDA export; one filter thread per FFmpeg | 13.10 s | 1253.3 MiB |

The existing FFmpeg-only route applies different operations and a different ProRes profile. Its faster result does not compare language implementations; it argues for retaining that efficient path until a replacement earns its cost. Restricting filter threads alone did not materially improve prototype memory use.

| Extended run | Elapsed | Early / late sampled RAM | Peak RAM |
| --- | ---: | ---: | ---: |
| cpp, 1,150 real JPEG frames → CUDA → discard | 60.66 s | 563.6 / 566.1 MiB | 568.3 MiB |
| rust, 1,150 real JPEG frames → CUDA → discard | 60.95 s | 564.0 / 565.9 MiB | 567.9 MiB |

The extended stream repeats the same 115 photos ten times. Pixel buffers remain reused and sampled memory stays near a plateau; this is evidence for this pipeline, not a hard allocation guarantee or a full-project leak audit.

| GPU resource check, derived 8K → 4K | C++ | Rust |
| --- | ---: | ---: |
| Peak process VRAM | 204 MiB | 204 MiB |
| SIGTERM → exit | 113.8 ms | 113.7 ms |
| NVIDIA process-memory entry removed after exit | Confirmed | Confirmed |

VRAM samples include the process context and reusable source/destination device buffers. The disappearance of the process entry confirms driver reclamation on exit; it does not verify cooperative job cancellation inside a persistent engine.

### Locating the export memory overhead

A focused follow-up sampled each process separately. The decoder reached about 740 MiB when feeding the complete pipeline, versus about 294 MiB when its output was discarded. The native CPU worker stayed near 44 MiB. Input probing read only one raw frame; limiting probing did not fix the excess.

| Control | Trials | Median time | Peak combined RAM |
| --- | ---: | ---: | ---: |
| Original queues | 1 | 13.07 s | 1008.5 MiB |
| One filter thread + input queue limit | 1 | 14.01 s | 1014.2 MiB |
| Above + limited input probing | 1 | 14.02 s | 1014.7 MiB |
| Filter/input limits + **output queue limit** | 3 | 12.71 s | 750.2 MiB |

Limiting both FFmpeg output queues to one packet reduced total sampled RAM from about **1,009 to 750 MiB**, roughly **26%**, and repeated runs stayed between 743 and 750 MiB. The decoder-side peak fell to approximately 476 MiB. The time measurements do not establish a controlled speed improvement, but the memory reduction is repeatable. No such change was applied to the application during this assessment.

The relevant control is `-thread_queue_size 1` in the **output-option position**, before the output filename/pipe, not only before `-i`. FFmpeg documents it as a muxing-thread packet queue limit ([official FFmpeg options](https://ffmpeg.org/ffmpeg.html#Advanced-options)). At full-resolution raw-frame sizes, a small packet count can still represent hundreds of MiB. This supports explicit byte budgets and backpressure across the entire pipeline, not just inside the transform.

Follow-up records: [input/probe controls](../benchmarks/engine/queue-diagnostics-2026-11-25.json), [three output-queue trials](../benchmarks/engine/mux-diagnostics-2026-11-25.json).

## Interpretation and limits

Cached-transform timings include thread dispatch on CPU and both memory transfers plus synchronization on GPU. Initial process startup, file loading and GPU context/allocation are excluded from those frame timers; full-process wall times include them. Both hosts call the identical GPU library, so a difference between their GPU timings is not evidence of different CUDA kernel performance. Three short trials on a working laptop show thermal/scheduling variability; these are not confidence intervals or a universal language ranking.

The complete pipeline is a more useful decision metric than an isolated pixel loop. Hardware filtering and hardware encoding are separate capabilities: these tests use a CUDA transform and CPU ProRes encoding, not NVENC. The prototype round-trips each frame through host memory and uses OS pipes between processes. Production should avoid unnecessary copies and retain intermediate transforms on the GPU where beneficial. Asynchronous overlap needs appropriate memory and stream handling, not merely an async API ([NVIDIA transfer guidance](https://docs.nvidia.com/cuda/cuda-programming-guide/02-basics/asynchronous-execution.html)).

The tested bilinear RGB8 interpolation is deliberately equivalent between implementations. Pixel agreement establishes agreement for that algorithm only. It does not establish production quality for strong downsampling, 16-bit TIFF, linear-light filtering, color profiles, HDR, alpha, temporal effects, or calibrated lens models. Encoding an RGB8 source to a 10-bit ProRes format does not recover lost precision.

Memory measurements are sampled process RSS, summed across pipeline participants. Shared pages can be double-counted; short peaks can be missed. They exclude the benchmark coordinator, filesystem cache and other desktop processes. Repeating a cached frame/sequence checks residency but not every long-project failure mode. Explicit allocation budgets and memory-pressure tests are still required.

## Reuse before custom processing

| Component | Assessment | Direction |
| --- | --- | --- |
| Existing FFmpeg | Actual decode and export measured; existing crop/scale path retained. | Reuse codecs and working media operations. Control all relevant thread pools and queues. Evaluate direct library integration only when measured copy/IPC overhead justifies it. |
| GdkPixbuf | Existing decoder timed at full and reduced display sizes. | Keep GTK presentation separate from background decode; use cached previews and cancellation. |
| libvips | Documentation review only; not benchmarked or added. Its demand-driven processing and shrink-on-load thumbnail API directly target large-image preview work ([official checklist](https://www.libvips.org/API/current/developer-checklist.html)). | Compare against the existing decoder on real JPEG and high-bit-depth TIFF before adopting another dependency. |
| Shared CUDA/HIP kernel | CUDA executed; HIP compiled for `gfx1100`. | Use as portability evidence, not production-quality code or AMD runtime qualification. |

## Native engine contract and next gate

Before additional editing features, implement and qualify the smallest headless vertical slice: decode → existing crop/resize semantics → encode, plus asynchronous preview. Preserve the existing FFmpeg fast path; the native integration must justify any extra conversion or transfer costs, and custom processing should be added only where existing operations cannot implement the approved behavior. Keep the approved screen composition. The first implementation must preserve project compatibility and current export behavior before advanced transforms are added.

1. **Ownership and budgets.** One explicit owner per CPU/GPU allocation; reusable buffers, bounded input/output queues, checked byte-size arithmetic and a measured decoder/encoder allowance. Reserve capacity before accepting work. Temporal effects must declare their frame window; never retain a whole sequence by default. Size memory from pixel format and dimensions, not compressed JPEG size.
2. **Scheduling.** Use a persistent worker pool and a shared thread budget across codecs and image processing. Prioritize preview, cancel obsolete seek requests, and apply backpressure to every producer. Expose progress and errors independently of GTK through shared job operations for future CLI/MCP.
3. **Quality.** Specify working color space, bit depth, alpha handling, transform order and final resampling. Add high-bit-depth real fixtures, independent reference images and preview/export agreement checks. Decide where float precision is needed; do not quietly reduce quality to fit memory.
4. **GPU residency and fallback.** Probe capabilities before starting. Retain intermediate processing buffers on device when it reduces transfers; cap staging/VRAM allocations. A usable CPU path remains mandatory. Validate allocation failure, device loss and cancellation rather than assuming a successful kernel launch proves reliability.
5. **Qualification.** Run the full real-photo inventory, a long sequence of real high-resolution/high-bit-depth images, repeated seeks and cancels, constrained RAM/VRAM, corrupt inputs and destination failures. Measure end-to-display latency and cache disk use. Baseline and compare both output correctness and peak resources.

At 7680 × 4320, one RGB8 frame is about 94.9 MiB; one RGBA float32 frame is about 506.3 MiB. Three float32 buffers alone consume about 1.48 GiB before decoder, encoder, temporal windows, GPU context or preview allocations. The small RGB8 benchmark footprint cannot be used as a production memory promise.

C++ CPU code must have AddressSanitizer/UndefinedBehaviorSanitizer coverage and targeted race/failure tests. GPU correctness needs its own tools and devices. Use a narrow native boundary with owned frame/job handles; keep bulk image data out of Python object graphs. Choose library bindings versus a native worker process during the first vertical slice, with measured copy and failure-isolation costs, rather than adding both interfaces now.

## Platform status

| Area | Evidence | Remaining work |
| --- | --- | --- |
| Linux CPU | Rust/C++ prototypes executed and compared. | Production allocator/scheduler, supported release toolchains and Flatpak integration. |
| NVIDIA CUDA | Real Quadro RTX 3000 execution, output comparison, memory/exit diagnostics. | Other supported cards/drivers, GPU quality suite, failure recovery and encoding capabilities. |
| AMD HIP/ROCm | Same kernel compiled for `gfx1100`; no AMD GPU available here. | Real-device accuracy/performance, supported GPU/driver matrix and packaging. Compilation is not runtime support. |
| Windows | No build or execution performed. | Portable core build and actual codec/GPU/UI packaging checks. |
| macOS/Metal | No implementation or hardware test. | Separate Metal processing backend and Apple hardware qualification. CUDA/HIP is not a macOS strategy. |
| GTK/libadwaita | Existing approved UI retained. | Toolkit upgrade and packaged-version verification remain a separate roadmap task. |

The assessment supports a language recommendation and identifies the next engineering work. It is not a release, a completed engine migration, or proof that all requested formats and devices are production-ready.
