"""Test rebuilt libraries in isolated Blender; optionally compare with shipped ones."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--blender',required=True,type=Path)
    parser.add_argument('--lib-dir',required=True,type=Path)
    parser.add_argument('--out',required=True,type=Path)
    parser.add_argument('--compare-bundled',action='store_true',help='Also execute the shipped libraries and compare results')
    args=parser.parse_args()
    output=args.out.resolve()
    output.mkdir(parents=True,exist_ok=True)
    results={}
    with tempfile.TemporaryDirectory(prefix='sf-native-',dir=output) as temporary:
        temp=Path(temporary)
        for side in (('bundled','rebuilt') if args.compare_bundled else ('rebuilt',)):
            folder=temp/side
            package=folder/'SimplyFiveLight'
            shutil.copytree(ROOT.parent/'SimplyFiveLight',package,ignore=shutil.ignore_patterns('__pycache__'))
            if side=='rebuilt':
                libraries=list(args.lib_dir.resolve().glob('lodgen_*'))
                libraries=[p for p in libraries if p.suffix in ('.dll','.so','.dylib')]
                if len(libraries)!=2:raise RuntimeError('Expected two rebuilt libraries')
                for p in libraries:shutil.copy2(p,package/p.name)
                shutil.copy2(args.lib_dir/'meshopt_flags.json',package/'meshopt_flags.json')
            env=dict(os.environ)
            for suffix in ('CONFIG','SCRIPTS','DATAFILES','EXTENSIONS'):
                path=folder/suffix.lower();path.mkdir()
                env['BLENDER_USER_'+suffix]=str(path)
            report=output/(side+'.json')
            report.unlink(missing_ok=True)
            cmd=[str(args.blender.resolve()),'--background','--factory-startup','--disable-autoexec',
                 '--threads','2','--python-exit-code','1','--python',str(ROOT/'tests/blender_case.py'),
                 '--',str(folder),str(report)]
            with (output/(side+'.log')).open('w',encoding='utf-8') as log:
                subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,env=env,check=True,timeout=600)
            results[side]=json.loads(report.read_text(encoding='utf-8'))
            if not results[side].get('ok'):raise RuntimeError(side+' tests failed')
    equal=results['bundled']['cases']==results['rebuilt']['cases'] if args.compare_bundled else None
    (output/'comparison.json').write_text(json.dumps({'equal':equal,'cases':len(results['rebuilt']['cases']),'compared_bundled':args.compare_bundled},indent=2),encoding='utf-8')
    if equal is False:raise RuntimeError('Results differ from bundled libraries; inspect the reports')
    print('PASS: four native probes, seven Light cases, masks/UVs/normals/Together, reload'+('; bundled results match' if args.compare_bundled else ''))


if __name__=='__main__':main()
