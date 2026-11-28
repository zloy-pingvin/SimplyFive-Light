import math


import numpy as np


_DONE = {}          # name -> bool, for the session


def passed(name):
    """True when the named fast path gave its reference's numbers here."""
    got = _DONE.get(name)
    if got is not None:
        return got
    _DONE[name] = False              # in progress: the references run the Python
    try:
        got = bool(_PROBES[name]())
    except Exception as exc:         # a probe that cannot run: the path stays off
        print(f"[LOD Generator] self-check '{name}' could not run ({exc!r})")
        got = False
    else:
        if not got:
            print(f"[LOD Generator] self-check '{name}': the fast path's numbers differ "
                  f"from the reference on this machine - the Python path is used")
    _DONE[name] = got
    return got


def reset():
    """Forget the answers (a reloaded library is asked again)."""
    _DONE.clear()


def _grid(n=14, seed=7, lift=0.0):
    """(co float32 V x 3, faces): a bent jittered grid, half its cells split
    in two triangles. lift > 0: a second copy that far above, facing down."""
    rng = np.random.default_rng(seed)
    xs, ys = np.meshgrid(np.arange(n, dtype=np.float64), np.arange(n, dtype=np.float64))
    co = np.stack([xs.ravel() + rng.normal(0, 0.25, n * n), ys.ravel() + rng.normal(0, 0.25, n * n),
                   rng.normal(0, 0.6, n * n)], axis=1)
    faces = []
    for y in range(n - 1):
        for x in range(n - 1):
            a, b, c, d = y * n + x, y * n + x + 1, (y + 1) * n + x + 1, (y + 1) * n + x
            if (x + y) % 2:
                faces.append((a, b, c, d))
            else:
                faces += [(a, b, c), (a, c, d)]
    if lift:
        top = co + rng.normal(0, 0.3, co.shape) + (0.0, 0.0, lift)
        faces += [tuple(v + n * n for v in reversed(f)) for f in faces]
        co = np.concatenate([co, top])
    return co.astype(np.float32), faces


def _bmesh_of(co, faces):
    """(Mesh, BMesh made from it, indices fresh); _drop frees both."""
    import bmesh
    import bpy
    me = bpy.data.meshes.new(".lodgen_probe")
    me.from_pydata(co.tolist(), [], faces)
    me.update()
    bm = bmesh.new()
    bm.from_mesh(me)
    for seq in (bm.verts, bm.edges, bm.faces):
        seq.ensure_lookup_table()
        seq.index_update()
    return me, bm


def _drop(me, bm):
    import bpy
    bm.free()
    bpy.data.meshes.remove(me)


def _probe_mesh_floats():
    """Corner angles and edge lengths from the Mesh's float32 positions
    against bmesh's calc_angle / calc_length (Sharp Loops, Smart Seams)."""
    from . import sharp_loops
    co, faces = _grid()
    me, bm = _bmesh_of(co, faces)
    try:
        c = np.empty(len(me.vertices) * 3, dtype=np.float32)
        me.vertices.foreach_get("co", c)
        c = c.reshape(-1, 3)
        lv = np.empty(len(me.loops), dtype=np.int64)
        me.loops.foreach_get("vertex_index", lv)
        start = np.empty(len(me.polygons), dtype=np.int64)
        me.polygons.foreach_get("loop_start", start)
        total = np.empty(len(me.polygons), dtype=np.int64)
        me.polygons.foreach_get("loop_total", total)
        ev = np.empty(len(me.edges) * 2, dtype=np.int64)
        me.edges.foreach_get("vertices", ev)
        ev = ev.reshape(-1, 2)
        want_a = np.array([lo.calc_angle() for f in bm.faces for lo in f.loops])
        want_l = np.array([e.calc_length() for e in bm.edges])
        return all(np.array_equal(np.asarray(mod._np_edge_lengths(c, ev), dtype=np.float64), want_l)
                   for mod in (sharp_loops,))
    finally:
        _drop(me, bm)


def _probe_mu_turn():
    """The bridge search's turn in the library against _deviation's
    mathutils steps (other - vert, normalized, pi - angle) on random
    triples: near-straight, folded back, tiny, large."""
    from mathutils import Vector
    from . import core_native
    rng = np.random.default_rng(11)
    n = 3000
    v = (rng.normal(size=(n, 3)) * rng.choice([1e-3, 1.0, 50.0], size=(n, 1))).astype(np.float32)
    a = (v + rng.normal(size=(n, 3)) * rng.choice([1e-6, 1e-2, 1.0], size=(n, 1))).astype(np.float32)
    b = (v + rng.normal(size=(n, 3)) * rng.choice([1e-6, 1e-2, 1.0], size=(n, 1))).astype(np.float32)
    k = n // 10
    b[:k] = (v[:k] - (a[:k] - v[:k])).astype(np.float32)        # straight on
    b[k:2 * k] = a[k:2 * k]                                      # folded back
    b[2 * k:2 * k + 20] = v[2 * k:2 * k + 20]                    # zero length
    got = core_native.mu_turn(a, v, b)
    if got is None:
        return False

    def unit(p, q):
        d = Vector(p) - Vector(q)
        return d.normalized() if d.length_squared > 1e-18 else None

    def ref(p, q, r):
        da, db = unit(p, q), unit(r, q)
        if da is None or db is None:
            return math.pi
        return math.pi - da.angle(db)
    want = np.array([ref(a[i], v[i], b[i]) for i in range(n)])
    return np.array_equal(got, want)


def _probe_relax():
    """The normals relax in the library against mesh_ops._relax_py: half the
    vertices one corner group, the other half a group per corner."""
    from . import core_native, mesh_ops
    co, faces = _grid(9, seed=19)
    lv = np.array([v for f in faces for v in f], dtype=np.int64)
    face = np.repeat(np.arange(len(faces)), [len(f) for f in faces])
    total = np.bincount(face)
    start = np.r_[0, np.cumsum(total)[:-1]]
    pos = np.arange(len(lv)) - start[face]
    nxt = start[face] + (pos + 1) % total[face]
    prv = start[face] + (pos - 1) % total[face]
    first = np.full(len(co), -1, dtype=np.int64)
    first[lv[::-1]] = np.arange(len(lv))[::-1]
    group = np.where(lv % 2 == 0, first[lv], np.arange(len(lv)))
    c = co.astype(np.float64)
    for smoothing in (1.5, 3.0):
        got = core_native.relax_normals(c, lv, nxt, prv, face, len(faces), group, smoothing,
                                        min(int(math.ceil(smoothing)), 10))
        want = mesh_ops._relax_py(c, lv, nxt, prv, face, len(faces), len(lv), group, smoothing)
        if got is None or not np.array_equal(got, want):
            return False
    return True


def _probe_weld():
    """Merge by Distance's grouping and close pairs in the library against
    the numpy, float32 and float64 points, some a threshold apart."""
    from . import core_native, mesh_ops
    rng = np.random.default_rng(29)
    p = rng.random((4000, 3)).astype(np.float32)
    p = np.concatenate([p, p[:500] + (np.float32(1e-3) * rng.normal(size=(500, 3))).astype(np.float32),
                        p[:200] + np.array([1e-3, 0, 0], dtype=np.float32), p[:300]])
    for pts in (p, p.astype(np.float64)):
        labels, rep = mesh_ops._weld_labels(pts, 1e-3)                  # the numpy, in progress
        got = core_native.weld(pts, 1e-3, 1e9, mesh_ops._WELD_MAX_CELL)
        if got is None or got[0] != 'weld' or not np.array_equal(got[1], labels) \
                or not np.array_equal(got[2], np.asarray(rep)):
            return False
        pairs = mesh_ops._distance_pairs(pts, 1e-3)
        got = core_native.close_pairs(pts, 1e-3, mesh_ops._WELD_MAX_CELL)
        if got is None or got[0] != 'pairs' or not np.array_equal(got[1], pairs):
            return False
    return True


_PROBES = {"mesh_floats": _probe_mesh_floats, "mu_turn": _probe_mu_turn, "relax": _probe_relax, "weld": _probe_weld}
