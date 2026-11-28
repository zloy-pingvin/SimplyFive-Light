import bpy


import os


import re


import sys


import json


import ctypes


def get_build_dir():
    base = bpy.utils.user_resource('SCRIPTS')
    path = os.path.join(base, "lodgen_meshopt_native_build")
    os.makedirs(path, exist_ok=True)
    return path


def get_dll_ext():
    return ".dll" if sys.platform.startswith("win") else (".dylib" if sys.platform == "darwin" else ".so")


def get_flags_path():
    return os.path.join(get_build_dir(), "meshopt_flags.json")


_native_lib = None


_loaded_handles = []


FLAG_BITS = {
    "permissive": ("meshopt_SimplifyPermissive", 32),
    "protect": ("meshopt_SimplifyVertex_Protect", 2),
    "lock": ("meshopt_SimplifyVertex_Lock", 1),
    "priority": ("meshopt_SimplifyVertex_Priority", 4),
    "regularize": ("meshopt_SimplifyRegularize", 16),
    "regularize_light": ("meshopt_SimplifyRegularizeLight", 64),
    "remesh_shell": ("meshopt_RemeshShell", 1),
    "remesh_solve": ("meshopt_RemeshSolve", 2),
    "preserve_folds": ("meshopt_SimplifyPreserveFolds", 128),
}


FIXED_FLAGS = {
    "meshopt_SimplifyLockBorder": 1,
    "meshopt_SimplifySparse": 2,
    "meshopt_SimplifyErrorAbsolute": 4,
    "meshopt_SimplifyPrune": 8,
}


MESHOPT_BUILT_VERSION = "not built yet"


_C_TYPE_WORDS = {"void", "int", "unsigned", "signed", "char", "short", "long",
                 "size_t", "float", "double"}


def _c_type(decl):
    """'const unsigned int* indices' -> c_uint_p."""
    bare = re.sub(r"\bconst\b", " ", decl)
    words = bare.replace("*", " ").split()
    if len(words) > 1 and words[-1] not in _C_TYPE_WORDS:
        words = words[:-1]
    key = " ".join(words) + "*" * bare.count("*")
    if key not in _C_TYPES:
        raise RuntimeError(f"unknown C type '{key}' in '{decl.strip()}'")
    return _C_TYPES[key]


def _split_declaration(proto):
    """'size_t meshopt_x(a, b);' -> ('size_t', 'meshopt_x', ['a', 'b'])."""
    match = re.match(r"^(.*?)\b(meshopt_\w+)\s*\((.*)\)\s*;$", proto)
    if not match:
        raise RuntimeError(f"could not parse '{proto}'")
    params = [p.strip() for p in match.group(3).split(",") if p.strip()]
    return match.group(1).strip(), match.group(2), [] if params == ["void"] else params


DECLARATIONS = {
    "meshopt_simplify": (
        "size_t meshopt_simplify(unsigned int* destination, const unsigned int* indices, "
        "size_t index_count, const float* vertex_positions, size_t vertex_count, "
        "size_t vertex_positions_stride, size_t target_index_count, float target_error, "
        "unsigned int options, float* result_error);"),
    "meshopt_simplifyWithAttributes": (
        "size_t meshopt_simplifyWithAttributes(unsigned int* destination, "
        "const unsigned int* indices, size_t index_count, const float* vertex_positions, "
        "size_t vertex_count, size_t vertex_positions_stride, const float* vertex_attributes, "
        "size_t vertex_attributes_stride, const float* attribute_weights, "
        "size_t attribute_count, const unsigned char* vertex_lock, size_t target_index_count, "
        "float target_error, unsigned int options, float* result_error);"),
    "meshopt_simplifyWithUpdate": (
        "size_t meshopt_simplifyWithUpdate(unsigned int* indices, size_t index_count, "
        "float* vertex_positions, size_t vertex_count, size_t vertex_positions_stride, "
        "float* vertex_attributes, size_t vertex_attributes_stride, "
        "const float* attribute_weights, size_t attribute_count, "
        "const unsigned char* vertex_lock, size_t target_index_count, float target_error, "
        "unsigned int options, float* result_error);"),
    "meshopt_simplifyPrune": (
        "size_t meshopt_simplifyPrune(unsigned int* destination, const unsigned int* indices, "
        "size_t index_count, const float* vertex_positions, size_t vertex_count, "
        "size_t vertex_positions_stride, float target_error);"),
    "meshopt_simplifySloppy": (
        "size_t meshopt_simplifySloppy(unsigned int* destination, const unsigned int* indices, "
        "size_t index_count, const float* vertex_positions, size_t vertex_count, "
        "size_t vertex_positions_stride, const unsigned char* vertex_lock, "
        "size_t target_index_count, float target_error, float* result_error);"),
    "meshopt_generateNormals": (
        "void meshopt_generateNormals(float* result, const unsigned int* indices, "
        "size_t index_count, const float* vertex_positions, size_t vertex_count, "
        "size_t vertex_positions_stride, float crease_angle, float smoothing);"),
    "meshopt_remesh": (
        "size_t meshopt_remesh(float* destination, size_t max_triangle_count, "
        "const unsigned int* indices, size_t index_count, const float* vertex_positions, "
        "size_t vertex_count, size_t vertex_positions_stride, int resolution, "
        "unsigned int options);"),
    "meshopt_generatePositionRemap": (
        "void meshopt_generatePositionRemap(unsigned int* destination, "
        "const float* vertex_positions, size_t vertex_count, size_t vertex_positions_stride);"),
    "meshopt_generateVertexRemap": (
        "size_t meshopt_generateVertexRemap(unsigned int* destination, "
        "const unsigned int* indices, size_t index_count, const void* vertices, "
        "size_t vertex_count, size_t vertex_size);"),
    "meshopt_optimizeVertexCache": (
        "void meshopt_optimizeVertexCache(unsigned int* destination, "
        "const unsigned int* indices, size_t index_count, size_t vertex_count);"),
    "meshopt_optimizeOverdraw": (
        "void meshopt_optimizeOverdraw(unsigned int* destination, const unsigned int* indices, "
        "size_t index_count, const float* vertex_positions, size_t vertex_count, "
        "size_t vertex_positions_stride, float threshold);"),
    "meshopt_optimizeVertexFetchRemap": (
        "size_t meshopt_optimizeVertexFetchRemap(unsigned int* destination, "
        "const unsigned int* indices, size_t index_count, size_t vertex_count);"),
}


def _signature(proto):
    restype, _name, params = _split_declaration(proto)
    return _c_type(restype), [_c_type(p) for p in params]


REQUIRED = ("meshopt_simplify", "meshopt_simplifyWithAttributes",
            "meshopt_simplifyWithUpdate", "meshopt_simplifyPrune",
            "meshopt_simplifySloppy")


def _configure_signatures(lib):
    """Types on every declared function the library has, so none is ever
    called with ctypes' defaults (int return, double arguments). AttributeError
    when a REQUIRED one is missing."""
    for name, (restype, argtypes) in SIGNATURES.items():
        if name in REQUIRED or hasattr(lib, name):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = restype, argtypes


def generate_normals_fn():
    """meshopt_generateNormals, or None on a library built before it existed
    (an older or hand-built one). Not in REQUIRED, so those older builds
    still load."""
    return _lazy_fn("meshopt_generateNormals")


def _lazy_fn(name):
    """One of the functions outside REQUIRED. None when this library predates
    it, so callers keep their own fallback."""
    if _native_lib is None or not hasattr(_native_lib, name):
        return None
    fn = getattr(_native_lib, name)
    fn.restype, fn.argtypes = SIGNATURES[name]
    return fn


def position_remap_fn():
    """meshopt_generatePositionRemap: every vertex sharing a position maps to
    the first of them. Same grouping mesh_ops._position_ids does in numpy.

    void meshopt_generatePositionRemap(unsigned int* destination,
        const float* vertex_positions, size_t vertex_count,
        size_t vertex_positions_stride);"""
    return _lazy_fn("meshopt_generatePositionRemap")


def vertex_remap_fn():
    """meshopt_generateVertexRemap: identical vertex records collapse to one
    id. Fed a per-corner (vertex index, u, v) record with indices NULL it is
    the UV wedge grouping find_unwrapped_uv_layers does in numpy.

    size_t meshopt_generateVertexRemap(unsigned int* destination,
        const unsigned int* indices, size_t index_count, const void* vertices,
        size_t vertex_count, size_t vertex_size);"""
    return _lazy_fn("meshopt_generateVertexRemap")


def has_gpu_optimize():
    """Cheap enough for draw(): an older or hand-built library may lack the
    reordering calls, and a switch that silently does nothing must not be
    offered."""
    return (_native_lib is not None
            and hasattr(_native_lib, "meshopt_optimizeVertexCache"))


def optimize_vertex_cache_fn():
    """meshopt_optimizeVertexCache: reorders whole triangles so the GPU's
    post-transform cache hits more often. Triples are copied unchanged, which
    is what lets mesh_ops recover the permutation.

    void meshopt_optimizeVertexCache(unsigned int* destination,
        const unsigned int* indices, size_t index_count, size_t vertex_count);"""
    return _lazy_fn("meshopt_optimizeVertexCache")


def optimize_overdraw_fn():
    """meshopt_optimizeOverdraw: reorders triangles to shade fewer covered
    pixels, giving up at most `threshold` of the cache gain above.

    void meshopt_optimizeOverdraw(unsigned int* destination,
        const unsigned int* indices, size_t index_count,
        const float* vertex_positions, size_t vertex_count,
        size_t vertex_positions_stride, float threshold);"""
    return _lazy_fn("meshopt_optimizeOverdraw")


def optimize_vertex_fetch_remap_fn():
    """meshopt_optimizeVertexFetchRemap: old vertex -> new vertex, ordering
    the vertex buffer the way the index buffer walks it.

    size_t meshopt_optimizeVertexFetchRemap(unsigned int* destination,
        const unsigned int* indices, size_t index_count, size_t vertex_count);"""
    return _lazy_fn("meshopt_optimizeVertexFetchRemap")


def _bundled_dll_path():
    """A .dll placed right next to this .py file (same folder) - this is how
    a pre-built copy is meant to be distributed to other artists, so no
    compiler/build step is needed on their machine at all. Matches by glob
    pattern rather than an exact name, since our own build output includes a
    timestamp (lodgen_meshopt_<N>.dll) to avoid Windows file-lock issues -
    a plain "lodgen_meshopt.dll" copy works too."""
    import glob
    script_dir = os.path.dirname(os.path.abspath(__file__))
    exact = os.path.join(script_dir, "lodgen_meshopt" + get_dll_ext())
    if os.path.exists(exact):
        return exact
    matches = sorted(glob.glob(os.path.join(script_dir, "lodgen_meshopt*" + get_dll_ext())))
    return matches[0] if matches else None


def native_available():
    return _native_lib is not None


def _dll_candidates():
    path = _bundled_dll_path()
    return [path] if path else []


def try_load_native(dll_path=None):
    """Load a plain shared library via ctypes: dll_path when given (a fresh
    Rebuild), else the first of _dll_candidates() that loads. A bundled copy
    that fails to load (blocked, wrong arch) falls through to the user's own
    build instead of leaving no library at all."""
    for path in ([dll_path] if dll_path else _dll_candidates()):
        if _load_dll(path):
            return True
    return False


def _load_dll(dll_path):
    global _native_lib, MESHOPT_PERMISSIVE, MESHOPT_VERTEX_PROTECT, MESHOPT_VERTEX_LOCK, MESHOPT_VERTEX_PRIORITY, MESHOPT_BUILT_VERSION, MESHOPT_FLAGS_MISSING, MESHOPT_REGULARIZE, MESHOPT_REGULARIZE_LIGHT, MESHOPT_REMESH_SHELL, MESHOPT_REMESH_SOLVE, MESHOPT_PRESERVE_FOLDS

    try:
        lib = ctypes.CDLL(dll_path)
        _loaded_handles.append(lib._handle)
        _configure_signatures(lib)
        _native_lib = lib
        MESHOPT_FLAGS_MISSING = False

        flags_path = os.path.join(os.path.dirname(dll_path), "meshopt_flags.json")
        if not os.path.exists(flags_path):
            flags_path = get_flags_path()
        if os.path.exists(flags_path):
            try:
                with open(flags_path, "r", encoding="utf-8") as handle:
                    flags = json.load(handle)
                MESHOPT_PERMISSIVE = int(flags.get("permissive", MESHOPT_PERMISSIVE))
                MESHOPT_VERTEX_PROTECT = int(flags.get("protect", MESHOPT_VERTEX_PROTECT))
                MESHOPT_VERTEX_LOCK = int(flags.get("lock", MESHOPT_VERTEX_LOCK))
                MESHOPT_VERTEX_PRIORITY = int(flags.get("priority", MESHOPT_VERTEX_PRIORITY))
                MESHOPT_REGULARIZE = int(flags.get("regularize", MESHOPT_REGULARIZE))
                MESHOPT_REGULARIZE_LIGHT = int(flags.get("regularize_light", MESHOPT_REGULARIZE_LIGHT))
                MESHOPT_REMESH_SHELL = int(flags.get("remesh_shell", MESHOPT_REMESH_SHELL))
                MESHOPT_REMESH_SOLVE = int(flags.get("remesh_solve", MESHOPT_REMESH_SOLVE))
                # Absent from a file written before 1.3: that library has no such bit.
                MESHOPT_PRESERVE_FOLDS = int(flags.get("preserve_folds", 0))
                MESHOPT_BUILT_VERSION = flags.get("version", MESHOPT_BUILT_VERSION)
            except Exception as exc:
                print(f"[LOD Generator] Could not read flags file, using default: {exc}")
        else:
            MESHOPT_FLAGS_MISSING = True
            print("[LOD Generator] WARNING: no meshopt_flags.json found next to the DLL "
                  "or in the build folder - Permissive/Protect are using guessed "
                  "fallback values, which may be wrong for this build. Ship "
                  "meshopt_flags.json alongside the .dll when distributing it.")
            if dll_path == _bundled_dll_path():
                MESHOPT_BUILT_VERSION = "bundled (pre-built, flags file missing!)"
        return True
    except Exception as exc:
        print(f"[LOD Generator] Could not load {dll_path}: {exc}")
        return False


def unload_native():
    """Last step of unregister(). Blender reinstalls by disabling, then
    deleting the add-on folder; Windows refuses to delete a loaded DLL.
    _native_lib goes to None before the free, so a late caller gets a Python
    error instead of a call into unmapped code."""
    global _native_lib
    _native_lib = None
    handles = _loaded_handles[:]
    _loaded_handles.clear()
    if not sys.platform.startswith("win"):
        return
    # Own WinDLL instance: argtypes on the shared ctypes.windll would leak to
    # every other add-on. c_void_p, since a 64-bit HMODULE overflows c_int.
    free_library = ctypes.WinDLL("kernel32", use_last_error=True).FreeLibrary
    free_library.argtypes = [ctypes.c_void_p]
    free_library.restype = ctypes.c_int
    for handle in reversed(handles):
        if not free_library(handle):
            print(f"[LOD Generator] FreeLibrary failed: {ctypes.get_last_error()}")


MESHOPT_PERMISSIVE = FLAG_BITS["permissive"][1]


MESHOPT_VERTEX_PROTECT = FLAG_BITS["protect"][1]


MESHOPT_VERTEX_LOCK = FLAG_BITS["lock"][1]


MESHOPT_VERTEX_PRIORITY = FLAG_BITS["priority"][1]


MESHOPT_REGULARIZE = FLAG_BITS["regularize"][1]


MESHOPT_REGULARIZE_LIGHT = FLAG_BITS["regularize_light"][1]


MESHOPT_REMESH_SHELL = FLAG_BITS["remesh_shell"][1]


MESHOPT_REMESH_SOLVE = FLAG_BITS["remesh_solve"][1]


c_float_p = ctypes.POINTER(ctypes.c_float)


c_uint_p = ctypes.POINTER(ctypes.c_uint)


c_ubyte_p = ctypes.POINTER(ctypes.c_ubyte)


_C_TYPES = {
    "void": None, "int": ctypes.c_int, "unsigned int": ctypes.c_uint,
    "size_t": ctypes.c_size_t, "float": ctypes.c_float,
    "unsigned int*": c_uint_p, "float*": c_float_p,
    "unsigned char*": c_ubyte_p, "void*": ctypes.c_void_p,
}


SIGNATURES = {name: _signature(proto) for name, proto in DECLARATIONS.items()}
