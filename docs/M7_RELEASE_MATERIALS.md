# M7 dependency source and release materials

Follow-up: [native-wheel/runtime gap work](M7_NATIVE_RUNTIME_GAPS.md) verifies the available publisher attestations, establishes OpenSSL declarations from the wheel SBOM, collects additional source/build inputs and the pinned bootstrap image, and expands runtime source collection. The kit and inventory below remain the original immutable preparation record.

This continuation assembles a local, checksummed materials kit for the installed `m7-preferences` candidate. It does not publish a release, change installed applications or claim complete binary reproduction.

## Newly collected sources

- All **147 unique Cargo registry archives** from the original cryptography, pydantic-core and rpds-py source locks, verified against lock checksums and internal package identities. [Collector and focused checks](M7_CARGO_SOURCES.md).
- The exact packaging-tool versions recorded in the four pinned native wheels: maturin **1.14.1**, **1.16.0**, **1.15.0**, and setuptools **83.0.0**, respectively. Their source archives match official PyPI hashes and package identities. These identify the wheel generators, not the complete original build environments.
- OpenSSL **4.0.3** source from the official release, checked against its published SHA256 and internal version. This matches the version string in cryptography's binary; it does **not** prove the original wheel's OpenSSL configuration, patches or compiler inputs. [Source record](../packaging/openssl-source-material.json).
- Matching GNOME project and pinned build/bootstrap recipe materials, traced from the deployed runtime's recorded source identity. [Exact scope and unresolved runtime inputs](M7_RUNTIME_SOURCES.md).

[Native-wheel provenance](../packaging/native-wheel-provenance.json) retains the WHEEL generator metadata and available PyPI publisher records. Cryptography and rpds-py publish attestations name the pinned wheel hashes; the cffi and pydantic-core provenance endpoints returned 404. These collected signatures were **not independently verified**, and publish attestations are not build attestations. The collection uses the documented [PyPI Integrity API](https://docs.pypi.org/api/integrity/).

## Local kit

`build-native-m7-release-materials/kit/` contains:

- An unpublished current application-source snapshot, including the Meson preferences fix, shared GUI/CLI/MCP source, build recipes, tests, documentation and original Lensfun XML/notices.
- The original clean-build application snapshot, all 33 pinned application build inputs, 28 Python sdists, Cargo archives, wheel-generator sources, OpenSSL source and available runtime materials.
- The `m7-preferences` Flatpak bundle, candidate identity, installed notices, qualification records, acquisition scripts and a SHA256 index.
- A short README describing verification and reproduction boundaries. The source snapshot remains dirty/untagged and explicitly not release-ready.

The kit preserves both original build evidence and newer source changes; it does not claim that every newer documentation/test file was present when the binary was built. Its candidate application/native/library payload is unchanged from the clean build; the corrected compiled schema cache is the sole payload difference.

## Remaining release gates

Cargo source archives and the recorded wheel-generator sources are now collected. Still unproven are the complete native-wheel build environments (including Rust/compiler versions and build tools' own transitive inputs), Linux cffi's embedded libffi provenance, original OpenSSL build configuration, and full runtime/bootstrap source/binary reproduction. Runtime project archives contain recipes and pins, not every upstream module's source archive. Collected publisher signatures need independent verification before making verified-attestation claims.

Final version/tag selection and review, a release build from that exact revision, distribution review, [M3 limitations](M3_FORMAT_STORAGE_SESSION.md), and human visual/accessibility/hardware acceptance remain open. CUDA/HIP processing remains outside this CPU candidate's reproducible manifest. Installed builds are preserved, and no broad application/media suite is repeated for source-material collection.
