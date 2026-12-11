/* _mgfast: C fast paths for mapgen.
 *
 * 1. arena_alloc: the FixedArena bump allocator of luahost/hks.py, in C (same VirtualAlloc'd fixed base, same
 *    16-byte rounding, same "shrink in place keeps the recorded size" rule, same copy length on growth), so
 *    every address the Havok VM sees is identical to the Python allocator's.
 * 2. Lua -> Python trampolines: 1000 distinct lua_CFunctions (no upvalues, so the C closure object the VM
 *    allocates has exactly the size of the ctypes version) that do the same Lua API calls, in the same order,
 *    as session.install_fast_trampoline, and call the Python native directly (no ctypes marshalling).
 *    Anything not handled here (tables, other types, >19 results, non-table results, errors) goes through
 *    the same Python to_py / push callables as before.
 * 3. FastNative: C versions of pure plot queries (getters, IsLake, IsCoastalLand, GetYield, CanHaveResource)
 *    reading the World's numpy arrays directly. Each one has the Python implementation as fallback and
 *    returns "fallback" for anything outside the plain case (argument types/counts, out-of-range values that
 *    would raise or index negatively in Python, lazily created arrays that do not exist yet), so the result
 *    or exception is always the Python one. Pushes: settop(0), PushBoolean(true), one scalar = what the
 *    trampoline does for a scalar result. fastcall.selftest compares every fast native with its fallback.
 *
 * Build: cext\build.bat (MSVC x64).  The module is optional: fastcall.py falls back to the Python paths.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <windows.h>
#include <string.h>
#include <stdint.h>
#include <math.h>

/* ------------------------------------------------------------------ Havok API (addresses from ctypes) */
typedef struct { void *state; int index; } StackObj;
typedef int (*gettop_t)(void *L);
typedef void (*settop_t)(void *L, int idx);
typedef int (*type_t)(void *L, int idx);
typedef double (*tonumber_t)(void *L, int idx);
typedef unsigned char (*toboolean_t)(void *L, int idx);
typedef const char *(*tolstring_t)(void *L, int idx, size_t *len);
typedef void (*pushnil_t)(void *L);
typedef void (*pushnumber_t)(void *L, double v);
typedef void *(*pushboolean_t)(void *L, StackObj *ret, unsigned char b);
typedef void (*checkstack_t)(void *L, int n, const char *msg);
typedef void *(*pushlstring_t)(void *L, StackObj *ret, const char *s, size_t n);

static gettop_t h_gettop;
static settop_t h_settop;
static type_t h_type;
static tonumber_t h_tonumber;
static toboolean_t h_toboolean;
static tolstring_t h_tolstring;
static pushnil_t h_pushnil;
static pushnumber_t h_pushnumber;
static pushboolean_t h_pushboolean;
static checkstack_t h_checkstack;
static pushlstring_t h_pushlstring;

#define TNIL 0
#define TBOOLEAN 1
#define TNUMBER 3
#define TSTRING 4

/* ------------------------------------------------------------------ arena */
static uintptr_t a_base, a_size, a_top;
static uint32_t *a_sizes;          /* recorded size per 16-byte slot, 0 = not a live block */
static unsigned long long a_calls;
/* Both regions are reserved up front (fixed base as before) but committed in CHUNK steps as the bump pointer
   grows, so N parallel workers do not each charge 1.25 GB against the commit limit. Addresses are unchanged. */
#define CHUNK ((uintptr_t)16 << 20)
static uintptr_t a_committed;      /* arena bytes committed from a_base */
static uintptr_t s_committed;      /* size-table bytes committed */

static int arena_commit(uintptr_t end)      /* make [a_base, end) and its size-table range usable */
{
    if (end > a_base + a_committed) {
        uintptr_t want = ((end - a_base + CHUNK - 1) / CHUNK) * CHUNK;
        if (want > a_size) want = a_size;
        if (!VirtualAlloc((void *)(a_base + a_committed), want - a_committed, MEM_COMMIT, PAGE_READWRITE)) return 0;
        a_committed = want;
    }
    {
        uintptr_t need = ((end - a_base) >> 4) * sizeof(uint32_t) + sizeof(uint32_t);
        if (need > s_committed) {
            uintptr_t want = ((need + CHUNK - 1) / CHUNK) * CHUNK, cap = (a_size >> 4) * sizeof(uint32_t);
            if (want > cap) want = cap;
            if (!VirtualAlloc((char *)a_sizes + s_committed, want - s_committed, MEM_COMMIT, PAGE_READWRITE))
                return 0;
            s_committed = want;
        }
    }
    return 1;
}

/* profiling (set_timing): QueryPerformanceCounter around every dispatch and arena call; off by default */
static int g_timing;
static unsigned long long arena_ticks;
static void *arena_alloc_inner(void *ud, void *ptr, size_t osize, size_t nsize);

static void *arena_alloc(void *ud, void *ptr, size_t osize, size_t nsize)
{
    LARGE_INTEGER t0, t1;
    void *r;
    if (!g_timing) return arena_alloc_inner(ud, ptr, osize, nsize);
    QueryPerformanceCounter(&t0);
    r = arena_alloc_inner(ud, ptr, osize, nsize);
    QueryPerformanceCounter(&t1);
    arena_ticks += (unsigned long long)(t1.QuadPart - t0.QuadPart);
    return r;
}

static void *arena_alloc_inner(void *ud, void *ptr, size_t osize, size_t nsize)
{
    (void)ud;
    a_calls++;
    if (nsize == 0) {
        if (ptr) a_sizes[((uintptr_t)ptr - a_base) >> 4] = 0;
        return NULL;
    }
    if (ptr && nsize <= a_sizes[((uintptr_t)ptr - a_base) >> 4])
        return ptr;
    {
        size_t n = (nsize + 15) & ~(size_t)15;
        uintptr_t q;
        if (a_top + n > a_base + a_size) return NULL;
        if (!arena_commit(a_top + n)) return NULL;
        q = a_top;
        a_top += n;
        if (ptr) {
            size_t k = ((uintptr_t)ptr - a_base) >> 4;
            size_t old = a_sizes[k] ? a_sizes[k] : osize;
            memmove((void *)q, ptr, old < nsize ? old : nsize);
            a_sizes[k] = 0;
        }
        a_sizes[(q - a_base) >> 4] = (uint32_t)nsize;
        return (void *)q;
    }
}

static PyObject *py_arena_create(PyObject *self, PyObject *args)
{
    unsigned long long base, size;
    void *p;
    if (!PyArg_ParseTuple(args, "KK", &base, &size)) return NULL;
    if (a_base) { PyErr_SetString(PyExc_RuntimeError, "arena already created in this process"); return NULL; }
    p = VirtualAlloc((void *)(uintptr_t)base, (SIZE_T)size, MEM_RESERVE, PAGE_READWRITE);
    if (p != (void *)(uintptr_t)base) {
        PyErr_Format(PyExc_OSError, "VirtualAlloc at fixed base failed (err %lu)", GetLastError());
        return NULL;
    }
    a_sizes = (uint32_t *)VirtualAlloc(NULL, (SIZE_T)(size >> 4) * sizeof(uint32_t), MEM_RESERVE, PAGE_READWRITE);
    if (!a_sizes) { PyErr_SetString(PyExc_MemoryError, "arena size table"); return NULL; }
    a_base = (uintptr_t)base;
    a_size = (uintptr_t)size;
    a_top = a_base;
    a_committed = s_committed = 0;
    if (!arena_commit(a_base + CHUNK)) { PyErr_SetString(PyExc_MemoryError, "arena commit"); return NULL; }
    return PyLong_FromVoidPtr((void *)&arena_alloc);
}

static PyObject *py_arena_info(PyObject *self, PyObject *noargs)
{
    return Py_BuildValue("KKKK", (unsigned long long)a_base, (unsigned long long)a_size,
                         (unsigned long long)a_top, a_calls);
}

/* ================================================================== world view (FastNative data) */
enum {
    A_TERRAIN, A_FEATURE, A_RESOURCE, A_RESCOUNT, A_IMPROVEMENT, A_CONTINENT, A_RIVER_W, A_RIVER_NW, A_RIVER_NE,
    A_RIVER_W_FLOW, A_RIVER_NW_FLOW, A_RIVER_NE_FLOW, A_CLIFF_W, A_CLIFF_NW, A_CLIFF_NE, A_START_BIT,
    A_IMPASSABLE, A_RIVER_MASK, A_LANDMASS, A_ADJ, NARR
};
static const char *arr_names[NARR] = {
    "terrain", "feature", "resource", "resource_count", "improvement", "continent", "river_w", "river_nw",
    "river_ne", "river_w_flow", "river_nw_flow", "river_ne_flow", "cliff_w", "cliff_nw", "cliff_ne", "start_bit",
    "impassable", "river_mask", "landmass", "adj"
};
static const int arr_isz[NARR] = {4, 4, 4, 4, 4, 4, 1, 1, 1, 4, 4, 4, 1, 1, 1, 1, 1, 1, 4, 4};

typedef struct { PyObject *key, *obj; Py_buffer view; void *p; } Arr;
static Arr arrs[NARR];
static PyObject *w_dict;          /* world.__dict__ */
static PyObject *k_ensured, *k_area_ctr, *k_landmasses, *k_city_center, *k_wb;
static int w_n, w_W;

/* tables (row-index based, built in fastcall.py from the same data the Python code reads) */
static int nT, nF, nR, nY;
static unsigned char *t_water, *t_hills, *t_imp;     /* [nT] */
static unsigned char *f_imp, *f_nw, *f_nores, *f_dbl; /* [nF] */
static unsigned char *r_noriver, *r_lake, *r_reqriver, *r_adjland; /* [nR] */
static int32_t *r_hash;                                /* [nR] */
static uint32_t *rh_keys;                              /* [nRH] sorted u32 resource hashes (session res_by_hash) */
static int32_t *rh_vals;                               /* [nRH] row index for that hash */
static int nRH;
static unsigned char *vf, *vt;                         /* [nR*nF], [nR*nT] */
static int32_t *ty, *fy, *ry, *fadj;                   /* [nT*nY] (INT32_MIN = no row), [nF*nY], [nR*nY], [nF*nY] */
static int lake_max, ocean_min;
/* CanHaveFeature (features._can_have) per feature row */
#define FF_COAST 1
#define FF_NOCOAST 2
#define FF_NORIVER 4
#define FF_REQRIVER 8
#define FF_LAKE 16
#define FF_NOADJF 32
#define FF_HAS_ADJ_T 64
#define FF_HAS_ADJ_F 128
static int32_t *ff_flags, *ff_mx, *ff_mn, *ff_nwd, *ff_tiles, *ff_shape;   /* [nF]; shape 1 ZHANGYE_DANXIA, 2 RORAIMA */
static unsigned char *fm_adj_t, *fm_not_adj_t, *fm_valid_t;     /* [nF*nT] */
static unsigned char *fm_adj_f;                                 /* [nF*nF] */
static int32_t *nn_off, *nn_list;                               /* Feature_NotNearFeatures: [nF+1] offsets, list */
static int nNN, avoid_rad, chf_ok, w_H, w_wrapx, w_wrapy;
static int yields_ok;

/* landmass cache: identity of world.landmasses + its length */
static PyObject *lm_list;
static Py_ssize_t lm_len;
static unsigned char *lm_water;
static long long *lm_num;

static void *arr(int k)
{
    Arr *a = &arrs[k];
    PyObject *o;
    if (!w_dict) return NULL;
    o = PyDict_GetItemWithError(w_dict, a->key);
    if (!o) { PyErr_Clear(); return NULL; }
    if (o == a->obj) return a->p;
    if (a->obj) { PyBuffer_Release(&a->view); Py_CLEAR(a->obj); a->p = NULL; }
    if (PyObject_GetBuffer(o, &a->view, PyBUF_C_CONTIGUOUS | PyBUF_FORMAT) < 0) { PyErr_Clear(); return NULL; }
    {
        const char *f = a->view.format ? a->view.format : "B";
        int okfmt;
        Py_ssize_t want = (k == A_ADJ) ? (Py_ssize_t)w_n * 6 : w_n;
        if (*f == '<' || *f == '=' || *f == '@') f++;
        if (arr_isz[k] == 4) okfmt = (f[0] == 'i' || f[0] == 'l') && f[1] == 0;
        else okfmt = (f[0] == '?' || f[0] == 'B') && f[1] == 0;
        if (!okfmt || a->view.itemsize != arr_isz[k] || a->view.len != want * arr_isz[k]) {
            PyBuffer_Release(&a->view);
            return NULL;
        }
    }
    a->obj = Py_NewRef(o);
    a->p = a->view.buf;
    return a->p;
}

static int has_key(PyObject *k)
{
    PyObject *o = PyDict_GetItemWithError(w_dict, k);
    if (!o) { PyErr_Clear(); return 0; }
    return 1;
}

static int ensured(void)       /* setters._ensure has run (world._ensured is True) */
{
    PyObject *o = PyDict_GetItemWithError(w_dict, k_ensured);
    if (!o) { PyErr_Clear(); return 0; }
    return o == Py_True;
}

static int lm_sync(void)       /* areas._ensure_state has run and the landmass cache matches world.landmasses */
{
    PyObject *l;
    Py_ssize_t j, n;
    if (!has_key(k_area_ctr) || !arr(A_LANDMASS)) return 0;
    l = PyDict_GetItemWithError(w_dict, k_landmasses);
    if (!l) { PyErr_Clear(); return 0; }
    if (!PyList_CheckExact(l)) return 0;
    n = PyList_GET_SIZE(l);
    if (l == lm_list && n == lm_len) return 1;
    Py_CLEAR(lm_list);
    lm_len = 0;
    PyMem_Free(lm_water); PyMem_Free(lm_num);
    lm_water = PyMem_Malloc(n + 1);
    lm_num = PyMem_Malloc((n + 1) * sizeof(long long));
    if (!lm_water || !lm_num) { PyErr_Clear(); return 0; }
    for (j = 0; j < n; j++) {
        PyObject *it = PyList_GET_ITEM(l, j), *wv, *nv;
        long long v;
        wv = PyObject_GetAttrString(it, "water");
        nv = PyObject_GetAttrString(it, "num_plots");
        if (!wv || !nv || !PyBool_Check(wv) || !PyLong_CheckExact(nv)) {
            Py_XDECREF(wv); Py_XDECREF(nv); PyErr_Clear(); return 0;
        }
        v = PyLong_AsLongLong(nv);
        if (v == -1 && PyErr_Occurred()) { Py_DECREF(wv); Py_DECREF(nv); PyErr_Clear(); return 0; }
        lm_water[j] = (wv == Py_True);
        lm_num[j] = v;
        Py_DECREF(wv); Py_DECREF(nv);
    }
    lm_list = Py_NewRef(l);
    lm_len = n;
    return 1;
}

/* predicates; return -1 = "Python would do something else" (fallback) */
static int t_flag(const unsigned char *tab, int t)     /* World.terrain_flag: t < 0 -> False; t >= nT raises */
{
    if (t < 0) return 0;
    if (t >= nT) return -1;
    return tab[t];
}

static int is_water_at(const int32_t *ter, int i)       /* areas.plot_is_water */
{
    int t = ter[i];
    if (t == 15 || t == 16) return 1;
    return t_flag(t_water, t);
}

static int is_imp_at(const int32_t *ter, const int32_t *fea, int i)   /* areas.plot_is_impassable */
{
    int t = ter[i], v, f;
    if (t < 0) return 0;
    v = t_flag(t_imp, t);
    if (v != 0) return v;
    f = fea[i];
    if (f < 0) return 0;
    if (f >= nF) return -1;
    return f_imp[f];
}

static int is_lake_at(const int32_t *lmass, int i)   /* areas.is_lake (after lm_sync) */
{
    int k = lmass[i];
    if (k == -1) return 0;
    if (k < 0 || k >= lm_len) return -1;
    return lm_water[k] && lm_num[k] <= lake_max;
}

static int popcount8(unsigned v) { int c = 0; while (v) { c += v & 1; v >>= 1; } return c; }

/* lua_to_int32 of a Lua number (rng.lua_to_int32) */
static int to_i32(double x)
{
    double t;
    if (x != x) return INT32_MIN;
    t = x < 0 ? ceil(x) : floor(x);
    if (t < -2147483648.0 || t > 2147483647.0) return INT32_MIN;
    return (int)t;
}

enum {
    K_TERRAIN, K_FEATURE, K_RESOURCE, K_RESCOUNT, K_IMPROVEMENT, K_CONTINENT, K_RESHASH, K_ISWATER, K_ISMOUNTAIN,
    K_ISHILLS, K_ISIMPASSABLE, K_ISNW, K_ISLAKE, K_ISCOASTAL, K_ISADJLAND, K_ISRIVER, K_RIVERADJ, K_RIVERCNT,
    K_WOFRIVER, K_NWOFRIVER, K_NEOFRIVER, K_WOFCLIFF, K_NWOFCLIFF, K_NEOFCLIFF, K_EFLOW, K_SEFLOW, K_SWFLOW,
    K_ISSTART, K_YIELD, K_CANHAVERES, K_CANHAVEFEAT, K_PLOTDIST, K_ADJFEAT, K_RNG, NKINDS
};
static const char *kind_names[NKINDS] = {
    "GetTerrainType", "GetFeatureType", "GetResourceType", "GetResourceCount", "GetImprovementType",
    "GetContinentType", "GetResourceTypeHash", "IsWater", "IsMountain", "IsHills", "IsImpassable",
    "IsNaturalWonder", "IsLake", "IsCoastalLand", "IsAdjacentToLand", "IsRiver", "IsRiverAdjacent",
    "GetRiverCrossingCount", "IsWOfRiver", "IsNWOfRiver", "IsNEOfRiver", "IsWOfCliff", "IsNWOfCliff",
    "IsNEOfCliff", "GetRiverEFlowDirection", "GetRiverSEFlowDirection", "GetRiverSWFlowDirection",
    "IsStartingPlot", "GetYield", "rb_CanHaveResource", "tb_CanHaveFeature", "map_GetPlotDistance",
    "tb_GetAdjacentFeatureCount", "tb_GetRandomNumber"
};
static unsigned long long kind_fast[NKINDS], kind_slow[NKINDS];

/* areas.plot_distance_idx (wrap X only) */
static int plot_dist(int a, int b)
{
    int x1 = a % w_W, y1 = a / w_W, x2 = b % w_W, y2 = b / w_W;
    int dx = (x2 - (y2 >> 1)) - (x1 - (y1 >> 1)), dy = y2 - y1, r, k;
    int cand[3];
    cand[0] = dx; cand[1] = dx - w_W; cand[2] = dx + w_W;
    r = 0x7fffffff;
    for (k = 0; k < (w_wrapx ? 3 : 1); k++) {
        int a_ = cand[k], ad = a_ < 0 ? -a_ : a_, ady = dy < 0 ? -dy : dy, v;
        v = ((a_ >= 0) == (dy >= 0)) ? ad + ady : (ad > ady ? ad : ady);
        if (v < r) r = v;
    }
    return r;
}

/* features._square without y wrap: calls cb(p) for every plot of the axial square in loop order; stops when cb
   returns nonzero and returns that value */
#define SQUARE_BEGIN(i, rr) { int x_ = (i) % w_W, y_ = (i) / w_W, dy_, dx_; \
    for (dy_ = -(rr); dy_ <= (rr); dy_++) { int ny_ = y_ + dy_, base_; if (ny_ < 0 || ny_ >= w_H) continue; \
      base_ = x_ - (y_ >> 1) + (ny_ >> 1); \
      for (dx_ = -(rr); dx_ <= (rr); dx_++) { int nx_ = base_ + dx_, p; \
        if (w_wrapx) { nx_ %= w_W; if (nx_ < 0) nx_ += w_W; } else if (nx_ < 0 || nx_ >= w_W) continue; \
        p = ny_ * w_W + nx_;
#define SQUARE_END } } }

#define R_FALLBACK 0
#define R_NUM 1
#define R_BOOL 2

/* areas.plot_distance on 64-bit ints; >> on a negative long long is arithmetic (= Python floor) */
static long long dist1(long long a, long long dy)
{
    long long aa = a < 0 ? -a : a, ady = dy < 0 ? -dy : dy;
    return ((a >= 0) == (dy >= 0)) ? aa + ady : (aa > ady ? aa : ady);
}

static long long dist_xy(long long x1, long long y1, long long x2, long long y2)
{
    long long dx = (x2 - (y2 >> 1)) - (x1 - (y1 >> 1)), dy = y2 - y1, r = dist1(dx, dy), v;
    if (w_wrapx) {
        v = dist1(dx - w_W, dy); if (v < r) r = v;
        v = dist1(dx + w_W, dy); if (v < r) r = v;
    }
    return r;
}

static long long pyfloordiv(long long a, long long b) { long long q = a / b; if ((a % b != 0) && ((a < 0) != (b < 0))) q--; return q; }
static long long pymod(long long a, long long b) { long long m = a % b; if (m != 0 && ((m < 0) != (b < 0))) m += b; return m; }

static long long dist_idx(long long a, long long b)     /* areas.plot_distance_idx */
{
    return dist_xy(pymod(a, w_W), pyfloordiv(a, w_W), pymod(b, w_W), pyfloordiv(b, w_W));
}

/* rng.lua_to_int32 of one Lua argument of the plain kinds (nil -> 0, boolean -> 0/1, number -> truncation) */
static int arg_i32(int type, double v) { return type == TNUMBER ? to_i32(v) : (int)v; }

static int g_layout = 1;          /* C layout search for multi-tile CanHaveFeature (set_layout; off = round-3 path) */

/* features._can_have(world, i, f, -1, check_multi=False, ignore_existing=False) on the plain path:
   -1 = fallback (Python would do something else), else 0/1. Caller has checked chf_ok, !w_wrapy, ensured(). */
static int chf_eval(int i, int f)
{
    const int32_t *ter, *fea, *adj, *lmass;
    const unsigned char *rmask;
    int fl, river, coastal, cnt, t, lk, m, d;
#define RET(e) return (e) ? 1 : 0
    if (f == -1) return 1;
    if (!(fea = arr(A_FEATURE)) || !(ter = arr(A_TERRAIN)) || !(adj = arr(A_ADJ)) || !(rmask = arr(A_RIVER_MASK)))
        return -1;
        if (fea[i] != -1) RET(0);
        if (has_key(k_city_center) || has_key(k_wb)) return -1;
        if ((uint32_t)f >= (uint32_t)nF) RET(0);
        if (!lm_sync()) return -1;
        lmass = (const int32_t *)arrs[A_LANDMASS].p;
        fl = ff_flags[f];
        cnt = popcount8(rmask[i]);
        river = cnt > 0;
        /* coastal = is_coastal_land(i, -1) */
        {
            int w0 = is_water_at(ter, i);
            if (w0 < 0) return -1;
            coastal = 0;
            m = ocean_min;
            if (!w0) {
                for (d = 0; d < 6; d++) {
                    int nb = adj[i * 6 + d], k, iw, ii;
                    if (nb == -1) continue;
                    iw = is_water_at(ter, nb);
                    if (iw < 0) return -1;
                    if (!iw) continue;
                    ii = is_imp_at(ter, fea, nb);
                    if (ii < 0) return -1;
                    if (ii) continue;
                    if (m <= 0) { coastal = 1; break; }
                    k = lmass[nb];
                    if (k != -1) {
                        if (k < 0 || k >= lm_len) return -1;
                        if (lm_num[k] >= m) { coastal = 1; break; }
                    }
                }
            }
        }
        if ((fl & FF_NOCOAST) && coastal) RET(0);
        if ((fl & FF_COAST) && !coastal) RET(0);
        if (fl & FF_NORIVER) {
            if (cnt > 0) RET(0);
            for (d = 0; d < 6; d++) { int nb = adj[i * 6 + d]; if (nb != -1 && rmask[nb] != 0) RET(0); }
        }
        if (!river && (fl & FF_REQRIVER)) RET(0);
        lk = is_lake_at(lmass, i);
        if (lk < 0) return -1;
        if (lk && !(fl & FF_LAKE)) RET(0);
        if (fl & FF_NOADJF)
            for (d = 0; d < 6; d++) { int nb = adj[i * 6 + d]; if (nb != -1 && fea[nb] != -1) RET(0); }
        if (fl & FF_LAKE)
            for (d = 0; d < 6; d++) {
                int nb = adj[i * 6 + d], l2;
                if (nb == -1) continue;
                l2 = is_lake_at(lmass, nb);
                if (l2 < 0) return -1;
                if (l2) RET(0);
            }
        if (ff_mx[f] > 0) {
            int mx = ff_mx[f], found = 0;
            SQUARE_BEGIN(i, mx)
                int iw = is_water_at(ter, p);
                if (iw < 0) return -1;
                if (!iw && plot_dist(i, p) <= mx) { found = 1; goto mx_done; }
            SQUARE_END
        mx_done:
            if (!found) RET(0);
        }
        if (ff_mn[f] > 1) {
            int mn = ff_mn[f];
            SQUARE_BEGIN(i, mn)
                int iw = is_water_at(ter, p);
                if (iw < 0) return -1;
                if (!iw && plot_dist(i, p) < mn) RET(0);
            SQUARE_END
        }
        if (ff_nwd[f] > 0) {
            int nwd = ff_nwd[f];
            SQUARE_BEGIN(i, nwd)
                int fp = fea[p];
                if (fp >= 0 && fp < nF && f_nw[fp] && plot_dist(i, p) <= nwd) RET(0);
            SQUARE_END
        }
        if (fl & FF_HAS_ADJ_T) {
            int any = 0;
            for (d = 0; d < 6 && !any; d++) {
                int nb = adj[i * 6 + d], tt;
                if (nb == -1) continue;
                tt = ter[nb];
                if (tt >= 0 && tt < nT && fm_adj_t[f * nT + tt]) any = 1;
            }
            if (!any) RET(0);
        }
        if (fl & FF_HAS_ADJ_F) {
            int any = 0;
            for (d = 0; d < 6 && !any; d++) {
                int nb = adj[i * 6 + d], ff;
                if (nb == -1) continue;
                ff = fea[nb];
                if (ff >= 0 && ff < nF && fm_adj_f[f * nF + ff]) any = 1;
            }
            if (!any) RET(0);
        }
        for (d = 0; d < 6; d++) {
            int nb = adj[i * 6 + d], tt;
            if (nb == -1) continue;
            tt = ter[nb];
            if (tt >= 0 && tt < nT && fm_not_adj_t[f * nT + tt]) RET(0);
        }
        {
            int k;
            for (k = nn_off[f]; k < nn_off[f + 1]; k++) {
                int af = nn_list[k];
                if (af == -1) continue;
                SQUARE_BEGIN(i, avoid_rad)
                    if (p != i && fea[p] == af && plot_dist(i, p) <= avoid_rad) RET(0);
                SQUARE_END
            }
        }
        t = ter[i];
        if (!((uint32_t)t < (uint32_t)nT)) RET(1);
        if (fm_valid_t[f * nT + t]) RET(1);
        RET((fl & FF_LAKE) && lk);
#undef RET
}

/* features.find_layout success flag for an anchor that already passed chf_eval (direction -1, IgnoreExisting
   False): shapes of features._shape tried for d = 0..5, every shape plot must exist and pass chf_eval. */
static int chf_layout(int i, int f)
{
    const int32_t *adj = arr(A_ADJ);
    int tiles = ff_tiles[f], shape = ff_shape[f], d, k;
    static const int NEXT[6] = {1, 2, 3, 4, 5, 0}, PREV[6] = {5, 0, 1, 2, 3, 4};
    if (!adj) return -1;
    if (tiles < 2 || tiles > 4) return 0;
    for (d = 0; d < 6; d++) {
        int pl[3], np = 0, ok = 1;
        /* seq entries: (base, dir); base -1 = anchor, else index into pl */
        int sb[3], sd[3], ns;
        if (tiles == 2) { sb[0] = -1; sd[0] = d; ns = 1; }
        else if (tiles == 3) {
            if (shape == 1) { sb[0] = -1; sd[0] = d; sb[1] = 0; sd[1] = d; }
            else { sb[0] = -1; sd[0] = d; sb[1] = -1; sd[1] = NEXT[d]; }
            ns = 2;
        } else {
            if (shape == 2) { sb[0] = -1; sd[0] = d; sb[1] = 0; sd[1] = d; sb[2] = -1; sd[2] = PREV[d]; }
            else { sb[0] = -1; sd[0] = d; sb[1] = -1; sd[1] = NEXT[d]; sb[2] = 1; sd[2] = d; }
            ns = 3;
        }
        for (k = 0; k < ns; k++) {
            int b = sb[k] < 0 ? i : pl[sb[k]];
            if (b == -1) { ok = -2; break; }            /* _shape returns None: direction skipped */
            pl[np++] = adj[b * 6 + sd[k]];
        }
        if (ok == -2) continue;
        for (k = 0; k < np; k++) {
            int e;
            if (pl[k] == -1) { ok = 0; break; }
            e = chf_eval(pl[k], f);
            if (e < 0) return -1;
            if (!e) { ok = 0; break; }
        }
        if (ok) return 1;
    }
    return 0;
}

/* nargs/types/vals: Lua arguments (types: lua_type codes). Returns R_* and *out. */
static int fast_eval(int kind, int nargs, const int *types, const double *vals, double *out)
{
    const int32_t *ter, *fea;
    int i, v, d;
    double x;
    if (kind == K_PLOTDIST) {
        /* session plot_distance(*a): 4 args -> areas.plot_distance(w, *lua_to_int32 each), 2 -> plot_distance_idx,
           any other count -> W (the native asserts and returns the map width) */
        if (nargs == 4)
            *out = (double)dist_xy(arg_i32(types[0], vals[0]), arg_i32(types[1], vals[1]), arg_i32(types[2], vals[2]),
                                   arg_i32(types[3], vals[3]));
        else if (nargs == 2)
            *out = (double)dist_idx(arg_i32(types[0], vals[0]), arg_i32(types[1], vals[1]));
        else
            *out = (double)w_W;
        return R_NUM;
    }
    if (nargs < 1 || types[0] != TNUMBER) return R_FALLBACK;
    x = vals[0];
    if (!(x > -1.0 && x < (double)w_n)) return R_FALLBACK;      /* int(x) in [0, n); NaN fails */
    i = (int)x;
    if (kind != K_ISCOASTAL && kind != K_YIELD && kind != K_CANHAVERES && kind != K_CANHAVEFEAT && kind != K_ADJFEAT
        && nargs != 1)
        return R_FALLBACK;
#define NUM(e) do { *out = (double)(e); return R_NUM; } while (0)
#define BOOLV(e) do { int b_ = (e); if (b_ < 0) return R_FALLBACK; *out = b_; return R_BOOL; } while (0)
#define A32(k) const int32_t *p_ = (const int32_t *)arr(k); if (!p_) return R_FALLBACK;
#define A8(k) const unsigned char *p_ = (const unsigned char *)arr(k); if (!p_) return R_FALLBACK;
    switch (kind) {
    case K_TERRAIN: { A32(A_TERRAIN) NUM(p_[i]); }
    case K_FEATURE: { A32(A_FEATURE) NUM(p_[i]); }
    case K_RESOURCE: { A32(A_RESOURCE) NUM(p_[i]); }
    case K_RESCOUNT: { A32(A_RESCOUNT) NUM(p_[i]); }
    case K_IMPROVEMENT: { A32(A_IMPROVEMENT) NUM(p_[i]); }
    case K_CONTINENT: { A32(A_CONTINENT) NUM(p_[i]); }
    case K_RESHASH: {
        A32(A_RESOURCE)
        if (p_[i] == -1) NUM(-1);
        if (p_[i] < 0 || p_[i] >= nR) return R_FALLBACK;
        NUM(r_hash[p_[i]]);
    }
    case K_ISWATER: { A32(A_TERRAIN) BOOLV(is_water_at(p_, i)); }
    case K_ISMOUNTAIN: { A32(A_TERRAIN) v = p_[i]; BOOLV(v >= 0 && v <= 14 && ((0x4924 >> v) & 1)); }
    case K_ISHILLS: { A32(A_TERRAIN) BOOLV(t_flag(t_hills, p_[i])); }
    case K_ISIMPASSABLE: { A8(A_IMPASSABLE) if (!ensured()) return R_FALLBACK; BOOLV(p_[i] != 0); }
    case K_ISNW: { A32(A_FEATURE) v = p_[i]; BOOLV(v >= 0 && v < nF && f_nw[v]); }
    case K_ISLAKE: { if (!lm_sync()) return R_FALLBACK; BOOLV(is_lake_at((const int32_t *)arrs[A_LANDMASS].p, i)); }
    case K_ISCOASTAL: {
        const int32_t *adj, *lmass;
        int m = 0, w;
        if (nargs > 2) return R_FALLBACK;
        if (nargs == 2) {
            if (types[1] == TNUMBER) m = to_i32(vals[1]);
            else if (types[1] == TNIL) m = 0;
            else return R_FALLBACK;
        }
        if (!lm_sync() || !(ter = arr(A_TERRAIN)) || !(fea = arr(A_FEATURE)) || !(adj = arr(A_ADJ)))
            return R_FALLBACK;
        lmass = (const int32_t *)arrs[A_LANDMASS].p;
        w = is_water_at(ter, i);
        if (w < 0) return R_FALLBACK;
        if (w) BOOLV(0);
        if (m == -1) m = ocean_min;
        for (d = 0; d < 6; d++) {
            int nb = adj[i * 6 + d], k, iw, ii;
            if (nb == -1) continue;
            iw = is_water_at(ter, nb);
            if (iw < 0) return R_FALLBACK;
            if (!iw) continue;
            ii = is_imp_at(ter, fea, nb);
            if (ii < 0) return R_FALLBACK;
            if (ii) continue;
            if (m <= 0) BOOLV(1);
            k = lmass[nb];
            if (k != -1) {
                if (k < 0 || k >= lm_len) return R_FALLBACK;
                if (lm_num[k] >= m) BOOLV(1);
            }
        }
        BOOLV(0);
    }
    case K_ISADJLAND: {
        const int32_t *adj;
        if (!(ter = arr(A_TERRAIN)) || !(adj = arr(A_ADJ))) return R_FALLBACK;
        for (d = 0; d < 6; d++) {
            int nb = adj[i * 6 + d], iw;
            if (nb == -1) continue;
            iw = is_water_at(ter, nb);
            if (iw < 0) return R_FALLBACK;
            if (!iw) BOOLV(1);
        }
        BOOLV(0);
    }
    case K_ISRIVER: { A8(A_RIVER_MASK) if (!ensured()) return R_FALLBACK; BOOLV(p_[i] != 0); }
    case K_RIVERCNT: { A8(A_RIVER_MASK) if (!ensured()) return R_FALLBACK; NUM(popcount8(p_[i])); }
    case K_RIVERADJ: {
        const int32_t *adj;
        A8(A_RIVER_MASK)
        if (!ensured() || !(adj = arr(A_ADJ))) return R_FALLBACK;
        for (d = 0; d < 6; d++) {
            int nb = adj[i * 6 + d];
            if (nb >= 0 && p_[nb] != 0) BOOLV(1);
        }
        BOOLV(0);
    }
    case K_WOFRIVER: { A8(A_RIVER_W) BOOLV(p_[i] != 0); }
    case K_NWOFRIVER: { A8(A_RIVER_NW) BOOLV(p_[i] != 0); }
    case K_NEOFRIVER: { A8(A_RIVER_NE) BOOLV(p_[i] != 0); }
    case K_WOFCLIFF: { A8(A_CLIFF_W) BOOLV(p_[i] != 0); }
    case K_NWOFCLIFF: { A8(A_CLIFF_NW) BOOLV(p_[i] != 0); }
    case K_NEOFCLIFF: { A8(A_CLIFF_NE) BOOLV(p_[i] != 0); }
    case K_EFLOW: { A32(A_RIVER_W_FLOW) NUM(p_[i]); }
    case K_SEFLOW: { A32(A_RIVER_NW_FLOW) NUM(p_[i]); }
    case K_SWFLOW: { A32(A_RIVER_NE_FLOW) NUM(p_[i]); }
    case K_ISSTART: { A8(A_START_BIT) BOOLV(p_[i] != 0); }
    case K_YIELD: {
        /* startpos.Yields.get(i, lua_to_int32(y)); only the 2-argument form */
        const int32_t *adj, *res;
        int y, t, f, r, ii, val = 0, yok;
        if (!yields_ok || nargs != 2 || types[1] != TNUMBER) return R_FALLBACK;
        y = to_i32(vals[1]);
        if (!(ter = arr(A_TERRAIN)) || !(fea = arr(A_FEATURE)) || !(res = arr(A_RESOURCE)) || !(adj = arr(A_ADJ)))
            return R_FALLBACK;
        ii = is_imp_at(ter, fea, i);
        if (ii < 0) return R_FALLBACK;
        if (ii) NUM(0);
        yok = (y >= 0 && y < nY);
        t = ter[i];
        if (t != -1) {
            int c;
            if (t < 0 || t >= nT) { if (yok) return R_FALLBACK; c = INT32_MIN; }   /* dict miss either way */
            else c = yok ? ty[t * nY + y] : INT32_MIN;
            if (c != INT32_MIN) {
                int mult = 1;
                for (d = 0; d < 6; d++) {
                    int nb = adj[i * 6 + d], fn;
                    if (nb == -1) continue;
                    fn = fea[nb];
                    if (fn != -1) {
                        if (fn < -1 || fn >= nF) return R_FALLBACK;      /* list index: negative / IndexError */
                        if (f_dbl[fn]) mult = 2;
                    }
                }
                val = c * mult;
            }
        }
        f = fea[i];
        if (f != -1) {
            if (f < -1 || f >= nF) return R_FALLBACK;
            if (f_nw[f]) val = 0;
            if (yok) val += fy[f * nY + y];
        }
        r = res[i];
        if (r != -1 && yok && r >= 0 && r < nR) val += ry[r * nY + y];
        for (d = 0; d < 6; d++) {
            int nb = adj[i * 6 + d], fn;
            if (nb == -1) continue;
            fn = fea[nb];
            if (fn != -1 && yok && fn >= 0 && fn < nF) val += fadj[fn * nY + y];
        }
        NUM(val);
    }
    case K_CANHAVERES: {
        /* session rb_can_have: r = lua_to_int32(arg2); u32(r) < rowcount -> setters.can_have_resource(w, i, r,
           False); anything else (hash lookup / unknown) -> fallback */
        const int32_t *adj, *res;
        const unsigned char *rmask;
        int r, cnt, f, t, lk;
        if (nargs != 2 || types[1] != TNUMBER) return R_FALLBACK;
        r = to_i32(vals[1]);
        if (r < 0 || r >= nR) {             /* res_lookup: u32 >= rowcount -> res_by_hash.get(u32) */
            uint32_t u = (uint32_t)r;
            int lo = 0, hi = nRH - 1, found = -1;
            if (u < (uint32_t)nR) return R_FALLBACK;
            while (lo <= hi) {
                int mid = (lo + hi) >> 1;
                if (rh_keys[mid] == u) { found = rh_vals[mid]; break; }
                if (rh_keys[mid] < u) lo = mid + 1; else hi = mid - 1;
            }
            if (found < 0 || found >= nR) return R_FALLBACK;   /* unknown hash: approximation path in Python */
            r = found;
        }
        if (!ensured()) return R_FALLBACK;
        if (!(ter = arr(A_TERRAIN)) || !(fea = arr(A_FEATURE)) || !(res = arr(A_RESOURCE)) || !(adj = arr(A_ADJ))
            || !(rmask = arr(A_RIVER_MASK)))
            return R_FALLBACK;
        if (res[i] != -1) BOOLV(0);
        cnt = popcount8(rmask[i]);
        if (r_noriver[r] && cnt > 0) BOOLV(0);
        if (!r_lake[r]) {
            if (!lm_sync()) return R_FALLBACK;
            lk = is_lake_at((const int32_t *)arrs[A_LANDMASS].p, i);
            if (lk < 0) return R_FALLBACK;
            if (lk) BOOLV(0);
        }
        if (r_reqriver[r] && cnt <= 0) BOOLV(0);
        if (r_adjland[r]) {
            int any = 0;
            for (d = 0; d < 6; d++) {
                int nb = adj[i * 6 + d], iw;
                if (nb == -1) continue;
                iw = is_water_at(ter, nb);
                if (iw < 0) return R_FALLBACK;
                if (!iw) { any = 1; break; }
            }
            if (!any) BOOLV(0);
        }
        for (d = 0; d < 6; d++) {
            int nb = adj[i * 6 + d], fn;
            if (nb == -1) continue;
            fn = fea[nb];
            if (fn >= 0 && fn < nF && f_nores[fn]) BOOLV(0);
        }
        f = fea[i];
        if (f != -1) BOOLV(f >= 0 && f < nF && vf[r * nF + f]);
        t = ter[i];
        BOOLV(t >= 0 && t < nT && vt[r * nT + t]);
    }
    case K_ADJFEAT: {
        /* features.get_adjacent_feature_count(w, int(i), lua_to_int32(f)) (session lambda) */
        const int32_t *adj;
        int f, c = 0;
        if (nargs != 2) return R_FALLBACK;
        f = arg_i32(types[1], vals[1]);
        if (!(fea = arr(A_FEATURE)) || !(adj = arr(A_ADJ))) return R_FALLBACK;
        for (d = 0; d < 6; d++) {
            int nb = adj[i * 6 + d], v;
            if (nb == -1) continue;
            v = fea[nb];
            if (v != -1 && v == f) c++;
        }
        NUM(c);
    }
    case K_CANHAVEFEAT: {
        /* session tb_CanHaveFeature -> features.can_have_feature(w, i, lua_to_int32(f), *extra) -> _can_have.
           Fast only for: arg3 absent / nil / boolean / number (CheckMultiTiled = not truthy(arg3), absent/nil ->
           False), no city_center_plots / is_world_builder_map attributes, no y wrap. Tiles > 1 with
           CheckMultiTiled: _can_have(anchor) and find_layout succeed <=> chf_eval(anchor) and chf_layout (the
           layout search re-tests the anchor without CheckMultiTiled, which covers every other test). */
        int f, check, v;
        if (!chf_ok || w_wrapy || nargs < 2 || types[1] != TNUMBER) return R_FALLBACK;
        f = to_i32(vals[1]);
        if (nargs >= 3) {
            if (types[2] == TNIL) check = 0;
            else if (types[2] == TBOOLEAN) check = !(vals[2] != 0);
            else if (types[2] == TNUMBER) check = 0;        /* a number is truthy */
            else return R_FALLBACK;
        } else check = 0;
        if (!ensured()) return R_FALLBACK;                    /* setters._ensure */
        v = chf_eval(i, f);
        if (v < 0) return R_FALLBACK;
        if (v && check && f >= 0 && f < nF && ff_tiles[f] > 1) {
            if (has_key(k_wb) || !g_layout) return R_FALLBACK;
            v = chf_layout(i, f);
            if (v < 0) return R_FALLBACK;
        }
        BOOLV(v);
    }
    }
    return R_FALLBACK;
#undef NUM
#undef BOOLV
#undef A32
#undef A8
}


/* ================================================================== RNG (rng.LoggedRandom.get in C) */
static PyObject *s_seed, *s_calls, *s_trace, *s_ctx, *s_name, *s_rng, *s_native_draws;
static PyObject *rng_map_obj;      /* session.rng.map, bound by rng_bind (tb_GetRandomNumber fast path) */
static PyObject *frac_host_obj;    /* nativefrac.NativeFractalHost (frac_rng_hook reads its .rng) */

static int rng_names(void)
{
    if (s_seed) return 0;
    s_seed = PyUnicode_InternFromString("seed"); s_calls = PyUnicode_InternFromString("calls");
    s_trace = PyUnicode_InternFromString("trace"); s_ctx = PyUnicode_InternFromString("ctx");
    s_name = PyUnicode_InternFromString("name"); s_rng = PyUnicode_InternFromString("rng");
    s_native_draws = PyUnicode_InternFromString("native_draws");
    return (s_seed && s_calls && s_trace && s_ctx && s_name && s_rng && s_native_draws) ? 0 : -1;
}

/* LoggedRandom.get(num, label) with label already a str (or None):
     num16 = int(num) & 0xFFFF; seed = (seed*A + C) & MASK; calls += 1; r = ((seed >> 16) * num16) >> 16
     trace.append((name, int(num), num16, label, r, seed, ctx[-1])); return r
   Returns r >= 0, or -1 with a Python error set. */
static long rng_get(PyObject *rng, long long num, PyObject *label)
{
    PyObject *so = NULL, *co = NULL, *tr = NULL, *ctx = NULL, *nm = NULL, *last = NULL, *t = NULL, *v;
    unsigned long long seed;
    long long calls;
    unsigned long num16 = (unsigned long)(num & 0xFFFF), r;
    long ret = -1;
    if (rng_names() < 0) return -1;
    if (!(so = PyObject_GetAttr(rng, s_seed))) goto done;
    seed = PyLong_AsUnsignedLongLongMask(so);
    if (seed == (unsigned long long)-1 && PyErr_Occurred()) goto done;
    seed = (seed * 1103515245ULL + 12345ULL) & 0xFFFFFFFFULL;
    if (!(v = PyLong_FromUnsignedLongLong(seed))) goto done;
    if (PyObject_SetAttr(rng, s_seed, v) < 0) { Py_DECREF(v); goto done; }
    Py_DECREF(v);
    if (!(co = PyObject_GetAttr(rng, s_calls))) goto done;
    calls = PyLong_AsLongLong(co);
    if (calls == -1 && PyErr_Occurred()) goto done;
    if (!(v = PyLong_FromLongLong(calls + 1))) goto done;
    if (PyObject_SetAttr(rng, s_calls, v) < 0) { Py_DECREF(v); goto done; }
    Py_DECREF(v);
    r = (unsigned long)((((seed >> 16) & 0xFFFF) * num16) >> 16);
    if (!(tr = PyObject_GetAttr(rng, s_trace)) || !(ctx = PyObject_GetAttr(rng, s_ctx)) ||
        !(nm = PyObject_GetAttr(rng, s_name)))
        goto done;
    if (!(last = PySequence_GetItem(ctx, -1))) goto done;
    t = Py_BuildValue("(OLkOkKO)", nm, num, num16, label, r, seed, last);
    if (!t) goto done;
    if (PyList_CheckExact(tr)) {
        if (PyList_Append(tr, t) < 0) goto done;
    } else {
        if (!(v = PyObject_CallMethod(tr, "append", "O", t))) goto done;
        Py_DECREF(v);
    }
    ret = (long)r;
done:
    Py_XDECREF(so); Py_XDECREF(co); Py_XDECREF(tr); Py_XDECREF(ctx); Py_XDECREF(nm); Py_XDECREF(last);
    Py_XDECREF(t);
    return ret;
}

/* Replacement target for in the GameCore DLL (nativefrac hook): same as the ctypes callback
   nativefrac.NativeFractalHost._install_hook.cb: lab = bytes or None; native_draws += 1; rng.get(num, lab). */
static unsigned short frac_rng_hook(void *this_, unsigned short num, const char *label)
{
    PyGILState_STATE g = PyGILState_Ensure();
    PyObject *rng = NULL, *lab = NULL, *nd = NULL, *nd2 = NULL;
    long r = -1;
    (void)this_;
    if (!frac_host_obj || rng_names() < 0) goto done;
    if (label) { if (!(lab = PyUnicode_DecodeLatin1(label, (Py_ssize_t)strlen(label), NULL))) goto done; }
    else lab = Py_NewRef(Py_None);
    if (!(nd = PyObject_GetAttr(frac_host_obj, s_native_draws))) goto done;
    {
        PyObject *one = PyLong_FromLong(1);
        if (!one) goto done;
        nd2 = PyNumber_Add(nd, one);
        Py_DECREF(one);
        if (!nd2) goto done;
    }
    if (PyObject_SetAttr(frac_host_obj, s_native_draws, nd2) < 0) goto done;
    if (!(rng = PyObject_GetAttr(frac_host_obj, s_rng))) goto done;
    r = rng_get(rng, (long long)num, lab);
done:
    if (r < 0) { PyErr_WriteUnraisable(NULL); r = 0; }
    Py_XDECREF(rng); Py_XDECREF(lab); Py_XDECREF(nd); Py_XDECREF(nd2);
    PyGILState_Release(g);
    return (unsigned short)r;
}

static PyObject *py_rng_bind(PyObject *self, PyObject *args)
{
    PyObject *m, *h;
    if (!PyArg_ParseTuple(args, "OO", &m, &h)) return NULL;
    Py_XSETREF(rng_map_obj, m == Py_None ? NULL : Py_NewRef(m));
    Py_XSETREF(frac_host_obj, h == Py_None ? NULL : Py_NewRef(h));
    return PyLong_FromVoidPtr((void *)&frac_rng_hook);
}

/* python-callable LoggedRandom.get(rng, num, label) for tests */
static PyObject *py_rng_get(PyObject *self, PyObject *args)
{
    PyObject *rng, *lab;
    long long num;
    long r;
    if (!PyArg_ParseTuple(args, "OLO", &rng, &num, &lab)) return NULL;
    r = rng_get(rng, num, lab);
    if (r < 0) return NULL;
    return PyLong_FromLong(r);
}

/* ================================================================== world kernels
   Python-callable replacements for pure areas.* functions and startpos.Yields.get (installed by fastcall); each
   computes the plain case from the World's arrays and calls the original Python function for anything else
   (other world object, non-int arguments, values Python would index negatively / raise on, missing state). */
enum { KW_IS_WATER, KW_IS_IMPASSABLE, KW_RCC, KW_COASTAL, KW_IS_LAKE, KW_ADJ_LAND, KW_FRESH, KW_XY_RANGE,
       KW_FIND_SECOND, KW_FIND_WATER, KW_DIST, KW_DIST_IDX, KW_YIELD, NKW };
static const char *kw_names[NKW] = {"plot_is_water", "plot_is_impassable", "river_crossing_count", "is_coastal_land",
    "is_lake", "is_adjacent_to_land", "is_fresh_water", "plot_xy_with_range_check", "find_second_continent",
    "find_water", "plot_distance", "plot_distance_idx", "Yields.get"};
static const int kw_nint[NKW] = {1, 1, 1, 2, 1, 1, 1, 5, 2, 2, 4, 2, 2};   /* int args after world (YIELD: no world) */
static unsigned long long kw_fast[NKW], kw_slow[NKW];
static unsigned char *f_fresh;        /* [nF] Features.AddsFreshWater */

static int k_rcc(const int32_t *ter, const int32_t *adj, int i)    /* areas.river_crossing_count */
{
    const unsigned char *rw = arr(A_RIVER_W), *rnw = arr(A_RIVER_NW), *rne = arr(A_RIVER_NE);
    int w = is_water_at(ter, i), d, cnt = 0;
    if (!rw || !rnw || !rne || w < 0) return -1;
    if (w) return 0;
    for (d = 0; d < 6; d++) {
        int n = adj[i * 6 + d], v;
        if (n != -1) { int wn = is_water_at(ter, n); if (wn < 0) return -1; if (wn) continue; }
        switch (d) {
        case 0: v = n != -1 && rne[n]; break;
        case 1: v = rw[i] != 0; break;
        case 2: v = rnw[i] != 0; break;
        case 3: v = rne[i] != 0; break;
        case 4: v = n != -1 && rw[n]; break;
        default: v = n != -1 && rnw[n]; break;
        }
        cnt += v != 0;
    }
    return cnt;
}

static int pidx_xy(long long x, long long y)         /* World.plot_index */
{
    if (w_wrapx) x = pymod(x, w_W);
    if (w_wrapy) y = pymod(y, w_H);
    if (0 <= x && x < w_W && 0 <= y && y < w_H) return (int)(y * w_W + x);
    return -1;
}

static int xy_range(long long x, long long y, long long dx, long long dy, long long r)   /* plot_xy_with_range_check */
{
    long long adx = dx < 0 ? -dx : dx, ady = dy < 0 ? -dy : dy, dist, ny;
    dist = ((dx ^ dy) >= 0) ? adx + ady : (adx > ady ? adx : ady);
    if (dist > r) return -1;
    ny = y + dy;
    return pidx_xy(x - (y >> 1) + dx + (ny >> 1), ny);
}

static int k_fresh(const int32_t *ter, const int32_t *fea, const int32_t *adj, int i)   /* areas.is_fresh_water */
{
    int v, t, dx, dy, x = i % w_W, y = i / w_W;
    const int32_t *lmass;
    v = is_water_at(ter, i); if (v < 0) return -1; if (v) return 0;
    v = is_imp_at(ter, fea, i); if (v < 0) return -1; if (v) return 0;
    t = ter[i];
    if (t >= 0 && t <= 14 && ((0x4924 >> t) & 1)) return 0;
    v = k_rcc(ter, adj, i); if (v < 0) return -1; if (v > 0) return 1;
    if (!lm_sync()) return -1;
    lmass = (const int32_t *)arrs[A_LANDMASS].p;
    for (dx = -1; dx <= 1; dx++)
        for (dy = -1; dy <= 1; dy++) {
            int p = xy_range(x, y, dx, dy, 1), k, f;
            if (p == -1) continue;
            k = lmass[p];
            if (k != -1) {
                if (k < 0 || k >= lm_len) return -1;
                if (lm_water[k] && lm_num[k] <= lake_max) return 1;
            }
            f = fea[p];
            if (f >= 0) { if (f >= nF) return -1; if (f_fresh[f]) return 1; }
        }
    return 0;
}

typedef struct { PyObject_HEAD int kind; PyObject *fallback, *world, *wdict; } WorldKernel;
static PyTypeObject WorldKernelType;

static PyObject *wk_call(PyObject *self, PyObject *args, PyObject *kw)
{
    WorldKernel *k = (WorldKernel *)self;
    Py_ssize_t n = PyTuple_GET_SIZE(args), off = (k->kind == KW_YIELD) ? 0 : 1, j;
    long long a[6];
    int nint = kw_nint[k->kind], res = -1, isbool = 1, fresh = 0;
    const int32_t *ter, *fea, *adj;
    if (kw && PyDict_GET_SIZE(kw)) goto slow;
    if (!w_dict || k->wdict != w_dict) goto slow;
    if (off && (n < 1 || PyTuple_GET_ITEM(args, 0) != k->world)) goto slow;
    if (k->kind == KW_COASTAL) { if (n != 2 && n != 3) goto slow; }
    else if (k->kind == KW_FIND_WATER) { if (n != 3 && n != 4) goto slow; }
    else if (n != off + nint) goto slow;
    for (j = off; j < n; j++) {
        PyObject *o = PyTuple_GET_ITEM(args, j);
        int ov = 0;
        if (k->kind == KW_FIND_WATER && j == 3) {       /* bf = not (fresh is None or fresh is False) */
            if (o == Py_None || o == Py_False) fresh = 0; else if (o == Py_True) fresh = 1; else goto slow;
            continue;
        }
        if (!PyLong_CheckExact(o)) goto slow;
        a[j - off] = PyLong_AsLongLongAndOverflow(o, &ov);
        if (ov || (a[j - off] == -1 && PyErr_Occurred())) { PyErr_Clear(); goto slow; }
        if (a[j - off] > (1LL << 40) || a[j - off] < -(1LL << 40)) goto slow;
    }
    if (k->kind == KW_COASTAL && n == 2) a[1] = 0;
    if (!(ter = arr(A_TERRAIN)) || !(fea = arr(A_FEATURE)) || !(adj = arr(A_ADJ))) goto slow;
    if (k->kind != KW_XY_RANGE && k->kind != KW_DIST && k->kind != KW_DIST_IDX && (a[0] < 0 || a[0] >= w_n))
        goto slow;
    switch (k->kind) {
    case KW_IS_WATER: res = is_water_at(ter, (int)a[0]); break;
    case KW_IS_IMPASSABLE: res = is_imp_at(ter, fea, (int)a[0]); break;
    case KW_RCC: res = k_rcc(ter, adj, (int)a[0]); isbool = 0; break;
    case KW_COASTAL: case KW_IS_LAKE: case KW_ADJ_LAND: case KW_YIELD: {
        int types[2] = {TNUMBER, TNUMBER}, kind, r;
        double vals[2] = {(double)a[0], (double)(k->kind == KW_COASTAL || k->kind == KW_YIELD ? a[1] : 0)}, out;
        if ((k->kind == KW_COASTAL || k->kind == KW_YIELD) && (a[1] < INT32_MIN || a[1] > INT32_MAX)) goto slow;
        kind = k->kind == KW_COASTAL ? K_ISCOASTAL : k->kind == KW_IS_LAKE ? K_ISLAKE : k->kind == KW_ADJ_LAND ?
            K_ISADJLAND : K_YIELD;
        r = fast_eval(kind, (k->kind == KW_COASTAL || k->kind == KW_YIELD) ? 2 : 1, types, vals, &out);
        if (r == R_FALLBACK) goto slow;
        res = (int)out;
        isbool = r == R_BOOL;
        break;
    }
    case KW_FRESH: res = k_fresh(ter, fea, adj, (int)a[0]); break;
    case KW_XY_RANGE: res = xy_range(a[0], a[1], a[2], a[3], a[4]); isbool = 0; break;
    case KW_DIST: kw_fast[k->kind]++; return PyLong_FromLongLong(dist_xy(a[0], a[1], a[2], a[3]));
    case KW_DIST_IDX: kw_fast[k->kind]++; return PyLong_FromLongLong(dist_idx(a[0], a[1]));
    case KW_FIND_SECOND: {
        int i = (int)a[0], c, wv, x = i % w_W, y = i / w_W;
        long long r = a[1], dx, dy;
        const int32_t *cont = arr(A_CONTINENT);
        if (!cont || r > 1000) goto slow;
        c = cont[i];
        wv = is_water_at(ter, i);
        if (wv < 0) goto slow;
        res = 0;
        if (wv || c == -1) break;
        for (dx = -r; dx <= r && !res; dx++)
            for (dy = -r; dy <= r; dy++) {
                int p = xy_range(x, y, dx, dy, r), pw;
                if (p == -1) continue;
                pw = is_water_at(ter, p);
                if (pw < 0) goto slow;
                if (!pw && cont[p] != c) { res = 1; break; }
            }
        break;
    }
    case KW_FIND_WATER: {
        int i = (int)a[0], x = i % w_W, y = i / w_W;
        long long r = a[1], dx, dy;
        if (r > 1000) goto slow;
        res = 0;
        for (dx = -r; dx <= r && !res; dx++)
            for (dy = -r; dy <= r; dy++) {
                int p = xy_range(x, y, dx, dy, r), v;
                if (p == -1) continue;
                if (fresh) {
                    int f;
                    v = k_fresh(ter, fea, adj, p);
                    if (v < 0) goto slow;
                    if (!v) continue;
                    f = fea[p];
                    if (f >= nF) goto slow;
                    if (f < 0 || !f_nw[f]) { res = 1; break; }
                } else {
                    v = is_water_at(ter, p);
                    if (v < 0) goto slow;
                    if (v) { res = 1; break; }
                }
            }
        break;
    }
    }
    if (res < 0 && k->kind != KW_XY_RANGE) goto slow;
    kw_fast[k->kind]++;
    if (isbool) return PyBool_FromLong(res);
    return PyLong_FromLong(res);
slow:
    kw_slow[k->kind]++;
    return PyObject_Call(k->fallback, args, kw);
}

static void wk_dealloc(PyObject *self)
{
    WorldKernel *k = (WorldKernel *)self;
    Py_XDECREF(k->fallback); Py_XDECREF(k->world); Py_XDECREF(k->wdict);
    Py_TYPE(self)->tp_free(self);
}

static PyTypeObject WorldKernelType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "_mgfast.WorldKernel",
    .tp_basicsize = sizeof(WorldKernel),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_call = wk_call,
    .tp_dealloc = wk_dealloc,
};

/* kernel(name, python_fallback, world, world_dict) -> WorldKernel (world None for Yields.get) */
static PyObject *py_kernel(PyObject *self, PyObject *args)
{
    const char *name;
    PyObject *fb, *w, *wd;
    WorldKernel *o;
    int k;
    if (!PyArg_ParseTuple(args, "sOOO", &name, &fb, &w, &wd)) return NULL;
    for (k = 0; k < NKW; k++)
        if (strcmp(kw_names[k], name) == 0) break;
    if (k == NKW) { PyErr_Format(PyExc_KeyError, "no world kernel %s", name); return NULL; }
    o = PyObject_New(WorldKernel, &WorldKernelType);
    if (!o) return NULL;
    o->kind = k;
    o->fallback = Py_NewRef(fb);
    o->world = Py_NewRef(w);
    o->wdict = Py_NewRef(wd);
    return (PyObject *)o;
}

/* FastNative object: callable from Python (for tests) and recognised by dispatch */
typedef struct { PyObject_HEAD int kind; PyObject *fallback; } FastNative;
static PyTypeObject FastNativeType;

static PyObject *fn_call(PyObject *self, PyObject *args, PyObject *kw)
{
    FastNative *fn = (FastNative *)self;
    int n = (int)PyTuple_GET_SIZE(args), types[4], j, ok = (kw == NULL || PyDict_GET_SIZE(kw) == 0) && n <= 4;
    double vals[4], out;
    for (j = 0; ok && j < n; j++) {
        PyObject *a = PyTuple_GET_ITEM(args, j);
        if (PyFloat_CheckExact(a)) { types[j] = TNUMBER; vals[j] = PyFloat_AS_DOUBLE(a); }
        else if (a == Py_None) { types[j] = TNIL; vals[j] = 0; }
        else if (PyBool_Check(a)) { types[j] = TBOOLEAN; vals[j] = (a == Py_True); }
        else ok = 0;
    }
    if (ok) {
        int r = fast_eval(fn->kind, n, types, vals, &out);
        if (r == R_NUM) return PyLong_FromDouble(out);
        if (r == R_BOOL) return PyBool_FromLong(out != 0);
    }
    return PyObject_Call(fn->fallback, args, kw);
}

static void fn_dealloc(PyObject *self)
{
    Py_XDECREF(((FastNative *)self)->fallback);
    Py_TYPE(self)->tp_free(self);
}

static PyTypeObject FastNativeType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "_mgfast.FastNative",
    .tp_basicsize = sizeof(FastNative),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_call = fn_call,
    .tp_dealloc = fn_dealloc,
};

static PyObject *py_fast_native(PyObject *self, PyObject *args)
{
    const char *name;
    PyObject *fb;
    FastNative *o;
    int k;
    if (!PyArg_ParseTuple(args, "sO", &name, &fb)) return NULL;
    for (k = 0; k < NKINDS; k++)
        if (strcmp(kind_names[k], name) == 0) break;
    if (k == NKINDS) { PyErr_Format(PyExc_KeyError, "no fast native %s", name); return NULL; }
    o = PyObject_New(FastNative, &FastNativeType);
    if (!o) return NULL;
    o->kind = k;
    o->fallback = Py_NewRef(fb);
    return (PyObject *)o;
}

static int copy_bytes(PyObject *b, Py_ssize_t want, unsigned char **dst)
{
    if (!PyBytes_Check(b) || PyBytes_GET_SIZE(b) != want) {
        PyErr_Format(PyExc_ValueError, "table size %zd, expected %zd", PyBytes_Check(b) ? PyBytes_GET_SIZE(b) : -1,
                     want);
        return -1;
    }
    PyMem_Free(*dst);
    *dst = PyMem_Malloc(want + 1);
    if (!*dst) { PyErr_NoMemory(); return -1; }
    memcpy(*dst, PyBytes_AS_STRING(b), want);
    return 0;
}

/* world_setup(world_dict, n, W, tables: dict) */
static PyObject *py_world_setup(PyObject *self, PyObject *args)
{
    PyObject *d, *tb;
    int n, W, k;
    if (!PyArg_ParseTuple(args, "O!iiO!", &PyDict_Type, &d, &n, &W, &PyDict_Type, &tb)) return NULL;
    for (k = 0; k < NARR; k++) {
        if (arrs[k].obj) { PyBuffer_Release(&arrs[k].view); Py_CLEAR(arrs[k].obj); arrs[k].p = NULL; }
        if (!arrs[k].key) arrs[k].key = PyUnicode_InternFromString(arr_names[k]);
    }
    if (!k_ensured) {
        k_ensured = PyUnicode_InternFromString("_ensured");
        k_area_ctr = PyUnicode_InternFromString("_area_ctr");
        k_landmasses = PyUnicode_InternFromString("landmasses");
        k_city_center = PyUnicode_InternFromString("city_center_plots");
        k_wb = PyUnicode_InternFromString("is_world_builder_map");
    }
    Py_CLEAR(lm_list);
    lm_len = 0;
    Py_XSETREF(w_dict, Py_NewRef(d));
    w_n = n;
    w_W = W;
#define GI(name, var) { PyObject *v_ = PyDict_GetItemString(tb, name); if (!v_) { PyErr_SetString(PyExc_KeyError, name); return NULL; } var = (int)PyLong_AsLong(v_); if (PyErr_Occurred()) return NULL; }
#define GB(name, var, size) { PyObject *v_ = PyDict_GetItemString(tb, name); if (!v_) { PyErr_SetString(PyExc_KeyError, name); return NULL; } if (copy_bytes(v_, (size), (unsigned char **)&var) < 0) return NULL; }
    GI("nT", nT) GI("nF", nF) GI("nR", nR) GI("nY", nY) GI("lake_max", lake_max) GI("ocean_min", ocean_min)
    GI("yields_ok", yields_ok) GI("nRH", nRH) GI("chf_ok", chf_ok) GI("nNN", nNN) GI("avoid_rad", avoid_rad)
    GI("H", w_H) GI("wrap_x", w_wrapx) GI("wrap_y", w_wrapy)
    GB("t_water", t_water, nT) GB("t_hills", t_hills, nT) GB("t_imp", t_imp, nT)
    GB("f_imp", f_imp, nF) GB("f_nw", f_nw, nF) GB("f_fresh", f_fresh, nF) GB("f_nores", f_nores, nF) GB("f_dbl", f_dbl, nF)
    GB("r_noriver", r_noriver, nR) GB("r_lake", r_lake, nR) GB("r_reqriver", r_reqriver, nR)
    GB("r_adjland", r_adjland, nR) GB("r_hash", r_hash, nR * 4)
    GB("rh_keys", rh_keys, nRH * 4) GB("rh_vals", rh_vals, nRH * 4)
    GB("vf", vf, nR * nF) GB("vt", vt, nR * nT)
    GB("ff_flags", ff_flags, nF * 4) GB("ff_mx", ff_mx, nF * 4) GB("ff_mn", ff_mn, nF * 4) GB("ff_nwd", ff_nwd, nF * 4)
    GB("ff_tiles", ff_tiles, nF * 4) GB("ff_shape", ff_shape, nF * 4) GB("fm_adj_t", fm_adj_t, nF * nT) GB("fm_not_adj_t", fm_not_adj_t, nF * nT)
    GB("fm_valid_t", fm_valid_t, nF * nT) GB("fm_adj_f", fm_adj_f, nF * nF)
    GB("nn_off", nn_off, (nF + 1) * 4) GB("nn_list", nn_list, nNN * 4)
    GB("ty", ty, nT * nY * 4) GB("fy", fy, nF * nY * 4) GB("ry", ry, nR * nY * 4) GB("fadj", fadj, nF * nY * 4)
#undef GI
#undef GB
    Py_RETURN_NONE;
}

/* ================================================================== trampolines */
#define NSLOTS 1000
static PyObject *slot_fn[NSLOTS];
static int n_slots;
static void *main_L;
static PyObject *py_to_py;      /* bound HksState.to_py */
static PyObject *py_push;       /* bound HksState.push */
static PyObject *py_err_marker; /* hks._ERR */
static unsigned long long n_calls;

static int push_py(PyObject *x)
{
    PyObject *r = PyObject_CallOneArg(py_push, x);
    if (!r) return -1;
    Py_DECREF(r);
    return 0;
}

static PyObject *arg_to_py(void *L, int i)
{
    int t = h_type(L, i);
    if (t == TNUMBER) return PyFloat_FromDouble(h_tonumber(L, i));
    if (t == TNIL || t == -1) Py_RETURN_NONE;
    if (t == TBOOLEAN) return PyBool_FromLong(h_toboolean(L, i) ? 1 : 0);
    if (t == TSTRING && L == main_L) {
        /* hks.to_py: lua_type, lua_tolstring, bytes -> utf-8 str (bytes if not decodable) */
        size_t n = 0;
        const char *p;
        PyObject *s;
        (void)h_type(L, i);
        p = h_tolstring(L, i, &n);
        s = PyUnicode_DecodeUTF8(p, (Py_ssize_t)n, NULL);
        if (s) return s;
        if (!PyErr_ExceptionMatches(PyExc_UnicodeDecodeError)) return NULL;
        PyErr_Clear();
        return PyBytes_FromStringAndSize(p, (Py_ssize_t)n);
    }
    {
        PyObject *idx = PyLong_FromLong(i), *r;
        if (!idx) return NULL;
        r = PyObject_CallOneArg(py_to_py, idx);
        Py_DECREF(idx);
        return r;
    }
}

static int error_path(void *L)
{
    /* except BaseException as e: settop(L, 0); push(ERR); push(f"{type(e).__name__}: {e}"); return 2 */
    PyObject *et, *ev, *tb, *name = NULL, *str = NULL, *msg = NULL;
    PyErr_Fetch(&et, &ev, &tb);
    PyErr_NormalizeException(&et, &ev, &tb);
    h_settop(L, 0);
    if (ev) {
        name = PyObject_GetAttrString((PyObject *)Py_TYPE(ev), "__name__");
        str = PyObject_Str(ev);
    }
    if (name && str) msg = PyUnicode_FromFormat("%U: %U", name, str);
    if (!msg) { PyErr_Clear(); msg = PyUnicode_FromString("Exception: (unprintable)"); }
    if (push_py(py_err_marker) < 0) PyErr_Clear();
    if (push_py(msg) < 0) PyErr_Clear();
    Py_XDECREF(name); Py_XDECREF(str); Py_XDECREF(msg);
    Py_XDECREF(et); Py_XDECREF(ev); Py_XDECREF(tb);
    return 2;
}

/* hks.push for an exact str / bytes on the main state: luaL_checkstack(4), encode, PushLString */
static int push_string(void *L, PyObject *x, StackObj *so)
{
    const char *p;
    Py_ssize_t n;
    h_checkstack(L, 4, "hks.py push");
    if (PyUnicode_CheckExact(x)) {
        p = PyUnicode_AsUTF8AndSize(x, &n);
        if (!p) return -1;
    } else {
        p = PyBytes_AS_STRING(x);
        n = PyBytes_GET_SIZE(x);
    }
    h_pushlstring(L, so, p, (size_t)n);
    return 0;
}

static unsigned long long slot_calls[NSLOTS], slot_ticks[NSLOTS], slot_fast[NSLOTS], slot_fast_ticks[NSLOTS];
static unsigned long long outer_ticks;     /* time in dispatch at nesting depth 0 */
static int t_depth, last_fast;
static int dispatch_inner(void *L, int k);

static int dispatch(void *L, int k)
{
    LARGE_INTEGER t0, t1;
    unsigned long long dt;
    int r;
    if (!g_timing) return dispatch_inner(L, k);
    QueryPerformanceCounter(&t0);
    t_depth++;
    last_fast = 0;
    r = dispatch_inner(L, k);
    t_depth--;
    QueryPerformanceCounter(&t1);
    dt = (unsigned long long)(t1.QuadPart - t0.QuadPart);
    slot_calls[k]++;
    slot_ticks[k] += dt;
    if (last_fast) { slot_fast[k]++; slot_fast_ticks[k] += dt; }
    if (t_depth == 0) outer_ticks += dt;
    last_fast = 0;
    return r;
}

static int dispatch_inner(void *L, int k)
{
    PyGILState_STATE g = PyGILState_Ensure();
    PyObject *args = NULL, *res = NULL, *tup = NULL, *fnobj = slot_fn[k];
    Py_ssize_t m, j;
    int n, i, ret;
    StackObj so;
    n_calls++;
    n = h_gettop(L);
    if (Py_IS_TYPE(fnobj, &FastNativeType) && ((FastNative *)fnobj)->kind == K_RNG) {
        /* session get_random_number(mx, label) -> self.rng.map.get(lua_to_int32(mx), label) for (number, string):
           the label as hks.to_py reads it (lua_tolstring, utf-8 str, else bytes -> LoggedRandom decodes latin-1) */
        FastNative *fn = (FastNative *)fnobj;
        if (rng_map_obj && n == 2 && L == main_L && h_type(L, 1) == TNUMBER && h_type(L, 2) == TSTRING) {
            double v = h_tonumber(L, 1);
            size_t len = 0;
            const char *p = h_tolstring(L, 2, &len);
            PyObject *lab = PyUnicode_DecodeUTF8(p, (Py_ssize_t)len, NULL);
            long r;
            if (!lab && PyErr_ExceptionMatches(PyExc_UnicodeDecodeError)) {
                PyErr_Clear();
                lab = PyUnicode_DecodeLatin1(p, (Py_ssize_t)len, NULL);
            }
            if (!lab) goto fail;
            r = rng_get(rng_map_obj, (long long)to_i32(v), lab);
            Py_DECREF(lab);
            if (r < 0) goto fail;
            kind_fast[K_RNG]++;
            h_settop(L, 0);
            h_pushboolean(L, &so, 1);
            h_pushnumber(L, (double)r);
            last_fast = 1;
            PyGILState_Release(g);
            return 2;
        }
        kind_slow[K_RNG]++;
        fnobj = fn->fallback;
    } else if (Py_IS_TYPE(fnobj, &FastNativeType)) {
        FastNative *fn = (FastNative *)fnobj;
        int types[4], ok = n <= 4;
        double vals[4], out;
        for (i = 1; ok && i <= n; i++) {
            int t = h_type(L, i);
            if (t == TNUMBER) { types[i - 1] = TNUMBER; vals[i - 1] = h_tonumber(L, i); }
            else if (t == TNIL || t == -1) { types[i - 1] = TNIL; vals[i - 1] = 0; }
            else if (t == TBOOLEAN) { types[i - 1] = TBOOLEAN; vals[i - 1] = h_toboolean(L, i) ? 1 : 0; }
            else ok = 0;
        }
        if (ok) {
            int r = fast_eval(fn->kind, n, types, vals, &out);
            if (r != R_FALLBACK) {
                kind_fast[fn->kind]++;
                h_settop(L, 0);
                h_pushboolean(L, &so, 1);
                if (r == R_NUM) h_pushnumber(L, out);
                else h_pushboolean(L, &so, out != 0);
                last_fast = 1;
                PyGILState_Release(g);
                return 2;
            }
        }
        kind_slow[fn->kind]++;
        fnobj = fn->fallback;
    }
    args = PyTuple_New(n);
    if (!args) goto fail;
    for (i = 1; i <= n; i++) {
        PyObject *v = arg_to_py(L, i);
        if (!v) goto fail;
        PyTuple_SET_ITEM(args, i - 1, v);
    }
    res = PyObject_Call(fnobj, args, NULL);
    Py_CLEAR(args);
    if (!res) goto fail;
    if (res == Py_None) { tup = PyTuple_New(0); Py_DECREF(res); }
    else if (PyTuple_Check(res)) tup = res;
    else { tup = PyTuple_Pack(1, res); Py_DECREF(res); }
    res = NULL;
    if (!tup) goto fail;
    m = PyTuple_GET_SIZE(tup);
    h_settop(L, 0);
    h_pushboolean(L, &so, 1);
    if (m > 19) {
        for (j = 0; j < m; j++)
            if (push_py(PyTuple_GET_ITEM(tup, j)) < 0) goto fail;
    } else {
        for (j = 0; j < m; j++) {
            PyObject *x = PyTuple_GET_ITEM(tup, j);
            if (PyLong_CheckExact(x)) {
                double d = PyLong_AsDouble(x);
                if (d == -1.0 && PyErr_Occurred()) goto fail;
                h_pushnumber(L, d);
            } else if (PyFloat_CheckExact(x)) {
                h_pushnumber(L, PyFloat_AS_DOUBLE(x));
            } else if (x == Py_None) {
                h_pushnil(L);
            } else if (PyBool_Check(x)) {
                h_pushboolean(L, &so, x == Py_True);
            } else if ((PyUnicode_CheckExact(x) || PyBytes_CheckExact(x)) && L == main_L) {
                if (push_string(L, x, &so) < 0) goto fail;
            } else {
                if (push_py(x) < 0) goto fail;
            }
        }
    }
    ret = (int)m + 1;
    Py_DECREF(tup);
    PyGILState_Release(g);
    return ret;
fail:
    Py_XDECREF(args);
    Py_XDECREF(res);
    Py_XDECREF(tup);
    ret = error_path(L);
    PyGILState_Release(g);
    return ret;
}

#define T1(a, b, c) static int tramp_##a##b##c(void *L) { return dispatch(L, (a) * 100 + (b) * 10 + (c)); }
#define T10(a, b) T1(a, b, 0) T1(a, b, 1) T1(a, b, 2) T1(a, b, 3) T1(a, b, 4) T1(a, b, 5) T1(a, b, 6) T1(a, b, 7) \
    T1(a, b, 8) T1(a, b, 9)
#define T100(a) T10(a, 0) T10(a, 1) T10(a, 2) T10(a, 3) T10(a, 4) T10(a, 5) T10(a, 6) T10(a, 7) T10(a, 8) T10(a, 9)
T100(0) T100(1) T100(2) T100(3) T100(4) T100(5) T100(6) T100(7) T100(8) T100(9)
#define P1(a, b, c) tramp_##a##b##c,
#define P10(a, b) P1(a, b, 0) P1(a, b, 1) P1(a, b, 2) P1(a, b, 3) P1(a, b, 4) P1(a, b, 5) P1(a, b, 6) P1(a, b, 7) \
    P1(a, b, 8) P1(a, b, 9)
#define P100(a) P10(a, 0) P10(a, 1) P10(a, 2) P10(a, 3) P10(a, 4) P10(a, 5) P10(a, 6) P10(a, 7) P10(a, 8) P10(a, 9)
static int (*const tramps[NSLOTS])(void *) = {
    P100(0) P100(1) P100(2) P100(3) P100(4) P100(5) P100(6) P100(7) P100(8) P100(9)
};

static void *addr(PyObject *d, const char *k)
{
    PyObject *v = PyDict_GetItemString(d, k);
    if (!v) { PyErr_Format(PyExc_KeyError, "api address missing: %s", k); return NULL; }
    return PyLong_AsVoidPtr(v);
}

/* setup(api_addrs: dict, main_L: int, to_py, push, err_marker) */
static PyObject *py_setup(PyObject *self, PyObject *args)
{
    PyObject *d, *tp, *pu, *em;
    unsigned long long ml;
    if (!PyArg_ParseTuple(args, "O!KOOO", &PyDict_Type, &d, &ml, &tp, &pu, &em)) return NULL;
#define GET(var, T, name) if (!(var = (T)addr(d, name))) return NULL;
    GET(h_gettop, gettop_t, "lua_gettop")
    GET(h_settop, settop_t, "lua_settop")
    GET(h_type, type_t, "lua_type")
    GET(h_tonumber, tonumber_t, "lua_tonumber")
    GET(h_toboolean, toboolean_t, "lua_toboolean")
    GET(h_tolstring, tolstring_t, "lua_tolstring")
    GET(h_pushnil, pushnil_t, "lua_pushnil")
    GET(h_pushnumber, pushnumber_t, "lua_pushnumber")
    GET(h_pushboolean, pushboolean_t, "PushBoolean")
    GET(h_checkstack, checkstack_t, "luaL_checkstack")
    GET(h_pushlstring, pushlstring_t, "PushLString")
#undef GET
    main_L = (void *)(uintptr_t)ml;
    Py_XSETREF(py_to_py, Py_NewRef(tp));
    Py_XSETREF(py_push, Py_NewRef(pu));
    Py_XSETREF(py_err_marker, Py_NewRef(em));
    Py_RETURN_NONE;
}

/* new_slot(fn) -> address of a distinct lua_CFunction calling fn */
static PyObject *py_new_slot(PyObject *self, PyObject *fn)
{
    if (n_slots >= NSLOTS) { PyErr_SetString(PyExc_RuntimeError, "out of trampoline slots"); return NULL; }
    slot_fn[n_slots] = Py_NewRef(fn);
    return PyLong_FromVoidPtr((void *)tramps[n_slots++]);
}

static PyObject *py_stats(PyObject *self, PyObject *noargs)
{
    PyObject *d = PyDict_New(), *kf = PyDict_New();
    int k;
    if (!d || !kf) return NULL;
    for (k = 0; k < NKINDS; k++)
        if (kind_fast[k] || kind_slow[k]) {
            PyObject *v = Py_BuildValue("(KK)", kind_fast[k], kind_slow[k]);
            PyDict_SetItemString(kf, kind_names[k], v);
            Py_XDECREF(v);
        }
    PyDict_SetItemString(d, "natives_fast_slow", kf);
    Py_DECREF(kf);
    kf = PyDict_New();
    if (!kf) return NULL;
    for (k = 0; k < NKW; k++)
        if (kw_fast[k] || kw_slow[k]) {
            PyObject *v = Py_BuildValue("(KK)", kw_fast[k], kw_slow[k]);
            PyDict_SetItemString(kf, kw_names[k], v);
            Py_XDECREF(v);
        }
    PyDict_SetItemString(d, "kernels_fast_slow", kf);
    Py_DECREF(kf);
    {
        PyObject *v;
        v = PyLong_FromUnsignedLongLong(n_calls); PyDict_SetItemString(d, "calls", v); Py_XDECREF(v);
        v = PyLong_FromLong(n_slots); PyDict_SetItemString(d, "slots", v); Py_XDECREF(v);
        v = PyLong_FromUnsignedLongLong(a_calls); PyDict_SetItemString(d, "arena_calls", v); Py_XDECREF(v);
    }
    return d;
}

static PyObject *py_set_layout(PyObject *self, PyObject *arg)
{
    g_layout = PyObject_IsTrue(arg);
    Py_RETURN_NONE;
}

static PyObject *py_set_timing(PyObject *self, PyObject *arg)
{
    g_timing = PyObject_IsTrue(arg);
    Py_RETURN_NONE;
}

/* timing() -> {"freq", "arena_ticks", "outer_ticks", "slots": [(calls, ticks, fast_calls, fast_ticks)]} */
static PyObject *py_timing(PyObject *self, PyObject *noargs)
{
    LARGE_INTEGER f;
    PyObject *l = PyList_New(n_slots), *d;
    int k;
    if (!l) return NULL;
    for (k = 0; k < n_slots; k++)
        PyList_SET_ITEM(l, k, Py_BuildValue("(KKKK)", slot_calls[k], slot_ticks[k], slot_fast[k], slot_fast_ticks[k]));
    QueryPerformanceFrequency(&f);
    d = Py_BuildValue("{s:K,s:K,s:K,s:N}", "freq", (unsigned long long)f.QuadPart, "arena_ticks", arena_ticks,
                      "outer_ticks", outer_ticks, "slots", l);
    return d;
}

/* timing_totals() -> (outer_ticks, fast_ticks, fast_calls, calls, arena_ticks, arena_calls) */
static PyObject *py_timing_totals(PyObject *self, PyObject *noargs)
{
    unsigned long long ft = 0, fc = 0, c = 0;
    int k;
    for (k = 0; k < n_slots; k++) { ft += slot_fast_ticks[k]; fc += slot_fast[k]; c += slot_calls[k]; }
    return Py_BuildValue("(KKKKKK)", outer_ticks, ft, fc, c, arena_ticks, a_calls);
}

static PyMethodDef methods[] = {
    {"kernel", py_kernel, METH_VARARGS, "kernel(name, fallback, world, world_dict) -> WorldKernel"},
    {"rng_bind", py_rng_bind, METH_VARARGS, "rng_bind(map_rng, frac_host) -> address of the CvRandom::get hook"},
    {"rng_get", py_rng_get, METH_VARARGS, "rng_get(rng, num, label) = LoggedRandom.get in C"},
    {"timing_totals", py_timing_totals, METH_NOARGS, "(outer_ticks, fast_ticks, fast_calls, calls, arena_ticks, arena_calls)"},
    {"set_layout", py_set_layout, METH_O, "set_layout(on): C layout search for multi-tile CanHaveFeature"},
    {"set_timing", py_set_timing, METH_O, "set_timing(on): QueryPerformanceCounter around dispatch / arena calls"},
    {"timing", py_timing, METH_NOARGS, "per-slot call counts and ticks (set_timing)"},
    {"arena_create", py_arena_create, METH_VARARGS, "arena_create(base, size) -> address of the lua_Alloc"},
    {"arena_info", py_arena_info, METH_NOARGS, "(base, size, top, calls)"},
    {"setup", py_setup, METH_VARARGS, "setup(api_addrs, main_L, to_py, push, err_marker)"},
    {"new_slot", py_new_slot, METH_O, "new_slot(fn) -> lua_CFunction address"},
    {"world_setup", py_world_setup, METH_VARARGS, "world_setup(world.__dict__, n, W, tables)"},
    {"fast_native", py_fast_native, METH_VARARGS, "fast_native(name, python_fallback) -> FastNative"},
    {"stats", py_stats, METH_NOARGS, "counters"},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef mod = {PyModuleDef_HEAD_INIT, "_mgfast", NULL, -1, methods};

PyMODINIT_FUNC PyInit__mgfast(void)
{
    if (PyType_Ready(&FastNativeType) < 0 || PyType_Ready(&WorldKernelType) < 0) return NULL;
    return PyModule_Create(&mod);
}
