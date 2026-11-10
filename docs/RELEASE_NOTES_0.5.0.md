# Timelapse Maker 0.5.0 Release Notes

Timelapse Maker 0.5.0 modernizes the project as a GTK 4/libadwaita desktop app and prepares it for Flatpak distribution.

The project is designed around a practical photography workflow: render from full-resolution stills so the resulting timelapse keeps room for later crop, zoom, pan, and reframing work instead of being limited too early to a common delivery resolution.

## Highlights

- New app name and identity: Timelapse Maker.
- Flatpak ID: `io.github.reelmesh.PyTimelapseMaker`.
- GTK 4/libadwaita application shell.
- Split Python package for engine, runner, monitoring, presets, and UI.
- H.264 MP4 remains the default safe render path.
- FFmpeg remains the rendering backend.
- Original-resolution rendering remains central to the workflow for later crop and zoom flexibility.
- JSON preset compatibility preserved.
- Flatpak bundle included as `TimelapseMaker-0.5.0.flatpak`.

The tracked bundle is the original 0.5.0 artifact and predates the latest accepted source fixes. Rebuild and smoke-test it before publishing an updated release.

## Verification

The release bundle was built and smoke-tested with:

```bash
python -m compileall timelapse_maker
pytest
desktop-file-validate data/io.github.reelmesh.PyTimelapseMaker.desktop
appstreamcli validate --no-net data/metainfo/io.github.reelmesh.PyTimelapseMaker.metainfo.xml
flatpak-builder --disable-rofiles-fuse --force-clean build-dir io.github.reelmesh.PyTimelapseMaker.yml
flatpak install --user -y TimelapseMaker-0.5.0.flatpak
flatpak run --command=python3 io.github.reelmesh.PyTimelapseMaker -c 'import timelapse_maker; print(timelapse_maker.APP_NAME, timelapse_maker.VERSION)'
```

## Known Limits

- The retired PyQt files were removed from the current source after source acceptance; legacy JSON preset import remains.
- The tracked Flatpak predates the latest source fixes.
- FFmpeg availability and the advertised encoders should still be checked on each target release environment.
- Hardware encoder support is best-effort because it depends on FFmpeg build options, drivers, and sandbox permissions.
