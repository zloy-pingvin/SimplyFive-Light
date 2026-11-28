import bmesh


import contextlib


import hashlib


import bpy


import ctypes


import math


import traceback


import numpy as np


from types import SimpleNamespace


from . import native_build


from . import msfs_data


from . import sharp_loops


from .native_build import c_float_p, c_uint_p, c_ubyte_p


def get_evaluated_mesh(context, obj):
    depsgraph = context.evaluated_depsgraph_get()
    eval_obj = obj.evaluated_get(depsgraph)
    me = eval_obj.to_mesh()
    return eval_obj, me


def mesh_fingerprint(me):
    """Hash of what both scans read: positions, triangles, UV names and values.
    A modifier that moves vertices or writes UVs keeps every count, so counts
    alone let a scan of one mesh answer for another."""
    me.calc_loop_triangles()
    h = hashlib.blake2b(digest_size=16)
    pos = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", pos)
    h.update(pos.tobytes())
    tri = np.empty(len(me.loop_triangles) * 3, dtype=np.int32)
    me.loop_triangles.foreach_get("vertices", tri)
    h.update(tri.tobytes())
    uv = np.empty(len(me.loops) * 2, dtype=np.float32)
    for layer in me.uv_layers:
        h.update(layer.name.encode("utf-8"))
        layer.uv.foreach_get("vector", uv)
        h.update(uv.tobytes())
    return h.hexdigest()


def mesh_to_position_buffers(me):
    me.calc_loop_triangles()
    positions = np.empty((len(me.vertices), 3), dtype=np.float32)
    me.vertices.foreach_get("co", positions.ravel())
    tris = me.loop_triangles
    flat = np.empty(len(tris) * 3, dtype=np.int32)
    tris.foreach_get("vertices", flat)
    indices = flat.astype(np.uint32)
    return positions, indices


def dominant_material_per_vertex(me, *, with_boundaries=False):
    """Material index per source vertex: the one most of the triangles
    touching that vertex use. The position-only path has no per-corner
    attributes to carry material IDs in, but meshopt only ever collapses onto
    vertices that already exist, so every surviving vertex maps back to one
    here and can be asked what it was. Returns None on a single-material mesh,
    where there is nothing to rebuild. with_boundaries also returns the
    vertices touching multiple materials, before that majority vote.
    Counted through a sort rather than a (vertex x material) matrix: the
    matrix is the obvious version and costs hundreds of MB on a scan."""
    me.calc_loop_triangles()
    n_mat = len(me.materials)
    if n_mat < 2:
        return (None, None) if with_boundaries else None
    poly_mat = np.zeros(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("material_index", poly_mat)
    # An index past the last slot (slots removed by script, imports) would
    # carry into the next vertex in the packed key. Blender draws it with
    # the last slot, and so does build_object_from_buffers.
    np.minimum(poly_mat, n_mat - 1, out=poly_mat)
    tri_poly = np.empty(len(me.loop_triangles), dtype=np.int32)
    me.loop_triangles.foreach_get("polygon_index", tri_poly)
    tri_vert = np.empty(len(me.loop_triangles) * 3, dtype=np.int32)
    me.loop_triangles.foreach_get("vertices", tri_vert)

    pair = tri_vert.astype(np.int64) * n_mat + np.repeat(poly_mat[tri_poly], 3)
    uniq, counts = np.unique(pair, return_counts=True)
    verts, mats = uniq // n_mat, (uniq % n_mat).astype(np.int32)
    if not len(verts):
        out = np.zeros(len(me.vertices), dtype=np.int32)
        return (out, None) if with_boundaries else out
    if with_boundaries:
        seams = verts[1:][verts[1:] == verts[:-1]]
    # Sorted by vertex, then by count ascending, so the last row of each
    # vertex's run is its most-used material. One packed key, stable: ties keep
    # the higher material last, as lexsort did; 0.56 -> 0.07 s at 3M vertices.
    order = np.argsort(verts * (int(counts.max()) + 1) + counts, kind='stable')
    verts, mats = verts[order], mats[order]
    last = np.ones(len(verts), dtype=bool)
    np.not_equal(verts[1:], verts[:-1], out=last[:-1])

    out = np.zeros(len(me.vertices), dtype=np.int32)
    out[verts[last]] = mats[last]
    return (out, seams) if with_boundaries else out


def _position_ids(co):
    """Same id for vertices on the same position: the lowest index among them,
    so ids run inside [0, len) and `ids == arange` means every position is
    distinct. -0.0 is folded to 0.0 first, in the caller's array - same point,
    different bits, and mirrored geometry produces it.

    meshopt_generatePositionRemap does the grouping in C when the library has
    it. The numpy fallback packs the float bit patterns into uint64 in two
    steps: np.unique(axis=0) and a 12-byte void view both drop numpy to
    comparing records one at a time, a 1-D integer sort stays vectorised."""
    co = np.ascontiguousarray(co, dtype=np.float32)
    co[co == 0.0] = 0.0
    fn = native_build.position_remap_fn()
    if fn is not None:
        remap = np.empty(len(co), dtype=np.uint32)
        remap_ptr, remap = as_c_uint_p(remap)
        co_ptr, co = as_c_float_p(co)
        fn(remap_ptr, co_ptr, len(co), 12)
        return remap.astype(np.int64, copy=False)
    b = co.view(np.uint32)
    key = (b[:, 0].astype(np.uint64) << np.uint64(32)) | b[:, 1].astype(np.uint64)
    # ravel(): numpy 2 returns the inverse shaped like the input, numpy 1 flat,
    # and 4.2 and 5.0 ship different majors.
    xy = np.unique(key, return_inverse=True)[1].ravel()
    key = (xy.astype(np.uint64) << np.uint64(32)) | b[:, 2].astype(np.uint64)
    first, inverse = np.unique(key, return_index=True, return_inverse=True)[1:]
    return first[inverse.ravel()].astype(np.int64, copy=False)


def _positions_all_distinct(pos_id):
    """No two vertices share a position. Both paths label a group by its lowest
    member, so that is exactly every vertex labelling itself."""
    return bool(len(pos_id) and
                (pos_id == np.arange(len(pos_id), dtype=pos_id.dtype)).all())


def _triangle_keys(pos_id, tri_vert):
    """One integer per triangle, equal exactly for triangles on the same three
    positions in any winding. Packed in two steps rather than one so no mesh is
    too big for it: each step multiplies by the vertex count, which stays
    inside int64 at any vertex count Blender can hold."""
    tri = np.sort(pos_id[tri_vert].reshape(-1, 3).astype(np.int64), axis=1)
    n_pos = np.int64(len(pos_id))
    pair = np.unique(tri[:, 0] * n_pos + tri[:, 1], return_inverse=True)[1].ravel()
    return pair.astype(np.int64) * n_pos + tri[:, 2]


def _area_share(positions, indices, mask):
    """Share of the surface the masked triangles cover."""
    p = np.asarray(positions, dtype=np.float64)
    t = np.asarray(indices, dtype=np.int64).reshape(-1, 3)
    area = np.linalg.norm(np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]]), axis=1)
    total = float(area.sum())
    return float(area[mask].sum()) / total if total > 0.0 else 0.0


def _folded_mask(positions, indices):
    """Per triangle: is it one of a folded pair (folded_triangles)."""
    tri = np.asarray(indices, dtype=np.int64).reshape(-1, 3)
    if len(tri) < 2:
        return np.zeros(len(tri), dtype=bool)
    pid = _position_ids(np.array(positions, dtype=np.float32, copy=True))
    p = pid[tri]
    whole = (p[:, 0] != p[:, 1]) & (p[:, 1] != p[:, 2]) & (p[:, 0] != p[:, 2])
    key = _triangle_keys(pid, tri.ravel())
    back = _winding_bits(p)
    both = np.intersect1d(key[whole & back], key[whole & ~back])
    return whole & np.isin(key, both)


def _winding_bits(p):
    """Winding as one bit per row of position ids: rotate the lowest position
    first, then the two windings of one triangle differ in which of the
    others comes next."""
    first = np.argmin(p, axis=1)
    turn = np.take_along_axis(p, (first[:, None] + np.arange(3)) % 3, axis=1)
    return turn[:, 1] > turn[:, 2]


def find_coincident_faces(me):
    """Triangles covering the same three positions as another triangle.
    meshoptimizer remaps by position, so both sheets' wedges land on one point;
    past 2 wedges classifyVertices gives up and returns Kind_Locked, and
    neither copy collapses at any ratio. Bit-exact compare: a tolerance would
    flag thin geometry (double-sided leaves, panel gaps) that simplifies fine.
    None if there are none. Scales with triangle count - callers must cache it,
    never call from a panel redraw."""
    me.calc_loop_triangles()
    n_tri = len(me.loop_triangles)
    if n_tri == 0 or len(me.vertices) == 0:
        return None
    co = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    pos_id = _position_ids(co.reshape(-1, 3))
    if _positions_all_distinct(pos_id):
        return None                      # no two vertices share a position
    tri_vert = np.empty(n_tri * 3, dtype=np.int32)
    me.loop_triangles.foreach_get("vertices", tri_vert)
    key = _triangle_keys(pos_id, tri_vert)
    _, first, inverse, counts = np.unique(
        key, return_index=True, return_inverse=True, return_counts=True)
    doubled = counts > 1
    if not doubled.any():
        return None
    is_dup = doubled[inverse.ravel()]

    tri_poly = np.empty(n_tri, dtype=np.int32)
    me.loop_triangles.foreach_get("polygon_index", tri_poly)
    poly_mat = np.zeros(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("material_index", poly_mat)
    names = []
    for slot in np.unique(poly_mat[tri_poly[is_dup]]):
        mat = me.materials[slot] if slot < len(me.materials) else None
        names.append(mat.name if mat is not None else f"slot {slot}")
    # keep: one triangle per group, in loop-triangle order. Both buffer paths
    # index triangles that way, so drop_duplicate_faces can reuse this instead
    # of running the same unique per LOD.
    keep = np.zeros(n_tri, dtype=bool)
    keep[first] = True
    return {
        "triangles": int(is_dup.sum()),
        "places": int(doubled.sum()),
        "total": n_tri,
        "materials": names,
        "keep": keep,
    }


UNWRAPPED_UV_LOCKED = 0.5




def _uv_wedges_per_vertex(loop_vert, q_uv, n_vert):
    """How many distinct UVs each vertex carries, over vertices used by at
    least one corner. meshopt_generateVertexRemap groups the (vertex, UV)
    records in C when the library has it; the record is the quantised UV, not
    the raw float, so both paths count the wedges the dedup key would make."""
    fn = native_build.vertex_remap_fn()
    if fn is not None:
        rec = np.empty((len(loop_vert), 3), dtype=np.uint32)
        rec[:, 0] = loop_vert
        rec[:, 1:] = q_uv
        rec = np.ascontiguousarray(rec)
        wedge = np.empty(len(loop_vert), dtype=np.uint32)
        wedge_ptr, wedge = as_c_uint_p(wedge)
        n_wedge = int(fn(wedge_ptr, None, len(loop_vert),
                         rec.ctypes.data_as(ctypes.c_void_p), len(loop_vert), 12))
        # One corner per wedge is enough to name the vertex it belongs to.
        corner = np.zeros(n_wedge, dtype=np.int64)
        corner[wedge] = np.arange(len(loop_vert), dtype=np.int64)
        counts = np.bincount(loop_vert[corner], minlength=int(n_vert))
        return counts[counts > 0]
    key = (q_uv[:, 0].astype(np.uint64) << np.uint64(32)) | q_uv[:, 1].astype(np.uint64)
    uv_id = np.unique(key, return_inverse=True)[1].ravel()
    wedge = np.unique(uv_id.astype(np.int64) * n_vert + loop_vert)
    return np.unique(wedge % n_vert, return_counts=True)[1]


def drop_duplicate_faces(positions, indices, keep=None, same_winding=False):
    """Keep one triangle per set of three positions. Coincident copies merge in
    meshopt's position remap into >2 wedges, which classifyVertices locks, so
    neither copy collapses. Returns (indices, dropped). Grouping is on
    coordinates, not indices: the copies are separate vertices.
    keep is find_coincident_faces()'s mask over the same triangles - reusing it
    skips the unique, which is the whole cost here.
    same_winding: a back-to-back pair is not a copy and stays."""
    tri = np.asarray(indices, dtype=np.uint32).reshape(-1, 3)
    if len(tri) == 0:
        return indices, 0
    if keep is not None and len(keep) == len(tri):
        dropped = int(len(tri) - keep.sum())
        if not dropped:
            return indices, 0
        return tri[keep].reshape(-1).astype(np.uint32), dropped
    pos_id = _position_ids(np.array(positions, dtype=np.float32, copy=True))
    key = _triangle_keys(pos_id, tri.ravel())
    if same_winding:
        # Renumbered first: key * 2 could leave int64 at the vertex limit.
        key = np.unique(key, return_inverse=True)[1].ravel() * 2
        key += _winding_bits(pos_id[tri.astype(np.int64)])
    first = np.unique(key, return_index=True)[1]
    if len(first) == len(tri):
        return indices, 0
    keep = np.zeros(len(tri), dtype=bool)
    keep[first] = True
    return tri[keep].reshape(-1).astype(np.uint32), int(len(tri) - len(first))


def drop_lod_copies(faces, corner_attr=None, mat_ids=None, pos_id=None):
    """Triangles on the same three vertices, winding and material as an
    earlier one. The collapse lays two layers of cards onto one (skinnedman
    hair, lod_2 / lod_3: 13-14 pairs): drawn twice, junk UV on unwrap. A pair
    of two materials is two surfaces, a back-to-back pair a folded wall -
    both stay. mat_ids by corner_attr, majority of three as the build writes
    it. pos_id: compare positions instead of vertices - unwelded buffers
    (Merge by Distance off) keep a vertex per wedge, so the two layers share
    no vertex; the dropped twin's vertices are then left loose for the
    caller to clear. Returns (faces, corner_attr, dropped)."""
    tri = np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if len(tri) < 2:
        return faces, corner_attr, 0
    ids = (np.arange(int(tri.max()) + 1, dtype=np.int64) if pos_id is None
           else np.asarray(pos_id, dtype=np.int64))
    key = _triangle_keys(ids, tri.ravel())
    if len(np.unique(key)) == len(key):
        return faces, corner_attr, 0
    key = np.unique(key, return_inverse=True)[1].ravel() * 2 + _winding_bits(ids[tri])
    if mat_ids is not None:
        corners = tri if corner_attr is None else np.asarray(corner_attr).reshape(-1, 3)
        m = np.asarray(mat_ids, dtype=np.int64)[corners]
        face_mat = np.maximum(np.where(m[:, 1] == m[:, 2], m[:, 1], m[:, 0]), 0)
        key = key * (int(face_mat.max()) + 1) + face_mat
    first = np.unique(key, return_index=True)[1]
    if len(first) == len(tri):
        return faces, corner_attr, 0
    keep = np.zeros(len(tri), dtype=bool)
    keep[first] = True
    faces = np.asarray(faces)
    faces = faces.reshape(-1, 3)[keep].reshape((-1,) + faces.shape[1:])
    if corner_attr is not None:
        ca = np.asarray(corner_attr)
        corner_attr = ca.reshape(-1, 3)[keep].reshape((-1,) + ca.shape[1:])
    return faces, corner_attr, int(len(tri) - len(first))


def read_all_vertex_weights(obj, me, only=None):
    """Vertex groups as a flat CSR triple (starts, group, weight) indexed by
    mesh vertex, plus the group names. `only` restricts it to named groups.
    Deform weights have no foreach_get, so the loop is the only path - measured
    0.62 us per vertex, whatever the group count. None when no group is asked
    for; groups holding no weight still come back by name, so the LOD gets the
    same list as the source."""
    source = [g.name for g in obj.vertex_groups]
    if only is None:
        names = source
        column = list(range(len(source)))
    else:
        wanted = set(only)
        names, column = [], []
        for name in source:
            column.append(len(names) if name in wanted else -1)
            if name in wanted:
                names.append(name)
    if not names:
        return None
    counts = np.zeros(len(me.vertices), dtype=np.int64)
    idx = []
    val = []
    for i, vert in enumerate(me.vertices):
        kept = 0
        for g in vert.groups:
            col = column[g.group]
            if col < 0:
                continue
            idx.append(col)
            val.append(g.weight)
            kept += 1
        counts[i] = kept
    starts = np.zeros(len(counts) + 1, dtype=np.int64)
    np.cumsum(counts, out=starts[1:])
    return (names, starts, np.asarray(idx, dtype=np.int64),
            np.asarray(val, dtype=np.float32))


def column_from_weights(weights, name, n_verts):
    """One group's per-vertex values pulled out of read_all_vertex_weights'
    CSR, so the importance mask does not pay a second pass over the mesh. None
    when that group is not in there. searchsorted with side='right' is what
    survives a vertex holding no groups at all - starts repeats there."""
    names, starts, g_idx, g_w = weights
    if name not in names:
        return None
    rows = np.flatnonzero(g_idx == names.index(name))
    out = np.zeros(n_verts, dtype=np.float32)
    if len(rows):
        out[np.searchsorted(starts, rows, side='right') - 1] = g_w[rows]
    return out


def apply_vertex_weights(obj, weights, src_vert):
    """Rebuild the source's vertex groups on the LOD. src_vert says which
    source vertex each LOD vertex is, so a binding is inherited whole and never
    blended - meshopt collapses onto a vertex that already existed.
    vertex_groups.add takes one weight per call, so the pairs are grouped by
    (group, weight): a rigid bind costs one call per bone."""
    names, starts, g_idx, g_w = weights
    # Before any weight: a group found by name (modifiers, export scripts)
    # must exist on the LOD even when none of its vertices survived or it had
    # none to begin with.
    groups = [obj.vertex_groups.new(name=n) for n in names]
    src_vert = np.asarray(src_vert, dtype=np.int64)
    lens = starts[src_vert + 1] - starts[src_vert]
    total = int(lens.sum())
    if total == 0:
        return 0
    # Ragged gather: one row per (LOD vertex, group) pair.
    ramp = np.arange(total, dtype=np.int64) - np.repeat(np.cumsum(lens) - lens, lens)
    flat = np.repeat(starts[src_vert], lens) + ramp
    pair_vert = np.repeat(np.arange(len(src_vert), dtype=np.int64), lens)
    pair_group = g_idx[flat]
    pair_w = g_w[flat]

    # One packed uint64 rather than a lexsort: weights are 0..1, so the float32
    # bit pattern orders and compares like the value.
    key = ((pair_group.astype(np.uint64) << np.uint64(32))
           | pair_w.view(np.uint32).astype(np.uint64))
    order = np.argsort(key, kind='stable')
    key, pair_vert = key[order], pair_vert[order]
    pair_group, pair_w = pair_group[order], pair_w[order]
    cut = np.flatnonzero(np.concatenate(
        ([True], key[1:] != key[:-1], [True])))

    for a, b in zip(cut[:-1], cut[1:]):
        groups[pair_group[a]].add(pair_vert[a:b].tolist(), float(pair_w[a]),
                                  'REPLACE')
    return total


def object_is_skinned(obj):
    """Vertex groups plus something that deforms by them: an Armature modifier
    holding a rig, or armature parenting. Groups alone are not skinning - masks,
    modifier influence, Decimate factors and our own importance group are all
    vertex groups."""
    if obj is None or not obj.vertex_groups:
        return False
    if obj.parent is not None and obj.parent_type == 'ARMATURE':
        return True
    return any(mod.type == 'ARMATURE' and mod.object is not None
               for mod in obj.modifiers)


def _lum(rgba):
    """Luminance of an (N, 4) RGBA block. float64 accumulation: in float32 the
    last bit differs on some vertices, and the importance mask feeds a cost
    weight, so that decides ties and moves the result by a triangle or two."""
    return (0.2126 * rgba[:, 0].astype(np.float64)
            + 0.7152 * rgba[:, 1].astype(np.float64)
            + 0.0722 * rgba[:, 2].astype(np.float64))


def _read_color_layer(layer):
    """A color attribute's values as (N, 4) float32, one row per element of
    its own domain (loops for CORNER, vertices for POINT)."""
    buf = np.empty(len(layer.data) * 4, dtype=np.float32)
    layer.data.foreach_get("color", buf)
    return buf.reshape(-1, 4)


def _sum_rows(index, rows, n):
    """np.add.at(np.zeros((n, k)), index, rows) by one bincount per column:
    the same additions in the same order; add.at is slow on numpy 1.24."""
    return np.stack([np.bincount(index, rows[:, k], minlength=n)
                     for k in range(rows.shape[1])], axis=1)


def source_is_flat_shaded(me):
    """True when every face is flat and there are no custom split normals. A
    corner normal is then its own face normal, so keying the dedup on it
    splits nearly every corner into its own vertex for nothing. Attributes are
    matched while iterating, never by name - see deselect_mesh_elements."""
    # has_custom_normals, never a 'custom_normal' entry in me.attributes: in
    # 4.2 they sit in a legacy layer and never show up there, so a name scan
    # calls a flat mesh that carries them flat and drops them.
    if getattr(me, "has_custom_normals", False):
        return False
    sharp = None
    for attr in me.attributes:
        if attr.name == "sharp_face":
            sharp = attr
    if sharp is None or not len(me.polygons) or len(sharp.data) != len(me.polygons):
        return False
    flags = np.empty(len(sharp.data), dtype=bool)
    sharp.data.foreach_get("value", flags)
    return bool(flags.all())


REPACK_FLAT_SHARE = 0.5


def repack_flat_custom_normals(me):
    """Re-pack a flat source's custom split normals against a smooth base.

    They are stored relative to each corner's computed normal, which on a flat
    face is the face normal - a different one per corner. One intended normal
    then decodes to a slightly different vector per corner, so the dedup key
    sees almost as many vertices as corners and nothing can collapse: measured
    on a flat-shaded scan, 1439312 keyed vertices against 254012 positions, and
    the LOD came back the size of the source. Reading the decoded normals and
    writing them back over a smooth base costs under 0.6 degrees anywhere.

    Only for the mesh from to_mesh(), which is a copy - never the user's own.
    Returns True when it changed anything."""
    if not getattr(me, "has_custom_normals", False) or not len(me.polygons):
        return False
    smooth = np.empty(len(me.polygons), dtype=bool)
    me.polygons.foreach_get("use_smooth", smooth)
    if np.count_nonzero(~smooth) < len(smooth) * REPACK_FLAT_SHARE:
        return False
    keep = np.empty(len(me.loops) * 3, dtype=np.float32)
    me.corner_normals.foreach_get("vector", keep)
    me.polygons.foreach_set("use_smooth", np.ones(len(me.polygons), dtype=np.int32))
    me.update()
    me.normals_split_custom_set(keep.reshape(-1, 3))
    return True


DEDUP_MAX_KEY_BYTES = 256


def _dedup_corners(key):
    """Group identical key rows -> (row -> id, id -> lowest row), ids numbered
    by first appearance so the buffers follow loop-triangle order.
    meshopt_generateVertexRemap groups the key's bytes unnarrowed; the packed
    numpy grouping is the fallback for a library without it (an own build from
    before 1.3.9), and np.diff guards the numbering."""
    n_rows = len(key)
    fn = native_build.vertex_remap_fn()
    if (fn is not None and n_rows
            and key.shape[1] * key.itemsize <= DEDUP_MAX_KEY_BYTES):
        key = np.ascontiguousarray(key)
        indices = np.empty(n_rows, dtype=np.uint32)
        idx_ptr, indices = as_c_uint_p(indices)
        n_unique = int(fn(idx_ptr, None, n_rows,
                          key.ctypes.data_as(ctypes.c_void_p), n_rows,
                          key.shape[1] * key.itemsize))
        # Lowest row per id without a sort: written descending, so the last
        # write each id receives is its smallest row.
        first = np.zeros(n_unique, dtype=np.int64)
        first[indices[::-1]] = np.arange(n_rows - 1, -1, -1, dtype=np.int64)
        if n_unique > 1 and not bool((np.diff(first) > 0).all()):
            appearance = np.argsort(first, kind='stable')
            rank = np.empty_like(appearance)
            rank[appearance] = np.arange(len(appearance))
            indices = rank[indices].astype(np.uint32)
            first = first[appearance]
        return indices, first

    # Columns packed into one int64 left to right, each shifted by its own
    # range; when the next column would overflow, the packed value is first
    # compressed to its group ids, and a column too wide on its own is ranked.
    packed = np.zeros(n_rows, dtype=np.int64)
    span = 1
    for c in range(key.shape[1]):
        col = key[:, c]
        lo = int(col.min()) if n_rows else 0
        width = (int(col.max()) - lo + 1) if n_rows else 1
        if span * width >= 1 << 63:
            uniq, packed = np.unique(packed, return_inverse=True)
            packed = packed.astype(np.int64).ravel()
            span = len(uniq)
        if span * width >= 1 << 63:
            uniq, col = np.unique(col, return_inverse=True)
            col, lo, width = col.astype(np.int64).ravel(), 0, len(uniq)
        packed = packed * width + (col - lo)
        span *= width
    _, first, indices = np.unique(packed, return_index=True, return_inverse=True)
    indices = indices.ravel()

    # Renumber from sort order back to first-encounter order.
    appearance = np.argsort(first, kind='stable')
    rank = np.empty_like(appearance)
    rank[appearance] = np.arange(len(appearance))
    return rank[indices].astype(np.uint32), first[appearance]


def mesh_to_attribute_buffers(me, use_multi_uv=False, vgroup_weights=None,
                               key_normals=True, skip_unwrapped_uv=False,
                               unwrapped_uv_names=None, own_normals=None):
    """Per-loop dedup, like a GPU vertex buffer: every unique
    (vertex, normal, uv, material) becomes its own entry. Material ID sits in
    the key, so material boundaries act as mesh boundaries.
    Also returns a per-vertex importance scalar (0-1): vgroup_weights, else
    luminance of the active color attribute. Guidance, not part of the key.
    use_multi_uv keys on every UV layer - a seam only in UV2 must still split.
    skip_unwrapped_uv drops find_unwrapped_uv_layers hits from key and buffers;
    uv_info["blank"] carries their names so the LOD still gets the layer.
    Last return value is the source vertex behind each buffer vertex, which is
    what carries vertex groups onto the LOD. own_normals (loops, 3): read in
    place of the mesh's corner normals (pre_cage_normals)."""
    me.calc_loop_triangles()
    if use_multi_uv:
        uv_layers = list(me.uv_layers)
        active_index = max(me.uv_layers.active_index, 0) if uv_layers else 0
    else:
        active = me.uv_layers.active
        uv_layers = [active] if active is not None else []
        active_index = 0
    # On the list before blanks are taken out: the LOD puts them back in place,
    # so a position counted after the drop lands on the wrong layer.
    active_render = next(
        (k for k, layer in enumerate(uv_layers) if layer.active_render), 0)
    blank = []
    if skip_unwrapped_uv and uv_layers:
        # Names, not indices: the scan runs over every layer, this list may be
        # the active one only.
        if unwrapped_uv_names is None:
            drop = {f["index"] for f in find_unwrapped_uv_layers(me, uv_layers)
                    if f["default"]}
        else:
            drop = {i for i, l in enumerate(uv_layers)
                    if l.name in unwrapped_uv_names}
        if drop:
            blank = [(i, uv_layers[i].name) for i in sorted(drop)]
            uv_layers = [l for i, l in enumerate(uv_layers) if i not in drop]
    uv_info = {
        "names": [layer.name for layer in uv_layers],
        "blank": blank,                    # (source position, name), no data
        "active_index": active_index,
        "active_render": active_render,
    }

    color_layer = me.color_attributes.active_color if me.color_attributes else None
    color_per_loop = color_layer is not None and color_layer.domain == 'CORNER'
    color_per_point = color_layer is not None and color_layer.domain == 'POINT'

    # Color layers are carried per-vertex only: not in the dedup key, not in
    # the error metric. CORNER layers collapse to one value per dedup vertex,
    # so per-corner color seams are not preserved.
    color_layers = list(me.color_attributes) if me.color_attributes else []
    color_info = {
        "names": [layer.name for layer in color_layers],
        "types": [layer.data_type for layer in color_layers],
        "active_index": max(me.color_attributes.active_color_index, 0) if color_layers else 0,
        "render_index": max(me.color_attributes.render_color_index, 0) if color_layers else 0,
    }

    # Every buffer is pulled out of Blender whole (foreach_get), never as a
    # Python loop over corners: at a few million triangles the per-corner RNA
    # access alone costs tens of seconds. The dedup itself is _dedup_corners.
    n_corners = len(me.loop_triangles) * 3
    n_loops = len(me.loops)

    corner_vert = np.empty(n_corners, dtype=np.int32)
    me.loop_triangles.foreach_get("vertices", corner_vert)
    corner_loop = np.empty(n_corners, dtype=np.int32)
    me.loop_triangles.foreach_get("loops", corner_loop)
    tri_poly = np.empty(len(me.loop_triangles), dtype=np.int32)
    me.loop_triangles.foreach_get("polygon_index", tri_poly)

    poly_mat = np.zeros(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("material_index", poly_mat)
    corner_mat = np.repeat(poly_mat[tri_poly], 3)

    co = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)

    if own_normals is not None and len(own_normals) == n_loops:
        loop_normal = np.asarray(own_normals, dtype=np.float32).reshape(-1)
    else:
        loop_normal = np.empty(n_loops * 3, dtype=np.float32)
        me.corner_normals.foreach_get("vector", loop_normal)
    corner_normal = loop_normal.reshape(-1, 3)[corner_loop]

    if uv_layers:
        layer_uvs = []
        for layer in uv_layers:
            flat = np.empty(n_loops * 2, dtype=np.float32)
            layer.uv.foreach_get("vector", flat)
            layer_uvs.append(flat.reshape(-1, 2)[corner_loop])
        corner_uv = np.concatenate(layer_uvs, axis=1)
        uv_cols = corner_uv.shape[1]
    else:
        corner_uv = np.zeros((n_corners, 2), dtype=np.float32)
        uv_cols = 0

    # The dedup key as integers - values quantized to 1e-5, the same tolerance
    # the previous tuple key rounded to. Columns are vertex index, corner
    # normal, every captured UV, material id. key_normals=False drops the
    # normal columns for a flat-shaded source (see source_is_flat_shaded).
    key = np.empty((n_corners, 2 + uv_cols + (3 if key_normals else 0)), dtype=np.int64)
    key[:, 0] = corner_vert
    col = 1
    if key_normals:
        key[:, col:col + 3] = np.rint(corner_normal.astype(np.float64) * 1e5)
        col += 3
    if uv_cols:
        key[:, col:col + uv_cols] = np.rint(corner_uv.astype(np.float64) * 1e5)
    key[:, -1] = corner_mat

    indices, first = _dedup_corners(key)

    first_vert = corner_vert[first]
    first_loop = corner_loop[first]

    if vgroup_weights is not None:
        importance = vgroup_weights[first_vert]
    elif color_per_loop or color_per_point:
        src = first_loop if color_per_loop else first_vert
        importance = _lum(_read_color_layer(color_layer)[src])
    else:
        importance = np.zeros(len(first), dtype=np.float32)

    if color_layers:
        colors = np.concatenate(
            [_read_color_layer(layer)[first_loop if layer.domain == 'CORNER' else first_vert]
             for layer in color_layers], axis=1)
    else:
        colors = np.zeros((len(first), 0), dtype=np.float32)

    return (
        co[first_vert],
        corner_normal[first],
        corner_uv[first],
        indices,
        uv_info,
        corner_mat[first].astype(np.int32),
        importance.astype(np.float32, copy=False),
        vgroup_weights is not None or color_layer is not None,
        colors.astype(np.float32, copy=False),
        color_info,
        first_vert.astype(np.int64, copy=False),
    )


def _triangle_permutation(before, after):
    """Which source triangle each reordered triangle came from. The optimizers
    copy v0, v1, v2 verbatim, so a stable sort of both by the same key pairs
    them up, i-th duplicate to i-th; keys must come from one np.unique over both
    arrays, or the two numberings do not match. The key is the triple **in
    order**, never sorted - sorting merges opposite windings and hands one face
    of a double-sided pair the other's corner rows. Equal triples in equal order
    stay ambiguous, and harmless: the row travels with them."""
    n = np.int64(max(int(before.max()) + 1, 1))
    both = np.concatenate([before, after], axis=0).astype(np.int64)
    pair = np.unique(both[:, 0] * n + both[:, 1], return_inverse=True)[1].ravel()
    key = pair.astype(np.int64) * n + both[:, 2]
    n_tri = before.shape[0]
    perm = np.empty(n_tri, dtype=np.int64)
    perm[np.argsort(key[n_tri:], kind='stable')] = np.argsort(key[:n_tri], kind='stable')
    return perm


OVERDRAW_THRESHOLD = 1.05


def gpu_optimize_buffers(positions, faces, corner_attr=None, colors=None,
                         remap_vertices=True, src_vert=None, importance=None):
    """Reorder the finished buffers the way a GPU walks them: triangles for
    the post-transform vertex cache, then for overdraw, then vertices for
    fetch locality. Nothing moves in space and no triangle appears or
    disappears - only the order in the arrays, which is what an engine reads.

    Returns everything unchanged when the library predates these calls, and
    skips the vertex pass when some vertex is unreferenced, since the remap
    leaves those out. faces stays indexed into positions; corner_attr follows
    the triangle order because normals, UVs and materials are read through it,
    and comes back non-None even when it went in as None. colors, src_vert
    and importance are per vertex and follow the vertex remap."""
    cache_fn = native_build.optimize_vertex_cache_fn()
    if cache_fn is None or faces is None or len(faces) == 0:
        return positions, faces, corner_attr, colors, src_vert, importance
    faces = np.ascontiguousarray(faces, dtype=np.uint32).reshape(-1, 3)
    n_vert = int(positions.shape[0])
    idx_ptr, idx = as_c_uint_p(faces.ravel())
    out = np.empty_like(idx)
    out_ptr, out = as_c_uint_p(out)
    cache_fn(out_ptr, idx_ptr, idx.size, n_vert)

    overdraw_fn = native_build.optimize_overdraw_fn()
    if overdraw_fn is not None:
        pos_ptr, pos = as_c_float_p(positions)
        second = np.empty_like(out)
        second_ptr, second = as_c_uint_p(second)
        overdraw_fn(second_ptr, out_ptr, out.size, pos_ptr, n_vert,
                    pos.shape[1] * 4, OVERDRAW_THRESHOLD)
        out, out_ptr = second, second_ptr

    new_faces = out.reshape(-1, 3)
    # A None corner_attr means the attributes are indexed by vertex, which the
    # vertex remap below stops being true - so it is seeded from the pre-remap
    # indices and always returned. Without it normals, UVs and material ids
    # keep the old numbering while faces carries the new one.
    if corner_attr is None:
        corner_attr = faces
    perm = _triangle_permutation(faces, new_faces)
    corner_attr = np.asarray(corner_attr).reshape(-1, 3)[perm]

    fetch_fn = native_build.optimize_vertex_fetch_remap_fn() if remap_vertices else None
    if fetch_fn is not None:
        remap = np.empty(n_vert, dtype=np.uint32)
        remap_ptr, remap = as_c_uint_p(remap)
        unique = fetch_fn(remap_ptr, out_ptr, out.size, n_vert)
        if int(unique) == n_vert:
            order = remap.astype(np.int64)
            reordered = np.empty_like(positions)
            reordered[order] = positions
            positions = reordered
            if colors is not None:
                moved = np.empty_like(colors)
                moved[order] = colors
                colors = moved
            if src_vert is not None:
                moved = np.empty_like(src_vert)
                moved[order] = src_vert
                src_vert = moved
            if importance is not None:
                moved = np.empty_like(importance)
                moved[order] = importance
                importance = moved
            new_faces = remap[new_faces]
    return positions, new_faces, corner_attr, colors, src_vert, importance


GPU_ORDER_MARK = "sf_gpu_order"


GPU_ORDER_TRACE = "sf_orig_corner"


def mark_gpu_ordered(me):
    """Remember that this mesh is in GPU order, by the counts it had. The
    optimizers do not return the input unchanged when it is already good, so
    there is no cheap way to detect it from the data - and without a mark
    every Generate would rewrite lod_0 and drop the scan cache it just filled."""
    me[GPU_ORDER_MARK] = [len(me.vertices), len(me.polygons)]


def is_gpu_ordered(me):
    mark = me.get(GPU_ORDER_MARK)
    return (mark is not None and len(mark) == 2
            and mark[0] == len(me.vertices) and mark[1] == len(me.polygons))


def _remap_vertex_refs(obj, remap):
    """Hook modifiers and vertex-parented children hold vertex indices of the
    mesh; the sort moved the vertices, so follow them (remap[old] = new). Every
    object sharing the mesh counts, linked duplicates included."""
    sharing = [o for o in bpy.data.objects if o.data is obj.data]
    for user in sharing:
        for mod in user.modifiers:
            if mod.type == 'HOOK':
                old = list(mod.vertex_indices)
                if old:
                    mod.vertex_indices_set(
                        [int(remap[i]) for i in old if i < len(remap)])
    for child in bpy.data.objects:
        if child.parent in sharing and child.parent_type in {'VERTEX', 'VERTEX_3'}:
            child.parent_vertices = tuple(
                int(remap[i]) if i < len(remap) else int(i)
                for i in child.parent_vertices)


def reorder_object_for_gpu(obj):
    """Put an existing object's mesh into GPU order, in place. False when it
    was already marked as ordered, and then nothing is read or written at all -
    a Generate that rewrote the source every press would drop its own scan
    cache every press.

    Applied through bmesh's element sort rather than a rebuild from buffers:
    Blender moves every layer with the element, so sharp edges, seams, shape
    keys, vertex groups and custom attributes survive - a rebuild carries only
    what build_object_from_buffers knows about. Faces follow the triangle
    order through their first triangle, since the mesh need not be triangles."""
    me = obj.data
    if (not native_build.has_gpu_optimize() or len(me.polygons) == 0
            or is_gpu_ordered(me)):
        return False
    me.calc_loop_triangles()
    n_tri, n_vert = len(me.loop_triangles), len(me.vertices)
    if n_tri == 0 or n_vert == 0:
        return False
    tri_vert = np.empty(n_tri * 3, dtype=np.uint32)
    me.loop_triangles.foreach_get("vertices", tri_vert)
    tri_poly = np.empty(n_tri, dtype=np.int32)
    me.loop_triangles.foreach_get("polygon_index", tri_poly)
    pos = np.empty(n_vert * 3, dtype=np.float32)
    me.vertices.foreach_get("co", pos)

    faces = tri_vert.reshape(-1, 3)
    _, new_faces, tri_perm, _, _, _ = gpu_optimize_buffers(
        pos.reshape(-1, 3), faces, np.arange(n_tri * 3).reshape(-1, 3),
        None, remap_vertices=False)
    tri_order = tri_perm[:, 0] // 3
    # Rank each polygon by where its earliest triangle landed.
    poly_rank = np.full(len(me.polygons), n_tri, dtype=np.int64)
    np.minimum.at(poly_rank, tri_poly[tri_order], np.arange(n_tri))
    face_order = np.argsort(poly_rank, kind='stable')

    fetch_fn = native_build.optimize_vertex_fetch_remap_fn()
    vert_remap = None
    if fetch_fn is not None:
        remap = np.empty(n_vert, dtype=np.uint32)
        remap_ptr, remap = as_c_uint_p(remap)
        idx_ptr, idx = as_c_uint_p(new_faces.ravel())
        if int(fetch_fn(remap_ptr, idx_ptr, idx.size, n_vert)) == n_vert:
            vert_remap = remap

    face_identity = bool((face_order == np.arange(len(face_order))).all())
    vert_identity = vert_remap is None or bool(
        (vert_remap == np.arange(n_vert, dtype=np.uint32)).all())
    if face_identity and vert_identity:
        mark_gpu_ordered(me)
        return False

    # Custom split normals are stored packed against each corner's computed
    # base, and reordering moves that base: measured on the car, 7202 of 70459
    # corners decoded differently, worst 0.85. Read them out first and write
    # them back after, following the corners through a scratch layer bmesh
    # carries for us - an attribute, not a Python walk, so a dense mesh does
    # not pay for it.
    # A layer left by an earlier run that died half way would make the one
    # created below "<name>.001" while get() read the stale one back.
    stale = me.attributes.get(GPU_ORDER_TRACE)
    if stale is not None:
        me.attributes.remove(stale)
    carry_normals = me.has_custom_normals
    bm = None
    try:
        if carry_normals:
            n_loop = len(me.loops)
            old_normals = np.empty(n_loop * 3, dtype=np.float32)
            me.corner_normals.foreach_get("vector", old_normals)
            old_normals = old_normals.reshape(-1, 3)
            me.attributes.new(GPU_ORDER_TRACE, 'INT', 'CORNER').data.foreach_set(
                "value", np.arange(n_loop, dtype=np.int32))

        bm = bmesh.new()
        bm.from_mesh(me)
        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        if vert_remap is not None:
            rank = {v: int(r) for v, r in zip(bm.verts, vert_remap.tolist())}
            bm.verts.sort(key=rank.__getitem__)
        if not face_identity:
            # face_order lists polygons in their new order; invert it to a rank.
            rank_of = np.empty(len(face_order), dtype=np.int64)
            rank_of[face_order] = np.arange(len(face_order))
            frank = {f: int(r) for f, r in zip(bm.faces, rank_of.tolist())}
            bm.faces.sort(key=frank.__getitem__)
        bm.to_mesh(me)
        bm.free()
        bm = None
        me.update()
        if vert_remap is not None:
            _remap_vertex_refs(obj, vert_remap)

        if carry_normals:
            trace = me.attributes.get(GPU_ORDER_TRACE)
            if trace is not None:
                order = np.empty(len(me.loops), dtype=np.int32)
                trace.data.foreach_get("value", order)
                me.normals_split_custom_set(old_normals[order])
    finally:
        # The user's own lod_0 goes through here: the scratch layer must not
        # stay on it and ship with the export, whatever failed.
        if bm is not None:
            bm.free()
        trace = me.attributes.get(GPU_ORDER_TRACE)
        if trace is not None:
            me.attributes.remove(trace)

    mark_gpu_ordered(me)
    return True


def compact_after_simplify(positions, simplified_indices, normals=None, uvs=None, mat_ids=None,
                            colors=None, importance=None):
    unique_idx, inverse = np.unique(simplified_indices, return_inverse=True)
    new_positions = positions[unique_idx]
    new_faces = inverse.astype(np.uint32).reshape(-1, 3)
    new_normals = normals[unique_idx] if normals is not None else None
    new_uvs = uvs[unique_idx] if uvs is not None else None
    new_mat_ids = mat_ids[unique_idx] if mat_ids is not None else None
    new_colors = colors[unique_idx] if colors is not None else None
    new_importance = importance[unique_idx] if importance is not None else None
    return (new_positions, new_faces, new_normals, new_uvs, new_mat_ids,
            new_colors, new_importance)


def _open_edges(pos_id, tris):
    """Per triangle corner edge (a -> next corner): True where no other
    triangle uses the same two positions. Undirected, so a flipped face does
    not open an edge. In the library when it has it (a hash count, the
    same keys)."""
    if NATIVE_WELD:
        from . import core_native
        got = core_native.open_edges(pos_id[tris], len(pos_id))
        if got is not None:
            return got
    a = pos_id[tris].astype(np.int64)
    b = a[:, [1, 2, 0]]
    lo, hi = np.minimum(a, b).ravel(), np.maximum(a, b).ravel()
    key = lo * np.int64(len(pos_id)) + hi
    inverse, counts = np.unique(key, return_inverse=True, return_counts=True)[1:]
    return (counts[inverse.ravel()] == 1).reshape(-1, 3)


HOLE_FILL_SPAN = 0.03    # Fill Holes default: rims narrower than this x diagonal


HOLE_FILL_EDGES = 64     # the automatic pass fills loops of at most this many edges


OUTLINE_COS = 0.7        # owning faces within ~45 deg of the rim plane = a patch outline


SLIT_RATIO = 0.001       # area / perimeter^2 under this = a zero-width crack, never an outline


RIM_TOL = 0.005          # Vertex Update slack: a LOD rim vertex this x diagonal from a source rim vertex is the same


def _loop_normal(positions, loop):
    """Newell normal of the rim polygon in walking order (not unit)."""
    p = positions[loop].astype(np.float64)
    q = np.roll(p, -1, axis=0)
    return np.array([np.sum((p[:, 1] - q[:, 1]) * (p[:, 2] + q[:, 2])),
                     np.sum((p[:, 2] - q[:, 2]) * (p[:, 0] + q[:, 0])),
                     np.sum((p[:, 0] - q[:, 0]) * (p[:, 1] + q[:, 1]))])


def _is_outline(positions, loop, owner_normals):
    """A rim walked in face-edge order runs clockwise around a hole and
    counter-clockwise around a patch, so its Newell normal is against the
    owning faces at a hole and with them around a card, a leaf, a decal.
    Measured edge by edge (length-weighted mean of the cosines - summed
    normals cancel around any rim): a wall steeper than ~45 deg at the
    rim, a tube, a bowl, a scan with its floor cut away, reads as a hole."""
    n = _loop_normal(positions, loop)
    ln = float(np.linalg.norm(n))
    if ln < 1e-30:
        return False
    p = positions[loop].astype(np.float64)
    w = np.linalg.norm(np.roll(p, -1, axis=0) - p, axis=1)
    # A crack has no area to speak of, and its normal is noise: a hole.
    if 0.5 * ln < SLIT_RATIO * float(np.sum(w)) ** 2:
        return False
    lo = np.linalg.norm(owner_normals, axis=1)
    good = (lo > 1e-30) & (w > 0.0)
    if not good.any():
        return False
    cos = (owner_normals[good] @ (n / ln)) / lo[good]
    return float(np.sum(cos * w[good]) / np.sum(w[good])) > OUTLINE_COS


FAN_APEX_TRIES = 32      # apexes tried on a long rim; a short one tries every vertex


def _fan_loops(positions, indices, loops):
    """Append a fan over each loop; the hole runs against the faces' edge
    direction. The apex is the rim vertex whose fan folds the fewest
    triangles against the rim's normal (an L-shaped crack fans cleanly
    only from its inner corner). Existing buffer vertices only, so every
    attribute is in place."""
    new = []
    p = positions.astype(np.float64)
    for loop, _, _, _ in loops:
        rev = loop[::-1]
        n = len(rev)
        ref = -_loop_normal(positions, loop)
        q = p[rev]
        tries = range(n) if n <= FAN_APEX_TRIES else range(0, n, max(n // FAN_APEX_TRIES, 1))
        best, apex = None, 0
        for k in tries:
            i = np.arange(n - 1)
            i = i[(i != k) & (i + 1 != k)]
            tri_n = np.cross(q[i] - q[k], q[i + 1] - q[k])
            folded = int(np.count_nonzero(tri_n @ ref < 0.0))
            if best is None or folded < best:
                best, apex = folded, k
                if folded == 0:
                    break
        rev = rev[apex:] + rev[:apex]
        for i in range(1, n - 1):
            new.append((rev[0], rev[i], rev[i + 1]))
    if not new:
        return indices
    return np.concatenate([indices, np.asarray(new, dtype=indices.dtype).ravel()])


def _mesh_parts(pos_id, tris):
    """Connected part per vertex, joined through shared positions so a UV
    seam does not cut a card in two. Min-label hooking plus pointer jumping:
    a handful of rounds even on one large connected sheet."""
    label = np.arange(len(pos_id), dtype=np.int64)
    a = pos_id[tris[:, 0]]
    edges = (np.concatenate([a, a]),
             np.concatenate([pos_id[tris[:, 1]], pos_id[tris[:, 2]]]))
    while True:
        lu, lv = label[edges[0]], label[edges[1]]
        if np.array_equal(lu, lv):
            break
        low = np.minimum(lu, lv)
        np.minimum.at(label, lu, low)
        np.minimum.at(label, lv, low)
        while True:
            jumped = label[label]
            if np.array_equal(jumped, label):
                break
            label = jumped
    return label[pos_id]


def apply_sparse_option(options, positions, indices):
    """meshopt_SimplifySparse is a precondition, not a preference: valid only
    when the index buffer references part of the vertex buffer (it also makes
    target_error relative to that subset's extents). Decided from the buffers
    themselves, so any incoming bit is cleared first."""
    options &= ~MESHOPT_SPARSE
    if len(indices):
        used = np.zeros(positions.shape[0], dtype=bool)
        used[indices] = True
        if int(used.sum()) < positions.shape[0]:
            options |= MESHOPT_SPARSE
    return options


def as_c_float_p(np_array):
    arr = np.ascontiguousarray(np_array, dtype=np.float32)
    return arr.ctypes.data_as(c_float_p), arr


def as_c_uint_p(np_array):
    arr = np.ascontiguousarray(np_array, dtype=np.uint32)
    return arr.ctypes.data_as(c_uint_p), arr


def native_simplify_prune(positions, indices, prune_threshold):
    """meshopt_simplifyPrune: pre-pass that drops disconnected components
    smaller than prune_threshold (relative to mesh extents) and does nothing
    else. Independent of the MESHOPT_PRUNE flag, whose threshold is tied to
    Target Error."""
    lib = native_build._native_lib

    destination = np.zeros_like(indices)
    dest_ptr, destination = as_c_uint_p(destination)
    idx_ptr, indices = as_c_uint_p(indices)
    pos_ptr, positions = as_c_float_p(positions)

    count = lib.meshopt_simplifyPrune(
        dest_ptr, idx_ptr, len(indices),
        pos_ptr, positions.shape[0], positions.shape[1] * 4,
        float(prune_threshold),
    )
    return destination[:count]


def _position_groups(positions, scale=1e5):
    """Group vertices by position quantized to 1/scale. Returns the sort order,
    the group-start mask over it, and each sorted element's group
    representative. lexsort is stable, so the representative is the group's
    lowest original index."""
    q = np.rint(np.asarray(positions, dtype=np.float64) * scale).astype(np.int64)
    order = np.lexsort((q[:, 2], q[:, 1], q[:, 0]))
    sorted_q = q[order]
    starts = np.ones(len(order), dtype=bool)
    if len(order) > 1:
        np.any(sorted_q[1:] != sorted_q[:-1], axis=1, out=starts[1:])
    group = np.cumsum(starts) - 1
    return order, starts, group, order[starts][group]


def native_simplify_positions(positions, indices, target_index_count, target_error, options):
    lib = native_build._native_lib

    destination = np.zeros_like(indices)
    dest_ptr, destination = as_c_uint_p(destination)
    idx_ptr, indices = as_c_uint_p(indices)
    pos_ptr, positions = as_c_float_p(positions)

    result_error = ctypes.c_float(0.0)
    count = lib.meshopt_simplify(
        dest_ptr, idx_ptr, len(indices),
        pos_ptr, positions.shape[0], positions.shape[1] * 4,
        int(target_index_count), float(target_error), options, ctypes.byref(result_error),
    )
    return destination[:count], result_error.value


def build_seam_protect_lock(positions, uvs, has_uv, mat_ids=None,
                             protect_uv=True, protect_material=True):
    """The docs' 'protect specific seams' recipe: group vertices by exact
    position (_position_ids, matching the simplifier's PositionHasher::equal),
    flag any whose UV or material ID differs from another vertex at the same
    position. Used with Permissive, so collapses go through everywhere except
    across the flagged seams. The two clauses are separate switches: UV seams
    are an order of magnitude more numerous than material boundaries.
    Each vertex is compared to its group's representative, not pairwise: in a
    3+ wedge group the middle member goes unflagged, but that size is
    Kind_Locked anyway and the bit is only read on Kind_Seam || Kind_Locked.
    The copy is because _position_ids folds -0.0 in place."""
    lock = np.zeros(len(positions), dtype=np.uint8)
    if len(positions) == 0:
        return lock
    rep = _position_ids(np.array(positions, dtype=np.float32, copy=True))
    differs = np.zeros(len(positions), dtype=bool)
    if has_uv and protect_uv:
        # np.allclose's tolerances, matching the per-vertex call this replaces
        same = np.isclose(uvs, uvs[rep], rtol=1e-5, atol=1e-5)
        np.logical_or(differs, ~np.all(same, axis=1), out=differs)
    if mat_ids is not None and protect_material:
        np.logical_or(differs, mat_ids != mat_ids[rep], out=differs)
    lock[differs] |= native_build.MESHOPT_VERTEX_PROTECT
    lock[rep[differs]] |= native_build.MESHOPT_VERTEX_PROTECT
    return lock


def _build_attr_array(normals, uvs, has_uv, normal_weight, uv_weight, importance=None, importance_weight=0.0):
    """Assemble the interleaved attribute array + matching per-attribute
    weights that meshoptimizer expects. Optionally appends a vertex-color
    importance column: higher color (weighted) = costlier to collapse.
    `colors` adds the first layer's RGB so simplifyWithUpdate blends it - the
    header's rule is that a zero-weight attribute is not updated. Column order
    is load-bearing: the readback slices by it."""
    cols = [normals * normal_weight]
    if has_uv:
        cols.append(uvs * uv_weight)
    if importance is not None and importance_weight > 0.0:
        cols.append((importance * importance_weight).reshape(-1, 1))
    attrs = np.concatenate(cols, axis=1).astype(np.float32)
    weights = np.ones(attrs.shape[1], dtype=np.float32)
    return (np.ascontiguousarray(attrs), weights)


def build_importance_priority(importance, strength):
    """meshopt_SimplifyVertex_Priority on the brightest `strength` fraction of
    the painted vertices. The flag is one bit (fillVertexQuadrics: weight 1.0 vs
    1e-7), so the count is the only dial - a brightness threshold alone jumps to
    full effect on a binary mask, where every painted vertex clears it at once.
    Ties break on a hash of the index, or the subset clumps by vertex order."""
    if importance is None or strength <= 0.0 or len(importance) == 0:
        return None
    painted = np.flatnonzero(importance > 0.0)
    if painted.size == 0:
        return None
    scatter = (painted.astype(np.uint64) * np.uint64(2654435761)) & np.uint64(0xFFFFFFFF)
    order = np.lexsort((scatter, -importance[painted]))
    count = max(1, int(round(painted.size * min(float(strength), 1.0))))
    lock = np.zeros(len(importance), dtype=np.uint8)
    lock[painted[order[:count]]] |= native_build.MESHOPT_VERTEX_PRIORITY
    return lock


def apply_preprune(positions, indices, threshold, max_fraction):
    """meshopt_simplifyPrune, backed off until it removes no more than
    max_fraction of the triangles. The call returns the kept buffer, so the cost
    is measured rather than guessed and a probe is cheap. max_fraction >= 1
    means no budget. Returns (indices, threshold used, triangles removed)."""
    total = len(indices)
    if total == 0 or threshold <= 0.0:
        return indices, threshold, 0
    kept = native_simplify_prune(positions, indices, threshold)
    if max_fraction >= 1.0:
        return kept, threshold, (total - len(kept)) // 3
    limit = total * max_fraction
    for _ in range(8):
        if (total - len(kept)) <= limit or threshold <= 1e-4:
            break
        threshold *= 0.5
        kept = native_simplify_prune(positions, indices, threshold)
    return kept, threshold, (total - len(kept)) // 3


def simplify_to_target(call, target_index_count, target_error, steps=4,
                        tolerance=0.1):
    """meshopt's Prune drops whole components at once, so a pass can land far
    below the target - it cannot remove half a component. Prune is bounded by
    error_limit, which is target_error, so bisect that down until the count is
    back in range. Only the first call runs unless the pass overshoots.
    call(error) -> (indices, result_error). Returns (indices, result_error,
    error used, extra passes)."""
    result, error = call(target_error)
    floor = target_index_count * (1.0 - tolerance)
    if len(result) >= floor or target_error <= 0.0:
        return result, error, target_error, 0
    ceil = target_index_count * (1.0 + tolerance)
    best = (result, error, target_error, abs(len(result) - target_index_count))
    lo, hi = 0.0, target_error
    for i in range(steps):
        mid = 0.5 * (lo + hi)
        r, e = call(mid)
        gap = abs(len(r) - target_index_count)
        if gap < best[3]:
            best = (r, e, mid, gap)
        if len(r) < floor:
            hi = mid
        elif len(r) > ceil:
            lo = mid
        else:
            return r, e, mid, i + 1
    return best[0], best[1], best[2], steps


def native_simplify_attributes(positions, normals, uvs, has_uv, indices, target_index_count, target_error, options, normal_weight, uv_weight, vertex_lock=None, importance=None, importance_weight=0.0):
    lib = native_build._native_lib
    attrs, weights = _build_attr_array(normals, uvs, has_uv, normal_weight, uv_weight, importance, importance_weight)
    destination = np.zeros_like(indices)
    dest_ptr, destination = as_c_uint_p(destination)
    idx_ptr, indices = as_c_uint_p(indices)
    pos_ptr, positions = as_c_float_p(positions)
    attr_ptr, attrs = as_c_float_p(attrs)
    weight_ptr, weights = as_c_float_p(weights)
    if vertex_lock is not None:
        lock_arr = np.ascontiguousarray(vertex_lock, dtype=np.uint8)
        lock_ptr = lock_arr.ctypes.data_as(c_ubyte_p)
    else:
        lock_arr = None
        lock_ptr = None
    result_error = ctypes.c_float(0.0)
    count = lib.meshopt_simplifyWithAttributes(dest_ptr, idx_ptr, len(indices), pos_ptr, positions.shape[0], positions.shape[1] * 4, attr_ptr, attrs.shape[1] * 4, weight_ptr, attrs.shape[1], lock_ptr, int(target_index_count), float(target_error), options, ctypes.byref(result_error))
    return (destination[:count], result_error.value)


def unify_wedge_normals(positions, normals, new_normals, indices, new_positions):
    """The solve fits each wedge's normal on its own, so the two sides of a UV
    seam come back up to 32 degrees apart (ivy, 20%) and Blender marks every
    such edge sharp. Wedges that shared both position and normal in the source
    get the mean of their solved normals; a real hard edge, split in the
    source, stays split. So does a group spread wider than
    WEDGE_UNIFY_MAX_ANGLE, or one whose wedges' own faces point against each
    other: a face folded back onto its neighbour, and one normal across a fold
    makes Blender zero the fan (car: 2 zero corners -> 16 ungated, 8 with the
    angle alone). Faces against faces, not against the normal: foliage
    normals point away from the plant, not along the card (ivy: 61 edges kept
    sharp that way). Only corners the index buffer uses are touched."""
    if normals is None or len(indices) == 0:
        return new_normals
    tris = np.asarray(indices, dtype=np.int64).reshape(-1, 3)
    used = np.unique(tris)
    key = (_position_ids(positions[used]) * np.int64(len(used))
           + _position_ids(np.asarray(normals, dtype=np.float32)[used]))
    first, group = np.unique(key, return_index=True, return_inverse=True)[1:]
    group = group.ravel()
    if len(first) == len(used):
        return new_normals
    n = new_normals[used].astype(np.float64)
    mean = np.stack([np.bincount(group, weights=n[:, k], minlength=len(first))
                     for k in range(3)], axis=1)
    length = np.linalg.norm(mean, axis=1, keepdims=True)
    np.divide(mean, length, out=mean, where=length > 1e-12)
    spread = np.ones(len(first))
    np.minimum.at(spread, group, np.einsum('ij,ij->i', n, mean[group]))
    # Area-weighted normal of each wedge's own triangles, on the solved shape.
    v = np.asarray(new_positions, dtype=np.float64)[tris]
    cross = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])
    row = np.searchsorted(used, tris)
    face_n = np.stack([np.bincount(row.ravel(), weights=np.repeat(cross[:, k], 3),
                                   minlength=len(used)) for k in range(3)], axis=1)
    face_n /= np.maximum(np.linalg.norm(face_n, axis=1, keepdims=True), 1e-30)
    facing = np.ones(len(first))
    np.minimum.at(facing, group, np.einsum('ij,ij->i', face_n, face_n[first][group]))
    ok = ((length[:, 0] > 1e-12)
          & (spread >= np.cos(WEDGE_UNIFY_MAX_ANGLE))
          & (facing > WEDGE_FOLD_DOT))[group]
    out = np.array(new_normals, copy=True)
    out[used[ok]] = mean[group[ok]].astype(out.dtype, copy=False)
    return out


def native_simplify_with_update(positions, normals, uvs, has_uv, indices, target_index_count, target_error, options, normal_weight, uv_weight, vertex_lock=None, importance=None, importance_weight=0.0):
    """meshopt_simplifyWithUpdate moves vertices and attributes to fit the new
    topology instead of only picking among the originals - less UV and shape
    distortion at aggressive ratios. It mutates indices, positions and
    attributes in place, hence the private copies."""
    attrs, weights = _build_attr_array(normals, uvs, has_uv, normal_weight, uv_weight, importance, importance_weight)
    src_positions = positions
    positions = np.ascontiguousarray(positions, dtype=np.float32).copy()
    indices = np.ascontiguousarray(indices, dtype=np.uint32).copy()
    attrs = np.ascontiguousarray(attrs, dtype=np.float32)
    idx_ptr = indices.ctypes.data_as(c_uint_p)
    pos_ptr = positions.ctypes.data_as(c_float_p)
    attr_ptr = attrs.ctypes.data_as(c_float_p)
    weight_ptr, weights = as_c_float_p(weights)
    if vertex_lock is not None:
        lock_arr = np.ascontiguousarray(vertex_lock, dtype=np.uint8)
        lock_ptr = lock_arr.ctypes.data_as(c_ubyte_p)
    else:
        lock_arr = None
        lock_ptr = None
    result_error = ctypes.c_float(0.0)
    count = native_build._native_lib.meshopt_simplifyWithUpdate(idx_ptr, len(indices), pos_ptr, positions.shape[0], positions.shape[1] * 4, attr_ptr, attrs.shape[1] * 4, weight_ptr, attrs.shape[1], lock_ptr, int(target_index_count), float(target_error), options, ctypes.byref(result_error))
    new_indices = indices[:count]
    if normal_weight:
        new_normals = attrs[:, :3] / normal_weight
        lengths = np.linalg.norm(new_normals, axis=1, keepdims=True)
        np.divide(new_normals, lengths, out=new_normals, where=lengths > 1e-12)
        new_normals = unify_wedge_normals(src_positions, normals, new_normals, new_indices, positions)
    else:
        new_normals = np.array(normals, dtype=np.float32, copy=True)
    uv_cols = uvs.shape[1] if has_uv else 0
    if not has_uv:
        new_uvs = None
    elif uv_weight:
        new_uvs = attrs[:, 3:3 + uv_cols] / uv_weight
    else:
        new_uvs = np.array(uvs, dtype=np.float32, copy=True)
    new_colors = None
    return (positions, new_indices, new_normals, new_uvs, new_colors, result_error.value)


UV_ISLAND_TOL = 1.0 / 2048.0


UV_ISLAND_MIN_AREA = 1.0


UV_ISLAND_MIN_TRIS = 8


def _uv_vertex_ids(pos_id, uv):
    """Same id for wedges on one position with bit-identical UV: one vertex
    of the layout. Lowest member, as _position_ids."""
    b = np.ascontiguousarray(uv, dtype=np.float32).copy()
    b[b == 0.0] = 0.0
    b = b.view(np.uint32)
    key = (b[:, 0].astype(np.uint64) << np.uint64(32)) | b[:, 1].astype(np.uint64)
    uv_id = np.unique(key, return_inverse=True)[1].ravel().astype(np.uint64)
    key = pos_id.astype(np.uint64) * np.uint64(len(pos_id)) + uv_id
    first, inverse = np.unique(key, return_index=True, return_inverse=True)[1:]
    return first[inverse.ravel()].astype(np.int64, copy=False)


def _island_grid(island, spacing):
    """Offset per island: a cell of a cube grid, so one BVH answers 'nearest
    point on island I' and float32 stays fine (3203 islands: 15 cells a side)."""
    n = int(island.max()) + 1 if len(island) else 1
    k = max(1, int(np.ceil(n ** (1.0 / 3.0) - 1e-9)))
    i = np.arange(n, dtype=np.int64)
    return np.stack([i % k, (i // k) % k, i // (k * k)], axis=1) * spacing


def _tri_spread(points, src_tris, chunk=1 << 20):
    """Per triangle: centroid and the farthest corner from it, float32, in
    chunks - a 12M-triangle scan would gather 864 MB at once."""
    n, dim = len(src_tris), points.shape[1]
    cent = np.empty((n, dim), dtype=np.float32)
    half = np.empty(n, dtype=np.float32)
    for lo in range(0, n, chunk):
        q = points[src_tris[lo:lo + chunk]]
        c = q.mean(axis=1)
        cent[lo:lo + chunk] = c
        half[lo:lo + chunk] = np.sqrt(((q - c[:, None]) ** 2).sum(axis=2)).max(axis=1)
    return cent, half


def _tris_near(cent, half, tri_island, q_island, queries, radii, max_cells=4):
    """Indices of the triangles of the queries' islands that may hold a point
    within its radius of a query: a grid of cells the median radius plus the
    99th-percentile triangle wide, each query's cell and as many neighbours
    as its own radius needs; triangles wider than that are always in, and a
    query needing more than max_cells takes its whole island. A superset, so
    a BVH over it answers as one over all."""
    idx = np.flatnonzero(np.isin(tri_island, np.unique(q_island)))
    if not len(idx) or not len(queries):
        return idx[:0]
    h = half[idx]
    cap = float(np.percentile(h, 99))
    # The margin covers float32 centroids against float64 queries.
    size = max((float(np.median(radii)) + cap) * (1.0 + 1e-4), 1e-12)
    reach = np.ceil((radii + cap) / size).astype(np.int64)
    whole = reach > max_cells
    dim = queries.shape[1]
    origin = np.minimum(queries.min(axis=0), cent[idx].min(axis=0)) - size * (max_cells + 1)
    q_cell = np.floor((queries - origin) / size).astype(np.int64)
    t_cell = np.floor((cent[idx] - origin) / size).astype(np.int64)
    dims = np.maximum(q_cell.max(axis=0), t_cell.max(axis=0)) + 2 * max_cells + 3
    if float(np.prod(dims.astype(np.float64))) > 2.0 ** 62:
        return idx

    def key(c):
        k = np.zeros(len(c), dtype=np.int64)
        for d in range(dim):
            k = k * int(dims[d]) + c[:, d]
        return k

    hot = []
    for k in np.unique(reach[~whole]):
        span = np.arange(-k, k + 1)
        steps = np.stack(np.meshgrid(*[span] * dim, indexing='ij'), axis=-1).reshape(-1, dim)
        cells = q_cell[(reach == k) & ~whole]
        hot.append(key((cells[:, None, :] + steps[None]).reshape(-1, dim)))
    keep = h > cap
    if hot:
        keep |= np.isin(key(t_cell), np.unique(np.concatenate(hot)))
    if whole.any():
        keep |= np.isin(tri_island[idx], np.unique(q_island[whole]))
    return idx[keep]


def _bvh_over(coords, src_tris, sel, n_verts):
    """BVH over the source triangles sel, sharing their vertices; coords(v)
    gives the vertices' coordinates. Most of the mesh selected, every vertex
    goes in rather than paying for the compaction. None when sel is empty."""
    from mathutils.bvhtree import BVHTree
    if not len(sel):
        return None
    if 2 * len(sel) > len(src_tris):
        verts, local = np.arange(n_verts), src_tris[sel]
    else:
        verts, local = np.unique(src_tris[sel], return_inverse=True)
    return BVHTree.FromPolygons(coords(verts).tolist(),
                                local.reshape(-1, 3).tolist(), all_triangles=True)


def _barycentric_uv(tri_pos, tri_uv, q):
    """UV at q on each triangle; q lies on it (BVH nearest), degenerate
    triangles take their first corner."""
    a, b, c = tri_pos[:, 0], tri_pos[:, 1], tri_pos[:, 2]
    v0, v1, v2 = b - a, c - a, q - a
    d00 = np.einsum('ij,ij->i', v0, v0)
    d01 = np.einsum('ij,ij->i', v0, v1)
    d11 = np.einsum('ij,ij->i', v1, v1)
    d20 = np.einsum('ij,ij->i', v2, v0)
    d21 = np.einsum('ij,ij->i', v2, v1)
    den = d00 * d11 - d01 * d01
    ok = np.abs(den) > 1e-30
    safe = np.where(ok, den, 1.0)
    w1 = np.where(ok, (d11 * d20 - d01 * d21) / safe, 0.0)
    w2 = np.where(ok, (d00 * d21 - d01 * d20) / safe, 0.0)
    w = np.clip(np.stack([1.0 - w1 - w2, w1, w2], axis=1), 0.0, 1.0)
    w /= np.maximum(w.sum(axis=1, keepdims=True), 1e-30)
    return np.einsum('ij,ijk->ik', w, tri_uv)


def _repair_applies(repair_uv_islands, has_uv, options, protect_uv_seams):
    """Only an unprotected seam under Permissive can tear; anywhere else the
    repair would build its BVHs to find nothing."""
    return bool(repair_uv_islands and has_uv and not protect_uv_seams
                and options & native_build.MESHOPT_PERMISSIVE)


def repair_torn_uv_islands(src_pos, src_idx, src_uv, faces, row_src, row_pos,
                           row_uv):
    """Permissive without Protect UV Seams collapses across a seam: a LOD
    triangle keeps corners of two islands and its texture smears across the
    atlas. Each triangle takes the island most of its corners came from
    (three islands: the one nearest its centroid). A corner whose UV is off
    that island in UV space - another island's, or one Vertex Update solved
    between two - gets a copy of its row whose UV is the source's at the
    nearest point of the island. A corner of another island lying on this
    one's texels stays: foliage cards share one leaf, mirrored halves one
    layout, and such a triangle shows the right texture (ivy at 5%: area off
    its source UV 14% -> 43% when every such corner was re-read).
    Per UV channel, islands of that channel.
    src_*: the buffers the simplifier was handed (UVs as read). faces index
    rows; row_src is the source vertex behind each row, row_pos / row_uv its
    values after the simplify. Returns (faces, copy_of, uv, corners,
    triangles): copy_of maps every row, appended copies included, to the row
    it copies; uv covers them all."""
    from mathutils import Vector
    src_tris = np.asarray(src_idx, dtype=np.int64).reshape(-1, 3)
    tris = np.asarray(faces, dtype=np.int64).reshape(-1, 3).copy()
    n_w = len(src_pos)
    copy_of = np.arange(len(row_pos), dtype=np.int64)
    src_of = np.asarray(row_src, dtype=np.int64)
    uv_out = np.array(row_uv, dtype=np.float32, copy=True)
    corners_fixed = 0
    faces_fixed = np.zeros(len(tris), dtype=bool)
    if not len(src_tris) or not len(tris):
        return faces, copy_of, uv_out, 0, 0
    pos_id = _position_ids(np.array(src_pos, dtype=np.float32, copy=True))
    p64 = np.asarray(src_pos, dtype=np.float64)
    used = np.zeros(n_w, dtype=bool)
    used[src_tris.ravel()] = True
    lo = p64[used].min(axis=0)
    # Ample for a LOD vertex Vertex Update moved off the source's box.
    spacing = 4.0 * float(np.linalg.norm(p64[used].max(axis=0) - lo)) + 1e-6
    rel = p64 - lo
    row_rel = np.asarray(row_pos, dtype=np.float64) - lo
    cent3 = half3 = tri_area = None

    for ch in range(src_uv.shape[1] // 2):
        cols = slice(2 * ch, 2 * ch + 2)
        island = _mesh_parts(_uv_vertex_ids(pos_id, src_uv[:, cols]), src_tris)
        island = np.unique(island, return_inverse=True)[1].ravel()
        n_isl = int(island.max()) + 1

        ci = island[src_of[tris]]
        face = np.where((ci[:, 0] == ci[:, 1]) | (ci[:, 0] == ci[:, 2]),
                        ci[:, 0], ci[:, 1])
        odd = np.flatnonzero((ci[:, 0] != ci[:, 1]) & (ci[:, 0] != ci[:, 2])
                             & (ci[:, 1] != ci[:, 2]))
        # Nothing crossed a seam and no UV moved: every corner is its own.
        if (ci == face[:, None]).all() and not _uv_moved(
                uv_out[:, cols], src_uv[:, cols], src_of):
            continue

        uv_src = np.asarray(src_uv[:, cols], dtype=np.float64)
        tri_island = island[src_tris[:, 0]]
        grid = _island_grid(island, spacing)
        if cent3 is None:
            cent3, half3 = _tri_spread(rel, src_tris)
            tri_area = np.empty(len(src_tris))
            for k in range(0, len(src_tris), 1 << 20):
                q = rel[src_tris[k:k + (1 << 20)]]
                tri_area[k:k + (1 << 20)] = 0.5 * np.linalg.norm(
                    np.cross(q[:, 1] - q[:, 0], q[:, 2] - q[:, 0]), axis=1)
        span = float(np.ptp(uv_src[used], axis=0).max()) + 1.0

        def at3(v):
            return rel[v] + grid[island[v]]

        def at_uv(v):
            out = np.empty((len(v), 3))
            out[:, :2] = uv_src[v]
            out[:, 2] = island[v] * (4.0 * span)
            return out

        if len(odd):
            # Nearest island to the centroid among its corners' three; each
            # corner's own source point bounds the distance to its island.
            centre = row_rel[copy_of[tris[odd]]].mean(axis=1)
            reach = np.linalg.norm(rel[src_of[tris[odd]]] - centre[:, None], axis=2)
            bvh = _bvh_over(at3, src_tris, _tris_near(
                cent3, half3, tri_island, ci[odd].ravel(), np.repeat(centre, 3, axis=0),
                reach.ravel()), n_w)
            for k, f in enumerate(odd):
                dist = [bvh.find_nearest(Vector(centre[k] + grid[i]))[3] for i in ci[f]]
                face[f] = ci[f, int(np.argmin(dist))]

        # Per (row, island). Its own island, within UV_ISLAND_TOL of its
        # source UV: on it for sure. The rest ask a UV-space BVH, each island
        # on its own z so a query sees only it. Built whole: Vertex Update
        # moves a far LOD's UVs past their 1-ring (scan_bug: 8 of 4458 stay
        # inside it), and the queries cover the atlas.
        keys, inverse = np.unique(tris * n_isl + face[:, None], return_inverse=True)
        k_row, k_isl = np.divmod(keys, n_isl)
        own = island[src_of[k_row]] == k_isl
        drift = np.abs(uv_out[k_row, cols] - uv_src[src_of[k_row]]).max(axis=1)
        ask = np.flatnonzero(~own | (drift > UV_ISLAND_TOL))
        off = np.zeros(len(keys), dtype=bool)
        if len(ask):
            q_uv = uv_out[k_row[ask], cols].astype(np.float64)
            bvh_uv = _bvh_over(at_uv, src_tris, np.flatnonzero(
                np.isin(tri_island, np.unique(k_isl[ask]))), n_w)
            for j, (u, v) in zip(ask, q_uv):
                off[j] = bvh_uv is None or bvh_uv.find_nearest(
                    Vector((u, v, k_isl[j] * (4.0 * span))), UV_ISLAND_TOL)[2] is None
        bad = off[inverse.ravel()].reshape(tris.shape)
        # Another island's corner on an island this small against the
        # triangle stays: foliage cards under a far LOD's triangle. Pulled
        # onto one card, the triangle shows its border texels, often alpha
        # (ivy 5%: area off its source UV 14% -> 43%).
        p = row_rel[copy_of[tris]]
        lod_area = 0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
        isl_area = np.bincount(tri_island, weights=tri_area, minlength=n_isl)
        isl_tris = np.bincount(tri_island, minlength=n_isl)
        small = ((isl_area[face] < UV_ISLAND_MIN_AREA * lod_area)
                 | (isl_tris[face] < UV_ISLAND_MIN_TRIS))
        bad &= ~((ci != face[:, None]) & small[:, None])
        if not bad.any():
            continue
        f_idx, c_idx = np.nonzero(bad)
        rows = tris[f_idx, c_idx]
        target = face[f_idx]
        _, first, inverse = np.unique(rows * n_isl + target, return_index=True,
                                      return_inverse=True)
        u_rows, u_target = rows[first], target[first]
        inverse = inverse.ravel()
        # Two candidates per corner, both on the island: the source's UV at
        # the nearest point in 3D, and the nearest point in UV space to the
        # UV it has. The one nearer the triangle's other, sound corners
        # wins - a triangle stays compact in UV. Read off in 3D, a corner of
        # a wrapped island (a head) can land across the seam on the island's
        # far border (head 5%: area off its source UV 2.0% -> 5.8%); pulled
        # in UV, a blend of two islands lands on an arbitrary border point
        # (scan_bug's face stayed broken).
        sound = ~bad[f_idx]                         # (corners, 3)
        sound[np.arange(len(f_idx)), c_idx] = False
        others = uv_out[tris[f_idx], cols].astype(np.float64)
        ref = np.zeros((len(u_rows), 2))
        cnt = np.zeros(len(u_rows))
        np.add.at(ref, inverse, (others * sound[:, :, None]).sum(axis=1))
        np.add.at(cnt, inverse, sound.sum(axis=1))
        has = cnt > 0
        ref[has] /= cnt[has, None]

        # In 3D: a corner of the triangle's own island bounds the distance,
        # its source point lies on the island.
        p_q = row_rel[copy_of[u_rows]]
        home = (ci[f_idx] == target[:, None])
        gap = np.where(home, np.linalg.norm(rel[src_of[tris[f_idx]]] - p_q[inverse][:, None],
                                            axis=2), np.inf).min(axis=1)
        bound = np.full(len(u_rows), np.inf)
        np.minimum.at(bound, inverse, gap)
        sel3 = _tris_near(cent3, half3, tri_island, u_target, p_q, bound)
        bvh = _bvh_over(at3, src_tris, sel3, n_w)
        hit_tri = np.empty(len(u_rows), dtype=np.int64)
        hit_loc = np.empty((len(u_rows), 3))
        for j, i in enumerate(u_target):
            loc, _, t, _ = bvh.find_nearest(Vector(p_q[j] + grid[i]))
            hit_tri[j] = sel3[t]
            hit_loc[j] = tuple(loc)
        hit_loc -= grid[u_target]
        corner = src_tris[hit_tri]
        read = _barycentric_uv(
            rel[corner], np.asarray(src_uv, dtype=np.float64)[corner][:, :, cols],
            hit_loc)

        # In UV: only worth a look within |read - ref| + |uv - ref| of the
        # UV it has; anything further loses to read anyway.
        near = np.full((len(u_rows), 2), np.inf)
        cur = uv_out[u_rows, cols].astype(np.float64)
        lim = (np.linalg.norm(read - ref, axis=1) + np.linalg.norm(cur - ref, axis=1))
        # The UV BVH above holds every bad pair's island: they all asked.
        for j in np.flatnonzero(has):
            loc = bvh_uv.find_nearest(
                Vector((cur[j, 0], cur[j, 1], u_target[j] * (4.0 * span))), lim[j])[0]
            if loc is not None:
                near[j] = (loc.x, loc.y)
        pick_near = has & (np.linalg.norm(near - ref, axis=1)
                           < np.linalg.norm(read - ref, axis=1))
        new_uv = uv_out[u_rows].copy()
        new_uv[:, cols] = np.where(pick_near[:, None], near, read)
        base = len(copy_of)
        copy_of = np.concatenate([copy_of, copy_of[u_rows]])
        src_of = np.concatenate([src_of, src_of[u_rows]])
        uv_out = np.concatenate([uv_out, new_uv.astype(np.float32)])
        tris[f_idx, c_idx] = base + inverse
        corners_fixed += len(rows)
        faces_fixed[f_idx] = True

    return (tris.ravel().astype(np.uint32), copy_of, uv_out, corners_fixed,
            int(faces_fixed.sum()))


def _uv_moved(row_uv, src_uv, src_of):
    """Any row whose UV is no longer its source vertex's: Vertex Update ran."""
    return not np.array_equal(np.asarray(row_uv, dtype=np.float32),
                              np.asarray(src_uv, dtype=np.float32)[src_of])


def _select_only(obj):
    view_layer = bpy.context.view_layer
    for o in view_layer.objects:
        o.select_set(o == obj)
    view_layer.objects.active = obj


PANEL_MIN_SIZE = 0.05                 # sqrt(area) as a fraction of the bbox diagonal


PANEL_MIN_SMEAR = 0.6                 # share of the panel's area that must be smeared


def _planar_patches(bm, tol):
    """Groups of faces lying in one plane within `tol`, grown from the running
    mean normal (not pairwise, or a cylinder would grow into one long strip)."""
    seen, out = set(), []
    for face in bm.faces:
        if face.index in seen:
            continue
        mean = face.normal.copy()
        patch, queue = [face], [face]
        seen.add(face.index)
        while queue:
            current = queue.pop()
            for edge in current.edges:
                for other in edge.link_faces:
                    if other.index in seen:
                        continue
                    if other.normal.angle(mean, math.pi) <= tol:
                        seen.add(other.index)
                        patch.append(other)
                        queue.append(other)
                        mean = (mean * (len(patch) - 1) + other.normal).normalized()
        out.append((patch, mean))
    return out


def flatten_planar_panels(obj, bevel_ratio=0.02):
    """Set the corner normals of flat panels from their own plane - by hand,
    Alt+N > Set from Faces. Simplification collapses a chamfer strip into one
    huge triangle whose gradient then smears across the panel. A patch counts
    as a panel only when the faces across its border are slivers under
    bevel_ratio of its area - a chamfer, not a discretised cylinder."""
    me = obj.data
    if not me.polygons or not hasattr(me, "corner_normals"):
        return 0

    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        bm.faces.ensure_lookup_table()
        coords = [v.co for v in bm.verts]
        if not coords:
            return 0
        diagonal = math.sqrt(sum(
            (max(c[i] for c in coords) - min(c[i] for c in coords)) ** 2
            for i in range(3)))
        if diagonal <= 0.0:
            return 0

        normals = [me.corner_normals[i].vector.copy() for i in range(len(me.loops))]
        flattened = 0
        for patch, mean in _planar_patches(bm, PANEL_PLANE_TOL):
            if len(patch) < 2:
                continue
            area = sum(f.calc_area() for f in patch)
            if math.sqrt(area) / diagonal < PANEL_MIN_SIZE:
                continue
            drift = max(normals[loop.index].angle(mean, 0.0)
                        for f in patch for loop in f.loops)
            if drift < PANEL_MIN_DRIFT:
                continue
            # How much of the panel the gradient covers. While the chamfer is
            # still tessellated only the rim blends; once it collapses the
            # smear spreads over the whole face.
            smeared = sum(f.calc_area() for f in patch
                          if max(normals[loop.index].angle(mean, 0.0)
                                 for loop in f.loops) > PANEL_OFF_PLANE)
            if smeared < PANEL_MIN_SMEAR * area:
                continue
            inside = {f.index for f in patch}
            neighbours = {f.index: f for e in bm.edges
                          if len([x for x in e.link_faces if x.index in inside]) == 1
                          for f in e.link_faces if f.index not in inside}
            if not neighbours:
                continue
            ratios = sorted(f.calc_area() / area for f in neighbours.values())
            if ratios[len(ratios) // 2] > bevel_ratio:
                continue
            for f in patch:
                for loop in f.loops:
                    normals[loop.index] = mean
            flattened += 1
    finally:
        bm.free()

    if flattened:
        me.normals_split_custom_set(normals)
    return flattened


def generate_normals(obj, crease_angle, smoothing):
    """Per-corner normals from meshoptimizer as custom split normals; False
    when the build lacks the export. Edges above crease_angle stay hard;
    smoothing is a Laplacian relaxation weighted by normal alignment, so
    creases survive it. Custom normals override sharp edges - this replaces
    edge marking rather than adding to it."""
    fn = native_build.generate_normals_fn()
    if fn is None:
        return False
    me = obj.data
    me.calc_loop_triangles()
    tri_count = len(me.loop_triangles)
    vert_count = len(me.vertices)
    if tri_count == 0 or vert_count == 0:
        return False

    indices = np.empty(tri_count * 3, dtype=np.uint32)
    me.loop_triangles.foreach_get("vertices", indices)
    loops = np.empty(tri_count * 3, dtype=np.int32)
    me.loop_triangles.foreach_get("loops", loops)
    positions = np.empty(vert_count * 3, dtype=np.float32)
    me.vertices.foreach_get("co", positions)

    result = np.empty(tri_count * 3 * 3, dtype=np.float32)
    fn(result.ctypes.data_as(c_float_p),
       indices.ctypes.data_as(c_uint_p), tri_count * 3,
       positions.ctypes.data_as(c_float_p), vert_count, 12,
       ctypes.c_float(crease_angle), ctypes.c_float(smoothing))

    # One normal per triangle corner comes back; Blender wants one per loop.
    # loop_triangles carries the mapping, so this holds for ngons too.
    loop_normals = np.zeros((len(me.loops), 3), dtype=np.float32)
    loop_normals[loops] = result.reshape(-1, 3)
    # A flat-shaded face ignores custom normals, so make sure none are left.
    me.polygons.foreach_set("use_smooth", np.ones(len(me.polygons), dtype=np.int32))
    me.normals_split_custom_set(loop_normals)
    return True


NATIVE_UNION = True


_RELAX_LATER = []


def relax_normals_on_marks(obj, smoothing):
    """meshopt_generateNormals' scheme (tangentspace.cpp, v1.3) with the
    mesh's own hard edges instead of its crease angle: corners at a vertex
    share a normal unless a sharp, border or non-manifold edge separates
    them; that normal sums the face normals weighted by corner angle x the
    product of the corner's two edges (needles weigh little); then
    `smoothing` passes pull the two corner groups of every face edge
    together, weight = alignment^2 (none past 90 deg), step 0.5 per pass.
    meshopt itself takes only an angle, so Sharp Loops' marks need this.
    Written as custom split normals; returns False on an empty mesh. Inside
    relax_once only noted, done at its end."""
    if _RELAX_LATER:
        _RELAX_LATER[-1][obj.as_pointer()] = (obj, smoothing)
        return True
    me = obj.data
    nl, np_, ne, nv = len(me.loops), len(me.polygons), len(me.edges), len(me.vertices)
    if not nl or not np_:
        return False
    co = np.empty(nv * 3, np.float64); me.vertices.foreach_get("co", co); co = co.reshape(-1, 3)
    lv = np.empty(nl, np.int64); me.loops.foreach_get("vertex_index", lv)
    le = np.empty(nl, np.int64); me.loops.foreach_get("edge_index", le)
    start = np.empty(np_, np.int64); me.polygons.foreach_get("loop_start", start)
    total = np.empty(np_, np.int64); me.polygons.foreach_get("loop_total", total)
    sharp = np.zeros(ne, bool)
    try:
        me.edges.foreach_get("use_edge_sharp", sharp)
    except Exception:
        pass
    face = np.repeat(np.arange(np_), total)
    pos_in = np.arange(nl) - start[face]
    nxt = start[face] + (pos_in + 1) % total[face]
    prv = start[face] + (pos_in - 1) % total[face]
    # corner groups: union across soft manifold edges (face normals, the
    # weighting and the passes: _relax_py / the library; bincount adds in
    # np.add.at's order, slow on numpy 1.24)
    edge_faces = np.bincount(le, minlength=ne)
    soft = (~sharp[le]) & (edge_faces[le] == 2)
    # a soft edge's two corners (lf < lg), edges in the order of their lf
    pair = np.flatnonzero(soft)
    pair = pair[np.argsort(le[pair], kind='stable')].reshape(-1, 2)
    pair = pair[np.argsort(pair[:, 0], kind='stable')]
    lf, lg = pair[:, 0], pair[:, 1]
    # lf runs a->b in its face, lg b->a in the other: a meets next(lg), b meets next(lf)
    xs = np.stack([lf, nxt[lf]], axis=1).ravel()
    ys = np.stack([nxt[lg], lg], axis=1).ravel()
    keep = lv[xs] == lv[ys]
    group = None
    if NATIVE_UNION:
        from . import core_native
        group = core_native.union_pairs(nl, xs[keep], ys[keep])
    if group is None:
        parent = list(range(nl))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for x, y in zip(xs[keep].tolist(), ys[keep].tolist()):
            rx, ry = find(x), find(y)
            if rx != ry:
                parent[rx] = ry
        group = np.fromiter((find(i) for i in range(nl)), dtype=np.int64, count=nl)
    loop_normals = None
    if NATIVE_RELAX and _probe("relax"):
        from . import core_native
        loop_normals = core_native.relax_normals(co, lv, nxt, prv, face, np_, group, smoothing,
                                                 min(int(math.ceil(smoothing)), 10))
    if loop_normals is None:
        loop_normals = _relax_py(co, lv, nxt, prv, face, np_, nl, group, smoothing)
    me.polygons.foreach_set("use_smooth", np.ones(np_, dtype=np.int32))
    me.normals_split_custom_set(loop_normals)
    return True


NATIVE_RELAX = True     # relax_normals_on_marks' numbers in the library (stands turn it off)


def _probe(name):
    """native_probe's answer for a fast path copying another's arithmetic."""
    try:
        from . import native_probe
    except ImportError:
        return False
    return native_probe.passed(name)


def _relax_py(co, lv, nxt, prv, face, np_, nl, group, smoothing):
    """relax_normals_on_marks after its corner groups: the corner normals
    (nl, 3) float32. The library's lodgen_tools_relax_normals runs the same
    steps in the same order; change one, change the other."""
    # face normals from the positions (Newell), not the stored ones
    p0, p1 = co[lv], co[lv[nxt]]
    cross = np.stack([(p0[:, 1] - p1[:, 1]) * (p0[:, 2] + p1[:, 2]),
                      (p0[:, 2] - p1[:, 2]) * (p0[:, 0] + p1[:, 0]),
                      (p0[:, 0] - p1[:, 0]) * (p0[:, 1] + p1[:, 1])], axis=1)
    fn = _sum_rows(face, cross, np_)
    fl = np.linalg.norm(fn, axis=1)
    fn = fn / np.maximum(fl, 1e-30)[:, None]
    # angle x edge-length weighting
    e1 = co[lv[nxt]] - co[lv]
    e2 = co[lv[prv]] - co[lv]
    l1 = np.linalg.norm(e1, axis=1); l2 = np.linalg.norm(e2, axis=1)
    dpl = l1 * l2
    cosa = np.einsum("ij,ij->i", e1, e2) / np.maximum(dpl, 1e-30)
    w = np.arccos(np.clip(cosa, -1.0, 1.0)) * dpl
    w[fl[face] <= 0.0] = 0.0
    acc = _sum_rows(group, fn[face] * w[:, None], nl)
    roots = np.unique(group)
    ln = np.linalg.norm(acc[roots], axis=1)
    bad = ln <= 1e-30
    acc[roots] = acc[roots] / np.maximum(ln, 1e-30)[:, None]
    if bad.any():
        acc[roots[bad]] = fn[face[roots[bad]]]
    passes = min(int(math.ceil(smoothing)), 10)
    ga, gb = group, group[nxt]
    for k in range(passes):
        alpha = 0.5 * min(smoothing - k, 1.0)
        na, nb = acc[ga], acc[gb]
        dp = np.einsum("ij,ij->i", na, nb)
        wt = np.where(dp > 0.0, dp * dp, 0.0)
        d = (nb - na) * wt[:, None]
        delta = _sum_rows(np.r_[ga, gb], np.r_[d, -d], nl)
        cnt = np.bincount(np.r_[ga, gb], minlength=nl).astype(np.float64)
        upd = cnt[roots] > 0
        r = roots[upd]
        v = acc[r] + delta[r] * (alpha / cnt[r])[:, None]
        vl = np.linalg.norm(v, axis=1)
        acc[r] = np.where(vl[:, None] > 1e-30, v / np.maximum(vl, 1e-30)[:, None], acc[r])
    return acc[group].astype(np.float32)


def apply_normals_mode(obj, normals_mode, smooth_angle, flatten_panels=False, panel_bevel_ratio=0.02, smoothing=1.5, texture_size=0, texture_area_scale=1.0):
    """Apply the selected Light normal mode after welding and the Decimate finish."""
    fallback = False
    if normals_mode == 'RECALC_SMOOTH':
        fallback = not generate_normals(obj, smooth_angle, smoothing)
        if fallback:
            print('[LOD Generator] meshopt_generateNormals is missing from this build - using Auto Smooth instead')
    if normals_mode == 'RECALC' or fallback:
        _select_only(obj)
        me = obj.data
        me.shade_smooth()
        me.set_sharp_from_angle(angle=smooth_angle)
    elif normals_mode == 'RECALC_LOOPS':
        marker = sharp_loops
        settings = SimpleNamespace(angle_hi=smooth_angle, texture_size=texture_size, texture_area_scale=texture_area_scale)
        marker.process_object(obj, settings)
        if smoothing > 0.0:
            relax_normals_on_marks(obj, smoothing)
    if flatten_panels and normals_mode not in {'PRESERVE', 'RECALC_SMOOTH'}:
        flatten_planar_panels(obj, panel_bevel_ratio)


def mesh_tri_count(me):
    """Triangle count of a freshly built LOD mesh (no caching - unlike the
    panel's counter in __init__.py, this runs once per generation)."""
    n_polys = len(me.polygons)
    if n_polys == 0:
        return 0
    totals = np.empty(n_polys, dtype=np.int32)
    me.polygons.foreach_get("loop_total", totals)
    return int(np.maximum(totals - 2, 0).sum())


DECIMATE_IMPORTANCE_GROUP = "SF_DecimateImportance"


def build_decimate_importance_group(obj, importance, lock_threshold=None):
    """Feed the importance map to Blender's Decimate as a vertex group. Per
    bmesh_decimate_collapse.cc the cost is edge_length * (2 - w1 - w2) and a
    weight of exactly 0 never collapses - the inverse of 'white = important',
    so this stores (1 - importance). Zero is only reached when the user asked
    for the hard lock; otherwise white would stall the finish pass."""
    weights = 1.0 - np.clip(np.asarray(importance, dtype=np.float32), 0.0, 1.0)
    if lock_threshold is not None:
        weights = np.where(importance >= lock_threshold, 0.0, np.maximum(weights, 1e-3))
    else:
        weights = np.maximum(weights, 1e-3)

    group = obj.vertex_groups.new(name=DECIMATE_IMPORTANCE_GROUP)
    zero_idx = np.flatnonzero(weights <= 0.0)
    if zero_idx.size:
        group.add(zero_idx.tolist(), 0.0, 'REPLACE')
    # Quantized buckets: one add() call per distinct weight instead of one per
    # vertex - the Python call overhead dominates on dense meshes, and 1/64
    # resolution is far finer than this cost term needs.
    rest = np.flatnonzero(weights > 0.0)
    if rest.size:
        buckets = np.clip(np.rint(weights[rest] * 64.0).astype(np.int32), 1, 64)
        for b in np.unique(buckets):
            group.add(rest[buckets == b].tolist(), float(b) / 64.0, 'REPLACE')
    return group


def decimate_to_target(obj, target_tris, vertex_group=None, vertex_group_factor=1.0):
    """Finishing pass with Blender's Decimate (Collapse) for when meshoptimizer
    stalls above the target, stuck on attribute seams. Permissive and Sloppy
    collapse across them and smear the texture; Decimate interpolates UVs along
    the collapsed edge. Needs the mesh already welded."""
    me = obj.data
    current = mesh_tri_count(me)
    if target_tris < 1 or current <= target_tris:
        return current

    _select_only(obj)
    mod = obj.modifiers.new("SF_DecimateFinish", 'DECIMATE')
    mod.decimate_type = 'COLLAPSE'
    mod.ratio = target_tris / current
    mod.use_collapse_triangulate = True
    if vertex_group is not None:
        mod.vertex_group = vertex_group
        # Blender clamps this at 1000; our 0-1 strength maps so that the 0.5
        # default lands on Blender's own default factor of 1.0.
        mod.vertex_group_factor = min(1000.0, max(0.0, vertex_group_factor) * 2.0)
    # A failed apply leaves the modifier live on the LOD and the caller's
    # count is then the buffer's; drop it so the mesh matches the number.
    try:
        bpy.ops.object.modifier_apply(modifier=mod.name)
    except Exception:
        stale = obj.modifiers.get(mod.name)
        if stale is not None:
            obj.modifiers.remove(stale)
        raise
    return mesh_tri_count(obj.data)


_WELD_MAX_CELL = 64


class WeldTooDense(Exception):
    pass


class SimplifyEmpty(Exception):
    """The simplifier returned no triangles at all. Prune deletes whole
    disconnected components once the error budget covers them, so a large
    Target Error can take the last one with it."""


NATIVE_WELD = True      # _distance_pairs / the weld's grouping in the library (stands turn it off)


def _distance_pairs(pos, threshold):
    """Index pairs closer than threshold, via 8 grids of cell size 2*threshold
    shifted half a cell in each combination of axes. Per axis two close
    coordinates share a cell in at least one of the two offsets, so nothing is
    missed; a single grid misses any pair straddling a cell edge. In the
    library when it has it: the same cells (hash and all), the same
    distances in pos's own precision, the same pairs."""
    if NATIVE_WELD and threshold > 0.0 and _probe("weld"):
        from . import core_native
        got = core_native.close_pairs(pos, threshold, _WELD_MAX_CELL)
        if got is not None:
            if got[0] == 'dense':
                raise WeldTooDense(f"{got[1]} positions within {threshold} of each other")
            return got[1]
    cell_size = 2.0 * threshold
    scaled = np.asarray(pos, dtype=np.float64) / cell_size
    found = []
    for offset in np.ndindex(2, 2, 2):
        cell = np.floor(scaled + np.array(offset) * 0.5).astype(np.int64)
        # Cell coordinates hashed into one key: sorting one column is much
        # cheaper than lexsort over three, and that sort is the whole cost
        # here. A collision only costs time - the distance test drops the pair.
        key = ((cell[:, 0].astype(np.uint64) * np.uint64(73856093))
               ^ (cell[:, 1].astype(np.uint64) * np.uint64(19349663))
               ^ (cell[:, 2].astype(np.uint64) * np.uint64(83492791)))
        order = np.argsort(key, kind='stable')
        sorted_key = key[order]
        starts = np.ones(len(order), dtype=bool)
        if len(order) > 1:
            np.not_equal(sorted_key[1:], sorted_key[:-1], out=starts[1:])
        sizes = np.diff(np.append(np.flatnonzero(starts), len(order)))
        biggest = int(sizes.max(initial=0))
        if biggest > _WELD_MAX_CELL:
            raise WeldTooDense(f"{biggest} positions within {threshold} of each other")
        if biggest < 2:
            continue
        # Single-point cells pair with nothing and are nearly all of them;
        # dropping them keeps the strides below off the full vertex count.
        group = np.cumsum(starts) - 1
        crowded = np.repeat(sizes > 1, sizes)
        sub_order, sub_group = order[crowded], group[crowded]
        # Every pair inside a cell, as (element, element d places later in the
        # same cell) for each stride - no Python loop over the cells.
        for stride in range(1, biggest):
            same = sub_group[:-stride] == sub_group[stride:]
            if not same.any():
                continue
            a, b = sub_order[:-stride][same], sub_order[stride:][same]
            close = np.linalg.norm(pos[a] - pos[b], axis=1) <= threshold
            if close.any():
                found.append(np.stack([a[close], b[close]], axis=1))
    if not found:
        return np.zeros((0, 2), dtype=np.int64)
    # A pair the offsets found more than once can come back either way round.
    return np.unique(np.sort(np.concatenate(found), axis=1), axis=0)


def _union_labels(labels, pairs):
    """Merge the label of each pair, then renumber the survivors from 0. The
    loop runs over pairs, which are few; resolving the chains afterwards is
    pointer jumping over the whole label array, since a Python find() per label
    is minutes on a dense mesh."""
    parent = np.arange(int(labels.max()) + 1, dtype=np.int64)

    def root(x):
        while parent[x] != x:
            x = parent[x]
        return x

    for a, b in pairs:
        ra, rb = root(labels[a]), root(labels[b])
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    # A parent always points at a smaller label, so this settles in a few
    # passes however the pairs chained together.
    while True:
        nxt = parent[parent]
        if np.array_equal(nxt, parent):
            break
        parent = nxt
    _, renumbered = np.unique(parent, return_inverse=True)
    return renumbered[labels]


def _weld_labels(positions, threshold):
    """weld_position_buffers' grouping in Python: (label per vertex, lowest
    vertex per label)."""
    order, starts, group, _ = _position_groups(positions, scale=1e9)
    rep = order[starts]
    labels = np.empty(len(positions), dtype=np.int64)
    labels[order] = group
    if threshold > 0.0 and len(rep) > 1:
        pairs = _distance_pairs(positions[rep], float(threshold))
        if len(pairs):
            labels = _union_labels(labels, rep[pairs])
            # Survivor per group is again its lowest index, and the labels come
            # back renumbered, so first-occurrence order is the new numbering.
            _, rep = np.unique(labels, return_index=True)
    return labels, rep


def weld_position_buffers(positions, faces, threshold):
    """Merge by Distance on the buffers, before the mesh is built. One vertex
    survives per group of positions within the threshold; corner_attr keeps the
    corner->vertex map, so UVs, normals and material IDs stay per corner and
    nothing is averaged. Degenerate triangles are dropped, duplicate faces are
    not. Returns (positions, faces, corner_attr, rep) or None when nothing is
    coincident; rep maps each survivor back to its original vertex."""
    faces = np.asarray(faces)
    if len(positions) == 0 or len(faces) == 0:
        return None
    got = None
    if NATIVE_WELD and _probe("weld"):
        from . import core_native
        got = core_native.weld(positions, threshold, 1e9, _WELD_MAX_CELL)
        if got is not None and got[0] == 'dense':
            raise WeldTooDense(f"{got[1]} positions within {float(threshold)} of each other")
    if got is not None:
        # _weld_labels' grouping, pairs, union and renumbering in one call
        _, labels, rep = got
    else:
        labels, rep = _weld_labels(positions, threshold)

    if len(rep) == len(positions):
        return None
    welded = labels[faces].astype(np.uint32)
    keep = ((welded[:, 0] != welded[:, 1]) & (welded[:, 1] != welded[:, 2])
            & (welded[:, 0] != welded[:, 2]))
    welded = welded[keep]
    # A survivor can appear only in triangles the line above dropped; leaving it
    # in ships loose vertices. corner_attr is pre-weld numbering, untouched.
    used = np.zeros(len(rep), dtype=bool)
    used[welded.ravel()] = True
    if not used.all():
        remap = np.full(len(rep), -1, dtype=np.int64)
        remap[used] = np.arange(int(used.sum()), dtype=np.int64)
        welded = remap[welded].astype(np.uint32)
        rep = rep[used]
    return (positions[rep], welded,
            faces[keep].ravel().astype(np.uint32), rep)


def drop_loose_verts(obj):
    """Blender's Decimate and its remove_doubles both leave vertices no face
    uses; they ship as dead weight and inflate the vertex count. The Edit Mode
    operator for the same reason merge_by_distance uses one - a bmesh round trip
    costs custom split normals. use_edges too, or a vertex still held by a wire
    edge is not loose by the operator's definition and stays. Returns how many
    went."""
    me = obj.data
    if not me.polygons or not me.vertices:
        return 0
    idx = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("vertex_index", idx)
    used = np.zeros(len(me.vertices), dtype=bool)
    used[idx] = True
    n = int((~used).sum())
    if n == 0:
        return 0
    view_layer = bpy.context.view_layer
    for o in view_layer.objects:
        o.select_set(o == obj)
    view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.mesh.delete_loose(use_verts=True, use_edges=True, use_faces=False)
    bpy.ops.object.mode_set(mode='OBJECT')
    return n


def merge_by_distance(obj, threshold):
    """Weld on the finished object - the fallback for when
    weld_position_buffers declines the job as too dense. The Edit Mode operator
    on purpose: bmesh.ops.remove_doubles and the Weld modifier both damage more
    of the custom split normals written just before."""
    view_layer = bpy.context.view_layer
    for o in view_layer.objects:
        o.select_set(o == obj)
    view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.mesh.remove_doubles(threshold=threshold)
    bpy.ops.object.mode_set(mode='OBJECT')


def deselect_mesh_elements(me):
    """A freshly built LOD arrives selected. Drops the .select_* attributes,
    where the selection lives - absent means nothing is selected;
    foreach_set("select", ...) reads a bool array as ints and can fault on a
    dense mesh. Matched while iterating, never by name: attributes.get(
    ".select_edge") reports another attribute's data type in Blender 5.0."""
    doomed = [attr for attr in me.attributes
              if attr.name in {".select_vert", ".select_edge", ".select_poly"}]
    for attr in doomed:
        me.attributes.remove(attr)


def build_object_from_buffers(name, collections, positions, faces, normals=None, uvs=None,
                               materials=None, mat_ids=None, uv_info=None,
                               colors=None, color_info=None, corner_attr=None,
                               notes=None):
    """positions and colors are indexed by the mesh's own vertices; normals,
    uvs and mat_ids by corner_attr, which after weld_position_buffers is no
    longer the same numbering. Without it the two coincide, as they do
    straight out of compact_after_simplify. notes gets 'normals_failed' when
    the custom normals are refused."""
    mesh = bpy.data.meshes.new(name)
    # An exception past this point would leave a mesh with no users in the
    # file until the next save purges it.
    try:
        _fill_mesh_from_buffers(mesh, name, positions, faces, normals, uvs,
                                materials, mat_ids, uv_info, colors,
                                color_info, corner_attr, notes)
    except Exception:
        bpy.data.meshes.remove(mesh)
        raise
    obj = bpy.data.objects.new(name, mesh)
    for collection in collections:
        collection.objects.link(obj)
    return obj


def _fill_mesh_from_buffers(mesh, name, positions, faces, normals, uvs,
                            materials, mat_ids, uv_info, colors, color_info,
                            corner_attr, notes):
    # foreach_set, not from_pydata: the latter needs the buffers as Python
    # lists, which on a multi-million-triangle LOD costs more than everything
    # else here. Triangles only, so the polygon offsets are a stride of 3.
    n_loops = len(faces) * 3
    mesh.vertices.add(len(positions))
    mesh.loops.add(n_loops)
    mesh.polygons.add(len(faces))
    mesh.vertices.foreach_set("co", np.ascontiguousarray(positions, dtype=np.float32).ravel())
    mesh.loops.foreach_set("vertex_index", np.ascontiguousarray(faces, dtype=np.int32).ravel())
    mesh.polygons.foreach_set("loop_start", np.arange(0, n_loops, 3, dtype=np.int32))
    # Smooth exactly when custom split normals follow: they are packed against
    # each corner's computed normal, and on a flat face that base differs per
    # corner - such a LOD reads back split at nearly every corner.
    mesh.polygons.foreach_set(
        "use_smooth", np.full(len(faces), normals is not None, dtype=np.int32))
    mesh.update(calc_edges=True)

    # Corner -> attribute row, for writing the per-corner layers below.
    corner_vert = np.ascontiguousarray(
        faces if corner_attr is None else corner_attr, dtype=np.int64).ravel()

    blank = list(uv_info["blank"]) if uv_info and uv_info.get("blank") else []
    if uvs is not None or blank:
        # uvs is (N, 2*num_layers); uv_info carries the source layers' names
        # and active/active_render flags so the LOD matches the original.
        names = uv_info["names"] if uv_info and uv_info["names"] else (
            [] if blank else ["UVMap"])
        num_layers = uvs.shape[1] // 2 if uvs is not None else 0
        plan = [(names[k] if k < len(names) else f"UVMap.{k:03d}", k)
                for k in range(num_layers)]
        # Ascending source positions, or active_index addresses the wrong layer.
        for pos, blank_name in blank:
            plan.insert(min(pos, len(plan)), (blank_name, None))
        for layer_name, col in plan:
            uv_layer = mesh.uv_layers.new(name=layer_name)
            if col is None:
                flat = np.tile(_DEFAULT_QUAD_UV[:3], (len(mesh.polygons), 1))
                uv_layer.uv.foreach_set("vector", flat.ravel())
                continue
            flat = np.ascontiguousarray(uvs[corner_vert, 2 * col:2 * col + 2],
                                        dtype=np.float32)
            uv_layer.uv.foreach_set("vector", flat.ravel())
        if uv_info:
            render_idx = uv_info["active_render"]
            if 0 <= render_idx < len(mesh.uv_layers):
                mesh.uv_layers[render_idx].active_render = True
            active_idx = uv_info["active_index"]
            if 0 <= active_idx < len(mesh.uv_layers):
                mesh.uv_layers.active_index = active_idx

    if colors is not None and color_info and color_info["names"]:
        # colors is (N, 4*num_layers). Always written as POINT domain:
        # per-vertex is all the pipeline carries (see mesh_to_attribute_buffers).
        names = []
        for k, (cname, ctype) in enumerate(zip(color_info["names"], color_info["types"])):
            attr = mesh.color_attributes.new(name=cname, type=ctype, domain='POINT')
            flat = np.ascontiguousarray(colors[:, 4 * k:4 * k + 4], dtype=np.float32).ravel()
            attr.data.foreach_set("color", flat)
            names.append(attr.name)
        # By name, never by the source's index: up to 5.0 the collection is
        # listed grouped by type (byte before float), not in creation order,
        # so with mixed types the same index is another layer.
        listed = [c.name for c in mesh.color_attributes]
        render_idx = color_info["render_index"]
        if 0 <= render_idx < len(names) and names[render_idx] in listed:
            mesh.color_attributes.render_color_index = listed.index(names[render_idx])
        active_idx = color_info["active_index"]
        if 0 <= active_idx < len(names) and names[active_idx] in listed:
            mesh.color_attributes.active_color_index = listed.index(names[active_idx])

    if normals is not None:
        try:
            if corner_attr is not None:
                # Welded vertices carry several normals, so per corner, and
                # against final topology. Arrays go in as themselves on both
                # branches: .tolist() costs gigabytes of small Python lists.
                mesh.normals_split_custom_set(
                    np.ascontiguousarray(normals, dtype=np.float32)[corner_vert])
            elif hasattr(mesh, "normals_split_custom_set_from_vertices"):
                mesh.normals_split_custom_set_from_vertices(
                    np.ascontiguousarray(normals, dtype=np.float32))
        except Exception as exc:
            # Every face is already smooth, so the LOD comes out fully smooth.
            # Reported, not patched over: another Normals mode is the fix.
            print(f"[LOD Generator] {name}: custom normals could not be "
                  f"written, the LOD is fully smooth: {exc}")
            if notes is not None:
                notes.append('normals_failed')

    if materials:
        for mat in materials:
            mesh.materials.append(mat)

    if mat_ids is not None and len(mesh.materials) > 1:
        # With attributes the 3 corners always agree - mesh_to_attribute_buffers
        # bakes the material into the vertex dedup key - and this reduces to
        # reading corner 0. Without them the IDs come from
        # dominant_material_per_vertex and a triangle straddling a material
        # boundary can disagree, so 2 out of 3 wins.
        tri = np.asarray(mat_ids, dtype=np.int32)[corner_vert.reshape(-1, 3)]
        per_face = np.where(
            tri[:, 1] == tri[:, 2], tri[:, 1], tri[:, 0])
        mesh.polygons.foreach_set(
            "material_index", np.clip(per_face, 0, len(mesh.materials) - 1))


def _target_index_count(index_count, ratio, target_tris):
    """The simplifier takes an index count, so both UI input modes land on one
    number: an absolute triangle target when set, else the ratio against the
    source. Rounded down to whole triangles, and clamped to the buffer -
    meshopt_simplify* requires target_index_count <= index_count and asserts
    otherwise."""
    count = int(target_tris) * 3 if target_tris else int(index_count * ratio)
    count = max(3, count)
    count -= count % 3
    return min(count, index_count)


def material_retention(src_mat, src_corners, lod_mat, lod_corners, materials):
    """Per material, triangles fed to the simplifier against triangles that
    came out. Every array is already in hand, so this is two bincounts and no
    scan. Majority of the three corners, the same rule build_object_from_buffers
    writes material_index by - taking corner 0 would count a triangle straddling
    a boundary under different materials on the two sides. None when there is
    nothing to compare: one material, or a path that built its own vertices."""
    if src_mat is None or lod_mat is None or not materials or len(materials) < 2:
        return None
    n = len(materials)

    def per_material(mat, corners):
        tri = np.asarray(mat, dtype=np.int64)[
            np.asarray(corners, dtype=np.int64).reshape(-1, 3)]
        face = np.where(tri[:, 1] == tri[:, 2], tri[:, 1], tri[:, 0])
        return np.bincount(np.clip(face, 0, n - 1), minlength=n)

    try:
        fed = per_material(src_mat, src_corners)
        out = per_material(lod_mat, lod_corners)
    except (IndexError, ValueError):
        return None
    return [(materials[i].name if materials[i] is not None else "",
             int(fed[i]), int(out[i])) for i in range(n) if fed[i]]


VOLUME_UNCERTAIN_MAX = 0.5


def shape_extent(positions, indices, chunk=1 << 19):
    """Volume, vector area, surface area and bounding box of a triangle soup,
    in one pass over the corners. Volume is the divergence integral,
    (1/6)*sum(v0 . v1xv2), taken about the origin; shape_loss moves it. float64
    throughout: the tetrahedra cancel against each other, and in float32 that
    cancellation eats four digits at a million triangles. Chunked to cap the
    temporaries at ~50 MB no matter how big the mesh is. Measured 280 ms at
    1.5M triangles, against seconds for the collapse it sits next to; the LOD
    side of the comparison is small by definition and costs nothing."""
    tri = np.asarray(indices, dtype=np.int64).reshape(-1, 3)
    if tri.shape[0] == 0:
        return None
    pos = np.asarray(positions, dtype=np.float64)
    vol6 = 0.0
    area2 = 0.0
    vec2 = np.zeros(3)
    lo = np.full(3, np.inf)
    hi = np.full(3, -np.inf)
    for start in range(0, tri.shape[0], chunk):
        blk = tri[start:start + chunk]
        a, b, c = pos[blk[:, 0]], pos[blk[:, 1]], pos[blk[:, 2]]
        n = np.cross(b - a, c - a)
        vol6 += float(np.einsum('ij,ij->i', a, np.cross(b, c)).sum())
        area2 += float(np.linalg.norm(n, axis=1).sum())
        vec2 += n.sum(axis=0)
        for arr in (a, b, c):
            lo = np.minimum(lo, arr.min(axis=0))
            hi = np.maximum(hi, arr.max(axis=0))
    return {"volume": vol6 / 6.0,          # signed, about the origin
            # Vector area: zero on a closed surface, and also on an open one
            # whose boundaries cancel - a capless tube's two rings face
            # opposite ways. That is not a bug in the test, it is the property
            # actually wanted here: it is exactly when this is zero that the
            # volume stops depending on where the origin is.
            "vec": vec2 / 2.0,
            "area": area2 / 2.0,
            "centre": (lo + hi) / 2.0,
            "diag": float(np.linalg.norm(hi - lo)),
            "size": hi - lo}


def volume_about(m, origin):
    """The same surface's volume measured about another point. Translating by
    o turns 6V into 6V - o.sum(face normals), which is 6V - o.(2*vec) - so no
    second pass over the mesh is needed, only the two numbers already in hand.
    Zero correction on a closed surface, where vec is zero."""
    return m["volume"] - float(np.dot(origin, m["vec"])) / 3.0


def shape_loss(src, lod):
    """What the collapse cost the shape rather than the count: the LOD against
    the buffer the simplifier was actually handed - so a Voxel Remesh basis is
    the basis, the same rule material_retention follows. The bounding box only
    ever sees the extreme points, and those are exactly what the error metric
    protects first; volume sees everything between them, which is where a
    section caving in actually shows.

    Both volumes are taken about the SOURCE's bounding-box centre, which is
    what makes the number usable on the open meshes every real asset is made
    of. The origin term cancels out of the difference exactly as far as the
    two vector areas agree, so what an open boundary costs is not validity but
    precision: moving the reference point by up to half the diagonal would
    swing the difference by |diag/2 . (vec_src - vec_lod)|/3, and that over
    the source volume is 'uncertainty' - a relative error bar on 'volume',
    returned rather than turned into a yes/no. It is near zero whenever the
    boundary held, which with Lock Open Edges on is most of the time.

    Volume is dropped in two cases only: a shell too thin for it to mean
    anything, where a flat card scores near zero and the ratio is noise, and
    an error bar so wide the number says nothing. Purely diagnostic; nothing
    downstream changes because of it."""
    if not src or not lod:
        return None
    axis = 0.0
    for i in range(3):
        if src["size"][i] > 1e-9:
            axis = max(axis, 1.0 - float(lod["size"][i]) / float(src["size"][i]))
    volume = None
    uncertainty = 0.0
    moved = float(np.linalg.norm(src["vec"] - lod["vec"]))
    origin = src["centre"]
    v_src = volume_about(src, origin)
    v_lod = volume_about(lod, origin)
    thin = abs(v_src) < src["area"] * src["diag"] / 100.0
    if not thin:
        uncertainty = (src["diag"] / 2.0) * moved / 3.0 / abs(v_src)
        if uncertainty <= VOLUME_UNCERTAIN_MAX:
            volume = 1.0 - v_lod / v_src
    return {"axis": axis, "volume": volume, "uncertainty": uncertainty,
            # Console only: how far the open boundary travelled, as a share of
            # the source's area. uncertainty is this scaled by the geometry.
            "boundary": moved / src["area"] if src["area"] > 0.0 else 0.0,
            "thin": thin}


def removed_slots(materials, level):
    """Material slots whose material is marked to leave the LOD at this level
    or an earlier one (Material.lodgen_remove_from, set in the panel)."""
    out = []
    for k, mat in enumerate(materials):
        when = getattr(mat, "lodgen_light_remove_from", 'KEEP') if mat is not None else 'KEEP'
        if when != 'KEEP' and level >= int(when):
            out.append(k)
    return out


_SOURCE_MEMO = None


def _copy_tree(x, memo):
    """x with every numpy array in it copied, an array held twice copied
    once; lists, tuples and dicts rebuilt, anything else (IDs, numbers) kept."""
    if isinstance(x, np.ndarray):
        got = memo.get(id(x))
        if got is None:
            got = memo[id(x)] = x.copy()
        return got
    if type(x) is list:
        return [_copy_tree(v, memo) for v in x]
    if type(x) is tuple:
        return tuple(_copy_tree(v, memo) for v in x)
    if type(x) is dict:
        return {k: _copy_tree(v, memo) for k, v in x.items()}
    return x


def _read_core(context, src, source_scan, say, use_attributes, use_multi_uv, use_vcolor_importance, importance_source, importance_vgroup, skip_unwrapped_uv):
    """Read evaluated positions, attributes, materials and the importance-mask group."""
    mask_group = importance_vgroup if use_vcolor_importance and importance_source == 'VGROUP' else ''
    notes = []
    want_weights = bool(mask_group)
    eval_obj = None
    try:
        eval_obj, me = get_evaluated_mesh(context, src)
        me.calc_loop_triangles()
        evaluated_as = (src.name, False, False)
        if source_scan is not None and source_scan.get('evaluated_as') != evaluated_as and (source_scan.get('fingerprint') != mesh_fingerprint(me)):
            source_scan = None
        dup_keep = source_scan.get('keep') if source_scan else None
        unwrapped_names = source_scan.get('unwrapped') if source_scan else None
        no_duplicates = bool(source_scan and source_scan.get('no_duplicates'))
        uv_info = None
        color_info = None
        slots = eval_obj.material_slots
        materials = []
        for slot_i in range(max(len(me.materials), len(slots))):
            mat = None
            if slot_i < len(slots) and slots[slot_i].material is not None:
                mat = slots[slot_i].material
            elif slot_i < len(me.materials):
                mat = me.materials[slot_i]
            materials.append(mat.original if mat is not None else None)
        weights = read_all_vertex_weights(eval_obj, me, (mask_group,)) if want_weights else None
        src_vert = None
        vgroup_weights = None
        if use_attributes and use_vcolor_importance and (importance_source == 'VGROUP'):
            if want_weights:
                vgroup_weights = None if weights is None else column_from_weights(weights, importance_vgroup, len(me.vertices))
            if vgroup_weights is not None and (not vgroup_weights.any()):
                vgroup_weights = None
            if vgroup_weights is None:
                state = 'is empty' if importance_vgroup in src.vertex_groups else 'not found'
                say(f"[LOD Generator] Importance vertex group '{importance_vgroup}' {state} on {src.name} - simplifying without an importance mask.")
                notes.append('mask_missing')
                use_vcolor_importance = False
        if use_attributes and repack_flat_custom_normals(me):
            say(f'[LOD Generator] {src.name} is flat-shaded and carries custom split normals - re-packing them on the working copy so the vertex dedup can merge (the source itself is not touched)')
        flat_source = use_attributes and source_is_flat_shaded(me)
        normals = uvs = mat_ids = importance = colors = colors_arg = None
        has_color = has_uv = False
        vert_mat = material_seams = None
        if use_attributes:
            positions, normals, uvs, indices, uv_info, mat_ids, importance, has_color, colors, color_info, src_vert = mesh_to_attribute_buffers(me, use_multi_uv, vgroup_weights, key_normals=not flat_source, skip_unwrapped_uv=skip_unwrapped_uv, unwrapped_uv_names=unwrapped_names, own_normals=None)
            has_uv = bool(uv_info['names'])
            if not use_multi_uv and len(me.uv_layers) > 1:
                notes.append('uv_dropped')
            colors_arg = colors if color_info['names'] else None
        else:
            positions, indices = mesh_to_position_buffers(me)
            src_vert = np.arange(len(positions), dtype=np.int64)
            vert_mat, material_seams = dominant_material_per_vertex(me, with_boundaries=True)
        tri_mat = None
        if any((getattr(m, 'lodgen_light_remove_from', 'KEEP') != 'KEEP' for m in materials if m is not None)):
            tri_poly = np.empty(len(me.loop_triangles), dtype=np.int32)
            me.loop_triangles.foreach_get('polygon_index', tri_poly)
            poly_mat = np.zeros(len(me.polygons), dtype=np.int32)
            me.polygons.foreach_get('material_index', poly_mat)
            tri_mat = np.minimum(poly_mat[tri_poly], len(materials) - 1)
    finally:
        if eval_obj is not None:
            eval_obj.to_mesh_clear()
    return dict(notes=notes, materials=materials, weights=weights, use_vcolor_importance=use_vcolor_importance, flat_source=flat_source, positions=positions, normals=normals, uvs=uvs, indices=indices, uv_info=uv_info, mat_ids=mat_ids, importance=importance, has_color=has_color, colors=colors, color_info=color_info, colors_arg=colors_arg, has_uv=has_uv, src_vert=src_vert, vert_mat=vert_mat, material_seams=material_seams, dup_keep=dup_keep, no_duplicates=no_duplicates, tri_mat=tri_mat, use_attributes=use_attributes, importance_source=importance_source)


def _read_level(core, src, level, drop_duplicates, snap_tol, fill_tiny_holes, fill_holes_span, say):
    """Remove marked materials and duplicate faces, snap seams and fill small holes."""
    positions, indices = (core['positions'], core['indices'])
    materials, dup_keep, tri_mat = (core['materials'], core['dup_keep'], core['tri_mat'])
    use_attributes, has_color = (core['use_attributes'], core['has_color'])
    use_vcolor_importance = core['use_vcolor_importance']
    importance_source = core['importance_source']
    notes = core['notes']
    drop_snapped = drop_duplicates
    if core['no_duplicates']:
        drop_duplicates = False
    source_len = len(indices)
    dropped = removed = 0
    gone = removed_slots(materials, level) if level else []
    if gone:
        out = np.isin(tri_mat, gone)
        if out.any():
            removed = int(out.sum())
            indices = indices.reshape(-1, 3)[~out].reshape(-1)
            if dup_keep is not None and len(dup_keep) == len(out):
                dup_keep = dup_keep[~out]
            say(f'[LOD Generator] {src.name}: {removed} triangles of removed materials taken out before simplifying')
    if drop_duplicates:
        indices, dropped = drop_duplicate_faces(positions, indices, keep=dup_keep)
        if dropped:
            say(f'[LOD Generator] {src.name}: dropped {dropped} duplicated triangles before simplifying')
    if snap_tol > 0.0 and len(indices):
        positions, snapped = snap_near_seams(positions, indices, snap_tol)
        if snapped:
            say(f'[LOD Generator] {src.name}: {snapped} vertices of seams stitched closer than Merge Threshold joined before simplifying')
        if snapped and drop_snapped:
            indices, again = drop_duplicate_faces(positions, indices, same_winding=True)
            if again:
                dropped += again
                say(f'[LOD Generator] {src.name}: dropped {again} triangles the seam snap made duplicates')
    if fill_tiny_holes:
        before = len(indices)
        indices, filled = fill_small_holes(positions, indices, fill_holes_span)
        if filled:
            source_len += len(indices) - before
            say(f'[LOD Generator] {src.name}: {filled} holes filled before simplifying')
    if use_attributes:
        if use_vcolor_importance and (not has_color) and (importance_source == 'VCOLOR'):
            say(f'[LOD Generator] Importance mask is set to Vertex Color but {src.name} has no color attribute - simplifying without an importance mask.')
    out = _level_base(core)
    out.update(positions=positions, indices=indices, source_len=source_len, dropped=dropped, removed=removed, notes=notes)
    return out


def _level_base(core):
    """_read_level's fields before the level's own: the core's, less what
    only the level reads."""
    return {k: v for k, v in core.items()
            if k not in ("dup_keep", "no_duplicates", "tri_mat", "use_attributes",
                         "importance_source")}


def _finish_lod(context, src, name, finish, *, positions, indices, new_pos, new_faces, new_norm, new_uv, new_mat_ids, new_colors, new_importance, src_vert, old_mat, source_index_count, materials, uv_info, color_info, notes, weights, flat_source, src_shape, target_index_count):
    """Build a LOD from simplified buffers, then weld, shade and check its shape."""
    do_merge, merge_threshold = (finish.do_merge, finish.merge_threshold)
    use_decimate_finish = finish.use_decimate_finish
    gpu_optimize = finish.gpu_optimize
    normals_mode = finish.normals_mode
    importance_weight = finish.importance_weight
    if getattr(finish, 'fill_new_holes', False) and new_faces.shape[0]:
        try:
            flat = new_faces.reshape(-1).astype(np.uint32)
            flat, opened = fill_new_holes(positions, indices, new_pos, flat)
            if opened:
                new_faces = flat.reshape(-1, 3).astype(new_faces.dtype)
                print(f'[LOD Generator] {name}: {opened} holes opened by simplification filled')
        except Exception as exc:
            print(f'[LOD Generator] {name}: new-hole fill failed: {exc}')
    corner_attr = None
    merge_on_object = False
    if do_merge:
        try:
            welded = weld_position_buffers(new_pos, new_faces, merge_threshold)
        except Exception as exc:
            print(f'[LOD Generator] Buffer weld gave up on {name} ({exc}) - welding with the Edit Mode operator instead')
            welded, merge_on_object = (None, True)
        if welded is not None and len(welded[1]):
            new_pos, new_faces, corner_attr, weld_rep = welded
            if new_colors is not None:
                new_colors = new_colors[weld_rep]
            if new_importance is not None:
                new_importance = new_importance[weld_rep]
            if src_vert is not None:
                src_vert = src_vert[weld_rep]
    copies_loose = False
    if getattr(finish, 'drop_copies', False) and new_faces.shape[0]:
        try:
            pos_key = None if corner_attr is not None else _position_ids(new_pos)
            new_faces, corner_attr, copies = drop_lod_copies(new_faces, corner_attr, new_mat_ids, pos_id=pos_key)
            if copies:
                copies_loose = pos_key is not None
                print(f'[LOD Generator] {name}: {copies} triangles the collapse laid onto another of the same material dropped')
        except Exception as exc:
            print(f'[LOD Generator] {name}: copy drop failed: {exc}')
    rebuilt_after = merge_on_object or use_decimate_finish or copies_loose
    gpu_done = False
    if gpu_optimize and (not rebuilt_after):
        if not native_build.has_gpu_optimize():
            print(f'[LOD Generator] GPU order skipped on {name}: this meshoptimizer build has no reordering calls')
        else:
            try:
                new_pos, new_faces, corner_attr, new_colors, src_vert, new_importance = gpu_optimize_buffers(new_pos, new_faces, corner_attr, new_colors, src_vert=src_vert, importance=new_importance)
                gpu_done = True
            except Exception as exc:
                print(f'[LOD Generator] GPU order optimization skipped on {name}: {exc}')
    before_tris = (source_index_count if source_index_count is not None else len(indices)) // 3
    after_tris = new_faces.shape[0]
    retention = material_retention(old_mat, indices, new_mat_ids, new_faces if corner_attr is None else corner_attr, materials)
    collections = list(src.users_collection) or [context.collection]
    obj = build_object_from_buffers(name, collections, new_pos, new_faces, new_norm if normals_mode == 'PRESERVE' and (not flat_source) else None, new_uv, materials=materials if any((m is not None for m in materials)) else None, mat_ids=new_mat_ids, uv_info=uv_info, colors=new_colors, color_info=color_info, corner_attr=corner_attr, notes=notes)
    msfs_data.copy_settings(src, obj)
    if src.parent is not None:
        obj.parent = src.parent
        obj.parent_type = src.parent_type
        if src.parent_type == 'BONE':
            obj.parent_bone = src.parent_bone
        if src.parent_type in {'VERTEX', 'VERTEX_3'}:
            obj.parent_vertices = tuple(src.parent_vertices)
        obj.matrix_parent_inverse = src.matrix_parent_inverse.copy()
    if src.parent is not None and src.parent_type in {'VERTEX', 'VERTEX_3'}:
        obj.matrix_basis = src.matrix_basis.copy()
    else:
        obj.matrix_world = src.matrix_world.copy()
    if weights is not None:
        if src_vert is None:
            raise RuntimeError('Importance-mask weights have no source vertex mapping')
        else:
            try:
                apply_vertex_weights(obj, weights, src_vert)
            except Exception as exc:
                print(f'[LOD Generator] Weight transfer failed on {obj.name}: {exc}')
                traceback.print_exc()
                notes.append('groups_failed')
    importance_group_name = None
    if use_decimate_finish and new_importance is not None:
        try:
            importance_group_name = build_decimate_importance_group(obj, new_importance, None).name
        except Exception as exc:
            print(f'[LOD Generator] Importance group for Decimate failed on {obj.name}: {exc}')
    if merge_on_object:
        try:
            merge_by_distance(obj, merge_threshold)
        except Exception as exc:
            print(f'[LOD Generator] Merge by Distance failed on {obj.name}: {exc}')
        after_tris = mesh_tri_count(obj.data)
    if use_decimate_finish:
        try:
            after_tris = decimate_to_target(obj, target_index_count // 3, vertex_group=importance_group_name, vertex_group_factor=importance_weight)
        except Exception as exc:
            print(f'[LOD Generator] Decimate finish failed on {obj.name}: {exc}')
            traceback.print_exc()
            notes.append('decimate_failed')
        if importance_group_name:
            try:
                stale = obj.vertex_groups.get(importance_group_name)
                if stale is not None:
                    obj.vertex_groups.remove(stale)
            except Exception as exc:
                print(f'[LOD Generator] Could not remove the internal group {importance_group_name} from {obj.name}: {exc}')
    if rebuilt_after:
        try:
            drop_loose_verts(obj)
        except Exception as exc:
            print(f'[LOD Generator] Could not drop loose vertices on {obj.name}: {exc}')
    after_tris = mesh_tri_count(obj.data)
    if after_tris == 0:
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)
        raise SimplifiedAway(f"{name}: no triangles survived the finish")

    if normals_mode != 'PRESERVE':
        try:
            apply_normals_mode(obj, normals_mode, finish.smooth_angle, finish.flatten_panels, finish.panel_bevel_ratio, finish.smooth_normal_relax, texture_size=getattr(finish, 'texture_size', 0), texture_area_scale=getattr(finish, 'texture_area_scale', 1.0))
        except Exception as exc:
            print(f'[LOD Generator] Normals post-process ({normals_mode}) failed on {obj.name}: {exc}')
            traceback.print_exc()
            notes.append('normals_post_failed')
    if gpu_optimize:
        try:
            if rebuilt_after:
                reorder_object_for_gpu(obj)
            elif gpu_done:
                mark_gpu_ordered(obj.data)
        except Exception as exc:
            print(f'[LOD Generator] GPU order optimization skipped on {obj.name}: {exc}')
    deselect_mesh_elements(obj.data)
    lod_buffers = None
    folds, fold_share = (0, 0.0)
    try:
        lod_buffers = mesh_to_position_buffers(obj.data)
        mask = _folded_mask(*lod_buffers)
        if mask.any():
            folds = int(mask.sum())
            fold_share = _area_share(*lod_buffers, mask)
            src_mask = _folded_mask(positions, indices)
            if src_mask.any():
                fold_share = max(0.0, fold_share - _area_share(positions, indices, src_mask))
            print(f'[LOD Generator] {obj.name}: {folds} triangles of thin walls folded onto each other, {100.0 * fold_share:.2f}% of its area')
    except Exception as exc:
        print(f'[LOD Generator] Fold check skipped on {obj.name}: {exc}')
    shape = None
    try:
        if src_shape is not None:
            shape = shape_loss(src_shape, shape_extent(*(lod_buffers or mesh_to_position_buffers(obj.data))))
        if shape is not None:
            vol = 'volume n/a (thin shell)' if shape['thin'] else 'volume n/a (error bar too wide)' if shape['volume'] is None else f"volume {-100.0 * shape['volume']:+.1f}% +-{100.0 * shape['uncertainty']:.1f}"
            print(f"[LOD Generator] {obj.name} shape: {vol}, box {-100.0 * shape['axis']:+.1f}%, boundary shift {100.0 * shape['boundary']:.2f}% of area")
    except Exception as exc:
        print(f'[LOD Generator] Shape check skipped on {obj.name}: {exc}')
    return (obj, before_tris, after_tris, {'retention': retention, 'notes': notes, 'shape': shape, 'folds': folds, 'fold_share': fold_share, 'flat': flat_source})


MAX_ATTRIBUTE_COLUMNS = 32


JOINT_SNAP = 1e-5


def _part_frame(obj):
    """(3x3 linear part, translation, inverse of the linear part or None) of
    obj's world matrix, float64. None for a zero scale, which cannot be
    mapped back."""
    m = np.array(obj.matrix_world, dtype=np.float64)
    lin, t = m[:3, :3], m[:3, 3]
    try:
        inv = np.linalg.inv(lin)
    except np.linalg.LinAlgError:
        inv = None
    return lin, t, inv


def _unit_rows(v):
    lengths = np.linalg.norm(v, axis=1, keepdims=True)
    np.divide(v, lengths, out=v, where=lengths > 1e-12)
    return v


def _border_vertices(positions, tris):
    """Every vertex at a position one of the part's open edges passes
    through, wedges included - the seam has to snap whole."""
    if not len(tris):
        return np.zeros(0, dtype=np.int64)
    pid = _position_ids(np.array(positions, dtype=np.float32, copy=True))
    open_ = _open_edges(pid, tris)
    corners = np.concatenate([tris[open_], tris[:, [1, 2, 0]][open_]])
    if not len(corners):
        return np.zeros(0, dtype=np.int64)
    return np.flatnonzero(np.isin(pid, np.unique(pid[corners])))


def snap_near_seams(positions, indices, tol):
    """Open-edge vertices of one mesh closer than tol but not equal are moved
    onto one position before simplifying. meshoptimizer joins only exact
    positions, so a seam stitched 1e-6 apart is two borders to it, each side
    collapses its own way and the later weld finds them too far apart
    (air_test hull, lod_3: 675 -> 586 open edges, the reported hole gone). Never
    folds an edge of the mesh, never moves a vertex farther than tol (a chain
    of pairs does not drag it). Returns (positions, vertices moved); the input
    array is not touched."""
    tris = np.asarray(indices, dtype=np.int64).reshape(-1, 3)
    if tol <= 0.0 or not len(tris):
        return positions, 0
    n = len(positions)
    pid = _position_ids(np.array(positions, dtype=np.float32, copy=True))
    open_ = _open_edges(pid, tris)
    corners = np.concatenate([tris[open_], tris[:, [1, 2, 0]][open_]])
    # One point per border position: the copies a dropped duplicate face
    # leaves behind sit on the same spot and would only feed the pair search
    # zero distances (skinnedman: 111k candidates, 0.28 s -> one per spot).
    spot = np.unique(pid[corners])
    if len(spot) < 2:
        return positions, 0
    try:
        pairs = _distance_pairs(np.asarray(positions[spot], dtype=np.float64), tol)
    except WeldTooDense:
        return positions, 0
    if not len(pairs):
        return positions, 0
    pa, pb = spot[pairs[:, 0]], spot[pairs[:, 1]]
    lo, hi = np.minimum(pa, pb), np.maximum(pa, pb)
    # Edges of the triangles at those spots only - a few, not the mesh.
    near_tris = pid[tris[np.isin(pid[tris], np.concatenate([pa, pb])).any(axis=1)]]
    edge = np.sort(np.stack([near_tris, near_tris[:, [1, 2, 0]]], 2).reshape(-1, 2), 1)
    pairs = pairs[~np.isin(lo * n + hi, edge[:, 0] * n + edge[:, 1])]
    if not len(pairs):
        return positions, 0
    labels = _union_labels(np.arange(len(spot), dtype=np.int64), pairs)
    involved = np.unique(pairs.ravel())
    lab = labels[involved]
    order = np.argsort(lab, kind='stable')
    members, mlab = involved[order], lab[order]
    first = np.ones(len(mlab), dtype=bool)
    first[1:] = mlab[1:] != mlab[:-1]
    rep = members[first][np.cumsum(first) - 1]
    target = np.asarray(positions[spot[rep]], dtype=np.float64)
    near = (np.linalg.norm(np.asarray(positions[spot[members]], dtype=np.float64)
                           - target, axis=1) <= tol) & (members != rep)
    moved_pid, target = spot[members[near]], target[near]
    if not len(moved_pid):
        return positions, 0
    # Every wedge at a moved position goes with it.
    upid, first_at = np.unique(moved_pid, return_index=True)
    lut = np.full(n, -1, dtype=np.int64)
    lut[upid] = np.arange(len(upid))
    at = np.flatnonzero(lut[pid] >= 0)
    out = np.array(positions, copy=True)
    out[at] = target[first_at][lut[pid[at]]]
    return out, len(at)


def _snap_junctions(positions, part_of, candidates, tol):
    """Where open edges of two different parts meet within tol, move every
    vertex of the meeting onto one exact position, so meshoptimizer's
    position remap joins them into a seam. A meeting that would also fold two
    distinct points of one part together is left alone. Returns the junction
    mask; positions is changed in place."""
    junction = np.zeros(len(positions), dtype=bool)
    cand = np.asarray(candidates, dtype=np.int64)
    if len(cand) < 2 or tol <= 0.0:
        return junction
    pts = np.asarray(positions[cand], dtype=np.float64)
    pid = _position_ids(np.array(pts, dtype=np.float32, copy=True))
    try:
        pairs = _distance_pairs(pts, tol)
    except WeldTooDense:
        # Exact coincidence only: every member against its group's first.
        member = np.flatnonzero(pid != np.arange(len(pid)))
        pairs = np.stack([pid[member], member], axis=1)
    if not len(pairs):
        return junction
    pairs = pairs[part_of[cand[pairs[:, 0]]] != part_of[cand[pairs[:, 1]]]]
    if not len(pairs):
        return junction
    labels = _union_labels(np.arange(len(cand), dtype=np.int64), pairs)
    involved = np.unique(pairs.ravel())
    lab = labels[involved]
    prt = part_of[cand[involved]].astype(np.int64)
    n_parts = int(prt.max()) + 1
    group_part = lab * n_parts + prt
    # (group, part) holding two distinct positions: snapping would collapse
    # an edge of that part.
    combo = np.unique(group_part * len(cand) + pid[involved])
    gp, gp_count = np.unique(combo // len(cand), return_counts=True)
    bad = np.unique(gp[gp_count > 1] // n_parts)
    groups, group_parts = np.unique(np.unique(group_part) // n_parts,
                                    return_counts=True)
    good = groups[(group_parts > 1) & ~np.isin(groups, bad)]
    keep = np.isin(lab, good)
    if not keep.any():
        return junction
    members, mlab = involved[keep], lab[keep]
    order = np.argsort(mlab, kind='stable')
    members, mlab = members[order], mlab[order]
    first = np.ones(len(mlab), dtype=bool)
    first[1:] = mlab[1:] != mlab[:-1]
    rep = members[first][np.cumsum(first) - 1]
    positions[cand[members]] = positions[cand[rep]]
    junction[cand[members]] = True
    return junction


def _spanning_triangles(simplified, part_of):
    """Triangles with corners in more than one part: they cannot be cut back
    into the objects."""
    tp = part_of[np.asarray(simplified, dtype=np.int64).reshape(-1, 3)]
    return int(np.count_nonzero((tp[:, 0] != tp[:, 1]) | (tp[:, 0] != tp[:, 2])))


def _merge_retention(parts):
    """Per-part material_retention lists summed by material name."""
    acc, order = {}, []
    for lst in parts:
        for name, fed, out in (lst or ()):
            if name not in acc:
                acc[name] = [0, 0]
                order.append(name)
            acc[name][0] += fed
            acc[name][1] += out
    return [(nm, acc[nm][0], acc[nm][1]) for nm in order] or None


@contextlib.contextmanager
def evaluated_source(context, obj):
    """Read the posed, evaluated source without changing the original."""
    evaluated = None
    try:
        evaluated, mesh = get_evaluated_mesh(context, obj)
        yield mesh
    finally:
        if evaluated is not None:
            evaluated.to_mesh_clear()


_DEFAULT_QUAD_UV = np.array([(0, 0), (1, 0), (1, 1), (0, 1)], dtype=np.float32)


def _default_uv_layout(me, uv):
    """Check each face against Blender's initial UVs in loop order."""
    sizes = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("loop_total", sizes)
    starts = np.empty_like(sizes)
    me.polygons.foreach_get("loop_start", starts)
    for size in np.unique(sizes):
        if size <= 4:
            pattern = _DEFAULT_QUAD_UV[:size]
        else:
            angle = np.arange(size) * (2 * np.pi / size)
            pattern = 0.5 + 0.5 * np.column_stack((np.sin(angle), np.cos(angle)))
        face_starts = starts[sizes == size]
        for offset in range(size):
            if not np.allclose(uv[face_starts + offset], pattern[offset], atol=1e-5, rtol=0):
                return False
    return True


def find_unwrapped_uv_layers(me, layers=None, threshold=UNWRAPPED_UV_LOCKED):
    """Share of vertices carrying 3+ UVs, per layer: that is Kind_Locked, and
    nothing collapses at any ratio. Returns [{index, name, locked, default}]
    over threshold, index into `layers` (me.uv_layers when None).
    `default` marks the never-unwrapped layer specifically - Blender fills a
    new one with the unit square on every face, so the values span exactly
    0..1 and number at most one per face corner. Only those are safe to drop:
    a per-face atlas locks the mesh just as hard but its coordinates mean
    something, and so does a layout parked on a single texel."""
    layers = list(me.uv_layers) if layers is None else list(layers)
    n_loops = len(me.loops)
    if not layers or n_loops == 0 or len(me.vertices) == 0:
        return []
    loop_vert = np.empty(n_loops, dtype=np.int64)
    me.loops.foreach_get("vertex_index", loop_vert)
    n_vert = np.int64(len(me.vertices))
    found = []
    for i, layer in enumerate(layers):
        flat = np.empty(n_loops * 2, dtype=np.float32)
        layer.uv.foreach_get("vector", flat)
        # Same 1e-5 quantum the dedup key uses, so this counts the wedges the
        # key would actually make. Clipped into int32 so the pair packs into one
        # uint64 exactly - only UVs past ~21474 units merge, and merging can
        # only under-report a layer, never flag a good one.
        q = np.clip(np.rint(flat.reshape(-1, 2).astype(np.float64) * 1e5),
                    -2 ** 31, 2 ** 31 - 1).astype(np.int32).view(np.uint32)
        per_vert = _uv_wedges_per_vertex(loop_vert, q, n_vert)
        locked = float((per_vert >= 3).mean()) if len(per_vert) else 0.0
        if locked < threshold:
            continue
        default = _default_uv_layout(me, flat.reshape(-1, 2))
        found.append({"index": i, "name": layer.name, "locked": locked,
                      "default": default})
    return found


def _border_loops(positions, indices, max_edges=HOLE_FILL_EDGES):
    """Simple closed border loops of a triangle buffer, by position: a loop
    is (buffer vertex ids in face-edge order, length, centroid, the normal
    of the triangle owning each edge as an n x 3 array). A position with
    two open edges leaving it is a junction (two cracks sharing a vertex,
    common on a scan); walks start there first, so each lobe closes back
    on the junction and is a loop of its own. A chain that reaches a
    junction it did not start from, or dead-ends, is skipped."""
    tris = indices.reshape(-1, 3).astype(np.int64)
    if len(tris) == 0:
        return []
    pos_id = _position_ids(positions)
    open_ = _open_edges(pos_id, tris)
    if not open_.any():
        return []
    ti, ci = np.nonzero(open_)
    a = tris[ti, ci]
    b = tris[ti, (ci + 1) % 3]
    pa, pb = pos_id[a], pos_id[b]
    p = positions.astype(np.float64)
    tn = np.cross(p[tris[ti, 1]] - p[tris[ti, 0]], p[tris[ti, 2]] - p[tris[ti, 0]])
    # every open edge's length at once: numpy's row norm equals its 1-D
    # norm per edge, float32 and float64, 1.24 and 2.3 (measured)
    elen = np.linalg.norm(positions[b] - positions[a], axis=1).tolist()
    nxt = {}
    for s0, e0, ia, ib, k in zip(pa.tolist(), pb.tolist(), a.tolist(), b.tolist(), range(len(ti))):
        nxt.setdefault(s0, []).append((e0, ia, ib, k))
    used, loops = set(), []
    starts = sorted(nxt, key=lambda s0: -len(nxt[s0]))
    for s0 in starts:
        for entry in nxt[s0]:
            if (s0, entry[0]) in used:
                continue
            loop, cur, ent, closed, length, ks = [], s0, entry, False, 0.0, []
            for _ in range(max_edges + 1):
                e0, ia, ib, k = ent
                if (cur, e0) in used:
                    break
                used.add((cur, e0))
                loop.append(ia)
                length += elen[k]
                ks.append(k)
                cur = e0
                if cur == s0:
                    closed = True
                    break
                cands = nxt.get(cur, ())
                if len(cands) != 1 or (cur, cands[0][0]) in used:
                    break
                ent = cands[0]
            if closed and 3 <= len(loop) <= max_edges:
                loops.append((loop, length, positions[loop].mean(axis=0), tn[ks]))
    return loops


def fill_small_holes(positions, indices, span=HOLE_FILL_SPAN):
    """Fill Holes: fan over every simple border loop whose rim is narrower
    than span x the bounding-box diagonal (its own bounding-box diagonal;
    a perimeter is 3x the width of a round hole and 2x the length of a
    crack, so it is no measure of size). No edge cap: a rim of a thousand
    edges is what a scan with a wall cut away carries. The cracks and
    pinholes a scan carries lock the simplifier and the seam stage cannot
    end a line on them. Returns (indices, loops filled)."""
    limit = span * float(np.linalg.norm(positions.max(axis=0) - positions.min(axis=0)))
    loops = []
    for lp in _border_loops(positions, indices, max_edges=1 << 30):
        p = positions[lp[0]]
        if float(np.linalg.norm(p.max(axis=0) - p.min(axis=0))) >= limit:
            continue
        # A small open patch - a card, a leaf, a decal - has a rim too; a
        # fan over it is the patch doubled, with the normal flipped.
        if _is_outline(positions, lp[0], lp[3]):
            continue
        loops.append(lp)
    return _fan_loops(positions, indices, loops), len(loops)


def fill_new_holes(src_pos, src_idx, positions, indices, max_edges=HOLE_FILL_EDGES):
    """Fill the holes simplification opened. A LOD border loop existed
    before when one of its vertices sits on a source open-edge vertex: a
    collapse keeps positions and a rim vertex stays a rim vertex; Vertex
    Update slides it, hence RIM_TOL. Everything else - a pruned patch, a
    sliver gone degenerate - is new and is fanned. A source rim with one
    flipped face is no loop but still a set of open-edge vertices, so no
    loop walk on the source side. Outlines of small patches are never
    holes. Returns (indices, loops filled)."""
    lod_loops = _border_loops(positions, indices, max_edges)
    if not lod_loops:
        return indices, 0
    src_tris = src_idx.reshape(-1, 3).astype(np.int64)
    cells = set()
    if len(src_tris):
        open_ = _open_edges(_position_ids(src_pos), src_tris)
        ti, ci = np.nonzero(open_)
        rim = np.unique(np.concatenate([src_tris[ti, ci], src_tris[ti, (ci + 1) % 3]]))
        diag = float(np.linalg.norm(src_pos.max(axis=0) - src_pos.min(axis=0)))
        tol = max(RIM_TOL * diag, 1e-12)
        cells = set(map(tuple, np.floor(src_pos[rim].astype(np.float64) / tol).astype(np.int64).tolist()))
    shifts = [(dx, dy, dz) for dx in (-1, 0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1)]
    new = []
    for lp in lod_loops:
        loop, length, centre, owner_n = lp
        if cells:
            cx = np.floor(positions[loop].astype(np.float64) / tol).astype(np.int64).tolist()
            if any((x + dx, y + dy, z + dz) in cells for x, y, z in cx for dx, dy, dz in shifts):
                continue
        if _is_outline(positions, loop, owner_n):
            continue
        new.append(lp)
    return _fan_loops(positions, indices, new), len(new)


MESHOPT_LOCK_BORDER = native_build.FIXED_FLAGS["meshopt_SimplifyLockBorder"]


MESHOPT_SPARSE = native_build.FIXED_FLAGS["meshopt_SimplifySparse"]


MESHOPT_ERROR_ABSOLUTE = native_build.FIXED_FLAGS["meshopt_SimplifyErrorAbsolute"]


MESHOPT_PRUNE = native_build.FIXED_FLAGS["meshopt_SimplifyPrune"]


WEDGE_UNIFY_MAX_ANGLE = math.radians(45.0)


WEDGE_FOLD_DOT = math.cos(math.radians(120.0))


PANEL_PLANE_TOL = math.radians(2.0)   # how flat a patch must be to count as one


PANEL_MIN_DRIFT = math.radians(15.0)  # corner normals must actually be off the plane


PANEL_OFF_PLANE = math.radians(5.0)   # a corner this far off counts as smeared


class SimplifiedAway(SimplifyEmpty):
    """There were triangles to simplify and the collapse took them all -
    not a source or a pre-pass left empty."""


def _read_source(context, src, name, use_attributes, use_multi_uv=False, use_vcolor_importance=False, importance_source='VCOLOR', importance_vgroup='', skip_unwrapped_uv=False, source_scan=None, drop_duplicates=False, level=0, fill_tiny_holes=False, fill_holes_span=HOLE_FILL_SPAN, snap_tol=0.0):
    """Read a source once per run; reuse its buffers across levels with identical settings."""
    said = []

    def say(msg):
        print(msg.replace('{name}', name))
        said.append(msg)

    def replay(msgs):
        for msg in msgs:
            print(msg.replace('{name}', name))
    reads = (use_attributes, use_multi_uv, use_vcolor_importance, importance_source, importance_vgroup, skip_unwrapped_uv)
    memo = _SOURCE_MEMO
    core_key = None
    if memo is not None and src.type == 'MESH':
        core_key = (src.as_pointer(), src.name, src.data.as_pointer(), len(src.data.vertices), len(src.data.polygons), id(source_scan), use_attributes, use_multi_uv, False, False, None, None, use_vcolor_importance, importance_source, importance_vgroup, skip_unwrapped_uv, False)
    stored = None if core_key is None else memo.get(core_key)
    level_key = None
    if stored is not None:
        level_key = (core_key, tuple(removed_slots(stored[0]['materials'], level) if level else ()), drop_duplicates, snap_tol, fill_tiny_holes, fill_holes_span, 0.0)
        hit = memo.get(level_key)
        if hit is not None:
            replay(stored[1])
            replay(hit[1])
            fields = _level_base(stored[0])
            fields.update(((k, v) for k, v in hit[0].items() if v is not None))
            return SimpleNamespace(**_copy_tree(fields, {}))
        replay(stored[1])
        core = _copy_tree(stored[0], {})
    else:
        core = _read_core(context, src, source_scan, say, *reads)
        if core_key is not None:
            memo[core_key] = (_copy_tree(core, {}), list(said))
            level_key = (core_key, tuple(removed_slots(core['materials'], level) if level else ()), drop_duplicates, snap_tol, fill_tiny_holes, fill_holes_span, 0.0)
    said.clear()
    rd = _read_level(core, src, level, drop_duplicates, snap_tol, fill_tiny_holes, fill_holes_span, say)
    if level_key is not None:
        changed = {k: None if rd[k] is core[k] else rd[k].copy() for k in ('positions', 'indices')}
        changed.update(_copy_tree({k: rd[k] for k in ('source_len', 'dropped', 'removed', 'notes')}, {}))
        memo[level_key] = (changed, list(said))
    return SimpleNamespace(**rd)


@contextlib.contextmanager
def source_cache():
    """Inside it _read_source keeps its reads (one Generate press, every
    level and part): evaluating and reading a source again costs what the
    first read did (hellga 1.5M: ~2.7 s a level). Outside it nothing is
    kept - a source edited between two presses is read anew."""
    global _SOURCE_MEMO
    if _SOURCE_MEMO is not None:
        yield
        return
    _SOURCE_MEMO = {}
    try:
        yield
    finally:
        _SOURCE_MEMO = None


def simplify_object(context, src, ratio, target_error, options, use_attributes, normal_weight, uv_weight, name, do_merge, merge_threshold, use_vertex_update=False, protect_uv_seams=False, use_vcolor_importance=False, importance_weight=0.5, preprune_threshold=0.0, use_multi_uv=False, normals_mode='PRESERVE', smooth_angle=0.523599, use_decimate_finish=False, importance_source='VCOLOR', importance_vgroup='', flatten_panels=False, panel_bevel_ratio=0.02, smooth_normal_relax=1.5, texture_size=0, importance_strength=0.0, drop_duplicates=False, fill_tiny_holes=False, fill_holes_span=HOLE_FILL_SPAN, fill_new_holes=False, protect_material_borders=False, preprune_budget=1.0, retarget_steps=0, skip_unwrapped_uv=False, source_scan=None, gpu_optimize=False, target_tris=0, check_shape=True, level=0, tolerance=None, repair_uv_islands=False):
    rd = _read_source(context, src, name, use_attributes, use_multi_uv=use_multi_uv, use_vcolor_importance=use_vcolor_importance, importance_source=importance_source, importance_vgroup=importance_vgroup, skip_unwrapped_uv=skip_unwrapped_uv, source_scan=source_scan, drop_duplicates=drop_duplicates, level=level, fill_tiny_holes=fill_tiny_holes, fill_holes_span=fill_holes_span, snap_tol=merge_threshold if do_merge else 0.0)
    if rd.removed and (not len(rd.indices)):
        raise SimplifyEmpty(f'{name}: every material of {src.name} is set to leave this level (Remove Materials)')
    notes, materials, weights = (rd.notes, rd.materials, rd.weights)
    use_vcolor_importance = rd.use_vcolor_importance
    flat_source = rd.flat_source
    positions, indices, src_vert = (rd.positions, rd.indices, rd.src_vert)
    uv_info, color_info = (rd.uv_info, rd.color_info)
    if tolerance is not None:
        options |= MESHOPT_ERROR_ABSOLUTE
        target_error = tolerance
    src_shape = None
    if flat_source:
        normal_weight = 0.0
    target_index_count = _target_index_count(rd.source_len, ratio, target_tris)
    source_index_count = None
    if rd.dropped or rd.removed:
        source_index_count = rd.source_len
        target_index_count = min(target_index_count, len(indices))
    origin = None
    if use_attributes:
        normals, uvs, mat_ids = (rd.normals, rd.uvs, rd.mat_ids)
        importance, has_color = (rd.importance, rd.has_color)
        has_uv, colors_arg = (rd.has_uv, rd.colors_arg)
        imp_arg = importance if use_vcolor_importance and has_color else None
        imp_w = importance_weight if use_vcolor_importance and has_color else 0.0
        seam_lock = None
        if (protect_uv_seams or protect_material_borders) and options & native_build.MESHOPT_PERMISSIVE:
            seam_lock = build_seam_protect_lock(positions, uvs, has_uv, mat_ids, protect_uv=protect_uv_seams, protect_material=protect_material_borders)
        priority_arr = None
        if imp_arg is not None:
            priority_arr = build_importance_priority(importance, importance_strength)
        vertex_lock = None
        for part in (seam_lock, priority_arr, None):
            if part is None:
                continue
            vertex_lock = part if vertex_lock is None else vertex_lock | part
        if preprune_threshold > 0.0:
            indices, used_thr, removed = apply_preprune(positions, indices, preprune_threshold, preprune_budget)
            if removed:
                note = '' if used_thr == preprune_threshold else f' (threshold backed off to {used_thr:.4f})'
                print(f'[LOD Generator] {src.name}: Pre-prune removed {removed} triangles{note}')
                if source_index_count is None:
                    source_index_count = len(indices) + removed * 3
            target_index_count = min(target_index_count, len(indices))
        src_shape = shape_extent(positions, indices) if check_shape else None
        options = apply_sparse_option(options, positions, indices)
        if use_vertex_update:
            held = {}

            def _update_call(err):
                up, simp, un, uu, uc, res = native_simplify_with_update(positions, normals, uvs, has_uv, indices, target_index_count, err, options, normal_weight, uv_weight, vertex_lock=vertex_lock, importance=imp_arg, importance_weight=imp_w)
                held[id(simp)] = (simp, up, un, uu, uc)
                return (simp, res)
            simplified, result_error, used_err, extra = simplify_to_target(_update_call, target_index_count, target_error, steps=retarget_steps)
            _, upd_pos, upd_norm, upd_uv, upd_col = held[id(simplified)]
            if extra:
                print(f'[LOD Generator] {src.name}: overshot the target, Target Error lowered to {used_err:.4f} in {extra} pass(es)')
            out_pos, out_norm, out_uv = (upd_pos, upd_norm, upd_uv)
        else:
            simplified, result_error, used_err, extra = simplify_to_target(lambda err: native_simplify_attributes(positions, normals, uvs, has_uv, indices, target_index_count, err, options, normal_weight, uv_weight, vertex_lock=vertex_lock, importance=imp_arg, importance_weight=imp_w), target_index_count, target_error, steps=retarget_steps)
            if extra:
                print(f'[LOD Generator] {src.name}: overshot the target, Target Error lowered to {used_err:.4f} in {extra} pass(es)')
            out_pos, out_norm, out_uv = (positions, normals, uvs)
        mat_c, col_c, imp_c = (mat_ids, colors_arg, imp_arg)
        if _repair_applies(repair_uv_islands, has_uv, options, protect_uv_seams):
            fixed = None
            try:
                fixed = repair_torn_uv_islands(positions, indices, uvs, simplified, np.arange(len(positions)), out_pos, out_uv)
            except Exception as exc:
                print(f'[LOD Generator] {name}: UV island repair failed: {exc}')
                traceback.print_exc()
            if fixed is not None and fixed[3]:
                simplified, origin, out_uv = fixed[:3]
                out_pos, out_norm = (out_pos[origin], out_norm[origin])
                mat_c = mat_ids[origin]
                col_c = colors_arg[origin] if colors_arg is not None else None
                imp_c = imp_arg[origin] if imp_arg is not None else None
                print(f'[LOD Generator] {name}: Repair UV Islands re-read {fixed[3]} corners on {fixed[4]} triangles')
        new_pos, new_faces, new_norm, new_uv, new_mat_ids, new_colors, new_importance = compact_after_simplify(out_pos, simplified, out_norm, out_uv if has_uv else None, mat_c, col_c, imp_c)
    else:
        vert_mat = rd.vert_mat
        if preprune_threshold > 0.0:
            indices, used_thr, removed = apply_preprune(positions, indices, preprune_threshold, preprune_budget)
            if removed:
                note = '' if used_thr == preprune_threshold else f' (threshold backed off to {used_thr:.4f})'
                print(f'[LOD Generator] {src.name}: Pre-prune removed {removed} triangles{note}')
                if source_index_count is None:
                    source_index_count = len(indices) + removed * 3
            target_index_count = min(target_index_count, len(indices))
        src_shape = shape_extent(positions, indices) if check_shape else None
        options = apply_sparse_option(options, positions, indices)
        simplified, result_error, used_err, extra = simplify_to_target(lambda err: native_simplify_positions(positions, indices, target_index_count, err, options), target_index_count, target_error, steps=retarget_steps)
        if extra:
            print(f'[LOD Generator] {src.name}: overshot the target, Target Error lowered to {used_err:.4f} in {extra} pass(es)')
        new_pos, new_faces, new_norm, new_uv, new_mat_ids, new_colors, new_importance = compact_after_simplify(positions, simplified, mat_ids=vert_mat)
    new_src = np.unique(simplified)
    if origin is not None:
        new_src = origin[new_src]
    if weights is None:
        src_vert = None
    elif src_vert is not None:
        src_vert = src_vert[new_src]
    if new_faces.shape[0] == 0:
        if len(indices) < 3:
            if source_index_count is not None and source_index_count >= 3:
                raise SimplifyEmpty(f'{name}: nothing was left to simplify - duplicate removal, Voxel Remesh or Pre-prune took every triangle. Lower Pre-prune or turn it off')
            raise SimplifyEmpty(f'{name}: the source mesh has no triangles')
        raise SimplifiedAway(f'{name}: simplification returned 0 triangles. Lower Target Error (Prune removes whole disconnected parts once the error budget covers them) or turn Prune off')
    finish = SimpleNamespace(do_merge=do_merge, merge_threshold=merge_threshold, use_decimate_finish=use_decimate_finish, gpu_optimize=gpu_optimize, normals_mode=normals_mode, smooth_angle=smooth_angle, flatten_panels=flatten_panels, panel_bevel_ratio=panel_bevel_ratio, smooth_normal_relax=smooth_normal_relax, texture_size=texture_size, fill_new_holes=fill_new_holes, importance_weight=importance_weight, drop_copies=drop_duplicates)
    obj, before_tris, after_tris, report = _finish_lod(context, src, name, finish, positions=positions, indices=indices, new_pos=new_pos, new_faces=new_faces, new_norm=new_norm, new_uv=new_uv, new_mat_ids=new_mat_ids, new_colors=new_colors, new_importance=new_importance, src_vert=src_vert, old_mat=mat_ids if use_attributes else vert_mat, source_index_count=source_index_count, materials=materials, uv_info=uv_info, color_info=color_info, notes=notes, weights=weights, flat_source=flat_source, src_shape=src_shape, target_index_count=target_index_count)
    return (obj, before_tris, after_tris, result_error, report)


def simplify_objects_together(context, srcs, names, ratio, target_error, options, use_attributes, normal_weight, uv_weight, do_merge, merge_threshold, use_vertex_update=False, protect_uv_seams=False, use_vcolor_importance=False, importance_weight=0.5, preprune_threshold=0.0, use_multi_uv=False, normals_mode='PRESERVE', smooth_angle=0.523599, use_decimate_finish=False, importance_source='VCOLOR', importance_vgroup='', flatten_panels=False, panel_bevel_ratio=0.02, smooth_normal_relax=1.5, texture_size=0, importance_strength=0.0, drop_duplicates=False, fill_tiny_holes=False, fill_holes_span=HOLE_FILL_SPAN, fill_new_holes=False, protect_material_borders=False, preprune_budget=1.0, retarget_steps=0, skip_unwrapped_uv=False, source_scans=None, gpu_optimize=False, target_tris=0, check_shape=True, level=0, uv_by_order=True, tolerance=None, repair_uv_islands=False):
    """srcs simplified as one mesh, then cut back into one LOD per source.
    Merged in world space; where two parts' open edges meet, the vertices are
    snapped onto one position, so meshoptimizer sees a seam (Kind_Seam) and
    collapses both sides in tandem - no crack. Those vertices also carry the
    Protect bit, which keeps them Kind_Seam under Permissive: Kind_Complex
    collapses only along the seam too (kCanCollapse), but getComplexTarget
    falls back to the target vertex itself when no edge loop leads to a
    matching wedge, and that vertex can belong to the other part. Never seen
    on the test tube; the split below refuses such a triangle either way. One
    target and one error for the whole asset; ratio counts every part.
    Sloppy, Voxel Remesh and the Decimate finish build vertices of their own
    and cannot be cut back, so they are refused. repair_uv_islands runs per
    part after the cut, where its copies cannot leave the part's rows.
    Returns ([(obj or None, before, after, report)] per source,
    result_error, joint report)."""
    if use_decimate_finish:
        raise ValueError('Sloppy, Voxel Remesh and Finish with Decimate cannot simplify parts together')
    if tolerance is not None:
        options |= MESHOPT_ERROR_ABSOLUTE
        target_error = tolerance
    scans = list(source_scans) if source_scans else [None] * len(srcs)
    reads = [_read_source(context, src, name, use_attributes, use_multi_uv=use_multi_uv, use_vcolor_importance=use_vcolor_importance, importance_source=importance_source, importance_vgroup=importance_vgroup, skip_unwrapped_uv=skip_unwrapped_uv, source_scan=scan, drop_duplicates=drop_duplicates, level=level, fill_tiny_holes=fill_tiny_holes, fill_holes_span=fill_holes_span, snap_tol=merge_threshold if do_merge else 0.0) for src, name, scan in zip(srcs, names, scans)]
    frames = [_part_frame(src) for src in srcs]
    results = [None] * len(srcs)
    live = []
    for k, (rd, src) in enumerate(zip(reads, srcs)):
        if frames[k][2] is None:
            print(f'[LOD Generator] {src.name} has a zero scale and cannot be simplified with the other parts - left out')
        elif not len(rd.indices):
            print(f'[LOD Generator] {src.name}: ' + ('every material leaves this level (Remove Materials)' if rd.removed else 'no triangles') + ' - no LOD object for it')
        else:
            live.append(k)
    if not live:
        raise SimplifyEmpty(f'{names[0]}: no part has triangles to simplify')
    parts = [reads[k] for k in live]
    sizes = [len(rd.positions) for rd in parts]
    offsets = np.concatenate([[0], np.cumsum(sizes)]).astype(np.int64)
    n = int(offsets[-1])
    part_of = np.repeat(np.arange(len(parts), dtype=np.int64), sizes)
    pos = np.empty((n, 3), dtype=np.float32)
    for j, k in enumerate(live):
        lin, t, _ = frames[k]
        pos[offsets[j]:offsets[j + 1]] = parts[j].positions.astype(np.float64) @ lin.T + t
    idx = np.concatenate([rd.indices.astype(np.int64) + offsets[j] for j, rd in enumerate(parts)]).astype(np.uint32)
    union = {}
    mat_u = np.zeros(n, dtype=np.int32)
    for j, rd in enumerate(parts):
        local = rd.mat_ids if use_attributes else rd.vert_mat
        lut = np.array([union.setdefault(m, len(union)) for m in rd.materials or [None]], dtype=np.int32)
        if local is not None:
            mat_u[offsets[j]:offsets[j + 1]] = lut[np.clip(local, 0, len(lut) - 1)]
        else:
            mat_u[offsets[j]:offsets[j + 1]] = lut[0]
    tris = idx.reshape(-1, 3).astype(np.int64)
    tri_part = part_of[tris[:, 0]]
    candidates = []
    for j in range(len(parts)):
        lo_, hi_ = (offsets[j], offsets[j + 1])
        found = _border_vertices(pos[lo_:hi_], tris[tri_part == j] - lo_)
        candidates.append(found + lo_)
    used = np.unique(idx)
    extent = float((pos[used].max(axis=0) - pos[used].min(axis=0)).max())
    junction = _snap_junctions(pos, part_of, np.concatenate(candidates), JOINT_SNAP * extent)
    target_index_count = _target_index_count(sum((rd.source_len for rd in parts)), ratio, target_tris)
    target_index_count = min(target_index_count, len(idx))
    if preprune_threshold > 0.0:
        idx, used_thr, removed = apply_preprune(pos, idx, preprune_threshold, preprune_budget)
        if removed:
            note = '' if used_thr == preprune_threshold else f' (threshold backed off to {used_thr:.4f})'
            print(f'[LOD Generator] {names[0]}: Pre-prune removed {removed} triangles{note}')
        target_index_count = min(target_index_count, len(idx))
    mask_on = [rd.use_vcolor_importance and rd.has_color for rd in parts]
    smooth = [not rd.flat_source for rd in parts]
    lock_parts = []
    junction_lock = np.zeros(n, dtype=np.uint8)
    junction_lock[junction] |= native_build.MESHOPT_VERTEX_PROTECT
    lock_parts.append(junction_lock)
    print(f'[LOD Generator] {names[0]}: simplifying {len(parts)} parts together, {int(junction.sum())} seam vertices between them')
    normals_w = uvs = imp_arg = colors_m = None
    uv_cols = [[] for _ in parts]
    has_uv = False
    imp_w = 0.0
    if use_attributes:
        if not any(smooth):
            normal_weight = 0.0
        normals_w = np.zeros((n, 3), dtype=np.float32)
        for j, k in enumerate(live):
            if smooth[j]:
                normals_w[offsets[j]:offsets[j + 1]] = _unit_rows(parts[j].normals.astype(np.float64) @ frames[k][2])
        others = 3 + 0 + 1
        if not uv_by_order:
            uv_names = []
            for rd in parts:
                for nm in rd.uv_info['names']:
                    if nm not in uv_names:
                        uv_names.append(nm)
            if 2 * len(uv_names) + others > MAX_ATTRIBUTE_COLUMNS:
                print(f'[LOD Generator] {names[0]}: {len(uv_names)} differently named UV maps across the parts - matched by position instead (meshoptimizer takes {MAX_ATTRIBUTE_COLUMNS} attribute columns)')
                uv_by_order = True
        for j, rd in enumerate(parts):
            uv_cols[j] = list(range(2 * len(rd.uv_info['names']))) if uv_by_order else [c for nm in rd.uv_info['names'] for c in (2 * uv_names.index(nm), 2 * uv_names.index(nm) + 1)]
        width = max((max(c) + 1 for c in uv_cols if c), default=0)
        has_uv = width > 0
        uvs = np.zeros((n, max(width, 2)), dtype=np.float32)
        for j, rd in enumerate(parts):
            if uv_cols[j]:
                uvs[offsets[j]:offsets[j + 1], uv_cols[j]] = rd.uvs
        if any(mask_on):
            imp_arg = np.zeros(n, dtype=np.float32)
            for j, rd in enumerate(parts):
                if mask_on[j]:
                    imp_arg[offsets[j]:offsets[j + 1]] = rd.importance
            imp_w = importance_weight
        if (protect_uv_seams or protect_material_borders) and options & native_build.MESHOPT_PERMISSIVE:
            lock_parts.append(build_seam_protect_lock(pos, uvs, has_uv, mat_u, protect_uv=protect_uv_seams, protect_material=protect_material_borders))
        if imp_arg is not None:
            lock_parts.append(build_importance_priority(imp_arg, importance_strength))
    vertex_lock = None
    for part in lock_parts:
        if part is not None:
            vertex_lock = part if vertex_lock is None else vertex_lock | part
    src_shape = shape_extent(pos, idx) if check_shape else None
    options = apply_sparse_option(options, pos, idx)
    out_pos, out_norm, out_uv, out_col = (pos, normals_w, uvs, None)
    if use_attributes and use_vertex_update:
        held = {}

        def _update_call(err):
            up, simp, un, uu, uc, res = native_simplify_with_update(pos, normals_w, uvs, has_uv, idx, target_index_count, err, options, normal_weight, uv_weight, vertex_lock=vertex_lock, importance=imp_arg, importance_weight=imp_w)
            held[id(simp)] = (simp, up, un, uu, uc)
            return (simp, res)
        simplified, result_error, used_err, extra = simplify_to_target(_update_call, target_index_count, target_error, steps=retarget_steps)
        _, out_pos, out_norm, out_uv, out_col = held[id(simplified)]
    else:
        if use_attributes:

            def _call(err):
                return native_simplify_attributes(pos, normals_w, uvs, has_uv, idx, target_index_count, err, options, normal_weight, uv_weight, vertex_lock=vertex_lock, importance=imp_arg, importance_weight=imp_w)
        else:
            zero = np.zeros((n, 3), dtype=np.float32)

            def _call(err):
                return native_simplify_attributes(pos, zero, None, False, idx, target_index_count, err, options, 0.0, 0.0, vertex_lock=vertex_lock)
        simplified, result_error, used_err, extra = simplify_to_target(_call, target_index_count, target_error, steps=retarget_steps)
    if extra:
        print(f'[LOD Generator] {names[0]}: overshot the target, Target Error lowered to {used_err:.4f} in {extra} pass(es)')
    mixed = _spanning_triangles(simplified, part_of)
    if mixed:
        raise RuntimeError(f'{mixed} triangles came out spanning two parts - the seam between them was not held')
    unique_idx, inverse = np.unique(simplified, return_inverse=True)
    new_pos_m = np.asarray(out_pos, dtype=np.float32)[unique_idx]
    new_faces_m = inverse.ravel().astype(np.uint32).reshape(-1, 3)
    if not len(new_faces_m):
        raise SimplifiedAway(f'{names[0]}: simplification returned 0 triangles. Lower Target Error (Prune removes whole disconnected parts once the error budget covers them) or turn Prune off')
    finish = SimpleNamespace(do_merge=do_merge, merge_threshold=merge_threshold, use_decimate_finish=False, gpu_optimize=gpu_optimize, normals_mode=normals_mode, smooth_angle=smooth_angle, flatten_panels=flatten_panels, panel_bevel_ratio=panel_bevel_ratio, smooth_normal_relax=smooth_normal_relax, texture_size=texture_size, fill_new_holes=fill_new_holes, importance_weight=importance_weight, drop_copies=drop_duplicates)
    bounds = np.searchsorted(unique_idx, offsets)
    face_part = part_of[unique_idx[new_faces_m[:, 0]]]
    old_tris = idx.reshape(-1, 3).astype(np.int64)
    old_part = part_of[old_tris[:, 0]]
    part_area = np.zeros(len(live))
    if texture_size:
        tri = new_pos_m[new_faces_m.astype(np.int64)].astype(np.float64)
        np.add.at(part_area, face_part, 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1))
    built = []
    try:
        for j, k in enumerate(live):
            rd, src = (parts[j], srcs[k])
            a, b = (int(bounds[j]), int(bounds[j + 1]))
            faces = new_faces_m[face_part == j].astype(np.int64) - a
            if not len(faces):
                print(f'[LOD Generator] {src.name}: nothing left of this part at this level - no LOD object for it')
                results[k] = (None, rd.source_len // 3, 0, {'retention': None, 'notes': rd.notes, 'shape': None, 'folds': 0, 'fold_share': 0.0, 'flat': rd.flat_source})
                continue
            lin, t, inv = frames[k]
            glob = unique_idx[a:b]
            loc = glob - offsets[j]
            local = rd.positions[loc].astype(np.float32, copy=True)
            moved = np.any(new_pos_m[a:b] != pos[glob], axis=1)
            if moved.any():
                local[moved] = (new_pos_m[a:b][moved].astype(np.float64) - t) @ inv.T
            norm = uv = mat = col = imp = None
            if use_attributes:
                if out_norm is normals_w or not normal_weight or (not smooth[j]):
                    norm = rd.normals[loc]
                else:
                    norm = _unit_rows(out_norm[glob].astype(np.float64) @ lin).astype(np.float32)
                if rd.has_uv:
                    uv = out_uv[glob][:, uv_cols[j]]
                mat = rd.mat_ids[loc]
                if rd.colors_arg is not None:
                    col = rd.colors[loc].copy()
                if mask_on[j]:
                    imp = rd.importance[loc]
            elif rd.vert_mat is not None:
                mat = rd.vert_mat[loc]
            src_vert = None if rd.weights is None else rd.src_vert[loc]
            part_idx = (old_tris[old_part == j] - offsets[j]).ravel()
            if uv is not None and _repair_applies(repair_uv_islands, True, options, protect_uv_seams):
                judge = local
                fixed = None
                try:
                    fixed = repair_torn_uv_islands(rd.positions, part_idx, rd.uvs, faces, loc, judge, uv)
                except Exception as exc:
                    print(f'[LOD Generator] {names[k]}: UV island repair failed: {exc}')
                    traceback.print_exc()
                if fixed is not None and fixed[3]:
                    copy = fixed[1]
                    faces = fixed[0].reshape(-1, 3).astype(np.int64)
                    uv, local, norm, mat = (fixed[2], local[copy], norm[copy], mat[copy])
                    col = col[copy] if col is not None else None
                    imp = imp[copy] if imp is not None else None
                    src_vert = src_vert[copy] if src_vert is not None else None
                    print(f'[LOD Generator] {names[k]}: Repair UV Islands re-read {fixed[3]} corners on {fixed[4]} triangles')
            finish.texture_area_scale = float(part_area.sum() / part_area[j]) if part_area[j] > 0.0 else 1.0
            obj, before, after, report = _finish_lod(context, src, names[k], finish, positions=rd.positions, indices=part_idx, new_pos=local, new_faces=faces.astype(np.uint32), new_norm=norm, new_uv=uv, new_mat_ids=mat, new_colors=col, new_importance=imp, src_vert=src_vert, old_mat=rd.mat_ids if use_attributes else rd.vert_mat, source_index_count=rd.source_len, materials=rd.materials, uv_info=rd.uv_info, color_info=rd.color_info, notes=rd.notes, weights=rd.weights, flat_source=rd.flat_source, src_shape=None, target_index_count=len(faces) * 3)
            built.append(obj)
            if report['retention'] is None and rd.materials:
                first = rd.materials[0]
                report['retention'] = [(first.name if first is not None else '', len(part_idx) // 3, after)]
            results[k] = (obj, before, after, report)
    except Exception:
        for obj in built:
            try:
                bpy.data.objects.remove(obj, do_unlink=True)
            except Exception:
                pass
        raise
    shape = None
    if src_shape is not None:
        try:
            chunks, faces_all, base = ([], [], 0)
            for obj in built:
                p, i = mesh_to_position_buffers(obj.data)
                m = np.array(obj.matrix_world, dtype=np.float64)
                chunks.append(p.astype(np.float64) @ m[:3, :3].T + m[:3, 3])
                faces_all.append(i.astype(np.int64) + base)
                base += len(p)
            if chunks:
                shape = shape_loss(src_shape, shape_extent(np.concatenate(chunks), np.concatenate(faces_all)))
            if shape is not None:
                vol = 'volume n/a (thin shell)' if shape['thin'] else 'volume n/a (error bar too wide)' if shape['volume'] is None else f"volume {-100.0 * shape['volume']:+.1f}% +-{100.0 * shape['uncertainty']:.1f}"
                print(f"[LOD Generator] {names[0]} with its parts shape: {vol}, box {-100.0 * shape['axis']:+.1f}%, boundary shift {100.0 * shape['boundary']:.2f}% of area")
        except Exception as exc:
            print(f'[LOD Generator] Shape check skipped on {names[0]}: {exc}')
    notes = []
    for r in results:
        for code in r[3]['notes'] if r is not None else ():
            if code not in notes:
                notes.append(code)
    if any(mask_on) and 'mask_missing' in notes:
        notes.remove('mask_missing')
    folded = [r[3] for r in results if r is not None and r[3]['folds']]
    joint = {'retention': _merge_retention((r[3]['retention'] for r in results if r is not None)), 'notes': notes, 'shape': shape, 'folds': sum((r['folds'] for r in folded)), 'folded_parts': sorted(((names[k], r[3]['folds'], r[3]['fold_share']) for k, r in enumerate(results) if r is not None and r[3]['folds']), key=lambda item: -item[2]), 'flat': bool(folded) and all((r['flat'] for r in folded))}
    joint["omitted_parts"] = [k for k, rd in enumerate(reads)
                              if rd.removed and not len(rd.indices)]
    return (results, result_error, joint)
