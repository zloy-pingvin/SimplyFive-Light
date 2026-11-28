"""Create a standalone source archive without compiled libraries or build output."""
import argparse
import json
from pathlib import Path
import zipfile
import check_sources

ROOT=Path(__file__).resolve().parent


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',required=True,type=Path)
    args=parser.parse_args()
    check_sources.verify()
    lock=json.loads((ROOT/'sources.lock.json').read_text(encoding='utf-8'))
    native=[ROOT/name for name in lock['files']]
    native += [p for pattern in ('*.py','*.md','*.json','LICENSE','CMakeLists.txt','tests/*.py','releases/*.json')
               for p in ROOT.glob(pattern) if p.is_file()]
    allowed={'.py','.json','.toml','.txt'}
    addon=[p for p in (ROOT.parent/'SimplyFiveLight').rglob('*') if p.is_file()
           and '__pycache__' not in p.parts and (p.suffix in allowed or p.name=='LICENSE')]
    files=native+addon+[ROOT.parent/'LICENSE',ROOT.parent/'THIRD-PARTY-NOTICES.txt']
    output=args.out.resolve();output.parent.mkdir(parents=True,exist_ok=True)
    if output.is_relative_to(ROOT):raise RuntimeError('Place the archive outside native/')
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
        for p in sorted(files):
            info=zipfile.ZipInfo('SimplyFiveLight-native-sources-1.5.0/'+p.relative_to(ROOT.parent).as_posix(),(2026,11,22,0,0,0))
            info.compress_type=zipfile.ZIP_DEFLATED
            info.external_attr=0o644<<16
            archive.writestr(info,p.read_bytes())
    print(output,len(files),'files',output.stat().st_size,'bytes')


if __name__=='__main__':main()
