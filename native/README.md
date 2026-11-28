# Build the SimplyFive Light native libraries

[Русский](README.ru.md) · [Licenses](LICENSES.md) · [Release provenance](releases/1.5.0.json)

This directory contains the source for **lodgen_core**, SimplyFive's geometry
processing library, together with its xatlas and Eigen dependencies.

**meshoptimizer** is maintained in [its own repository](https://github.com/zeux/meshoptimizer).
Its sources are not stored here. CMake downloads the pinned version into the
build directory, verifies its SHA-256, and builds it alongside lodgen_core.
No Pro repository, GitHub credentials or Python package installation is needed.

You need a C++ compiler, **CMake 3.20+** and **Python 3.9+** installed first.
Blender 4.2+ is needed only for the optional integration test. Run commands from
the repository root. A source archive can also be used: extract it and enter
the directory containing `native/` and `SimplyFiveLight/`.

## What is included

| Library | Source | Purpose |
| --- | --- | --- |
| `lodgen_meshopt` | meshoptimizer 1.3, downloaded from the pinned upstream commit | Mesh simplification, attribute processing, normals and GPU ordering |
| `lodgen_core` | `lodgen_core/`, pinned xatlas, Eigen 3.4.0 headers | Native geometry helpers used by Light and Pro |

The full shared core is included, including functions Light does not call.
Add-on workflow, UI and feature availability remain in the Light Python package.
No Pro Python modules are included. See `sources.lock.json` for original URLs,
commits, archive hashes and individual source-file hashes. Upstream files are
unmodified; only the source/header directories and their license/readme files
needed for this build are vendored.

## Build without downloading meshoptimizer

The first configure needs network access to download meshoptimizer. Later builds
reuse it from `build/native/_deps/`. To work offline, download and extract the
archive listed in `sources.lock.json` beforehand, then add this option to the
configure command for your platform:

```text
-DSF_MESHOPT_SOURCE_DIR="/path/to/meshoptimizer"
```

Point to the directory containing `src/meshoptimizer.h`. CMake verifies the
pinned source-file hashes and Light's declarations before compiling. Standalone
`python native/check_sources.py` checks the bundled sources; pass
`--meshoptimizer-source /path/to/meshoptimizer` to check the external copy too.

## Windows x64

If you clone the sources on Windows, preserve the original line endings so the SHA-256 checks match:

```text
git clone --config core.autocrlf=false https://github.com/zloy-pingvin/SimplyFive-Light.git
cd SimplyFive-Light
```

Install Visual Studio Build Tools or Visual Studio with **Desktop development
with C++**, a Windows SDK and CMake. Open an **x64 Native Tools Command Prompt**
or **Developer PowerShell** where `cmake`, `ctest` and `python` are available.

```text
python native/check_sources.py
cmake -S native -B build/native -A x64
cmake --build build/native --config Release --parallel 2
ctest --test-dir build/native -C Release --output-on-failure
python native/tests/verify_platform.py --lib-dir build/native/lib/Release
```

The last command uses `dumpbin`, supplied by the Visual Studio developer shell.
Core uses the static C++ runtime (`/MT`); meshoptimizer retains the shipped
recipe's dynamic runtime (`/MD`). Both compile with `NDEBUG`.

## Linux x64

With GCC, CMake and Python installed:

```sh
python3 native/check_sources.py
cmake -S native -B build/native -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --parallel 2
ctest --test-dir build/native --output-on-failure
```

A host build can require that host's glibc version. For a portable release use
the `manylinux_2_28_x86_64` environment. With Docker
installed, from the repository root:

```sh
docker run --rm -v "$PWD:/work" -w /work \
  quay.io/pypa/manylinux_2_28_x86_64 bash -lc '
    export PATH=/opt/python/cp311-cp311/bin:$PATH
    python -m pip install "cmake>=4.1,<5"
    cmake -S native -B build/native-linux -DCMAKE_BUILD_TYPE=Release &&
    cmake --build build/native-linux --parallel 2 &&
    ctest --test-dir build/native-linux --output-on-failure &&
    python native/tests/verify_platform.py --lib-dir build/native-linux/lib/Release
  '
```

Downloading Docker, build tools and the initial meshoptimizer archive needs
network access. An existing source copy can be used offline as described above. The platform check rejects GLIBC requirements above 2.28 and
external libstdc++/libgcc_s dependencies.

## macOS: Apple Silicon and Intel

Install Xcode Command Line Tools, CMake and Python. The default build produces
one universal library for `arm64` and `x86_64`, targeting macOS 11.2:

```sh
python3 native/check_sources.py
cmake -S native -B build/native -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --parallel 2
ctest --test-dir build/native --output-on-failure
python3 native/tests/verify_platform.py --lib-dir build/native/lib/Release
```

The platform check inspects exports and the minimum OS version in both slices.
CTest executes the current machine's slice only.

## Output and checks

`build/native/lib/Release/` contains the two `.dll`, `.so` or `.dylib` files,
`meshopt_flags.json`, `build-info.json` and `SHA256SUMS.txt`. The build does not
install them into Blender or overwrite the bundled files. Use a separate build
directory for each platform/toolchain.

Source hashes and all 12 meshoptimizer declarations / 13 flag values are checked
before compilation. CTest checks all 37 core exports, four ABI versions, the 12
meshoptimizer exports, and actual simplification of a generated grid.

For an isolated Blender test using **only the rebuilt libraries**:

```text
python native/tests/run_blender.py --blender "/path/to/blender" --lib-dir build/native/lib/Release --out build/native/blender-check
```

On Windows pass the full path to `blender.exe`; on macOS use
`/Applications/Blender.app/Contents/MacOS/Blender`. The test creates a temporary
add-on copy and procedural meshes. It checks native reference probes, quality
modes, UVs, an importance vertex group, normal modes, Together and reload, without
saving user scenes or Preferences. Logs and JSON reports remain in `--out`.

Optional: add `--compare-bundled` to also execute the supplied libraries and
compare the mesh, normals, UV and weight results. This option intentionally runs
the precompiled libraries and requires them in `SimplyFiveLight/`; they are not
included in the source-only archive.

The compiler, configuration, recipe and source hashes are recorded in
`build-info.json`. A different compiler/toolchain may produce different binary
hashes. Rebuilding is supported; byte-for-byte reproduction of the published
binaries is not promised. The hashes in `releases/1.5.0.json` identify the
original shipped binaries, not every valid local rebuild.

## Use your build

1. Close Blender completely.
2. Locate the installed add-on directory containing its `__init__.py` and make
   a backup of the two libraries and `meshopt_flags.json`.
3. Copy the two libraries for your OS and `meshopt_flags.json` from the build
   output into that directory. Keep their original `lodgen_*` filenames.
4. Start Blender and enable Light. Keep the build report with your backup.

## Source changes and maintenance

For an intentional local source modification configure with
`-DSF_VERIFY_SOURCES=OFF`. Header/binding checks still run; changed source files
are listed in `build-info.json`. Do not update the release lock just to silence
a mismatch. Preserve the precision flags, ABI checks and `NDEBUG`.

To make the separate source archive:

```text
python native/package_sources.py --out SimplyFiveLight-native-sources-1.5.0.zip
```

It contains the core sources and dependencies, build scripts, licenses and
the Light Python sources needed by the checks. It contains neither compiled
libraries nor meshoptimizer sources; those come from upstream during configuration. The normal install ZIP remains separate.
