# Third-party notices

## Source repository

- **EASTL sort algorithm** - `seedscout/mapgen/eastl_sort.py` is an independent re-implementation of the
  introsort used by EA's EASTL (Copyright (C) Electronic Arts Inc., BSD-3-Clause), so that map generation orders
  elements exactly like the game. No EASTL source code is included.
- **Unicode Han Database (Unihan)** - `seedscout/mapgen/app/static/pinyin.js` is a table of pinyin readings derived
  from the Unihan data files by `tools/make_pinyin_table.py`. Copyright (c) 1991-2026 Unicode, Inc., Unicode
  License V3; full text at the end of this file.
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

## Unicode License V3

```text
UNICODE LICENSE V3

COPYRIGHT AND PERMISSION NOTICE

Copyright © 1991-2026 Unicode, Inc.

NOTICE TO USER: Carefully read the following legal agreement. BY
DOWNLOADING, INSTALLING, COPYING OR OTHERWISE USING DATA FILES, AND/OR
SOFTWARE, YOU UNEQUIVOCALLY ACCEPT, AND AGREE TO BE BOUND BY, ALL OF THE
TERMS AND CONDITIONS OF THIS AGREEMENT. IF YOU DO NOT AGREE, DO NOT
DOWNLOAD, INSTALL, COPY, DISTRIBUTE OR USE THE DATA FILES OR SOFTWARE.

Permission is hereby granted, free of charge, to any person obtaining a
copy of data files and any associated documentation (the "Data Files") or
software and any associated documentation (the "Software") to deal in the
Data Files or Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, and/or sell
copies of the Data Files or Software, and to permit persons to whom the
Data Files or Software are furnished to do so, provided that either (a)
this copyright and permission notice appear with all copies of the Data
Files or Software, or (b) this copyright and permission notice appear in
associated Documentation.

THE DATA FILES AND SOFTWARE ARE PROVIDED "AS IS", WITHOUT WARRANTY OF ANY
KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT OF
THIRD PARTY RIGHTS.

IN NO EVENT SHALL THE COPYRIGHT HOLDER OR HOLDERS INCLUDED IN THIS NOTICE
BE LIABLE FOR ANY CLAIM, OR ANY SPECIAL INDIRECT OR CONSEQUENTIAL DAMAGES,
OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS,
WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION,
ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THE DATA
FILES OR SOFTWARE.

Except as contained in this notice, the name of a copyright holder shall
not be used in advertising or otherwise to promote the sale, use or other
dealings in these Data Files or Software without prior written
authorization of the copyright holder.
```
