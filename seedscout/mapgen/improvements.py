"""ImprovementBuilder functions as used by map generation (AddGoodies / CanPlaceGoodyAt).

CanHaveImprovement(plot, improvement, team): only the branches reachable for a Goody improvement with team -1 on
  a map-generation plot are implemented; any other improvement raises (UNIMPLEMENTED) instead of guessing.
  Reduction [read unless marked]:
    - plot is a city / national park / flooded coastal lowland -> False: none at map generation [I]
    - goody huts are valid next to each other (the neighbour scan is skipped)
    - impassable flag or mountain terrain -> False (Improvements_XP2.AllowImpassableMovement would allow it; no
      goody row has it)
    - natural wonder feature -> False; district -> none at mapgen [I]; RequiresRiver (0 for goodies)
    - an existing improvement -> False; MinimumAppeal NULL -> skipped; Coast 0
    - Domain LAND and water plot -> False
    - a resource on the plot -> False (no Improvement_ValidResources rows for goodies)
    - a feature: an Improvement_ValidFeatures row (feature, imp) with no PrereqTech / PrereqCivic -> True,
      else False
    - no feature: an Improvement_ValidTerrains row (terrain, imp) with no prereqs and no adjacency
      requirements -> True, else False
SetImprovementType(plot, improvement): stores the improvement (area improvement counts, owner, signals, monopolies
  recalculation are not modelled: no effect on later map generation state read by any script) [read].
"""
import areas


class Unimplemented(RuntimeError):
    pass


class ImprovementBuilder:
    def __init__(self, world, gi):
        self.w, self.gi = world, gi
        self.rows = gi.rows("Improvements")
        tidx = {r["TerrainType"]: r["Index"] for r in gi.rows("Terrains")}
        fidx = {r["FeatureType"]: r["Index"] for r in gi.rows("Features")}
        iidx = {r["ImprovementType"]: r["Index"] for r in self.rows}
        self.valid_t = set()
        for r in gi.rows("Improvement_ValidTerrains"):
            if r.get("PrereqTech") is None and r.get("PrereqCivic") is None:
                self.valid_t.add((iidx[r["ImprovementType"]], tidx[r["TerrainType"]]))
        self.valid_f = set()
        for r in gi.rows("Improvement_ValidFeatures"):
            if r.get("PrereqTech") is None and r.get("PrereqCivic") is None:
                self.valid_f.add((iidx[r["ImprovementType"]], fidx[r["FeatureType"]]))
        self.allow_imp = set()
        if gi.has_table("Improvements_XP2"):
            for r in gi.rows("Improvements_XP2"):
                if r.get("AllowImpassableMovement"):
                    self.allow_imp.add(iidx[r["ImprovementType"]])
        self.has_valid_res = set()
        for r in gi.rows("Improvement_ValidResources"):
            self.has_valid_res.add(iidx[r["ImprovementType"]])
        self.f_nw = [bool(r.get("NaturalWonder")) for r in gi.rows("Features")]
        self.calls = {"CanHaveImprovement": 0, "SetImprovementType": 0}

    def can_have(self, i, imp, team):
        self.calls["CanHaveImprovement"] += 1
        if not 0 <= imp < len(self.rows):
            raise Unimplemented(f"ImprovementBuilder.CanHaveImprovement: improvement index {imp} out of table")
        row = self.rows[imp]
        if not row.get("Goody") or team != -1 or not row.get("SameAdjacentValid") or row.get("Coast") \
                or row.get("RequiresRiver") or row.get("MinimumAppeal") is not None or imp in self.has_valid_res \
                or imp in self.allow_imp:
            raise Unimplemented(f"ImprovementBuilder.CanHaveImprovement for {row.get('ImprovementType')} team {team}: "
                                "only the Goody/team -1 reduction is ported")
        w = self.w
        if areas.plot_is_impassable(w, i) or areas.plot_is_mountain_idx(w, i):
            return False
        f = int(w.feature[i])
        if f != -1 and self.f_nw[f]:
            return False
        if int(w.improvement[i]) != -1:
            return False
        if row.get("Domain", "DOMAIN_LAND") == "DOMAIN_LAND" and areas.plot_is_water(w, i):
            return False
        if int(w.resource[i]) != -1:
            return False
        if f != -1:
            return (imp, f) in self.valid_f
        return (imp, int(w.terrain[i])) in self.valid_t

    def set_type(self, i, imp):
        self.calls["SetImprovementType"] += 1
        self.w.improvement[i] = imp
