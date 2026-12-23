"""Linear elasticity on a regular hexahedral grid: 8-node bricks on the active cells only, conjugate gradients with a multigrid
preconditioner (contract 19, section 12).

Units: mm, N, MPa. Arrays are indexed [x, y, z]; node arrays have one more entry per axis; node (i, j, k) is at origin + (i, j, k) * h.
An element is a cube of edge h, so its stiffness is E * h * KE, with KE the stiffness of the unit cube for E = 1.
Displacements are (nodes, 3) over the compact numbering `Grid.node_index` (nodes of at least one active cell, -1 elsewhere).

Multigrid: the finest level is matrix-free. Each coarser level merges 2x2x2 cells and keeps the Galerkin operator P^T A P, built from
element matrices, with P trilinear and the clamped DOFs removed exactly. The smoother is damped 3x3 block Jacobi (the damping comes
from a power-iteration estimate of the largest eigenvalue), the coarsest level is factorised.

Parts of the grid that are not held (no three clamped nodes off one line in the connected piece) are pinned to zero displacement so the
rest still solves; a load on such a piece is an error.
"""
from __future__ import annotations

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as sla
from scipy import ndimage

from . import EngineError

# corner offsets of a cell, in element node order
CORNERS = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]])

COARSE_DOFS = 3000      # stop coarsening at this size
MAX_LEVELS = 7
CHUNK = 40000           # elements per block in the batched products (bounds temporary memory)


def elasticity(nu: float) -> np.ndarray:
    """6x6 isotropic material matrix for E = 1, Voigt order xx yy zz xy yz zx (engineering shear strains)."""
    D = np.zeros((6, 6))
    D[:3, :3] = nu
    D[range(3), range(3)] = 1 - nu
    D[range(3, 6), range(3, 6)] = (1 - 2 * nu) / 2
    return D / ((1 + nu) * (1 - 2 * nu))


def strain_matrix(point) -> np.ndarray:
    """6x24 strain-displacement matrix of the unit cube at `point` (coordinates 0..1)."""
    s = 2 * CORNERS - 1
    q = 1 + s * (2 * np.asarray(point, float) - 1)
    dN = np.stack([s[:, 0] * q[:, 1] * q[:, 2], s[:, 1] * q[:, 0] * q[:, 2], s[:, 2] * q[:, 0] * q[:, 1]]) / 4
    B = np.zeros((6, 24))
    for i in range(3):
        B[i, i::3] = dN[i]
    B[3, 0::3], B[3, 1::3] = dN[1], dN[0]
    B[4, 1::3], B[4, 2::3] = dN[2], dN[1]
    B[5, 0::3], B[5, 2::3] = dN[2], dN[0]
    return B


def element_stiffness(nu: float) -> np.ndarray:
    """24x24 stiffness of the unit cube for E = 1 (2x2x2 Gauss points, exact for a cube)."""
    D = elasticity(nu)
    g = np.array([-1, 1]) / np.sqrt(3) / 2 + 0.5
    K = sum(B.T @ D @ B for B in (strain_matrix((a, b, c)) for a in g for b in g for c in g)) / 8
    return (K + K.T) / 2


def child_interpolation() -> np.ndarray:
    """(8, 24, 24): displacements of child cell c (offset CORNERS[c] inside its parent) from the parent's nodes."""
    out = []
    for o in CORNERS:
        x = (o + CORNERS) / 2                                             # child nodes in parent coordinates
        P = np.prod(np.where(CORNERS[None] == 1, x[:, None], 1 - x[:, None]), axis=2)
        out.append(np.kron(P, np.eye(3)))
    return np.array(out)


class _Level:
    """Cells, node numbering and (on coarse levels) the sparsity pattern of one grid level."""

    def __init__(self, ijk: np.ndarray, shape: tuple):
        self.ijk, self.shape = ijk, shape
        self.ne = len(ijk)
        ny, nz = shape[1] + 1, shape[2] + 1
        lin = (ijk[:, None, :] + CORNERS[None]) @ np.array([ny * nz, nz, 1])
        self.lin, inv = np.unique(lin, return_inverse=True)               # linear index of every used node
        self.n = inv.reshape(-1, 8).astype(np.int32)
        self.nn = len(self.lin)
        self.nd = 3 * self.nn

    def pattern(self):
        """Block (3x3) sparsity of the assembled matrix and, per element and node pair, the block it adds to."""
        key = self.n[:, :, None].astype(np.int64) * self.nn + self.n[:, None, :]
        uk, pos = np.unique(key.ravel(), return_inverse=True)
        self.pos = pos.astype(np.int32).ravel()
        self.indices = (uk % self.nn).astype(np.int32)
        self.indptr = np.searchsorted(uk, np.arange(self.nn + 1, dtype=np.int64) * self.nn).astype(np.int32)

    def assemble(self, Ke: np.ndarray) -> sp.bsr_matrix:
        """Sum the element matrices (ne, 24, 24) into a block sparse matrix."""
        blocks = Ke.reshape(self.ne, 8, 3, 8, 3).transpose(0, 1, 3, 2, 4).reshape(-1, 9)
        data = np.empty((len(self.indices), 9), Ke.dtype)
        for k in range(9):
            data[:, k] = np.bincount(self.pos, blocks[:, k], len(self.indices))
        return sp.bsr_matrix((data.reshape(-1, 3, 3), self.indices, self.indptr), shape=(self.nd, self.nd))


def _invert_blocks(D: np.ndarray):
    """Inverses of the (nn, 3, 3) diagonal blocks; DOFs without any stiffness get zero rows. Returns (inv, empty (nn, 3))."""
    d = np.einsum('nii->ni', D)
    empty = d <= 1e-12 * max(float(d.max(initial=0)), 1e-300)
    D = D.copy()
    tr = d.sum(1)
    for k in range(3):
        D[:, k, :][empty[:, k]] = 0
        D[:, :, k][empty[:, k]] = 0
        D[:, k, k] += np.where(empty[:, k], 1.0, 1e-9 * tr)
    inv = np.linalg.inv(D)
    inv *= (~empty)[:, :, None] * (~empty)[:, None, :]
    return inv, empty


def _bmv(inv: np.ndarray, r: np.ndarray) -> np.ndarray:
    r = r.reshape(-1, 3)
    out = inv[:, :, 0] * r[:, 0:1]
    out += inv[:, :, 1] * r[:, 1:2]
    out += inv[:, :, 2] * r[:, 2:3]
    return out.ravel()


class Grid:
    """Node numbering and multigrid levels of one set of active cells, reusable while only the cell stiffnesses change."""

    def __init__(self, active: np.ndarray, fixed: np.ndarray, nu: float, dtype=np.float32):
        active = np.asarray(active, bool)
        fixed = np.asarray(fixed, bool)
        if active.ndim != 3 or not active.any():
            raise EngineError("there are no active cells to analyse")
        if fixed.shape != tuple(s + 1 for s in active.shape):
            raise EngineError(f"the fixed-node array {fixed.shape} does not match the grid {active.shape} (one more node per axis)")
        if not -1 < nu < 0.5:
            raise EngineError(f"Poisson ratio {nu} is out of range (below 0.5)")
        self.active, self.nu, self.dtype = active, nu, dtype
        self.shape = active.shape
        self.KE = element_stiffness(nu)
        self.KEs = self.KE.astype(dtype)
        self.Q = child_interpolation()

        f = _Level(np.argwhere(active).astype(np.int32), active.shape)
        self.fine = f
        self.ne, self.nn, self.ndof = f.ne, f.nn, f.nd
        self.node_index = np.full(fixed.shape, -1, np.int32)
        self.node_index.ravel()[f.lin] = np.arange(f.nn, dtype=np.int32)
        self.dof = (3 * f.n[:, :, None].astype(np.intp) + np.arange(3)).reshape(-1, 24)

        node_fixed = fixed.ravel()[f.lin].copy()
        self.floating = self._floating(node_fixed)
        node_fixed |= self.floating
        if node_fixed.all():
            node_fixed[:] = True
        self.node_free = ~node_fixed
        self.free = np.repeat(self.node_free, 3)
        # scatter matrix (element DOFs -> grid DOFs): a sparse product is faster than bincount
        flat = self.dof.ravel()
        indices = np.argsort(flat, kind='stable').astype(np.int32)
        indptr = np.concatenate([[0], np.cumsum(np.bincount(flat, minlength=self.ndof))]).astype(np.int32)
        self.scatter = {np.dtype(t): sp.csr_matrix((np.ones(flat.size, t), indices, indptr), shape=(self.ndof, flat.size))
                        for t in (np.float64, dtype)}
        self.touch = np.flatnonzero(node_fixed[f.n].any(1))              # elements with a clamped node

        # coarse levels
        self.levels = [f]
        while len(self.levels) < MAX_LEVELS and self.levels[-1].nd > COARSE_DOFS and max(self.levels[-1].shape) > 1:
            a = self.levels[-1]
            shape = tuple((s + 1) // 2 for s in a.shape)
            key = (a.ijk // 2) @ np.array([shape[1] * shape[2], shape[2], 1])
            uk, a.parent = np.unique(key, return_inverse=True)
            a.parent = a.parent.ravel()
            a.child = _CHILD[a.ijk[:, 0] % 2, a.ijk[:, 1] % 2, a.ijk[:, 2] % 2]
            ijk = np.stack([uk // (shape[1] * shape[2]), uk // shape[2] % shape[1], uk % shape[2]], 1).astype(np.int32)
            self.levels.append(_Level(ijk, shape))
        for a, b in zip(self.levels, self.levels[1:]):                    # nodal prolongation
            _, first = np.unique(a.n.ravel(), return_index=True)          # one (cell, corner) per fine node
            cell, corner = first // 8, first % 8
            w = self.Q[:, 0::3, 0::3][a.child[cell], corner]
            m = sp.csr_matrix((w.ravel().astype(dtype), (np.repeat(np.arange(a.nn), 8), b.n[a.parent[cell]].ravel())), shape=(a.nn, b.nn))
            m.eliminate_zeros()
            a.P, a.R = m, m.T.tocsr()
        for L in self.levels[1:]:
            L.pattern()
        if len(self.levels) == 1:
            f.pattern()
        self.E = None

    def _floating(self, node_fixed: np.ndarray) -> np.ndarray:
        """Nodes of connected pieces that are not held by three clamped nodes off one line."""
        lab, count = ndimage.label(self.active, structure=np.ones((3, 3, 3), int))
        comp = np.zeros(self.fine.nn, np.int32)
        comp[self.fine.n] = lab[self.active][:, None]
        ny, nz = self.shape[1] + 1, self.shape[2] + 1
        lin = self.fine.lin
        xyz = np.stack([lin // (ny * nz), lin // nz % ny, lin % nz], 1).astype(float)
        held = np.zeros(count + 1, bool)
        fx = np.flatnonzero(node_fixed)
        fx = fx[np.argsort(comp[fx], kind='stable')]
        starts = np.searchsorted(comp[fx], np.arange(count + 2))
        for c in range(1, count + 1):
            p = xyz[fx[starts[c]:starts[c + 1]]]
            if len(p) >= 3:
                p = p - p.mean(0)
                held[c] = np.linalg.eigvalsh(p.T @ p)[1] > 1e-6
        return ~held[comp]

    # ---- operator ----
    def cell_values(self, E_cells) -> np.ndarray:
        """Per-active-cell stiffness from either a full [x,y,z] array or a compact one."""
        E = np.asarray(E_cells, float)
        E = E[self.active] if E.ndim == 3 else np.broadcast_to(E, (self.ne,))
        if len(E) != self.ne or not np.all(np.isfinite(E)) or E.min() <= 0:
            raise EngineError("every active cell needs a positive, finite stiffness")
        return E

    def _apply(self, x: np.ndarray, E: np.ndarray, KE: np.ndarray) -> np.ndarray:
        """K x on the fine level, x already zero on clamped DOFs; clamped rows are zeroed."""
        ue = x.reshape(-1, 3).take(self.fine.n, axis=0).reshape(-1, 24)
        fe = ue @ KE
        fe *= E[:, None]
        y = self.scatter[x.dtype] @ fe.ravel()
        y *= self.free
        return y

    def matvec(self, x: np.ndarray) -> np.ndarray:
        return self._apply(x, self.E, self.KE)

    def _mul(self, l: int, x: np.ndarray) -> np.ndarray:
        if l == 0:
            return self._apply(x, self.Es, self.KEs)
        return self.levels[l].A @ x

    def _lambda_max(self, l: int) -> float:
        """Largest eigenvalue of Dinv A (power iteration, warm-started from the previous update)."""
        L = self.levels[l]
        v = getattr(L, 'eig', None)
        steps = 4
        if v is None:
            v = np.random.default_rng(1).standard_normal(L.nd).astype(self.dtype)
            if l == 0:
                v *= self.free
            steps = 15
        lam = 1.0
        for _ in range(steps):
            v = v / max(float(np.linalg.norm(v)), 1e-30)
            v = _bmv(L.Dinv, self._mul(l, v))
            lam = float(np.linalg.norm(v))
        L.eig = v
        return max(lam, 1e-12)

    def update(self, E_cells):
        """Take new cell stiffnesses (MPa * mm, i.e. E * h): rebuild the smoothers, coarse operators and the coarse factorisation."""
        f = self.fine
        E = self.cell_values(E_cells)
        self.E, self.Es = E, E.astype(self.dtype)
        blocks = self.KE.reshape(8, 3, 8, 3)[np.arange(8), :, np.arange(8), :]        # (8, 3, 3)
        D = np.empty((f.nn, 3, 3))
        for i in range(3):
            for j in range(3):
                D[:, i, j] = np.bincount(f.n.ravel(), (E[:, None] * blocks[:, i, j]).ravel(), f.nn)
        D[~self.node_free] = np.eye(3)
        inv, _ = _invert_blocks(D)
        inv *= self.node_free[:, None, None]
        f.Dinv = inv.astype(self.dtype)

        if len(self.levels) == 1:                                        # small grid: factorise the fine matrix itself
            Ke = self.KE[None] * E[:, None, None]
            m = self.free[self.dof]
            Ke = Ke * m[:, :, None] * m[:, None, :]
            self._factorise(f.assemble(Ke), ~self.free)
            return

        Ke = None
        for l, (a, b) in enumerate(zip(self.levels, self.levels[1:])):
            Kc = np.zeros((b.ne, 576), self.dtype)
            if l == 0:
                QKQ = np.einsum('cji,jk,ckl->cil', self.Q, self.KE, self.Q).astype(self.dtype).reshape(8, 576)
                W = np.zeros((b.ne, 8), self.dtype)
                W[a.parent, a.child] = self.Es
                t = self.touch
                W[a.parent[t], a.child[t]] = 0
                Kc += W @ QKQ
                m = self.free[self.dof[t]]
                for c in range(8):
                    i = np.flatnonzero(a.child[t] == c)
                    for s in range(0, len(i), 4096):
                        j = i[s:s + 4096]
                        mj = m[j].astype(self.dtype)
                        Kt = self.KEs[None] * self.Es[t[j], None, None] * mj[:, :, None] * mj[:, None, :]
                        Q = self.Q[c].astype(self.dtype)
                        Kc[a.parent[t[j]]] += (Q.T @ Kt @ Q).reshape(-1, 576)    # one child c per parent: no duplicates
            else:
                for c in range(8):
                    i = np.flatnonzero(a.child == c)
                    Q = self.Q[c].astype(self.dtype)
                    for s in range(0, len(i), 4096):
                        j = i[s:s + 4096]
                        Kc[a.parent[j]] += (Q.T @ Ke[j] @ Q).reshape(-1, 576)
            Ke = Kc.reshape(b.ne, 24, 24)
            A = b.assemble(Ke)
            if b is self.levels[-1]:
                self._factorise(A, A.diagonal() <= 0)
            else:
                diag = np.flatnonzero(A.indices == np.repeat(np.arange(b.nn), np.diff(A.indptr)))
                inv, _ = _invert_blocks(A.data[diag].astype(float))
                b.Dinv = inv.astype(self.dtype)
                b.A = A
        for l, L in enumerate(self.levels[:-1]):
            L.omega = self.dtype(1.25 / self._lambda_max(l))

    def _factorise(self, A: sp.bsr_matrix, dead: np.ndarray):
        A = A.tocsc().astype(float)
        d = A.diagonal()
        dead = dead | (d <= 1e-12 * d.max())
        shift = np.where(dead, max(float(d.max()), 1.0), 1e-8 * d)
        self.lu = sla.splu((A + sp.diags(shift)).tocsc(), permc_spec='MMD_AT_PLUS_A', options=dict(SymmetricMode=True))

    # ---- preconditioner ----
    def _smooth(self, l, x, r, steps):
        L = self.levels[l]
        for _ in range(steps):
            x += L.omega * _bmv(L.Dinv, r - self._mul(l, x))
        return x

    def _cycle(self, l: int, r: np.ndarray, nu: int, gamma: int) -> np.ndarray:
        L = self.levels[l]
        if l == len(self.levels) - 1:
            return self.lu.solve(r.astype(float)).astype(self.dtype)
        x = L.omega * _bmv(L.Dinv, r)
        x = self._smooth(l, x, r, nu - 1)
        for _ in range(gamma if l else 1):
            q = r - self._mul(l, x)
            rc = (L.R @ q.reshape(-1, 3)).ravel()
            if l + 1 == len(self.levels) - 1:
                rc = rc.astype(float)
            e = self._cycle(l + 1, rc.astype(self.dtype), nu, gamma)
            p = (L.P @ e.reshape(-1, 3)).ravel()
            if l == 0:
                p *= self.free
            x += p
        return self._smooth(l, x, r, nu)

    def _precondition(self, r: np.ndarray, nu: int, gamma: int) -> np.ndarray:
        if len(self.levels) == 1:
            return self.lu.solve(r) * self.free
        n = float(np.linalg.norm(r))
        return self._cycle(0, (r / n).astype(self.dtype), nu, gamma).astype(float) * n

    def _pcg(self, b, x, tol, maxit, nu, gamma):
        nb = float(np.linalg.norm(b))
        r = b - self.matvec(x)
        p, rz, k = None, 0.0, 0
        res = float(np.linalg.norm(r)) / nb
        while res >= tol and k < maxit:
            z = self._precondition(r, nu, gamma)
            rz_new = float(r @ z)
            p = z if p is None else z + (rz_new / rz) * p
            rz = rz_new
            q = self.matvec(p)
            pq = float(p @ q)
            if not (pq > 0 and rz > 0):                                  # breakdown (mechanism or lost precision)
                break
            alpha = rz / pq
            x += alpha * p
            r -= alpha * q
            k += 1
            res = float(np.linalg.norm(r)) / nb
        res = float(np.linalg.norm(b - self.matvec(x))) / nb            # the true residual, not the recurrence
        return x, k, res

    def solve(self, F: np.ndarray, x0: np.ndarray | None = None, tol: float = 1e-4, maxit: int = 300, strict: bool = True):
        """Solve K u = F for one load vector (nodes, 3). Returns (u (nodes, 3), info).

        strict=False returns an unusable solution (converged False) instead of raising.

        info: iterations, residual (relative, true), converged, fallback (stronger cycle was needed)."""
        if self.E is None:
            raise EngineError("Grid.update must be called before Grid.solve")
        F = np.asarray(F, float).reshape(-1)
        if F.size != self.ndof:
            raise EngineError(f"the load vector has {F.size} entries, the grid {self.ndof}")
        if not np.all(np.isfinite(F)):
            raise EngineError("a load is not a finite number")
        if np.any(F.reshape(-1, 3)[self.floating]):
            raise EngineError("a load acts on a piece that is not held by any support: connect it or add a support")
        b = F * self.free
        info = {"iterations": 0, "residual": 0.0, "converged": True, "fallback": False}
        if not np.linalg.norm(b):
            return np.zeros((self.nn, 3)), info
        x = np.zeros(self.ndof) if x0 is None else np.asarray(x0, float).reshape(-1) * self.free
        x, k, res = self._pcg(b, x, tol, maxit, 1, 1)
        if not res <= 1.5 * tol:
            if not np.isfinite(res) or res > 1:
                x = np.zeros(self.ndof)
            x, k2, res = self._pcg(b, x, tol, maxit, 3, 2)
            k += k2
            info["fallback"] = True
        info.update(iterations=k, residual=res, converged=bool(res <= 1.5 * tol))
        if not np.isfinite(res) or strict and res > max(0.05, 20 * tol):
            raise EngineError(f"the stiffness equations could not be solved (relative residual {res:.2g} after {k} iterations): "
                              "a loaded part is probably only barely connected to the supports (a hinge of touching cell edges)")
        return x.reshape(-1, 3), info

    def load_vector(self, case) -> np.ndarray:
        """(nodes, 3) forces of a Case (grid node indices and forces)."""
        nodes = np.asarray(case.nodes, int).reshape(-1, 3)
        forces = np.asarray(case.forces, float).reshape(-1, 3)
        if len(nodes) != len(forces):
            raise EngineError(f"load case {case.name!r}: {len(nodes)} nodes but {len(forces)} forces")
        if nodes.size and (nodes.min() < 0 or np.any(nodes >= np.array(self.node_index.shape))):
            raise EngineError(f"load case {case.name!r} has a node outside the grid")
        ids = self.node_index[tuple(nodes.T)]
        if np.any(ids < 0):
            raise EngineError(f"load case {case.name!r} acts where there is no material to carry it")
        F = np.zeros((self.nn, 3))
        np.add.at(F, ids, forces)
        return F

    def element_energy(self, u: np.ndarray) -> np.ndarray:
        """u_e^T KE u_e of every active cell (unit modulus, unit size)."""
        ue = np.asarray(u).reshape(-1)[self.dof]
        out = np.empty(self.ne)
        for s in range(0, self.ne, CHUNK):
            v = ue[s:s + CHUNK]
            out[s:s + CHUNK] = np.einsum('ij,ij->i', v @ self.KE, v)
        return out


_CHILD = np.zeros((2, 2, 2), np.int8)
_CHILD[tuple(CORNERS.T)] = np.arange(8)


def solve(active, E_cells, fixed, cases, h: float, nu: float, tol: float = 1e-6):
    """Static analysis of the active cells (E_cells: Young's modulus per cell in MPa, full grid or compact) for every case.

    Returns (list of displacements (compact nodes, 3) in mm, info). info: nodes, node_index, levels (DOFs), iterations and
    residual per case, converged."""
    grid = Grid(active, fixed, nu)
    E = grid.cell_values(E_cells)
    grid.update(E * h)
    us, info = [], {"iterations": [], "residual": [], "converged": True, "levels": [L.nd for L in grid.levels],
                    "node_index": grid.node_index, "floating_nodes": int(grid.floating.sum())}
    for case in cases:
        u, i = grid.solve(grid.load_vector(case), tol=tol, maxit=500)
        us.append(u)
        info["iterations"].append(i["iterations"])
        info["residual"].append(i["residual"])
        info["converged"] &= i["converged"]
    return us, info


def cell_stress(grid: Grid, u: np.ndarray, E_cells, nu: float, h: float) -> np.ndarray:
    """(active cells, 6): stress xx yy zz xy yz zx at each cell centre, MPa. E_cells: Young's modulus (MPa), full or compact."""
    E = grid.cell_values(E_cells)
    S = elasticity(nu) @ strain_matrix((0.5, 0.5, 0.5)) / h
    ue = np.asarray(u).reshape(-1)[grid.dof]
    out = np.empty((grid.ne, 6))
    for s in range(0, grid.ne, CHUNK):
        out[s:s + CHUNK] = ue[s:s + CHUNK] @ S.T * E[s:s + CHUNK, None]
    return out
