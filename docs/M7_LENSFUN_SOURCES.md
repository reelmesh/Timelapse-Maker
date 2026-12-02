# Reproducing the Lensfun subset

M7 now includes the 56 original Lensfun XML files used for the shipped calibration
subset under `packaging/lensfun-source/xml/` (5,147,208 bytes). Each original matches
the SHA256 recorded during the M4 extraction from the pinned Darktable Flatpak
snapshot. No source XML or application calibration data was changed.

`packaging/lensfun-source/` also carries the existing provenance, original-data
attribution and full CC-BY-SA-3.0 license. The application derivative retains its
existing attribution/license under `timelapse_maker/data/lensfun/`. The originals
are source materials, not an added runtime dependency or installed payload.

Regenerate to a new file or verify the shipped bytes using Python's standard
library only:

```sh
python packaging/extract-lensfun.py --output /tmp/lensfun-distortion.json
python packaging/extract-lensfun.py --check timelapse_maker/data/lensfun/distortion.json
```

The output command refuses existing files. The recipe verifies every selected
XML hash before writing output; changed inputs, symlinks or unsafe filenames
fail. It uses filename order and original XML order, preserves untranslated
identity text including whitespace, and retains rectilinear poly3/poly5/ptlens
calibrations with all required coefficients present. Explicit centers,
nonrectilinear lenses, translated aliases, TCA/vignetting and incomplete
coefficient sets are omitted. Missing aspect ratio uses 3:2. No coefficients are
inferred or interpolated. UTF-8 compact JSON and its trailing newline are fixed.

The result is byte-identical to the shipped `distortion.json`: **1,051 cameras,
1,492 lens groups**, SHA256
`257924e1b98c30fe39180a0f9d4a46b19bbed70d963cc41621d78f134773d493`.
Six focused checks cover full reproduction, selection/identity boundaries,
modified and unsafe input rejection, overwrite refusal and read-only checking.

This closes the original-XML/extraction-recipe gap for this exact subset. It does
not add calibration coverage or qualify new camera/lens combinations. Dependency
source/build materials, runtime/extension provenance and broader release gates
remain separate work; installed foundation and development builds are unchanged.
