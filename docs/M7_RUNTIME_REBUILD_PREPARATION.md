# M7 runtime rebuild preparation

Follow-up: [isolated toolchain and project staging](M7_TOOLCHAIN_STAGING.md) now
qualifies the local sandbox and loads the 718-element graph. The audit below
describes the preceding preparation checkpoint; source-cache import and the full
runtime rebuild remain pending.

This preparation audit inspects the pinned runtime projects and existing source
receipts without extracting archives, importing plugins, invoking BuildStream,
installing tools or changing an application. It deliberately reports
`ready_for_runtime_build: false`: collected source material is not yet an
evaluated, staged BuildStream graph.

## Pinned inputs and prerequisites

The retained GNOME project requires BuildStream **2.6 or newer**; its Freedesktop
SDK junction requires **2.5 or newer**. The exact FDSDK tool recipes pin
**BuildStream 2.8.1**, commit `94f476e9fbb9a89094b6af59497fc5fcf73f6775`, and
**BuildBox 1.4.30**, commit `337bef0a8b82a560218e0679b7f3236b7dce2e83`.
The collected CI builder recipe points to that same FDSDK project revision.
These are recipe identities, not proof of the historical CI image's contents.

BuildStream's pinned source declares Python **>=3.10**. The audit retains its
build requirements and runtime lock text as evidence. Apache plugin revision
`2681232038711d5c3d4ef1ecc962321c33ec72c1`, GNOME's `buildstream_plugins` **2.7.0**
and community plugins **2.4.0** are distinct retained inputs; their junctions must
be respected when loading the actual projects. Presence on `PATH` is reported for
`bst`, `buildbox-run`, `buildbox-casd`, `bwrap`, `git` and `patch`; presence alone is
not version or sandbox qualification. No missing tool is installed by the audit.

Eight small project/plugin archives are streamed through SHA256 verification.
Selected recipe members are read as inert text with member-count, expanded-size
and selected-member limits; ambiguous members, links and sparse entries reject.
The audit binds Git capture receipts to their exact inventory and module report.
Segmented Git receipts, when supplied, are separately hash-bound and checked for
matching identity and verified status; their object
graphs are not redundantly verified here.

The bootstrap recipe's OCI digest is compared with the recorded image and its
actual manifest/configuration bytes. Layer presence and size are checked, but the
238 MB layer is not rehashed, unpacked or run by this preparation audit. Its prior
hash receipt remains separate evidence; bytes must be checked again before use.
Likewise, the 1,532 runtime archive collection result is cited as a prior receipt,
not claimed as a fresh rehash of every archive.

## Isolated rebuild sequence

The proposed directory `build-native-m7-runtime-rebuild/` must not already exist.
The audit only names `project`, `toolchain`, `config`, `cache`, `logs` and
`artifacts` children; it creates none of them. Future BuildStream configuration
must use the isolated config/cache, disable remote execution and artifact pushes,
and explicitly control source/cache network access. The upstream CI deployment
scripts and credentials must not be reused as a local build entrypoint.

1. Qualify the pinned BuildStream/BuildBox environment and sandbox under the
   existing memory, swap, disk, power and host/GPU guards. Do not infer that a full
   runtime build fits because source capture succeeded.
2. Materialize exact GNOME/FDSDK projects, junction patches and plugin sources in
   the isolated directory. Preserve original archives and source kits.
3. Evaluate the effective **x86_64** graph with **x86_64_v3 disabled**. Start from
   `sdk-platform.bst` and `sdk.bst`; resolve the three ambiguous local-source
   project contexts and verify conditionals/overrides before source staging.
4. Import the verified Git, archive, patch, directory and bootstrap material into
   the isolated source cache. Segmented Git stores require deliberate staging or
   a qualified mirror adapter; they are not assumed to be ordinary BuildStream
   mirrors. Verify offline staging before allowing builds.
5. Admit one guarded build target at a time. The matching manifest targets are
   `flatpak/platform/manifest.bst` and `flatpak/sdk/manifest.bst`; only later consider
   `flatpak/runtimes-repo.bst`. Compare module identities and qualify isolated
   output before any install or publication.

The generated installed Platform/SDK JSON manifests are inventories. They are
**not runnable Flatpak-builder or BuildStream projects**.

## Audit and limits

`packaging/prepare-runtime-rebuild.py` writes one new JSON receipt and refuses to
overwrite it. Root qualification runs this command under the established guards:

```sh
python packaging/prepare-runtime-rebuild.py --report /path/to/new-preparation.json
```

Optional `--git-captures` and `--git-modules` paths admit a freshly qualified capture
pair without editing an earlier sealed kit. **21 focused fixture tests pass** for
archive integrity/bounds, unsafe paths, alias coverage, stale module receipts and
segmented-evidence binding. A valid preparation report exits successfully even
when prerequisites are missing; invalid evidence fails rather than declaring the
runtime ready.

Full graph resolution, source staging, runtime rebuilding, historical CI/toolchain
reproduction and bootstrap source-to-binary proof remain unqualified. This work
changes no GUI, CLI, MCP, renderer or project-storage behavior and preserves the
foundation and installed development builds. Existing M3, human, hardware/platform
and release acceptance gates remain open.
