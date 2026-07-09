# Timelapse Maker

Timelapse Maker is a Python GTK 4/libadwaita desktop app for turning numbered image sequences into videos with FFmpeg.

Version: `0.5.0`  
Flatpak ID: `io.github.reelmesh.PyTimelapseMaker`

## Features

- Scan a folder and its direct child folders for numeric image sequences.
- Split gaps into separate sequences.
- Select the sequences to render.
- Render through FFmpeg with H.264, H.265, VP9, ProRes, or DNxHR presets.
- Control input/output FPS, CRF, scaling, and output naming.
- Show progress, logs, cancellation, and basic system monitoring.
- Save JSON presets in the user config directory and import old repo-local presets.

## Run From Source

```bash
python -m timelapse_maker.app
```

Dependencies are GTK 4, libadwaita, PyGObject, FFmpeg, and optionally `psutil` for CPU/memory monitoring.

## Test

```bash
python -m compileall timelapse_maker
pytest
```

## Package

See `docs/PACKAGING.md` for Flatpak build and release commands.

The old PyQt files are kept temporarily as migration reference during the v0.5.0 port.

