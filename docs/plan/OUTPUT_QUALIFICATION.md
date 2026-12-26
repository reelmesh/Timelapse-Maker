# Output qualification

This is the engineering record for [P7.2](DELIVERY.md#p72--qualify-each-output-family).
Use the [application catalog](../../timelapse_maker/engine.py) for profile names and
the [worker rules](../../native/delivery.hpp) for admitted settings. The packaged worker
links the libraries specified by [native-dependencies.json](../../packaging/native-dependencies.json).
Running a system FFmpeg command alone cannot qualify that worker.

## What the choices preserve

| Output | Encoder input | Settings | Limits |
|---|---|---|---|
| ProRes 422 Proxy, LT, 422 and HQ MOV | 10-bit YUV 4:2:2 | `prores_ks` profiles 0–3 | Lossy. Even width. |
| ProRes 4444 and 4444 XQ MOV | 10-bit YUV 4:4:4 | `prores_ks` profiles 4 and 5, `alpha_bits=0` | Lossy. No alpha. An FFmpeg decoder expands `ap4h` and `ap4x` to 12-bit samples. Input precision stays at 10 bits. |
| DNxHR LB, SQ and HQ MOV | 8-bit YUV 4:2:2 | `dnxhd` profiles `dnxhr_lb`, `dnxhr_sq`, `dnxhr_hq` | Lossy. Minimum 256 × 120. Even width. |
| DNxHR HQX and 444 MOV | 10-bit YUV 4:2:2 and 4:4:4 respectively | `dnxhd` profiles `dnxhr_hqx` and `dnxhr_444` | Lossy. Minimum 256 × 120. Even width for HQX. |
| FFV1 MKV | Planar 16-bit RGB | Level 3, context 1, slice CRC enabled | Lossless in processed RGB. Editing and profile conversion can still change source samples. |
| HuffYUV MKV | 8-bit YUV 4:2:2 | `huffyuv`, Matroska VFW mapping | Lossless after colour conversion, chroma reduction and quantization. Even width. Compatibility with editors varies. |
| FFmpeg HuffYUV MKV | Planar 16-bit RGB | `ffvhuff`, Matroska VFW mapping | Retains the processed RGB16 samples. Requires the FFmpeg variant of the decoder. |
| Uncompressed RGB MOV | 16-bit RGB | `rawvideo`, big-endian RGB48 | Six bytes per pixel before container overhead. Very high disk demand. |
| Uncompressed YUV MOV | 8-bit YUV 4:2:2 | `rawvideo`, UYVY | Two bytes per pixel after colour and chroma conversion. Even width. |
| H.264 and H.265 lossless MP4 | Planar 10-bit YUV 4:4:4 | `libx264` High 4:4:4 Predictive, QP 0. `libx265` Main 4:4:4 10, lossless enabled. Both use the medium preset and zero-latency tuning. | RGB-to-YUV conversion and bit-depth reduction happen **before** lossless compression. Use FFV1 to retain the processed 16-bit RGB samples. File size depends heavily on content. |
| H.264, H.265 and H.265 Main 10 MP4 | 8-bit YUV 4:2:0 or 10-bit for Main 10 | `libx264` or `libx265`, CRF 0–51 | Even dimensions. The numeric quality is encoder specific. Old software CRF values above 51 remain readable for correction before export. |
| VP9 WebM | 8-bit or 10-bit YUV 4:2:0 | `libvpx-vp9`, CRF 0–63 | Even dimensions. Check editor compatibility. |
| AV1 WebM | Main 8-bit and 10-bit YUV 4:2:0, Professional 12-bit YUV 4:4:4 | `libaom-av1`, CRF 0–63, speed 6, zero lookahead. CPU decode via `libdav1d`. | Even dimensions for Main. Professional has limited player support. No hardware AV1 path is qualified. |
| NVIDIA H.264, H.265 and H.265 Main 10 MP4 | 8-bit YUV 4:2:0 or P010 for Main 10 | NVENC p5, CQ 1–51 or 0 for automatic | A working driver, suitable device and enforced GPU budget are required. Hardware support and image-processing acceleration are independent. |

Use the original-resolution ProRes 422 HQ or DNxHR HQX MOV path for the first
[Resolve Free on Linux trial](DELIVERY.md#p83--resolve-free-on-linux-first). No editor
import, proxy linking, Studio scripting or platform certification follows from a decoder test.

## Evidence and checks

### Lossless encoder memory

The first 4096 × 2304 camera proof run reached sustained pressure while
allocating an FFV1 v3 packet. We stopped that renderer. At 4592 × 2584,
FFmpeg 8.1.3 reserved and cleared about 1,411 MiB for one worst-case
16-bit RGB packet including allocation slack, before counting image storage.
The bundled [patch](../../packaging/ffv1-packet.patch) encodes into FFmpeg's
reference-counted packet directly and clears the padding at the actual end.
The codec still reserves about 1,328 MiB of **virtual address space** for
each such packet. Keep the existing memory guards. An unpatched system
encoder may still encounter the original limit.

The [two-frame check](../../tests/test_ffv1_workspace.py) generates two
4592 × 2584 RGB16 photographs one row at a time. Both independent decoded
SHA-256 hashes matched the original samples. The run took 7.01 s with a
592.33 MiB peak and no pressure events. Use `PTM_TEST_FFV1_WORKSPACE=1`
only in the guarded CPU scope.

### Sequence and clock checks

The [camera sequence comparison](../../benchmarks/engine/sequence_parity.py)
extends the [three-interface synthetic export](../../tests/test_m6_semantic_acceptance.py).
Run its `sample` and `long` cases separately under the guarded CPU Wayland
harness. The [shared camera check](../../benchmarks/engine/camera_guard.py)
also runs before the Edit, playback and Resolve benchmarks read photographs
or create frame links. It checks the kernel memory and swap limits, native
worker selection, settings backend, disk reserve and the read-only mount
containing all 115 distinct originals. Keep the outer workload monitor in
place for the entire run. The long case makes 2,000 links to photographs at
4592 × 2584. It checks cached seeks, cancellation and source identity, then
renders the whole edit through the GUI to a 320 × 180 RGB16 FFV1 movie.
An eight-photo cut, two adjacent-frame replacements, a linear-light blend
and six held frames should produce 1,998 frames at 24 fps. An independent
decoder checks the movie and its timestamps. CLI and stdio MCP each reopen
the saved project and request the same eleven output ticks. The comparison
checks the source index and exact output pixels at both ends, around the
cut and blend, and in the hold. The report contains counts and timings.
Full-size movie throughput requires a separate run.

On 25 December 2026 the guarded CPU pilot `p6-camera-pilot-01` used 40
distinct photographs. All 38 output frames and timestamps passed. The GUI
showed the correct frame at 11 requested ticks. The CLI and MCP each matched
the decoded RGB16 movie at all 11 ticks. The pilot also checked two cached
seeks, cancellation and unchanged originals. The isolated run took 32.46
seconds with a charged memory peak of 1,135.08 MiB.

The 2,000-entry repeat used the same 115 photographs. It passed all
1,998 frames and timestamps plus 11 GUI, CLI and MCP checks per interface.
The first render took 224.23 s, with a 1,283.88 MiB group peak and 185
memory.high events. Bypassing the denoise window when only sparse repairs
were requested took 201.72 s on repeat, with a 1,218.59 MiB peak and no
pressure events. Cancellation took 63 ms. These timings for 320 × 180 output
and a repeated take do not establish throughput for 2,000 distinct originals.

The [full-size MOV check](../../benchmarks/engine/resolve_workflow.py) passed
both cases in the guarded CPU run `p8-camera-pair-03` on 25 December 2026.
Six camera photographs, one cut and two held frames produced seven frames
at 24 fps starting at `01:59:59:22`. Each pair had a 4592 × 2584 master
and a 1920 × 1080 proxy. The test moved the folder, checked each file
against its manifest digest, read the MOV timecode track, compared all
presentation timestamps and checked the original photographs again.
On a 128 × 72 luma grid the greatest mean absolute difference per frame
was 0.57 for ProRes HQ / Proxy and 2.38 for DNxHR HQX / LB, below the
fixture limit of 5 on an 8-bit scale. These are framing checks on lossy
files. They do not measure grading accuracy. Together the two cases took
12.25 seconds with a charged memory peak of 733.18 MiB and no pressure or
OOM events. No editor was opened.

Earlier runs caught two issues at the camera resolution. The DNxHR encoder
now uses slice threads and accounts for its shared rate-control table.
The verifier distinguishes sRGB primaries and transfer from the JPEG or
MPO YCbCr matrix. It checks the staged file against the matrix negotiated
before encoding. The [EXIF tests](../../tests/test_exif_color.py) also
exposed an unspecified matrix after an RGB processing stage on a 256 × 144
fixture. The 25 December run `p8-srgb-16-cuda-match-driver` passed the
matrix checks with direct CPU delivery retaining BT.470 BG and deflicker,
sharpening and CUDA processing using BT.709 for the return to YUV.
The updated worker and shared camera guard passed both MOV cases and the
40-photo parity check again in `p9-camera-16`. The worst luma differences
were unchanged. This combined run took 42.99 seconds and peaked at
1,178.09 MiB of charged memory.

On 23 December 2026 the [mixed delivery queue test](../../tests/test_delivery_batch_native.py)
passed in 3.206 seconds in the guarded CPU development run `p9-selected-18-1`.
The fixture uses 240 synthetic RGB16 photos at 128 × 64. One cut removes 24
photos. A shared exposure ramp, 1.125× speed and a two-second hold produce
192 moving frames and 48 held frames, ten seconds at 24 fps. After a project
reopen, another timeline edit and a queue reopen, the ProRes master and
half-size proxy kept the same stem, rate, count and start timecode. All
216 retained source indices matched the PNG manifest. An independent decoder
found identical RGB16 samples in the 36 × 64 moving portrait FFV1 and APNG
outputs, including the end hold. This checks publication and timing on a
small fixture. Full-resolution throughput and Resolve import need separate tests.

The [camera variant test](../../benchmarks/engine/variant_workflow.py)
reopened the project and queue with five originals. The 4592 × 2584 ProRes
422 HQ master and 1920 × 1080 Proxy retained matching timecodes and frame
counts. The 1080 × 1920 animated FFV1 portrait matched the numbered PNG
sequence exactly for all six output ticks. The preview tiles at ticks 0,
2 and 5 matched too. Four full-resolution TIFF photographs retained the
original indices 0, 2, 3 and 4. Against crops of those independent TIFFs,
the largest mean absolute luma differences per frame on the 8-bit grid
were 0.00 for the portrait and 0.39 for the 3840 × 2160 output (limit 2).
The proxy differed from the master by up to 1.75 (limit 5). All five
source hashes were unchanged. The six-job run took 43.09 s with a 944.59
MiB peak and no pressure events.

The 22 December 2026 development runs passed 173 delivery checks, including all
19 software movie profiles in separate and combined mode. The comparison used
the native worker from the guarded development build and an independent FFmpeg
reader. The three NVIDIA profiles passed six preflight and managed-colour checks
on a Quadro RTX 3000 with matching 620.85.02 driver libraries inside the isolated
harness. The existing Flatpak's 620.70.06 userspace drivers did not match the host
kernel driver. That installation remains unqualified for hardware encoding.

On 23 December the development build reported **29 movie profiles**. The seven
additional software profiles above passed managed-colour checks, preflight,
separate and combined rendering, inspection, a full decode and local transcode.
The [raw delivery suite](../../tests/test_raw_delivery.py) also checks admission
using the camera resolution. The first run exposed one obsolete expectation in
the editor report tests, which allowed only 8, 10 and 16 bits. The test now
checks the Professional AV1 profile explicitly for 12 bits.

- The native `--capabilities` response includes `delivery_profiles` filtered by the
  linked encoder, input pixel format and muxer. Each entry describes exact fixed options,
  the adjustable quality control and its maximum. The registry describes a library build.
  The worker still opens the actual encoder and writes a trial header to memory before export.
- [Catalog tests](../../tests/test_delivery_profiles.py) compare native and command-line
  options and cover project and preset persistence. The [integration tests](../../tests/test_delivery_profile_integration.py)
  drive separate and combined movie jobs. An independent decoder checks the profile,
  format, dimensions and number of frames. Modified options, invalid dimensions, repeated
  keys and wrong containers must leave an existing destination intact.
- For the five lossless and two uncompressed profiles a short synthetic render adds the internal
  worker option `--encoder-input-hashes 1`. The worker logs SHA-256 over each of the
  first 16 frames at most. It hashes the active bytes of all sample planes, in order,
  immediately before encoding, excluding stride padding. An independent decode in
  the same pixel format must reproduce every digest exactly. The trace is off by default.
  It rejects preview, combined, preflight and analysis requests.
- The [managed-colour test](../../tests/test_native.py) checks transfer, primaries,
  matrix and an absolute mean error below 512 on a uniform 16-bit patch. This covers a
  flat field only. Keep the high-resolution ramps, real photos, cuts, holds, long sequences,
  device-specific cases and installed editor acceptance in [Phase 9](README.md#phase-9-qualify-the-complete-workflow).

## Destination safety and size

A review binds each target to its resolved directory and prior file identity.
The publisher stages the output on that filesystem, verifies the result, checks
the destination again and publishes through the pinned directory. Permission
to replace an existing movie is specific to the reviewed file. The source alias
check is repeated after verification and any queue checksum, including for
excluded or repaired photographs. Photo bundles and conversions always need
a new destination.

Combined output uses one processing backend. A subject-tracked clip requires CPU
sampling for the whole job under Automatic, even when the first clip uses no
tracking. Motion and exposure files share a 5 GiB scratch budget. Before each
copy the worker checks that at least 5 GiB will remain free on the cache drive.
The [combined safety cases](../../tests/test_combined_safety.py) simulate
insufficient space and a source redirect during publication.

The [size model](../../timelapse_maker/size_estimate.py) uses the encoder target
for bitrate and size modes, nominal ProRes rates, and the DNxHR block formula.
Uncompressed movie estimates use the exact sample size. DPX includes the
1,664-byte file header and row alignment. A separate allowance covers file
and filesystem overhead, in addition to the 5 GiB free-space reserve. The
worker checks space again as it writes. Constant-quality, lossless compressed,
animated and compressed photo sizes depend on source content and are shown
as unknown until there is data to measure.

The [combined plan](../../timelapse_maker/combined.py) admits at most 64 MiB
across the selected clips. Each clip must fit 128 arguments and 64 KiB after
the application moves large graphs, cuts, replacements, shutter widths,
per-piece transforms and spot lists into private temporary files. Those files
still count toward the plan budget. The worker opens each one without following
symlinks, checks its size and applies the same validation as inline settings.
The [transport tests](../../tests/test_temporal_transport.py) cover preflight
with 100,000 shutter widths, 4,096 replacements, and cleanup during cancellation.

At **4592 × 2584 and 24 fps**, uncompressed RGB16 needs 1,709 MB/s for
real-time playback and 142.4 GB for 2,000 pictures before overhead. UYVY
needs 570 MB/s and 47.5 GB. These figures describe the data rate. Destination
speed, sustained playback and simultaneous editor workloads remain unmeasured.

## Corrected photographs

The [photo export operation](../../timelapse_maker/photo_export.py) uses the complete
delivery graph, including the selected output size. Choose original size to avoid
resizing. It runs one encoder per selected clip in saved order. Each clip has its own
numbering even when the project combines movie exports. The target must be a new
folder. Validation reports the retained count and output ticks side by side.

```sh
timelapse-maker export-photos drawing.tlmaker --output drawing-png --mode ticks --validate-only
timelapse-maker export-photos drawing.tlmaker --output drawing-png --mode ticks
timelapse-maker export-photos drawing.tlmaker --output drawing-retained --mode retained --format tiff --json
```

**Ticks** is the default. It reproduces output order, repeated and dropped frames,
end holds and animated framing. **Retained** writes each kept photo once, respecting
In, Out and cuts while omitting retiming, rate conversion and holds. Animated Pan &
Zoom, differing per-piece transforms, temporal effects and photo replacements
require ticks. The manifest lists enabled temporal operations and the source
indices used for each replacement.

| Format | Samples written | Important limits |
|---|---|---|
| PNG, default | RGB16, compression level 3 | Every file receives a chunk CRC check. |
| TIFF | RGB16, Deflate | Each decoded RGB16 sample must match the encoder input. |
| JPEG | 8-bit full-range YUV 4:4:4, BT.601 matrix, quality scale 2 | Lossy. |
| WebP | RGB8, lossless | Reduces the processed depth to 8 bits before compression. Maximum dimension 16,383 pixels. |
| DPX | RGB16, big-endian | No log encoding. Check transfer handling in the receiving editor. |
| OpenEXR | Linear RGB float32, ZIP16 | Requires colour-managed, sRGB or linear BT.709 input. The worker applies the inverse sRGB transfer to sRGB samples. The processed SDR source limits the available range and precision. |

The [native writer](../../native/image_sequence.hpp) creates `0001/frame-00000001.png`,
`0001/frame-00000002.png` and so on, using the requested extension. It checks the
5 GiB free-space reserve for each packet. Before publication the verifier checks the
file count, dimensions, bit depth and consistent colour declarations. For PNG it checks
structure and chunk CRCs. For the other formats the worker decodes each packet and
the application compares its SHA-256 digest with a separate read from disk. The bundled
TIFF decoder treats the encoder's ResolutionUnit tag as unknown, so the TIFF check
compares every decoded row to the retained input instead of rejecting an unknown tag.
Publication uses an atomic directory rename that refuses an existing target.
Unsupported filesystems fail closed. The guarded development run passed 63 checks
including the [six-format tests](../../tests/test_photo_export.py).

`manifest.json` lists clip IDs, counts, dimensions, rate and colour information using
relative paths. `frames.csv` maps each image to its zero-based source index and gives
its size in bytes and SHA-256 digest. The PNG encoder receives the processed colour
declaration, including sRGB for an ICC-to-sRGB transform. An untagged source can
remain untagged. Output photos omit the original camera profile, EXIF and location
data. Neither file lists the source directories. These formats currently require opaque
images. The manifest describes the processed colour declaration. File formats differ
in the tags they carry, so verify how an editor interprets the files.

## Animation

Select **Output ticks** and use `apng`, `animated-webp` or `gif` in the same
photo export operation. Each clip produces one looping file in the new folder.
These outputs require at least two ticks and opaque sources. The worker streams
encoded packets into the muxer, with one full picture per tick for WebP and GIF.
It preserves held frames. GIF and WebP delays use differences between rounded
absolute timestamps to avoid accumulating a rounding error over the sequence.

| Output | Samples | Timing and limits |
|---|---|---|
| APNG | 16-bit RGB | 1–120 fps. Numerator and denominator of the delay must each fit 16 bits. |
| Animated WebP | Lossless RGB after reduction to 8 bits per component | 1–120 fps. Millisecond clock, maximum side 16,383 pixels, file below 4 GiB. |
| GIF | Fixed 256-colour RGB332 palette | 1–50 fps. Centisecond clock. Gradients can band visibly. |

The [verification pass](../../timelapse_maker/animation.py) checks the structure,
frame count, dimensions, timing, infinite loop and file digest before publishing.
The [animation tests](../../tests/test_animation_export.py) exercise independent
readers as well as truncation, cancellation and competing destinations. The
development run on 23 December passed 342 checks across animations and photos.

## Local movie conversions

Inspect the clip before selecting a conversion. Specify a new output file or a
new folder. The original, its stream inventory and the destination are checked
again at execution. Each command below chooses a different destination.

```sh
timelapse-maker inspect-video input.mov --json
timelapse-maker convert-video input.mov --mode frames --output sampled --interval 5 --format tiff --omit-other-streams
timelapse-maker convert-video input.mov --mode transcode --output edit.mov --codec dnxhr_hqx_mov --output-fps 24000/1001 --omit-other-streams
timelapse-maker convert-video input.mov --mode rewrap --output copy.mp4
```

The [reader](../../native/video_convert.hpp) uses presentation timestamps from
the first picture. Start is inclusive and end is exclusive. A list of zero-based
indexes selects exactly those pictures. An interval selects the first picture
in each non-empty time bin. Transcoding with either selection packs the chosen
pictures consecutively at the requested rate. Without a selection it samples
the picture currently displayed at each output time, preserving duration.
For example, Matroska may store the second picture of a 24 fps video at 42 ms.
While every presentation agrees with the declared frame period at the stored
precision, the worker uses that period to avoid repeating the first picture at
41.67 ms. It keeps gaps between pictures and switches to actual timestamps
on the first disagreement. The verifier checks the output clock against the
selected source positions. Extraction by index or interval always uses the
original presentation timestamps.
Quarter-turn rotation is baked into the output on decode. HDR conversion and
mirrored or perspective orientation are unavailable. Every decoded frame must
match the original geometry, pixel aspect, format, chroma location, colour
matrix, range, primaries and transfer. This applies even to pictures omitted
by the selection. A transcode compares the staged file’s matrix to the one
negotiated before encoding. The result flags an unchecked matrix when the
worker reports an unknown value or lacks that part of the protocol. A video-only
conversion requires explicit approval to omit additional streams.

Compatible MOV ↔ MP4 and MKV ↔ WebM rewraps copy complete streams and check
packet content and timing before publication. The staged stream must retain
declared non-square pixel shapes, colour primaries, transfer, matrix and range.
Descriptive container tags are omitted. Metadata carried inside packets can
survive a rewrap. Incompatible stream combinations
and rewraps with edits fail before writing. The [conversion tests](../../tests/test_video_convert.py)
cover variable rates, non-zero starting timestamps, sampled extraction, rotation,
truncation, timestamp preservation, English and unspecified audio language tags,
cancellation and changed destinations. On 25 December the three rewrap cases
in `p9-selected-34-1` passed, including a tagged H.264 and AAC round trip
from MP4 through MOV and back. The sample aspect remained 4:3 and the
BT.470 BG matrix, BT.709 primaries, sRGB transfer and limited range survived
both copies. A separate pipeline test misidentified that source run as an
installed build. It passed in `p9-selected-36-1` after correcting the test’s
installation check.

On 26 December, all 193 [conversion](../../tests/test_video_convert.py),
[integrity](../../tests/test_video_conversion_integrity.py), inspection and
interface checks passed in `p7-integrity-19-match-driver`. The 20.76 s run
peaked at 539.39 MiB with no pressure events. The isolated test used matching
NVIDIA libraries for the encoder cases. These libraries are outside the bundle.
A previous run with the older runtime driver failed on the three NVENC profiles.

Packet verification hashes the original clock before remuxing and requires
exact conversion in both directions. The tests reject half-millisecond
timestamps that cannot survive a millisecond container clock and an incomplete
indexed AAC track after the last video packet. Audio priming, end padding,
declared channel layout and the complete display matrix must survive a copy.
A 90° turn of a 128 × 72 clip with 4:3 pixels produced a 72 × 128 FFV1 movie
with 3:4 pixels, including a second transcode from the Matroska container.
WebM can store only whole display pixels. The worker refuses unsupported shears
and offsets. If a container has no trustworthy packet index or duration, a
missing final packet at a clean boundary may still be indistinguishable from
an intentional ending.

## Advanced controls

The [validated settings](../../timelapse_maker/delivery_options.py) are shared by
projects, presets, named outputs and the worker command builder. A legacy preset
keeps its existing encoder settings and Lanczos scaling. Custom **Fit** uses the
largest even size inside the requested rectangle. **Crop** fills the rectangle
from the centre. **Pad** adds black bars and keeps the original aspect ratio.
The [scaling checks](../../tests/test_delivery_scaling.py) compare motion, still
and spatial output regions against decoded movie pixels.

- Quality uses CRF or device CQ where supported. Software H.264, HEVC, AV1 and VP9
  also accept a target average bitrate of 64–300,000 kb/s. Target size in MiB
  derives an average bitrate from the whole planned output duration. Compression
  and container overhead prevent an exact file-size guarantee.
- VP9 offers two passes for those bitrate modes, with at most 50,000 output
  frames. Statistics stay in the same worker's memory. The second pass starts
  after a frame-count check and a cancellation check. There are no pass logs
  in the project or source folders.
- Speed and tuning choices depend on the encoder. H.264 offers a profile limit
  and level. The worker checks dimensions, macroblocks per second and target
  bitrate at preflight. Publication checks the level reported by the reader.
  Baseline-compatible settings may produce a constrained baseline signal.
- RGB16 resampling and sharpening happen before chroma conversion. Explicit
  resampling uses CPU processing. **Tag only** changes declared transfer and
  primaries, retaining the sample values. **sRGB → Rec. 709** changes the transfer
  curve and tags and requires a supported ICC or declared sRGB source. Full and
  limited range controls apply to software H.264 and HEVC 4:2:0.
- Keep the path-free workflow comment, remove it or replace it with a public
  comment of up to 2,048 UTF-8 bytes. Movie verification checks the chosen
  comment's digest or absence. The generated JSON describes up to 32 clips in
  65,535 bytes, with counts for any omitted clips or cut lists. The project
  retains all edits. Timecode remains a separate choice.

The 23 December development run passed 403 checks, including [advanced encoder
tests](../../tests/test_delivery_options_native.py), GTK history, presets and
pixel comparisons. The transfer test requires unchanged RGB16 samples for a
tag-only change and an absolute error of at most one 16-bit code value for the
explicit conversion.

## Movie inspection, verification and clock

`timelapse-maker inspect-video clip.mov --json` reads one local regular file using
[restricted demuxers](../../native/video_inspect.hpp). It reports the container and
streams, coded dimensions, rotation, pixel format, colour information, language,
timing and reader availability. Source titles, camera data and locations stay out
of the report. Header counts are provisional. Inspection never opens external
references or network protocols.

Before native movie publication, the [verifier](../../timelapse_maker/video_inspect.py)
checks container and stream identity, the expected profile and pixel format,
dimensions, requested tags, packet count and cadence. By default it decodes
representative first, middle and last pictures. Full verification decodes every
picture. Both modes return sample hashes. These diagnose changes between decodes.
Only the separate lossless input comparison above tests preservation of the
encoder input. When the legacy fallback is used without a native verifier, it
can create a new file labelled unverified. It cannot replace an existing file.

The optional `rate` field accepts `24000/1001`, `30000/1001` or `60000/1001` with
matching numeric `output_fps`. Leaving it empty preserves decimal input such as
23.976. MOV accepts an optional `HH:MM:SS:FF` timecode at those rates or 24, 25,
30, 48, 50 and 60 fps. Drop-frame `HH:MM:SS;FF` is available for 30000/1001 and
60000/1001. Invalid skipped frame numbers are rejected. The verifier checks the
timecode on the picture stream and the separate `tmcd` track.

The guarded development runs on 22–23 December 2026 passed 74 inspection checks,
341 delivery and publication checks, and 272 clock and video checks. These suites
overlap. The [clock tests](../../tests/test_delivery_clock.py) independently read
the master and proxy clocks on ProRes HQ / Proxy and DNxHR HQX / LB pairs. Actual
Resolve import and relinking still need testing.

## Prepare a fresh CPU candidate

The [historical build](../M7_CLEAN_BUILD.md) records the safeguards and
the [preparation guide](../M7_CLEAN_BUILD_PREPARATION.md) lists the inputs.
Use a new absolute path under an ignored `build-native-*` directory for
`RUN`. Set `ARCHIVES` to a directory containing the four native archives,
GTK and the 28 pinned Python wheels. Freeze application changes during the
source snapshot. Keep the tests, build inputs and monitor scripts used for
this run unchanged until it finishes.

The default commits come from [runtime-baseline.json](../../packaging/runtime-baseline.json).
For a separate GNOME 51 qualification, record and review the exact installed
commits with `flatpak info --user org.gnome.Platform/x86_64/51 --show-commit`
and `flatpak info --user org.gnome.Sdk/x86_64/51 --show-commit`. Use both
full hashes together. The example below pins the Platform and SDK observed
on 25 December 2026. A later update requires its own qualification.

```sh
set -eu
: "${RUN:?Choose a new absolute run folder}" "${ARCHIVES:?Supply local build inputs}"
mkdir "$RUN"
python3 packaging/prepare-release.py --output "$RUN/source"
python3 packaging/prepare-clean-build.py \
  --snapshot "$RUN/source" --artifacts "$ARCHIVES" --output "$RUN/clean" \
  --platform-commit abed66b3511aac9ba311741a004f26e25b78efdc7604e8a24ea7c465f7ef7c3f \
  --sdk-commit 18a9694a42eacc70d09b270e2f60f75fa33ef6dd2c49d6bb6b630bf22367957b
python3 "$RUN/clean/verify-inputs.py"
sha256sum "$RUN/clean/input-hashes.json" > "$RUN/inputs.sha256"
```

The generated record keeps both historical and selected commits. Review
its input inventory, the source snapshot and the CPU-only processing options.
The verifier stops on an SDK, Platform or input mismatch. Put logs and
guard reports beside `clean/`, outside the verified file set, on the same
filesystem. A retry needs a fresh directory.

Use the established guarded queue for the build. Its sole workload command
is `sh "$RUN/clean/BUILD.sh"`. Keep the AC, host, GPU and 5 GiB storage
reserves, 1,280 MiB memory high threshold, 1,536 MiB early stop, 2 GiB
kernel ceiling and zero scope swap. The historical build allowed 5,400
seconds inside the scope and 5,460 seconds for the outer monitor. The
generated script verifies the inputs again, disables downloads, cache reuse
and automatic tests, and uses two jobs. Automatic Meson tests include
intentional memory failures. Run selected safe checks separately.

After a successful build, use `$RUN/clean/build/files` as `APP_FILES` and
run the checker below from `$RUN/clean/application`. Recheck both installed
commits. Keep the guard records and the checker output with the source
and input digests. Test the staged app in its isolated Flatpak sandbox.
This builds the application and its private libraries using the pinned
SDK and prebuilt wheels. Rebuilding the runtime and wheel toolchains,
testing an actual installation or upgrade, and publishing are separate steps.

## Native package inputs

Run the [offline checker](../../packaging/verify-native-inputs.py) from the exact
source snapshot used to stage the candidate. It reads the worker and libraries
with `readelf` and Python 3.11 or later. It does not start the application, load
media libraries or fetch source. Supply the actual Flatpak `files` directories
for the candidate, GNOME Platform and matching SDK.
`ARCHIVES` must hold the four files named by the [native recipe](../../packaging/native-dependencies.json).

```sh
python3 packaging/verify-native-inputs.py \
  --app "$APP_FILES" --runtime "$PLATFORM_FILES" --sdk "$SDK_FILES" \
  --archives "$ARCHIVES"
```

Save successful JSON output alongside the candidate's qualification record.
Check the worker hash before using it. The check compares the embedded FFmpeg
configuration and license strings, the worker's private library search path,
linked library names, app and runtime notices, source pins, and SDK and runtime
source lists. It rejects packages that shadow a runtime media library or the
bundled x264 and x265 encoders. It records any additional FFmpeg device and
audio libraries and the x265 static archive separately.
The [native notices](../../packaging/native-media-notices.md) and build recipe
install beside the app's MIT text. The FFmpeg directory contains all five
upstream license files.

The checker compares the worker architecture with the runtime's executable
loader. It finds Python through the Platform's interpreter and checks the
launcher, installed modules, GTK and Adwaita type libraries, interface assets
and schema location. It checks that the desktop command and icon, AppStream
entry and settings schema all use the current application identity.
The compiled cache check looks for the schema ID and
key names. Only the [installed test](../../tests/test_m7_clean_build.py)
reads the typed defaults through Gio. A static match alone cannot establish
binary compatibility, successful startup or device support.

For the sandbox check, run the installed test module with
`PTM_INSTALLED_CHECK=1` under the same resource guards. The tests import the
application from `/app`, ask the installed launcher for its profile list and
compare each encoder, pixel format, container and option with the worker.
They also check the photo and animation formats, exact rates, scaling,
preview limits, conversion and verification capabilities. During this query
the glibc loader reports which media libraries it initialized. The five
FFmpeg libraries must come from `/app/lib/timelapse-maker/ffmpeg`, x264 and
x265 from `/app/lib`, and the other media dependencies from the Platform.
Run the whole module on a clean CPU build. A development build with GPU
processing plugins can run the common checks separately. It cannot satisfy
`test_clean_cpu_payload_has_no_inherited_processing_artifacts`.

On 23 December 2026 the interim `legacy10` development stage, worker SHA-256
`366590e8ddecf0a6de8c4762b3a44ab1db7df40090c6abf53fb740c2baeff61a`,
matched the four source archive digests and 13 notices from those archives.
The five directly linked FFmpeg libraries and the optional `libavdevice` and
`libswresample` libraries matched the requested options. The worker and
Platform loader were both x86-64. The frozen source for this interim stage
matched 134 installed Python modules, 39 assets and 38 schema keys.
The runtime and SDK agreed on libaom 3.15.3, dav1d 1.5.4, libwebp 1.6.0,
libvpx 1.17.0, Little CMS 2.19.1, libva 2.24.1, XZ 5.8.4 and zlib-ng 2.3.3.
The optional CUDA module and both PTX files were present. The standard
manifest disables CUDA and HIP. The staged media directories contained no
development backups.

Before distribution, repeat the inventory on the exact artifact, check actual
loaded library paths inside the installed sandbox and run the media and device
checks there. Review every development backup or optional GPU file listed.
The [historical capture index](../../packaging/runtime-git-captures.json) has
libaom 3.15.2. The newer revision `b141d9c45db236335351c8a4b2a14b3ade27c937`
and its matching build inputs still need a separate source capture. An index
match alone cannot establish that the Git objects, patches and build tools
are available locally. Retain the actual SDK, platform, driver and compiler
inputs. Complete the [remaining release gates](../M7_RELEASE_PREPARATION.md)
and obtain a separate publication decision.

## Limits of this qualification

The FFmpeg 8.1.3 worker reports a GPL build. Its pinned configuration enables
libaom, dav1d and libwebp from the build environment. The driver, SDK versions,
packaged libraries, notices and checksum record must accompany release evidence.
No host encoder or network service is required for the packaged software paths.

| Option | Current limit | Available route |
|---|---|---|
| Hardware AV1 | A compiled NVENC symbol alone does not establish a usable encoder. A suitable GPU, matching driver, enforced GPU memory limit and device-specific sample checks are still needed. | Software AV1, VP9 or HEVC. |
| AMD and Intel hardware encoding | The package currently has no qualified AMF, QSV or VA-API encoding path. Decoding or presenting frames on a GPU does not imply encoding support. | Software H.264, HEVC, AV1, VP9 or a production intermediate. |
| RGB alpha | No complete transparent source-to-delivery path. Corrected stills and animations reject non-opaque sources. ProRes 4444 output uses no alpha. | Keep the original with its alpha channel for the editor. |
| Two-pass H.264 and HEVC | These wrappers use external pass statistics. The restricted worker only supports the tested in-memory VP9 path. | One-pass H.264 or HEVC bitrate, or two-pass VP9. |
| Resolve import and output speed | Import compatibility, peak-resolution AV1 speed and sustained disk throughput require measurements on the intended system. | Try the checked MOV intermediary first using a copy of the sequence. |

The source checks come from `configure`, `libavcodec/proresenc_kostya_common.c`,
`proresdec.c`, `dnxhdenc.c`, `dnxhddata.c` and the matching encoder declarations
in the [pinned FFmpeg source archive](https://ffmpeg.org/releases/ffmpeg-8.1.3.tar.xz).
