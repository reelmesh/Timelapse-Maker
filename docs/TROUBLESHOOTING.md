# Troubleshooting

## The App Does Not Launch

Check that GTK 4, libadwaita, PyGObject, and FFmpeg are installed.

From source:

```bash
python -m timelapse_maker.app
```

Flatpak:

```bash
flatpak run io.github.reelmesh.PyTimelapseMaker
```

For a non-GUI import smoke test:

```bash
flatpak run --cwd=/tmp --command=python3 io.github.reelmesh.PyTimelapseMaker -c 'import timelapse_maker; print(timelapse_maker.VERSION, timelapse_maker.__file__)'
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

The app treats this as two sequences: `1-2` and `5`.

## FFmpeg Fails

Open the log panel and look for the FFmpeg error. Common causes:

- output folder is not writable
- codec is not supported by the installed FFmpeg build
- input images have mixed dimensions or corrupt frames
- FFmpeg is missing inside the Flatpak/runtime environment

Check FFmpeg availability:

```bash
ffmpeg -version
```

Inside Flatpak:

```bash
flatpak run --command=sh io.github.reelmesh.PyTimelapseMaker -c 'command -v ffmpeg && ffmpeg -version | head -n 1'
```

## Flatpak Build Fails With `/dev/fuse`

Use:

```bash
flatpak-builder --disable-rofiles-fuse --force-clean build-dir io.github.reelmesh.PyTimelapseMaker.yml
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

The install icon must match a valid hicolor size. The repo keeps the original `icon.png` for project identity and uses a generated 256px icon for desktop metadata:

```text
data/icons/hicolor/256x256/apps/io.github.reelmesh.PyTimelapseMaker.png
```

