// lodgen_core: every exported function, as SimplyFive/core_native.py calls
// it through ctypes. Each .cpp includes this, so a definition that drifts
// from its line here does not compile (two C-linkage signatures for one
// name); sandbox/SF_Native/signatures.py checks core_native's argtypes and
// CI's symbol list against it. Change a line: bump that part's ABI.

#ifndef LODGEN_CORE_H
#define LODGEN_CORE_H

#include <stdint.h>

#if defined(_WIN32)
#define LODGEN_API extern "C" __declspec(dllexport)
#else
#define LODGEN_API extern "C" __attribute__((visibility("default")))
#endif

// lodgen_xatlas.cpp (ABI 3)
LODGEN_API int lodgen_xatlas_abi(void);
LODGEN_API int lodgen_xatlas_unwrap(const float *positions, const float *normals, uint32_t vertex_count,
                                    const uint32_t *indices, uint32_t index_count, const uint32_t *face_region,
                                    float normal_seam_weight, float max_cost, uint32_t max_iterations,
                                    uint32_t resolution, uint32_t padding, int rotate_to_axis, float *out_uv,
                                    int32_t *out_chart);
LODGEN_API int lodgen_xatlas_pack(const float *uv, uint32_t corner_count, const uint32_t *face_chart,
                                  uint32_t resolution, uint32_t padding, int rotate_to_axis, float *out_uv);
LODGEN_API int lodgen_xatlas_pack_upright(const float *uv, uint32_t corner_count, const uint32_t *face_chart,
                                          uint32_t resolution, uint32_t padding, float *out_uv);
LODGEN_API int lodgen_xatlas_pack_fit(const float *uv, uint32_t corner_count, const uint32_t *face_chart,
                                      uint32_t resolution, uint32_t padding, int rotate_charts, int steps,
                                      float *out_uv);

// smart_seams.cpp (ABI 1)
LODGEN_API int lodgen_smart_seams_abi(void);
LODGEN_API int lodgen_smart_seams_cut_regions(int32_t vertex_count, int32_t edge_count, int32_t face_count,
                                              const int32_t *edge_verts, const int32_t *face_start,
                                              const int32_t *corner_vert, const int32_t *corner_edge,
                                              const double *corner_angle, const int32_t *edge_face_start,
                                              const int32_t *edge_face, const double *edge_length,
                                              const double *edge_cost, const double *params, uint8_t *seams);

// bff_solve.cpp (ABI 1)
LODGEN_API int lodgen_bff_abi(void);
LODGEN_API void *lodgen_bff_factor(int32_t n, int32_t nnz, const int32_t *rows, const int32_t *cols,
                                   const double *w, const double *diag, const uint8_t *free_);
LODGEN_API int lodgen_bff_solve(void *handle, const double *b, double *x);
LODGEN_API void lodgen_bff_release(void *handle);

// remesh_tools.cpp (ABI 2)
LODGEN_API int lodgen_tools_abi(void);
LODGEN_API int lodgen_tools_visibility(int32_t vertex_count, const double *co, const double *nrm,
                                       int32_t tri_count, const int32_t *tri, int32_t dir_count,
                                       const double *dirs, double eps, double *out_vis);
LODGEN_API int lodgen_tools_overlaps(int32_t face_count, const double *uv, const int32_t *tri,
                                     const int32_t *order, int32_t chart_count, const int32_t *starts,
                                     int32_t res, int32_t *out_cover, int32_t *out_twice, int32_t *out_i,
                                     int32_t *out_j);
LODGEN_API int lodgen_tools_face_regions(int32_t face_count, int32_t edge_count,
                                         const int32_t *edge_face_start, const int32_t *edge_face,
                                         const uint8_t *cut, int32_t *out_root);
LODGEN_API int lodgen_tools_union_pairs(int32_t n, int32_t pair_count, const int32_t *a, const int32_t *b,
                                        int32_t *out_root);
LODGEN_API int lodgen_tools_band_angles(int32_t vertex_count, const double *co, int32_t face_count,
                                        const int32_t *tri, int32_t edge_count, const int32_t *edges,
                                        const int32_t *edge_faces, int32_t cand_count, const int32_t *cand,
                                        double radius, int32_t blas_fma, double *out);
LODGEN_API int lodgen_tools_sweep(int32_t vertex_count, const int32_t *adj_start, const int32_t *adj_to,
                                  const double *adj_w, int32_t source_count, const int32_t *sources,
                                  double *out_dist, int32_t *out_prev, int32_t *out_rank);
LODGEN_API int lodgen_tools_turning(int32_t vertex_count, const double *co, int32_t edge_count,
                                    const int32_t *edges, const int32_t *adj_start, const int32_t *adj_to,
                                    const int32_t *adj_edge, const uint8_t *allowed, int32_t a, int32_t b,
                                    double turn, const double *dih, const uint8_t *two, double ref,
                                    double crease, int32_t *out_path, int32_t *out_len, double *out_cost);
LODGEN_API int lodgen_tools_close_pairs(int32_t n, const void *pos, int32_t f32, double threshold,
                                        int32_t max_cell, int32_t cap, int32_t *out_pairs, int32_t *out_count,
                                        int32_t *out_biggest);
LODGEN_API int lodgen_tools_weld(int32_t n, const void *pos, int32_t f32, double scale, double threshold,
                                 int32_t max_cell, int64_t *out_labels, int32_t *out_rep,
                                 int32_t *out_rep_count, int32_t *out_biggest);
LODGEN_API void *lodgen_tools_tree_build(int32_t vertex_count, const double *co, int32_t tri_count,
                                         const int32_t *tri);
LODGEN_API void lodgen_tools_tree_free(void *handle);
LODGEN_API int lodgen_tools_tree_ray(void *handle, int32_t count, const double *orig, const double *dir,
                                     const double *maxd, int32_t *out_tri, double *out_loc, double *out_nrm,
                                     double *out_dist);
LODGEN_API int lodgen_tools_tree_nearest(void *handle, int32_t count, const double *pts, int32_t *out_tri,
                                         double *out_loc, double *out_nrm, double *out_dist);
LODGEN_API int lodgen_tools_open_edges(int32_t tri_count, const int64_t *corner_pos, int64_t pos_count,
                                       uint8_t *out_open);
LODGEN_API int lodgen_tools_relax_normals(int32_t nl, int32_t nf, int32_t nv, const double *co,
                                          const int32_t *lv, const int32_t *nxt, const int32_t *prv,
                                          const int32_t *face, const int32_t *group, double smoothing,
                                          int32_t passes, float *out);
LODGEN_API int lodgen_tools_stable_order(int64_t n, const int64_t *key, int64_t key_count, int32_t *out_order);
LODGEN_API void *lodgen_tools_bridge_ctx(int32_t nv, int32_t ne, const int32_t *adj_start,
                                         const int32_t *adj_edge, const int32_t *adj_far, const float *co,
                                         const uint8_t *blocked, const double *strength, const uint8_t *flags,
                                         const int32_t *deg);
LODGEN_API void lodgen_tools_bridge_ctx_free(void *handle);
LODGEN_API int lodgen_tools_bridge_search(void *handle, int32_t start, int32_t in_edge, int32_t in_other,
                                          int32_t near_count, const int32_t *near, int32_t avoid_count,
                                          const int32_t *avoid, double max_turn, double ref, double turn_w,
                                          double flat_w, int32_t max_steps, double big, int32_t path_cap,
                                          int32_t *out_path, int32_t *out_len, double *out_cost,
                                          int32_t *out_target);
LODGEN_API int lodgen_tools_mu_turn(int32_t count, const float *prev, const float *v, const float *next,
                                    double *out);
LODGEN_API int lodgen_tools_asin_f32(int32_t count, const float *values, float *out);
LODGEN_API int64_t lodgen_tools_raster(int32_t tri_count, const double *xy, int32_t width, int32_t height,
                                       const double *uv, const int32_t *aid, int32_t map_count,
                                       const float *alpha, const int64_t *map_offset,
                                       const int32_t *map_width, const int32_t *map_height,
                                       const double *threshold, int64_t capacity, int32_t *out_tri,
                                       int32_t *out_pixel);
LODGEN_API int32_t lodgen_tools_silhouette_mask(int32_t tri_count, const double *xy, int32_t width, int32_t height,
                                                const double *uv, const int32_t *aid, int32_t map_count,
                                                const float *alpha, int64_t alpha_count, const int64_t *map_offset,
                                                const int32_t *map_width, const int32_t *map_height,
                                                const double *threshold, uint8_t *mask);
LODGEN_API int64_t lodgen_tools_owner_pairs(int64_t count, const int32_t *owner, const int32_t *pixel,
                                            int32_t owner_count, int32_t pixel_count, const uint8_t *skip,
                                            int64_t capacity, int32_t *out_owner, int32_t *out_pixel);
LODGEN_API int32_t lodgen_tools_greedy_cover(int64_t pair_count, const int32_t *owner, const int64_t *elem,
                                             int32_t owner_count, const double *cost, double share,
                                             int64_t elem_space, int32_t *out_picked, double *out_cum);

#ifdef __cplusplus
namespace lodgen {

// The Python's union-find step (path halving): parent[x] = parent[parent[x]]
// on the way up. The callers' union order is theirs - the roots follow it.
template <class V>
inline int uf_find(V &parent, int x)
{
	while (parent[x] != x) {
		parent[x] = parent[parent[x]];
		x = parent[x];
	}
	return x;
}

}  // namespace lodgen
#endif

#endif
