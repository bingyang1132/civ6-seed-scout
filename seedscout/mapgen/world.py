"""Offline plot grid model ("World") used by all mapgen modules.

Conventions (section "Hex grid"):
  * plot index i = y*W + x, 0 <= x < W, 0 <= y < H (Map.GetPlotByIndex / GetPlotIndex).
  * y grows "north"; ODD rows are shifted half a hex to the EAST ("odd-r").
  * directions = MapEnums DirectionTypes: 0 NE, 1 E, 2 SE, 3 SW, 4 W, 5 NW.
  * neighbour computation is the DLL's own:
        ax = x - floor(y/2) + DX[d];  ny = y + DY[d];  nx = ax + floor(ny/2)
        DX = (0, 1, 1, 0, -1, -1)   DY = (1, 0, -1, -1, 0, 1)
    then the map's getPlot(nx, ny), which wraps x when wrap_x (and y when wrap_y) and otherwise
    returns NULL (-1 here) outside the grid.
"""
import numpy as np

DX = (0, 1, 1, 0, -1, -1)
DY = (1, 0, -1, -1, 0, 1)
NUM_DIRECTIONS = 6
DIR_NE, DIR_E, DIR_SE, DIR_SW, DIR_W, DIR_NW = range(6)

NO_TERRAIN = -1
NO_FEATURE = -1
NO_RESOURCE = -1
NO_AREA = -1
NO_CONTINENT = -1


class World:
    def __init__(self, W, H, wrap_x=True, wrap_y=False, gameinfo=None):
        self.W, self.H = int(W), int(H)
        self.wrap_x, self.wrap_y = bool(wrap_x), bool(wrap_y)
        self.n = self.W * self.H
        self.gameinfo = gameinfo
        n = self.n
        self.terrain = np.full(n, NO_TERRAIN, np.int32)
        self.feature = np.full(n, NO_FEATURE, np.int32)
        self.resource = np.full(n, NO_RESOURCE, np.int32)
        self.resource_count = np.zeros(n, np.int32)
        self.improvement = np.full(n, -1, np.int32)
        self.area = np.full(n, NO_AREA, np.int32)
        self.continent = np.full(n, NO_CONTINENT, np.int32)
        # edge flags "this plot is W / NW / NE of the river (cliff)", i.e. the river is on its E / SE / SW edge,
        # matching TerrainBuilder.SetWOfRiver/SetNWOfRiver/SetNEOfRiver and the cliff setters
        self.river_w = np.zeros(n, bool)
        self.river_nw = np.zeros(n, bool)
        self.river_ne = np.zeros(n, bool)
        self.river_w_flow = np.full(n, -1, np.int32)
        self.river_nw_flow = np.full(n, -1, np.int32)
        self.river_ne_flow = np.full(n, -1, np.int32)
        self.cliff_w = np.zeros(n, bool)
        self.cliff_nw = np.zeros(n, bool)
        self.cliff_ne = np.zeros(n, bool)
        self.coastal_lowland = np.full(n, -1, np.int32)
        self.areas = {}          # area id -> Area (filled by areas.recalculate)
        self.area_order = []     # ids in the engine's container order
        self.start_plots = {}
        # neighbour table [n][6] -> index or -1
        self.adj = np.full((n, 6), -1, np.int32)
        for i in range(n):
            x, y = i % self.W, i // self.W
            for d in range(6):
                self.adj[i, d] = self._adjacent_xy(x, y, d)
        self._adj_list = self.adj.tolist()
        self._terrain_flags = None

    # ------------------------------------------------------------------ geometry
    def plot_index(self, x, y):
        """getPlot(x, y) with the map's wrap rules -> index or -1."""
        x, y = int(x), int(y)
        if self.wrap_x:
            x %= self.W
        if self.wrap_y:
            y %= self.H
        if 0 <= x < self.W and 0 <= y < self.H:
            return y * self.W + x
        return -1

    def _adjacent_xy(self, x, y, d):
        ax = x - (y >> 1) + DX[d]          # python >> is floor division, same as the DLL's sar/cdq path
        ny = y + DY[d]
        nx = ax + (ny >> 1)
        return self.plot_index(nx, ny)

    def adjacent(self, i, d):
        return self._adj_list[i][d]

    def xy(self, i):
        return i % self.W, i // self.W

    # ------------------------------------------------------------------ terrain predicates
    def _flags(self):
        if self._terrain_flags is None:
            gi = self.gameinfo
            rows = gi.rows("Terrains")
            self._terrain_flags = {
                "water": np.array([bool(r["Water"]) for r in rows]),
                "mountain": np.array([bool(r["Mountain"]) for r in rows]),
                "hills": np.array([bool(r["Hills"]) for r in rows]),
                "impassable": np.array([bool(r["Impassable"]) for r in rows]),
                "shallow": np.array([bool(r["ShallowWater"]) for r in rows]),
            }
        return self._terrain_flags

    def terrain_flag(self, i, name):
        t = int(self.terrain[i])
        if t < 0:
            return False
        return bool(self._flags()[name][t])

    def is_water(self, i):
        return self.terrain_flag(i, "water")

    def is_mountain(self, i):
        return self.terrain_flag(i, "mountain")

    def is_hills(self, i):
        return self.terrain_flag(i, "hills")

    def water_mask(self):
        f = self._flags()["water"]
        t = self.terrain
        return np.where(t >= 0, f[np.clip(t, 0, None)], False)

    # ------------------------------------------------------------------ export
    def snapshot(self):
        return {k: getattr(self, k).copy() for k in (
            "terrain", "feature", "resource", "resource_count", "improvement", "area", "continent",
            "river_w", "river_nw", "river_ne", "river_w_flow", "river_nw_flow", "river_ne_flow",
            "cliff_w", "cliff_nw", "cliff_ne", "coastal_lowland")}
