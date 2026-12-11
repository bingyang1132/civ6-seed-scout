"""ASCII and PNG renderings of a World (north = high y at the top; odd rows shifted right)."""
import struct
import zlib

CH = {"TERRAIN_OCEAN": "~", "TERRAIN_COAST": "-", "TERRAIN_GRASS": "g", "TERRAIN_PLAINS": "p",
      "TERRAIN_DESERT": "d", "TERRAIN_TUNDRA": "t", "TERRAIN_SNOW": "s"}
COL = {"TERRAIN_OCEAN": (20, 40, 110), "TERRAIN_COAST": (60, 110, 190), "TERRAIN_GRASS": (70, 150, 50),
       "TERRAIN_PLAINS": (170, 170, 70), "TERRAIN_DESERT": (225, 205, 130), "TERRAIN_TUNDRA": (140, 125, 105),
       "TERRAIN_SNOW": (235, 235, 240)}


def _cell(name):
    if name is None:
        return "?", (255, 0, 255)
    base = name.replace("_HILLS", "").replace("_MOUNTAIN", "")
    c = CH.get(base, "?")
    col = COL.get(base, (255, 0, 255))
    if name.endswith("_HILLS"):
        c = c.upper()
        col = tuple(int(v * 0.75) for v in col)
    elif name.endswith("_MOUNTAIN"):
        c = "^"
        col = (90, 80, 80) if base != "TERRAIN_SNOW" else (200, 200, 210)
    return c, col


def ascii_map(w, gi, markers=None):
    """markers: optional {plot index: single character} drawn over the terrain layer (start plots, goodies)."""
    markers = markers or {}
    out = ["legend: ~ ocean, - coast, g/p/d/t/s flat grass/plains/desert/tundra/snow, upper case = hills, "
           "^ mountain, V = volcano feature, ? = unset; north at top, odd rows indented"
           + ("; markers: M major start, m minor start, * goody hut" if markers else "")]
    vol = gi.index_of("Features", "FEATURE_VOLCANO") if gi.has_table("Features") else None
    for y in range(w.H - 1, -1, -1):
        row = [" " if y % 2 else ""]
        for x in range(w.W):
            i = y * w.W + x
            c, _ = _cell(gi.name_of("Terrains", int(w.terrain[i])))
            if vol is not None and int(w.feature[i]) == vol:
                c = "V"
            c = markers.get(i, c)
            row.append(c + " ")
        out.append("".join(row))
    out.append("")
    out.append("continents (letter per continent type index, . = none):")
    for y in range(w.H - 1, -1, -1):
        row = [" " if y % 2 else ""]
        for x in range(w.W):
            c = int(w.continent[y * w.W + x])
            row.append(("." if c < 0 else chr(ord("A") + c % 26) if c < 26 else chr(ord("a") + (c - 26) % 26)) + " ")
        out.append("".join(row))
    return "\n".join(out) + "\n"


def png(w, gi, path, scale=8, markers=None):
    """markers: optional {plot index: (r, g, b)} drawn as a filled inner square."""
    markers = markers or {}
    W, H = w.W * scale + scale // 2, w.H * scale
    rows = []
    for py in range(H):
        y = w.H - 1 - py // scale
        off = scale // 2 if y % 2 else 0
        line = bytearray(b"\x00")
        for px in range(W):
            x = (px - off) // scale
            if 0 <= x < w.W:
                _, col = _cell(gi.name_of("Terrains", int(w.terrain[y * w.W + x])))
                mk = markers.get(y * w.W + x)
                if mk is not None:
                    ix, iy = (px - off) % scale, py % scale
                    if scale // 4 <= ix < scale - scale // 4 and scale // 4 <= iy < scale - scale // 4:
                        col = mk
            else:
                col = (0, 0, 0)
            line += bytes(col)
        rows.append(bytes(line))
    raw = b"".join(rows)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(data)
