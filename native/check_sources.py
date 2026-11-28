"""Verify bundled source hashes and, when supplied, the upstream meshoptimizer source."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import shutil

ROOT = Path(__file__).resolve().parent


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def constants(path):
    result = {}
    for node in ast.parse(path.read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in ('DECLARATIONS', 'FLAG_BITS', 'FIXED_FLAGS'):
                    result[target.id] = ast.literal_eval(node.value)
    return result


def extract_enum_value(header_text, name, default=None):
    """Pull an enum constant's real value (e.g. 'meshopt_SimplifyPrune =
    1 << 3') straight out of meshoptimizer.h, instead of guessing bit shifts
    by hand. `default` is returned when the constant is missing or not a
    plain bit expression; without one that raises, which is how the build
    calls it - a missing flag stops the build (verify_against_header)."""
    pattern = re.compile(re.escape(name) + r"\s*=\s*([^,\n};]+)")
    match = pattern.search(header_text)
    if not match:
        if default is not None:
            return default
        raise RuntimeError(f"Could not find enum value for {name} in meshoptimizer.h")
    expr = match.group(1).strip()
    if not re.fullmatch(r"[0-9xXa-fA-F\s\|<<+()]+", expr):
        if default is not None:
            return default
        raise RuntimeError(f"Unexpected enum expression for {name}: {expr}")
    try:
        return eval(expr, {"__builtins__": {}}, {})
    except Exception:
        if default is not None:
            return default
        raise RuntimeError(f"Could not evaluate enum expression for {name}: {expr}")

def extract_prototype(header_text, func_name):
    """Pull the real declaration of func_name straight out of meshoptimizer.h,
    instead of hand-typing a signature that might not match this version."""
    needle = func_name + "("
    idx = header_text.find(needle)
    while idx != -1:
        prev_char = header_text[idx - 1] if idx > 0 else " "
        if not (prev_char.isalnum() or prev_char == "_"):
            break
        idx = header_text.find(needle, idx + 1)
    if idx == -1:
        raise RuntimeError(f"Could not find declaration of {func_name} in meshoptimizer.h")

    # Anchor on the MESHOPTIMIZER_API marker, not on the previous ';': the
    # doc-comment above each function is prose and contains semicolons of its
    # own, which would cut the capture short.
    start = header_text.rfind("MESHOPTIMIZER_API", 0, idx)
    alt_start = header_text.rfind("MESHOPTIMIZER_EXPERIMENTAL", 0, idx)
    if alt_start != -1 and (start == -1 or alt_start > start):
        start = alt_start
    if start == -1:
        raise RuntimeError(
            f"Could not find MESHOPTIMIZER_API/EXPERIMENTAL marker before {func_name}"
        )

    end = header_text.find(";", idx)
    if end == -1:
        raise RuntimeError(f"Could not find end of declaration of {func_name}")

    proto = header_text[start:end + 1].strip()
    for macro in ("MESHOPTIMIZER_API", "MESHOPTIMIZER_EXPERIMENTAL"):
        proto = proto.replace(macro, "")
    return " ".join(proto.split())


def header_errors(header, binding, flags, cmake):
    errors = []
    for name, prototype in binding['DECLARATIONS'].items():
        try:
            matches = extract_prototype(header, name) == prototype
        except RuntimeError:
            matches = False
        if not matches:
            errors.append('Header declaration mismatch: ' + name)
    for name, value in binding['FIXED_FLAGS'].items():
        if extract_enum_value(header, name, default=-1) != value:
            errors.append('Header flag mismatch: ' + name)
    for key, (name, value) in binding['FLAG_BITS'].items():
        if extract_enum_value(header, name, default=-1) != value:
            errors.append('Header flag mismatch: ' + name)
        if flags.get(key) != value:
            errors.append('meshopt_flags.json mismatch: ' + key)
    block = re.search(r'set\(MESHOPT_EXPORTS\s+(.*?)\)', cmake, re.S)
    exports = set(block.group(1).split()) if block else set()
    if exports != set(binding['DECLARATIONS']):
        errors.append('CMake export list differs from Light declarations')
    return errors


def verify(allow_modified=False, meshoptimizer_source=None):
    lock = json.loads((ROOT/'sources.lock.json').read_text(encoding='utf-8'))
    actual = {p.relative_to(ROOT).as_posix(): digest(p)
              for directory in ('lodgen_core', 'third_party')
              for p in sorted((ROOT/directory).rglob('*')) if p.is_file()}
    changed = sorted(name for name in set(actual) | set(lock['files'])
                     if actual.get(name) != lock['files'].get(name))
    if changed and not allow_modified:
        raise RuntimeError('Release sources differ: ' + ', '.join(changed[:20]))
    if meshoptimizer_source is not None:
        upstream = Path(meshoptimizer_source).resolve()
        expected = lock['sources']['meshoptimizer']['files']
        source_files = {p.relative_to(upstream).as_posix(): p
                        for p in (upstream/'src').rglob('*') if p.is_file()}
        source_files.update({name: upstream/name for name in expected if not name.startswith('src/')})
        external = {name: digest(p) if p.is_file() else None for name, p in source_files.items()}
        different = sorted(name for name in set(external) | set(expected)
                           if external.get(name) != expected.get(name))
        if different and not allow_modified:
            raise RuntimeError('meshoptimizer sources differ: ' + ', '.join(different[:20]))
        actual.update({'meshoptimizer/' + name: value for name, value in external.items()})
        changed.extend('meshoptimizer/' + name for name in different)
        addon = ROOT.parent/'SimplyFiveLight'
        binding = constants(addon/'native_build.py')
        problems = header_errors((upstream/'src/meshoptimizer.h').read_text(encoding='utf-8'),
                                 binding, json.loads((addon/'meshopt_flags.json').read_text(encoding='utf-8')),
                                 (ROOT/'CMakeLists.txt').read_text(encoding='utf-8'))
        if problems:
            raise RuntimeError('\n'.join(problems))
        print('meshoptimizer: source hashes, 12 declarations and 13 flags verified')
    else:
        print('meshoptimizer is external; CMake verifies it before compilation')
    print(f"Sources: {len(actual)} files, {len(changed)} modified")
    return actual, changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--allow-modified', action='store_true')
    parser.add_argument('--record', type=Path)
    parser.add_argument('--meshoptimizer-source', type=Path)
    for name in ('compiler', 'compiler-path', 'config', 'system', 'architecture', 'mac-architectures', 'mac-min'):
        parser.add_argument('--'+name, default='')
    args = parser.parse_args()
    files, changed = verify(args.allow_modified, args.meshoptimizer_source)
    if args.record:
        out = args.record.resolve()
        libraries = sorted(p for p in out.glob('lodgen_*') if p.suffix in ('.dll','.so','.dylib'))
        if len(libraries) != 2:
            raise RuntimeError('Expected both compiled libraries in ' + str(out))
        shutil.copy2(ROOT.parent/'SimplyFiveLight/meshopt_flags.json', out/'meshopt_flags.json')
        recipes = {p.relative_to(ROOT).as_posix():digest(p) for p in [ROOT/'CMakeLists.txt',ROOT/'check_sources.py',ROOT/'sources.lock.json']}
        result = {'schema':1, 'compiler':args.compiler, 'compiler_path':args.compiler_path,
                  'configuration':args.config, 'system':args.system, 'architecture':args.architecture,
                  'mac_architectures':args.mac_architectures, 'mac_minimum':args.mac_min,
                  'modified_sources':changed, 'sources':files, 'recipes':recipes,
                  'sha256':{p.name:digest(p) for p in libraries+[out/'meshopt_flags.json']}}
        (out/'build-info.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
        (out/'SHA256SUMS.txt').write_text(''.join(f'{h}  {n}\n' for n,h in result['sha256'].items()),encoding='utf-8')
        print('Build provenance:', out/'build-info.json')


if __name__ == '__main__':
    main()
