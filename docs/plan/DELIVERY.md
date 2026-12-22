# Delivery, conversion and Resolve handoff

[Implementation plan](README.md) · Phases 7 and 8 · Proposed acceptance checklist

**First useful result.** From one camera sequence, prepare an uncropped 4592 × 2584 master for reframing in Resolve Free on Linux, a matched editing proxy, and a 1080 × 1920 version with its own moving crop. Changing a shared light correction updates all three. Moving the vertical crop leaves the master and its proxy untouched.

## Phase 7. Outputs and conversion

### P7.1 · Model the outputs of one edit

- [ ] Extend the immutable [project](../../timelapse_maker/project.py) and shared operations with ordered, named variants and stable IDs. Load a format 24 project as one equivalent output with its existing framing, timing and delivery settings. Retain all original photos, clips, markers and preset IDs. Save to a new schema only with migration tests and an older-reader warning.
- [ ] Share clip corrections, kept frames and creative timing. Store framing overrides per variant and clip, including crop, aspect, animated Pan/Zoom and applicable Transform settings. Resolve overrides in the existing processing order. Reuse the shared timing map for each output rate. Give each variant its own size, scaling, codec, quality, naming and destination. Treat a full-frame master, UHD crop, portrait animation and corrected photo sequence as independent outputs.
- [ ] Make a linked proxy inherit its parent’s exact framing, timecode, output rate, frame count and order. Only storage resolution and encoding may differ. Changing the proxy’s crop requires detaching it into a separate variant. Keep editorial proxies distinct from disposable viewer caches.
- [ ] In Edit, show the active variant and whether a control is shared. Let users duplicate, rename, reset overrides, compare and undo. In Deliver, preview each variant and its final paths. Sequences still controls inclusion, order and combined mode. Default to one file per sequence per selected video variant. Reject incompatible combined dimensions or colour metadata before rendering.

**Pass when** a legacy export matches its baseline, variant edits survive Undo and reopen, shared edits invalidate exactly their dependants and the GUI, CLI and MCP produce identical frame selections and plans. Test an animated crop across a retime, cut and end hold.

### P7.2 · Qualify each output family

The [pinned FFmpeg 8.1.3 build](../../packaging/native-dependencies.json) starts with components disabled, enables file access and the image2 demuxer, and omits command-line programs. It decodes MJPEG, PNG, TIFF and WebP. The [current profiles](../../timelapse_maker/engine.py) expose a subset of its encoders. PNG preview encoding alone does not provide production image-sequence export. Inspect the bundled [worker](../../native/renderer.cpp) and probe each proposed combination on the target machine. A host FFmpeg installation says little about packaged support.

| Family | Available starting point | Investigation and acceptance |
|---|---|---|
| ProRes | MOV 422 Proxy, LT, 422 and HQ | Probe 4444 and 4444 XQ with `prores_ks`. Check actual precision and whether alpha survives the whole pipeline. [Encoder options](https://ffmpeg.org/ffmpeg-codecs.html#ProRes) |
| DNxHR | MOV HQ and HQX | Exercise LB, SQ and 444 through `dnxhd`. Verify legal pixel formats, dimensions and round trips. |
| Archival | FFV1 RGB16 MKV | Investigate HuffYUV and lossless H.264/H.265. Label the exact pixel domain preserved. Compare decoded samples to the encoder input and separately report any earlier colour or chroma conversion. |
| General delivery | H.264, H.265, VP9, selected NVIDIA profiles | Assess AV1 software and hardware encoders, dependency cost and speed. Keep current software paths available. |
| Numbered files | Native high-precision frame processing | Start with PNG and TIFF, then JPEG, WebP, OpenEXR and DPX. Qualify per-format bit depth, profile, transfer, naming and metadata. Define the conversion for float or log output before offering it. |
| Animation | Additional encoders and muxers needed | Investigate animated WebP, GIF and APNG. Check palette, alpha, frame-delay rounding, looping and duration in independent readers. |
| Uncompressed | Additional output paths needed | Probe RGB and YUV video and compatible containers. Calculate disk demand and sustained write rate before admission. |

- [ ] Extend the worker capability report, allowlists and build manifest together. Check licensing, source availability, package reproducibility, driver requirements and actual decode of a sample before enabling each combination. Record unavailable features with a reason and a viable existing alternative. Never silently reduce precision or substitute another explicit encoder.
- [ ] Use presets first. Under Advanced expose supported CRF, CQ or constant quality, bitrate, target size, two-pass, speed, tuning, profile and level. Offer valid 8/10/12/16-bit, 4:2:0/4:2:2/4:4:4 or RGB combinations, colour space, primaries, transfer and range. Distinguish converting pixels from changing tags. Include scaling algorithm, sharpening, aspect, padding and metadata preservation, removal or customization.
- [ ] Separate CPU, NVIDIA, AMD and Intel encoder choices from effects and decoding. Automatic uses qualified fallbacks. Validate expert parameters by encoder, name, type, range and conflicts. Keep paths, protocols and worker flags outside custom options. Show compatibility issues immediately and mark file size or ETA unknown until a meaningful estimate exists.

### P7.3 · Keep conversion inside Media and Deliver

- [ ] Protect every source, project and recovery file from output aliases, even with overwrite enabled. Reject collisions across variants. Check before queueing and again at publication, including same-extension conversions, symlinks, hard links and case-insensitive filesystems. Reuse the [destination checks](../../timelapse_maker/rendering.py#L130).
- [ ] Start with photo inputs. Inspect metadata, render a movie, batch-convert stills, or write a corrected sequence. Offer one file per retained photo or per output tick. Show the difference in counts when retiming or holding. Animated framing and synthesized frames require output ticks. If a photographer requests one image per retained source instead, ask them to switch modes or explicitly omit those time-based effects. Stage numbered outputs in a fresh sibling directory, verify the manifest and publish without merging into an existing folder.
- [ ] Add local video inspection and timestamp-based reading only after packaging bounded demuxers, parsers and decoders. Cover video to numbered images, selected frames or time intervals, timelapse sampling, video transcoding and optimized media. Check variable frame rates, nonzero start times, rotation, incomplete inputs and deterministic selection at interval boundaries.
- [ ] Offer [stream copy](https://ffmpeg.org/ffmpeg.html#Streamcopy) for compatible rewraps. Refuse incompatible streams or edits requiring decoding. Show which video, audio, subtitle and metadata streams will be retained or omitted before submission. Never silently discard audio. Keep mixing and editorial work in Resolve.

**Pass when** a numbered 240-frame fixture at 24 fps yields ten seconds, a held frame changes only the intended export mode, a rewrap preserves stream content and timing, and cancellation leaves existing outputs intact. Extend [profile integration](../../tests/test_delivery_profile_integration.py), [preflight](../../tests/test_delivery_preflight.py) and [rendering](../../tests/test_rendering.py) coverage.

## Phase 8. Queue and editor integration

### P8.1 · Durable queue

- [ ] Extend [jobs](../../timelapse_maker/jobs.py) and [rendering](../../timelapse_maker/rendering.py) with one persistent, versioned queue shared through application operations. Keep one heavy job active. Support multiple projects, per-job settings, reorder, duplicate and remove. Freeze project revision, source identities, variant dependencies, time map, resolved preferences, reviewed paths and exact overwrite permissions. A duplicate needs fresh collision checks.
- [ ] Persist queued, checking, rendering, paused, verifying, completed, failed, cancelled and interrupted states atomically. Recheck permissions, source identity, target collisions, storage and capabilities after restart. Never reuse stale approval when a file changes. Stop safely at supported boundaries. Resume only from verified checkpoints, otherwise restart the incomplete output and preserve completed files.
- [ ] Verify container readability, frame count, dimensions, rational rate, timestamps, tags and representative decoded frames before replacement. Offer full decode or checksums where feasible. Preserve [atomic publication](../../timelapse_maker/_storage.py), distinguish publication from confirmed durability, and reconcile a crash between publication and queue update. A late cancellation must retain completed paths and success.
- [ ] Add bounded history with settings, duration, throughput, output locations, failure reasons and notifications. Shutdown or suspend requires explicit opt-in for this run, platform support, a cancellable countdown and a clean, idle application. Skip it on failure, interruption, pending work or unsaved changes.

### P8.2 · Responsiveness during delivery

- [ ] Keep Exclusive as the starting point and fallback. Background allows editing against a frozen job with a fixed resource allocation. Adaptive yields resources on interaction or pressure and becomes the default only after qualification. These are execution modes independent of the Balanced resource profile.
- [ ] All modes pause and release playback before export, disable Play during preparation and rendering, and leave it stopped afterward. Allow lightweight editing within existing guards. Defer heavy preview work where it would compete with delivery. Explain any fallback in task details.

**Pass when** restart, changed media, low space, device loss, late cancel, invalid permissions and concurrent project edits cannot redirect or corrupt a job. Compare outputs with Exclusive and measure interaction against the Phase 2 budgets. Include [job tests](../../tests/test_jobs.py) and installed GUI checks.

### P8.3 · Resolve Free on Linux first

The local `/opt/resolve/docs/ReadMe.html` describes 21.0.1 Free accepting high-resolution media while limiting mastering to UHD. Verify the running version separately. Blackmagic’s [21.1 Rocky Linux CUDA tables, pages 13–14](https://documents.blackmagicdesign.com/SupportNotes/DaVinci_Resolve_21_Supported_Codec_List.pdf#page=13) list ProRes and DNxHR decode and mark H.264/H.265 decode as Studio-only. These are candidates and restrictions for testing on the actual Linux setup.

- [ ] Offer a Linux Free handoff preset and edition-aware warnings. Try ProRes 422 HQ MOV and DNxHR HQX MOV masters at original resolution with a matching ProRes Proxy or DNxHR LB file. Use identical filename stems in separate folders, matching rational rate and timecode per [Blackmagic’s proxy linking guidance](https://documents.blackmagicdesign.com/SupportNotes/DaVinci_Resolve_17_New_Features_Guide.pdf?_v=1614240010000#page=19). Verify timecode writing explicitly. The [worker parses decimal rates](../../native/renderer.cpp#L60). Preserve exact rational rates through the project, worker and container for new broadcast presets, distinguishing 24000/1001 from the literal 23.976. Keep legacy timing unchanged. Fall back to an imported master and Resolve-generated proxy if external linking fails.
- [ ] Package masters, proxies, optional corrected photographs, project information, markers and metadata in a structured folder with relative paths. Map markers through cuts, holds and retimes. Report excluded or ambiguous markers. Trial FCPXML, EDL and OpenTimelineIO individually on a simple ordered assembly. Document losses and always provide a readable manifest.
- [ ] Keep direct scripting optional for Studio. Check the [edition matrix](https://documents.blackmagicdesign.com/SupportNotes/DaVinci_Resolve_Studio_21_Features.pdf#page=4), installed `Developer/Scripting/README.txt`, local permission and Flatpak access. Preview intended imports and require explicit action. Retain file handoff without automation.

**Pass when** an actual Free installation imports the master on a UHD timeline, allows reframing, toggles proxy and original at matching first, middle and last frames, and preserves cadence and colour on export. Check a moved folder, fractional frame rate, markers and vertical framing. Record Resolve version, edition, GPU, OS and exact profile for each result. Studio remains unqualified until independently tested.
