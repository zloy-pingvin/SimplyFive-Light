"""Bundled native helpers for weld, topology and Sharp Loops.

The shared core binary also serves Pro. Light binds only the helpers it uses.
Handles belong to native_build so disabling the add-on releases them on Windows.
"""

import ctypes
import os

from . import native_build

NAME = "lodgen_core"
ABI = 3          # lodgen_xatlas_abi() of the library this file was written for

_lib = [None, None]   # [CDLL, handle]
_refused = [None]     # the path that would not load or spoke another ABI: not tried again


def _path():
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, NAME + native_build.get_dll_ext())
    return path if os.path.exists(path) else None


def _load():
    lib, handle = _lib
    if lib is not None and handle in native_build._loaded_handles:
        return lib
    _lib[0] = _lib[1] = None
    path = _path()
    if path is None or path == _refused[0]:
        return None
    try:
        lib = ctypes.CDLL(path)
    except OSError as exc:
        print(f"[LOD Generator] Could not load {path}: {exc}")
        _refused[0] = path
        return None
    native_build._loaded_handles.append(lib._handle)
    # A library loaded anew (after an unload it may land on the same base
    # address, so the same handle number): every per-library setup below -
    # argtypes, the part checks, native_probe's self-checks - runs again on
    # this CDLL.
    _tools[0] = None
    from . import native_probe
    native_probe.reset()
    try:
        abi = lib.lodgen_xatlas_abi
    except AttributeError:
        print(f"[LOD Generator] {path} has no lodgen_xatlas_abi - not {NAME}, not used")
        _refused[0] = path
        return None
    abi.argtypes = []
    abi.restype = ctypes.c_int
    if abi() != ABI:
        print(f"[LOD Generator] {path} speaks ABI {abi()}, this add-on {ABI} - not used")
        _refused[0] = path
        return None
    _lib[0], _lib[1] = lib, lib._handle
    return lib


PACK_FIT_STEPS = 5     # halvings of the scale bracket: the last one moves it under 1%


_tools = [None, False]   # handle whose geometry tools were checked, and the verdict
TOOLS_ABI = 2            # lodgen_tools_abi()


def tools_available():
    """The library loads and supports the geometry helper ABI."""
    lib = _load()
    if lib is None:
        return False
    if _tools[0] is not lib:
        _tools[0] = lib
        try:
            fn = lib.lodgen_tools_abi
        except AttributeError:
            _tools[1] = False
        else:
            fn.argtypes = []
            fn.restype = ctypes.c_int
            _tools[1] = fn() == TOOLS_ABI
            if _tools[1]:
                ip = ctypes.POINTER(ctypes.c_int32)
                try:
                    fr = lib.lodgen_tools_face_regions
                except AttributeError:
                    pass
                else:
                    fr.argtypes = [ctypes.c_int32, ctypes.c_int32, ip, ip,
                                   ctypes.POINTER(ctypes.c_uint8), ip]
                    fr.restype = ctypes.c_int
    return _tools[1]


def face_regions(face_count, edge_face_start, edge_face, cut):
    """smart_seams._face_regions' union-find in the library: the root per
    face (int32), the same roots as the Python's; None without it."""
    import numpy as np
    if not tools_available() or not hasattr(_lib[0], "lodgen_tools_face_regions"):
        return None
    efs = np.ascontiguousarray(edge_face_start, dtype=np.int32)
    ef = np.ascontiguousarray(edge_face, dtype=np.int32)
    c = np.ascontiguousarray(cut, dtype=np.uint8)
    out = np.empty(int(face_count), dtype=np.int32)
    ip = ctypes.POINTER(ctypes.c_int32)
    if _lib[0].lodgen_tools_face_regions(int(face_count), len(efs) - 1, efs.ctypes.data_as(ip),
                                         ef.ctypes.data_as(ip), c.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                                         out.ctypes.data_as(ip)) != 0:
        return None
    return out


def union_pairs(n, a, b):
    """A Python-order union-find over pairs (a[k], b[k]) in the library: the
    root per item (int64), the same as the loop's; None without it."""
    import numpy as np
    if not tools_available():
        return None
    lib = _lib[0]
    try:
        fn = lib.lodgen_tools_union_pairs
    except AttributeError:
        return None
    ip = ctypes.POINTER(ctypes.c_int32)
    fn.argtypes = [ctypes.c_int32, ctypes.c_int32, ip, ip, ip]
    fn.restype = ctypes.c_int
    aa = np.ascontiguousarray(a, dtype=np.int32)
    bb = np.ascontiguousarray(b, dtype=np.int32)
    out = np.empty(int(n), dtype=np.int32)
    if fn(int(n), len(aa), aa.ctypes.data_as(ip), bb.ctypes.data_as(ip), out.ctypes.data_as(ip)) != 0:
        return None
    return out.astype(np.int64)


def _points(pos):
    """(array, f32 flag) for close_pairs / weld: float32 stays float32 (the
    distances then run in float32, as numpy's on it), the rest float64."""
    import numpy as np
    a = np.asarray(pos)
    if a.dtype == np.float32:
        return np.ascontiguousarray(a.reshape(-1, 3)), 1
    return np.ascontiguousarray(a, dtype=np.float64).reshape(-1, 3), 0


def close_pairs(pos, threshold, max_cell):
    """mesh_ops._distance_pairs in the library: ('pairs', (k, 2) int64 sorted
    unique), ('dense', biggest cell) where the Python raises WeldTooDense, or
    None without it."""
    import numpy as np
    if not tools_available():
        return None
    lib = _lib[0]
    try:
        fn = lib.lodgen_tools_close_pairs
    except AttributeError:
        return None
    ip = ctypes.POINTER(ctypes.c_int32)
    fn.argtypes = [ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32, ctypes.c_double, ctypes.c_int32,
                   ctypes.c_int32, ip, ip, ip]
    fn.restype = ctypes.c_int
    p, f32 = _points(pos)
    count, biggest = ctypes.c_int32(0), ctypes.c_int32(0)
    cap = max(len(p), 16)
    for _ in range(2):
        out = np.empty((cap, 2), dtype=np.int32)
        r = fn(len(p), p.ctypes.data, f32, float(threshold), int(max_cell), cap, out.ctypes.data_as(ip),
               ctypes.byref(count), ctypes.byref(biggest))
        if r == 1:
            return 'dense', int(biggest.value)
        if r == 2:
            cap = int(count.value)
            continue
        if r != 0:
            return None
        return 'pairs', out[:count.value].astype(np.int64)
    return None


def weld(pos, threshold, scale, max_cell):
    """mesh_ops.weld_position_buffers' grouping in the library: ('weld',
    labels int64 per vertex, rep int64 per label), ('dense', biggest cell)
    where the Python raises WeldTooDense, or None without it."""
    import numpy as np
    if not tools_available():
        return None
    lib = _lib[0]
    try:
        fn = lib.lodgen_tools_weld
    except AttributeError:
        return None
    ip = ctypes.POINTER(ctypes.c_int32)
    lp = ctypes.POINTER(ctypes.c_int64)
    fn.argtypes = [ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32, ctypes.c_double, ctypes.c_double,
                   ctypes.c_int32, lp, ip, ip, ip]
    fn.restype = ctypes.c_int
    p, f32 = _points(pos)
    labels = np.empty(len(p), dtype=np.int64)
    rep = np.empty(max(len(p), 1), dtype=np.int32)
    count, biggest = ctypes.c_int32(0), ctypes.c_int32(0)
    r = fn(len(p), p.ctypes.data, f32, float(scale), float(threshold), int(max_cell),
           labels.ctypes.data_as(lp), rep.ctypes.data_as(ip), ctypes.byref(count), ctypes.byref(biggest))
    if r == 1:
        return 'dense', int(biggest.value)
    if r != 0:
        return None
    return 'weld', labels, rep[:count.value].astype(np.int64)


def open_edges(corner_pos, pos_count):
    """mesh_ops._open_edges in the library: (T, 3) bool, or None."""
    import numpy as np
    if not tools_available():
        return None
    lib = _lib[0]
    try:
        fn = lib.lodgen_tools_open_edges
    except AttributeError:
        return None
    fn.argtypes = [ctypes.c_int32, ctypes.c_void_p, ctypes.c_int64, ctypes.c_void_p]
    fn.restype = ctypes.c_int
    a = np.ascontiguousarray(corner_pos, dtype=np.int64).reshape(-1, 3)
    out = np.empty(a.shape, dtype=np.uint8)
    if fn(len(a), a.ctypes.data, int(pos_count), out.ctypes.data) != 0:
        return None
    return out.astype(bool)


def relax_normals(co, lv, nxt, prv, face, nf, group, smoothing, passes):
    """mesh_ops.relax_normals_on_marks' numbers after its corner groups, in
    the library: the corner normals (nl, 3) float32, or None."""
    import numpy as np
    if not tools_available():
        return None
    lib = _lib[0]
    try:
        fn = lib.lodgen_tools_relax_normals
    except AttributeError:
        return None
    vp = ctypes.c_void_p
    fn.argtypes = [ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, vp, vp, vp, vp, vp, vp,
                   ctypes.c_double, ctypes.c_int32, vp]
    fn.restype = ctypes.c_int
    c = np.ascontiguousarray(co, dtype=np.float64).reshape(-1, 3)
    arrs = [np.ascontiguousarray(a, dtype=np.int32) for a in (lv, nxt, prv, face, group)]
    nl = len(arrs[0])
    out = np.empty((nl, 3), dtype=np.float32)
    if fn(nl, int(nf), len(c), c.ctypes.data, *(a.ctypes.data for a in arrs), float(smoothing),
          int(passes), out.ctypes.data) != 0:
        return None
    return out


def stable_order(key, key_count):
    """np.argsort(key, kind='stable') for keys 0 .. key_count - 1, by
    counting in the library (int64), or None."""
    import numpy as np
    if not tools_available():
        return None
    lib = _lib[0]
    try:
        fn = lib.lodgen_tools_stable_order
    except AttributeError:
        return None
    fn.argtypes = [ctypes.c_int64, ctypes.c_void_p, ctypes.c_int64, ctypes.c_void_p]
    fn.restype = ctypes.c_int
    k = np.ascontiguousarray(key, dtype=np.int64)
    out = np.empty(len(k), dtype=np.int32)
    if fn(len(k), k.ctypes.data, int(key_count), out.ctypes.data) != 0:
        return None
    return out.astype(np.int64)


class BridgeContext:
    """One bridge_gaps pass in the library: the graph, positions, blocked
    edges, strengths and vertex flags its searches share, copied once.
    search() -> (path, cost, target), None, or NotImplemented on a failure
    (the caller runs the Python). Freed by free() or with the object -
    never after the library it came from is gone."""

    def __init__(self, handle, lib, keep):
        self._h, self._lib, self._keep = handle, lib, keep

    @classmethod
    def build(cls, start, edge, far, co, blocked, strength, flags, deg):
        import numpy as np
        if not tools_available():
            return None
        lib = _lib[0]
        try:
            fn = lib.lodgen_tools_bridge_ctx
            lib.lodgen_tools_bridge_ctx_free
            lib.lodgen_tools_bridge_search
        except AttributeError:
            return None
        vp, i32 = ctypes.c_void_p, ctypes.c_int32
        fn.argtypes = [i32, i32, vp, vp, vp, vp, vp, vp, vp, vp]
        fn.restype = vp
        lib.lodgen_tools_bridge_ctx_free.argtypes = [vp]
        lib.lodgen_tools_bridge_ctx_free.restype = None
        lib.lodgen_tools_bridge_search.argtypes = [vp, i32, i32, i32, i32, vp, i32, vp, ctypes.c_double,
                                                   ctypes.c_double, ctypes.c_double, ctypes.c_double, i32,
                                                   ctypes.c_double, i32, vp, vp, vp, vp]
        lib.lodgen_tools_bridge_search.restype = ctypes.c_int
        a = [np.ascontiguousarray(x, dtype=np.int32) for x in (start, edge, far)]
        c = np.ascontiguousarray(co, dtype=np.float32).reshape(-1, 3)
        b = np.ascontiguousarray(blocked, dtype=np.uint8)
        st = np.ascontiguousarray(strength, dtype=np.float64)
        f = np.ascontiguousarray(flags, dtype=np.uint8)
        d = np.ascontiguousarray(deg, dtype=np.int32)
        if len(c) != len(f) or len(a[0]) != len(f) + 1 or len(b) != len(st):
            return None
        h = fn(len(f), len(b), a[0].ctypes.data, a[1].ctypes.data, a[2].ctypes.data, c.ctypes.data,
               b.ctypes.data, st.ctypes.data, f.ctypes.data, d.ctypes.data)
        if not h:
            return None
        return cls(h, lib, _lib[1])

    def _alive(self):
        # unload_native frees the handles without touching _lib: check both
        return (bool(self._h) and _lib[0] is self._lib and _lib[1] == self._keep
                and self._keep in native_build._loaded_handles)

    def search(self, start, in_edge, in_other, near, avoid, max_turn, ref, turn_w, flat_w, max_steps, big):
        import numpy as np
        if not self._alive():
            return NotImplemented
        nr = np.fromiter(near, dtype=np.int32, count=len(near))
        av = np.fromiter(avoid, dtype=np.int32, count=len(avoid))
        cap = int(max_steps) + 2
        path = np.empty(cap, dtype=np.int32)
        n, cost, target = ctypes.c_int32(0), ctypes.c_double(0.0), ctypes.c_int32(-1)
        r = self._lib.lodgen_tools_bridge_search(
            ctypes.c_void_p(self._h), int(start), int(in_edge), int(in_other), len(nr), nr.ctypes.data,
            len(av), av.ctypes.data, float(max_turn), float(ref), float(turn_w), float(flat_w),
            int(max_steps), float(big), cap, path.ctypes.data, ctypes.byref(n), ctypes.byref(cost),
            ctypes.byref(target))
        if r == 0:
            return None
        if r != 1:
            return NotImplemented
        return path[:n.value].tolist(), cost.value, int(target.value)

    def free(self):
        if self._alive():
            self._lib.lodgen_tools_bridge_ctx_free(ctypes.c_void_p(self._h))
        self._h = None

    def __del__(self):
        try:
            self.free()
        except Exception:
            pass


def mu_turn(prev, v, nxt):
    """The bridge search's turn (mathutils' _deviation) per triple of
    float32 points, in the library: float64 array, or None (native_probe)."""
    import numpy as np
    if not tools_available():
        return None
    lib = _lib[0]
    try:
        fn = lib.lodgen_tools_mu_turn
    except AttributeError:
        return None
    fn.argtypes = [ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    fn.restype = ctypes.c_int
    a, b, c = (np.ascontiguousarray(x, dtype=np.float32).reshape(-1, 3) for x in (prev, v, nxt))
    out = np.empty(len(a))
    if fn(len(a), a.ctypes.data, b.ctypes.data, c.ctypes.data, out.ctypes.data) != 0:
        return None
    return out
