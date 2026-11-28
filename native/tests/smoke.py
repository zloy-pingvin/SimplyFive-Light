"""Load both libraries, check every required export and simplify a small grid."""
import argparse
import ctypes as ct
import importlib.util
import math
from pathlib import Path
import re
import sys
import types

ROOT = Path(__file__).resolve().parents[1]


def binding():
    sys.modules.setdefault('bpy', types.ModuleType('bpy'))
    spec = importlib.util.spec_from_file_location('sf_native_binding', ROOT.parent/'SimplyFiveLight/native_build.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check(folder):
    native = binding()
    ext = native.get_dll_ext()
    core = ct.CDLL(str(folder/('lodgen_core'+ext)))
    header = (ROOT/'lodgen_core/lodgen_core.h').read_text(encoding='utf-8')
    exports = re.findall(r'^LODGEN_API\s+[^;]*?\b(lodgen_\w+)\s*\(', header, re.M)
    for name in exports:
        getattr(core, name)
    for name, value in {'lodgen_xatlas_abi':3, 'lodgen_smart_seams_abi':1,
                        'lodgen_bff_abi':1, 'lodgen_tools_abi':2}.items():
        if not re.search(r'LODGEN_API int '+name+r'\(void\);', header):
            raise RuntimeError('ABI signature changed: '+name)
        fn = getattr(core,name)
        fn.argtypes=[]
        fn.restype=ct.c_int
        if fn()!=value:
            raise RuntimeError('ABI value changed: '+name)
    mesh = ct.CDLL(str(folder/('lodgen_meshopt'+ext)))
    native._configure_signatures(mesh)
    for name in native.SIGNATURES:
        getattr(mesh,name)
    n=12
    points=[v for y in range(n) for x in range(n) for v in (float(x),float(y),0.05*math.sin(x)*math.cos(y))]
    tris=[]
    for y in range(n-1):
        for x in range(n-1):
            a=y*n+x
            tris.extend((a,a+1,a+n,a+1,a+n+1,a+n))
    positions=(ct.c_float*len(points))(*points)
    indices=(ct.c_uint*len(tris))(*tris)
    out=(ct.c_uint*len(tris))()
    error=ct.c_float()
    target=(len(tris)//6)*3
    count=mesh.meshopt_simplify(out,indices,len(tris),positions,n*n,12,target,1.0,0,ct.byref(error))
    if not (0<count<len(tris) and count%3==0 and all(i<n*n for i in out[:count]) and math.isfinite(error.value)):
        raise RuntimeError('Simplifier returned an invalid grid')
    if list(indices)!=tris:
        raise RuntimeError('Simplifier changed its input indices')
    print(f'PASS: {len(exports)} core exports, 4 ABI values, {len(native.SIGNATURES)} meshoptimizer exports; grid {len(tris)//3} -> {count//3} triangles')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lib-dir',required=True,type=Path)
    args=parser.parse_args()
    check(args.lib_dir.resolve())
