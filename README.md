# SimplyFive Light 1.5.0

SimplyFive Light helps you make LODs for your model right in Blender. Choose how much detail to keep at each level, pick a simplification mode and click **Generate LODs**. Create up to five levels in one pass, then compare them in the viewport. The add-on is free.

[Download Light](https://github.com/zloy-pingvin/SimplyFive-Light/releases/latest) · [Website](https://zloy-pingvin.github.io/SimplyFive-Light/) · [Manual](https://zloy-pingvin.github.io/SimplyFive-Light/docs.html) · [Русский](README.ru.md)

![Original elephant mesh and five progressively simplified LODs, shown side by side in wireframe](media/01-lod-levels.png)

## What it does

| Feature | What you get |
| --- | --- |
| Up to five LODs | Set each target as a percentage, an absolute triangle count, or a viewing distance in metres. |
| Five quality modes | Choose from Careful through Very Aggressive, independently for each level. |
| Normals per level | Preserve source normals, or use Recalculate + Smooth / Recalculate + Sharp Loops. Adjust angle and smoothing; Sharp Loops also offers Flatten Panels. |
| Distance preview | Inspect a level at its target distance and enable Switch by Viewport Distance to preview automatic switching in Blender. |
| Simplify Parts Together | Simplify a whole hierarchy or the active object with its children using the active object's settings, then keep the parts as separate LOD objects. |
| Remove Materials | Choose the first level that drops a material's faces. Rules are shared by objects using that material. |
| Fill Holes | Close small existing openings before simplification; a separate preference fills holes opened by simplification. |
| UVs, normals, and materials | Simplification takes surface attributes into account, with support for multiple UV maps and materials. |
| UV repair | Very Aggressive repairs UV corners that land on different islands during simplification. |
| Importance maps | Use vertex colors or a vertex group to keep more detail where it matters. |
| Viewport comparison | Switch between levels with LOD Preview, or place them side by side with Line Up LODs. |
| Result reports | See the actual triangle count and hints when a mesh cannot reach its target. |
| Collections and export | Group each LOD level in its own collection and choose a name suffix that suits your project. |

Light also carries vertex colors onto the result, preserves parent relationships between generated levels, and can reorder mesh data for GPU efficiency. The interface is available in **English, Russian, German, Spanish, Japanese and Simplified Chinese**. Interface text and detailed tooltips follow Blender’s language and translation settings.

![SimplyFive and Decimate comparison showing normals on boot soles and UVs on a textured boot](media/showcase.png)

*A simplification example from the website. Results depend on the mesh and settings.*

## What SimplyFive Pro adds

**Remesh, UV and baking.** Rebuild a model on a voxel grid or bring your own mesh. Unwrap with Smart Seams, xatlas or Parts, paint seams by hand, and bake textures or vertex colours. [Remesh workflow](https://zloy-pingvin.github.io/SimplyFive-Light/docs.html?edition=pro#remesh).

**Vegetation tools.** Crown Cage gives the foliage more consistent shading. Auto Dilate and Cut Thin Branches help simplify the canopy, and Bake Impostor and Shadow Proxy prepare distant trees and their shadows. [Vegetation workflow](https://zloy-pingvin.github.io/SimplyFive-Light/docs.html?edition=pro#vegetation).

**Batch processing and Python API.** Queue several models or run generation from your own script. Optional automatic corrections follow diagnostic hints, and example scripts are included. [Python API guide](https://zloy-pingvin.github.io/SimplyFive-Light/docs.html?edition=pro#python-api).

Pro also adds per-level fine-tuning, saved presets, rig and shape key transfer. [Compare Light and Pro](https://zloy-pingvin.github.io/SimplyFive-Light/#compare) · [Get Pro](https://zloy-pingvin.github.io/SimplyFive-Light/#pricing).

## Install

Requires **Blender 4.2 or newer**, on Windows x64, Linux x64 or macOS (Intel / Apple Silicon). The native libraries are bundled; no separate build is needed.

1. Download the **SimplyFive Light add-on ZIP** from [Releases](https://github.com/zloy-pingvin/SimplyFive-Light/releases/latest). GitHub's source-code ZIP and the separate `native-sources` archive are not Blender installers.
2. In Blender, open **Edit → Preferences → Add-ons**.
3. Open the menu at the top right, choose **Install from Disk…**, and select the ZIP.
4. Enable **SimplyFive Light**.

To update, install the new add-on ZIP. On Windows, disabling the current add-on unloads its libraries. On Linux/macOS, restart Blender after updating native libraries. When upgrading from 1.4.1 or older, remove the old add-on and restart before installing.

## Prefer to build the library yourself?

Ready-to-use libraries are included. If you prefer to build them yourself,
[native/](native/README.md) contains the source for **lodgen_core**, the library
that speeds up geometry processing in SimplyFive, and build instructions for
Windows, Linux and macOS.

[meshoptimizer](https://github.com/zeux/meshoptimizer) is a separate project.
Its sources are not duplicated here: CMake downloads the required version from
the official repository when you build. You can also supply a copy you have
already downloaded.

## Make your first LODs

1. Select a mesh in the viewport.
2. Press **N** to open the sidebar, then choose the **LODS** tab.
3. Set **Number of LODs**. Start with three levels.
4. Give each level a target using **%**, **Tris** or **m**, then choose **Mode** and **Normals** independently. Try gentler modes for nearby LODs and more aggressive ones for distant LODs.
5. Click **Generate LODs**.

The source becomes `name_lod_0`; the simplified objects are named `name_lod_1`, `name_lod_2`, and so on. Enable **Don't Touch Original** to generate from a copy instead: the original keeps its name and is hidden. The `_lod_` suffix is configurable in Preferences.

Use **LOD Preview (distance)** to inspect individual levels, or **Line Up LODs** to compare them side by side. Check the result under each level before exporting.

## Before you simplify

- A triangle target is a goal. Seams, protected details, and the selected mode can keep the result above it; the result report explains what happened.
- Distance targets derive a one-pixel geometric tolerance from **Screen Height** and **Camera FOV** in Preferences. This does not guarantee identical shading or textures. **Max Triangles** is an optional cap (0 = off); a lower cap can exceed that tolerance. Engine switching rules are configured separately.
- Together uses one set of settings for a connected assembly, not independent batch tasks. It cannot use Very Aggressive Alternative / Finish with Decimate.
- Material removal and hole filling work on generated geometry. Check intentional openings; Fill Holes is not a guarantee of a watertight result.
- Light generates geometry from the current pose and shape-key mix. It does not transfer the rig or shape keys to the LODs.
- Source checks can flag UV and duplicate-surface problems before generation.

For settings and troubleshooting, see the [manual](https://zloy-pingvin.github.io/SimplyFive-Light/docs.html) and [changelog](https://zloy-pingvin.github.io/SimplyFive-Light/changelog.html).

## Author and license

By **zloy_pingvin**.

SimplyFive Light is licensed under [GPL-3.0-or-later](LICENSE). The add-on uses [meshoptimizer](https://github.com/zeux/meshoptimizer) by Arseny Kapoulkine, xatlas and Eigen; see [third-party notices](THIRD-PARTY-NOTICES.txt) and [native licenses](native/LICENSES.md).
