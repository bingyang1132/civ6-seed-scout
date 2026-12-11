"""Small map-generation helper functions of the game, re-implemented for the offline map.
"""
import setters


def shuffle_indices(n, rng):
    """out[i] = i; for i in 0..n-1: j = i + rng.get((u16)(n - i), NULL)
    swap(out[i], out[j]) if j != i.  (The last draw has max 1 and still advances the seed.)"""
    out = list(range(n))
    for i in range(n):
        j = i + rng.get((n - i) & 0xFFFF, None)
        if j != i:
            out[i], out[j] = out[j], out[i]
    return out


def corner_is_water(world, p):
    """plot p is water, or its E neighbour (dir 1) is water, or its SE neighbour (dir 2) is
    water (missing neighbours are skipped).  Water test."""
    if setters.is_water(world, p):
        return True
    for d in (1, 2):
        q = world.adjacent(p, d)
        if q >= 0 and setters.is_water(world, q):
            return True
    return False


def get_inland_corner(world, i, rng):
    """TerrainBuilder.GetInlandCorner(plot).
    order = shuffle_indices(4, mapRNG) (always 4 draws: max 4,3,2,1, label NULL);
    candidates: 0 = the plot itself, 1 = NE neighbour (dir 0)
    2 = NW neighbour (dir 5), 3 = W neighbour (dir 4) (plotDirection inline)
    returns the first existing candidate (in shuffled order) whose SE corner is not water
    (corner_is_water false), else nil."""
    order = shuffle_indices(4, rng)
    cand = {0: i, 1: world.adjacent(i, 0), 2: world.adjacent(i, 5), 3: world.adjacent(i, 4)}
    for k in order:
        p = cand[k]
        if p is not None and p >= 0 and not corner_is_water(world, p):
            return p
    return None
