# Lensfun distortion calibration subset

This data is derived from the Lensfun community camera/lens database,
https://github.com/lensfun/lensfun/tree/master/data/db, copyright its
contributors, under **Creative Commons Attribution-ShareAlike 3.0 Unported**.
The complete license is in `LICENSE.txt`; this derivative data has the same
license. It is separate from the application's source-code license.

`provenance.json` records the local Darktable Flatpak snapshot and SHA-256 of
all 56 original XML files. `distortion.json` preserves camera identities,
mounts and crop factors and only rectilinear poly3/poly5/ptlens distortion
calibrations. It excludes TCA/vignetting, translated display aliases,
nonrectilinear lenses and explicitly centered lenses. Missing aspect ratio
uses Lensfun's 3:2 default. No coefficients are inferred or interpolated.

The application offers exact metadata/focal/crop/aspect matches for explicit
selection, and embeds the chosen calibration and original XML hash in the
project. This is a source attribution and reproducibility record, not a
cryptographic signature of user-supplied projects. Original photos are not
changed. The application has no runtime dependency on Darktable or Lensfun.

License text source: SPDX license-list-data, CC-BY-SA-3.0.txt (full legal code).
