"""Sharp-loop marking: the "Recalculate + Sharp Loops" normals mode.

A single dihedral-angle threshold breaks feature loops on a decimated mesh:
the angle dips below the cut mid-crease and the line falls apart. Marking
runs in stages instead - hysteresis on two angles, bridging of short gaps,
opening of 1-2 face islands, trimming of dead ends, dropping of stray
fragments, and a last pass that leaves no dead end at all: a hard edge is a
UV seam, and a seam ends on another seam or the border.

Entry point: process_object(obj, s), where s carries angle_hi (the one user
setting) and optionally angle_lo / bridge_max_steps / min_saliency, which
default to the calibrated constants. Returns per-stage counters.
"""

import heapq
import math
from types import SimpleNamespace

import bmesh
import bpy


# Calibrated constants, not UI knobs: each was swept against a hand-corrected
# reference mesh. Treat them as measurements.
WEAK_GAP = math.radians(7.0)          # weak angle = smooth angle minus this (45 -> 38, calibrated)
BRIDGE_STEPS = 3                      # longest gap a bridge fills, in edges (3 and 8 measure the same)
MIN_SALIENCY = 0.1                    # cleanup threshold on sum(angle * length) / diagonal
GROW_MAX_WEAK_RUN = 1                 # weak edges accepted in a row
GROW_MAX_TURN = math.radians(60.0)    # how far a line may turn and stay one line
GROW_STRAIGHTEST_ONLY = True          # at a junction continue into one edge only
BRIDGE_MAX_TURN = math.radians(65.0)  # per-step turn limit for a bridge
BRIDGE_TURN_WEIGHT = 2.0              # how hard a bridge avoids wiggling
BRIDGE_FLAT_WEIGHT = 3.0              # how hard it avoids crossing flat ground
BRIDGE_EXCLUDE_RADIUS = 4             # may not re-attach to its own chain closer
TWO_PASSES = True                     # bridge -> clean, twice
MIN_COMPONENT_EDGES = 2               # hard floor under the saliency test
KEEP_CLOSED_LOOPS = False             # a tiny closed loop is still noise
HARD_CORNER = math.radians(60.0)      # steeper than this survives cleanup
TINY_ISLAND_FACES = 2                 # a region this small is opened into a neighbour
CLOSE_ENDS = True                     # final stage: every dead end bridges or its spur goes
UNSPIKE = True                        # a hairpin of two sharp edges on one sliver goes along its base
HAIRPIN_ANGLE = math.radians(5)       # two sharp edges at a vertex closer than this are a sliver's hairpin
CLOSE_MAX_STEPS = 12                  # bridge length allowed in that last attempt
CLOSE_PASSES = 4                      # bridge -> cut rounds before giving up
MIN_PIECE = 4                         # no split or bridge may leave a piece smaller than this
TINY_HOLE_SPAN = 0.06                 # a border loop shorter than this x diagonal is a crack, not an edge
STRIP_TEXELS = 4.0                    # an island narrower than this many texels joins a neighbour (gone by mip 2)
PACK_FILL = 0.6                       # share of the texture islands fill once packed (xatlas, Blender: 0.5-0.7)
MERGE_FOLD = math.radians(120.0)      # never merge across a fold steeper than this (a folded pair would close up)

BIG = 1.0e30


# ---------------------------------------------------------------- geometry --

def _edge_angles(bm):
    """Dihedral angle per edge, indexed by edge.index. Border and non-manifold
    edges get 0.0 - they are handled as anchors, not as angle features.
    bmesh's own angle: a float32 copy on the Mesh's face normals was an ulp
    off on half of scan's edges, and the angle feeds thresholds."""
    if FAST_GRAPH and _ANGLES[0] is bm:
        return list(_ANGLES[1])     # unspike raises entries in place
    angles = [0.0] * len(bm.edges)
    if FAST_GRAPH:
        edges = bm.edges
        for i in _edges_with(bm, 2):
            angles[i] = edges[i].calc_face_angle(0.0)
        _ANGLES[0], _ANGLES[1] = bm, list(angles)
        return angles
    for e in bm.edges:
        if len(e.link_faces) == 2:
            angles[e.index] = e.calc_face_angle(0.0)
    return angles


def _edges_with(bm, faces=None):
    """Edge indices (ascending) with that many faces, or with any other count
    than two when faces is None - from _links_for's table, not link_faces."""
    import numpy as np
    count = np.diff(_links_for(bm)[0])
    return np.flatnonzero(count == faces if faces is not None else count != 2).tolist()


def _dir(edge, vert):
    d = edge.other_vert(vert).co - vert.co
    return d.normalized() if d.length_squared > 1e-18 else None


def _deviation(edge_a, edge_b, vert):
    """How much the chain turns when it passes from edge_a to edge_b through
    vert: 0.0 = perfectly straight continuation, pi = folds back on itself."""
    da = _dir(edge_a, vert)
    db = _dir(edge_b, vert)
    if da is None or db is None:
        return math.pi
    return math.pi - da.angle(db)


def _tiny_holes(bm, diag):
    """Edges of border or non-manifold runs shorter than TINY_HOLE_SPAN x
    diagonal: the cracks, pinholes and flaps a scan LOD is full of, not
    edges of the surface. Grouped by shared vertices, so a pinhole and the
    three-face edges of its flap count as one run."""
    if FAST_GRAPH:
        edges = bm.edges
        border = [edges[i] for i in _edges_with(bm)]
    else:
        border = [e for e in bm.edges if len(e.link_faces) != 2]
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for e in border:
        a, b = (v.index for v in e.verts)
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    length = {}
    for e in border:
        r = find(e.verts[0].index)
        length[r] = length.get(r, 0.0) + e.calc_length()
    limit = TINY_HOLE_SPAN * diag
    return {e.index for e in border if length[find(e.verts[0].index)] < limit}


def _anchor_verts(bm, diag=0.0):
    """Vertices where a sharp chain is allowed to simply end: mesh border and
    non-manifold junctions. Shading is already discontinuous there. A crack
    or pinhole (a tiny border loop) does not count."""
    holes = _tiny_holes(bm, diag) if diag > 0.0 else set()
    # A crack is a pinhole with a flap: its vertices carry a one-face edge
    # and a three-face edge. Neither makes a place to end a line.
    hole_verts = {v.index for ei in holes for v in bm.edges[ei].verts}
    anchors = set()
    edges = bm.edges
    for e in ([edges[i] for i in _edges_with(bm)] if FAST_GRAPH else bm.edges):
        if (FAST_GRAPH or len(e.link_faces) != 2) and e.index not in holes:
            for v in e.verts:
                if v.index not in hole_verts:
                    anchors.add(v.index)
    return anchors


# One BMesh's dihedral angles, read once per process_object (reset at its end)
_ANGLES = [None, None]
_CO = [None, None]          # one BMesh's vertex positions (float32), from its Mesh
# One BMesh's edge -> (v0, v1) as an array, read once per process_object
# (reset at its end; from the Mesh when the bmesh was made from it).
_EDGE_VERTS = [None, None]
FAST_GRAPH = True       # _valence / _components on arrays (stands turn it off to compare)


def _edge_verts(bm):
    if _EDGE_VERTS[0] is not bm:
        import numpy as np
        ev = np.fromiter((v.index for e in bm.edges for v in e.verts), dtype=np.int64,
                         count=2 * len(bm.edges)).reshape(-1, 2)
        _EDGE_VERTS[0], _EDGE_VERTS[1] = bm, ev
    return _EDGE_VERTS[1]


def _prime_edge_verts(bm, me):
    """_edge_verts from the Mesh the bmesh was just made from (from_mesh
    keeps edge order and each edge's vertex order): foreach_get, not a
    Python walk over the bmesh's edges."""
    try:
        import numpy as np
    except ImportError:
        return
    if len(me.edges) != len(bm.edges):
        return
    ev = np.empty(len(me.edges) * 2, dtype=np.int64)
    me.edges.foreach_get("vertices", ev)
    _EDGE_VERTS[0], _EDGE_VERTS[1] = bm, ev.reshape(-1, 2)
    if len(me.vertices) == len(bm.verts):
        co = np.empty(len(me.vertices) * 3, dtype=np.float32)
        me.vertices.foreach_get("co", co)
        _CO[0], _CO[1] = bm, co.reshape(-1, 3)


def _edge_lengths(bm):
    """calc_length per edge, as a list by edge index. From the Mesh's
    float32 positions when primed: Blender's len_v3v3 in the same float32
    steps, equal on every testdata edge (4.2, 5.2); else bmesh's own."""
    if FAST_GRAPH and _CO[0] is bm and _EDGE_VERTS[0] is bm and _probe("mesh_floats"):
        return _np_edge_lengths(_CO[1], _EDGE_VERTS[1]).tolist()
    return [e.calc_length() for e in bm.edges]


def _np_edge_lengths(co, ev):
    """calc_length per edge from float32 positions: len_v3v3's float32 steps."""
    import numpy as np
    d = co[ev[:, 0]] - co[ev[:, 1]]
    return np.sqrt((d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1]) + d[:, 2] * d[:, 2]).astype(np.float64)


def _probe(name):
    """native_probe's answer for a fast path copying another's arithmetic."""
    from . import native_probe
    return native_probe.passed(name)


def _in_order(flat):
    """flat's distinct values in order of first appearance (as a dict fills)."""
    import numpy as np
    uniq, first = np.unique(flat, return_index=True)
    return uniq[np.argsort(first, kind='stable')]


def _valence(bm, sharp):
    """Sharp-edge count per vertex - the degree in the sharp-edge graph.
    Keys in the order the loop below fills them (callers walk the dict)."""
    if FAST_GRAPH:
        try:
            import numpy as np
        except ImportError:
            np = None
        if np is not None:
            if not sharp:
                return {}
            ev = _edge_verts(bm)
            flat = ev[np.fromiter(sharp, dtype=np.int64, count=len(sharp))].ravel()
            keys = _in_order(flat)
            counts = np.bincount(flat)[keys]
            return dict(zip(keys.tolist(), counts.tolist()))
    val = {}
    for ei in sharp:
        for v in bm.edges[ei].verts:
            val[v.index] = val.get(v.index, 0) + 1
    return val


def _components(bm, sharp):
    """Connected components of the sharp-edge graph. Returns (root -> edge list,
    vertex -> root), both in the order the loops below fill them. On arrays
    with the library's union-find (the same unions, so the same roots)."""
    if FAST_GRAPH:
        got = _components_fast(bm, sharp)
        if got is not None:
            return got
    parent = {}

    def find(x):
        root = x
        while parent.setdefault(root, root) != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    for ei in sharp:
        a, b = (v.index for v in bm.edges[ei].verts)
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    groups, root_of = {}, {}
    for ei in sharp:
        root = find(bm.edges[ei].verts[0].index)
        groups.setdefault(root, []).append(ei)
        for v in bm.edges[ei].verts:
            root_of[v.index] = root
    return groups, root_of


def _components_fast(bm, sharp):
    try:
        import numpy as np
        from . import core_native
    except ImportError:
        return None
    if not sharp:
        return {}, {}
    ev = _edge_verts(bm)
    es = np.fromiter(sharp, dtype=np.int64, count=len(sharp))
    a, b = ev[es, 0], ev[es, 1]
    root = core_native.union_pairs(len(bm.verts), a, b)
    if root is None:
        return None
    er = root[a]
    keys = _in_order(er)
    order = np.argsort(er, kind='stable')
    sorted_r = er[order]
    starts = np.searchsorted(sorted_r, keys)
    ends = np.searchsorted(sorted_r, keys, side='right')
    flat_e = es[order].tolist()
    groups = {r: flat_e[i:j] for r, i, j in zip(keys.tolist(), starts.tolist(), ends.tolist())}
    verts = _in_order(ev[es].ravel())
    root_of = dict(zip(verts.tolist(), root[verts].tolist()))
    return groups, root_of


# --------------------------------------------------------------- stage 1-2 --

def mark_hysteresis(bm, angles, s):
    """Two-threshold marking. Seeds are edges above angle_hi; from a seed the
    chain walks into edges above angle_lo while it keeps going roughly straight,
    so a weak edge is only accepted as part of an established line. angle_lo ==
    angle_hi turns growth off by itself: nothing qualifies as weak that is not
    already a seed."""
    sharp = set()
    stack = []
    for e in bm.edges:
        if angles[e.index] >= s.angle_hi:
            sharp.add(e.index)
            stack.append((e.index, 0))  # (edge, weak edges accepted in a row)

    max_turn = max(GROW_MAX_TURN, 1e-4)
    while stack:
        ei, run = stack.pop()
        e = bm.edges[ei]
        for v in e.verts:
            best = None
            for o in v.link_edges:
                if o.index in sharp or angles[o.index] < s.angle_lo:
                    continue
                dev = _deviation(e, o, v)
                if dev > max_turn:
                    continue
                # A weak run bridges a dip in a strong line, and a dip is short.
                # Uncapped, a chain crawls through weak edges indefinitely - on a
                # scan that is half the mesh.
                next_run = 0 if angles[o.index] >= s.angle_hi else run + 1
                if next_run > GROW_MAX_WEAK_RUN:
                    continue
                if not GROW_STRAIGHTEST_ONLY:
                    sharp.add(o.index)
                    stack.append((o.index, next_run))
                elif best is None or dev < best[0]:
                    best = (dev, o.index, next_run)
            if best is not None:
                sharp.add(best[1])
                stack.append((best[1], best[2]))
    return sharp


def _sharp_neighborhood(bm, start_v, sharp, radius):
    """Vertices within `radius` sharp-edge steps of start_v. A bridge must not
    'close' onto its own chain right where it started."""
    if FAST_GRAPH:
        at, eids, fars = _vertex_edge_lists(bm)
        seen = {start_v.index}
        frontier = [start_v.index]
        for _ in range(max(radius, 0)):
            nxt = []
            for v in frontier:
                for k in range(at[v], at[v + 1]):
                    if eids[k] not in sharp:
                        continue
                    w = fars[k]
                    if w not in seen:
                        seen.add(w)
                        nxt.append(w)
            if not nxt:
                break
            frontier = nxt
        return seen
    seen = {start_v.index}
    frontier = [start_v]
    for _ in range(max(radius, 0)):
        nxt = []
        for v in frontier:
            for e in v.link_edges:
                if e.index not in sharp:
                    continue
                w = e.other_vert(v)
                if w.index not in seen:
                    seen.add(w.index)
                    nxt.append(w)
        if not nxt:
            break
        frontier = nxt
    return seen


def _search_bridge(bm, start_v, in_edge, sharp, val, anchors, bridgeable, strength, s,
                   avoid=frozenset()):
    """Bounded Dijkstra from a dead end back to the sharp network. State is
    (vertex, arrival edge), since step cost = 1 + turn penalty + flat-edge
    penalty depends on the arrival direction. Returns (path, cost, target) for
    the cheapest target, or None; the caller decides acceptance. In the
    library when it has it (_search_bridge_native): the same answer."""
    ctx = _BRIDGE[0]
    # the pass's context answers only the searches over what it was built
    # from: the same sets, not equal ones
    if FAST_GRAPH and ctx is not None and all(a is b for a, b in zip(
            ctx[1:], (sharp, strength, val, anchors, bridgeable))):
        got = ctx[0].search(start_v.index, in_edge.index, in_edge.other_vert(start_v).index,
                            _sharp_neighborhood(bm, start_v, sharp, BRIDGE_EXCLUDE_RADIUS), avoid,
                            max(BRIDGE_MAX_TURN, 1e-4), max(s.angle_lo, 1e-6), BRIDGE_TURN_WEIGHT,
                            BRIDGE_FLAT_WEIGHT, s.bridge_max_steps, BIG)
        if got is not NotImplemented:
            return got
    near = _sharp_neighborhood(bm, start_v, sharp, BRIDGE_EXCLUDE_RADIUS)
    max_turn = max(BRIDGE_MAX_TURN, 1e-4)
    ref = max(s.angle_lo, 1e-6)

    start = (start_v.index, in_edge.index)
    heap = [(0.0, 0, start_v.index, in_edge.index)]
    best = {start: 0.0}
    prev = {}

    while heap:
        cost, steps, vi, ei = heapq.heappop(heap)
        key = (vi, ei)
        if cost > best.get(key, BIG) + 1e-9:
            continue
        # Arrival: another dead end (close along the graph = the two ends of
        # one broken loop), any other sharp vertex outside the neighbourhood
        # so a chain cannot fold back onto itself, or the mesh border.
        deg = val.get(vi, 0)
        if steps > 0 and vi != start_v.index and vi not in avoid and (
                vi in anchors
                or (vi in bridgeable and (deg == 1 or vi not in near))):
            path = []
            walk = key
            while walk in prev:
                path.append(walk[1])
                walk = prev[walk]
            return path, cost, vi
        if steps >= s.bridge_max_steps:
            continue

        v = bm.verts[vi]
        e = bm.edges[ei]
        for o in v.link_edges:
            if o.index == ei or o.index in sharp:
                continue
            dev = _deviation(e, o, v)
            if dev > max_turn:
                continue
            step = (1.0
                    + BRIDGE_TURN_WEIGHT * (dev / max_turn)
                    + BRIDGE_FLAT_WEIGHT * (1.0 - min(strength[o.index] / ref, 1.0)))
            nkey = (o.other_vert(v).index, o.index)
            ncost = cost + step
            if ncost < best.get(nkey, BIG) - 1e-9:
                best[nkey] = ncost
                prev[nkey] = key
                heapq.heappush(heap, (ncost, steps + 1, nkey[0], o.index))
    return None


_VERT_EDGES = [None, None, None]   # one BMesh: [bm, (start, edge, far) arrays, the same as lists]
_BRIDGE = [None]                   # bridge_gaps' pass: (context, the inputs it was built from) while it runs


def _vertex_edge_arrays(bm):
    """(start, edge, far) int32: vertex v's edges are edge[start[v]:start[v + 1]],
    their far ends far[...] - from _edge_verts, once per bmesh. The order
    differs from link_edges'; nothing that reads it depends on that."""
    if _VERT_EDGES[0] is not bm:
        import numpy as np
        ev = _edge_verts(bm)
        ne, nv = len(ev), len(bm.verts)
        src = np.concatenate([ev[:, 0], ev[:, 1]])
        far = np.concatenate([ev[:, 1], ev[:, 0]])
        eid = np.concatenate([np.arange(ne), np.arange(ne)])
        order = None
        try:        # the same stable order, by counting in the library
            from . import core_native
            order = core_native.stable_order(src, nv)
        except ImportError:
            pass
        if order is None:
            order = np.argsort(src, kind='stable')
        start = np.zeros(nv + 1, dtype=np.int64)
        start[1:] = np.cumsum(np.bincount(src, minlength=nv))
        _VERT_EDGES[0], _VERT_EDGES[2] = bm, None
        _VERT_EDGES[1] = (start.astype(np.int32), eid[order].astype(np.int32), far[order].astype(np.int32))
    return _VERT_EDGES[1]


def _vertex_edge_lists(bm):
    """_vertex_edge_arrays as Python lists (the neighbourhood walk)."""
    arrays = _vertex_edge_arrays(bm)
    if _VERT_EDGES[2] is None:
        _VERT_EDGES[2] = tuple(a.tolist() for a in arrays)
    return _VERT_EDGES[2]


def _bridge_context(bm, sharp, val, anchors, bridgeable, strength, barred):
    """What bridge_gaps' searches share, handed to the library once per pass
    (core_native.BridgeContext), or None without it (or where its turn
    rounds unlike mathutils: native_probe)."""
    try:
        import numpy as np
        from . import core_native
    except ImportError:
        return None
    if not core_native.tools_available() or not _probe("mu_turn"):
        return None
    start, edge, far = _vertex_edge_arrays(bm)
    nv, ne = len(bm.verts), len(bm.edges)
    if _CO[0] is bm:
        co = _CO[1]
    else:
        co = np.array([v.co[:] for v in bm.verts], dtype=np.float32)
    blocked = np.zeros(ne, dtype=np.uint8)
    for group in (sharp, barred):
        if group:
            blocked[np.fromiter(group, dtype=np.int64, count=len(group))] = 1
    flags = np.zeros(nv, dtype=np.uint8)
    if anchors:
        flags[np.fromiter(anchors, dtype=np.int64, count=len(anchors))] |= 1
    if bridgeable:
        flags[np.fromiter(bridgeable, dtype=np.int64, count=len(bridgeable))] |= 2
    deg = np.zeros(nv, dtype=np.int32)
    if val:
        deg[np.fromiter(val.keys(), dtype=np.int64, count=len(val))] = np.fromiter(
            val.values(), dtype=np.int64, count=len(val))
    return core_native.BridgeContext.build(start, edge, far, co, blocked,
                                           np.asarray(strength, dtype=np.float64), flags, deg)


def _sliver(bm, walls, ei, cap, extra=frozenset()):
    """True if one side of edge ei is walled in with fewer than `cap` faces:
    the piece a bridge or a cut would shave off. `extra` is the candidate
    path, kept apart so the sharp set is never copied per attempt."""
    for f in bm.edges[ei].link_faces:
        if f is None:
            continue
        seen, stack = {f.index}, [f.index]
        while stack and len(seen) < cap:
            fi = stack.pop()
            for e in bm.faces[fi].edges:
                if e.index in walls or e.index in extra:
                    continue
                for g in e.link_faces:
                    if g.index not in seen:
                        seen.add(g.index)
                        stack.append(g.index)
        if len(seen) < cap:
            return True
    return False


def bridge_gaps(bm, sharp, strength, anchors, s, diag, any_fragment=False):
    """Reconnect fragments as a minimum spanning forest (Kruskal), not
    greedily: every dead end proposes its cheapest connection, proposals are
    taken in cost order, and union-find drops the ones whose fragments are
    already joined. Greedy order welded pairs a cheaper proposal would have
    joined, and stacked parallel bridges. Closing a loop - both ends in the
    same fragment - is accepted anyway."""
    val = _valence(bm, sharp)
    groups, root_of = _components(bm, sharp)
    # Fragments too faint to be a feature line take no part in bridging, as
    # source or as target: a bridge welding noise onto a real loop makes it
    # immune to Trim (no longer a dead end) and Despeckle (no longer small).
    # The closing stage lifts that: whatever fails to connect is cut anyway.
    salient = {root for root, edges in groups.items()
               if any_fragment or not _is_weak(bm, edges, strength, s, diag)}
    bridgeable = {vi for vi, root in root_of.items() if root in salient}

    # sharp, val, anchors, bridgeable and strength stay fixed until the
    # proposals are taken: the searches share one library context
    ctx = (_bridge_context(bm, sharp, val, anchors, bridgeable, strength, ())
           if FAST_GRAPH else None)
    _BRIDGE[0] = None if ctx is None else (ctx, sharp, strength, val, anchors, bridgeable)
    try:
        proposals = _bridge_proposals(bm, sharp, val, anchors, bridgeable, strength, s)
    finally:
        _BRIDGE[0] = None
        if ctx is not None:
            ctx.free()
    proposals.sort(key=lambda p: (p[0], p[1]))
    return _take_bridges(bm, sharp, val, root_of, proposals)


def _bridge_proposals(bm, sharp, val, anchors, bridgeable, strength, s):
    """bridge_gaps' proposals: every dead end's cheapest connection."""
    proposals = []
    for vi in sorted(v for v, c in val.items() if c == 1):
        if vi in anchors or vi not in bridgeable:
            continue
        v = bm.verts[vi]
        in_edge = next((e for e in v.link_edges if e.index in sharp), None)
        if in_edge is None:
            continue
        # A bridge that lassos one or two faces makes an island, not a
        # line: that target is dropped and the next one tried.
        avoid = set()
        for _ in range(4):
            found = _search_bridge(bm, v, in_edge, sharp, val, anchors, bridgeable, strength, s,
                                   frozenset(avoid))
            if not found:
                break
            path, cost, target = found
            path_set = frozenset(path)
            if any(_sliver(bm, sharp, ei, MIN_PIECE, path_set) for ei in path):
                avoid.add(target)
                continue
            proposals.append((cost, vi, target, path))
            break
    return proposals


def _take_bridges(bm, sharp, val, root_of, proposals):
    """bridge_gaps' Kruskal over the sorted proposals: the bridges added."""
    parent = {}

    def find(x):
        root = x
        while parent.setdefault(root, root) != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    added = set()
    for cost, vi, target, path in proposals:
        if val.get(vi, 0) != 1:      # an accepted bridge already closed this end
            continue
        root_a = root_of.get(vi)
        root_b = root_of.get(target)
        if root_b is not None and root_a != root_b:
            if find(root_a) == find(root_b):
                continue             # these two fragments are joined already
            parent[find(root_a)] = find(root_b)
        for ei in path:
            if ei in sharp:
                continue
            sharp.add(ei)
            added.add(ei)
            for w in bm.edges[ei].verts:
                val[w.index] = val.get(w.index, 0) + 1
    return added


# --------------------------------------------------------------- stage 3-4 --

WALK_CAP = 64  # a branch this long is never "short" under any threshold


def saliency(bm, edge_indices, strength, diag):
    """S = sum(angle_i * length_i) / bbox_diagonal, in radians. A line
    integral, so independent of mesh density; the diagonal makes it
    independent of object scale."""
    if diag <= 0.0:
        return 0.0
    total = 0.0
    for ei in edge_indices:
        total += strength[ei] * bm.edges[ei].calc_length()
    return total / diag


def _is_weak(bm, edge_indices, strength, s, diag):
    """Too faint to be a real feature line. The edge count is only a hard floor
    for degenerate cases - saliency is what actually decides."""
    if len(edge_indices) < MIN_COMPONENT_EDGES:
        return True
    return saliency(bm, edge_indices, strength, diag) < s.min_saliency


def _walk_spur(bm, start_vi, sharp, val, anchors):
    """From a dead-end vertex, follow the chain until it stops being a chain.
    Returns the edges walked if it ends in a junction or the mesh border, i.e.
    if it is a branch. Returns None past WALK_CAP, or if it turns out to be a
    standalone open chain - that is a whole component, Despeckle's call."""
    path = []
    v = bm.verts[start_vi]
    edge = next((e for e in v.link_edges if e.index in sharp), None)
    while edge is not None:
        if len(path) >= WALK_CAP:
            return None
        path.append(edge.index)
        w = edge.other_vert(v)
        deg = val.get(w.index, 0)
        # A branch that dies on the border is still a branch. It used to be kept
        # unconditionally, which is why stubs around holes survived every pass.
        if deg >= 3 or w.index in anchors:
            return path
        if deg <= 1:
            return None
        v = w
        edge = next((e for e in v.link_edges
                     if e.index in sharp and e.index != path[-1]), None)
    return None


def trim_tails(bm, sharp, anchors, s, strength, diag, protected=frozenset()):
    """Erode branches hanging off a junction that are not salient enough.
    Closed loops have no dead ends and survive; a standalone open chain is
    Despeckle's call. Repeats while removals appear - one cut can expose the
    next. Protected edges are never removed."""
    removed = set()
    for _ in range(8):
        val = _valence(bm, sharp)
        # Both branches of a junction can look like a spur. Cutting the
        # shortest first keeps the line: the junction then becomes a plain
        # chain vertex and the longer branch no longer walks as a spur.
        cands = []
        for vi, c in val.items():
            if c != 1:
                continue
            path = _walk_spur(bm, vi, sharp, val, anchors)
            if (path and _is_weak(bm, path, strength, s, diag)
                    and not any(ei in protected for ei in path)):
                cands.append((len(path), vi))
        cands.sort()

        pass_removed = set()
        for _, vi in cands:
            if val.get(vi, 0) != 1:  # a previous cut in this pass ate it
                continue
            path = _walk_spur(bm, vi, sharp, val, anchors)
            if (not path or not _is_weak(bm, path, strength, s, diag)
                    or any(ei in protected for ei in path)):
                continue
            for ei in path:
                sharp.discard(ei)
                for w in bm.edges[ei].verts:
                    val[w.index] = val.get(w.index, 0) - 1
            pass_removed.update(path)
        if not pass_removed:
            break
        removed.update(pass_removed)
    return removed


def despeckle(bm, sharp, s, strength, diag, protected=frozenset()):
    """Drop whole connected components below the saliency threshold - the 5-7
    vertex fragments. A component holding a protected edge survives."""
    groups, _ = _components(bm, sharp)
    val = _valence(bm, sharp)
    removed = set()
    for edges in groups.values():
        if not _is_weak(bm, edges, strength, s, diag):
            continue
        if any(ei in protected for ei in edges):
            continue
        if KEEP_CLOSED_LOOPS:
            verts = {v.index for ei in edges for v in bm.edges[ei].verts}
            if all(val.get(vi, 0) >= 2 for vi in verts):
                continue
        removed.update(edges)
    sharp.difference_update(removed)
    return removed


# One BMesh's edge -> faces table as arrays (link_faces order), read once per
# process_object (reset at its end): _face_regions' native union-find reads it.
_LINKS = [None, None]
NATIVE_REGIONS = True      # _face_regions' union-find in the library (stands turn it off)


def _links_for(bm):
    if _LINKS[0] is not bm:
        import numpy as np
        ef, efs = [], [0]
        for e in bm.edges:
            ef.extend(g.index for g in e.link_faces)
            efs.append(len(ef))
        _LINKS[0], _LINKS[1] = bm, (np.array(efs, dtype=np.int32), np.array(ef, dtype=np.int32))
    return _LINKS[1]


def _prime_links(bm, me):
    """_links_for from the Mesh the bmesh was just made from, in link_faces
    order for every edge (_mesh_links' rule: fk first, then f0 < f1 < ...).
    foreach_get, not a Python walk over link_faces (hellga: 3.6 s)."""
    try:
        import numpy as np  # noqa: F401  (standalone: no numpy, no priming)
    except ImportError:
        return
    if len(me.edges) != len(bm.edges) or len(me.polygons) != len(bm.faces):
        return
    _LINKS[0], _LINKS[1] = bm, _mesh_links(me)


def _mesh_links(me):
    """The edge -> faces table in bmesh's link_faces order, from the Mesh a
    bmesh was just made from: from_mesh appends each face's loops to its
    edges' radial cycles in face order, the newest first, so an edge of faces
    f0 < f1 < ... < fk lists fk, f0, f1, ... (every edge of every testdata
    model, 3+ face edges too, 4.2 and 5.2)."""
    import numpy as np
    nf, ne = len(me.polygons), len(me.edges)
    le = np.empty(len(me.loops), dtype=np.int64)
    me.loops.foreach_get("edge_index", le)
    total = np.empty(nf, dtype=np.int64)
    me.polygons.foreach_get("loop_total", total)
    face = np.repeat(np.arange(nf, dtype=np.int64), total)
    # loops run face by face, so a stable sort by edge alone keeps each
    # edge's faces ascending: by counting in the library when it is there
    order = None
    try:
        from . import core_native
        order = core_native.stable_order(le, ne)
    except ImportError:
        pass
    if order is None:
        order = np.argsort(le * nf + face, kind='stable')
    asc = face[order]
    efs = np.zeros(ne + 1, dtype=np.int64)
    efs[1:] = np.cumsum(np.bincount(le, minlength=ne))
    ef = np.empty_like(asc)
    ef[1:] = asc[:-1]
    start, end = efs[:-1], efs[1:]
    has = end > start
    ef[start[has]] = asc[end[has] - 1]
    return efs.astype(np.int32), ef.astype(np.int32)



def _face_regions(bm, sharp):
    """Faces grouped by walking across non-sharp edges: the islands the marks
    would cut. Returns region id -> face list, ids in order of their lowest
    face. The union-find in the library when it has it (hellga's three LODs:
    22 s in Python): the same roots, link_faces read in the same order."""
    if NATIVE_REGIONS:
        try:        # standalone (selftest.py): no package, no library
            from . import core_native
            import numpy as np
        except ImportError:
            core_native = None
        if core_native is not None:
            efs, ef = _links_for(bm)
            cut = np.zeros(len(efs) - 1, dtype=np.uint8)
            if sharp:
                cut[np.fromiter(sharp, dtype=np.int64, count=len(sharp))] = 1
            roots = core_native.face_regions(len(bm.faces), efs, ef, cut)
            if roots is not None:
                regions = {}
                for fi, r in enumerate(roots.tolist()):
                    regions.setdefault(r, []).append(fi)
                return regions
    parent = list(range(len(bm.faces)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for e in bm.edges:
        if e.index in sharp or len(e.link_faces) != 2:
            continue
        a, b = (f.index for f in e.link_faces)
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    regions = {}
    for f in bm.faces:
        regions.setdefault(find(f.index), []).append(f.index)
    return regions


def _island_borders_py(bm, regions, elen, perim, border):
    """merge_narrow_islands' perimeters and borders: every edge in index
    order, a border or non-manifold edge adding to each region it touches."""
    owner = {fi: r for r, fs in regions.items() for fi in fs}
    for e in bm.edges:
        lf = e.link_faces
        if len(lf) != 2:
            for f in lf:
                perim[owner[f.index]] += elen[e.index]
            continue
        a, b = owner[lf[0].index], owner[lf[1].index]
        if a == b:
            continue
        perim[a] += elen[e.index]
        perim[b] += elen[e.index]
        border[a].setdefault(b, []).append(e.index)
        border[b].setdefault(a, []).append(e.index)


def _island_borders(bm, regions, elen, perim, border):
    """_island_borders_py on the edge -> faces table: numpy picks the edges
    that add anything (not two faces, or two regions), the same loop runs on
    those alone in index order, so every sum adds in the same order."""
    import numpy as np
    efs, ef = _links_for(bm)
    own = np.empty(len(bm.faces), dtype=np.int64)
    for r, fs in regions.items():
        own[fs] = r
    count = np.diff(efs)
    two = np.flatnonzero(count == 2)
    pick = count != 2
    pick[two] = own[ef[efs[two]]] != own[ef[efs[two] + 1]]
    efs_l, ef_l, own_l = efs.tolist(), ef.tolist(), own.tolist()
    for i in np.flatnonzero(pick).tolist():
        s0, s1 = efs_l[i], efs_l[i + 1]
        if s1 - s0 != 2:
            for k in range(s0, s1):
                perim[own_l[ef_l[k]]] += elen[i]
            continue
        a, b = own_l[ef_l[s0]], own_l[ef_l[s0 + 1]]
        perim[a] += elen[i]
        perim[b] += elen[i]
        border[a].setdefault(b, []).append(i)
        border[b].setdefault(a, []).append(i)


def merge_narrow_islands(bm, seams, sharp, texture_size, keep=frozenset(), anchors=frozenset(),
                         area_scale=1.0):
    """An island narrower than STRIP_TEXELS texels at the level's texture
    size joins the neighbour it shares the longest border with; the hard
    edges on that border go too, so hard edge => seam still holds. Texel =
    side of one texel on the model if the whole surface filled PACK_FILL of
    a texture_size^2 map; width = area / half the perimeter (a strip's
    width). The map covers this mesh's area x `area_scale` (a part made
    together shares it with the whole asset). Seams in `keep` (the mesh's
    own marks, the original's routed seams, inherited hard edges) are never
    removed, nor a border folding
    past MERGE_FOLD (the two halves of a folded pair would become one
    island with no border, which no unwrapper takes), nor a border whose
    removal leaves an end with a single seam. Islands are read once, then
    kept up to date as they merge. Returns islands merged."""
    if texture_size <= 0:
        return 0
    area_f = [f.calc_area() for f in bm.faces]
    total = sum(area_f)
    if total <= 0.0:
        return 0
    limit = STRIP_TEXELS * math.sqrt(total * max(area_scale, 1.0)
                                     / (texture_size * texture_size * PACK_FILL))
    elen = _edge_lengths(bm)
    dihedral = _edge_angles(bm)
    regions = _face_regions(bm, seams)
    area = {r: sum(area_f[fi] for fi in fs) for r, fs in regions.items()}
    perim = dict.fromkeys(regions, 0.0)
    border = {r: {} for r in regions}
    if FAST_GRAPH:
        _island_borders(bm, regions, elen, perim, border)
    else:
        _island_borders_py(bm, regions, elen, perim, border)
    val = _valence(bm, seams)
    hval = _valence(bm, sharp)
    gone = set()
    heap = [(area[r], r) for r in regions]
    heapq.heapify(heap)
    merged = 0
    while heap:
        ar, r = heapq.heappop(heap)
        if r in gone or ar != area[r] or perim[r] <= 0.0:
            continue
        if area[r] / (0.5 * perim[r]) >= limit:
            continue
        target, run = None, None
        for nb, es in sorted(border[r].items(), key=lambda kv: -sum(elen[i] for i in kv[1])):
            if any(i in keep or dihedral[i] > MERGE_FOLD for i in es):
                continue
            drop, hdrop = {}, {}
            for ei in es:
                for v in bm.edges[ei].verts:
                    drop[v.index] = drop.get(v.index, 0) + 1
                    if ei in sharp:
                        hdrop[v.index] = hdrop.get(v.index, 0) + 1
            if any(val.get(vi, 0) - n == 1 and vi not in anchors for vi, n in drop.items()):
                continue
            # A hard edge must not dead-end either: a routed seam can keep the
            # seam graph closed at a vertex where the hard line stops.
            if any(hval.get(vi, 0) - n == 1 and vi not in anchors for vi, n in hdrop.items()):
                continue
            target, run = nb, es
            for vi, n in drop.items():
                val[vi] = val.get(vi, 0) - n
            for vi, n in hdrop.items():
                hval[vi] = hval.get(vi, 0) - n
            break
        if target is None:
            continue
        run_len = sum(elen[i] for i in run)
        for ei in run:
            seams.discard(ei)
            sharp.discard(ei)
        # r now belongs to target: its other borders become target's
        for nb, es in border.pop(r).items():
            if nb == target:
                continue
            border[target].setdefault(nb, []).extend(es)
            border[nb].setdefault(target, []).extend(border[nb].pop(r))
        border[target].pop(r, None)
        area[target] += area[r]
        perim[target] += perim[r] - 2.0 * run_len
        gone.add(r)
        merged += 1
        heapq.heappush(heap, (area[target], target))
    return merged


def merge_tiny_islands(bm, sharp, strength, max_faces, limit, protected=frozenset()):
    """A region of at most `max_faces` faces is an island too small to be
    one: open it into a neighbour across its flattest boundary edge, if that
    edge is below `limit` (a weak or bridged edge, never a seed) and both its
    ends keep two sharp edges, so no dead end is created. A boundary that
    touches nothing else is left alone. One edge per region per call; the
    caller's passes repeat it."""
    removed = set()
    val = _valence(bm, sharp)
    for faces in _face_regions(bm, sharp).values():
        if len(faces) > max_faces:
            continue
        inside = set(faces)
        cands = []
        for fi in faces:
            for e in bm.faces[fi].edges:
                if e.index not in sharp or e.index in protected or strength[e.index] >= limit:
                    continue
                if len(e.link_faces) != 2 or all(f.index in inside for f in e.link_faces):
                    continue
                if all(val.get(v.index, 0) >= 3 for v in e.verts):
                    cands.append(e.index)
        if not cands:
            continue
        ei = min(cands, key=lambda i: strength[i])
        sharp.discard(ei)
        removed.add(ei)
        for v in bm.edges[ei].verts:
            val[v.index] -= 1
    return removed


def unspike(bm, sharp, strength, inherited=frozenset()):
    """A vertex with exactly two sharp edges that share one face and run
    within HAIRPIN_ANGLE of each other is the tip of a sliver: the line goes
    out to the tip and back along the twin edge, which reads as a dead end.
    Both edges go and the face's third edge carries the line instead.
    Returns (removed, added)."""
    removed, added = set(), set()
    val = _valence(bm, sharp)
    for vi, c in list(val.items()):
        if c != 2:
            continue
        v = bm.verts[vi]
        es = [e for e in v.link_edges if e.index in sharp]
        if len(es) != 2 or any(e.index in inherited for e in es):
            continue
        da, db = _dir(es[0], v), _dir(es[1], v)
        if da is None or db is None or da.angle(db) > HAIRPIN_ANGLE:
            continue
        shared = set(f.index for f in es[0].link_faces) & set(f.index for f in es[1].link_faces)
        if not shared:
            continue
        f = bm.faces[next(iter(shared))]
        if len(f.edges) != 3:
            continue
        base = next((e for e in f.edges if e not in es), None)
        if base is None:
            continue
        for e in es:
            sharp.discard(e.index)
            removed.add(e.index)
        if base.index not in sharp:
            sharp.add(base.index)
            added.add(base.index)
        strength[base.index] = max(strength[base.index], strength[es[0].index], strength[es[1].index])
        for e in es:
            for w in e.verts:
                val[w.index] = val.get(w.index, 0) - 1
        for w in base.verts:
            val[w.index] = val.get(w.index, 0) + 1
    return removed, added


def _walk_branch(bm, start_vi, sharp, val, anchors):
    """Like _walk_spur without the length cap: the edges from a dead end to
    the first junction or anchor; None for a chain with two dead ends."""
    path = []
    v = bm.verts[start_vi]
    edge = next((e for e in v.link_edges if e.index in sharp), None)
    seen = set()
    while edge is not None and edge.index not in seen:
        seen.add(edge.index)
        path.append(edge.index)
        w = edge.other_vert(v)
        deg = val.get(w.index, 0)
        if deg >= 3 or w.index in anchors:
            return path
        if deg <= 1:
            return None
        v = w
        edge = next((e for e in v.link_edges
                     if e.index in sharp and e.index != path[-1]), None)
    return None


def drop_open_ends(bm, sharp, anchors, inherited=frozenset()):
    """Every dead end left after bridging is cut: its branch back to the
    junction or the border, whatever its angle; a chain with two dead ends
    is a line floating inside a region and goes whole. Marks the mesh
    carried before us are never removed."""
    removed = set()
    for _ in range(8):
        val = _valence(bm, sharp)
        groups, root_of = _components(bm, sharp)
        ends = [vi for vi, c in val.items() if c == 1 and vi not in anchors]
        if not ends:
            break
        cut = set()
        for vi in ends:
            path = _walk_branch(bm, vi, sharp, val, anchors)
            if path is None:
                root = root_of.get(vi)
                path = groups.get(root, []) if root is not None else []
            if path and not any(ei in inherited for ei in path):
                cut.update(path)
        if not cut:
            break
        sharp.difference_update(cut)
        removed.update(cut)
    return removed


# ------------------------------------------------------------------ driver --

def _open_bmesh(obj):
    """In Edit Mode the BMesh belongs to Blender and obj.data is stale: a private
    bmesh written back with to_mesh() is unsupported and hangs Blender. Borrow
    the edit BMesh instead, and never free it."""
    if obj.mode == 'EDIT':
        bm = bmesh.from_edit_mesh(obj.data)
    else:
        bm = bmesh.new()
        bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.verts.index_update()
    bm.edges.index_update()
    bm.faces.index_update()
    return bm


def _write_back(obj, bm, sharp, seams=None):
    # Shade-smooth everything first: a flat-shaded face ignores edge marks, so
    # the result would depend on what the mesh happened to carry.
    for f in bm.faces:
        f.smooth = True
    for e in bm.edges:
        e.smooth = e.index not in sharp
        if seams is not None:
            e.seam = e.seam or e.index in seams
    if obj.mode == 'EDIT':
        # Flags only, topology untouched - no need for the destructive path.
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
    else:
        bm.to_mesh(obj.data)
        obj.data.update()


def clear_custom_normals(obj):
    """Custom split normals override edge marks: the mesh keeps the baked
    normals, so marking an edge sharp changes nothing on screen, and where the
    bake and the topology disagree the shading is wrong. Returns True if the
    mesh had them."""
    me = obj.data
    if not getattr(me, "has_custom_normals", False):
        return False
    if obj.mode == 'EDIT':
        # The clearing operator only polls in Object Mode; the caller warns.
        return False
    view_layer = bpy.context.view_layer
    prev_active = view_layer.objects.active
    prev_selected = obj.select_get()
    view_layer.objects.active = obj
    obj.select_set(True)
    try:
        bpy.ops.mesh.customdata_custom_splitnormals_clear()
    finally:
        obj.select_set(prev_selected)
        view_layer.objects.active = prev_active
    return True


def _bbox_diagonal(bm):
    if not bm.verts:
        return 0.0
    xs = [v.co for v in bm.verts]
    lo = [min(c[i] for c in xs) for i in range(3)]
    hi = [max(c[i] for c in xs) for i in range(3)]
    return math.sqrt(sum((hi[i] - lo[i]) ** 2 for i in range(3)))


def _new_stats(obj):
    """Per-stage counters plus the custom-normal outcome. Both modes fill the
    same dict, so the operator has one message format."""
    stats = {"seed": 0, "bridge": 0, "trim": 0, "speck": 0, "kept": 0, "total": 0,
             "cuts": 0, "routed": 0, "had_custom_normals": False, "normals_stuck": False}
    stats["had_custom_normals"] = clear_custom_normals(obj)
    stats["normals_stuck"] = (obj.mode == 'EDIT'
                              and getattr(obj.data, "has_custom_normals", False))
    return stats


def _protected_edges(bm):
    """Edges that are already sharp: kept and never removed, the contract of
    Blender's Shade Smooth by Angle (its node writes only to smooth edges)."""
    return {e.index for e in bm.edges if not e.smooth}


def process_object(obj, s):
    """Full pipeline on one object. Returns a per-stage count dict."""
    # Three of the four numbers used to be sliders; every value tried on the
    # hand references lost to these, so they are constants now and only the
    # strong angle is the user's.
    if not hasattr(s, "angle_lo"):
        s.angle_lo = max(s.angle_hi - WEAK_GAP, 0.0)
    if not hasattr(s, "bridge_max_steps"):
        s.bridge_max_steps = BRIDGE_STEPS
    if not hasattr(s, "min_saliency"):
        s.min_saliency = MIN_SALIENCY
    stats = _new_stats(obj)
    bm = _open_bmesh(obj)
    # A private BMesh is ours to free on every way out. The Edit Mode one
    # belongs to Blender and is never freed.
    owned = obj.mode != 'EDIT'
    try:
        if owned and FAST_GRAPH:
            _prime_edge_verts(bm, obj.data)
        if owned and NATIVE_REGIONS:
            _prime_links(bm, obj.data)
        strength = _edge_angles(bm)
        diag = _bbox_diagonal(bm)
        anchors = _anchor_verts(bm)
        # A line ending at a crack or pinhole gets one bridge attempt across
        # it; failing that it stays, the crack is a border after all.
        strict = _anchor_verts(bm, diag)

        # Protected edges are part of the network - a line may be bridged to them -
        # but no cleanup stage may delete them.
        protected = _protected_edges(bm)
        inherited = frozenset(protected)
        stats["kept"] = len(protected)

        sharp = set(protected)
        sharp.update(mark_hysteresis(bm, strength, s))
        stats["seed"] = len(sharp) - len(protected)

        # Cleanup is for faint noise, not corners. Saliency divides by the bounding
        # box, so on a large model a short 90-degree crease scores below any useful
        # threshold: on a 26 m scan that erased 273 of the 426 edges around a flat
        # face and left its normals swimming. Steep edges are exempt, as inherited
        # sharps already are.
        protected = protected | {ei for ei in sharp
                                 if strength[ei] >= max(HARD_CORNER, s.angle_hi)}

        # Cleanup exposes dead ends that had a stub in the way, so bridging gets a
        # second look afterwards. Bridge -> clean, twice.
        for _ in range(2 if TWO_PASSES else 1):
            if s.bridge_max_steps > 0:
                stats["bridge"] += len(bridge_gaps(bm, sharp, strength, anchors, s, diag))
            stats["speck"] += len(merge_tiny_islands(bm, sharp, strength, TINY_ISLAND_FACES,
                                                     s.angle_hi, protected))
            if UNSPIKE:
                stats["trim"] += len(unspike(bm, sharp, strength, inherited)[0])
            stats["trim"] += len(trim_tails(bm, sharp, anchors, s, strength, diag, protected))
            stats["speck"] += len(despeckle(bm, sharp, s, strength, diag, protected))

        # A line ends on another line or the border. Whatever still dangles
        # gets one long bridge attempt; the rest is cut, steep or not.
        if CLOSE_ENDS:
            long = SimpleNamespace(**vars(s))
            long.bridge_max_steps = max(CLOSE_MAX_STEPS, s.bridge_max_steps)
            for _ in range(CLOSE_PASSES):
                val = _valence(bm, sharp)
                if not any(c == 1 and vi not in strict for vi, c in val.items()):
                    break
                stats["bridge"] += len(bridge_gaps(bm, sharp, strength, strict, long, diag,
                                                   any_fragment=True))
                stats["trim"] += len(drop_open_ends(bm, sharp, anchors, inherited))
        if UNSPIKE:
            # A base left alone (a sharp sliver with all three edges marked)
            # is a one-edge line; nothing runs after this, so cut it here.
            removed, added = unspike(bm, sharp, strength, inherited)
            stats["trim"] += len(removed)
            if removed or added:
                stats["trim"] += len(drop_open_ends(bm, sharp, anchors, inherited))

        stats["total"] = len(sharp)
        # Strips narrower than a few texels join a neighbour, the hard edges
        # between them dropped. Islands are parted by the hard edges and the
        # LOD's own seams (a Decimate finish keeps the source's). No seam is
        # written: nothing on a LOD reads one (his call; the Remesh tab marks
        # with Smart Seams, and the disk cuts were 57 s of a 59 s Kreuz LOD).
        texture_size = getattr(s, "texture_size", 0) or 0
        if texture_size:
            own = {e.index for e in bm.edges if e.seam}
            stats["merged"] = merge_narrow_islands(
                bm, set(sharp) | own, sharp, texture_size,
                keep=frozenset(inherited) | frozenset(own),
                anchors=anchors, area_scale=getattr(s, "texture_area_scale", 1.0))
        _write_back(obj, bm, sharp)
    finally:
        _LINKS[0] = _LINKS[1] = None
        _EDGE_VERTS[0] = _EDGE_VERTS[1] = None
        _VERT_EDGES[0] = _VERT_EDGES[1] = _VERT_EDGES[2] = None
        _ANGLES[0] = _ANGLES[1] = None
        _CO[0] = _CO[1] = None
        if owned and bm.is_valid:
            bm.free()
    return stats
