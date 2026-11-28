"""Check the release architecture, OS floor and native runtime dependencies."""
import argparse
from pathlib import Path
import re
import struct
import subprocess
import sys


def output(*command):
    return subprocess.check_output(command,text=True,encoding='utf-8',errors='replace')


def check(folder):
    root=Path(__file__).resolve().parents[1]
    header=(root/'lodgen_core/lodgen_core.h').read_text(encoding='utf-8')
    core=set(re.findall(r'^LODGEN_API\s+[^;]*?\b(lodgen_\w+)\s*\(',header,re.M))
    sys.path.insert(0,str(root))
    import check_sources
    mesh=set(check_sources.constants(root.parent/'SimplyFiveLight/native_build.py')['DECLARATIONS'])
    for lib,names in [('lodgen_core',core),('lodgen_meshopt',mesh)]:
        if sys.platform=='win32':
            p=folder/(lib+'.dll');data=p.read_bytes()
            offset=struct.unpack_from('<I',data,0x3c)[0]
            assert data[offset:offset+4]==b'PE\0\0' and struct.unpack_from('<H',data,offset+4)[0]==0x8664,'Expected Windows x64'
            symbols=output('dumpbin','/exports',str(p))
            for name in names:assert re.search(r'\b'+name+r'\b',symbols),name
            dependencies=output('dumpbin','/dependents',str(p))
            if lib=='lodgen_core':assert not re.search(r'msvcp|vcruntime',dependencies,re.I),dependencies
        elif sys.platform=='darwin':
            p=folder/(lib+'.dylib')
            assert set(output('lipo','-archs',str(p)).split())=={'arm64','x86_64'}
            for architecture in ('arm64','x86_64'):
                commands=output('otool','-arch',architecture,'-l',str(p))
                version=re.search(r'\bminos\s+([\d.]+)',commands)
                assert version and version[1]=='11.2',(architecture,version)
                symbols=output('nm','-arch',architecture,'-gU',str(p))
                for name in names:assert re.search(r'\b_'+name+r'\s*$',symbols,re.M),name
        elif sys.platform.startswith('linux'):
            p=folder/(lib+'.so');data=p.read_bytes()
            assert data[:6]==b'\x7fELF\x02\x01' and struct.unpack_from('<H',data,18)[0]==62,'Expected Linux x64'
            symbols=output('nm','-D','--defined-only',str(p))
            for name in names:assert re.search(r'\b'+name+r'\s*$',symbols,re.M),name
            versions=re.findall(r'GLIBC_(\d+(?:\.\d+)+)',output('objdump','-T',str(p)))
            newest=max(tuple(map(int,v.split('.'))) for v in versions)
            assert newest<=(2,28),('Use the manylinux_2_28 build for portable releases',newest)
            dependencies=output('objdump','-p',str(p))
            assert not re.search(r'NEEDED.*(?:libstdc\+\+|libgcc_s)',dependencies),dependencies
        else:raise RuntimeError('Unsupported platform '+sys.platform)
        print('PASS platform:',lib)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lib-dir',required=True,type=Path)
    check(parser.parse_args().lib_dir.resolve())
