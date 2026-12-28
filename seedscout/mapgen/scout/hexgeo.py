"""Hex geometry for the Civ VI grid, same conventions as mapgen/world.py:

  * plot index i = y*W + x; y grows NORTH; odd rows shifted half a hex EAST ("odd-r"); pointy-top hexes.
  * directions 0 NE, 1 E, 2 SE, 3 SW, 4 W, 5 NW; neighbour:
        q = x - floor(y/2) + DX[d];  ny = y + DY[d];  nx = q + floor(ny/2)
  * axial coordinates (q, r) = (x - floor(y/2), y); hex distance = (|dq| + |dr| + |dq + dr|) / 2.
  * wrap in X (MAP_WRAP_ON): a shift of W columns is a shift of W in q (r unchanged), so the wrapped
    distance is min over k in {-1, 0, 1} of dist(dq + k*W, dr). No wrap in Y.
  * river / cliff flags name the plot's position relative to the river: Plot:IsWOfRiver = this plot is WEST of the
    river, so the river is on its EAST edge (setters.py, crossing-mask):
        w -> E edge, nw -> SE edge, ne -> SW edge.
    The W, NW and NE edges of a plot are the E, SE and SW edges of its W, NW and NE neighbours. Checked against
    Plot:GetRiverCrossingCount of the in-game captures (tests/test_scout.py). Until 0.4.4 this table was inverted
    (w -> W edge ...): rivers and cliffs were attributed to the wrong plots and drawn in pieces.
"""

# version of the analysis + report output; cached reports of another version are rendered again (app/engine.py)
RENDERER = 3      # 3: game seed before map seed, as in the game; 2: rivers and cliffs on the right edges, rivers drawn as rivers

DX = (0, 1, 1, 0, -1, -1)
DY = (1, 0, -1, -1, 0, 1)
DIR_NAMES = ("NE", "E", "SE", "SW", "W", "NW")
DIR_ZH = {"NE": "东北", "E": "东", "SE": "东南", "SW": "西南", "W": "西", "NW": "西北"}
NE, E, SE, SW, W_, NW = range(6)
OPPOSITE = (3, 4, 5, 0, 1, 2)
# edge of plot i in direction d -> (which neighbour owns it: None = i itself, else direction), attribute suffix
EDGE_OWNER = {E: (None, "w"), SE: (None, "nw"), SW: (None, "ne"), W_: (W_, "w"), NW: (NW, "nw"), NE: (NE, "ne")}


class Grid:
    def __init__(self, W, H, wrap_x=True, wrap_y=False):
        self.W, self.H = int(W), int(H)
        self.wrap_x, self.wrap_y = bool(wrap_x), bool(wrap_y)
        self.n = self.W * self.H
        self.adj = [[self._adjacent_xy(i % self.W, i // self.W, d) for d in range(6)] for i in range(self.n)]

    def index(self, x, y):
        if self.wrap_x:
            x %= self.W
        if self.wrap_y:
            y %= self.H
        if 0 <= x < self.W and 0 <= y < self.H:
            return y * self.W + x
        return -1

    def xy(self, i):
        return i % self.W, i // self.W

    def _adjacent_xy(self, x, y, d):
        q = x - (y >> 1) + DX[d]
        ny = y + DY[d]
        return self.index(q + (ny >> 1), ny)

    @staticmethod
    def axial(x, y):
        return x - (y >> 1), y

    def delta(self, a, b):
        """Axial (dq, dr) from plot a to plot b, using the shortest wrap image of b."""
        xa, ya = self.xy(a)
        xb, yb = self.xy(b)
        qa, ra = self.axial(xa, ya)
        qb, rb = self.axial(xb, yb)
        dq, dr = qb - qa, rb - ra
        if self.wrap_x:
            best = None
            for k in (-1, 0, 1):
                c = (_hd(dq + k * self.W, dr), dq + k * self.W)
                if best is None or c[0] < best[0]:
                    best = c
            dq = best[1]
        return dq, dr

    def distance(self, a, b):
        dq, dr = self.delta(a, b)
        return _hd(dq, dr)

    def offset(self, i, dq, dr):
        """Plot at axial offset (dq, dr) from plot i, or -1."""
        x, y = self.xy(i)
        q, r = self.axial(x, y)
        ny = r + dr
        return self.index(q + dq + (ny >> 1), ny)

    def ring(self, i, radius):
        """Plots at exactly `radius` from i (each once even if the map wraps onto itself), in a fixed order:
        start at offset radius*NE-direction... walking clockwise. radius 0 -> [i]."""
        if radius == 0:
            return [i]
        out, seen = [], set()
        # axial direction vectors in DIR order
        dirs = [(DX[d], DY[d]) for d in range(6)]
        # start corner: radius steps in direction W (4), then walk NE, E, SE, SW, W, NW sides
        q, r = dirs[W_][0] * radius, dirs[W_][1] * radius
        for side in (NE, E, SE, SW, W_, NW):
            for _ in range(radius):
                p = self.offset(i, q, r)
                if p != -1 and p not in seen and self.distance(i, p) == radius:
                    seen.add(p)
                    out.append(p)
                q += dirs[side][0]
                r += dirs[side][1]
        return out

    def within(self, i, radius):
        """[(plot, dist, dq, dr)] for every plot within radius (by true wrapped distance), dist ascending."""
        best = {}
        for dr in range(-radius, radius + 1):
            for dq in range(max(-radius, -dr - radius), min(radius, -dr + radius) + 1):
                p = self.offset(i, dq, dr)
                if p == -1:
                    continue
                d = _hd(dq, dr)
                if p not in best or d < best[p][1]:
                    best[p] = (p, d, dq, dr)
        return sorted(best.values(), key=lambda t: (t[1], t[3], t[2]))

    def edge_owner(self, i, d):
        """(plot, attr) holding the flag of the edge of plot i in direction d; plot -1 if off-map."""
        who, attr = EDGE_OWNER[d]
        return (i if who is None else self.adj[i][who]), attr


def _hd(dq, dr):
    return (abs(dq) + abs(dr) + abs(dq + dr)) // 2
