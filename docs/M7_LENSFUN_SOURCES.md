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
identity text including whitespace, and retains, for rectilinear lenses without
an explicit center: poly3/poly5/ptlens distortion with all required
coefficients; poly3/linear TCA (poly3 stored in Lensfun Terms order
`vr, vb, cr, cb, br, bb`, missing attributes take Lensfun's defaults v=1,
c=b=0); pa vignetting rows `[focal, aperture, distance, k1, k2, k3]` with
focal/aperture/distance present; the lens `focal_range` Lensfun's
GuessParameters derives (explicit range, name pattern, widened by every
calibration focal); and mount compatibility lists. Missing aspect ratio uses
3:2. No coefficients are inferred or interpolated at extraction time.

The result is byte-identical to the shipped `distortion.json`: **1,051 cameras,
1,533 lens groups**, 2,504,853 bytes (was 892,156 bytes distortion-only), SHA256
`d4cc71cd022384ecd05d81b8817e69a69bce4ec6965dd2cc0354b74d0f756c5a`.
`tests/test_lens_lensfun_parity.py` checks the derived focal ranges and the
application's interpolation against the read-only Lensfun 0.3.4 library for
the whole catalog.

This closes the original-XML/extraction-recipe gap for this exact subset. It does
not add calibration coverage or qualify new camera/lens combinations. Dependency
source/build materials, runtime/extension provenance and broader release gates
remain separate work; installed foundation and development builds are unchanged.
