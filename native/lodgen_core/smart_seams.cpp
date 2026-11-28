// SimplyFive Pro: Smart Seams' disk cuts (smart_seams.cut_regions) in C++.
// A line-for-line port of the Python, which stays as the fallback and the
// reference: the same walk orders, tie-breaks and left-to-right sums, so
// both cut the same edges (sandbox/SF_Remesh/native_cuts.py compares them).
// Python names are kept on purpose: change one side, change the other.
//
// Declared in lodgen_core.h, built into lodgen_core with the other files; no
// xatlas here. Doubles only and no FMA contraction (-ffp-contract=off,
// /fp:precise): a fused multiply-add rounds differently from Python.

#include <stdint.h>
#include <algorithm>
#include <functional>
#include <new>
#include <queue>
#include <utility>
#include <cmath>
#include <vector>

#include "lodgen_core.h"

namespace {

const double PI = 3.141592653589793;   // math.pi
const double EPS = 1e-12;              // Dijkstra's slack, as in the Python

struct Need {};                        // the cost is asked for and not given yet
struct BadInput {};                    // topology that does not agree with itself

struct Mesh {
	int V, E, F;
	const int32_t *ev;                 // 2 per edge
	const int32_t *fs;                 // F + 1: corners of face f are fs[f]..fs[f+1]
	const int32_t *cv, *ce;            // per corner: vertex, edge (bmesh loop order)
	const double *ca;                  // per corner: l.calc_angle()
	const int32_t *efs;                // E + 1: faces of edge e are ef[efs[e]..efs[e+1]]
	const int32_t *ef;                 // e.link_faces order
	const double *len;                 // e.calc_length()
	const double *cost;                // _cut_cost, or null until asked
	int nef(int e) const { return efs[e + 1] - efs[e]; }
};

struct Params {
	double diag, hole_span, stretch_curv, split_apart, split_share, big;
	int stretch_splits, min_piece, split_seeds;
};

typedef std::vector<int> Ints;

struct Work {
	const Mesh &m;
	const Params &p;
	std::vector<uint8_t> seam, hole, cut;
	Ints canon;                        // per corner: first corner of its face on the same vertex
	Ints fin;                          // per face: stamp of the region it is inside
	int fin_stamp;
	Ints fmark;                        // per face: flood stamps
	int fmark_stamp;
	Ints emark;                        // per edge: edge-set stamps
	int emark_stamp;
	Ints ikey, ikey_at;                // per edge: interior key in the region of stamp ikey_at
	Ints cnode;                        // per corner: node in the current region
	Ints uf, rid, rid_at;              // per corner: union-find, node id of a root (stamped)
	Ints flocal;                       // per face: its place in the region a genus cut reads

	Work(const Mesh &mesh, const Params &prm)
		: m(mesh), p(prm), seam(mesh.E, 0), hole(mesh.E, 0), cut(mesh.E, 0),
		  canon(mesh.fs[mesh.F]), fin(mesh.F, 0), fin_stamp(0), fmark(mesh.F, 0),
		  fmark_stamp(0), emark(mesh.E, 0), emark_stamp(0), ikey(mesh.E, -1),
		  ikey_at(mesh.E, 0), cnode(mesh.fs[mesh.F], -1), uf(mesh.fs[mesh.F]),
		  rid(mesh.fs[mesh.F], -1), rid_at(mesh.fs[mesh.F], 0), flocal(mesh.F, -1)
	{
		for (int f = 0; f < m.F; f++)
			for (int c = m.fs[f]; c < m.fs[f + 1]; c++) {
				canon[c] = c;
				for (int d = m.fs[f]; d < c; d++)
					if (m.cv[d] == m.cv[c]) {
						canon[c] = d;
						break;
					}
			}
	}

	int corner_of(int f, int v) const
	{
		for (int c = m.fs[f]; c < m.fs[f + 1]; c++)
			if (m.cv[c] == v)
				return c;
		// an edge's face without that vertex: refused, never cnode[-1]
		throw BadInput();
	}
	int node(int f, int v) const { return cnode[corner_of(f, v)]; }
	int new_fmark() { return ++fmark_stamp; }
	int new_emark() { return ++emark_stamp; }
};

// ------------------------------------------------------------------ _Region

struct Region {
	Ints faces;
	int stamp;                         // fin[f] == stamp: f is inside
	Ints interior;                     // edge per interior key, sorted
	std::vector<std::pair<int, int> > rim;   // (edge, face): border keys, then hole keys, each sorted
	int ni, nb, nh, K;
	Ints ka, kb;                       // ends per key
	int n_nodes;
	std::vector<char> hole_node, bnode, open, every, all_interior;
	Ints adj_start, adj_key, adj_to;
	Ints comp_of;                      // per key, -1 for interior keys
	std::vector<Ints> comps, loops;
	int genus;
	int first_node;                    // next(iter(reg.adj))
	Ints defect_order;                 // defects() insertion order
	std::vector<double> defect;        // per node, 0 where defects() has none
	double defect_total;

	int edge(int k) const { return k < ni ? interior[k] : rim[k - ni].first; }
	bool is_border(int k) const { return k >= ni && k < ni + nb; }
	bool is_disk() const { return genus == 0 && loops.size() == 1; }
};

using lodgen::uf_find;

template <class T>
void sort_unique(std::vector<T> &v)
{
	std::sort(v.begin(), v.end());
	v.erase(std::unique(v.begin(), v.end()), v.end());
}

void build_region(Work &w, const Ints &faces, Region &r)
{
	const Mesh &m = w.m;
	r.faces = faces;
	r.stamp = ++w.fin_stamp;
	for (size_t i = 0; i < faces.size(); i++)
		w.fin[faces[i]] = r.stamp;
	Ints interior;
	std::vector<std::pair<int, int> > border, hole, hole_fv;
	for (size_t i = 0; i < faces.size(); i++) {
		const int f = faces[i];
		for (int c = m.fs[f]; c < m.fs[f + 1]; c++) {
			const int e = m.ce[c];
			if (w.hole[e]) {
				hole.push_back(std::make_pair(e, f));
				hole_fv.push_back(std::make_pair(f, m.ev[2 * e]));
				hole_fv.push_back(std::make_pair(f, m.ev[2 * e + 1]));
				continue;
			}
			int other = 0;
			for (int j = m.efs[e]; j < m.efs[e + 1]; j++)
				if (m.ef[j] != f && w.fin[m.ef[j]] == r.stamp)
					other++;
			if (w.seam[e] || other != 1 || m.nef(e) != 2)
				border.push_back(std::make_pair(e, f));
			else
				interior.push_back(e);
		}
	}
	sort_unique(interior);
	sort_unique(border);
	sort_unique(hole);

	// fans: corners joined across interior edges
	for (size_t i = 0; i < faces.size(); i++)
		for (int c = m.fs[faces[i]]; c < m.fs[faces[i] + 1]; c++)
			w.uf[c] = c;
	for (size_t i = 0; i < interior.size(); i++) {
		const int e = interior[i];
		const int f = m.ef[m.efs[e]], g = m.ef[m.efs[e] + 1];
		for (int s = 0; s < 2; s++) {
			const int v = m.ev[2 * e + s];
			const int a = uf_find(w.uf, w.canon[w.corner_of(f, v)]);
			const int b = uf_find(w.uf, w.canon[w.corner_of(g, v)]);
			if (a != b)
				w.uf[a] = b;
		}
	}
	int ids = 0;
	for (size_t i = 0; i < faces.size(); i++)
		for (int c = m.fs[faces[i]]; c < m.fs[faces[i] + 1]; c++) {
			const int root = uf_find(w.uf, w.canon[c]);
			if (w.rid_at[root] != r.stamp) {
				w.rid_at[root] = r.stamp;
				w.rid[root] = ids++;
			}
			w.cnode[c] = w.rid[root];
		}
	r.n_nodes = ids;

	r.interior.swap(interior);
	r.ni = (int)r.interior.size();
	r.nb = (int)border.size();
	r.nh = (int)hole.size();
	r.K = r.ni + r.nb + r.nh;
	r.rim.clear();
	r.rim.insert(r.rim.end(), border.begin(), border.end());
	r.rim.insert(r.rim.end(), hole.begin(), hole.end());
	r.ka.assign(r.K, 0);
	r.kb.assign(r.K, 0);
	for (int k = 0; k < r.ni; k++) {
		const int e = r.interior[k];
		const int f0 = m.ef[m.efs[e]];
		r.ka[k] = w.node(f0, m.ev[2 * e]);
		r.kb[k] = w.node(f0, m.ev[2 * e + 1]);
		w.ikey[e] = k;
		w.ikey_at[e] = r.stamp;
	}
	for (int k = r.ni; k < r.K; k++) {
		const int e = r.rim[k - r.ni].first, f = r.rim[k - r.ni].second;
		r.ka[k] = w.node(f, m.ev[2 * e]);
		r.kb[k] = w.node(f, m.ev[2 * e + 1]);
	}
	r.hole_node.assign(r.n_nodes, 0);
	for (size_t i = 0; i < hole_fv.size(); i++)
		r.hole_node[w.node(hole_fv[i].first, hole_fv[i].second)] = 1;

	// adjacency, in link order: interior, border, hole keys
	r.adj_start.assign(r.n_nodes + 1, 0);
	for (int k = 0; k < r.K; k++) {
		r.adj_start[r.ka[k] + 1]++;
		r.adj_start[r.kb[k] + 1]++;
	}
	for (int n = 0; n < r.n_nodes; n++)
		r.adj_start[n + 1] += r.adj_start[n];
	r.adj_key.assign(2 * r.K, 0);
	r.adj_to.assign(2 * r.K, 0);
	{
		Ints fill(r.adj_start.begin(), r.adj_start.end() - 1);
		for (int k = 0; k < r.K; k++) {
			int at = fill[r.ka[k]]++;
			r.adj_key[at] = k;
			r.adj_to[at] = r.kb[k];
			at = fill[r.kb[k]]++;
			r.adj_key[at] = k;
			r.adj_to[at] = r.ka[k];
		}
	}
	r.first_node = r.K ? r.ka[0] : -1;

	r.open.assign(r.K, 0);
	r.all_interior.assign(r.K, 0);
	r.every.assign(r.K, 0);
	for (int k = 0; k < r.K; k++) {
		if (k < r.ni) {
			r.all_interior[k] = 1;
			r.open[k] = !r.hole_node[r.ka[k]] && !r.hole_node[r.kb[k]];
			r.every[k] = r.open[k];
		} else {
			r.every[k] = 1;
		}
	}

	// boundary curves: border and hole half-edges joined at their nodes
	Ints by_start(r.n_nodes + 1, 0);
	for (int k = r.ni; k < r.K; k++) {
		by_start[r.ka[k] + 1]++;
		by_start[r.kb[k] + 1]++;
	}
	for (int n = 0; n < r.n_nodes; n++)
		by_start[n + 1] += by_start[n];
	Ints by_key(by_start[r.n_nodes]);
	{
		Ints fill(by_start.begin(), by_start.end() - 1);
		for (int k = r.ni; k < r.K; k++) {
			by_key[fill[r.ka[k]]++] = k;
			by_key[fill[r.kb[k]]++] = k;
		}
	}
	r.comp_of.assign(r.K, -1);
	r.comps.clear();
	Ints stack;
	for (int k = r.ni; k < r.K; k++) {
		if (r.comp_of[k] != -1)
			continue;
		const int ci = (int)r.comps.size();
		r.comps.push_back(Ints());
		r.comp_of[k] = ci;
		stack.assign(1, k);
		while (!stack.empty()) {
			const int x = stack.back();
			stack.pop_back();
			r.comps[ci].push_back(x);
			const int ends[2] = {r.ka[x], r.kb[x]};
			for (int s = 0; s < 2; s++)
				for (int j = by_start[ends[s]]; j < by_start[ends[s] + 1]; j++) {
					const int y = by_key[j];
					if (r.comp_of[y] == -1) {
						r.comp_of[y] = ci;
						stack.push_back(y);
					}
				}
		}
	}
	const long chi = (long)r.n_nodes - r.K + (long)faces.size();
	const long g2 = 2 - (long)r.comps.size() - chi;
	r.genus = g2 > 0 ? (int)(g2 / 2) : 0;

	r.loops.clear();
	for (size_t ci = 0; ci < r.comps.size(); ci++) {
		const Ints &comp = r.comps[ci];
		Ints bk;
		bool outer = false;
		for (size_t i = 0; i < comp.size(); i++) {
			const int k = comp[i];
			if (!r.is_border(k))
				continue;
			bk.push_back(k);
			const int e = r.rim[k - r.ni].first, f = r.rim[k - r.ni].second;
			for (int j = m.efs[e]; j < m.efs[e + 1]; j++)
				if (m.ef[j] != f && w.fin[m.ef[j]] != r.stamp)
					outer = true;
		}
		if (!bk.empty() && (outer || bk.size() == comp.size()))
			r.loops.push_back(bk);
	}

	// boundary_nodes() and defects()
	r.bnode.assign(r.hole_node.begin(), r.hole_node.end());
	for (int k = r.ni; k < r.ni + r.nb; k++) {
		r.bnode[r.ka[k]] = 1;
		r.bnode[r.kb[k]] = 1;
	}
	std::vector<double> angle(r.n_nodes, 0.0);
	std::vector<char> seen(r.n_nodes, 0);
	Ints order;
	for (size_t i = 0; i < faces.size(); i++)
		for (int c = m.fs[faces[i]]; c < m.fs[faces[i] + 1]; c++) {
			const int n = w.cnode[c];
			if (!seen[n]) {
				seen[n] = 1;
				order.push_back(n);
				angle[n] = 0.0 + m.ca[c];
			} else {
				angle[n] = angle[n] + m.ca[c];
			}
		}
	r.defect.assign(r.n_nodes, 0.0);
	r.defect_order.clear();
	r.defect_total = 0.0;
	for (size_t i = 0; i < order.size(); i++) {
		const int n = order[i];
		if (r.bnode[n])
			continue;
		const double d = 2.0 * PI - angle[n];
		r.defect[n] = d < 0.0 ? -d : d;
		r.defect_order.push_back(n);
		r.defect_total += r.defect[n];
	}
}

// ----------------------------------------------------------------- dijkstra

struct Dij {
	std::vector<double> dist;
	Ints prev;
	Ints order;                        // dict insertion order
	std::vector<char> reached;
};

typedef std::pair<double, int> Item;
typedef std::priority_queue<Item, std::vector<Item>, std::greater<Item> > Heap;

void dijkstra(const Region &r, int src, const double *cost, const std::vector<char> &allowed,
              const std::vector<char> *sinks, double big, Dij &out)
{
	out.dist.assign(r.n_nodes, big);
	out.prev.assign(r.n_nodes, -1);
	out.reached.assign(r.n_nodes, 0);
	out.order.clear();
	out.dist[src] = 0.0;
	out.reached[src] = 1;
	out.order.push_back(src);
	Heap heap;
	heap.push(Item(0.0, src));
	while (!heap.empty()) {
		const Item top = heap.top();
		heap.pop();
		const double d = top.first;
		const int n = top.second;
		if (d > out.dist[n] + EPS)
			continue;
		if (sinks && (*sinks)[n] && n != src)
			continue;
		for (int j = r.adj_start[n]; j < r.adj_start[n + 1]; j++) {
			const int key = r.adj_key[j];
			if (!allowed[key])
				continue;
			const int mm = r.adj_to[j];
			const double nd = d + cost[r.edge(key)];
			if (nd < out.dist[mm] - EPS) {
				out.dist[mm] = nd;
				out.prev[mm] = key;
				if (!out.reached[mm]) {
					out.reached[mm] = 1;
					out.order.push_back(mm);
				}
				heap.push(Item(nd, mm));
			}
		}
	}
}

int farthest(const Dij &d)
{
	int best = d.order[0];
	for (size_t i = 1; i < d.order.size(); i++)
		if (d.dist[d.order[i]] > d.dist[best])
			best = d.order[i];
	return best;
}

void walk_path(const Region &r, const Ints &prev, int n, int src, Ints &out)
{
	out.clear();
	while (n != src) {
		const int key = prev[n];
		out.push_back(key);
		n = r.ka[key] == n ? r.kb[key] : r.ka[key];
	}
}

bool separating(Work &w, const Region &r, const Ints &edges)
{
	const Mesh &m = w.m;
	const int cut = w.new_emark();
	for (size_t i = 0; i < edges.size(); i++)
		w.emark[edges[i]] = cut;
	const int seen = w.new_fmark();
	const int start = r.faces[0];
	w.fmark[start] = seen;
	size_t count = 1;
	Ints stack(1, start);
	while (!stack.empty()) {
		const int f = stack.back();
		stack.pop_back();
		for (int c = m.fs[f]; c < m.fs[f + 1]; c++) {
			const int e = m.ce[c];
			if (w.emark[e] == cut || w.seam[e])
				continue;
			for (int j = m.efs[e]; j < m.efs[e + 1]; j++) {
				const int g = m.ef[j];
				if (w.fin[g] == r.stamp && w.fmark[g] != seen) {
					w.fmark[g] = seen;
					count++;
					stack.push_back(g);
				}
			}
		}
	}
	return count < r.faces.size();
}

// --------------------------------------------------------------- _join_loops

bool join_loops(Work &w, const Region &r, const double *cost, Ints &out)
{
	const int L = (int)r.loops.size();
	Ints par(L);
	for (int i = 0; i < L; i++)
		par[i] = i;
	out.clear();
	std::vector<std::pair<int, int> > joined;
	std::vector<char> in_joined(r.n_nodes, 0);
	Ints label, prev;
	std::vector<double> dist;
	Ints loop_mark(r.n_nodes, -1);
	for (int pass = 0; pass < 2; pass++) {
		const std::vector<char> &edges = pass == 0 ? r.open : r.all_interior;
		const bool rims = pass == 1;
		label.assign(r.n_nodes, -1);
		prev.assign(r.n_nodes, -1);
		dist.assign(r.n_nodes, w.p.big);
		std::vector<Item> start;
		for (size_t i = 0; i < joined.size(); i++) {
			label[joined[i].first] = joined[i].second;
			dist[joined[i].first] = 0.0;
			start.push_back(Item(0.0, joined[i].first));
		}
		for (int i = 0; i < L; i++) {
			const Ints &lp = r.loops[i];
			const int tag = pass * L + i;
			for (size_t j = 0; j < lp.size(); j++) {
				const int ends[2] = {r.ka[lp[j]], r.kb[lp[j]]};
				for (int s = 0; s < 2; s++) {
					const int n = ends[s];
					if (loop_mark[n] == tag)
						continue;
					loop_mark[n] = tag;
					if (!rims && r.hole_node[n])
						continue;
					if (label[n] != -1) {
						const int a = uf_find(par, label[n]), b = uf_find(par, i);
						if (a != b)
							par[a] = b;
						continue;
					}
					label[n] = i;
					dist[n] = 0.0;
					start.push_back(Item(0.0, n));
				}
			}
		}
		Heap heap(std::greater<Item>(), start);
		const size_t mark = out.size();
		while (!heap.empty()) {
			const Item top = heap.top();
			heap.pop();
			const double d = top.first;
			const int n = top.second;
			if (d > dist[n] + EPS)
				continue;
			for (int j = r.adj_start[n]; j < r.adj_start[n + 1]; j++) {
				const int key = r.adj_key[j];
				if (!edges[key])
					continue;
				const int mm = r.adj_to[j];
				const double nd = d + cost[r.edge(key)];
				if (nd < dist[mm] - EPS) {
					dist[mm] = nd;
					prev[mm] = key;
					label[mm] = label[n];
					heap.push(Item(nd, mm));
				}
			}
		}
		std::vector<Item> joints;
		for (int key = 0; key < r.K; key++) {
			if (!edges[key])
				continue;
			const int a = r.ka[key], b = r.kb[key];
			if (label[a] != -1 && label[b] != -1
			    && uf_find(par, label[a]) != uf_find(par, label[b]))
				joints.push_back(Item(dist[a] + cost[r.edge(key)] + dist[b], key));
		}
		std::sort(joints.begin(), joints.end());
		for (size_t i = 0; i < joints.size(); i++) {
			const int key = joints[i].second;
			const int a = r.ka[key], b = r.kb[key];
			const int ra = uf_find(par, label[a]), rb = uf_find(par, label[b]);
			if (ra == rb)
				continue;
			par[ra] = rb;
			out.push_back(key);
			const int ends[2] = {a, b};
			for (int s = 0; s < 2; s++) {
				int n = ends[s];
				while (prev[n] != -1) {
					const int k = prev[n];
					out.push_back(k);
					n = r.ka[k] == n ? r.kb[k] : r.ka[k];
				}
			}
		}
		int roots = 0;
		for (int i = 0; i < L; i++)
			if (uf_find(par, i) == i)
				roots++;
		if (roots == 1)
			break;
		for (size_t i = mark; i < out.size(); i++) {
			const int ends[2] = {r.ka[out[i]], r.kb[out[i]]};
			for (int s = 0; s < 2; s++) {
				const int n = ends[s];
				const int val = label[n] != -1 ? uf_find(par, label[n]) : 0;
				if (!in_joined[n]) {
					in_joined[n] = 1;
					joined.push_back(std::make_pair(n, val));
				}
			}
		}
	}
	return !out.empty();
}

// ----------------------------------------------------------------- _cut_once

// One cut, as edge indices; empty for None.
void cut_once(Work &w, const Region &r, Ints &out)
{
	const Mesh &m = w.m;
	out.clear();
	if (r.loops.size() >= 2) {
		Ints keys;
		if (!m.cost)
			throw Need();
		if (join_loops(w, r, m.cost, keys))
			for (size_t i = 0; i < keys.size(); i++)
				out.push_back(r.edge(keys[i]));
		return;
	}
	if (r.loops.empty()) {
		int k0 = -1;
		for (int k = 0; k < r.ni && k0 < 0; k++)
			if (r.open[k])
				k0 = k;
		if (k0 < 0)
			return;
		Dij d, da, db;
		dijkstra(r, r.ka[k0], m.len, r.open, 0, w.p.big, d);
		const int a = farthest(d);
		dijkstra(r, a, m.len, r.open, 0, w.p.big, da);
		const int b = farthest(da);
		if (b == a)
			return;
		dijkstra(r, b, m.len, r.open, 0, w.p.big, db);
		const int side = w.new_fmark();   // fmark: side + 1 near a, side + 2 near b
		w.fmark_stamp++;
		w.fmark_stamp++;
		for (size_t i = 0; i < r.faces.size(); i++) {
			const int f = r.faces[i];
			double sa = 0.0, sb = 0.0;
			for (int c = m.fs[f]; c < m.fs[f + 1]; c++)
				sa += da.dist[w.cnode[c]];
			for (int c = m.fs[f]; c < m.fs[f + 1]; c++)
				sb += db.dist[w.cnode[c]];
			w.fmark[f] = sa <= sb ? side + 1 : side + 2;
		}
		for (int k = 0; k < r.ni; k++) {
			if (!r.open[k])
				continue;
			const int e = r.interior[k];
			bool near_a = false, near_b = false;
			for (int j = m.efs[e]; j < m.efs[e + 1]; j++) {
				const int g = m.ef[j];
				if (w.fin[g] != r.stamp)
					continue;
				if (w.fmark[g] == side + 1)
					near_a = true;
				else if (w.fmark[g] == side + 2)
					near_b = true;
			}
			if (near_a && near_b)
				out.push_back(e);
		}
		return;
	}
	if (r.genus > 0) {
		if (!m.cost)
			throw Need();
		const int root = r.first_node;
		Dij d;
		dijkstra(r, root, m.cost, r.every, 0, w.p.big, d);
		std::vector<char> tree(r.K, 0);
		for (int n = 0; n < r.n_nodes; n++)
			if (d.prev[n] != -1)
				tree[d.prev[n]] = 1;
		// dual nodes: a face is its place in r.faces, boundary curve ci is
		// faces + ci - the region's size, not the mesh's, per cut
		const int nf = (int)r.faces.size();
		for (int i = 0; i < nf; i++)
			w.flocal[r.faces[i]] = i;
		Ints par(nf + r.comps.size());
		for (size_t i = 0; i < par.size(); i++)
			par[i] = (int)i;
		Ints rest;
		for (int k = 0; k < r.K; k++) {
			if (!r.every[k] || tree[k])
				continue;
			int a, b;
			if (k < r.ni) {
				const int e = r.interior[k];
				a = w.flocal[m.ef[m.efs[e]]];
				b = w.flocal[m.ef[m.efs[e] + 1]];
			} else {
				a = w.flocal[r.rim[k - r.ni].second];
				b = nf + r.comp_of[k];
			}
			const int ra = uf_find(par, a), rb = uf_find(par, b);
			if (ra != rb)
				par[ra] = rb;
			else
				rest.push_back(k);
		}
		bool have = false;
		double best_c = 0.0;
		Ints best, pa, pb, cycle, fresh;
		std::vector<int> in_a(r.K, -1), in_b(r.K, -1);
		for (size_t i = 0; i < rest.size(); i++) {
			const int key = rest[i];
			const int a = r.ka[key], b = r.kb[key];
			if (!d.reached[a] || !d.reached[b])
				continue;
			walk_path(r, d.prev, a, root, pa);
			walk_path(r, d.prev, b, root, pb);
			const int tag = (int)i;
			for (size_t j = 0; j < pa.size(); j++)
				in_a[pa[j]] = tag;
			for (size_t j = 0; j < pb.size(); j++)
				in_b[pb[j]] = tag;
			cycle.clear();
			for (size_t j = 0; j < pa.size(); j++)
				if (in_b[pa[j]] != tag)
					cycle.push_back(r.edge(pa[j]));
			for (size_t j = 0; j < pb.size(); j++)
				if (in_a[pb[j]] != tag)
					cycle.push_back(r.edge(pb[j]));
			cycle.push_back(r.edge(key));
			fresh.clear();
			for (size_t j = 0; j < cycle.size(); j++)
				if (!w.seam[cycle[j]] && !w.hole[cycle[j]])
					fresh.push_back(cycle[j]);
			if (fresh.empty() || separating(w, r, cycle))
				continue;
			double c = 0.0;
			for (size_t j = 0; j < fresh.size(); j++)
				c += m.cost[fresh[j]];
			if (!have || c < best_c) {
				have = true;
				best_c = c;
				best = fresh;
			}
		}
		if (have)
			out = best;
	}
}

// ------------------------------------------------------------- _split_once

void pieces(Work &w, const Region &r, int extra, std::vector<Ints> &parts, size_t limit)
{
	// blocked = seams | the edges stamped `extra`; stops past `limit` parts
	const Mesh &m = w.m;
	parts.clear();
	const int seen = w.new_fmark();
	Ints stack;
	for (size_t i = 0; i < r.faces.size(); i++) {
		const int s = r.faces[i];
		if (w.fmark[s] == seen)
			continue;
		if (parts.size() == limit) {
			parts.push_back(Ints());
			return;
		}
		w.fmark[s] = seen;
		parts.push_back(Ints());
		Ints &part = parts.back();
		stack.assign(1, s);
		while (!stack.empty()) {
			const int f = stack.back();
			stack.pop_back();
			part.push_back(f);
			for (int c = m.fs[f]; c < m.fs[f + 1]; c++) {
				const int e = m.ce[c];
				if (w.seam[e] || w.emark[e] == extra)
					continue;
				for (int j = m.efs[e]; j < m.efs[e + 1]; j++) {
					const int g = m.ef[j];
					if (w.fin[g] == r.stamp && w.fmark[g] != seen) {
						w.fmark[g] = seen;
						stack.push_back(g);
					}
				}
			}
		}
	}
}

// Faces on the smaller side of chord e, or false if it does not split.
bool small_side(Work &w, const Region &r, int ei, Ints &out)
{
	const Mesh &m = w.m;
	if (m.nef(ei) != 2)
		return false;
	const int sides[2] = {m.ef[m.efs[ei]], m.ef[m.efs[ei] + 1]};
	const int tag[2] = {w.new_fmark(), w.new_fmark()};
	Ints seen[2], stack[2];
	for (int k = 0; k < 2; k++) {
		w.fmark[sides[k]] = tag[k];
		seen[k].assign(1, sides[k]);
		stack[k].assign(1, sides[k]);
	}
	while (!stack[0].empty() && !stack[1].empty()) {
		for (int k = 0; k < 2; k++) {
			const int f = stack[k].back();
			stack[k].pop_back();
			for (int c = m.fs[f]; c < m.fs[f + 1]; c++) {
				const int ej = m.ce[c];
				if (ej == ei || w.seam[ej])
					continue;
				for (int j = m.efs[ej]; j < m.efs[ej + 1]; j++) {
					const int g = m.ef[j];
					if (w.fin[g] == r.stamp && w.fmark[g] != tag[k]) {
						if (w.fmark[g] == tag[1 - k])
							return false;
						w.fmark[g] = tag[k];
						seen[k].push_back(g);
						stack[k].push_back(g);
					}
				}
			}
		}
	}
	out = stack[0].empty() ? seen[0] : seen[1];
	return true;
}

void loop_order(const Region &r, const Ints &loop, Ints &order)
{
	const Ints &comp = r.comps[r.comp_of[loop[0]]];
	Ints local(r.n_nodes, -1), node_of;
	std::vector<Ints> nxt;
	for (size_t i = 0; i < comp.size(); i++) {
		const int ends[2] = {r.ka[comp[i]], r.kb[comp[i]]};
		for (int s = 0; s < 2; s++) {
			const int n = ends[s];
			if (local[n] < 0) {
				local[n] = (int)node_of.size();
				node_of.push_back(n);
				nxt.push_back(Ints());
			}
			nxt[local[n]].push_back(ends[1 - s]);
		}
	}
	int start = r.ka[comp[0]];
	for (size_t i = 0; i < node_of.size(); i++)
		if (nxt[i].size() == 1) {
			start = node_of[i];
			break;
		}
	order.assign(1, start);
	std::vector<char> seen(r.n_nodes, 0);
	seen[start] = 1;
	int prev = -1, cur = start;
	for (;;) {
		int next = -1;
		if (local[cur] >= 0) {
			const Ints &cand = nxt[local[cur]];
			for (size_t i = 0; i < cand.size(); i++)
				if (cand[i] != prev && !seen[cand[i]]) {
					next = cand[i];
					break;
				}
		}
		if (next < 0)
			break;
		prev = cur;
		cur = next;
		seen[cur] = 1;
		order.push_back(cur);
		if (order.size() > comp.size())
			break;
	}
}

void split_once(Work &w, const Region &r, Ints &out)
{
	const Mesh &m = w.m;
	const Params &p = w.p;
	out.clear();
	if (r.loops.size() != 1)
		return;
	Ints order;
	loop_order(r, r.loops[0], order);
	const int span = (int)order.size();
	if (span < 6)
		return;
	Ints pos(r.n_nodes, 0);
	for (int i = 0; i < span; i++)
		pos[order[i]] = i;
	const double total = r.defect_total;
	if (total <= 0.0)
		return;
	const int apart = std::max((int)(span * p.split_apart), 2);

	std::vector<Ints> cands;
	for (int k = 0; k < r.ni; k++)
		if (r.open[k] && r.bnode[r.ka[k]] && r.bnode[r.kb[k]])
			cands.push_back(Ints(1, r.interior[k]));
	Dij d;
	Ints keys;
	for (int i = 0; i < p.split_seeds; i++) {
		const int a = order[(int)((double)(i * span) / (double)p.split_seeds)];
		if (r.hole_node[a])
			continue;
		dijkstra(r, a, m.cost, r.open, &r.bnode, p.big, d);
		int b = -1;
		for (int j = 0; j < span; j++) {
			const int n = order[j];
			if (!d.reached[n] || n == a || r.hole_node[n])
				continue;
			int g = pos[a] - pos[n];
			if (g < 0)
				g = -g;
			if (std::min(g, span - g) < apart)
				continue;
			if (b < 0 || d.dist[n] < d.dist[b])
				b = n;
		}
		if (b < 0)
			continue;
		walk_path(r, d.prev, b, a, keys);
		Ints path;
		for (size_t j = 0; j < keys.size(); j++)
			path.push_back(r.edge(keys[j]));
		sort_unique(path);
		cands.push_back(path);
	}

	bool have = false;
	int best_cls = 0;
	double best_val = 0.0;
	const size_t nfaces = r.faces.size();
	Ints small, on_cut, nodes;
	std::vector<Ints> parts;
	Ints node_mark(r.n_nodes, -1);
	for (size_t ci = 0; ci < cands.size(); ci++) {
		const Ints &path = cands[ci];
		if (path.size() == 1) {
			if (!small_side(w, r, path[0], small))
				continue;
		} else {
			const int extra = w.new_emark();
			for (size_t j = 0; j < path.size(); j++)
				w.emark[path[j]] = extra;
			pieces(w, r, extra, parts, 2);
			if (parts.size() != 2)
				continue;
			small = parts[1].size() < parts[0].size() ? parts[1] : parts[0];
		}
		if ((int)small.size() < p.min_piece || (int)(nfaces - small.size()) < p.min_piece)
			continue;
		const int cut_tag = 2 * (int)ci, node_tag = 2 * (int)ci + 1;
		on_cut.clear();
		for (size_t j = 0; j < path.size(); j++) {
			const int e = path[j];
			if (w.ikey_at[e] != r.stamp || w.ikey[e] < 0)
				continue;
			const int k = w.ikey[e];
			const int ends[2] = {r.ka[k], r.kb[k]};
			for (int s = 0; s < 2; s++)
				if (node_mark[ends[s]] != cut_tag) {
					node_mark[ends[s]] = cut_tag;
					on_cut.push_back(ends[s]);
				}
		}
		nodes.clear();
		for (size_t j = 0; j < small.size(); j++) {
			const int f = small[j];
			for (int c = m.fs[f]; c < m.fs[f + 1]; c++) {
				const int n = w.cnode[c];
				if (node_mark[n] != cut_tag && node_mark[n] != node_tag) {
					node_mark[n] = node_tag;
					nodes.push_back(n);
				}
			}
		}
		std::sort(nodes.begin(), nodes.end());
		std::sort(on_cut.begin(), on_cut.end());
		double k_small = 0.0, on = 0.0, c = 0.0;
		for (size_t j = 0; j < nodes.size(); j++)
			k_small += r.defect[nodes[j]];
		for (size_t j = 0; j < on_cut.size(); j++)
			on += r.defect[on_cut[j]];
		const double k_large = total - k_small - on;
		const double kmax = std::max(k_small, k_large);
		for (size_t j = 0; j < path.size(); j++)
			c += m.cost[path[j]];
		const int cls = kmax <= p.split_share * total ? 0 : 1;
		const double val = cls == 0 ? c : kmax;
		if (!have || cls < best_cls || (cls == best_cls && val < best_val)) {
			have = true;
			best_cls = cls;
			best_val = val;
			out = path;
		}
	}
}

// -------------------------------------------------------------- cut_regions

void split_faces(Work &w, const Ints &faces, std::vector<Ints> &out)
{
	const Mesh &m = w.m;
	out.clear();
	const int inside = w.new_fmark();
	for (size_t i = 0; i < faces.size(); i++)
		w.fmark[faces[i]] = inside;
	const int seen = w.new_fmark();
	Ints stack;
	for (size_t i = 0; i < faces.size(); i++) {
		const int f0 = faces[i];
		if (w.fmark[f0] == seen)
			continue;
		out.push_back(Ints());
		Ints &piece = out.back();
		stack.assign(1, f0);
		w.fmark[f0] = seen;
		while (!stack.empty()) {
			const int f = stack.back();
			stack.pop_back();
			piece.push_back(f);
			for (int c = m.fs[f]; c < m.fs[f + 1]; c++) {
				const int e = m.ce[c];
				if (w.seam[e] || m.nef(e) != 2)
					continue;
				for (int j = m.efs[e]; j < m.efs[e + 1]; j++) {
					const int g = m.ef[j];
					if (g != f && (w.fmark[g] == inside) && w.fmark[g] != seen) {
						w.fmark[g] = seen;
						stack.push_back(g);
					}
				}
			}
		}
	}
}

void face_regions(Work &w, std::vector<Ints> &out)
{
	const Mesh &m = w.m;
	Ints par(m.F);
	for (int f = 0; f < m.F; f++)
		par[f] = f;
	for (int e = 0; e < m.E; e++) {
		if (w.seam[e] || m.nef(e) != 2)
			continue;
		const int ra = uf_find(par, m.ef[m.efs[e]]), rb = uf_find(par, m.ef[m.efs[e] + 1]);
		if (ra != rb)
			par[ra] = rb;
	}
	Ints slot(m.F, -1);
	out.clear();
	for (int f = 0; f < m.F; f++) {
		const int root = uf_find(par, f);
		if (slot[root] < 0) {
			slot[root] = (int)out.size();
			out.push_back(Ints());
		}
		out[slot[root]].push_back(f);
	}
}

void tiny_holes(Work &w)
{
	const Mesh &m = w.m;
	Ints border;
	for (int e = 0; e < m.E; e++)
		if (m.nef(e) != 2)
			border.push_back(e);
	Ints par(m.V);
	for (int v = 0; v < m.V; v++)
		par[v] = v;
	for (size_t i = 0; i < border.size(); i++) {
		const int e = border[i];
		const int ra = uf_find(par, m.ev[2 * e]), rb = uf_find(par, m.ev[2 * e + 1]);
		if (ra != rb)
			par[ra] = rb;
	}
	std::vector<double> length(m.V, 0.0);
	for (size_t i = 0; i < border.size(); i++) {
		const int e = border[i];
		const int root = uf_find(par, m.ev[2 * e]);
		length[root] = length[root] + m.len[e];
	}
	const double limit = w.p.hole_span * w.p.diag;
	for (size_t i = 0; i < border.size(); i++) {
		const int e = border[i];
		if (length[uf_find(par, m.ev[2 * e])] < limit)
			w.hole[e] = 1;
	}
}

void apply_cut(Work &w, const Ints &path)
{
	for (size_t i = 0; i < path.size(); i++) {
		w.seam[path[i]] = 1;
		w.cut[path[i]] = 1;
	}
}

void make_disks(Work &w, std::vector<Ints> pending)
{
	long budget = 32 * (long)pending.size() + 64;
	Region r;
	Ints path;
	std::vector<Ints> split;
	while (!pending.empty() && budget > 0) {
		Ints faces;
		faces.swap(pending.back());
		pending.pop_back();
		for (int it = 0; it < 32; it++) {
			budget--;
			build_region(w, faces, r);
			if (r.is_disk())
				break;
			if (!w.m.cost)
				throw Need();
			cut_once(w, r, path);
			if (path.empty())
				break;
			apply_cut(w, path);
			split_faces(w, faces, split);
			if (split.size() > 1) {
				pending.insert(pending.end(), split.begin(), split.end());
				break;
			}
		}
	}
}

void cut_regions(Work &w)
{
	const Params &p = w.p;
	tiny_holes(w);
	std::vector<Ints> regions;
	face_regions(w, regions);
	make_disks(w, regions);
	face_regions(w, regions);
	std::vector<std::pair<Ints, int> > pending;
	for (size_t i = 0; i < regions.size(); i++)
		pending.push_back(std::make_pair(regions[i], 0));
	Region r;
	Ints path;
	std::vector<Ints> split;
	while (!pending.empty()) {
		std::pair<Ints, int> top;
		top.first.swap(pending.back().first);
		top.second = pending.back().second;
		pending.pop_back();
		if (top.second >= p.stretch_splits)
			continue;
		build_region(w, top.first, r);
		if (r.defect_total <= p.stretch_curv)
			continue;
		if (!w.m.cost)
			throw Need();
		split_once(w, r, path);
		if (path.empty())
			continue;
		apply_cut(w, path);
		split_faces(w, top.first, split);
		if (split.size() > 1)
			for (size_t i = 0; i < split.size(); i++)
				pending.push_back(std::make_pair(split[i], top.second + 1));
	}
	face_regions(w, regions);
	make_disks(w, regions);
}

}  // namespace

// Bumped whenever lodgen_smart_seams_cut_regions' arguments or results
// change; native code and core_native.py must agree on it.
LODGEN_API int lodgen_smart_seams_abi(void)
{
	return 1;
}

// smart_seams.cut_regions over plain arrays (see Mesh above for the layout).
// params: diag, TINY_HOLE_SPAN, STRETCH_CURVATURE, STRETCH_SPLITS,
// SPLIT_APART, MIN_PIECE, SPLIT_SEEDS, SPLIT_SHARE, BIG - the module's
// constants, so the Python stays their one home.
// seams: edge_count bytes, 1 = seam; on success a cut edge becomes 2.
// edge_cost may be null: the visibility rays are cast only once a cut is
// needed, so the call answers -10 then, with seams untouched; call again
// with the cost.
// Returns the number of cut edges, -10 (cost needed), -1 (bad input),
// -2 (out of memory) or -3 (internal error).
LODGEN_API int lodgen_smart_seams_cut_regions(
	int32_t vertex_count, int32_t edge_count, int32_t face_count,
	const int32_t *edge_verts, const int32_t *face_start,
	const int32_t *corner_vert, const int32_t *corner_edge, const double *corner_angle,
	const int32_t *edge_face_start, const int32_t *edge_face,
	const double *edge_length, const double *edge_cost,
	const double *params, uint8_t *seams)
{
	if (vertex_count < 0 || edge_count < 0 || face_count < 0 || !edge_verts || !face_start
	    || !corner_vert || !corner_edge || !corner_angle || !edge_face_start || !edge_face
	    || !edge_length || !params || !seams)
		return -1;
	Mesh m;
	m.V = vertex_count;
	m.E = edge_count;
	m.F = face_count;
	m.ev = edge_verts;
	m.fs = face_start;
	m.cv = corner_vert;
	m.ce = corner_edge;
	m.ca = corner_angle;
	m.efs = edge_face_start;
	m.ef = edge_face;
	m.len = edge_length;
	m.cost = edge_cost;
	if (m.fs[0] != 0 || m.efs[0] != 0)
		return -1;
	for (int f = 0; f < m.F; f++)
		if (m.fs[f + 1] < m.fs[f])
			return -1;
	for (int e = 0; e < m.E; e++) {
		if (m.efs[e + 1] < m.efs[e])
			return -1;
		if (m.ev[2 * e] < 0 || m.ev[2 * e] >= m.V || m.ev[2 * e + 1] < 0 || m.ev[2 * e + 1] >= m.V)
			return -1;
		for (int j = m.efs[e]; j < m.efs[e + 1]; j++)
			if (m.ef[j] < 0 || m.ef[j] >= m.F)
				return -1;
	}
	for (int c = 0; c < m.fs[m.F]; c++)
		if (m.cv[c] < 0 || m.cv[c] >= m.V || m.ce[c] < 0 || m.ce[c] >= m.E || !std::isfinite(m.ca[c]))
			return -1;
	// NaN would break the strict weak order std::sort needs (the joints, the
	// chords): refused here, the Python cuts take it
	for (int e = 0; e < m.E; e++)
		if (!std::isfinite(m.len[e]) || (m.cost && !std::isfinite(m.cost[e])))
			return -1;
	Params p;
	p.diag = params[0];
	p.hole_span = params[1];
	p.stretch_curv = params[2];
	p.stretch_splits = (int)params[3];
	p.split_apart = params[4];
	p.min_piece = (int)params[5];
	p.split_seeds = (int)params[6];
	p.split_share = params[7];
	p.big = params[8];
	try {
		Work w(m, p);
		for (int e = 0; e < m.E; e++)
			w.seam[e] = seams[e] ? 1 : 0;
		cut_regions(w);
		int n = 0;
		for (int e = 0; e < m.E; e++)
			if (w.cut[e]) {
				seams[e] = 2;
				n++;
			}
		return n;
	} catch (const Need &) {
		return -10;
	} catch (const BadInput &) {
		return -1;
	} catch (const std::bad_alloc &) {
		return -2;
	} catch (...) {
		return -3;
	}
}
