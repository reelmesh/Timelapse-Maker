# M7 Python dependency source materials

Latest build evidence: [native-wheel inputs](M7_NATIVE_WHEEL_INPUTS.md) records embedded SBOM declarations, exact source comparisons and release recipes; [publisher verification](M7_NATIVE_RUNTIME_GAPS.md) is now complete for the two available attestations. Historical inventory entries below are retained for provenance.

Continuation: [M7 release materials](M7_RELEASE_MATERIALS.md) now collect all 147 pinned Cargo archives, the four wheel-recorded generator source versions, version-matching OpenSSL source and available publisher records. The table below records the earlier inventory; original native build environments/provenance remain unproven.

All **28 exact source releases** corresponding to the pinned MCP wheels have been collected under `build-native-m7-sources/python/`. No package version or wheel was changed. [The source manifest](../packaging/mcp-source-materials.json) records each wheel pin, official PyPI release metadata digest, source URL, SHA256, size and exact package identity.

The collector first confirms that official release metadata lists the pinned wheel with the same SHA256. Each source download must match the recorded size/hash and its root `PKG-INFO` must identify the expected package and version. Archives are read without extraction or code execution. Existing matching archives are reused; conflicting files, symlinks, invalid downloads and competing destination files are not replaced. No Python package was installed or rebuilt.

Recheck or collect these frozen inputs:

```sh
python packaging/collect-mcp-sources.py --output build-native-m7-sources/python
```

`--resolve` creates a new manifest from exact pinned wheel releases and refuses an existing manifest. It never substitutes another version when a release is absent. Ordinary collection uses the checked-in manifest and verifies cached files without network access.

## Native-wheel source gaps

The source releases are useful build inputs, **not a complete reproduction of the delivered binary wheels**. The native-source inventory records build requirements and exact Cargo registry package versions/checksums from the archived lock files:

| Package | Collected source evidence | Still needed |
| --- | --- | --- |
| cryptography 50.0.2 | Python/Rust/CFFI source, Cargo lock with 32 registry entries, maturin build requirements. Installed `_rust.abi3.so` contains the version string `OpenSSL 4.0.3 29 Sep 2026`. | OpenSSL source/configuration and original wheel build provenance; registry crate archives and exact Rust/maturin/setuptools/CFFI build toolchain. The embedded string alone does not prove the full OpenSSL build inputs. |
| pydantic-core 2.50.4 | Source, Cargo lock with 101 registry entries, maturin requirements. | Registry crate archives and exact Rust/maturin/compiler/environment pins. |
| rpds-py 2026.9.1 | Source, Cargo lock with 18 registry entries, maturin requirements. | Registry crate archives and exact Rust/maturin/compiler/environment pins. |
| cffi 2.1.1 | C/Python source and setuptools build definition; `setup.py` uses libffi. Installed ELF dependency list has no separate libffi entry. | Exact libffi version/build inputs embedded in the wheel and setuptools/compiler/build-environment pins. ELF dependency absence alone is not a source provenance record. |

Registry counts overlap between packages and are not summed. None of these sdists contains a vendored Cargo registry tree. Build-system version ranges are upstream requirements, not reproducible build pins. Pure-Python sdists also need pinned build tools if reproducing their wheels from source. GNOME/runtime/driver materials remain separate from these Python releases.

Nine focused checks pass for exact cache reuse, hash/identity rejection, existing-file/symlink preservation, missing or mismatched release handling and endpoint restrictions. All 28 downloaded archives pass checksum and internal identity verification. No build, install, SDK/runtime mutation, full suite or distribution clearance is claimed.
