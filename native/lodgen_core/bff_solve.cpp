// SimplyFive Pro: Boundary First Flattening's linear solves (bff.py) by a
// direct sparse LDL^T - Eigen's SimplicialLDLT with its AMD ordering - in
// place of numpy's Jacobi-preconditioned conjugate gradients: one
// factorization per matrix and free set, every right-hand side after it
// exact and nearly free. CG's iterations grew with the mesh: austria at 256
// spent 30 of an 81 s press in them.
//
// Declared in lodgen_core.h, built into lodgen_core with the other
// files; Eigen 3.4.0 headers (MPL2, its sparse Cholesky and AMD under LGPL -
// both fine in this GPL add-on), unmodified. NDEBUG keeps eigen_assert out.

#include <stdint.h>
#include <new>
#include <vector>

#include <Eigen/SparseCholesky>
#include <Eigen/SparseCore>

#include "lodgen_core.h"

namespace {

typedef Eigen::SparseMatrix<double> Sparse;

struct Factor {
	int n;                     // the full size: one entry per wedge
	std::vector<int> at;       // full index -> unknown, -1 held at 0
	Eigen::SimplicialLDLT<Sparse> ldlt;
};

using lodgen::uf_find;

}  // namespace

// Bumped whenever these three functions' arguments change; native code and
// core_native.py must agree on it.
LODGEN_API int lodgen_bff_abi(void)
{
	return 1;
}

// The matrix as bff._laplacian builds it: A = diag - W, W given by its
// off-diagonal entries rows[k], cols[k], w[k] (both (i, j) and (j, i), each
// once). free: n bytes. The system is A[f, f] x[f] = b[f], x = 0 elsewhere.
// A component of the free entries tied to no fixed one (a Neumann problem,
// singular - bff's y and its rectangles' scale) has its lowest entry held at
// 0: its x differs from CG's by a constant, which the callers drop.
// Returns a handle for lodgen_bff_solve, or null (bad input, no memory, or
// the factorization failed: the caller solves by CG).
LODGEN_API void *lodgen_bff_factor(int32_t n, int32_t nnz, const int32_t *rows,
                                   const int32_t *cols, const double *w,
                                   const double *diag, const uint8_t *free_)
{
	if (n <= 0 || nnz < 0 || !rows || !cols || !w || !diag || !free_)
		return 0;
	for (int k = 0; k < nnz; k++)
		if (rows[k] < 0 || rows[k] >= n || cols[k] < 0 || cols[k] >= n)
			return 0;
	Factor *f = 0;
	try {
		f = new Factor();
		f->n = n;
		// components of the free entries over nonzero weights, and whether
		// each meets a fixed entry
		std::vector<int> par(n);
		for (int i = 0; i < n; i++)
			par[i] = i;
		for (int k = 0; k < nnz; k++) {
			const int i = rows[k], j = cols[k];
			if (free_[i] && free_[j] && w[k] != 0.0) {
				const int a = uf_find(par, i), b = uf_find(par, j);
				if (a != b)
					par[a < b ? b : a] = a < b ? a : b;
			}
		}
		std::vector<char> tied(n, 0);
		for (int k = 0; k < nnz; k++)
			if (free_[rows[k]] && !free_[cols[k]] && w[k] != 0.0)
				tied[uf_find(par, rows[k])] = 1;
		f->at.assign(n, -1);
		int m = 0;
		for (int i = 0; i < n; i++) {
			if (!free_[i])
				continue;
			const int r = uf_find(par, i);
			if (r == i && !tied[r])
				continue;              // the lowest entry of a floating component
			f->at[i] = m++;
		}
		if (m == 0) {
			delete f;
			return 0;
		}
		std::vector<Eigen::Triplet<double> > t;
		t.reserve(m + nnz / 2);
		for (int i = 0; i < n; i++)
			if (f->at[i] >= 0)
				t.push_back(Eigen::Triplet<double>(f->at[i], f->at[i], diag[i]));
		for (int k = 0; k < nnz; k++) {
			const int a = f->at[rows[k]], b = f->at[cols[k]];
			if (a >= 0 && b >= 0 && a > b)   // the lower half: what SimplicialLDLT reads
				t.push_back(Eigen::Triplet<double>(a, b, -w[k]));
		}
		Sparse A(m, m);
		A.setFromTriplets(t.begin(), t.end());
		f->ldlt.compute(A);
		if (f->ldlt.info() != Eigen::Success) {
			delete f;
			return 0;
		}
		return f;
	} catch (...) {
		delete f;
		return 0;
	}
}

// x (n) for right-hand side b (n), entries held at 0 set to 0. Returns 0,
// or -1 (the solve failed: the caller solves by CG).
LODGEN_API int lodgen_bff_solve(void *handle, const double *b, double *x)
{
	Factor *f = static_cast<Factor *>(handle);
	if (!f || !b || !x)
		return -1;
	try {
		const int m = (int)f->ldlt.rows();
		Eigen::VectorXd rhs(m);
		for (int i = 0; i < f->n; i++)
			if (f->at[i] >= 0)
				rhs[f->at[i]] = b[i];
		const Eigen::VectorXd sol = f->ldlt.solve(rhs);
		if (f->ldlt.info() != Eigen::Success)
			return -1;
		for (int i = 0; i < f->n; i++)
			x[i] = f->at[i] >= 0 ? sol[f->at[i]] : 0.0;
		return 0;
	} catch (...) {
		return -1;
	}
}

LODGEN_API void lodgen_bff_release(void *handle)
{
	delete static_cast<Factor *>(handle);
}
