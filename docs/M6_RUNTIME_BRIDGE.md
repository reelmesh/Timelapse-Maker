# M6 runtime and installed bridge qualification

Later installation: [the audited development build](AUDIT_INSTALLED_BUILD.md) now includes these fixes and passes ten installed smoke checks; foundation remains unchanged/default. Results below describe the preceding qualification checkpoint.

This continuation adds an 8/10-bit x265 runtime and packages the MCP SDK for the Linux x86_64/Python 3.14 Flatpak. GUI, CLI and MCP share the `h265_10bit_mp4` codec ID, delivery planner and runtime preflight. Existing 8-bit HEVC remains available. GPU image processing and hardware video encoding remain separate requirements.

## Runtime and packaging

`packaging/build-x265-multilib.sh` follows the pinned x265 4.2 multilib recipe: a PIC 10-bit internal library links into the public 8-bit shared library. The existing FFmpeg ABI is retained; this change does not require rebuilding its libraries. Both shared and combined static archives are installed. Compilation uses two jobs and the existing qualification guards.

`packaging/mcp-dependencies.json` pins the SDK and complete dependency closure to wheel URLs and SHA256 hashes. Installation is offline from the fetched artifacts, without dependency resolution. Native wheels restrict this module to x86_64/Python 3.14; other architectures and Python ABI changes require new pins and qualification. The optional SDK does not affect the independent headless CLI interface.

The local candidate is a separate `m6-qualification` branch of `io.github.reelmesh.PyTimelapseMaker`. It combines the verified installed foundation runtime with current application files, the previously qualified Lens native renderer, the rebuilt x265 library, updated schema and exact pinned SDK wheels. This is incremental installed-artifact qualification, not a clean rebuild of every dependency or release packaging certification. Foundation remains the default branch; schema-14 saves remain incompatible with that older app.

## Targeted acceptance

The checks cover separate and combined 8-bit Main and 10-bit Main 10 native exports, full output decoding, profile/pixel-format metadata, and shared command/persistence behavior. Installed bridge checks load application code and MCP SDK from `/app`, use real stdio MCP to import/edit/save in the actual GTK window, reject stale revisions and out-of-scope access, and connect a host CLI to the installed socket. The installed CLI independently reads the saved project. Source files and host SDK paths are not injected into installed application subprocesses.

The socket remains opt-in through `TIMELAPSE_GUI_SOCKET`. A cross-sandbox client needs an explicitly shared directory visible at the same path on both sides, owned by the user with mode 0700; the socket itself is 0600. Flatpak-private `/tmp` is unsuitable for a host client. The qualification uses a private workspace subdirectory without broadening production filesystem permissions or exposing a network port.

**Result: 31 distinct targeted checks pass** (6.66 seconds), plus one repeated bridge check after fixing the launcher (5.57 seconds). The launcher now uses Python safe-path mode (`-P`), so a package in the launch directory cannot shadow the installed app. No resource-limit/OOM events or guard stops occurred. Peak charged memory was 499.39 MiB during compilation, 617.64 MiB during packaging and 315.16 MiB during installed tests. Existing GTK/GLib deprecation warnings remain.

All 4,202 recorded candidate files match the installed deployment. Qualified commit: `5098706bdf47d7da228bf419e423b4c8c8a42a546b842f7a5b305acad099683d`. Foundation commit remains `95857d612ff7f82aa1dcfcaea7c90034a68b81e1037dc47b453a09e8b7750c62`, and its current/default selection is unchanged. Evidence: `benchmarks/engine/m6-runtime-bridge-validation-2026-11-29.json`.

To launch this candidate explicitly:

```sh
flatpak run --user io.github.reelmesh.PyTimelapseMaker//m6-qualification
```

## Remaining boundaries

The subsequent [local NVIDIA hardware-encoding gate](M6_HARDWARE_ENCODING.md) passes and updates the qualification branch. Broader device/platform combinations, simultaneous GPU processing/encoding, human visual/artistic/accessibility/system-dialog acceptance and M7 clean-build/release qualification remain open. The [M3 format, physical-storage and longer-session limitations](M3_FORMAT_STORAGE_SESSION.md) are unchanged. Broad review remains assigned to the user's other model. No public release or remote push is part of this qualification.
