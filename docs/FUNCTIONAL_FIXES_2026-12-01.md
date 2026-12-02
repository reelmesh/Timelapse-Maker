# Functional corrections after UI approval — 1 December 2026

The user approved the compact UI and requested the previously deferred functional fixes. The main implementation plan is unchanged; M7 source collection and further UI polish remain paused. Foundation and all installed candidates are preserved.

## Corrected behavior

- Trim endpoint pictures now use the shared corrected renderer, including lens, crop, straighten, Pan & Zoom, Warp and deflicker. They show the exact included first/last source frame with the appropriate motion position, even when retime sampling skips an endpoint. Stale/cancelled previews cannot replace a newer request.
- Disabled End Hold retains its duration across save/reopen and remains excluded from rendered timing until enabled. Schema 15 adds this value and the lens snapshot fields below; older projects load unchanged. Earlier builds cannot open newly saved schema-15 projects. Keep an older copy if testing backward compatibility.
- Panasonic MakerNote LensType is read when standard LensModel is absent. Unique known spelling aliases resolve to the bundled Lensfun catalog; ambiguous matches and focal-only guesses are rejected. The available DMC-G7/45–200mm sample resolves to its lens. Its 45mm calibration specifies zero distortion, which is now explained instead of appearing broken.
- Camera/lens/focal selections can explicitly apply a calibration when identity metadata is absent/different. Non-native aspect ratios use a centred sensor crop with the optical scale preserved. This does not qualify off-centre crops or stretched pictures. Existing metadata-bound snapshots retain their strict behavior. Manual distortion remains independent.
- New Retime preset clicks persist the same linked Bezier nodes shown in the graph, so preview/render use the displayed curve. Existing legacy presets retain their original timing until the user explicitly changes them; conversion is described in the existing tooltip.
- Export admission errors appear in the existing issue/progress/log area and finish automation callbacks. Separate and combined outputs carry a bounded workflow comment (first 32 clip summaries, no absolute source paths), with actual dimensions/FPS in normal container fields. Playback stays stopped throughout export. The earlier silent-export report was not independently reproduced beyond admission failures; actual GUI exports are tested below.
- Framing Copy/Paste is available through existing CLI/MCP edit routes, using the same operation as GUI, target validation, scope checks and one history transaction. CLI `lens-catalog` and MCP `lens_catalog` expose the catalog; explicit `frame-inspect`/`frame_inspect` selection returns a portable profile for the existing edit route.

## Focused qualification

188 targeted checks now pass across the final run and a one-test fixture correction. These include real separate/combined GUI exports decoded by FFmpeg and inspected by ffprobe, exact Trim endpoints, native RGB16 centre-crop sampling/preview parity, lens GUI Apply/Undo/save, Play all in both output modes with synchronized Retime playhead, shared adapters, project migration and atomic/stale-save regressions. Raw logs are retained under `build-native-functional-fixes/qualification/`. No broad review or full suite is requested. The first run passed 66 checks and found a newly introduced combined-comment inheritance mismatch and an invalid synthetic Pan & Zoom test fixture; both were corrected before the final run.

## Boundaries

Human functional review remains necessary. The real Panasonic header is exercised read-only; tiny synthetic images exercise GUI binding and native centre-crop sampling. This is not a full-resolution optical calibration study or qualification of all Lensfun profiles. M3 camera-native alternate formats, physical removable/network storage and longer-session limits remain as documented. Hardware encoding and GPU throughput are not requalified by this focused CPU-rendering pass. No dependency rebuild or M7 source capture is performed.

## Installed candidate

`functional-fixes` is installed separately. Eight installed checks pass: source/renderer identity, actual GUI separate/combined output and metadata, corrected Trim/hold save, explicit export admission failure, native metadata bounds, actual installed CLI/MCP/GUI transfer and profile discovery, and atomic/recovery/stale-save protections. All 5,177 staged/deployed payload entries match; prior branches, default foundation branch and user settings match before/after. The installed smoke used isolated settings and generated photos.

Save and close any existing Timelapse Maker window, then launch:

```sh
flatpak run --user io.github.reelmesh.PyTimelapseMaker//functional-fixes
```

Installed commit: `d94b7683384c42cff15b834d01f5960eaa01a5f1849311cf78ec635ffae87a8f`. Bundle: `build-native-functional-fixes/TimelapseMaker-functional-fixes-2026-12-01.flatpak`. SHA256: `0d2244ed66fb972ff0bb2ddcb53e4e0b052af7a9f296441fa2c621758487a9de`.

Evidence: [source checks](../benchmarks/engine/functional-fixes-validation-2026-12-01.json), [installed checks](../benchmarks/engine/installed-functional-fixes-validation-2026-12-01.json). Initial failures remain in raw logs; the additional Warp fixture correction passed alone, without rerunning the 187 passing checks. Next: human functional review. Further UI polish and M7 collection remain paused. No commit, push or public release.
