# Timelapse Maker native media components

The application source carries the MIT notice in [LICENSE](LICENSE).
The worker also uses third-party software. Each component retains its own
copyright and licensing terms. The application notice alone does not describe
the complete Flatpak.

## Installed with the application

The [native build recipe](native-dependencies.json) lists the archive URLs,
SHA-256 digests and FFmpeg options for this build. The following directories
are relative to `/app/share/licenses/timelapse-maker/` in the Flatpak.

| Component | Purpose | Notices |
| --- | --- | --- |
| FFmpeg 8.1.3 | Image and video decoding, filters, encoding and containers | `ffmpeg/LICENSE.md`, `COPYING.GPLv2`, `COPYING.GPLv3`, `COPYING.LGPLv2.1`, `COPYING.LGPLv3` in the same folder |
| x264 revision 0480cb05 | Software H.264 encoding | `x264/COPYING` |
| x265 4.2 | Software HEVC encoding at 8 and 10 bits | `x265/COPYING` |
| FFmpeg NVIDIA codec headers 13.0.19.1 | NVIDIA video interface declarations | `nv-codec-headers/README` and the notices in the five header files alongside it |

This FFmpeg configuration enables GPL components. Its libraries report
“GPL version 2 or later”. The other license texts accompany FFmpeg's upstream
description of its source files and optional features. The worker loads
the private FFmpeg libraries from `/app/lib/timelapse-maker/ffmpeg`.
The [FFV1 patch](ffv1-packet.patch) uses FFmpeg's packet buffer directly
to avoid clearing a worst-case scratch buffer for every new large encoder.
The format, bit depth, slice checksums and upper size limit stay unchanged.

## Supplied by the GNOME 51 runtime

These are shared libraries in the runtime. Look under
`/usr/share/licenses/freedesktop-sdk/` inside the Flatpak for their notices.
The installed runtime's `/usr/manifest.json` identifies the actual source
revisions. Runtime updates can change them independently.

| Component | Purpose | Notice |
| --- | --- | --- |
| Alliance for Open Media libaom | Software AV1 encoding | `aom/LICENSE` |
| VideoLAN dav1d | Software AV1 decoding | `dav1d/COPYING` |
| WebP and WebP mux | WebP image and animation encoding | `libwebp/COPYING` |
| WebM Project libvpx | VP9 encoding | `libvpx/LICENSE` |
| Little CMS | ICC colour transforms | `lcms/LICENSE` |
| libva | Optional VA-API JPEG decoding | `libva/COPYING` |
| XZ Utils | LZMA compression support | `xz/COPYING` and accompanying notices |
| zlib-ng | Deflate compression support | `zlib-ng/LICENSE.md` |

Hardware acceleration depends on the device and separately supplied drivers.
The standard build disables the optional CUDA and HIP processing modules.
NVIDIA codec support in FFmpeg is independent of those modules.

This list covers the native media path. It does not replace the other
application, calibration data, Python package or runtime notices, and the
build recipe is only an index of inputs. Distribution also requires review
of the exact payload and its accompanying source materials.
