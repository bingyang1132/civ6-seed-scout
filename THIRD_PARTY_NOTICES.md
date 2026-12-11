# Third-party notices

## Source repository

- **EASTL sort algorithm** - `seedscout/mapgen/eastl_sort.py` is an independent re-implementation of the
  introsort used by EA's EASTL (Copyright (C) Electronic Arts Inc., BSD-3-Clause), so that map generation orders
  elements exactly like the game. No EASTL source code is included.
- **Civilization VI** - this repository contains no files from Sid Meier's Civilization VI. At run time Seed Scout
  loads the DLLs, scripts and databases of the copy installed on the user's computer.
  Civilization VI (c) Take-Two Interactive Software, Inc.; developed by Firaxis Games. This project is not
  affiliated with or endorsed by them.

## Release ZIP

The release ZIP built by `tools/build_seedscout.py` additionally bundles a private Python runtime; its notices
are in `tools/dist_files/THIRD_PARTY_NOTICES.txt` (shipped as `THIRD_PARTY_NOTICES.txt` together with the full
licence texts in `licenses/`):

- Python (PSF License Agreement, plus the licences of the components bundled with CPython)
- NumPy (BSD-3-Clause; the Windows wheel bundles OpenBLAS, LAPACK, the GCC runtime library with the GCC runtime
  library exception, and the Microsoft C++ runtime)
- Pillow (MIT-CMU / HPND; the Windows wheel bundles libjpeg-turbo, libpng, zlib, libtiff, libwebp, FreeType,
  lcms2, OpenJPEG, HarfBuzz and others under their own licences)
- Microsoft Visual C++ runtime DLLs (redistributable under the Visual Studio licence terms)
