# M6 software delivery profiles and preflight

Export now offers a compatible **Codec profile / bit depth** selector. Existing defaults and saved codec IDs are unchanged. Additional software choices are VP9 Profile 2 (10-bit 4:2:0), ProRes 422/LT/Proxy (10-bit 4:2:2), and DNxHR HQX (10-bit 4:2:2). CRF follows the saved quality value for every CRF-based profile; fixed-quality profiles disable the GUI CRF control.

The shared catalog drives GUI choices, CLI `delivery-profiles --json` and MCP `capabilities.delivery_profiles`. Headless edits select a profile through the existing `settings.codec_id` field. Project files and delivery presets retain that ID; destinations, filenames and creative edits remain independent. Schema 14 is unchanged because the structure is unchanged; older applications reject unfamiliar codec IDs rather than silently substituting another profile.

All profiles use the existing native and FFmpeg command planners. Native preflight checks the installed encoder/options, pixel format, container and first-frame geometry before correction analysis or publication. Catalog membership describes a supported configuration, not guaranteed availability in every installation: `validate` / `render_validate` test the actual runtime. GPU image processing remains distinct from hardware video encoding; these additions use software encoders.

Shared export admission now creates the chosen output directory when necessary, checks at least **5 GiB free**, and performs a small temporary write/fsync probe that is removed immediately. Separate and combined exports use the same check, with another admission check after native preflight before expensive processing. Existing outputs are preserved on admission failure. Standalone validation writes no encoded output but may create the destination directory and transient write probe.

The free-space check is a minimum reserve at admission, not a prediction or reservation of final encoded size. Full-source decoding, Deflicker analysis/reference bounds, final encoded size and future destination access/capacity remain explicitly unchecked by standalone validation. Existing cancellation, atomic publication and resource guards are retained.

**88 distinct retained checks pass** across the initial run and focused follow-up. Five retained profiles encode and fully decode in separate/combined mode; encoder/pixel-format/geometry and storage admission failures preserve existing exports. CLI validation and in-process MCP jobs agree. GUI selection, undo, presets and reopen pass; normal/compact screenshots were compared with the approved Export composition. Peak charged memory was 203.43 MiB; no resource-limit/OOM events or guard stop occurred.

Targeted evidence: `benchmarks/engine/m6-delivery-profiles-validation-2026-11-28.json`. Fixtures are tiny generated RGB16 photographs, not a new real-photo or long-session acceptance run. No native rebuild, installation or release occurred. Broad review is deferred to the user's other model.

The subsequent [runtime/installed-bridge qualification](M6_RUNTIME_BRIDGE.md) adds `h265_10bit_mp4` with a compatible 8/10-bit x265 build. Both 8-bit Main and Main 10 pass separate/combined native preflight, encoding and full decoding on the installed qualification branch. The earlier 8-bit-only rejection remains historical evidence. Running-GUI semantic automation and installed SDK/bridge checks also pass their documented gates.

The subsequent [local NVIDIA hardware-encoding gate](M6_HARDWARE_ENCODING.md) adds three explicit NVENC profiles. Remaining M6: broader hardware/device and human qualification. Broader delivery sizes/durations and release gates remain open. [M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain documented.
