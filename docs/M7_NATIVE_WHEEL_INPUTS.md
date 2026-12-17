# M7 native-wheel build inputs

The native-wheel investigation now retains **85 material files (5.28 MB)** under `build-native-m7-sources/native-wheel-build/`: exact release-source references, Linux build recipes, embedded wheel SBOMs, libffi source and additional hash-pinned build-tool sources. No installed application, wheel or runtime changed; no collected code was executed or rebuilt.

## Findings and collected inputs

| Wheel | New evidence | Remaining boundary |
| --- | --- | --- |
| cryptography 50.0.2 | The pinned wheel's own `dist-info/sboms/sbom.json` declares OpenSSL 4.0.3, its exact archive SHA256 and Linux x86_64 build flags. The already collected OpenSSL source matches that checksum. Release commit `4dda5c7fe4ae71b8925f2551910a0ef959df9c7a` provides the wheel workflow and hash-pinned Python build constraints; its Cargo lock and pyproject byte-match the sdist. | The workflow uses `ghcr.io/pyca/cryptography-manylinux_2_34:x86_64`, without an immutable build-time image digest. Original Rust/compiler/image layers remain unproven. The SBOM is an artifact declaration, not a reproduced build. |
| cffi 2.1.1 | Release commit `fd33e7700f0ebafe6f30bd5053f13327221b77a2` explicitly builds **libffi 3.4.6** for Linux. That source is collected at revision `3d0ce1e6fcf19f853894862abcbac0ae78a7be60`; `setup.py` and `_cffi_backend.c` byte-match the pinned sdist. | No wheel attestation or embedded SBOM was available. The intended release recipe narrows the libffi input but does not independently prove what produced the downloaded binary. The recipe uses `manylinux2014` and an upgraded, unpinned cibuildwheel. |
| pydantic-core 2.50.4 | Its embedded wheel SBOM identifies the **pydantic/pydantic monorepo**, rather than the older standalone repository. Python release `v2.14.3`, commit `ea492e04654ab7f7a1f9287ea912419452ead4dd`, has core Cargo.lock, Cargo.toml and pyproject.toml byte-identical to the pinned core sdist. Its build workflow pins maturin 1.16.0. | Rust is `stable` and manylinux is `auto`; original resolved compiler/image versions remain unknown. No wheel attestation was available, so the source association is supported by matching files/SBOM rather than a verified build attestation. |
| rpds-py 2026.9.1 | Release commit `fc7a1853152f23ee056c07fc97bb2a63557553ed` provides the matching Cargo lock/pyproject and pins maturin-action `e83996d129638aa358a18fbd1dfb82f0b0fb5d3b`. Its embedded SBOM is retained. | The workflow uses `ubuntu-latest`/`manylinux: auto` and supplies no exact Rust or maturin version input. WHEEL metadata records maturin 1.15.0, but not the rest of the original toolchain. |

Cryptography's embedded OpenSSL build flags are:

```text
no-zlib no-shared no-module no-comp no-apps no-docs no-sm2-precomp no-atexit enable-ec_nistp_64_gcc_128
```

Its Linux wheel workflow additionally sets `OPENSSL_DIR=/opt/pyca/cryptography/openssl` and `OPENSSL_STATIC=1`. Four additional source distributions were collected from the release's constraints for its CPython 3.11 build path: **cffi 2.1.0, pycparser 3.0, setuptools 82.0.1 and uv-build 0.12.0**. Their official source hashes occur in the release constraints and their internal package identities match. Maturin 1.14.1 was collected previously. This is narrower than closure of those build tools' own transitive sources.

CFFI's Linux recipe uses `CFLAGS=-Dffi_call=cffistatic_ffi_call` and configures libffi with:

```text
--without-gcc-arch --disable-docs --with-pic --enable-shared=no
```

The full cryptography Git archive exceeded the 32 MiB acquisition bound. Its exact release-tag metadata, source-comparison files, build workflows and constraints were collected individually; its previously verified sdist remains the application-source input. The standalone pydantic-core release lookup failed; the monorepo association above was established from the embedded wheel SBOM and exact source comparisons, without substituting another dependency version.

## Verification and remaining work

Nine source-file byte comparisons, all four pinned wheel hashes, four embedded SBOM members, OpenSSL archive identity/checksum, libffi recipe/version and four constraint-pinned tool source hashes pass. Acquisition scripts and file checksums are retained beside the materials; [machine-readable source/build evidence](../packaging/native-wheel-build-inputs.json) and [validation results](../benchmarks/engine/m7-native-wheel-inputs-validation-2026-11-29.json) record the details.

```sh
cd build-native-m7-sources/native-wheel-build
sha256sum -c MATERIALS_SHA256SUMS
```

Publisher-attestation verification is recorded separately in `packaging/verified-wheel-attestations.json`; a verified publish statement still does not establish every original build input. No binary reproducibility claim, original build-time container reconstruction or complete native-wheel/toolchain source closure is made. These remaining gaps need original upstream build records/image digests or a separately qualified controlled rebuild, not guessed compiler versions.
