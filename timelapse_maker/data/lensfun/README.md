# Lensfun calibration subset

This data is derived from the Lensfun community camera/lens database,
https://github.com/lensfun/lensfun/tree/master/data/db, copyright its
contributors, under **Creative Commons Attribution-ShareAlike 3.0 Unported**.
The complete license is in `LICENSE.txt`; this derivative data has the same
license. It is separate from the application's source-code license.

`provenance.json` records the local Darktable Flatpak snapshot and SHA-256 of
all 56 original XML files. `distortion.json` (name kept for compatibility)
preserves camera identities, mounts, mount compatibility and crop factors, and
for rectilinear, uncentered lenses: poly3/poly5/ptlens distortion
(`calibrations`), TCA (`tca`: poly3 coefficients in Lensfun Terms order
`[vr, vb, cr, cb, br, bb]`, linear `[kr, kb]`), pa vignetting (`vignetting`
rows `[focal, aperture, distance, k1, k2, k3]`) and Lensfun's derived
`focal_range` used by vignetting interpolation. Translated aliases,
nonrectilinear and explicitly centered lenses are excluded. Missing aspect
ratio uses Lensfun's 3:2 default. Stored values are the original calibrations;
the application interpolates between them as Lensfun 0.3.4 does.

The application matches metadata camera/lens names, Lensfun crop/mount rules
and interpolates at the photo's focal length and aperture, embedding the
resolved coefficients and original XML hash in the project. This is a source
attribution and reproducibility record, not a cryptographic signature of
user-supplied projects. Original photos are not changed. The application has
no runtime dependency on Darktable or Lensfun.

License text source: SPDX license-list-data, CC-BY-SA-3.0.txt (full legal code).
