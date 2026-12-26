# Troubleshooting

## The App Does Not Launch

Use a Linux Wayland session for the desktop app. Remove a `GDK_BACKEND=x11` override if present. Setting a variable alone cannot create a Wayland session. The standalone CLI and MCP server work without a display.

Check the installed Flatpak branch. A checkout and an installed app can have the same About version and different project readers. Continue using the same branch for the commands below.

```bash
flatpak list --user --app --columns=application,branch,version
```

From source:

```bash
python -m timelapse_maker.app
```

Flatpak:

```bash
flatpak run io.github.reelmesh.TimelapseMaker
```

For a non-GUI import smoke test:

```bash
flatpak run --cwd=/tmp --command=python3 io.github.reelmesh.TimelapseMaker -c 'import timelapse_maker; print(timelapse_maker.VERSION, timelapse_maker.__file__)'
```

## No Sequences Found

Make sure the files have:

- a stable prefix
- a numeric counter
- a supported image extension

Examples that work:

```text
P0001.JPG
P0002.JPG
shot_0100.png
shot_0101.png
```

The app scans the chosen folder and its direct child folders. It does not recursively scan every nested folder.

## A Sequence Is Split Unexpectedly

Missing numbers split sequences. This is intentional.

Example:

```text
P0001.JPG
P0002.JPG
P0005.JPG
```

The app finds one take ending at 2 and a second beginning at 5. For photographs appended to a take, use **Check sources…** in Media and review the new duration. To combine compatible takes across a gap, review **Join takes…** and choose a new destination. Keep the original numbered folders.

## The viewer is slow, blank or showing an earlier stage

1. Check the source filename and the output frame. A hold or a retime can show one photograph for several ticks. Check the enabled viewer and whether Before, Solo, a reference or a comparison slot is active.
2. Open the viewer quality menu. **Interactive** is useful while adjusting a control. Pause and choose **Accurate** to judge processing or **1:1** to inspect a small region. **Show final result in Edit** includes the selected delivery's framing and scaling. Read the failure detail before choosing **Retry preview**.
3. Check **Background tasks…** and **Project → Manage proxies…**. Build a short range first. Reconnect a missing cache drive or choose a writable cache root with room for new frames. Keep your original photo folders and project files.
4. Check **Preferences → Performance**. A decoder, compute device and hardware encoder may have different availability. Try automatic hardware selection or CPU processing with a software codec. Include **Copy diagnostic report**, selected quality, frame number and the last tool change when reporting a problem.

Play stays disabled during export. After a job completes, start playback explicitly. Background and Adaptive delivery can use previously cached frames for navigation. Wait for the job to finish before asking for uncached frames or a detailed proof.

## A project will not reopen or save

- Format 26 requires a compatible build. For an older build, open the earlier file preserved during upgrade. Changing a version number by hand can lose edits.
- If the project changed outside the app, save your current work under a new name. Compare the external version before deciding which to keep.
- For missing originals, use **Locate** and review the candidates. A preview bundle alone cannot replace missing source photos. Use **Versions and history…** to review recovery copies and snapshots.

## A job stopped or cannot start

Open **Deliver → Render log** and expand the failed job in the queue. Check available disk space, folder permissions, the first affected photo, dimensions, colour profile and the selected codec. A file that appeared or changed after review requires new approval. Check completed paths before restarting an interrupted batch. Incomplete movies restart from the beginning.

If the delivery lock is unavailable, check for a running export in another window, CLI session or automation client. If none is running, check that your desktop session has a writable runtime directory. Avoid deleting lock files while any job may be active.

A **temporary file cleanup** warning after publication means the completed output is still at the confirmed path. Inspect it before deciding whether to repeat the export. If you have recovered useful photos or a movie from an interrupted job, copy them to a permanent folder outside the app’s temporary folders, verify the copies and use those as your inputs. A later export may remove abandoned temporary folders.

For a linked Resolve proxy, compare the filename stem, frame rate, frame count and starting timecode against its master. If a link fails, import the master directly and generate proxy media in Resolve. See [handoff details](DELIVERY_WORKFLOWS.md#take-a-master-and-proxy-to-resolve).

## Check the renderer

The native worker links to FFmpeg libraries. Its capabilities describe the installed codecs and filters. Check this first when an output is unavailable.

```bash
flatpak run --command=timelapse-render io.github.reelmesh.TimelapseMaker --capabilities
```

For a source installation using an external FFmpeg executable, also check its version.

```bash
ffmpeg -version
```

## Flatpak Build Fails With `/dev/fuse`

Use:

```bash
flatpak-builder --disable-rofiles-fuse --force-clean build-dir io.github.reelmesh.TimelapseMaker.yml
```

## Flatpak Export Fails Because Of Free Space

OSTree refuses to write repos on nearly full filesystems. Export to `/tmp` or another filesystem with enough free space:

```bash
mkdir -p /tmp/timelapse-maker-repo
flatpak build-export /tmp/timelapse-maker-repo build-dir
```

## Flatpak Builder Cannot Find AppStream Compose

If `appstreamcli compose --version` reports a missing helper, install AppStream Compose. On Nobara the package is `appstream-compose`. See [packaging prerequisites](PACKAGING.md#prerequisites).

## Icon Validation Fails

The install icon must match its hicolor directory size. Export `data/branding/timelapse-maker-icon.svg` at 256 × 256 pixels for the desktop launcher.

```text
data/icons/hicolor/256x256/apps/io.github.reelmesh.TimelapseMaker.png
```

