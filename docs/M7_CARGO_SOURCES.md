# M7 Cargo dependency source materials

All **147 unique Cargo registry archives** pinned by the three collected Rust-native Python source releases are now present under `build-native-m7-sources/cargo/` (16,366,431 compressed bytes). No dependency version, wheel, application code or installed build changed.

The 32 cryptography, 101 pydantic-core and 18 rpds-py lock entries overlap in four exact name/version pairs. Each archived Cargo lock was independently matched to its recorded SHA256 inside the checksum-verified original Python sdist, and its registry entries matched the inventory before qualification. All 147 downloads match those Cargo checksums and their own root `Cargo.toml` name/version. A second verification forbidding network access passed for every archive.

Recheck or collect the same pinned inputs:

```sh
python packaging/collect-cargo-sources.py --output build-native-m7-sources/cargo
```

The collector derives exact URLs from `packaging/mcp-source-materials.json`; it does not resolve newer releases. Only HTTPS `static.crates.io` downloads/redirects are accepted. Archive inspection is bounded and rejects unsafe paths, links, duplicate identity files and mismatched package identities; nothing is extracted or executed. Descriptor-anchored destination handling rejects symlinks, validates cached archives and atomically publishes verified bytes without replacing existing or competing files.

**16 focused checks pass**, covering cache reuse, digest/identity/path failures, existing file and symlink protection, competing publication, archive links/duplicate and aliased identity, conflicting pins and endpoint restrictions. Machine-readable hashes, owners, URLs, sizes and verification results are in `benchmarks/engine/m7-cargo-sources-validation-2026-11-29.json`.

These archives close the recorded **Cargo registry archive** gap only. They are source inputs, not a Cargo vendor directory or proof of reproducing the original binary wheels. Exact Rust/maturin/compiler/build environments, native OpenSSL/libffi inputs and wheel provenance remain separate gaps; runtime/bootstrap source closure is also separate. No installation, compilation, broad test suite or release clearance is claimed.
