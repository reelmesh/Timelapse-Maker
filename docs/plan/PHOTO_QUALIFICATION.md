# Photo fidelity and correction checks

[Processing plan](PROCESSING.md) · [Colour and memory limits](../COLOR_AND_MEMORY.md)

This note covers the photo paths in P5.1–P5.4. The shipping import path accepts JPEG, TIFF, PNG and still WebP. For camera RAW, develop a numbered 16-bit RGB TIFF sequence with fixed settings and import the TIFFs. Keep the originals and development sidecars together. Preserve capture times, aperture, shutter speed and ISO in the TIFF metadata when using Exposure ramp.

## Existing photo formats

[Reference decode fixtures](../../tests/test_source_reference_decodes.py) cover an 8-bit grey ramp and saturated patches in JPEG, TIFF, PNG and lossless still WebP. Compare decoded RGB from the lossless CPU FFV1 output to an independent Pillow decode, allowing one code of 8-bit rounding for lossless formats and three for JPEG. The separate 16-bit PNG and TIFF fixtures cover all 65,536 values in each channel, including flipped and transposed ramps to make a channel exchange visible. Those fixtures require exact RGB16 equality.

The existing [native checks](../../tests/test_native.py) cover ICC-managed input and unsupported transfers. Floating-point photos, HDR, transparent pixels and unqualified camera formats remain outside the scope of these checks.

## Real camera detail at 1:1

The [opt-in desktop check](../../benchmarks/engine/real_detail.py) uses the first eight photos from the read-only, 115-photo camera fixture. Run once in a fresh frozen checkout with the isolated Wayland qualification harness, CPU worker, CPU preview and existing storage, memory, power and deadline guards. Set `q` to that checkout's qualification directory. Keep the window visible during the check.

```sh
python3 "$q/run-tests.py" real-detail-01 "$PWD/benchmarks/engine/real_detail.py::test_real_detail"
```

The planned limits apply before the first trial. Start at 4592 × 2584 and crop to 4096 × 2304 without scaling. At 24 fps, cut source indices 2 and 3, step the manual Exposure ramp from 0 to +0.5 stops at source 5, then hold the last photo for two extra frames. Require the exact source sequence `0 1 4 5 6 7 7 7` and eight increasing timestamps starting at zero, each within half a container tick of its nominal time.

- Decode the CPU FFV1 master at full resolution. Require identical whole-frame RGB16 for the held frames and different pictures across the cut. Removing the manual step must reduce the measured brightness at output frame 3.
- At each output frame, compare every channel of the worker's actual 1:1 tile with the corresponding rectangle of the decoded master. Require exact RGB16 equality. For the paused GTK texture and the painted viewer, allow one 8-bit code per channel against the rounded RGB16 value on a fixed grid of interior pixels.
- Translate the first detail by +4 pixels horizontally and −3 vertically using overlapping crops. Require the native similarity tracker to recover the shift with at most one pixel of error at every corner and no unreliable frames.

The check verifies the eight original files before and after the run. Only numeric measurements and counts enter `detail.json` in the test's temporary directory. Each row of `samples` gives the output index, source index, RGB16 channel count, maximum RGB16 error, RGB8 channel count per grid, maximum texture error and maximum painted error, in that order. Both indices start at zero. The private working directory holds symlinks, intermediate images and the movie only during the check. These numerical limits do not establish monitor colour accuracy, subjective image quality or tracking reliability on other subjects.

The first camera run stopped during the lossless reference export.
After the [FFV1 workspace fix](OUTPUT_QUALIFICATION.md#lossless-encoder-memory), the guarded repeat passed on 25 December 2026 in 28.23 seconds, with a 1,039.23 MiB peak and no pressure events. Across eight 575 × 548 tiles all 7,562,400 RGB16 channel values matched exactly. The GTK textures matched all rounded grid values, with at most one code of difference in the painted viewer. The crop translation recovered the four corners to within 0.001 pixels. The two hold frames, exposure step, original file inventory and all timestamps also passed.

## Camera RAW experiment

The [opt-in comparison](../../benchmarks/engine/camera_raw_trial.py) uses a separate host environment with NumPy, rawpy and tifffile. Import, playback, export and Flatpak do not depend on these packages. The experiment is for trusted qualification samples on Linux, under the same memory, pressure and sequential workload safeguards as other native trials.

Before testing a camera, look up its exact model on the [LibRaw camera list](https://www.libraw.org/supported-cameras). Identify the compression tag of the sensor plane, since the embedded preview may use a different compression. Check a grey chart at fixed illumination, a highlight and a deep shadow. Keep the chart stationary and select a neutral area clear of shadows or specular clipping. Match the developed TIFF dimensions, stored orientation and sRGB transfer. The comparison requires untagged single-page RGB16 TIFF references to avoid applying different colour transforms.

Run the module as `python3 -m benchmarks.engine.camera_raw_trial` with these arguments in an isolated, guarded qualification session.

| Argument | Meaning |
| --- | --- |
| `--make`, `--model` | Exact camera strings from capture metadata |
| `--compression` | Integer TIFF compression tag for the single Bayer plane |
| `--white-balance` | Four fixed RGBG multipliers in sensor order |
| `--neutral-patch` | Left, top, width and height in stored pixels |
| `--raw`, `--tiff` | Two matching lists of 2–2,000 files with contiguous numbers |

The pilot admits one three-colour Bayer plane of 9–16 bits stored in a TIFF-like container, up to 24 megapixels and 256 MiB per file, subject to tighter current resource limits. A different model, compression, black or white level, camera matrix, sensor pattern or stored orientation stops the comparison. The [LibRaw processing contract](https://www.libraw.org/docs/API-datastruct-eng.html) and [rawpy parameter reference](https://letmaik.github.io/rawpy/api/rawpy.Params.html) describe the decoder controls. The experiment fixes AHD demosaicing, stored orientation, explicit white balance, unit exposure and brightness, clipped highlights and 16-bit sRGB output. Camera and automatic white balance, automatic brightening and automatic maximum adjustment are disabled.

The JSON report goes to standard output. It includes decoder versions, development settings, sensor data, dimensions, per-frame capture metadata and exposure estimate, fixed-patch standard deviation in stops, mean and maximum sampled code differences, sampled peak and white fraction, and Linux peak process RSS in KiB. A per-pair identity includes the recipe, decoder versions, sensor details and both files' revision stamps. The trial writes no caches, images or sidecars. Cancellation is checked between frames. The report always sets `qualified` to false.

### Recorded evidence

The [synthetic DNG test](../../tests/test_camera_raw_trial.py) passed all three cases on host Python 3.14.10 with rawpy 0.28.0 and tifffile 2026.12.12. The guarded run took 0.26 seconds and reported 101.59 MiB peak for the test job, with OpenMP limited to two threads and OpenBLAS to one. These are tiny fixtures with a 128 × 96 Bayer plane, black level 64 and white level 4,095. They showed zero measured fixed-patch variation between the repeated captures. The neutral patch matched the independent TIFF reference within 0.01 linear channel units. The test verifies byte-for-byte preservation of original DNGs, TIFFs and the XMP sidecar, plus rejection of a mismatched model or compression.

No actual camera model or compression mode has been qualified. The synthetic neutral patch does not establish real-camera demosaic accuracy, colour fidelity, memory needs at 4,592 × 2,584, or long-sequence stability. LibRaw was absent from the inspected GNOME 50 runtime. Direct RAW import remains gated on representative camera evidence, packaging and resource testing.

## Exposure and colour

### Brightness references

Exposure ramp uses retained photos for EXIF estimates. An excluded frame cannot fill a gap or supply the only measurement. The [correction checks](../../tests/test_correction_pipeline_safety.py) also cover moving averages across a discarded camera bump, and the reported shift and graph after limiting the stabilization crop.

In Edit, use **Deflicker → References & passes** to set weights for the main area and up to three additional areas. One native decode measures all selected areas on the stored source. Each area samples up to 256 × 256 pixels per photo. The fit ignores cut rows and areas with less than 25% usable samples. A 4 × 4 relative luminance grid can reject local movement. The baseline uses up to seven early retained rows. Recheck the areas if a moving object is present throughout that baseline.

The graph reports weak measurements, local motion, measured clipping and possible highlight loss under the proposed gain. A conservative peak warning can overestimate clipping. The graph displays up to 1,024 marked rows and retains full counts. Changing weights, strength or fit windows reuses compatible measurements. Moving an area or changing the source invalidates them.

One pass preserves the existing brightness fit. Two to four passes estimate the residual after the capture ramp and automatic colour gains. Sustained light changes split the fit. It stops early when the improvement stalls and keeps the total automatic correction within ±1 stop. Manual exposure and colour nodes are added after fitting. The composed correction is capped at ±4 stops per channel. This is a fit of measured source statistics, so inspect the corrected output for clipped highlights and changes in the subject.

The guarded [reference fixtures](../../tests/test_reference_exposure.py) and [GTK area controls](../../tests/test_reference_exposure_gui.py) passed with CPU worker `5eb2a1102a8fadfdbcb0a94c377a8751b22b62354f47417740b5441e48a33c9e`. On the 301-frame alternating-flicker fixture the accepted limits require less than 30% of the single-pass error, endpoint error within 0.055 stops and preservation of the three-stop ramp within 0.001 stops. Other fixtures cover a hand crossing a reference, a stable lighting step, clipping, cancellation and reuse of measurements.

### White balance and reference frames

**Colour drift** normally smooths red/green and blue/green ratios. **Use current frame** replaces smoothing with a match to the selected source frame. Match strength affects the automatic correction, capped at ±1 stop per ratio. Each region contributes only when it has usable colour in both photos. A cut, missing or unreliable target disables the match. The Inspector reports unavailable matches and counts frames without a shared reliable area. Manual corrections remain active. Clear the reference to resume smoothing. Zero strength bypasses the tool.

White balance adjusts red minus blue in stops. Tint adjusts the average of red and blue relative to green, also in stops. Positive changes add warmth and magenta respectively. Switch the graph between **Warmth** and **Tint** to edit independent sets of source-frame nodes. The application stores source indices from zero and displays photo numbers from one. The [numeric and native checks](../../tests/test_colour_balance.py) cover independent known RGB16 patch values, grey neutrality, cut rows, zero-confidence areas and a reference outside the trim.

### Reading scopes

Pause on a frame and open **Settings → Image scopes**. Choose the source before corrections or the corrected, scaled output before encoding. The source photo and output tick refer to the same timing-map position. The [scope reader](../../timelapse_maker/scopes.py) works directly on the worker's bounded RGB16 PNG, before display conversion. A thumbnail identifies the sampled image.

- Histogram uses 256 bins for each channel, with a logarithmic count axis.
- Waveform shows luma using Rec. 709 weights on full-range signal values. RGB parade plots each channel separately. Both preserve horizontal position in 128 × 128 cells.
- Clipping counts pixels with any channel at 0 or 65,535 before binning. An extreme colour can appear in both counts. Downsampling can hide or introduce peaks. Use original-size inspection and a decoded lossless render to confirm a suspect region.

The [scope fixtures](../../tests/test_scopes.py) distinguish exact clipping from codes 1 and 65,534. The [editor checks](../../tests/test_colour_scopes_gui.py) exercise stage changes, stale-worker cancellation and undo-safe graph controls. Numerical checks are separate from acceptance on real artwork, changing sunlight or a moving camera.

The decode fixtures passed in guarded run `p8-match-driver-queue-01` (146 checks across several features). The colour and scope checks passed after a graph label fix in `p7-match-driver-advanced-01` (403 checks across several features).

## Subject tracking

**Stabilize → Translation** uses the original tracker. Choose **Rotation & scale** to follow a still subject when the camera also rotates or zooms. **Flat canvas** estimates a perspective transform. Use it for artwork or another detailed plane. Different depths, moving clouds, water and repeated texture can fool the fit.

1. Select the first retained photo or **Use current** to pin a reference. **Go to reference** returns to it. A cut reference requires a new selection. If speed changes skip the selected photo, slow the clip or choose one still visible.
2. Draw the main area on Source. **Add area** includes up to three more rectangles. **Exclude** removes up to four rectangles where hands or other moving objects interfere. Masks stay fixed in stored source coordinates. Each drag commits once on release.
3. Use **Lock** for a stationary subject or **Smooth** for a slow intentional move. The existing X and Y motion nodes adjust the path. Review the crop cost, largest accepted fit error and any uncertain frames. A failed match holds the previous good position, or identity before the first match. **Next uncertain track** visits the first photo of each recorded span. The report retains the total number of uncertain photos and up to 256 spans. If matches fail beyond the reference, choose another area, tracking model or reference photo.
4. On **Flat canvas**, dashed lines show an optional four-edge proposal on the reference. **Use detected corners** accepts it. **Use area** starts from the main rectangle instead. Drag corner handles on the reference or enter source coordinates. Check alignment in the corrected output.
5. **Zoom to fill** searches the common image area over retained photos. The initial ×1.05 limit allows about 9.3% extra area loss. If full correction needs more, the Inspector shows the required zoom and how much correction remains applied. Increase the limit, up to ×2, to trade detail for less residual motion. With fill off the borders may be visible.

The limit applies to translation too. Projects older than schema 26 with stabilization already enabled load with a ×2 limit to preserve their wider range. Check large movements on opening these projects. The graph shows the effective correction after the cap. A motion node keeps its requested value, so raising the limit later restores more of the requested correction.

The [native CPU detector](../../native/subject_tracker.hpp) reduces RGB16 to a luminance pyramid with a maximum side of 1,536. It selects up to 120 strong corners in the included areas and matches each photo directly to the reference. The [robust fit](../../timelapse_maker/subject_tracking.py) uses source pixels. Rotation and scale require six matching points and 57% consensus. Perspective requires twelve, 78% consensus and support across at least 30% of each axis. These are rejection gates. They cannot prove that the matched detail belongs to the intended subject.

Moving a mask or changing the reference invalidates measurements. Editing a node, crop, corner or zoom limit recalculates placement from matching measurements. Smoothing and common coverage omit cuts. The resulting matrices feed the same RGB16 sampler as framing and lens correction. The interactive display uses a GPU scene transform or a mesh approximation. Verify critical corners in processed inspection. Automatic coverage is calculated in the stored source domain. Lens, later geometric changes and intentional borders need a separate check.

### Recorded tracking evidence

The [native test](../../tests/test_subject_tracking.py) used a 480 × 320 synthetic textured image, a mild rotation and zoom, a masked occluder, a cut 32 × −15 pixel camera bump and a small translation. Maximum source-corner errors were 0.0000, 0.0146 and 0.0016 pixels for retained indices 0, 1 and 3. With fill enabled, all three lossless FFV1 frames matched the CPU inspection tiles exactly, had no black pixels and stayed within ×1.05 with full correction. Separate numerical tests use known point pairs in 4,592 × 2,584 coordinates, including competing depth layers and outliers. They exercise the solver independently of detection. These cases were in a guarded run of 118 passing checks across tracking, cleanup and preview.

The [GTK overlay and background-analysis tests](../../tests/test_subject_tracking_gui.py) passed. An independent [display-pixel check](../../tests/test_warp_preview_reuse.py) exposed an unsupported generic matrix transform on the software renderer. Passing affine transforms as 2D and folding perspective into the viewer mesh corrected the sampled pixels. All 92 checks in guarded rerun `p5-track-ui-02` passed. The texture-swap microbenchmark reported a median 9.8 ms with an existing mesh. It does not measure total preview latency.

Guarded run `p5-zoom-07` passed all 180 selected checks, including the [translation cap](../../tests/test_cleanup_pipeline.py), its [effective graph values](../../tests/test_cleanup_gui.py) and the [shared zoom control](../../tests/test_subject_tracking_gui.py).

An [isolated CPU experiment](../../tests/test_opencv_tracking_trial.py) used [OpenCV feature tracking](https://docs.opencv.org/4.x/dc/d6b/group__video__track.html) and [robust transform fitting](https://docs.opencv.org/4.x/d9/d0c/group__calib3d.html) on synthetic **1,148 × 646** images. A forward and reverse check removed inconsistent correspondences. Scaling the measured corner errors by four gave **0.0109** source pixels for rotation and uniform scale, and **0.0339** for perspective. Both cases passed in 0.24 seconds with a guarded job peak of 107.98 MiB using OpenCV 5.1.0, NumPy 2.4.6 and one OpenCV thread. The two experiments used different images, reductions and transforms. Their measurements do not rank the trackers.

OpenCV is outside the application. No real canvas, full-size changing capture or long-session tracking has been qualified by these fixtures. Check the same fine details on first and last retained photos, both sides of a cut and both sides of an exposure step before accepting a model for a camera setup.

### Real camera corrections and confidence

The [camera workflow](../../benchmarks/engine/photographic_workflow.py) tests two ten-photo spans starting at source indices 0 and 55 of the 115-photo take. Use a guarded CPU worker and the read-only camera mount. Each span uses three weighted regions, motion rejection, exposure ramp, three passes of deflickering and a colour reference. The render skips two photos, then repeats the last retained photo for two ticks. The check inventories all originals before and after the run. Only measurements go in the repository.

| First index | Residual brightness before → after | Motion result | Estimated area lost to fill |
|---|---|---|---:|
| 0 | 0.00253 → 0.00022 EV | The rotation and scale fit failed away from the reference. The test explicitly retried Translation. | 1.93% |
| 55 | 0.02260 → 0.00512 EV | Rotation and scale flagged 5 of 8 retained photos. These held the previous valid track. | 0.037% |

These are internal consistency checks. Neither the motion of the subject nor the intended change in lighting is known. A low fitting error alone cannot establish that the camera was tracking the right details. Use **Next uncertain track** to inspect the flagged photos and try a different area, exclusion or model if the correction follows the subject.

At 4592 × 2584 input and 320 × 180 output, six random-access checks per span matched decoded FFV1 in RGB16. These included the cut, the last hold and a repeated request with fresh analysis. Both runs together took 24.22 s under the guard, with 550.18 MiB peak and no memory events. The [1:1 check](#real-camera-detail-at-11) separately covers native high-resolution inspection.

## Optical flow experiment

**P6.5 remains an isolated experiment.** Hold an existing photo or explicitly choose a neighbour blend for a gap. Dense synthesis is unavailable in the application, command line and automation tools. The [bundled filter list](../../packaging/native-dependencies.json) excludes [FFmpeg minterpolate](https://ffmpeg.org/ffmpeg-filters.html#minterpolate). There is no FFmpeg interpolation comparison or runtime dependency change.

The [host-only trial](../../benchmarks/engine/optical_flow_trial.py) creates five 256 × 160 scenes and hides the true midpoint from the estimator. Run [the tests](../../tests/test_optical_flow_trial.py) with output capture disabled to record the JSON report and the temporary PNG inspection sheet. To repeat the measurement separately, use `python3 -m benchmarks.engine.optical_flow_trial unused-sheet.png` under the same isolated CPU guard. The destination must be new. No camera files, caches or application jobs are read or written.

- [Dense Farnebäck tracking](https://docs.opencv.org/4.x/dc/d6b/group__video__track.html) estimates forward and reverse displacement from 8-bit luma. Three inverse iterations give the sampling coordinates at half time. [Bilinear remapping](https://docs.opencv.org/4.x/da/d54/group__imgproc__transform.html) samples original linear RGB16 values. The warped midpoint and ordinary blend both average channels at full precision with halves rounded up.
- The conservative version uses a deliberate **hold** or **blend** fallback. It rejects points outside either frame, a direction mismatch above 0.75 pixels or a channel mismatch above 5% of full scale. A gap longer than two capture intervals rejects the entire frame. Each trial result identifies the generated midpoint, fallback and decision mask. The sheet uses blend as fallback.
- All numeric errors are measured against independent linear RGB16 ground truth. Scores include pixels that differ between the true midpoint and at least one endpoint. The translation control also excludes a 12-pixel outer strip with no shared texture. Mean absolute error averages the three channels. A bad pixel has at least one channel more than 10% of full scale from truth. False edges count horizontal jumps above 8% when the corresponding true jump is below 2%.
- Only the inspection PNG uses 8-bit sRGB. Review it at 100% and compare fingertip silhouettes, the changing cloud, artwork revealed by a moving panel and a long-gap moving object with the held-out middle frame. Small global errors can hide consequential local errors.

The experiment runs on one CPU thread with OpenCL off and rejects any input above 512 pixels on either axis or 147,456 pixels in total. The unpacked host package and adjacent OpenCV libraries/metadata occupied about 172 MiB, excluding NumPy. This measures a headless Python wheel. A minimal native build would require its own size, licensing, resource and precision review.

### Measurements

The three isolated checks passed with OpenCV 5.1.0 and NumPy 2.4.6 in 0.58 seconds. The guarded job reported 96.12 MiB kernel peak. The Python process reported 104,292 KiB maximum RSS. These metrics have different accounting. All 65,536 codes survived a stationary warp and complementary 16-bit values averaged to 32,768. Cancellation stopped the trial before the second motion estimate.

Mean absolute error as a percentage of full scale, rounded to three decimal places, is below. The conservative path rejected 100% of the 30-interval gap and returned the ordinary blend. On fingertips it produced 665 false edges versus 631 for blend and 600 for dense. On revealed artwork the counts were 2,503, 2,256 and 2,881 respectively.

| Scene | Blend | Dense with fallback |
| --- | ---: | ---: |
| Translation control | 6.703% | 0.047% |
| Fingertips | 11.904% | 7.722% |
| Changing sky | 1.619% | 1.264% |
| Revealed artwork | 19.748% | 18.798% |

### Visual review

The 1:1 inspection sheet showed sharper moving fingers with dense flow than with a plain blend. It also showed bent lines in the artwork around the fingers. Local fallback produced broken contours and translucent patches. In the sky the missing bright wisp remained missing. Neither approach reconstructed the panel cleanly when it revealed new background. The long gap produced two translucent objects in the wrong places.

**Decision** — Keep optical flow unavailable. These synthetic images expose failures even with smaller mean errors. Real photographs, high-resolution resource use, visual acceptance and build qualification remain open. A held source photo is the safer option where invented detail would compromise the sequence.
