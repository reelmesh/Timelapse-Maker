# Resolve handoff on Linux

This is a file-based workflow. Timelapse Maker prepares corrected, high-resolution footage. Assemble voice-over, camera footage and B-roll in Resolve. Retain the original photos and the editable `.tlmaker` project separately.

**Live Resolve qualification is outstanding.** Passing a worker or interchange test does not establish that a specific Resolve build can import the result. Record the running build and edition in Resolve’s About dialog for each trial. An installed readme alone cannot establish the running version.

## Prepare a folder

1. Choose the clips in Sequences. Leave separate files selected to re-order individual takes in Resolve. Combined mode bakes the checked clips into one movie. The manifest still records each clip’s range within that movie.
2. Select a delivery variant with the intended framing. If a linked proxy is active, review uses its parent’s framing and master canvas. A normal handoff keeps the original raster after cropping. A custom canvas retains its chosen dimensions and scaling policy, including vertical crops and padding. Use an uncropped variant to leave the most room for reframing.
3. Choose a supported MOV rate. Integer rates are 24, 25, 30, 48, 50 and 60. The exact broadcast rates are 24000/1001, 30000/1001 and 60000/1001. Decimal 23.976 stays distinct. Choose the broadcast rate explicitly if appropriate. Timecode defaults to zero. A semicolon before the frame number enables drop-frame numbering at 30000/1001 or 60000/1001.
4. Choose Free or Studio for this handoff. Select ProRes 422 HQ with ProRes Proxy, or DNxHR HQX with DNxHR LB. Include corrected RGB16 PNGs only if individual rendered frames will be useful. This writes one per output tick including repeats and holds. The PNG estimate uses the uncompressed pixel count.
5. Review the master and proxy dimensions, marker counts, warnings and space estimate. Choose a new folder below an existing writable parent. Timelapse Maker checks the originals and selected destination again, verifies the media in private staging and publishes the folder once. Cancellation before publication discards the staging files. Cancellation after publication preserves the completed folder.

For an original-size master, the proxy fits inside 1,920 × 1,920 and keeps smaller photos and crops at their original dimensions. A custom canvas follows the selected scaling policy. **Fit inside · keep aspect** can enlarge a small photo, while **Fit inside · never enlarge** preserves its smaller dimensions. Check both reported sizes before starting the job, especially on vertical projects. Combined clips require matching output sizes.

Blackmagic’s [Resolve 21.1 codec list, Rocky Linux 8.6 CUDA tables](https://documents.blackmagicdesign.com/SupportNotes/DaVinci_Resolve_21_Supported_Codec_List.pdf#page=13) lists ProRes and DNxHR decoding and restricts H.264 and H.265 decoding on that platform to Studio. Check the actual hardware and software before relying on H.264, H.265 or AV1. The Linux Free starting point is a UHD or smaller timeline with high-resolution source media. For an external proxy, the matching stem, frame rate, timecode and decodable codec follow [Blackmagic’s proxy linking guidance](https://documents.blackmagicdesign.com/SupportNotes/DaVinci_Resolve_17_New_Features_Guide.pdf?_v=1614240010000#page=19). If the external proxies fail, keep the masters and generate new proxies inside Resolve.

### Command line and MCP

An initial command reads the project and reports a review token. It creates no destination media. To publish, repeat the same command with `--token` and the returned value.

The CLI and MCP summaries show up to three distinct dimensions for each output type, the total number of distinct sizes, and the first three paired relative filenames in `sample_assets`. Check `marker_status` for mapped, excluded and ambiguous totals. The published manifest lists every pair and marker.

```sh
timelapse-maker resolve-handoff shoot.tlmaker --destination /media/edit/Shoot01 \
  --profile prores --edition free --full-verification --json
```

Use `--profile dnxhr` for the other pair, `--no-proxies` to skip proxies, `--photos` to include PNGs, repeated `--format` options to choose among `edl`, `fcpxml` and `otio`, or `--no-interchange` to skip all assembly files. The manifest and marker report remain available. Full verification decodes every movie frame. The default checks representative frames and the declared movie properties.

MCP `resolve_handoff` accepts the session ID, expected revision, destination and the same options. The destination and its parent must be within write scope. Repeat with the returned token to start a job and use `job_status` or `job_cancel`. Review again if the source, settings, revision or destination changes. Creating the handoff does not open Resolve or change its project library.

### Optional Studio import

Blackmagic’s [edition matrix](https://documents.blackmagicdesign.com/SupportNotes/DaVinci_Resolve_Studio_21_Features.pdf#page=4) places the scripting API in Studio. This separate, **unqualified** host integration follows the local `/opt/resolve/Developer/Scripting/README.txt` dated 26 May 2026. Resolve Free and Flatpak users should import the files manually. The app does not open a sandbox escape, launch Resolve, change its scripting settings or expose this import over MCP.

On a 64-bit Linux host with a trusted installation under `/opt/resolve`, start Studio yourself. Check that the local scripting permission is appropriate for this machine. Network scripting is unnecessary. Open your destination project and select an empty bin. A review verifies the master digests and queries the running Studio version, project and bin. Check each filename and the destination before confirming the import.

```sh
timelapse-maker resolve-import /media/edit/Shoot01 --edition studio --local-permission --json
```

Only repeat with both `--confirm` and `--token` followed by the returned token to authorize one import. The project, empty bin and file identities are checked again. Keep the bin selected until import finishes. The vendor call may complete partially and cannot be cancelled once sent. Inspect the bin before any retry. The operation adds the reviewed masters only. Link proxies, assemble the timeline and save in Studio directly.

## Inspect and move the result

Move the entire folder as a unit. Import `Masters/` into the Media Pool, link matching files in `Proxies/` if present and use the exact project rate. Check at least the first, middle and last pictures of every take. Include one cut boundary, a held frame and an animated framing change in the comparison. If a reader ignores a relative path, point it to the moved `Masters/` folder.

| File | Meaning and limitations |
| --- | --- |
| `README.txt` | Ordered master names, clip ranges and import reminders. |
| `manifest.json` | Versioned frame counts, relative asset names, SHA-256 movie digests, output raster and colour policy, rational clock, clip and source UUIDs and the full marker map. Repeated edits share a source ID. Paths to the original files, camera tags, custom comments, project notes and labels are omitted. Review the visible images themselves before sharing. |
| `markers.csv` | Zero-based photo indices, output offsets in the master and assembly, and durations. Repeats and holds use a range. Excluded clips, cuts and frames skipped by retiming have no visible tick. Replaced or temporally mixed pictures are marked ambiguous. Inspect those rows manually. |
| `Photographs/` | Optional corrected frames, per-photo hashes in `frames.csv` and a relative manifest. Rendered timing and framing are baked in. |
| `assembly.edl` | Trial CMX 3600 cut list, one video track with synthetic reel IDs and filename comments. Set the frame rate before import. There are no marker, colour, proxy or effect instructions. Check high frame rates manually. EDL is omitted above 999 events or across a 24-hour timecode rollover. See [Blackmagic’s EDL overview](https://documents.blackmagicdesign.com/UserManuals/DaVinci_Resolve_10_Reference_Manual.pdf?_v=1399618800000#page=320). |
| `assembly.fcpxml` | Trial FCPXML 1.10 assembly with mapped marker ranges, relative master URLs and exact fractional durations. Mixed rasters use the first master’s canvas. Check scaling and relink if prompted. See Apple’s [FCPXML document structure](https://developer.apple.com/documentation/professional-video-applications/creating-fcpxml-documents) and [relative media URLs](https://developer.apple.com/documentation/professional-video-applications/media-rep). |
| `assembly.otio` | Trial OpenTimelineIO timeline with relative external references, one video track and mapped markers. Time values use OTIO’s floating-point rate. The exact clock is also recorded as metadata. See the [serialized schema](https://opentimelineio.readthedocs.io/en/v0.18.1/tutorials/otio-serialized-schema-only-fields.html). |

Every assembly references the rendered masters. Cuts, timing, corrections and framing are already visible in those pictures. An interchange file cannot reconstruct the editable Timelapse Maker controls. Treat proxy links and timeline markers as items to confirm after import. A failed interchange import leaves the manual master workflow available.

## Qualification record

On 25 December 2026 the guarded CPU [camera workflow](../../benchmarks/engine/resolve_workflow.py) passed for ProRes HQ / Proxy and DNxHR HQX / LB. Each pair used a 4592 × 2584 master and a 1920 × 1080 proxy. The test moved the folder, checked the digests and read all seven timestamps at 24 fps, including a cut and end hold. The timecode track began at `01:59:59:22`. See [output qualification](OUTPUT_QUALIFICATION.md#evidence-and-checks) for the comparison limits and earlier failures. This verifies the local files before import. The live trials below remain open.

The automated cases in [test_resolve_handoff.py](../../tests/test_resolve_handoff.py) exercise review, publication, interchange structure and error handling with simulated movie outputs. The guarded [native cases](../../tests/test_resolve_handoff_native.py) use short 256 × 144 synthetic takes and real encoders, verifiers and MOV timecode tracks. [Delivery clock tests](../../tests/test_delivery_clock.py) check additional rates and independent probes. None of these loads Resolve.

The 23 December 2026 development run passed all 36 tests in the handoff, native handoff, jobs, MCP server and MCP integration group. The two handoff media cases verified separate ProRes and combined DNxHR pairs at 24000/1001 with matching timecode, corrected PNG counts and a moved folder. These small fixtures do not establish full-resolution speed, Flatpak behavior or acceptance in a live NLE.

The [Studio permission and import tests](../../tests/test_resolve_scripting.py) and [desktop confirmation tests](../../tests/test_resolve_import_ui.py) passed in a separate guarded run using a simulated Studio connection. They exercised refusal, preview and explicit approval without loading vendor code or changing any Resolve project.

Use a separate test project for each trial. Record the date, exact Resolve edition and build, OS, GPU and driver, Timelapse Maker revision, selected profile, clip dimensions, rate, starting timecode, colour settings and observed differences. Repeat on Studio separately if available.

| Live test | Acceptance check | Free on Linux | Studio on Linux |
| --- | --- | --- | --- |
| ProRes HQ / Proxy | 4592 × 2584 footage on a UHD timeline, usable crop/reframe, same pictures at first, middle and last proxy toggles | Pending | Pending |
| DNxHR HQX / LB | Repeat the same test and compare levels and colour | Pending | Pending |
| Timing | Verify 24000/1001 and a drop-frame boundary, retime, hold and cut against the report | Pending | Pending |
| Relocation | Move the entire folder before import, link proxies, repeat after a second move and identify any manual relink step | Pending | Pending |
| Vertical variant | Check portrait framing, edge alignment, aspect and padding after proxy toggling | Pending | Pending |
| Corrected PNGs | Import each numbered folder as a sequence at the exact rate and compare frames with its master | Pending | Pending |
| EDL | Import alone and check reel matching, every cut and final duration | Pending | Pending |
| FCPXML | Import alone and check relative references, clip order, timecode, scaling and marker ranges | Pending | Pending |
| OTIO | Import alone and check reader availability, references, duration and marker ranges | Pending | Pending |
| Optional direct import | Confirm local permission, preview the selected empty bin and check that only the approved master files appear | Unavailable | Pending |
| Final export | Integrate voice-over and regular footage, render a short section using original media and compare cadence, levels and colour | Pending | Pending |
