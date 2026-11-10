# Timelapse Maker 0.5.1 Release Notes

Timelapse Maker 0.5.1 is a reliability release for the GTK 4/libadwaita application.

## Highlights

- Unique output names prevent selected sequences from overwriting each other.
- Constant and curved retiming preserve the requested duration and output frame count.
- Cancellation escalates safely when FFmpeg does not stop, including when the window closes.
- Project and preset saves use atomic replacement and reject data they cannot reload.
- Preview builds roll back cleanly after failures and prune old cache entries.
- Presets restore every render setting and migrate portable settings from the retired PyQt format.
- The retired PyQt source was removed after current-source acceptance.

## Verification

The release passed:

- 97 source tests, including real FFmpeg retime checks
- Python compile, Meson, desktop-file, and AppStream validation
- installed-package version and `/app` import-path checks
- two-frame H.264, H.265, VP9, ProRes, and DNxHR renders inside the Flatpak
- in-sandbox cancellation and a visible GTK launch smoke test

The checked-in `TimelapseMaker-0.5.1.flatpak` has this SHA-256 checksum:

```text
e877d6d929236c42a5c1254e6a718d8cc29d17048f123d1c8c702794ac0b9c60
```

## Known Limit

The 5 GiB preview-cache target preserves the active preview, so one exceptionally large preview can exceed the target until a video-proxy format replaces frame sequences.
