# M7 clean-build preparation and source materials

Later continuation: [M7 dependency and release materials](M7_RELEASE_MATERIALS.md) adds Cargo archives, exact wheel-generator sources, version-matching OpenSSL, runtime project recipes and a consolidated local kit. Complete native-wheel/runtime reproduction remains open.

Subsequent result: [the guarded clean build](M7_CLEAN_BUILD.md) and 13 installed smoke checks now pass in a separate `m7-clean` branch. Foundation and the installed audited development branch are preserved. The preparation records below remain historical.

The application build can now be prepared from a frozen, hashed source snapshot and local pinned inputs, without inheriting application files or media libraries from the installed development payload. This is **clean-build preparation**, not a completed dependency build, tagged release or installation qualification. Foundation and `m6-qualification` remain unchanged.

## Materials collected

- All **33 binary-build inputs** verified against existing manifest pins: FFmpeg, x264, x265, NVIDIA codec headers, GTK and 28 Python wheels. GTK was recovered from the original Flatpak source cache; no dependency version changed.
- All **28 exact Python source distributions**, matched to official PyPI wheel metadata and checked for SHA256, size and internal package identity. [Source collector and native-wheel gaps](M7_PYTHON_SOURCES.md).
- All **56 original Lensfun XML files** with their notices/provenance and a deterministic extraction recipe. Its output byte-matches the shipped 1,051-camera/1,492-lens subset. [Reproduction details](M7_LENSFUN_SOURCES.md).
- Exact deployed GNOME Platform/SDK commits, metadata and generated source inventories (389/537 modules). Their own notice says these generated manifests cannot be used by Flatpak Builder; they are provenance inventories, not complete BuildStream projects or source archives.

Materials are under `build-native-m7-sources/`; application build archives/wheels are in `inputs/`, Python sdists in `python/`, and runtime inventories in `runtime/`. Original Lensfun XML and the extractor are repository source files under `packaging/`.

## Self-contained clean inputs

`packaging/prepare-clean-build.py` validates a `prepare-release.py` snapshot, safely extracts only manifested regular files, resolves its Flatpak manifest and replaces remote/worktree sources with hash-verified local paths. It preserves the standard native CPU-processing manifest: CUDA/HIP remain disabled; NVIDIA video encoding remains separately enabled. This does not reproduce or remove the optional CUDA module in the installed development branch.

```sh
python packaging/prepare-release.py --output build-native-m7-sources/application-snapshot
python packaging/prepare-clean-build.py \
  --snapshot build-native-m7-sources/application-snapshot \
  --artifacts build-native-m7-sources/inputs \
  --output build-native-m7-sources/clean-inputs
python build-native-m7-sources/clean-inputs/verify-inputs.py
```

Each output directory must be new. The generated `BUILD.sh` verifies the complete input file set/hashes and the exact installed runtime/SDK commits before building. A changed runtime causes a clear failure; it never downgrades or modifies a shared runtime. The script refuses existing build/state directories and invokes Flatpak Builder with downloads, build cache and automatic tests disabled, two jobs, and no installation or force-clean option. Run it only within the established resource guards. Disabling automatic tests avoids the deliberate native memory-stop probes; targeted post-build checks are a separate required step.

The generated tree is relocatable: it contains no paths back to the development checkout, cached downloads or installed application payload. It still requires Flatpak Builder and the recorded runtime/SDK. An offline download-only admission check exercises its actual local source resolution without compiling dependencies or touching installed applications.

## Verification and remaining gates

**27 focused checks pass** across clean-input preparation, Python collection and Lensfun extraction. These cover checksum/identity mismatches, unsafe archive paths, missing inputs, source/config preservation, overwrite refusal and runtime/hash verification. Real-input preparation, offline admission and artifact hashes are recorded in `benchmarks/engine/m7-clean-input-validation-2026-11-29.json`.

The collected Python sdists do not yet reproduce their binary wheels: Rust crate archives/toolchains, OpenSSL/libffi build inputs and original wheel build provenance remain open. Recorded Cargo versions/checksums and binary strings narrow those tasks but do not prove complete source closure. Runtime source inventories also need their matching BuildStream/bootstrap/source materials. GPU processing still needs a portable toolchain route and actual broader-device qualification.

Next: run the clean CPU-processing build from these inputs under the existing guards, qualify its GUI/CLI/MCP/native artifact, then perform clean install/update testing. Select a release version and reviewed tagged revision before final release packaging. The dirty source snapshot is explicitly unpublished and not release-ready. Existing M3, physical storage, visual/accessibility/human, hardware/platform and distribution-review gates remain open. No new application behavior, package upgrade, installation, public release or broad review is claimed here.
