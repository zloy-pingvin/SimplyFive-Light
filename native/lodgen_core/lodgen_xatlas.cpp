// SimplyFive Pro: a flat C entry point over xatlas (https://github.com/jpcy/xatlas,
// MIT) for ctypes. Plain arrays in and out - no xatlas struct crosses the
// boundary, so the Python side declares nothing it could get wrong.
//
// Declared in lodgen_core.h; built with xatlas.cpp and the other files of
// native/lodgen_core/ into lodgen_core.{dll,so,dylib}, with
// XA_MULTITHREADED=0 and NDEBUG (see .github/workflows/build-core.yml).
// Single-threaded: the xatlas-python wheels run its thread pool, and on
// Blender 4.5 / 5.0 their std::condition_variable crashed in the older
// MSVCP140 those Blenders load.

#include <stdint.h>
#include <cmath>
#include <vector>
#include "xatlas.h"

#include "lodgen_core.h"

// Bumped whenever lodgen_xatlas_unwrap's arguments change; native code and
// core_native.py must agree on it.
LODGEN_API int lodgen_xatlas_abi(void)
{
	return 3;
}

// One page: past `resolution` the charts spill over several pages, so they
// are packed again at the texel density xatlas settled on. Square UVs from
// the longer side, so a page that came out oblong keeps the charts' aspect.
static bool pack_one_page(xatlas::Atlas *atlas, xatlas::PackOptions pack, float *scale)
{
	if (atlas->atlasCount > 1) {
		pack.texelsPerUnit = atlas->texelsPerUnit;
		pack.resolution = 0;
		xatlas::PackCharts(atlas, pack);
	}
	if (atlas->meshCount != 1 || atlas->width == 0 || atlas->height == 0)
		return false;
	*scale = (float)(atlas->width > atlas->height ? atlas->width : atlas->height);
	return true;
}

// positions / normals: vertex_count x 3 floats (normals may be null).
// indices: index_count uint32, triangles.
// face_region: index_count / 3 uint32 or null - faces of different regions
// never share a chart (xatlas's planar charts ignore normal seams: 17 hard
// edges of the searchlight remesh came out inside a chart without it).
// out_uv: index_count x 2 floats, one UV per input corner, 0..1.
// out_chart: index_count / 3 int32, the chart of each face (-1: none).
// Returns the number of charts, or a negative error:
//   -1 add-mesh failed, -2 output does not match the input, -3 no atlas.
static int unwrap_now(const float *, const float *, uint32_t, const uint32_t *, uint32_t, const uint32_t *,
					  float, float, uint32_t, uint32_t, uint32_t, int, float *, int32_t *);
static int pack_now(const float *, uint32_t, const uint32_t *, uint32_t, uint32_t, int, int, float *);
static int pack_checked(const float *, uint32_t, const uint32_t *, uint32_t, uint32_t, int, int, float *);

LODGEN_API int lodgen_xatlas_unwrap(
	const float *positions, const float *normals, uint32_t vertex_count,
	const uint32_t *indices, uint32_t index_count, const uint32_t *face_region,
	float normal_seam_weight, float max_cost, uint32_t max_iterations,
	uint32_t resolution, uint32_t padding, int rotate_to_axis,
	float *out_uv, int32_t *out_chart)
{
	// a non-finite position sized a page from it: refused, not packed for minutes
	if (!positions || !indices || !out_uv || !out_chart)
		return -1;
	for (uint64_t i = 0; i < 3 * (uint64_t)vertex_count; i++)
		if (!std::isfinite(positions[i]))
			return -1;
	try {
		return unwrap_now(positions, normals, vertex_count, indices, index_count, face_region,
						  normal_seam_weight, max_cost, max_iterations, resolution, padding,
						  rotate_to_axis, out_uv, out_chart);
	} catch (...) {
		return -1;
	}
}

static int unwrap_now(
	const float *positions, const float *normals, uint32_t vertex_count,
	const uint32_t *indices, uint32_t index_count, const uint32_t *face_region,
	float normal_seam_weight, float max_cost, uint32_t max_iterations,
	uint32_t resolution, uint32_t padding, int rotate_to_axis,
	float *out_uv, int32_t *out_chart)
{
	xatlas::Atlas *atlas = xatlas::Create();
	xatlas::MeshDecl decl;
	decl.vertexPositionData = positions;
	decl.vertexPositionStride = sizeof(float) * 3;
	if (normals) {
		decl.vertexNormalData = normals;
		decl.vertexNormalStride = sizeof(float) * 3;
	}
	decl.vertexCount = vertex_count;
	decl.indexData = indices;
	decl.indexCount = index_count;
	decl.indexFormat = xatlas::IndexFormat::UInt32;
	decl.faceMaterialData = face_region;
	if (xatlas::AddMesh(atlas, decl) != xatlas::AddMeshError::Success) {
		xatlas::Destroy(atlas);
		return -1;
	}
	xatlas::ChartOptions chart;
	chart.normalSeamWeight = normal_seam_weight;
	chart.maxCost = max_cost;
	chart.maxIterations = max_iterations;
	chart.fixWinding = true;
	xatlas::PackOptions pack;
	pack.resolution = resolution;
	pack.padding = padding;
	pack.bilinear = true;
	pack.rotateCharts = true;
	pack.rotateChartsToAxis = rotate_to_axis != 0;
	xatlas::Generate(atlas, chart, pack);
	float w;
	if (!pack_one_page(atlas, pack, &w)) {
		xatlas::Destroy(atlas);
		return -3;
	}
	const xatlas::Mesh &mesh = atlas->meshes[0];
	if (mesh.indexCount != index_count) {
		xatlas::Destroy(atlas);
		return -2;
	}
	for (uint32_t i = 0; i < index_count; i++) {
		const xatlas::Vertex &v = mesh.vertexArray[mesh.indexArray[i]];
		out_uv[2 * i] = v.uv[0] / w;
		out_uv[2 * i + 1] = v.uv[1] / w;
		if (i % 3 == 0)
			out_chart[i / 3] = v.atlasIndex < 0 ? -1 : v.chartIndex;
	}
	const int charts = (int)atlas->chartCount;
	xatlas::Destroy(atlas);
	return charts;
}

// Packs UV charts laid out already: uv is corner_count x 2 floats, one UV
// per corner (triangles), face_chart corner_count / 3 uint32 - charts are
// faces of one id joined by equal UVs, ids keep two charts that touch in UV
// apart. Their relative sizes are kept (a UV mesh's texel density is its
// UV area). out_uv: corner_count x 2 floats, 0..1; -1 on a face xatlas
// ignored (zero UV area).
// Returns the number of charts, or -1 add-mesh failed, -3 no atlas.
LODGEN_API int lodgen_xatlas_pack(
	const float *uv, uint32_t corner_count, const uint32_t *face_chart,
	uint32_t resolution, uint32_t padding, int rotate_to_axis, float *out_uv)
{
	return pack_checked(uv, corner_count, face_chart, resolution, padding, rotate_to_axis, 1, out_uv);
}

// lodgen_xatlas_pack with no chart turned by xatlas: the caller squeezes the
// charts into the square for W:H maps (a 1:2 map is the square with v
// halved), and a quarter turn of a squeezed chart stretches it 2x / 4x.
LODGEN_API int lodgen_xatlas_pack_upright(
	const float *uv, uint32_t corner_count, const uint32_t *face_chart,
	uint32_t resolution, uint32_t padding, float *out_uv)
{
	return pack_checked(uv, corner_count, face_chart, resolution, padding, 0, 0, out_uv);
}

static int pack_checked(
	const float *uv, uint32_t corner_count, const uint32_t *face_chart,
	uint32_t resolution, uint32_t padding, int rotate_to_axis, int rotate_charts, float *out_uv)
{
	// an infinite UV hung the pack over 60 s: refused here for every caller
	if (!uv || !face_chart || !out_uv)
		return -1;
	for (uint64_t i = 0; i < 2 * (uint64_t)corner_count; i++)
		if (!std::isfinite(uv[i]))
			return -1;
	try {
		return pack_now(uv, corner_count, face_chart, resolution, padding, rotate_to_axis,
		                rotate_charts, out_uv);
	} catch (...) {
		return -1;
	}
}

static int pack_now(
	const float *uv, uint32_t corner_count, const uint32_t *face_chart,
	uint32_t resolution, uint32_t padding, int rotate_to_axis, int rotate_charts, float *out_uv)
{
	// Indices spelled out: AddUvMesh sizes its index and material arrays by
	// indexCount, and with none given wrote through a null pointer.
	std::vector<uint32_t> index(corner_count);
	for (uint32_t i = 0; i < corner_count; i++)
		index[i] = i;
	xatlas::Atlas *atlas = xatlas::Create();
	xatlas::UvMeshDecl decl;
	decl.vertexUvData = uv;
	decl.vertexStride = sizeof(float) * 2;
	decl.vertexCount = corner_count;
	decl.indexData = index.data();
	decl.indexCount = corner_count;
	decl.indexFormat = xatlas::IndexFormat::UInt32;
	decl.faceMaterialData = face_chart;
	if (xatlas::AddUvMesh(atlas, decl) != xatlas::AddMeshError::Success) {
		xatlas::Destroy(atlas);
		return -1;
	}
	xatlas::PackOptions pack;
	pack.resolution = resolution;
	pack.padding = padding;
	pack.bilinear = true;
	pack.rotateCharts = rotate_charts != 0;
	pack.rotateChartsToAxis = rotate_to_axis != 0;
	xatlas::ComputeCharts(atlas);
	xatlas::PackCharts(atlas, pack);
	float w;
	if (!pack_one_page(atlas, pack, &w) || atlas->meshes[0].vertexCount != corner_count) {
		xatlas::Destroy(atlas);
		return -3;
	}
	const xatlas::Mesh &mesh = atlas->meshes[0];
	for (uint32_t i = 0; i < corner_count; i++) {
		const xatlas::Vertex &v = mesh.vertexArray[i];
		// a face xatlas ignored (zero UV area) is left out of every chart
		out_uv[2 * i] = v.atlasIndex < 0 ? -1.0f : v.uv[0] / w;
		out_uv[2 * i + 1] = v.atlasIndex < 0 ? -1.0f : v.uv[1] / w;
	}
	const int charts = (int)atlas->chartCount;
	xatlas::Destroy(atlas);
	return charts;
}

// Every chart at the common scale, none shrunk by xatlas to fit the page and
// all on one page. xatlas snaps a chart up to whole texels, never down: only
// a shrunk chart falls under texelsPerUnit^2.
static bool fits_one_page(const xatlas::Atlas *atlas, const float *uv, uint32_t corner_count,
						  const uint32_t *face_chart)
{
	if (atlas->atlasCount != 1 || atlas->meshCount != 1 || atlas->meshes[0].vertexCount != corner_count)
		return false;
	const xatlas::Mesh &mesh = atlas->meshes[0];
	uint32_t top = 0;
	for (uint32_t f = 0; f < corner_count / 3; f++)
		if (face_chart[f] > top)
			top = face_chart[f];
	std::vector<double> in(top + 1, 0.0), out(top + 1, 0.0);
	for (uint32_t f = 0; f < corner_count / 3; f++) {
		const float *a = uv + 6 * f;
		const xatlas::Vertex &v0 = mesh.vertexArray[3 * f], &v1 = mesh.vertexArray[3 * f + 1],
							 &v2 = mesh.vertexArray[3 * f + 2];
		if (v0.atlasIndex < 0 || v1.atlasIndex < 0 || v2.atlasIndex < 0)
			continue;
		in[face_chart[f]] += std::fabs((double)(a[2] - a[0]) * (a[5] - a[1]) - (double)(a[3] - a[1]) * (a[4] - a[0]));
		out[face_chart[f]] += std::fabs((double)(v1.uv[0] - v0.uv[0]) * (v2.uv[1] - v0.uv[1]) -
										  (double)(v1.uv[1] - v0.uv[1]) * (v2.uv[0] - v0.uv[0]));
	}
	const double want = (double)atlas->texelsPerUnit * atlas->texelsPerUnit;
	bool any = false;
	for (uint32_t c = 0; c <= top; c++) {
		if (in[c] <= 0.0 || out[c] <= 0.0)
			continue;
		any = true;
		if (out[c] < 0.98 * want * in[c])
			return false;
	}
	return any;
}

static int pack_fit_now(const float *, uint32_t, const uint32_t *, uint32_t, uint32_t, int, int, float *);

// lodgen_xatlas_pack on one page of exactly resolution^2: the charts at the
// largest common scale that still fits it, found by bisection on
// texelsPerUnit (`steps` halvings after the bracket). Free growth
// (lodgen_xatlas_pack) leaves the page ragged at its far edge and never
// revisits holes; a full page sends the later charts into them (searchlight
// 1:2 47% -> 58% of the map, a scan's many small charts 53% -> 51%: the
// caller keeps the denser of the two). rotate_charts 0 for charts squeezed
// for W:H maps. Returns the number of charts, or -1 / -3 as the pack.
LODGEN_API int lodgen_xatlas_pack_fit(
	const float *uv, uint32_t corner_count, const uint32_t *face_chart,
	uint32_t resolution, uint32_t padding, int rotate_charts, int steps, float *out_uv)
{
	if (!uv || !face_chart || !out_uv || resolution == 0)
		return -1;
	for (uint64_t i = 0; i < 2 * (uint64_t)corner_count; i++)
		if (!std::isfinite(uv[i]))
			return -1;
	try {
		return pack_fit_now(uv, corner_count, face_chart, resolution, padding, rotate_charts, steps, out_uv);
	} catch (...) {
		return -1;
	}
}

static int pack_fit_now(
	const float *uv, uint32_t corner_count, const uint32_t *face_chart,
	uint32_t resolution, uint32_t padding, int rotate_charts, int steps, float *out_uv)
{
	std::vector<uint32_t> index(corner_count);
	for (uint32_t i = 0; i < corner_count; i++)
		index[i] = i;
	xatlas::Atlas *atlas = xatlas::Create();
	xatlas::UvMeshDecl decl;
	decl.vertexUvData = uv;
	decl.vertexStride = sizeof(float) * 2;
	decl.vertexCount = corner_count;
	decl.indexData = index.data();
	decl.indexCount = corner_count;
	decl.indexFormat = xatlas::IndexFormat::UInt32;
	decl.faceMaterialData = face_chart;
	if (xatlas::AddUvMesh(atlas, decl) != xatlas::AddMeshError::Success) {
		xatlas::Destroy(atlas);
		return -1;
	}
	xatlas::PackOptions pack;
	pack.resolution = resolution;
	pack.padding = padding;
	pack.bilinear = true;
	pack.rotateCharts = rotate_charts != 0;
	pack.rotateChartsToAxis = false;
	xatlas::ComputeCharts(atlas);
	xatlas::PackCharts(atlas, pack);     // xatlas's own estimate of the scale
	const float base = atlas->texelsPerUnit;
	float lo = 0.0f, hi = 0.0f, f = 1.0f;
	// bracket: larger while it fits, smaller while it does not
	for (int i = 0; i < 16 && base > 0.0f; i++) {
		pack.texelsPerUnit = base * f;
		xatlas::PackCharts(atlas, pack);
		if (fits_one_page(atlas, uv, corner_count, face_chart)) {
			lo = f;
			if (hi > 0.0f)
				break;
			f *= 1.25f;
		} else {
			hi = f;
			if (lo > 0.0f)
				break;
			f *= 0.8f;
		}
	}
	if (lo <= 0.0f) {
		xatlas::Destroy(atlas);
		return -3;
	}
	for (int i = 0; i < steps && hi > 0.0f; i++) {
		const float mid = 0.5f * (lo + hi);
		pack.texelsPerUnit = base * mid;
		xatlas::PackCharts(atlas, pack);
		if (fits_one_page(atlas, uv, corner_count, face_chart))
			lo = mid;
		else
			hi = mid;
	}
	pack.texelsPerUnit = base * lo;
	xatlas::PackCharts(atlas, pack);
	if (!fits_one_page(atlas, uv, corner_count, face_chart) || atlas->width == 0 || atlas->height == 0) {
		xatlas::Destroy(atlas);
		return -3;
	}
	const float w = (float)(atlas->width > atlas->height ? atlas->width : atlas->height);
	const xatlas::Mesh &mesh = atlas->meshes[0];
	for (uint32_t i = 0; i < corner_count; i++) {
		const xatlas::Vertex &v = mesh.vertexArray[i];
		out_uv[2 * i] = v.atlasIndex < 0 ? -1.0f : v.uv[0] / w;
		out_uv[2 * i + 1] = v.atlasIndex < 0 ? -1.0f : v.uv[1] / w;
	}
	const int charts = (int)atlas->chartCount;
	xatlas::Destroy(atlas);
	return charts;
}
