// SimplyFive Pro: the add-on's heavy Python loops in C++. Each is a port of
// its Python, which stays as the fallback and the reference: the same
// orders, tie-breaks and sums, the same numbers bit for bit (no FMA:
// -ffp-contract=off, /fp:precise). The ones copying Blender's or numpy's
// float steps are checked once a session by SimplyFive/native_probe.py.
//
// visibility     smart_seams.vertex_visibility: mathutils' ray_cast steps
//                (watertight test, floats) on our own BVH
// overlaps       uv_cuts._overlap_pairs, every chart in one call
// face_regions   smart_seams._face_regions' union-find
// union_pairs    mesh_ops.relax_normals_on_marks' corner groups
// band_angles    uv_cuts._band_angles (merge_charts)
// sweep          uv_cuts' strip / flap sweeps, bff._farthest
// turning        uv_cuts.shortest_turning (Straighten Hard Edges)
// close_pairs    mesh_ops._distance_pairs
// weld           mesh_ops.weld_position_buffers' grouping (Merge by Distance)
// tree_*         bake.py's casts: BVHTree.ray_cast / find_nearest
// open_edges     mesh_ops._open_edges (Fill Holes)
// relax_normals  mesh_ops._relax_py
// stable_order   np.argsort(kind='stable') by counting (_mesh_links)
// bridge_*       sharp_loops / smart_seams bridge search, one context a pass
// mu_turn        the bridge search's turn alone (native_probe)
// raster         shadow_proxy._raster: triangles into a pixel grid, alpha-tested
// owner_pairs    shadow_proxy._pairs: the (card / branch, pixel) pairs, once each
// greedy_cover   shadow_proxy._greedy: the lazy greedy cover, its ties
//
// Declared in lodgen_core.h; built into lodgen_core with the other files.

#include <stdint.h>
#include <algorithm>
#include <functional>
#include <memory>
#include <queue>
#include <tuple>
#include <unordered_map>
#include <cmath>
#include <utility>
#include <vector>

#include "lodgen_core.h"

// Blender's corner angles use scalar asinf. NumPy's float32 SIMD arcsin
// differs by an ulp on Linux; double asin rounded to float differs too.
// Batch the scalar libm operation in C++, without Python calls per corner.
// Optional additive export: all existing tools ABI 2 calls are unchanged.
LODGEN_API int lodgen_tools_asin_f32(int32_t count, const float *values, float *out)
{
	if (count < 0 || !values || !out)
		return -1;
	for (int32_t i = 0; i < count; i++)
		if (!std::isfinite(values[i]) || values[i] < -1.0f || values[i] > 1.0f)
			return -1;
	for (int32_t i = 0; i < count; i++)
		out[i] = std::asin(values[i]);
	return 0;
}

namespace {

// Every index in a[0 .. n) within [lo, hi): what an entry checks before it
// reads through them (bad input refused, never read out of bounds).
static bool in_range(const int32_t *a, int64_t n, int64_t lo, int64_t hi)
{
	for (int64_t i = 0; i < n; i++)
		if (a[i] < lo || a[i] >= hi)
			return false;
	return true;
}

// CSR offsets: start[0] == 0, never decreasing
static bool offsets_ok(const int32_t *start, int64_t n)
{
	if (start[0] != 0)
		return false;
	for (int64_t i = 0; i < n; i++)
		if (start[i + 1] < start[i])
			return false;
	return true;
}

// ------------------------------------------------------------ visibility BVH

struct Box {
	double lo[3], hi[3];
};

struct Node {
	Box box;
	int left, right;          // children, or -1 on a leaf
	int first, count;         // a leaf's triangles in order[first .. first + count)
};

struct Bvh {
	const double *co;
	const int32_t *tri;
	std::vector<int> order;
	std::vector<Node> nodes;

	// Blender's isect_ray_tri_epsilon_v3 with FLT_EPSILON, as mathutils' ray_cast
	bool hits(const double *o, const double *d, int t) const
	{
		const double eps = 1.1920928955078125e-07;
		const double *v0 = co + 3 * tri[3 * t], *v1 = co + 3 * tri[3 * t + 1], *v2 = co + 3 * tri[3 * t + 2];
		const double e1[3] = {v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]};
		const double e2[3] = {v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]};
		const double p[3] = {d[1] * e2[2] - d[2] * e2[1], d[2] * e2[0] - d[0] * e2[2], d[0] * e2[1] - d[1] * e2[0]};
		const double a = e1[0] * p[0] + e1[1] * p[1] + e1[2] * p[2];
		if (a == 0.0)
			return false;
		const double f = 1.0 / a;
		const double s[3] = {o[0] - v0[0], o[1] - v0[1], o[2] - v0[2]};
		const double u = f * (s[0] * p[0] + s[1] * p[1] + s[2] * p[2]);
		if (u < -eps || u > 1.0 + eps)
			return false;
		const double q[3] = {s[1] * e1[2] - s[2] * e1[1], s[2] * e1[0] - s[0] * e1[2], s[0] * e1[1] - s[1] * e1[0]};
		const double v = f * (d[0] * q[0] + d[1] * q[1] + d[2] * q[2]);
		if (v < -eps || u + v > 1.0 + eps)
			return false;
		return f * (e2[0] * q[0] + e2[1] * q[1] + e2[2] * q[2]) >= 0.0;
	}

	static bool box_hit(const Box &b, const double *o, const double *inv)
	{
		double t0 = 0.0, t1 = 1e300;
		for (int a = 0; a < 3; a++) {
			double ta = (b.lo[a] - o[a]) * inv[a], tb = (b.hi[a] - o[a]) * inv[a];
			if (ta > tb)
				std::swap(ta, tb);
			t0 = std::max(t0, ta);
			t1 = std::min(t1, tb);
			if (t0 > t1)
				return false;
		}
		return true;
	}

	bool any_hit(const double *o, const double *d) const
	{
		if (nodes.empty())
			return false;
		const double inv[3] = {1.0 / d[0], 1.0 / d[1], 1.0 / d[2]};
		int stack[128];
		int top = 0;
		stack[top++] = 0;
		while (top) {
			const Node &nd = nodes[stack[--top]];
			if (!box_hit(nd.box, o, inv))
				continue;
			if (nd.left < 0) {
				for (int i = nd.first; i < nd.first + nd.count; i++)
					if (hits(o, d, order[i]))
						return true;
				continue;
			}
			if (top < 126) {
				stack[top++] = nd.left;
				stack[top++] = nd.right;
			}
		}
		return false;
	}
};

}  // namespace

LODGEN_API int lodgen_tools_abi(void)
{
	return 2;   // 2: lodgen_tools_sweep gained out_rank
}

// co / nrm: vertex_count x 3 (vertex normals, as bmesh's after
// normal_update); tri: tri_count x 3. dirs: dir_count x 3, the Fibonacci
// sphere smart_seams._sphere_dirs makes (unit). A ray from co + nrm * eps
// along d counts where nrm . d > 0.15; out_vis: 1 - blocked / counted, 1.0
// for a vertex with no normal or no ray. Returns 0, or -1 on bad input.
// uv_cuts._overlap_pairs per chart. uv: face_count x 3 x 2, tri: face_count x
// 3 (vertex ids), order: faces grouped by chart, starts: chart_count + 1
// offsets into order. Per chart: out_cover (cells covered), out_twice (cells
// laid twice, a pair sharing a vertex left out), out_i / out_j the pair of
// the most shared cells as positions within the chart's faces (the lowest
// i * n + j on a tie, as max() over the sorted dict), -1 with none. A chart
// of under two faces gets 0 and -1. res: OVERLAP_RES. Returns 0 or -1.
LODGEN_API int lodgen_tools_overlaps(int32_t face_count, const double *uv, const int32_t *tri,
                                     const int32_t *order, int32_t chart_count, const int32_t *starts,
                                     int32_t res, int32_t *out_cover, int32_t *out_twice,
                                     int32_t *out_i, int32_t *out_j)
{
	if (face_count < 0 || chart_count < 0 || res <= 0 || !uv || !tri || !order || !starts
	    || !out_cover || !out_twice || !out_i || !out_j)
		return -1;
	if (!offsets_ok(starts, chart_count) || starts[chart_count] > face_count
	    || !in_range(order, starts[chart_count], 0, face_count))
		return -1;
	try {
		std::vector<double> q;
		std::vector<std::pair<int64_t, int> > hit;   // (cell * len + t, t)
		std::vector<std::pair<int64_t, int> > keys;   // pair key, then counted
		const int64_t n = (int64_t)res + 1;
		for (int c = 0; c < chart_count; c++) {
			const int s = starts[c], e = starts[c + 1];
			const int len = e - s;
			out_cover[c] = out_twice[c] = 0;
			out_i[c] = out_j[c] = -1;
			if (len < 2)
				continue;
			// lo, size, then q = (q - lo) * (res / size)
			double lo[2] = {1e300, 1e300}, hi[2] = {-1e300, -1e300};
			for (int k = 0; k < len; k++) {
				const double *p = uv + 6 * (size_t)order[s + k];
				for (int m = 0; m < 3; m++)
					for (int a = 0; a < 2; a++) {
						lo[a] = std::min(lo[a], p[2 * m + a]);
						hi[a] = std::max(hi[a], p[2 * m + a]);
					}
			}
			const double size = std::max(hi[0] - lo[0], hi[1] - lo[1]);
			if (size <= 0.0)
				continue;
			const double scale = (double)res / size;
			q.resize(6 * (size_t)len);
			for (int k = 0; k < len; k++) {
				const double *p = uv + 6 * (size_t)order[s + k];
				for (int m = 0; m < 3; m++)
					for (int a = 0; a < 2; a++)
						q[6 * k + 2 * m + a] = (p[2 * m + a] - lo[a]) * scale;
			}
			hit.clear();
			for (int t = 0; t < len; t++) {
				const double ax = q[6 * t], ay = q[6 * t + 1];
				const double bx = q[6 * t + 2], by = q[6 * t + 3];
				const double cx = q[6 * t + 4], cy = q[6 * t + 5];
				const double d = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
				if (std::fabs(d) < 1e-12)
					continue;
				const int64_t x0 = (int64_t)std::floor(std::min(ax, std::min(bx, cx)));
				const int64_t y0 = (int64_t)std::floor(std::min(ay, std::min(by, cy)));
				const int64_t x1 = std::min((int64_t)std::ceil(std::max(ax, std::max(bx, cx))), n - 1);
				const int64_t y1 = std::min((int64_t)std::ceil(std::max(ay, std::max(by, cy))), n - 1);
				for (int64_t py = y0; py <= y1; py++)
					for (int64_t px = x0; px <= x1; px++) {
						const double xs = (double)px + 0.5, ys = (double)py + 0.5;
						const double w1 = ((xs - ax) * (cy - ay) - (ys - ay) * (cx - ax)) / d;
						const double w2 = ((bx - ax) * (ys - ay) - (by - ay) * (xs - ax)) / d;
						if (w1 > 0 && w2 > 0 && w1 + w2 < 1)
							hit.push_back(std::make_pair((py * n + px) * (int64_t)len + t, t));
					}
			}
			if (hit.empty())
				continue;
			std::sort(hit.begin(), hit.end());
			int cover = 0;
			keys.clear();
			for (size_t k = 0; k < hit.size(); k++) {
				const int64_t cell = hit[k].first / len;
				if (k == 0 || cell != hit[k - 1].first / len)
					cover++;
				if (k + 1 < hit.size() && hit[k + 1].first / len == cell) {
					const int i = hit[k].second, j = hit[k + 1].second;
					const int32_t *ti = tri + 3 * (size_t)order[s + i];
					const int32_t *tj = tri + 3 * (size_t)order[s + j];
					bool shared = false;
					for (int a = 0; a < 3 && !shared; a++)
						for (int b = 0; b < 3; b++)
							if (ti[a] == tj[b]) {
								shared = true;
								break;
							}
					if (!shared)
						keys.push_back(std::make_pair((int64_t)i * len + j, 0));
				}
			}
			out_cover[c] = cover;
			if (keys.empty())
				continue;
			std::sort(keys.begin(), keys.end());
			int best = -1, best_count = 0, twice = 0;
			for (size_t k = 0; k < keys.size();) {
				size_t m = k;
				while (m < keys.size() && keys[m].first == keys[k].first)
					m++;
				const int cnt = (int)(m - k);
				twice += cnt;
				if (cnt > best_count) {
					best_count = cnt;
					best = (int)k;
				}
				k = m;
			}
			out_twice[c] = twice;
			out_i[c] = (int32_t)(keys[best].first / len);
			out_j[c] = (int32_t)(keys[best].first % len);
		}
		return 0;
	} catch (...) {
		return -1;
	}
}

// smart_seams._face_regions: faces joined over edges of exactly two faces
// that are not cut, by the same union-find as the Python (path halving,
// parent[ra] = rb, edges in order), so the same roots - Merge Islands breaks
// heap ties by them. edge_face_start: edge_count + 1 offsets into edge_face
// (e.link_faces order); cut: edge_count bytes; out_root: face_count, each
// face's root after a last find. Returns 0 or -1.
static int face_regions_now(int32_t, int32_t, const int32_t *, const int32_t *, const uint8_t *, int32_t *);
static int union_pairs_now(int32_t, int32_t, const int32_t *, const int32_t *, int32_t *);

LODGEN_API int lodgen_tools_face_regions(int32_t face_count, int32_t edge_count,
                                         const int32_t *edge_face_start, const int32_t *edge_face,
                                         const uint8_t *cut, int32_t *out_root)
{
	if (face_count < 0 || edge_count < 0 || !edge_face_start || !edge_face || !cut || !out_root)
		return -1;
	if (!offsets_ok(edge_face_start, edge_count))
		return -1;
	try {
		return face_regions_now(face_count, edge_count, edge_face_start, edge_face, cut, out_root);
	} catch (...) {
		return -1;
	}
}

static int face_regions_now(int32_t face_count, int32_t edge_count, const int32_t *edge_face_start,
                            const int32_t *edge_face, const uint8_t *cut, int32_t *out_root)
{
	std::vector<int32_t> parent(face_count);
	for (int f = 0; f < face_count; f++)
		parent[f] = f;
	for (int e = 0; e < edge_count; e++) {
		const int s = edge_face_start[e];
		if (cut[e] || edge_face_start[e + 1] - s != 2)
			continue;
		int a = edge_face[s], b = edge_face[s + 1];
		if (a < 0 || a >= face_count || b < 0 || b >= face_count)
			return -1;
		a = lodgen::uf_find(parent, a);
		b = lodgen::uf_find(parent, b);
		if (a != b)
			parent[a] = b;
	}
	for (int f = 0; f < face_count; f++)
		out_root[f] = lodgen::uf_find(parent, f);
	return 0;
}

// A union-find over pairs as the Python writes it (path halving, parent[rx]
// = ry, pairs in order), then each item's root after a last find in order:
// the same roots as the Python loop it replaces (mesh_ops.
// relax_normals_on_marks - a zero group takes its root corner's face).
LODGEN_API int lodgen_tools_union_pairs(int32_t n, int32_t pair_count, const int32_t *a,
                                        const int32_t *b, int32_t *out_root)
{
	if (n < 0 || pair_count < 0 || !out_root || (pair_count && (!a || !b)))
		return -1;
	try {
		return union_pairs_now(n, pair_count, a, b, out_root);
	} catch (...) {
		return -1;
	}
}

static int union_pairs_now(int32_t n, int32_t pair_count, const int32_t *a, const int32_t *b,
                           int32_t *out_root)
{
	std::vector<int32_t> parent(n);
	for (int i = 0; i < n; i++)
		parent[i] = i;
	for (int k = 0; k < pair_count; k++) {
		int x = a[k], y = b[k];
		if (x < 0 || x >= n || y < 0 || y >= n)
			return -1;
		x = lodgen::uf_find(parent, x);
		y = lodgen::uf_find(parent, y);
		if (x != y)
			parent[x] = y;
	}
	for (int i = 0; i < n; i++)
		out_root[i] = lodgen::uf_find(parent, i);
	return 0;
}

// uv_cuts._band_angles: per candidate edge, the angle between the
// area-weighted normals of the faces whose centre lies within radius of its
// midpoint, on either side of the plane through the edge along the two
// faces' mean normal. The same grid of radius cells, the same face order
// within the 27 cells around (cells by key, faces by index), the same sums
// in the same order. co: V x 3, tri: F x 3, edges: E x 2, edge_faces: E x 2,
// cand: count edge ids; out: E, pi where not computed. Returns 0 or -1.
// numpy's 1-D dot and norm go through BLAS: mode 0 sums (x+y)+z,
// 1 chains fused multiply-adds, 2 sums (x+z)+y (Intel Accelerate).
// native_probe selects a mode only after both full band fixtures match.
static double dot3(const double *x, const double *y, int blas_fma)
{
	if (blas_fma == 2)
		return (x[0] * y[0] + x[2] * y[2]) + x[1] * y[1];
	if (blas_fma)
		return std::fma(x[2], y[2], std::fma(x[1], y[1], x[0] * y[0]));
	return x[0] * y[0] + x[1] * y[1] + x[2] * y[2];
}

LODGEN_API int lodgen_tools_band_angles(int32_t vertex_count, const double *co, int32_t face_count,
                                        const int32_t *tri, int32_t edge_count, const int32_t *edges,
                                        const int32_t *edge_faces, int32_t cand_count,
                                        const int32_t *cand, double radius, int32_t blas_fma,
                                        double *out)
{
	if (vertex_count < 0 || face_count <= 0 || edge_count < 0 || cand_count < 0 || !co || !tri
	    || !edges || !edge_faces || !out || (cand_count && !cand) || !(radius > 0.0))
		return -1;
	if (!in_range(tri, 3 * (int64_t)face_count, 0, vertex_count)
	    || !in_range(edges, 2 * (int64_t)edge_count, 0, vertex_count)
	    || !in_range(edge_faces, 2 * (int64_t)edge_count, -1, face_count)
	    || !in_range(cand, cand_count, 0, edge_count))
		return -1;
	const double PI = 3.141592653589793;
	for (int e = 0; e < edge_count; e++)
		out[e] = PI;
	try {
		std::vector<double> n(3 * (size_t)face_count), cen(3 * (size_t)face_count), area(face_count);
		for (int f = 0; f < face_count; f++) {
			const double *p0 = co + 3 * tri[3 * f], *p1 = co + 3 * tri[3 * f + 1], *p2 = co + 3 * tri[3 * f + 2];
			const double u[3] = {p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]};
			const double v[3] = {p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]};
			const double c[3] = {u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]};
			const double a = 0.5 * std::sqrt(c[0] * c[0] + c[1] * c[1] + c[2] * c[2]);
			area[f] = a;
			const double den = std::max(2 * a, 1e-30);
			for (int k = 0; k < 3; k++) {
				n[3 * f + k] = c[k] / den;
				cen[3 * f + k] = (p0[k] + p1[k] + p2[k]) / 3.0;
			}
		}
		double lo[3] = {1e300, 1e300, 1e300};
		for (int f = 0; f < face_count; f++)
			for (int k = 0; k < 3; k++)
				lo[k] = std::min(lo[k], cen[3 * f + k]);
		std::vector<int64_t> cell(3 * (size_t)face_count);
		int64_t dims[3] = {0, 0, 0};
		for (int f = 0; f < face_count; f++)
			for (int k = 0; k < 3; k++) {
				cell[3 * f + k] = (int64_t)std::floor((cen[3 * f + k] - lo[k]) / radius);
				dims[k] = std::max(dims[k], cell[3 * f + k]);
			}
		for (int k = 0; k < 3; k++)
			dims[k] += 3;
		std::vector<std::pair<int64_t, int> > keyed(face_count);
		for (int f = 0; f < face_count; f++)
			keyed[f] = std::make_pair(((cell[3 * f] + 1) * dims[1] + cell[3 * f + 1] + 1) * dims[2]
			                              + cell[3 * f + 2] + 1, f);
		std::sort(keyed.begin(), keyed.end());      // by key, then face: argsort stable
		std::vector<int64_t> skey(face_count);
		for (int f = 0; f < face_count; f++)
			skey[f] = keyed[f].first;
		int64_t offs[27];
		int o = 0;
		for (int dx = -1; dx <= 1; dx++)
			for (int dy = -1; dy <= 1; dy++)
				for (int dz = -1; dz <= 1; dz++)
					offs[o++] = (dx * dims[1] + dy) * dims[2] + dz;
		std::vector<int> near;
		for (int ci = 0; ci < cand_count; ci++) {
			const int e = cand[ci];
			if (e < 0 || e >= edge_count)
				return -1;
			const double *a = co + 3 * edges[2 * e], *b = co + 3 * edges[2 * e + 1];
			double m[3];
			for (int k = 0; k < 3; k++)
				m[k] = 0.5 * (a[k] + b[k]);
			int64_t c[3];
			for (int k = 0; k < 3; k++)
				c[k] = (int64_t)std::floor((m[k] - lo[k]) / radius);
			const int64_t k0 = ((c[0] + 1) * dims[1] + c[1] + 1) * dims[2] + c[2] + 1;
			near.clear();
			for (int q = 0; q < 27; q++) {
				const int64_t want = k0 + offs[q];
				std::vector<int64_t>::const_iterator l = std::lower_bound(skey.begin(), skey.end(), want);
				std::vector<int64_t>::const_iterator h = std::upper_bound(skey.begin(), skey.end(), want);
				for (std::vector<int64_t>::const_iterator it = l; it != h; ++it) {
					const int f = keyed[it - skey.begin()].second;
					const double d[3] = {cen[3 * f] - m[0], cen[3 * f + 1] - m[1], cen[3 * f + 2] - m[2]};
					if (std::sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]) <= radius)
						near.push_back(f);
				}
			}
			const int f0 = edge_faces[2 * e], f1 = edge_faces[2 * e + 1];
			if (f0 < 0 || f1 < 0)
				continue;
			const double ab[3] = {b[0] - a[0], b[1] - a[1], b[2] - a[2]};
			const double nn[3] = {n[3 * f0] + n[3 * f1], n[3 * f0 + 1] + n[3 * f1 + 1], n[3 * f0 + 2] + n[3 * f1 + 2]};
			double s[3] = {ab[1] * nn[2] - ab[2] * nn[1], ab[2] * nn[0] - ab[0] * nn[2], ab[0] * nn[1] - ab[1] * nn[0]};
			const double sl = std::max(std::sqrt(dot3(s, s, blas_fma)), 1e-30);
			for (int k = 0; k < 3; k++)
				s[k] /= sl;
			const double d0[3] = {cen[3 * f0] - m[0], cen[3 * f0 + 1] - m[1], cen[3 * f0 + 2] - m[2]};
			const double t0 = dot3(d0, s, blas_fma);
			const double s0 = t0 > 0 ? 1.0 : (t0 < 0 ? -1.0 : 1.0);
			double u[3] = {0, 0, 0}, v[3] = {0, 0, 0};
			for (size_t i = 0; i < near.size(); i++) {
				const int f = near[i];
				const double df[3] = {cen[3 * f] - m[0], cen[3 * f + 1] - m[1], cen[3 * f + 2] - m[2]};
				const double t = dot3(df, s, blas_fma);
				const double side = t > 0 ? 1.0 : (t < 0 ? -1.0 : 0.0);
				double *acc = side == s0 ? u : v;
				for (int k = 0; k < 3; k++)
					acc[k] += n[3 * f + k] * area[f];
			}
			const double nu = std::sqrt(dot3(u, u, blas_fma));
			const double nv = std::sqrt(dot3(v, v, blas_fma));
			if (nu > 1e-30 && nv > 1e-30) {
				double cs = dot3(u, v, blas_fma) / (nu * nv);
				cs = std::min(std::max(cs, -1.0), 1.0);
				out[e] = std::acos(cs);
			}
		}
		return 0;
	} catch (...) {
		return -1;
	}
}

// uv_cuts' sweeps (strip_pins, flap_cuts): Dijkstra from sources over an
// adjacency in the Python's order (adj_start: vertex_count + 1 offsets into
// adj_to / adj_w), a heap of (distance, vertex) pairs as heapq's, a vertex
// skipped when popped above its distance, relaxed on a strict less - so the
// same distances and the same prev. out_dist: vertex_count, +inf where not
// reached; out_prev: vertex_count, -1 for a source or one not reached;
// out_rank (may be null): the order each vertex was taken off the heap at
// its distance, -1 for one never reached - bff._farthest's 'first popped
// among the farthest' (a zero-length edge pushes a lower vertex after a
// higher one at the same distance).
LODGEN_API int lodgen_tools_sweep(int32_t vertex_count, const int32_t *adj_start, const int32_t *adj_to,
                                  const double *adj_w, int32_t source_count, const int32_t *sources,
                                  double *out_dist, int32_t *out_prev, int32_t *out_rank)
{
	if (vertex_count < 0 || source_count < 0 || !adj_start || !out_dist || !out_prev
	    || (source_count && !sources))
		return -1;
	if (!offsets_ok(adj_start, vertex_count) || (adj_start[vertex_count] && !adj_to)
	    || !in_range(adj_to, adj_start[vertex_count], 0, vertex_count))
		return -1;
	try {
		const double inf = HUGE_VAL;
		for (int v = 0; v < vertex_count; v++) {
			out_dist[v] = inf;
			out_prev[v] = -1;
			if (out_rank)
				out_rank[v] = -1;
		}
		int rank = 0;
		typedef std::pair<double, int> Item;
		std::priority_queue<Item, std::vector<Item>, std::greater<Item> > heap;
		for (int k = 0; k < source_count; k++) {
			const int s = sources[k];
			if (s < 0 || s >= vertex_count)
				return -1;
			out_dist[s] = 0.0;
			heap.push(Item(0.0, s));
		}
		while (!heap.empty()) {
			const Item top = heap.top();
			heap.pop();
			const double d = top.first;
			const int x = top.second;
			if (d > out_dist[x])
				continue;
			if (out_rank)
				out_rank[x] = rank++;
			for (int j = adj_start[x]; j < adj_start[x + 1]; j++) {
				const int y = adj_to[j];
				const double nd = d + adj_w[j];
				if (nd < out_dist[y]) {
					out_dist[y] = nd;
					out_prev[y] = x;
					heap.push(Item(nd, y));
				}
			}
		}
		return 0;
	} catch (...) {
		return -1;
	}
}

// uv_cuts.shortest_turning: a -> b over edges with both ends allowed, a state
// being (vertex, edge it was reached by), each step length x (1 + turn x bend
// / pi) x factor, factor = 1 + crease x (1 - clip(dih / ref, 0, 1)) and +inf
// where two[e] is 0 (dih null: 1). The heap holds (cost, vertex, edge) as the
// Python's tuples, all distinct, so the pops and the path are its own.
// adj_*: per vertex (neighbour, edge) in edge order. out_path: up to
// edge_count edges a -> b. Returns 0 found, 1 none, -1 bad input.
LODGEN_API int lodgen_tools_turning(int32_t vertex_count, const double *co, int32_t edge_count,
                                    const int32_t *edges, const int32_t *adj_start, const int32_t *adj_to,
                                    const int32_t *adj_edge, const uint8_t *allowed, int32_t a, int32_t b,
                                    double turn, const double *dih, const uint8_t *two, double ref,
                                    double crease, int32_t *out_path, int32_t *out_len, double *out_cost)
{
	if (vertex_count <= 0 || edge_count < 0 || !co || !edges || !adj_start || !adj_to || !adj_edge
	    || !allowed || !out_path || !out_len || !out_cost || (dih && !two))
		return -1;
	*out_len = 0;
	*out_cost = HUGE_VAL;
	if (a < 0 || a >= vertex_count || b < 0 || b >= vertex_count)
		return -1;
	if (!in_range(edges, 2 * (int64_t)edge_count, 0, vertex_count) || !offsets_ok(adj_start, vertex_count)
	    || !in_range(adj_to, adj_start[vertex_count], 0, vertex_count)
	    || !in_range(adj_edge, adj_start[vertex_count], 0, edge_count))
		return -1;
	if (!allowed[a] || !allowed[b])
		return 1;
	try {
		const double inf = HUGE_VAL;
		const int64_t span = (int64_t)edge_count + 1;
		std::unordered_map<int64_t, double> best;
		std::unordered_map<int64_t, int64_t> prev;
		typedef std::tuple<double, int, int> Item;
		std::priority_queue<Item, std::vector<Item>, std::greater<Item> > heap;
		best[(int64_t)a * span] = 0.0;
		heap.push(Item(0.0, a, -1));
		while (!heap.empty()) {
			const Item top = heap.top();
			heap.pop();
			const double d = std::get<0>(top);
			const int v = std::get<1>(top);
			const int pe = std::get<2>(top);
			const int64_t key = (int64_t)v * span + (pe + 1);
			std::unordered_map<int64_t, double>::const_iterator it = best.find(key);
			if (d > (it == best.end() ? inf : it->second))
				continue;
			if (v == b) {
				std::vector<int> path;
				int64_t st = key;
				while (st % span != 0) {
					path.push_back((int)(st % span) - 1);
					st = prev[st];
				}
				if ((int64_t)path.size() > edge_count)
					return -1;
				for (size_t i = 0; i < path.size(); i++)
					out_path[i] = path[path.size() - 1 - i];
				*out_len = (int32_t)path.size();
				*out_cost = d;
				return 0;
			}
			double din[3] = {0.0, 0.0, 0.0};
			if (pe >= 0) {
				const int u = edges[2 * pe + 1] == v ? edges[2 * pe] : edges[2 * pe + 1];
				for (int k = 0; k < 3; k++)
					din[k] = co[3 * v + k] - co[3 * u + k];
				const double nl = std::max(std::sqrt(dot3(din, din, 0)), 1e-30);
				for (int k = 0; k < 3; k++)
					din[k] /= nl;
			}
			for (int j = adj_start[v]; j < adj_start[v + 1]; j++) {
				const int w = adj_to[j];
				const int e = adj_edge[j];
				if (!allowed[w] || e == pe)
					continue;
				const double step[3] = {co[3 * w] - co[3 * v], co[3 * w + 1] - co[3 * v + 1],
				                        co[3 * w + 2] - co[3 * v + 2]};
				const double ln = std::sqrt(dot3(step, step, 0));
				double bend = 0.0;
				if (pe >= 0 && ln > 0) {
					const double c = std::min(std::max(dot3(din, step, 0) / ln, -1.0), 1.0);
					bend = std::acos(c);
				}
				double f = 1.0;
				if (dih)
					f = two[e] ? 1.0 + crease * (1.0 - std::min(std::max(dih[e] / ref, 0.0), 1.0)) : inf;
				const double nd = d + ln * (1.0 + turn * bend / 3.141592653589793) * f;
				const int64_t wk = (int64_t)w * span + (e + 1);
				std::unordered_map<int64_t, double>::iterator wt = best.find(wk);
				if (nd < (wt == best.end() ? inf : wt->second)) {
					best[wk] = nd;
					prev[wk] = key;
					heap.push(Item(nd, w, e));
				}
			}
		}
		return 1;
	} catch (...) {
		return -1;
	}
}

// mesh_ops._distance_pairs: every pair of points within threshold, as the 8
// grids of cell 2 x threshold shifted half a cell per axis find them. A cell
// is its hashed key (the Python's multipliers, uint64 wrap): points sharing
// a key are one cell, and a key holding more than max_cell points stops it
// all (WeldTooDense) at the first grid that has one, as the Python raises.
// Distances in the points' own precision (f32: the float32 values, float32
// steps, threshold rounded to float32 - numpy's compare), squares summed left
// to right as numpy's row norm. Pairs (lo, hi), sorted, unique.
struct CellTable {
	std::vector<uint64_t> key;
	std::vector<int32_t> head, count;
	std::vector<uint8_t> used;
	size_t mask;
	explicit CellTable(size_t n)
	{
		size_t cap = 16;
		while (cap < 2 * n + 16)
			cap <<= 1;
		key.assign(cap, 0);
		head.assign(cap, -1);
		count.assign(cap, 0);
		used.assign(cap, 0);
		mask = cap - 1;
	}
	size_t slot(uint64_t k)
	{
		size_t h = (size_t)((k ^ (k >> 29)) * 0x9E3779B97F4A7C15ull) & mask;
		while (used[h] && key[h] != k)
			h = (h + 1) & mask;
		return h;
	}
};

template <typename T>
static int close_pairs(int n, const T *pos, double threshold, int max_cell,
                       std::vector<std::pair<int, int> > &out, int32_t *biggest_out)
{
	const double cell_size = 2.0 * threshold;
	const T limit = (T)threshold;
	std::vector<int32_t> next(n);
	std::vector<std::pair<int, int> > found;
	for (int ox = 0; ox < 2; ox++)
		for (int oy = 0; oy < 2; oy++)
			for (int oz = 0; oz < 2; oz++) {
				const double off[3] = {ox * 0.5, oy * 0.5, oz * 0.5};
				CellTable t(n);
				int biggest = 0;
				for (int i = n - 1; i >= 0; i--) {
					uint64_t c[3];
					for (int k = 0; k < 3; k++) {
						const double s = (double)pos[3 * (size_t)i + k] / cell_size + off[k];
						c[k] = (uint64_t)(int64_t)std::floor(s);
					}
					const uint64_t key = (c[0] * 73856093ull) ^ (c[1] * 19349663ull) ^ (c[2] * 83492791ull);
					const size_t h = t.slot(key);
					if (!t.used[h]) {
						t.used[h] = 1;
						t.key[h] = key;
					}
					next[i] = t.head[h];
					t.head[h] = i;
					if (++t.count[h] > biggest)
						biggest = t.count[h];
				}
				if (biggest > max_cell) {
					*biggest_out = biggest;
					return 1;
				}
				if (biggest < 2)
					continue;
				for (size_t h = 0; h <= t.mask; h++) {
					if (!t.used[h] || t.count[h] < 2)
						continue;
					for (int a = t.head[h]; a >= 0; a = next[a])
						for (int b = next[a]; b >= 0; b = next[b]) {
							const T d0 = pos[3 * (size_t)a] - pos[3 * (size_t)b];
							const T d1 = pos[3 * (size_t)a + 1] - pos[3 * (size_t)b + 1];
							const T d2 = pos[3 * (size_t)a + 2] - pos[3 * (size_t)b + 2];
							const T ln = std::sqrt((d0 * d0 + d1 * d1) + d2 * d2);
							if (ln <= limit)
								found.push_back(a < b ? std::make_pair(a, b) : std::make_pair(b, a));
						}
				}
			}
	std::sort(found.begin(), found.end());
	found.erase(std::unique(found.begin(), found.end()), found.end());
	out.swap(found);
	*biggest_out = 0;
	return 0;
}

// pos: n x 3, float32 when f32 else float64. out_pairs: cap x 2. Returns 0
// (out_count pairs), 1 too dense (out_biggest), 2 cap too small (out_count
// = pairs needed), -1 bad input.
LODGEN_API int lodgen_tools_close_pairs(int32_t n, const void *pos, int32_t f32, double threshold,
                                        int32_t max_cell, int32_t cap, int32_t *out_pairs,
                                        int32_t *out_count, int32_t *out_biggest)
{
	if (n < 0 || !pos || !out_pairs || !out_count || !out_biggest || !(threshold > 0.0))
		return -1;
	try {
		std::vector<std::pair<int, int> > pairs;
		const int r = f32 ? close_pairs(n, (const float *)pos, threshold, max_cell, pairs, out_biggest)
		                  : close_pairs(n, (const double *)pos, threshold, max_cell, pairs, out_biggest);
		if (r != 0)
			return r;
		*out_count = (int32_t)pairs.size();
		if ((int64_t)pairs.size() > cap)
			return 2;
		for (size_t i = 0; i < pairs.size(); i++) {
			out_pairs[2 * i] = pairs[i].first;
			out_pairs[2 * i + 1] = pairs[i].second;
		}
		return 0;
	} catch (...) {
		return -1;
	}
}

// mesh_ops.weld_position_buffers' grouping: positions rounded to 1 / scale
// (np.rint) and ordered as lexsort's (x, y, z, then index); groups within
// threshold joined (close_pairs on each group's first vertex, the positions'
// own precision); a joined group's label is the rank of its lowest group, so
// the labels and each label's lowest vertex (rep) are _union_labels' and
// np.unique's. out_labels: n; out_rep: n (out_rep_count used). Returns 0, 1
// too dense (out_biggest), -1 bad input.
template <typename T>
static int weld_groups(int n, const T *pos, double scale, double threshold, int max_cell,
                       int64_t *out_labels, int32_t *out_rep, int32_t *out_rep_count, int32_t *out_biggest)
{
	std::vector<int64_t> q(3 * (size_t)n);
	for (size_t i = 0; i < 3 * (size_t)n; i++) {
		const double r = std::nearbyint((double)pos[i] * scale);
		q[i] = (r >= -9.2e18 && r <= 9.2e18) ? (int64_t)r : INT64_MIN;
	}
	std::vector<int32_t> order(n);
	for (int i = 0; i < n; i++)
		order[i] = i;
	const int64_t *qp = q.data();
	std::sort(order.begin(), order.end(), [qp](int a, int b) {
		for (int k = 0; k < 3; k++)
			if (qp[3 * (size_t)a + k] != qp[3 * (size_t)b + k])
				return qp[3 * (size_t)a + k] < qp[3 * (size_t)b + k];
		return a < b;
	});
	std::vector<int32_t> group(n), first;
	for (int s = 0; s < n; s++) {
		const size_t v = (size_t)order[s];
		bool fresh = s == 0;
		if (!fresh) {
			const size_t u = (size_t)order[s - 1];
			fresh = qp[3 * v] != qp[3 * u] || qp[3 * v + 1] != qp[3 * u + 1] || qp[3 * v + 2] != qp[3 * u + 2];
		}
		if (fresh)
			first.push_back((int32_t)v);
		group[v] = (int32_t)first.size() - 1;
	}
	const int ng = (int)first.size();
	std::vector<int32_t> root(ng);
	for (int g = 0; g < ng; g++)
		root[g] = g;
	if (threshold > 0.0 && ng > 1) {
		std::vector<T> rp(3 * (size_t)ng);
		for (int g = 0; g < ng; g++)
			for (int k = 0; k < 3; k++)
				rp[3 * (size_t)g + k] = pos[3 * (size_t)first[g] + k];
		std::vector<std::pair<int, int> > pairs;
		const int r = close_pairs(ng, rp.data(), threshold, max_cell, pairs, out_biggest);
		if (r != 0)
			return r;
		for (size_t i = 0; i < pairs.size(); i++) {
			int a = pairs[i].first, b = pairs[i].second;
			while (root[a] != a)
				a = root[a];
			while (root[b] != b)
				b = root[b];
			if (a != b)
				root[std::max(a, b)] = std::min(a, b);
		}
		for (int g = 0; g < ng; g++) {
			int r2 = g;
			while (root[r2] != r2)
				r2 = root[r2];
			root[g] = r2;
		}
	}
	std::vector<int32_t> rank(ng, -1);
	int k = 0;
	for (int g = 0; g < ng; g++)
		if (root[g] == g)
			rank[g] = k++;
	std::vector<int32_t> rep(k, -1);
	for (int v = 0; v < n; v++) {
		const int lab = rank[root[group[v]]];
		out_labels[v] = lab;
		if (rep[lab] < 0)
			rep[lab] = v;
	}
	for (int i = 0; i < k; i++)
		out_rep[i] = rep[i];
	*out_rep_count = k;
	*out_biggest = 0;
	return 0;
}

LODGEN_API int lodgen_tools_weld(int32_t n, const void *pos, int32_t f32, double scale, double threshold,
                                 int32_t max_cell, int64_t *out_labels, int32_t *out_rep,
                                 int32_t *out_rep_count, int32_t *out_biggest)
{
	if (n < 0 || !pos || !out_labels || !out_rep || !out_rep_count || !out_biggest)
		return -1;
	try {
		return f32 ? weld_groups(n, (const float *)pos, scale, threshold, max_cell, out_labels, out_rep,
		                         out_rep_count, out_biggest)
		           : weld_groups(n, (const double *)pos, scale, threshold, max_cell, out_labels, out_rep,
		                         out_rep_count, out_biggest);
	} catch (...) {
		return -1;
	}
}

// bake.py's casts at the source: one tree over the source triangles, kept
// for a bake (a handle), asked many rays / points at a time - mathutils'
// BVHTree.ray_cast (the closest hit, isect_ray_tri_epsilon_v3 with
// FLT_EPSILON, dist < max_dist, the hit triangle's normal) and find_nearest
// (closest_on_tri_to_point_v3: Ericson's regions). Doubles, not Blender's
// floats: the same surface, hits apart in the last float digits.
namespace {

struct Tree {
	std::vector<double> co;
	std::vector<float> cof;	// the source's own float32 positions, for the ray test
	std::vector<int32_t> tri;
	Bvh bvh;
};

// The tree's build: each triangle's centre and box kept side by side (no
// jump to its vertices per level), split at the median of the longest
// centre extent, a node's box the union of its children's (hellga's 1.5M
// triangles: 1.03 s through the former recursive builder, this way a fraction).
struct BuildItem {
	float c[3];
	float lo[3], hi[3];
	int32_t t;
};

static int fast_node(std::vector<Node> &nodes, std::vector<BuildItem> &it, int first, int count)
{
	const int id = (int)nodes.size();
	nodes.push_back(Node());
	if (count <= 4) {
		Box b;
		for (int a = 0; a < 3; a++) {
			b.lo[a] = 1e300;
			b.hi[a] = -1e300;
		}
		for (int i = first; i < first + count; i++)
			for (int a = 0; a < 3; a++) {
				b.lo[a] = std::min(b.lo[a], (double)it[i].lo[a]);
				b.hi[a] = std::max(b.hi[a], (double)it[i].hi[a]);
			}
		nodes[id].box = b;
		nodes[id].left = nodes[id].right = -1;
		nodes[id].first = first;
		nodes[id].count = count;
		return id;
	}
	float clo[3] = {1e30f, 1e30f, 1e30f}, chi[3] = {-1e30f, -1e30f, -1e30f};
	for (int i = first; i < first + count; i++)
		for (int a = 0; a < 3; a++) {
			clo[a] = std::min(clo[a], it[i].c[a]);
			chi[a] = std::max(chi[a], it[i].c[a]);
		}
	int axis = 0;
	for (int a = 1; a < 3; a++)
		if (chi[a] - clo[a] > chi[axis] - clo[axis])
			axis = a;
	const int mid = first + count / 2;
	std::nth_element(it.begin() + first, it.begin() + mid, it.begin() + first + count,
					 [axis](const BuildItem &x, const BuildItem &y) { return x.c[axis] < y.c[axis]; });
	const int l = fast_node(nodes, it, first, mid - first);
	const int r = fast_node(nodes, it, mid, first + count - mid);
	Box b;
	for (int a = 0; a < 3; a++) {
		b.lo[a] = std::min(nodes[l].box.lo[a], nodes[r].box.lo[a]);
		b.hi[a] = std::max(nodes[l].box.hi[a], nodes[r].box.hi[a]);
	}
	nodes[id].box = b;
	nodes[id].left = l;
	nodes[id].right = r;
	nodes[id].first = nodes[id].count = 0;
	return id;
}

static void fast_build(Tree &T)
{
	const int nt = (int)(T.tri.size() / 3);
	std::vector<BuildItem> it(nt);
	for (int t = 0; t < nt; t++) {
		BuildItem &b = it[t];
		b.t = t;
		for (int a = 0; a < 3; a++) {
			const float x = T.cof[3 * (size_t)T.tri[3 * t] + a], y = T.cof[3 * (size_t)T.tri[3 * t + 1] + a],
						z = T.cof[3 * (size_t)T.tri[3 * t + 2] + a];
			b.lo[a] = std::min(x, std::min(y, z));
			b.hi[a] = std::max(x, std::max(y, z));
			b.c[a] = (x + y + z) / 3.0f;
		}
	}
	T.bvh.co = T.co.data();
	T.bvh.tri = T.tri.data();
	T.bvh.nodes.clear();
	T.bvh.nodes.reserve(2 * (size_t)nt / 4 + 2);
	if (nt)
		fast_node(T.bvh.nodes, it, 0, nt);
	T.bvh.order.resize(nt);
	for (int i = 0; i < nt; i++)
		T.bvh.order[i] = it[i].t;
}

// isect_ray_tri_watertight_v3_precalc: the ray's dominant axis and shear
struct Precalc {
	int kx, ky, kz;
	float sx, sy, sz;
};

static Precalc precalc(const float *d)
{
	Precalc P;
	const float x = std::fabs(d[0]), y = std::fabs(d[1]), z = std::fabs(d[2]);
	P.kz = (x > y) ? ((x > z) ? 0 : 2) : ((y > z) ? 1 : 2);
	P.kx = (P.kz != 2) ? (P.kz + 1) : 0;
	P.ky = (P.kx != 2) ? (P.kx + 1) : 0;
	if (d[P.kz] < 0.0f)
		std::swap(P.kx, P.ky);
	const float inv = 1.0f / d[P.kz];
	P.sx = d[P.kx] * inv;
	P.sy = d[P.ky] * inv;
	P.sz = inv;
	return P;
}

// isect_ray_tri_watertight_v3, Blender's floats and order: mathutils'
// ray_cast takes BLI_bvhtree_ray_cast's default (BVH_RAYCAST_WATERTIGHT), not
// the epsilon test - a ray starting on the source surface (t ~ 0) is decided
// the way Blender decides it (searchlight at 64: 1% of the pushes otherwise).
static bool ray_tri(const Tree &T, const float *o, const Precalc &P, int t, float *lambda)
{
	const float *co = T.cof.data();
	const int32_t *tri = T.tri.data();
	const float *v0 = co + 3 * tri[3 * t], *v1 = co + 3 * tri[3 * t + 1], *v2 = co + 3 * tri[3 * t + 2];
	const float a[3] = {v0[0] - o[0], v0[1] - o[1], v0[2] - o[2]};
	const float b[3] = {v1[0] - o[0], v1[1] - o[1], v1[2] - o[2]};
	const float c[3] = {v2[0] - o[0], v2[1] - o[1], v2[2] - o[2]};
	const float ax = a[P.kx] - P.sx * a[P.kz];
	const float ay = a[P.ky] - P.sy * a[P.kz];
	const float bx = b[P.kx] - P.sx * b[P.kz];
	const float by = b[P.ky] - P.sy * b[P.kz];
	const float cx = c[P.kx] - P.sx * c[P.kz];
	const float cy = c[P.ky] - P.sy * c[P.kz];
	const float u = cx * by - cy * bx;
	const float v = ax * cy - ay * cx;
	const float w = bx * ay - by * ax;
	if ((u < 0.0f || v < 0.0f || w < 0.0f) && (u > 0.0f || v > 0.0f || w > 0.0f))
		return false;
	const float det = u + v + w;
	if (det == 0.0f || !std::isfinite(det))
		return false;
	const float tt = (u * a[P.kz] + v * b[P.kz] + w * c[P.kz]) * P.sz;
	// xor_fl(t, sign of det) < 0: t and det of opposite signs
	if ((tt < 0.0f) != std::signbit(det) && tt != 0.0f)
		return false;
	*lambda = tt * (1.0f / det);
	return true;
}

static double box_enter(const Box &b, const double *o, const double *inv, double tmax)
{
	double t0 = 0.0, t1 = tmax;
	for (int a = 0; a < 3; a++) {
		// a hair past the box: the triangles are tested in floats, the slab in doubles
		const double pad = 1e-6 * std::max(std::fabs(b.lo[a]), std::fabs(b.hi[a])) + 1e-12;
		double ta = (b.lo[a] - pad - o[a]) * inv[a], tb = (b.hi[a] + pad - o[a]) * inv[a];
		if (ta > tb)
			std::swap(ta, tb);
		t0 = std::max(t0, ta);
		t1 = std::min(t1, tb);
		if (t0 > t1)
			return -1.0;
	}
	return t0;
}

// any triangle met at all (dist >= 0, under FLT_MAX): mathutils' ray_cast
// answering not None
static bool any_hit(const Tree &T, const double *o, const float *of, const double *d, const Precalc &P)
{
	const Bvh &B = T.bvh;
	if (B.nodes.empty())
		return false;
	double inv[3];
	for (int a = 0; a < 3; a++)
		inv[a] = d[a] != 0.0 ? 1.0 / d[a] : (d[a] >= 0.0 ? 1e300 : -1e300);
	// a fixed stack: the median split keeps the depth under ~32, no heap per ray
	int stack[256];
	int top = 0;
	stack[top++] = 0;
	while (top > 0) {
		const Node &nd = B.nodes[stack[--top]];
		if (box_enter(nd.box, o, inv, HUGE_VAL) < 0.0)
			continue;
		if (nd.left < 0) {
			for (int i = nd.first; i < nd.first + nd.count; i++) {
				float lam;
				if (ray_tri(T, of, P, B.order[i], &lam) && lam >= 0.0f && lam < 3.402823466e+38f)
					return true;
			}
			continue;
		}
		if (top + 2 > 256)
			throw std::bad_alloc();
		stack[top++] = nd.left;
		stack[top++] = nd.right;
	}
	return false;
}

// Vector.dot / length_squared: float products summed in doubles from the last
static double mu_dot3(const float *a, const float *b)
{
	double s = 0.0;
	for (int k = 2; k >= 0; k--)
		s += (double)(a[k] * b[k]);
	return s;
}

static int closest_hit(const Tree &T, const double *o, const double *d, double maxd, double *t_out)
{
	const Bvh &B = T.bvh;
	if (B.nodes.empty())
		return -1;
	double inv[3];
	for (int a = 0; a < 3; a++)
		inv[a] = d[a] != 0.0 ? 1.0 / d[a] : (d[a] >= 0.0 ? 1e300 : -1e300);
	const float of[3] = {(float)o[0], (float)o[1], (float)o[2]};
	const float df[3] = {(float)d[0], (float)d[1], (float)d[2]};
	const Precalc P = precalc(df);
	// kept while dist < best, as BLI_bvhtree_ray_cast's callback
	float best = (float)maxd;
	int hit = -1;
	// a fixed stack: the median split keeps the depth under ~32, no heap per ray
	int stack[256];
	int top = 0;
	stack[top++] = 0;
	while (top > 0) {
		const Node &nd = B.nodes[stack[--top]];
		// boxes in doubles, a hair past the float distance they bound
		if (box_enter(nd.box, o, inv, (double)best * (1.0 + 1e-6) + 1e-12) < 0.0)
			continue;
		if (nd.left < 0) {
			for (int i = nd.first; i < nd.first + nd.count; i++) {
				const int t = B.order[i];
				float lam;
				if (ray_tri(T, of, P, t, &lam) && lam >= 0.0f && lam < best) {
					best = lam;
					hit = t;
				}
			}
			continue;
		}
		if (top + 2 > 256)
			throw std::bad_alloc();
		stack[top++] = nd.left;
		stack[top++] = nd.right;
	}
	*t_out = (double)best;
	return hit;
}

static void closest_on_tri(const float *p, const float *v1, const float *v2, const float *v3, float *r)
{
	// closest_on_tri_to_point_v3, Blender's floats and order (Ericson's regions)
	float ab[3], ac[3], ap[3], bp[3], cp[3];
	for (int k = 0; k < 3; k++) {
		ab[k] = v2[k] - v1[k];
		ac[k] = v3[k] - v1[k];
		ap[k] = p[k] - v1[k];
	}
	const float d1 = ab[0] * ap[0] + ab[1] * ap[1] + ab[2] * ap[2];
	const float d2 = ac[0] * ap[0] + ac[1] * ap[1] + ac[2] * ap[2];
	if (d1 <= 0.0f && d2 <= 0.0f) {
		for (int k = 0; k < 3; k++)
			r[k] = v1[k];
		return;
	}
	for (int k = 0; k < 3; k++)
		bp[k] = p[k] - v2[k];
	const float d3 = ab[0] * bp[0] + ab[1] * bp[1] + ab[2] * bp[2];
	const float d4 = ac[0] * bp[0] + ac[1] * bp[1] + ac[2] * bp[2];
	if (d3 >= 0.0f && d4 <= d3) {
		for (int k = 0; k < 3; k++)
			r[k] = v2[k];
		return;
	}
	const float vc = d1 * d4 - d3 * d2;
	if (vc <= 0.0f && d1 >= 0.0f && d3 <= 0.0f) {
		const float v = d1 / (d1 - d3);
		for (int k = 0; k < 3; k++)
			r[k] = v1[k] + ab[k] * v;
		return;
	}
	for (int k = 0; k < 3; k++)
		cp[k] = p[k] - v3[k];
	const float d5 = ab[0] * cp[0] + ab[1] * cp[1] + ab[2] * cp[2];
	const float d6 = ac[0] * cp[0] + ac[1] * cp[1] + ac[2] * cp[2];
	if (d6 >= 0.0f && d5 <= d6) {
		for (int k = 0; k < 3; k++)
			r[k] = v3[k];
		return;
	}
	const float vb = d5 * d2 - d1 * d6;
	if (vb <= 0.0f && d2 >= 0.0f && d6 <= 0.0f) {
		const float w = d2 / (d2 - d6);
		for (int k = 0; k < 3; k++)
			r[k] = v1[k] + ac[k] * w;
		return;
	}
	const float va = d3 * d6 - d5 * d4;
	if (va <= 0.0f && (d4 - d3) >= 0.0f && (d5 - d6) >= 0.0f) {
		const float w = (d4 - d3) / ((d4 - d3) + (d5 - d6));
		for (int k = 0; k < 3; k++)
			r[k] = (v3[k] - v2[k]) * w + v2[k];
		return;
	}
	const float denom = 1.0f / (va + vb + vc);
	const float v = vb * denom, w = vc * denom;
	for (int k = 0; k < 3; k++)
		r[k] = (v1[k] + ab[k] * v) + ac[k] * w;
}

static double box_dist2(const Box &b, const double *p)
{
	double s = 0.0;
	for (int a = 0; a < 3; a++) {
		const double d = p[a] < b.lo[a] ? b.lo[a] - p[a] : (p[a] > b.hi[a] ? p[a] - b.hi[a] : 0.0);
		s += d * d;
	}
	return s;
}

static int nearest(const Tree &T, const double *pd, double *loc, float *best_out)
{
	const Bvh &B = T.bvh;
	if (B.nodes.empty())
		return -1;
	const float p[3] = {(float)pd[0], (float)pd[1], (float)pd[2]};
	const double pp[3] = {(double)p[0], (double)p[1], (double)p[2]};
	float best = 3.4e38f;
	int hit = -1;
	// a fixed stack: the median split keeps the depth under ~32, no heap per ray
	int stack[256];
	int top = 0;
	stack[top++] = 0;
	while (top > 0) {
		const int id = stack[--top];
		const Node &nd = B.nodes[id];
		// boxes in doubles, a hair past the float distance they bound
		if (box_dist2(nd.box, pp) > (double)best * (1.0 + 1e-5) + 1e-30)
			continue;
		if (nd.left < 0) {
			for (int i = nd.first; i < nd.first + nd.count; i++) {
				const int t = B.order[i];
				const float *co = T.cof.data();
				const int32_t *tri = T.tri.data();
				float r[3];
				closest_on_tri(p, co + 3 * tri[3 * t], co + 3 * tri[3 * t + 1], co + 3 * tri[3 * t + 2], r);
				const float e[3] = {p[0] - r[0], p[1] - r[1], p[2] - r[2]};
				const float d2 = e[0] * e[0] + e[1] * e[1] + e[2] * e[2];
				if (d2 < best) {
					best = d2;
					hit = t;
					loc[0] = r[0];
					loc[1] = r[1];
					loc[2] = r[2];
				}
			}
			continue;
		}
		// the nearer child last, so it is searched first
		const double dl = box_dist2(B.nodes[nd.left].box, pp), dr = box_dist2(B.nodes[nd.right].box, pp);
		if (top + 2 > 256)
			throw std::bad_alloc();
		if (dl < dr) {
			stack[top++] = nd.right;
			stack[top++] = nd.left;
		} else {
			stack[top++] = nd.left;
			stack[top++] = nd.right;
		}
	}
	*best_out = best;
	return hit;
}

static void tri_normal(const Tree &T, int t, double *n)
{
	// normal_tri_v3 in Blender's floats: (v1 - v2) x (v2 - v3), normalize_v3
	const float *co = T.cof.data();
	const int32_t *tri = T.tri.data();
	const float *a = co + 3 * tri[3 * t], *b = co + 3 * tri[3 * t + 1], *c = co + 3 * tri[3 * t + 2];
	const float n1[3] = {a[0] - b[0], a[1] - b[1], a[2] - b[2]};
	const float n2[3] = {b[0] - c[0], b[1] - c[1], b[2] - c[2]};
	float f[3] = {n1[1] * n2[2] - n1[2] * n2[1], n1[2] * n2[0] - n1[0] * n2[2], n1[0] * n2[1] - n1[1] * n2[0]};
	const float d = f[0] * f[0] + f[1] * f[1] + f[2] * f[2];
	if (d > 1.0e-35f) {
		const float inv = 1.0f / std::sqrt(d);
		for (int k = 0; k < 3; k++)
			f[k] *= inv;
	} else {
		f[0] = f[1] = f[2] = 0.0f;
	}
	for (int k = 0; k < 3; k++)
		n[k] = (double)f[k];
}

} // namespace

LODGEN_API void *lodgen_tools_tree_build(int32_t vertex_count, const double *co, int32_t tri_count,
                                         const int32_t *tri)
{
	if (vertex_count < 0 || tri_count < 0 || (vertex_count && !co) || (tri_count && !tri))
		return 0;
	try {
		std::unique_ptr<Tree> T(new Tree());   // freed if a copy throws
		T->co.assign(co, co + 3 * (size_t)vertex_count);
		T->cof.resize(T->co.size());
		for (size_t i = 0; i < T->co.size(); i++)
			T->cof[i] = (float)T->co[i];
		T->tri.assign(tri, tri + 3 * (size_t)tri_count);
		for (size_t i = 0; i < T->tri.size(); i++)
			if (T->tri[i] < 0 || T->tri[i] >= vertex_count)
				return 0;
		fast_build(*T);
		return T.release();
	} catch (...) {
		return 0;
	}
}

LODGEN_API void lodgen_tools_tree_free(void *handle)
{
	delete (Tree *)handle;
}

// count rays: origin / direction (normalized here, as mathutils does) / max
// distance; out_tri -1 where nothing is met, else out_loc / out_nrm /
// out_dist as ray_cast's. Returns 0 or -1.
LODGEN_API int lodgen_tools_tree_ray(void *handle, int32_t count, const double *orig, const double *dir,
                                     const double *maxd, int32_t *out_tri, double *out_loc, double *out_nrm,
                                     double *out_dist)
{
	if (!handle || count < 0 || !orig || !dir || !maxd || !out_tri || !out_loc || !out_nrm || !out_dist)
		return -1;
	try {
		const Tree &T = *(const Tree *)handle;
		for (int i = 0; i < count; i++) {
			// origin and direction as mathutils holds them: floats, the
			// direction through normalize_v3 (x 1 / length, length > 1e-35)
			const double o[3] = {(double)(float)orig[3 * (size_t)i], (double)(float)orig[3 * (size_t)i + 1],
								 (double)(float)orig[3 * (size_t)i + 2]};
			float df[3] = {(float)dir[3 * (size_t)i], (float)dir[3 * (size_t)i + 1], (float)dir[3 * (size_t)i + 2]};
			float l2 = df[0] * df[0] + df[1] * df[1] + df[2] * df[2];
			out_tri[i] = -1;
			if (!(l2 > 1.0e-35f))
				continue;
			const float inv = 1.0f / std::sqrt(l2);
			for (int k = 0; k < 3; k++)
				df[k] *= inv;
			const double d[3] = {(double)df[0], (double)df[1], (double)df[2]};
			double t;
			const int h = closest_hit(T, o, d, maxd[i], &t);
			if (h < 0)
				continue;
			out_tri[i] = h;
			// origin + direction x dist in floats, as mathutils makes the location
			for (int k = 0; k < 3; k++)
				out_loc[3 * (size_t)i + k] = (double)((float)o[k] + (float)d[k] * (float)t);
			tri_normal(T, h, out_nrm + 3 * (size_t)i);
			out_dist[i] = t;
		}
		return 0;
	} catch (...) {
		return -1;
	}
}

// count points: the nearest point of the source, its triangle (-1: none),
// the triangle's normal and the distance. Returns 0 or -1.
LODGEN_API int lodgen_tools_tree_nearest(void *handle, int32_t count, const double *pts, int32_t *out_tri,
                                         double *out_loc, double *out_nrm, double *out_dist)
{
	if (!handle || count < 0 || !pts || !out_tri || !out_loc || !out_nrm || !out_dist)
		return -1;
	try {
		const Tree &T = *(const Tree *)handle;
		for (int i = 0; i < count; i++) {
			double *loc = out_loc + 3 * (size_t)i;
			float best;
			const int h = nearest(T, pts + 3 * (size_t)i, loc, &best);
			out_tri[i] = h;
			if (h < 0)
				continue;
			tri_normal(T, h, out_nrm + 3 * (size_t)i);
			out_dist[i] = (double)std::sqrt(best);
		}
		return 0;
	} catch (...) {
		return -1;
	}
}

// mesh_ops._open_edges: per triangle corner edge (a -> next corner), 1 where
// no other corner edge joins the same two positions (undirected, key lo x n +
// hi as the Python's), by a hash count instead of np.unique's sort.
// corner_pos: tri_count x 3 position ids. Returns 0 or -1.
LODGEN_API int lodgen_tools_open_edges(int32_t tri_count, const int64_t *corner_pos, int64_t pos_count,
                                       uint8_t *out_open)
{
	if (tri_count < 0 || (tri_count && (!corner_pos || !out_open)))
		return -1;
	if (pos_count < 0 || pos_count > 3000000000LL)   // lo x pos_count + hi fits int64
		return -1;
	for (int64_t i = 0; i < 3 * (int64_t)tri_count; i++)
		if (corner_pos[i] < 0 || corner_pos[i] >= pos_count)
			return -1;
	try {
		const size_t m = 3 * (size_t)tri_count;
		size_t cap = 16;
		while (cap < 2 * m + 16)
			cap <<= 1;
		std::vector<int64_t> key(cap);
		std::vector<int32_t> count(cap, 0);
		std::vector<size_t> slot_of(m);
		const size_t mask = cap - 1;
		for (int32_t t = 0; t < tri_count; t++)
			for (int c = 0; c < 3; c++) {
				const int64_t a = corner_pos[3 * (size_t)t + c], b = corner_pos[3 * (size_t)t + (c + 1) % 3];
				const int64_t k = std::min(a, b) * pos_count + std::max(a, b);
				const uint64_t u = (uint64_t)k;
				size_t h = (size_t)((u ^ (u >> 31)) * 0x9E3779B97F4A7C15ull) & mask;
				while (count[h] && key[h] != k)
					h = (h + 1) & mask;
				key[h] = k;
				count[h]++;
				slot_of[3 * (size_t)t + c] = h;
			}
		for (size_t i = 0; i < m; i++)
			out_open[i] = count[slot_of[i]] == 1;
		return 0;
	} catch (...) {
		return -1;
	}
}

// mesh_ops.relax_normals_on_marks after its corner groups: the numpy, step
// for step - Newell face normals summed in corner order (bincount's), row
// norms (x x + y y) + z z, the corner dots as einsum('ij,ij->i') sums three
// columns, (0 + 2) + 1 (measured, numpy 1.24 and 2.3), acos as numpy's, each
// pass's deltas added for every corner's own group first, then for the next
// corner's (np.r_[ga, gb]). group: root per corner (union_pairs'). out: the
// corner normals, float32, nl x 3. Returns 0 or -1.
static double dot_einsum(const double *a, const double *b)
{
	return (a[0] * b[0] + a[2] * b[2]) + a[1] * b[1];
}

static double row_norm(const double *a)
{
	return std::sqrt((a[0] * a[0] + a[1] * a[1]) + a[2] * a[2]);
}

LODGEN_API int lodgen_tools_relax_normals(int32_t nl, int32_t nf, int32_t nv, const double *co,
                                          const int32_t *lv, const int32_t *nxt, const int32_t *prv,
                                          const int32_t *face, const int32_t *group, double smoothing,
                                          int32_t passes, float *out)
{
	if (nl < 0 || nf < 0 || nv < 0 || (nl && (!co || !lv || !nxt || !prv || !face || !group || !out)))
		return -1;
	if (nl && (!in_range(lv, nl, 0, nv) || !in_range(nxt, nl, 0, nl) || !in_range(prv, nl, 0, nl)
	           || !in_range(face, nl, 0, nf) || !in_range(group, nl, 0, nl)))
		return -1;
	try {
		std::vector<double> fn(3 * (size_t)nf, 0.0), fl(nf);
		for (int l = 0; l < nl; l++) {
			const double *p0 = co + 3 * (size_t)lv[l], *p1 = co + 3 * (size_t)lv[nxt[l]];
			double *f = &fn[3 * (size_t)face[l]];
			f[0] += (p0[1] - p1[1]) * (p0[2] + p1[2]);
			f[1] += (p0[2] - p1[2]) * (p0[0] + p1[0]);
			f[2] += (p0[0] - p1[0]) * (p0[1] + p1[1]);
		}
		for (int f = 0; f < nf; f++) {
			double *n = &fn[3 * (size_t)f];
			fl[f] = row_norm(n);
			const double m = std::max(fl[f], 1e-30);
			for (int k = 0; k < 3; k++)
				n[k] = n[k] / m;
		}
		std::vector<double> acc(3 * (size_t)nl, 0.0);
		for (int l = 0; l < nl; l++) {
			const double *c = co + 3 * (size_t)lv[l];
			const double *cn = co + 3 * (size_t)lv[nxt[l]], *cp = co + 3 * (size_t)lv[prv[l]];
			const double e1[3] = {cn[0] - c[0], cn[1] - c[1], cn[2] - c[2]};
			const double e2[3] = {cp[0] - c[0], cp[1] - c[1], cp[2] - c[2]};
			const double dpl = row_norm(e1) * row_norm(e2);
			const double cosa = dot_einsum(e1, e2) / std::max(dpl, 1e-30);
			double w = std::acos(std::min(std::max(cosa, -1.0), 1.0)) * dpl;
			if (fl[face[l]] <= 0.0)
				w = 0.0;
			const double *n = &fn[3 * (size_t)face[l]];
			double *a = &acc[3 * (size_t)group[l]];
			for (int k = 0; k < 3; k++)
				a[k] += n[k] * w;
		}
		std::vector<int32_t> roots;
		for (int r = 0; r < nl; r++)
			if (group[r] == r)
				roots.push_back(r);
		for (size_t i = 0; i < roots.size(); i++) {
			double *a = &acc[3 * (size_t)roots[i]];
			const double ln = row_norm(a);
			const double m = std::max(ln, 1e-30);
			for (int k = 0; k < 3; k++)
				a[k] = a[k] / m;
			if (ln <= 1e-30) {
				const double *n = &fn[3 * (size_t)face[roots[i]]];
				for (int k = 0; k < 3; k++)
					a[k] = n[k];
			}
		}
		std::vector<double> d(3 * (size_t)nl), delta(3 * (size_t)nl);
		std::vector<int32_t> cnt(nl);
		for (int pass = 0; pass < passes; pass++) {
			const double alpha = 0.5 * std::min(smoothing - pass, 1.0);
			for (int l = 0; l < nl; l++) {
				const double *na = &acc[3 * (size_t)group[l]], *nb = &acc[3 * (size_t)group[nxt[l]]];
				const double dp = dot_einsum(na, nb);
				const double wt = dp > 0.0 ? dp * dp : 0.0;
				for (int k = 0; k < 3; k++)
					d[3 * (size_t)l + k] = (nb[k] - na[k]) * wt;
			}
			std::fill(delta.begin(), delta.end(), 0.0);
			std::fill(cnt.begin(), cnt.end(), 0);
			for (int l = 0; l < nl; l++) {
				double *t = &delta[3 * (size_t)group[l]];
				for (int k = 0; k < 3; k++)
					t[k] += d[3 * (size_t)l + k];
				cnt[group[l]]++;
			}
			for (int l = 0; l < nl; l++) {
				double *t = &delta[3 * (size_t)group[nxt[l]]];
				for (int k = 0; k < 3; k++)
					t[k] += -d[3 * (size_t)l + k];
				cnt[group[nxt[l]]]++;
			}
			for (size_t i = 0; i < roots.size(); i++) {
				const int r = roots[i];
				if (cnt[r] <= 0)
					continue;
				const double s = alpha / (double)cnt[r];
				double v[3];
				for (int k = 0; k < 3; k++)
					v[k] = acc[3 * (size_t)r + k] + delta[3 * (size_t)r + k] * s;
				const double vl = row_norm(v);
				if (vl > 1e-30) {
					const double m = std::max(vl, 1e-30);
					for (int k = 0; k < 3; k++)
						acc[3 * (size_t)r + k] = v[k] / m;
				}
			}
		}
		for (int l = 0; l < nl; l++)
			for (int k = 0; k < 3; k++)
				out[3 * (size_t)l + k] = (float)acc[3 * (size_t)group[l] + k];
		return 0;
	} catch (...) {
		return -1;
	}
}

// np.argsort(key, kind='stable') for keys 0 .. key_count - 1, by counting:
// equal keys keep their order. Returns 0, -1 on a key out of range.
LODGEN_API int lodgen_tools_stable_order(int64_t n, const int64_t *key, int64_t key_count, int32_t *out_order)
{
	if (n < 0 || key_count < 0 || (n && (!key || !out_order)))
		return -1;
	try {
		std::vector<int64_t> at((size_t)key_count + 1, 0);
		for (int64_t i = 0; i < n; i++) {
			if (key[i] < 0 || key[i] >= key_count)
				return -1;
			at[(size_t)key[i] + 1]++;
		}
		for (int64_t k = 0; k < key_count; k++)
			at[(size_t)k + 1] += at[(size_t)k];
		for (int64_t i = 0; i < n; i++)
			out_order[at[(size_t)key[i]]++] = (int32_t)i;
		return 0;
	} catch (...) {
		return -1;
	}
}

// sharp_loops._search_bridge (and Smart Seams' fork) on the region it can
// reach, gathered by the Python: vertices within max_steps allowed (not hard,
// not barred) edges of the start. The heap holds (cost, steps, vertex, edge)
// with the global ids, the 1e-9 slack both ways, the arrival test on the
// flags, so the pops and the path are the Python's. _deviation as mathutils
// computes it: Vector subtraction in floats, length_squared and normalized()
// summing float products in doubles from the last component, angle() summing
// double products forward and taking saacos in floats (acosf; measured equal
// on real pairs) - pi (double) minus that; normalized() alone sums the
// products in doubles.
static bool mu_dir(const float *v, const float *other, float *out)
{
	const float d[3] = {other[0] - v[0], other[1] - v[1], other[2] - v[2]};
	double ls = 0.0;
	for (int k = 2; k >= 0; k--)
		ls += (double)(d[k] * d[k]);
	if (!(ls > 1e-18))
		return false;
	// normalized() sums the products in doubles (length_squared in floats: measured)
	double nd = 0.0;
	for (int k = 2; k >= 0; k--)
		nd += (double)d[k] * (double)d[k];
	if (nd > 1.0e-35) {
		const float root = (float)std::sqrt(nd);
		const float inv = 1.0f / root;
		for (int k = 0; k < 3; k++)
			out[k] = d[k] * inv;
	} else {
		out[0] = out[1] = out[2] = 0.0f;
	}
	return true;
}

static double mu_deviation(const float *v, const float *prev, const float *next)
{
	float a[3], b[3];
	if (!mu_dir(v, prev, a) || !mu_dir(v, next, b))
		return 3.141592653589793;
	double dot = 0.0, da = 0.0, db = 0.0;
	for (int k = 0; k < 3; k++) {
		da += (double)a[k] * (double)a[k];
		db += (double)b[k] * (double)b[k];
		dot += (double)a[k] * (double)b[k];
	}
	const float fac = (float)(dot / (std::sqrt(da) * std::sqrt(db)));
	// Blender's safe_acosf clamps then calls the platform's float acos,
	// including at -1. Apple's acosf(-1) is one float ULP below float(pi),
	// so substituting a pi constant disables the exact probe on both Macs.
	const double ang = (double)std::acos(std::min(std::max(fac, -1.0f), 1.0f));
	return 3.141592653589793 - ang;
}

// One bridge_gaps pass: what stays fixed over its searches - the graph
// (per vertex its edges and their far ends), positions (float32), the
// blocked edges (hard, barred), each edge's strength, per vertex the flags
// (1 anchor, 2 bridgeable) and the hard valence. Copied in; a handle.
struct BridgeCtx {
	std::vector<int32_t> start, edge, far;
	std::vector<float> co;
	std::vector<uint8_t> blocked, flags;
	std::vector<double> strength;
	std::vector<int32_t> deg;
};

LODGEN_API void *lodgen_tools_bridge_ctx(int32_t nv, int32_t ne, const int32_t *adj_start, const int32_t *adj_edge,
										 const int32_t *adj_far, const float *co, const uint8_t *blocked,
										 const double *strength, const uint8_t *flags, const int32_t *deg)
{
	if (nv <= 0 || ne < 0 || !adj_start || !co || !blocked || !strength || !flags || !deg)
		return 0;
	if (!offsets_ok(adj_start, nv) || (adj_start[nv] && (!adj_edge || !adj_far))
	    || !in_range(adj_edge, adj_start[nv], 0, ne) || !in_range(adj_far, adj_start[nv], 0, nv))
		return 0;
	try {
		std::unique_ptr<BridgeCtx> C(new BridgeCtx());   // freed if a copy throws
		C->start.assign(adj_start, adj_start + nv + 1);
		const size_t k = (size_t)adj_start[nv];
		C->edge.assign(adj_edge, adj_edge + k);
		C->far.assign(adj_far, adj_far + k);
		C->co.assign(co, co + 3 * (size_t)nv);
		C->blocked.assign(blocked, blocked + ne);
		C->strength.assign(strength, strength + ne);
		C->flags.assign(flags, flags + nv);
		C->deg.assign(deg, deg + nv);
		return C.release();
	} catch (...) {
		return 0;
	}
}

LODGEN_API void lodgen_tools_bridge_ctx_free(void *handle)
{
	delete (BridgeCtx *)handle;
}

// One search from start (reached by the hard edge in_edge, whose far end is
// in_other): near / avoid as vertex lists (flags 4 / 8 for this search only).
// out_path: up to path_cap edges, target first as the Python's walk. Returns
// 1 found, 0 none, -1 bad input or path_cap too small.
LODGEN_API int lodgen_tools_bridge_search(void *handle, int32_t start, int32_t in_edge, int32_t in_other,
										  int32_t near_count, const int32_t *near, int32_t avoid_count,
										  const int32_t *avoid, double max_turn, double ref, double turn_w,
										  double flat_w, int32_t max_steps, double big, int32_t path_cap,
										  int32_t *out_path, int32_t *out_len, double *out_cost,
										  int32_t *out_target)
{
	if (!handle || !out_path || !out_len || !out_cost || !out_target)
		return -1;
	BridgeCtx &C = *(BridgeCtx *)handle;
	const int nv = (int)C.flags.size();
	if (start < 0 || start >= nv || in_other < 0 || in_other >= nv || (near_count && !near) || (avoid_count && !avoid))
		return -1;
	for (int i = 0; i < near_count; i++)
		if (near[i] < 0 || near[i] >= nv)
			return -1;
	for (int i = 0; i < avoid_count; i++)
		if (avoid[i] < 0 || avoid[i] >= nv)
			return -1;
	for (int i = 0; i < near_count; i++)
		C.flags[near[i]] |= 4;
	for (int i = 0; i < avoid_count; i++)
		C.flags[avoid[i]] |= 8;
	int result = 0;
	try {
		struct State {
			double best;
			int64_t prev;
			int from;
		};
		std::unordered_map<int64_t, State> st;
		auto key_of = [](int v, int e) { return ((int64_t)v << 32) | (uint32_t)e; };
		typedef std::tuple<double, int, int, int> Item;   // cost, steps, vertex, edge (the Python's tuple)
		std::priority_queue<Item, std::vector<Item>, std::greater<Item> > heap;
		st[key_of(start, in_edge)] = State{0.0, -1, in_other};
		heap.push(Item(0.0, 0, start, in_edge));
		while (!heap.empty()) {
			const Item top = heap.top();
			heap.pop();
			const double cost = std::get<0>(top);
			const int steps = std::get<1>(top), v = std::get<2>(top), ei = std::get<3>(top);
			const int64_t key = key_of(v, ei);
			std::unordered_map<int64_t, State>::iterator it = st.find(key);
			if (cost > (it == st.end() ? big : it->second.best) + 1e-9)
				continue;
			const uint8_t fl = C.flags[v];
			if (steps > 0 && v != start && !(fl & 8)
				&& ((fl & 1) || ((fl & 2) && (C.deg[v] == 1 || !(fl & 4))))) {
				int n = 0;
				int64_t walk = key;
				result = 1;
				while (true) {
					std::unordered_map<int64_t, State>::iterator w = st.find(walk);
					if (w == st.end() || w->second.prev < 0)
						break;
					if (n >= path_cap) {
						result = -1;
						break;
					}
					out_path[n++] = (int32_t)(uint32_t)(walk & 0xffffffff);
					walk = w->second.prev;
				}
				*out_len = n;
				*out_cost = cost;
				*out_target = v;
				break;
			}
			if (steps >= max_steps)
				continue;
			const float *pv = &C.co[3 * (size_t)v];
			const float *pp = &C.co[3 * (size_t)(it == st.end() ? in_other : it->second.from)];
			for (int j = C.start[v]; j < C.start[v + 1]; j++) {
				const int o = C.edge[j];
				if (o == ei || C.blocked[o])
					continue;
				const int w = C.far[j];
				const double dev = mu_deviation(pv, pp, &C.co[3 * (size_t)w]);
				if (dev > max_turn)
					continue;
				const double step = (1.0 + turn_w * (dev / max_turn))
									+ flat_w * (1.0 - std::min(C.strength[o] / ref, 1.0));
				const int64_t nk = key_of(w, o);
				const double ncost = cost + step;
				std::unordered_map<int64_t, State>::iterator nt = st.find(nk);
				if (ncost < (nt == st.end() ? big : nt->second.best) - 1e-9) {
					st[nk] = State{ncost, key, v};
					heap.push(Item(ncost, steps + 1, w, o));
				}
			}
		}
	} catch (...) {
		result = -1;
	}
	for (int i = 0; i < near_count; i++)
		C.flags[near[i]] &= (uint8_t)~4;
	for (int i = 0; i < avoid_count; i++)
		C.flags[avoid[i]] &= (uint8_t)~8;
	return result;
}

// smart_seams.vertex_visibility: per vertex, the share of rays over its
// normal's hemisphere that leave the model, cast as the Python casts them
// through mathutils: origin v.co + n * eps and n . d in Vector's floats
// (dot: float products summed in doubles), the direction through
// ray_cast's normalize_v3, any triangle met by the watertight test - so the
// Python and the library read the same visibility. co / nrm: vertex_count
// x 3 (bmesh's floats, its normals after normal_update); tri: tri_count x 3
// (FromBMesh's loop triangles); dirs: dir_count x 3 (_sphere_dirs' Vectors).
// out_vis: 1 - blocked / counted, 1.0 for a vertex with no normal or no
// ray. Returns 0, or -1 on bad input.
LODGEN_API int lodgen_tools_visibility(int32_t vertex_count, const double *co, const double *nrm,
															   int32_t tri_count, const int32_t *tri,
															   int32_t dir_count, const double *dirs, double eps,
															   double *out_vis)
{
	if (vertex_count < 0 || tri_count < 0 || dir_count < 0 || !co || !nrm || !out_vis
	    || (tri_count && !tri) || (dir_count && !dirs))
		return -1;
	if (!in_range(tri, 3 * (int64_t)tri_count, 0, vertex_count))
		return -1;
	try {
		Tree T;
		T.co.assign(co, co + 3 * (size_t)vertex_count);
		T.cof.resize(T.co.size());
		for (size_t i = 0; i < T.co.size(); i++)
			T.cof[i] = (float)T.co[i];
		T.tri.assign(tri, tri + 3 * (size_t)tri_count);
		fast_build(T);
		std::vector<float> df(3 * (size_t)dir_count);
		std::vector<double> dd(3 * (size_t)dir_count);
		std::vector<Precalc> pre(dir_count);
		for (int k = 0; k < dir_count; k++) {
			float *f = &df[3 * (size_t)k];
			for (int a = 0; a < 3; a++)
				f[a] = (float)dirs[3 * (size_t)k + a];
			// ray_cast's normalize_v3: floats, x 1 / length
			float n[3] = {f[0], f[1], f[2]};
			const float l2 = n[0] * n[0] + n[1] * n[1] + n[2] * n[2];
			if (l2 > 1.0e-35f) {
				const float inv = 1.0f / std::sqrt(l2);
				for (int a = 0; a < 3; a++)
					n[a] *= inv;
			} else {
				n[0] = n[1] = n[2] = 0.0f;
			}
			pre[k] = precalc(n);
			for (int a = 0; a < 3; a++)
				dd[3 * (size_t)k + a] = (double)n[a];
		}
		const float ef = (float)eps;
		for (int v = 0; v < vertex_count; v++) {
			out_vis[v] = 1.0;
			const float n[3] = {(float)nrm[3 * (size_t)v], (float)nrm[3 * (size_t)v + 1], (float)nrm[3 * (size_t)v + 2]};
			if (mu_dot3(n, n) < 1e-12)
				continue;
			float of[3];
			for (int a = 0; a < 3; a++)
				of[a] = (float)co[3 * (size_t)v + a] + n[a] * ef;
			const double od[3] = {(double)of[0], (double)of[1], (double)of[2]};
			int tested = 0, hit = 0;
			for (int k = 0; k < dir_count; k++) {
				if (mu_dot3(n, &df[3 * (size_t)k]) <= 0.15)
					continue;
				tested++;
				if (any_hit(T, od, of, &dd[3 * (size_t)k], pre[k]))
					hit++;
			}
			if (tested)
				out_vis[v] = 1.0 - (double)hit / (double)tested;
		}
		return 0;
	} catch (...) {
		return -1;
	}
}

// The bridge search's turn alone, for the self-check (native_probe.py): per
// triple (prev, v, next) of float32 points, _deviation as mathutils gives it.
// Returns 0 or -1.
LODGEN_API int lodgen_tools_mu_turn(int32_t count, const float *prev, const float *v, const float *next,
                                    double *out)
{
	if (count < 0 || (count && (!prev || !v || !next || !out)))
		return -1;
	for (int i = 0; i < count; i++)
		out[i] = mu_deviation(v + 3 * (size_t)i, prev + 3 * (size_t)i, next + 3 * (size_t)i);
	return 0;
}

// shadow_proxy._raster. Each triangle (pixel units, xy[t][corner][x|y]) is
// tested over the same square numpy walks - side = 4, 8, 16 ... the first
// power of two not under its box's larger extent, from its box's floor
// corner - clipped to the image, which only drops pixels numpy rejects too.
// Barycentrics in numpy's operation order; with uv, the triangle's alpha map
// (aid < 0: opaque) is read at (v % 1, u % 1) the way Python's float % and
// numpy's floor do it, and compared in float as numpy compares a float32
// array with a Python float. Writes up to capacity (triangle, pixel) pairs,
// returns how many there are (more than capacity: call again), -1 on bad
// input.
namespace {

inline double py_mod1(double x)
{
	double r = std::fmod(x, 1.0);
	if (r != 0.0) {
		if (r < 0.0)
			r += 1.0;
	} else {
		r = 0.0;
	}
	return r;
}

inline int64_t wrap_index(double m, int32_t n)
{
	double f = std::floor(m * (double)n);
	if (!std::isfinite(f))
		return 0;
	int64_t i = (int64_t)f % (int64_t)n;
	return i < 0 ? i + n : i;
}

}  // namespace

LODGEN_API int64_t lodgen_tools_raster(int32_t tri_count, const double *xy, int32_t width, int32_t height,
                                       const double *uv, const int32_t *aid, int32_t map_count,
                                       const float *alpha, const int64_t *map_offset,
                                       const int32_t *map_width, const int32_t *map_height,
                                       const double *threshold, int64_t capacity, int32_t *out_tri,
                                       int32_t *out_pixel)
{
	if (tri_count < 0 || width < 0 || height < 0 || capacity < 0 || (tri_count && !xy)
	    || (capacity && (!out_tri || !out_pixel)) || (int64_t)width * (int64_t)height > INT32_MAX)
		return -1;
	if (uv && (!aid || map_count < 0 || (map_count && (!alpha || !map_offset || !map_width
	                                                  || !map_height || !threshold))))
		return -1;
	int64_t count = 0;
	for (int32_t t = 0; t < tri_count; t++) {
		const double *c = xy + 6 * (size_t)t;
		const double x0 = c[0], y0 = c[1], x1 = c[2], y1 = c[3], x2 = c[4], y2 = c[5];
		const double den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2);
		if (!(std::fabs(den) > 1e-12))
			continue;
		const int64_t lox = (int64_t)std::floor(std::min(std::min(x0, x1), x2));
		const int64_t loy = (int64_t)std::floor(std::min(std::min(y0, y1), y2));
		const int64_t hix = (int64_t)std::ceil(std::max(std::max(x0, x1), x2));
		const int64_t hiy = (int64_t)std::ceil(std::max(std::max(y0, y1), y2));
		int64_t size = std::max(hix - lox, hiy - loy);
		if (size < 1)
			size = 1;
		int64_t side = 4;
		while (side < size)
			side *= 2;
		const int64_t ox0 = std::max<int64_t>(0, -lox), ox1 = std::min<int64_t>(side, (int64_t)width - lox);
		const int64_t oy0 = std::max<int64_t>(0, -loy), oy1 = std::min<int64_t>(side, (int64_t)height - loy);
		const double a = y1 - y2, b = x2 - x1, e = y2 - y0, f = x0 - x2;
		int32_t map = -1;
		if (uv) {
			map = aid[t];
			if (map >= map_count)
				return -1;
		}
		const double *tu = uv ? uv + 6 * (size_t)t : nullptr;
		for (int64_t oy = oy0; oy < oy1; oy++) {
			const double py = (double)(loy + oy) + 0.5;
			for (int64_t ox = ox0; ox < ox1; ox++) {
				const double px = (double)(lox + ox) + 0.5;
				const double w0 = (a * (px - x2) + b * (py - y2)) / den;
				const double w1 = (e * (px - x2) + f * (py - y2)) / den;
				const double w2 = 1.0 - w0 - w1;
				if (!(w0 >= 0 && w1 >= 0 && w2 >= 0))
					continue;
				if (map >= 0) {
					const double u = w0 * tu[0] + w1 * tu[2] + w2 * tu[4];
					const double v = w0 * tu[1] + w1 * tu[3] + w2 * tu[5];
					const int32_t aw = map_width[map], ah = map_height[map];
					if (aw <= 0 || ah <= 0)
						return -1;
					const int64_t row = wrap_index(py_mod1(v), ah), col = wrap_index(py_mod1(u), aw);
					if (!(alpha[map_offset[map] + row * aw + col] >= (float)threshold[map]))
						continue;
				}
				if (count < capacity) {
					out_tri[count] = t;
					out_pixel[count] = (int32_t)((loy + oy) * width + (lox + ox));
				}
				count++;
			}
		}
	}
	return count;
}

// Auto Dilate needs the union of alpha-tested pixels. Once any triangle has
// covered a pixel, later triangles cannot change it. mask starts at zero.
LODGEN_API int32_t lodgen_tools_silhouette_mask(int32_t tri_count, const double *xy, int32_t width, int32_t height,
                                                const double *uv, const int32_t *aid, int32_t map_count,
                                                const float *alpha, int64_t alpha_count, const int64_t *map_offset,
                                                const int32_t *map_width, const int32_t *map_height,
                                                const double *threshold, uint8_t *mask)
{
	if (tri_count < 0 || width <= 0 || height <= 0 || !mask || (tri_count && (!xy || !uv || !aid))
	    || map_count < 0 || alpha_count < 0 || (map_count && (!alpha || !map_offset || !map_width
	                                                        || !map_height || !threshold)))
		return -1;
	for (int32_t m = 0; m < map_count; ++m) {
		if (map_width[m] <= 0 || map_height[m] <= 0 || map_offset[m] < 0
		    || map_offset[m] > alpha_count - (int64_t)map_width[m] * map_height[m])
			return -1;
	}
	for (int32_t t = 0; t < tri_count; ++t) {
		const int32_t m = aid[t];
		if (m >= map_count)
			return -1;
		const double *p = xy + (size_t)t * 6, *tex = uv + (size_t)t * 6;
		const double x0 = p[0], y0 = p[1], x1 = p[2], y1 = p[3], x2 = p[4], y2 = p[5];
		const double a = y1 - y2, b = x2 - x1, c = y2 - y0, d = x0 - x2;
		const double den = a * (x0 - x2) + b * (y0 - y2);
		if (!std::isfinite(den) || !(std::fabs(den) > 1e-12))
			continue;
		// Clip in floating point before converting off-screen bounds to integers.
		const auto bound = [](double x, int32_t limit) {
			return (int32_t)std::max(0.0, std::min(x, (double)limit));
		};
		const int32_t xmin = bound(std::floor(std::min({x0, x1, x2})), width);
		const int32_t xmax = bound(std::ceil(std::max({x0, x1, x2})), width);
		const int32_t ymin = bound(std::floor(std::min({y0, y1, y2})), height);
		const int32_t ymax = bound(std::ceil(std::max({y0, y1, y2})), height);
		for (int32_t y = ymin; y < ymax; ++y) {
			uint8_t *row = mask + (size_t)y * width;
			for (int32_t x = xmin; x < xmax; ++x) {
				if (row[x])
					continue;
				const double dx = (x + 0.5) - x2, dy = (y + 0.5) - y2;
				const double w0 = (a * dx + b * dy) / den, w1 = (c * dx + d * dy) / den;
				const double w2 = 1.0 - w0 - w1;
				if (!(w0 >= 0 && w1 >= 0 && w2 >= 0))
					continue;
				if (m >= 0) {
					const double u = w0 * tex[0] + w1 * tex[2] + w2 * tex[4];
					const double v = w0 * tex[1] + w1 * tex[3] + w2 * tex[5];
					const int64_t i = wrap_index(py_mod1(v), map_height[m]) * map_width[m]
					                  + wrap_index(py_mod1(u), map_width[m]);
					if (!(alpha[map_offset[m] + i] >= (float)threshold[m]))
						continue;
				}
				row[x] = 1;
			}
		}
	}
	return 0;
}

// shadow_proxy._pairs: the hits of one sun direction (owner, pixel), pixels
// marked in skip left out, each pair once. Grouped by owner with a count,
// then a stamp per pixel - no sort. Output owner by owner, pixels in the
// order met (the caller needs the set, not an order). Returns the pair count
// (never above the hits kept, so count is always room enough), -1 on bad
// input.
LODGEN_API int64_t lodgen_tools_owner_pairs(int64_t count, const int32_t *owner, const int32_t *pixel,
                                            int32_t owner_count, int32_t pixel_count, const uint8_t *skip,
                                            int64_t capacity, int32_t *out_owner, int32_t *out_pixel)
{
	if (count < 0 || owner_count < 0 || pixel_count < 0 || capacity < 0
	    || (count && (!owner || !pixel)) || (capacity && (!out_owner || !out_pixel)))
		return -1;
	std::vector<int64_t> start((size_t)owner_count + 1, 0);
	for (int64_t i = 0; i < count; i++) {
		const int32_t o = owner[i], p = pixel[i];
		if (o < 0 || o >= owner_count || p < 0 || p >= pixel_count)
			return -1;
		if (skip && skip[p])
			continue;
		start[(size_t)o + 1]++;
	}
	for (int32_t o = 0; o < owner_count; o++)
		start[(size_t)o + 1] += start[(size_t)o];
	std::vector<int32_t> bucket((size_t)start[(size_t)owner_count]);
	std::vector<int64_t> fill(start.begin(), start.end() - 1);
	for (int64_t i = 0; i < count; i++) {
		const int32_t p = pixel[i];
		if (skip && skip[p])
			continue;
		bucket[(size_t)fill[(size_t)owner[i]]++] = p;
	}
	std::vector<int32_t> stamp((size_t)pixel_count, -1);
	int64_t out = 0;
	for (int32_t o = 0; o < owner_count; o++) {
		for (int64_t k = start[(size_t)o]; k < start[(size_t)o + 1]; k++) {
			const int32_t p = bucket[(size_t)k];
			if (stamp[(size_t)p] == o)
				continue;
			stamp[(size_t)p] = o;
			if (out < capacity) {
				out_owner[out] = o;
				out_pixel[out] = p;
			}
			out++;
		}
	}
	return out;
}

// shadow_proxy._greedy, step for step: owners (cards, branches) picked by
// new elements per cost - cost floored at 1, none: 1 - until share of the
// distinct elements is covered; a lazy heap ordered as Python's tuples
// (-gain, owner), an owner put back while the next one's gain beats its own
// by more than 1e-12. An owner's elements counted as listed (repeats twice,
// as the numpy sum does). Writes the owners picked and the share covered
// after each; returns how many, -1 on bad input. elem_space: every element
// id is below it.
namespace {

struct CoverEntry {
	double key;
	int32_t owner;
};

struct CoverAfter {
	bool operator()(const CoverEntry &a, const CoverEntry &b) const
	{
		return a.key > b.key || (a.key == b.key && a.owner > b.owner);
	}
};

}  // namespace

LODGEN_API int32_t lodgen_tools_greedy_cover(int64_t pair_count, const int32_t *owner, const int64_t *elem,
                                             int32_t owner_count, const double *cost, double share,
                                             int64_t elem_space, int32_t *out_picked, double *out_cum)
{
	if (pair_count < 0 || owner_count < 0 || elem_space < 0 || (pair_count && (!owner || !elem))
	    || (owner_count && (!out_picked || !out_cum)))
		return -1;
	if (!pair_count)
		return 0;
	std::vector<uint64_t> seen((size_t)((elem_space + 63) / 64), 0), covered(seen.size(), 0);
	std::vector<int64_t> start((size_t)owner_count + 1, 0);
	int64_t n = 0;
	for (int64_t i = 0; i < pair_count; i++) {
		const int32_t o = owner[i];
		const int64_t e = elem[i];
		if (o < 0 || o >= owner_count || e < 0 || e >= elem_space)
			return -1;
		start[(size_t)o + 1]++;
		uint64_t &w = seen[(size_t)(e >> 6)];
		const uint64_t bit = (uint64_t)1 << (e & 63);
		if (!(w & bit)) {
			w |= bit;
			n++;
		}
	}
	for (int32_t o = 0; o < owner_count; o++)
		start[(size_t)o + 1] += start[(size_t)o];
	std::vector<int64_t> list((size_t)pair_count);
	std::vector<int64_t> fill(start.begin(), start.end() - 1);
	for (int64_t i = 0; i < pair_count; i++)
		list[(size_t)fill[(size_t)owner[i]]++] = elem[i];
	std::vector<double> c((size_t)owner_count, 1.0);
	if (cost)
		for (int32_t o = 0; o < owner_count; o++)
			c[(size_t)o] = std::max(cost[o], 1.0);
	std::priority_queue<CoverEntry, std::vector<CoverEntry>, CoverAfter> heap;
	for (int32_t o = 0; o < owner_count; o++) {
		const int64_t len = start[(size_t)o + 1] - start[(size_t)o];
		if (len > 0)
			heap.push({(double)(-len) / c[(size_t)o], o});
	}
	int32_t picked = 0;
	int64_t total = 0;
	const double goal = share * (double)n;
	while (!heap.empty() && (double)total < goal) {
		const CoverEntry top = heap.top();
		heap.pop();
		const int32_t o = top.owner;
		int64_t real = 0;
		for (int64_t k = start[(size_t)o]; k < start[(size_t)o + 1]; k++) {
			const int64_t e = list[(size_t)k];
			if (!(covered[(size_t)(e >> 6)] & ((uint64_t)1 << (e & 63))))
				real++;
		}
		if (real == 0)
			continue;
		if (!heap.empty() && -heap.top().key > (double)real / c[(size_t)o] + 1e-12) {
			heap.push({(double)(-real) / c[(size_t)o], o});
			continue;
		}
		for (int64_t k = start[(size_t)o]; k < start[(size_t)o + 1]; k++) {
			const int64_t e = list[(size_t)k];
			covered[(size_t)(e >> 6)] |= (uint64_t)1 << (e & 63);
		}
		total += real;
		out_picked[picked] = o;
		out_cum[picked] = (double)total / (double)n;
		picked++;
	}
	return picked;
}
