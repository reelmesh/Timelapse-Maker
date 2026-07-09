# Packaging

## Flatpak ID

`io.github.reelmesh.PyTimelapseMaker`

## Local Build

```bash
flatpak-builder --force-clean build-dir io.github.reelmesh.PyTimelapseMaker.yml
flatpak-builder --user --install --force-clean build-dir io.github.reelmesh.PyTimelapseMaker.yml
flatpak run io.github.reelmesh.PyTimelapseMaker
```

## Bundle

```bash
flatpak build-bundle ~/.local/share/flatpak/repo TimelapseMaker-0.5.0.flatpak io.github.reelmesh.PyTimelapseMaker
```

## FFmpeg Strategy

The manifest targets the current stable GNOME Platform line for this release cycle and expects FFmpeg to be available in the runtime or added as a dedicated Flatpak module before publishing the final bundle.

## Release Checklist

- `python -m compileall timelapse_maker`
- `pytest`
- `flatpak-builder --force-clean build-dir io.github.reelmesh.PyTimelapseMaker.yml`
- `flatpak run io.github.reelmesh.PyTimelapseMaker`
- `flatpak build-bundle ... TimelapseMaker-0.5.0.flatpak`
- Upload the bundle, source archive, and release notes to GitHub.
