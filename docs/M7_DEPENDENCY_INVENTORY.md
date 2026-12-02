# M7 dependency and source-material inventory

Latest source-material result: [the M7 kit](M7_RELEASE_MATERIALS.md) collects pinned Cargo archives, wheel-generator sources, OpenSSL and runtime project materials and ties available notices/evidence to `m7-preferences`. Historical inspection rows below retain their original baseline.

Continuation: [clean-build inputs and source materials](M7_CLEAN_BUILD_PREPARATION.md) now recover all 33 pinned application build inputs, all 28 exact Python sdists and the byte-reproducible Lensfun XML subset. Native-wheel/runtime/toolchain source closure remains open; the installed-commit inspection below is historical.

Inspected on 29 November 2026 against installed `m6-qualification` commit `f801d69f06386c408ead7d0d468cd8e658c15a56214b772dfb9dbc8b96966ccc`. This is a factual preparation inventory, not a complete corresponding-source package or a distribution clearance. [Machine-readable pins, installed notices and wheel metadata](../packaging/release-inventory.json) include source URLs/SHA256 values and notice-file hashes.

| Component | Recorded input and installed evidence | Remaining preparation |
| --- | --- | --- |
| Application | Current Python/native source and root MIT `LICENSE`; installed application notice exists under `/app/share/licenses/io.github.reelmesh.PyTimelapseMaker/timelapse-maker/LICENSE`. | Preserve reviewed source revision, build instructions and notices in the release materials. A working-tree snapshot is not a tagged release. |
| FFmpeg | 8.1.3 archive pinned in `native-dependencies.json`; explicit GPL-enabled configuration, private shared libraries, GPLv2 text and `LICENSE.md` installed. | Bundle and verify the exact source/build inputs corresponding to the delivered worker/libraries; upstream URLs alone are insufficient evidence of a complete source package. |
| x264 / x265 | x264 commit `0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee`; x265 4.2 and checked-in multilib recipe. Both archives pinned; installed COPYING files contain GPLv2 texts. | Retain source archives, multilib recipe and actual build configuration alongside dependency materials. |
| NVIDIA codec headers | 13.0.19.1 archive pinned; FFmpeg enables NVENC. The inspected installed notice trees contain no separate nv-codec-headers notice. | The M7 preparation recipe adds the pinned original header files (containing their notices) and README under `share/licenses/timelapse-maker/nv-codec-headers`; verify these in the prepared payload. |
| GTK | App-private 4.24.2 archive pinned; GTK COPYING and bundled roaring/timsort COPYING texts installed. | Preserve source and the exact Meson options; repeat clean runtime qualification when changing versions. |
| GNOME runtime | Platform/SDK 51, runtime GTK 4.24.1, libadwaita 1.10.0, LittleCMS 2.19 and libvpx 1.17.0 recorded in `runtime-baseline.json`. Installed platform/SDK commit IDs match that record. | Runtime/extension materials are distinct from the application source snapshot; preserve exact deployment inputs for reproduction. No runtime-wide transitive inventory was attempted here. |
| MCP and Python dependencies | 28 SHA256-pinned wheels, including MCP 2.3.0, in `mcp-dependencies.json`; all 28 installed distributions contain notice files. License labels and versions are copied from installed wheel metadata. | Native-wheel extension/bundled-component source and rebuild inputs still need a complete inventory. A wheel and its notice files are not a source archive. Pins are x86_64/Python 3.14 specific. |
| Lens calibration data | Lensfun-derived subset ships attribution, full CC-BY-SA-3.0 text and provenance for 56 original XML hashes from the recorded Darktable snapshot. No runtime Lensfun/Darktable dependency. | Preserve those exact XML inputs and an extraction recipe to reproduce the derivative data; both are now included and verified in [Lensfun source reproduction](M7_LENSFUN_SOURCES.md). |
| Optional CUDA processing | Installed module `timelapse-cuda.so` and `timelapse-kernels.ptx` are inherited from earlier qualification; local `build-flatpak-cuda.sh` uses host `nvcc` and CUDA headers. Driver libraries come from Flatpak extensions. | Select and pin a portable toolchain/driver build path, then qualify its actual output. Do not describe the standard CPU manifest as reproducing the installed CUDA payload. |

The source manifest includes the current native libraries, GTK and MCP pins, but explicitly disables CUDA and HIP processing. NVENC video encoding is a separate FFmpeg capability and is enabled. The installed development build was assembled incrementally from its previously qualified runtime, with audited application/native files replaced. These are different provenance paths, even when individual input versions agree.

The installed artifact contains 16 files under `/app/share/licenses` across two inherited naming layouts, plus the wheel and Lensfun notices. The inspected audit build inherited its application notice. M7 preparation adds an explicit application `LICENSE` install under `share/licenses/timelapse-maker/app` and codec-header notices to the recipe and local rehearsal payload. The machine-readable inventory deliberately retains the inspected audit commit as its baseline; the preparation evidence must record the new payload notice hashes. These additions do not modify the preserved foundation deployment.

Before distribution:

1. Assemble the actual dependency source/build materials, notices and resolved runtime/extension identities; hash them and tie them to the binary artifact.
2. Resolve the CPU-manifest versus installed-CUDA path and run an independent clean build/install/update from the reviewed source revision.
3. Verify the resulting payload includes application, codec/header, GTK, wheel and calibration-data notices, and complete review of the linked build's distribution terms.
4. Retain the existing M3, broader-device, visual/accessibility and human acceptance gates. A source inventory or smoke-test count does not close them.

Checks here were read-only file/metadata/hash inspection and JSON validation. No network fetch, dependency rebuild, installation, legal conclusion or broad audit was performed.
