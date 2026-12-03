# CUDA geometry and lens export: 3 December 2026

Exports with Lens, Straighten/perspective, Warp or Crop with geometry can now run the geometry stage on an NVIDIA GPU. Branch `codex/ui-polish`.

## Behaviour

- **Preferences → Processing backend.** With *Automatic* or *NVIDIA CUDA*, the native worker loads the optional CUDA module's spatial entry points (`ptm_gpu_spatial_*`, kernels in `native/spatial.cu` → `timelapse-spatial.ptx`). It runs vignetting and the whole inverse chain on the device: Lens → Crop → Straighten → Pan & Zoom → Warp, plus colour fringing. Decode, colour management, deflicker, delivery scaling and encoding are unchanged.
- **Fallback and failure.** *Automatic* falls back to the CPU geometry path when the module, its spatial symbols, the PTX file, the device or VRAM are unavailable; the worker logs the reason and `spatial_backend=cpu`. *NVIDIA CUDA* fails before any output is written. A failure during the render, or any condition the CPU rejects (unstable lens, warp non-convergence, footprint > 256 taps), fails the job with the CPU's message and no partial file. It does not fall back mid-render.
- **Previews stay on the CPU.** So do pure Pan & Zoom (swscale path), the playback cache and analysis. HIP is rejected for geometry and remains unqualified.
- **Memory.** *Automatic* or *NVIDIA CUDA* with geometry uses the GPU memory policy: a verified cgroup limit, and RLIMIT_DATA instead of RLIMIT_AS, even if the job ends on the CPU. This matches plain *Automatic*. The default preference remains CPU.

## Precision

Coordinates, lens, warp, TCA and vignetting maths are double precision, built without FMA contraction like the CPU build. Lanczos weights and in-row tap sums are single precision; FP64 runs at 1/32 rate on this GPU. Rows accumulate in double. The CPU path remains the reference.

## Verification (Quadro RTX 3000, sm_75, driver 620.70)

- `tests/test_spatial_cuda_native.py`, 13 cases. Ten parity cases export 16-bit FFV1 on CPU and CUDA and require every pixel to agree within 1 code value: lens; lens + vignetting + TCA; lens + crop; perspective with black and clamp borders; animated Pan & Zoom + lens; Warp + lens; two downscales; ~16× minification with ~100×100 taps. Two failure cases require both backends to fail without output. One case checks the Automatic fallback and the explicit-CUDA error. All pass.
- Existing CUDA resize/exposure suite (`tests/test_gpu.py`, 29) passes with the extended module. Geometry suites (lens, lens colour, straighten, warp, Pan & Zoom, lens integration) and backend-selection tests: 97 pass. Peak charged memory 843 MiB.
- Real photos: 10 frames, 4592×2584 JPEG, auto-detected Lumix ptlens profile with vignetting and TCA, full-size H.264. End-to-end time:

| Backend | No lens | All lens corrections |
|---|---|---|
| CPU (8 threads) | 0.21 s/frame | 2.28 s/frame |
| CUDA | — | 0.42 s/frame |

The geometry stage goes from about 2.1 s to 0.2 s per frame. The rest is decode and encode.

## Limits

- No mid-render CPU fallback under *Automatic*.
- The VRAM check (`--vram-mib`, free memory) does not reserve space for NVENC.
- Only this NVIDIA device and driver are qualified. The ordinary Flatpak manifest remains CPU-only; the local `ui-features` build adds the module as described in [Flatpak GPU](FLATPAK_GPU.md).
