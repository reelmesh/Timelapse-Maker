# Packaging

## App Identity

- App name: `Timelapse Maker`
- App ID: `io.github.reelmesh.PyTimelapseMaker`
- Version: `0.5.0`
- Runtime target: `org.gnome.Platform//50`
- SDK target: `org.gnome.Sdk//50`

## Files

- Manifest: `io.github.reelmesh.PyTimelapseMaker.yml`
- Meson project: `meson.build`
- Launcher: `packaging/timelapse-maker`
- Desktop file: `data/io.github.reelmesh.PyTimelapseMaker.desktop`
- AppStream metadata: `data/metainfo/io.github.reelmesh.PyTimelapseMaker.metainfo.xml`
- GSettings schema: `data/schemas/io.github.reelmesh.PyTimelapseMaker.gschema.xml`
- App icon: `data/icons/hicolor/256x256/apps/io.github.reelmesh.PyTimelapseMaker.png`

## Prerequisites

Install Flatpak tooling and the GNOME runtime/SDK:

```bash
flatpak remote-add --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user -y flathub org.gnome.Platform//50 org.gnome.Sdk//50
```

If your system has both user and system Flathub remotes, pass `--user` or `--system` explicitly.

## Validate Metadata

```bash
desktop-file-validate data/io.github.reelmesh.PyTimelapseMaker.desktop
appstreamcli validate --no-net data/metainfo/io.github.reelmesh.PyTimelapseMaker.metainfo.xml
```

## Build

```bash
flatpak-builder --disable-rofiles-fuse --force-clean build-dir io.github.reelmesh.PyTimelapseMaker.yml
```

`--disable-rofiles-fuse` is useful on systems or containers where `/dev/fuse` is unavailable.

## Export And Bundle

Use a temporary repo on a filesystem with enough free space:

```bash
mkdir -p /tmp/timelapse-maker-repo
flatpak build-export /tmp/timelapse-maker-repo build-dir
flatpak build-bundle /tmp/timelapse-maker-repo TimelapseMaker-0.5.0.flatpak io.github.reelmesh.PyTimelapseMaker
```

## Install Bundle

```bash
flatpak install --user -y TimelapseMaker-0.5.0.flatpak
flatpak run io.github.reelmesh.PyTimelapseMaker
```

Headless smoke test:

```bash
flatpak run --command=python3 io.github.reelmesh.PyTimelapseMaker -c 'import timelapse_maker; print(timelapse_maker.APP_NAME, timelapse_maker.VERSION)'
```

Expected output:

```text
Timelapse Maker 0.5.0
```

## FFmpeg Strategy

FFmpeg remains the render backend for v0.5.0. The app invokes `ffmpeg` directly from the runtime environment.

Before publishing a release bundle, verify that FFmpeg is available inside the Flatpak:

```bash
flatpak run --command=sh io.github.reelmesh.PyTimelapseMaker -c 'command -v ffmpeg && ffmpeg -version | head -n 1'
```

If FFmpeg is not present in the target runtime, add FFmpeg as a dedicated Flatpak module or runtime extension before release.

## Release Checklist

- `python -m compileall timelapse_maker`
- `pytest`
- `desktop-file-validate data/io.github.reelmesh.PyTimelapseMaker.desktop`
- `appstreamcli validate --no-net data/metainfo/io.github.reelmesh.PyTimelapseMaker.metainfo.xml`
- `flatpak-builder --disable-rofiles-fuse --force-clean build-dir io.github.reelmesh.PyTimelapseMaker.yml`
- `flatpak build-export /tmp/timelapse-maker-repo build-dir`
- `flatpak build-bundle /tmp/timelapse-maker-repo TimelapseMaker-0.5.0.flatpak io.github.reelmesh.PyTimelapseMaker`
- `flatpak install --user -y TimelapseMaker-0.5.0.flatpak`
- `flatpak run --command=python3 io.github.reelmesh.PyTimelapseMaker -c 'import timelapse_maker; print(timelapse_maker.APP_NAME, timelapse_maker.VERSION)'`
- Manually render one short H.264 MP4.
- Upload the bundle, source archive, and release notes to GitHub.

