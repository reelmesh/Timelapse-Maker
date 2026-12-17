# M7 native-wheel and runtime source follow-up

This continuation gathers missing build evidence and inputs while preserving every installed application/runtime. It changes packaging tools and release records, not the shared GUI/CLI/MCP application operations.

## Native-wheel evidence

[Native-wheel build inputs](M7_NATIVE_WHEEL_INPUTS.md) now include matching upstream source files, release recipes, embedded wheel SBOMs, libffi 3.4.6 source and four additional constraint-pinned Python tool sources. Nine upstream/sdist byte comparisons and all four wheel hash checks pass.

The cryptography wheel's SBOM explicitly declares the exact OpenSSL 4.0.3 source hash and Linux build flags. This supersedes the earlier version-string-only inference. CFFI's release recipe identifies its intended libffi source/configuration; absent a build attestation or reproduction, that recipe does not prove the downloaded wheel's complete build environment. Pydantic-core's source is traced to the matching pydantic monorepo release through its SBOM and byte-identical source files.

The previously collected cryptography and rpds-py publisher attestations now **verify cryptographically** against their expected GitHub repositories. Verification used the official `pypi-attestations==0.0.32` tool in a disposable environment; its resolved requirements, public trust metadata and logs are retained. Wrong-publisher and altered-wheel checks both fail as expected. The application environments were not modified. [Verification record](../packaging/verified-wheel-attestations.json); [official verification workflow](https://docs.pypi.org/attestations/consuming-attestations/).

These are verified **publish** attestations, not full build provenance. No new attestations were invented for cffi or pydantic-core, whose endpoints returned 404. Historical source/metadata records remain unchanged and are superseded by these separate results.

## Runtime materials

[Runtime source archive collection](M7_RUNTIME_SOURCE_ARCHIVES.md) now verifies all **1,532 pinned archive entries** (1,223,578,965 bytes) offline, with **14 focused collector tests passing**. It also retains 348 git, 83 patch and 20 directory-source records explicitly; those are not claimed as collected by the archive tool. HTTPS mirrors may supply identical bytes; the original hash is never replaced to obtain a pass. Downloaded archives are not extracted or executed. The 637,640,276-byte Mozilla archive exceeds the ordinary collector's 128 MiB per-file bound; a separate 1 MiB streaming-buffer path verified it under unchanged resource guards. The ordinary collector limits were preserved. This inventory is not a replacement for the real BuildStream project.

The exact x86_64 bootstrap OCI manifest, configuration and **238,447,800-byte compressed layer** are collected and hash-verified against the digest pinned by the Freedesktop SDK recipe. The image remains an inert local artifact: it was not installed, unpacked or run. Standard resource guards reported no memory-limit/OOM events or guard stop.

The GNOME CI builder tag resolves today to a recorded index and x86_64 manifest/configuration. This is **not proof of the historical CI image** used to build the installed runtime. Its 518,654,597 bytes of layers were not downloaded. [OCI records](../packaging/runtime-oci-materials.json) distinguish the digest-pinned bootstrap from the tag-resolved builder. Initial blob requests failed because authorization was forwarded on cross-host redirects; stripping that header for blob storage allowed the metadata/layer checks to complete. Redirect self-checks cover same-host retention, cross-host removal and HTTPS enforcement.

## What remains

- Original native-wheel compiler/Rust/container versions are not fully recoverable from the collected floating `stable`, `auto`, `ubuntu-latest` and mutable image references. The OpenSSL declaration and CFFI recipe narrow the inputs but do not demonstrate binary reproducibility.
- Runtime archives do not replace git checkouts/submodules, patches, directory sources, BuildStream dependency resolution or recursive bootstrap-source reproduction. The runtime collector's final inventory identifies the remaining entries; no full runtime rebuild is claimed.
- A final tagged application revision, distribution review, [M3 limitations](M3_FORMAT_STORAGE_SESSION.md), broader hardware and human visual/accessibility acceptance remain open.

The next reproducibility step is a controlled native-wheel build using an explicitly pinned toolchain, followed by targeted qualification of a separate candidate. Further collection of current floating tags cannot establish the original historical build environment. The existing `m7-preferences` candidate and prior materials kit remain preserved; this follow-up supplies additional evidence without retroactively changing their records.

Additional materials: `build-native-m7-source-gaps/materials-addendum/`, with `MATERIALS_INDEX.json` and `SHA256SUMS`. The original release-material kit was separately rechecked unchanged. Aggregate verification is recorded in `benchmarks/engine/m7-native-runtime-gaps-validation-2026-11-29.json`.
