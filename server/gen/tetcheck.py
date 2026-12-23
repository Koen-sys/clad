"""Stress check of the final body with CalculiX on C3D10 tetrahedra (contract 19, section 4 step 4, first choice).

Two stages. The mesh stage runs in the sandbox (`python -m server.gen.tetcheck <rundir>`): result.npz (V, T, F = design face id per
triangle or -1) and tet_job.json {h, material, max_nodes} -> tet.npz and tet_info.json. The surface from the boolean steps is full of
slivers that gmsh's 3D mesher rejects, so it is first re-meshed here (split, collapse, flip, tangential smoothing; design face borders
and sharp edges are kept, vertices stay on the original surface), and each gmsh attempt runs in a forked child with its own time
limit. `run()` is the server side: mesh stage, one CalculiX job per run of all load cases, results.

ccx_check() is the method for check.run_check (same files and summary as the voxel check). Stresses are averaged over elements with
minSICN >= 0.05 only, so that a few flat ones cannot set the maximum; everything heavy (mesh, input deck, reading, results) runs in
the sandbox.

tet.npz: nodes (n,3); tets (m,10) in gmsh order (corners, then mid-side nodes of edges 01 12 20 30 23 13); tri6 (k,6) boundary
triangles (corners counter-clockwise seen from outside, then mids 01 12 20); tri_face (k,) design face id or -1; tri_normal (k,3).
Mid-side nodes are on the straight edges. Units mm, N, MPa.
"""
from __future__ import annotations

import heapq
import json
import math
import os
import re
import signal
import sys
import time
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

from . import voxel
from .voxel import GenError

NODES_PER_MB = 36            # measured: 45k nodes 0.85 GB, 72k nodes 1.6 GB in ccx (spooles); 2560 MB -> about 88,000 nodes
MAX_NODES = 150000
SIZE_CELLS = 1.6             # element edge length in optimisation cells (members are at least 3 cells: 2 elements across)
TRY_SECONDS = 60             # one gmsh attempt
TOTAL_SECONDS = 240          # no new attempt after this
LOCAL_FIXES = 12
SCRATCH = ("job.inp", "job.frd", "job.dat", "job.sta", "job.cvg", "job.12d", "spooles.out", "tet.npz", "tet_deck.npz",
           "tet_solution.npz", "tet_design.npz", "tet_faces.json", "tet_study.json", "tet_job.json", "tet_raw.npz", "tet_raw.err")
# (simplify tolerance in cells, element size factor, gmsh 3D algorithm)
LADDER = [(0.05, 1.0, 1), (0.15, 1.0, 1), (0.1, 0.75, 1), (0.25, 1.25, 1), (0.1, 1.0, 10), (0.4, 1.0, 1),
          (0.05, 0.6, 1), (0.02, 0.4, 1)]                        # the fine ones are for small shapes whose round faces need it
MIN_P1 = 0.05
TET_EDGES = [(0, 1), (1, 2), (2, 0), (3, 0), (2, 3), (1, 3)]       # gmsh order of nodes 4..9


def max_nodes_for(mem_mb):
    return int(min(MAX_NODES, max(mem_mb - 100, 100) * NODES_PER_MB))


# ---------------------------------------------------------------------------------------------- surface re-meshing
def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _normal(a, b, c):
    return _cross(_sub(b, a), _sub(c, a))


def _quality(a, b, c):
    """1 for an equilateral triangle, 0 for a flat one."""
    n = _normal(a, b, c)
    s = math.dist(a, b) ** 2 + math.dist(b, c) ** 2 + math.dist(c, a) ** 2
    return 3.4641016 * math.sqrt(_dot(n, n)) / s if s > 0 else 0.0


def _cos(n, m):
    d = math.sqrt(_dot(n, n) * _dot(m, m))
    return _dot(n, m) / d if d > 1e-20 else 0.0


def _key(u, v):
    return (u, v) if u < v else (v, u)


class Remesher:
    """A closed manifold triangle mesh with a face label per triangle, re-meshed to edges of about `size(label)`.
    Topology is preserved; borders between labels and edges sharper than 45 degrees stay as feature lines."""

    def __init__(self, V, T, F, size, default):
        self.P = [tuple(p) for p in np.asarray(V, float).tolist()]
        self.tris = [list(t) for t in np.asarray(T).tolist()]
        self.lab = np.asarray(F).tolist()
        self.size, self.default = size, default
        self.vt = [set() for _ in self.P]
        for i, t in enumerate(self.tris):
            for v in t:
                self.vt[v].add(i)
        self.feat = {}
        seen = {}
        for i, t in enumerate(self.tris):
            for k in range(3):
                e = _key(t[k], t[(k + 1) % 3])
                j = seen.get(e)
                if j is None:
                    seen[e] = i
                    continue
                n, m = self.n(i), self.n(j)
                sharp = _dot(n, n) > 1e-12 and _dot(m, m) > 1e-12 and _cos(n, m) < 0.707
                if self.lab[i] != self.lab[j] or sharp:
                    self.feat.setdefault(e[0], set()).add(e[1])
                    self.feat.setdefault(e[1], set()).add(e[0])

    def n(self, i):
        a, b, c = self.tris[i]
        return _normal(self.P[a], self.P[b], self.P[c])

    def target(self, i):
        return self.size.get(self.lab[i], self.default)

    def edges(self):
        out = set()
        for t in self.tris:
            if t:
                out.update((_key(t[0], t[1]), _key(t[1], t[2]), _key(t[2], t[0])))
        return out

    def is_feature(self, u, v):
        return v in self.feat.get(u, ())

    def ring(self, v):
        out = set()
        for i in self.vt[v]:
            out.update(self.tris[i])
        out.discard(v)
        return out

    def _long(self, u, v):
        both = self.vt[u] & self.vt[v]
        if not both:
            return None
        L = math.dist(self.P[u], self.P[v])
        return L if L > 4 / 3 * min(self.target(i) for i in both) else None

    def split(self):
        heap = []
        for u, v in self.edges():
            L = self._long(u, v)
            if L:
                heap.append((-L, u, v))
        heapq.heapify(heap)
        while heap and len(self.tris) < 1_500_000:
            _, u, v = heapq.heappop(heap)
            if not self._long(u, v):
                continue
            both = list(self.vt[u] & self.vt[v])
            if len(both) != 2:
                continue
            m = len(self.P)
            self.P.append(tuple((a + b) / 2 for a, b in zip(self.P[u], self.P[v])))
            self.vt.append(set())
            if self.is_feature(u, v):
                self.feat[u].discard(v)
                self.feat[v].discard(u)
                self.feat[u].add(m)
                self.feat[v].add(m)
                self.feat[m] = {u, v}
            for i in both:
                t = self.tris[i]
                k = next(k for k in range(3) if {t[k], t[(k + 1) % 3]} == {u, v})
                a, b, w = t[k], t[(k + 1) % 3], t[(k + 2) % 3]
                j = len(self.tris)
                self.tris[i] = [a, m, w]
                self.tris.append([m, b, w])
                self.lab.append(self.lab[i])
                self.vt[b].discard(i)
                self.vt[b].add(j)
                self.vt[w].add(j)
                self.vt[m].update((i, j))
                for x in (w,):
                    L = self._long(m, x)
                    if L:
                        heapq.heappush(heap, (-L, m, x))
            for x in (u, v):
                L = self._long(m, x)
                if L:
                    heapq.heappush(heap, (-L, m, x))

    def collapse(self, u, v, force=False):
        """Remove vertex u, joining it to v, when that keeps the surface sound. force: a sliver edge, corners may move."""
        both = self.vt[u] & self.vt[v]
        if len(both) != 2:
            return False
        fu, fv = len(self.feat.get(u, ())), len(self.feat.get(v, ()))
        if not force:
            if fu and (fu != 2 or not self.is_feature(u, v)):
                return False
            if fu == 2:                                                  # keep the shape of a feature line
                w = next(x for x in self.feat[u] if x != v)
                if _cos(_sub(self.P[u], self.P[w]), _sub(self.P[v], self.P[u])) < 0.8:
                    return False
        elif fu > fv:
            return False
        opp = {x for i in both for x in self.tris[i]} - {u, v}
        if len(opp) != 2 or self.ring(u) & self.ring(v) != opp or any(len(self.vt[x]) <= 3 for x in opp):
            return False
        P = self.P
        new = P[v]
        if not fu and not fv and not force:
            new = tuple((a + b) / 2 for a, b in zip(P[u], P[v]))
        longest = 1.6 * min(self.target(i) for i in both)
        for i in (self.vt[u] | self.vt[v]) - both:
            t = self.tris[i]
            old = [P[x] for x in t]
            now = [new if x in (u, v) else P[x] for x in t]
            n, m = _normal(*old), _normal(*now)
            if _dot(n, n) > 1e-12 and _cos(n, m) < (0.3 if force else 0.7):
                return False
            if _quality(*now) < min(0.2, 0.9 * _quality(*old)):
                return False
            if not force and any(math.dist(new, P[x]) > longest and math.dist(new, P[x]) > math.dist(P[u], P[x])
                                 for x in t if x not in (u, v)):
                return False
        P[v] = new
        for i in both:
            for x in self.tris[i]:
                self.vt[x].discard(i)
            self.tris[i] = None
        for i in list(self.vt[u]):
            self.tris[i] = [v if x == u else x for x in self.tris[i]]
            self.vt[v].add(i)
        self.vt[u] = set()
        for x in self.feat.pop(u, set()):
            self.feat[x].discard(u)
            if x != v:
                self.feat[x].add(v)
                self.feat.setdefault(v, set()).add(x)
        return True

    def cut(self, u, v, w):
        """Pinch off a neck thinner than the elements: the surface is cut along the triangle u v w (which is not a face) and both
        sides are capped. Returns False when the loop does not separate the fans of its corners."""
        cycle = [u, v, w]
        sides = []
        for k in range(3):
            a, b, c = cycle[k], cycle[(k + 1) % 3], cycle[(k + 2) % 3]
            after = {}                                               # around a: from neighbour x to the triangle holding a -> x
            for i in self.vt[a]:
                t = self.tris[i]
                j = t.index(a)
                after[t[(j + 1) % 3]] = (i, t[(j + 2) % 3])
            x, chain = b, []
            while x != c:
                if x not in after or len(chain) > len(after):
                    return False
                i, x = after.pop(x)
                chain.append(i)
            if not chain or len(chain) == len(self.vt[a]):
                return False
            sides.append((a, chain))
        twin = {}
        for a in cycle:
            twin[a] = len(self.P)
            self.P.append(self.P[a])
            self.vt.append(set())
        label = self.lab[sides[0][1][0]]
        for a, chain in sides:
            for i in chain:
                self.tris[i] = [twin[a] if x == a else x for x in self.tris[i]]
                self.vt[a].discard(i)
                self.vt[twin[a]].add(i)
        for tri in ([twin[v], twin[u], twin[w]], [u, v, w]):
            i = len(self.tris)
            self.tris.append(tri)
            self.lab.append(label)
            for x in tri:
                self.vt[x].add(i)
        for a in cycle:                                              # feature edges follow their side
            for x in list(self.feat.get(a, ())):
                if x in cycle or not any(x in self.tris[i] for i in self.vt[twin[a]]):
                    continue
                if not any(x in self.tris[i] for i in self.vt[a]):
                    self.feat[a].discard(x)
                    self.feat[x].discard(a)
                self.feat.setdefault(twin[a], set()).add(x)
                self.feat.setdefault(x, set()).add(twin[a])
        return True

    def neck(self, u, v, goal):
        """A short edge that cannot collapse because it lies on a thin neck: cut the neck."""
        both = self.vt[u] & self.vt[v]
        if len(both) != 2:
            return False
        opp = {x for i in both for x in self.tris[i]} - {u, v}
        for w in (self.ring(u) & self.ring(v)) - opp:
            if max(math.dist(self.P[u], self.P[w]), math.dist(self.P[v], self.P[w])) < 0.7 * goal and self.cut(u, v, w):
                return True
        return False

    def collapse_short(self):
        P = self.P
        for L, u, v in sorted((math.dist(P[u], P[v]), u, v) for u, v in self.edges()):
            both = self.vt[u] & self.vt[v]
            if len(both) != 2:
                continue
            goal = min(self.target(i) for i in both)
            if L >= 0.8 * goal:
                continue
            if len(self.feat.get(u, ())) > len(self.feat.get(v, ())):
                u, v = v, u
            if not self.collapse(u, v) and not self.collapse(v, u) and L < 0.25 * goal:
                if not self.collapse(u, v, force=True) and not self.collapse(v, u, force=True):
                    self.neck(u, v, goal)

    def flip(self, u, v):
        both = list(self.vt[u] & self.vt[v])
        if len(both) != 2 or self.is_feature(u, v):
            return False
        i, j = both
        t = self.tris[i]
        k = next(k for k in range(3) if {t[k], t[(k + 1) % 3]} == {u, v})
        a, b, c = t[k], t[(k + 1) % 3], t[(k + 2) % 3]
        d = next(x for x in self.tris[j] if x not in (u, v))
        if c == d or self.vt[c] & self.vt[d] or len(self.vt[a]) <= 3 or len(self.vt[b]) <= 3:
            return False
        P = self.P
        before = min(_quality(P[a], P[b], P[c]), _quality(P[b], P[a], P[d]))
        after = min(_quality(P[a], P[d], P[c]), _quality(P[d], P[b], P[c]))
        if after <= before * 1.05 + 1e-9:
            return False
        n = tuple(x + y for x, y in zip(_normal(P[a], P[b], P[c]), _normal(P[b], P[a], P[d])))
        n1, n2 = _normal(P[a], P[d], P[c]), _normal(P[d], P[b], P[c])
        if _cos(n1, n2) < 0.8 or (before > 0.05 and (_cos(n, n1) < 0.8 or _cos(n, n2) < 0.8)):
            return False
        self.tris[i], self.tris[j] = [a, d, c], [d, b, c]
        self.vt[a].discard(j)
        self.vt[b].discard(i)
        self.vt[c].add(j)
        self.vt[d].add(i)
        return True

    def flips(self):
        for u, v in list(self.edges()):
            self.flip(u, v)

    def arrays(self):
        keep = [i for i, t in enumerate(self.tris) if t]
        T = np.array([self.tris[i] for i in keep], np.int64)
        used, T = np.unique(T, return_inverse=True)
        return np.asarray(self.P)[used], T.reshape(-1, 3), np.asarray(self.lab)[keep], used

    def smooth(self, surface, reach):
        """Tangential relaxation of the free vertices, then back onto the original surface."""
        V, T, _, used = self.arrays()
        av = voxel.tri_geometry(V, T)[1]
        vn = np.zeros_like(V)
        for k in range(3):
            np.add.at(vn, T[:, k], av)
        vn /= np.maximum(np.linalg.norm(vn, axis=1), 1e-20)[:, None]
        total, count = np.zeros_like(V), np.zeros(len(V))
        for k in range(3):                                   # each directed edge once: every neighbour once on a closed mesh
            np.add.at(total, T[:, k], V[T[:, (k + 1) % 3]])
            np.add.at(count, T[:, k], 1)
        free = np.array([not self.feat.get(int(v)) for v in used])
        step = total / np.maximum(count, 1)[:, None] - V
        step -= vn * np.einsum("ij,ij->i", step, vn)[:, None]
        new = V + 0.6 * step * free[:, None]
        new[free] = surface.project(new[free], vn[free], reach)
        for _ in range(3):                                   # take back moves that would fold a triangle over
            av2 = voxel.tri_geometry(new, T)[1]
            bad = np.einsum("ij,ij->i", av, av2) <= 0.3 * np.linalg.norm(av, axis=1) * np.linalg.norm(av2, axis=1)
            if not bad.any():
                break
            at = np.unique(T[bad])
            new[at] = V[at]
        for v, p in zip(used.tolist(), new.tolist()):
            self.P[v] = tuple(p)

    def slivers(self):
        for _ in range(3):
            changed = 0
            for i in range(len(self.tris)):
                t = self.tris[i]
                if not t or _quality(*(self.P[x] for x in t)) > 0.2:
                    continue
                edges = sorted((math.dist(self.P[t[k]], self.P[t[(k + 1) % 3]]), t[k], t[(k + 1) % 3]) for k in range(3))
                L, u, v = edges[0]
                done = False
                if L < 0.6 * self.target(i):
                    done = self.collapse(u, v) or self.collapse(v, u) or self.collapse(u, v, True) or self.collapse(v, u, True)
                if not done:
                    done = self.flip(edges[2][1], edges[2][2])
                changed += done
            if not changed:
                break


class _Surface:
    """Closest points on the original surface."""

    def __init__(self, V, T):
        self.V, self.T = V, T
        av = voxel.tri_geometry(V, T)[1]
        self.n = av / np.maximum(np.linalg.norm(av, axis=1), 1e-20)[:, None]

    def project(self, q, normals, reach):
        pi, ti, dist = voxel.near_triangles(q, self.V, self.T, reach)
        ok = np.einsum("ij,ij->i", self.n[ti], normals[pi]) > 0.5            # not onto the other side of a thin wall
        pi, ti, dist = pi[ok], ti[ok], dist[ok]
        order = np.lexsort((dist, pi))
        pi, ti = pi[order], ti[order]
        first = np.r_[True, pi[1:] != pi[:-1]] if len(pi) else np.zeros(0, bool)
        pi, ti = pi[first], ti[first]
        out = q.copy()
        out[pi] = _closest(q[pi], self.V[self.T[ti]])
        return out


def _closest(q, t):
    """Closest point of triangle t[k] (3,3) to q[k]."""
    a, b, c = t[:, 0], t[:, 1], t[:, 2]
    n = np.cross(b - a, c - a)
    nn = np.maximum(np.einsum("ij,ij->i", n, n), 1e-30)
    proj = q - n * (np.einsum("ij,ij->i", q - a, n) / nn)[:, None]
    inside = np.ones(len(q), bool)
    best, bd = proj.copy(), np.full(len(q), np.inf)
    for u, v in ((a, b), (b, c), (c, a)):
        e = v - u
        inside &= np.einsum("ij,ij->i", np.cross(e, proj - u), n) >= 0
        s = np.clip(np.einsum("ij,ij->i", q - u, e) / np.maximum(np.einsum("ij,ij->i", e, e), 1e-30), 0, 1)
        p = u + s[:, None] * e
        d = np.linalg.norm(q - p, axis=1)
        take = d < bd
        best[take], bd[take] = p[take], d[take]
    best[inside] = proj[inside]
    return best


def _ring_mean(V, T):
    total, n = np.zeros_like(V), np.zeros(len(V))
    for k in range(3):
        np.add.at(total, T[:, k], V[T[:, (k + 1) % 3]])
        np.add.at(n, T[:, k], 1)
    return total / np.maximum(n, 1)[:, None]


def uncoincide(V, T, gap):
    """Vertices of different sheets that (nearly) share a position stop any tetrahedron mesher: each is pulled back into its own
    sheet until they are about `gap` apart."""
    V = V.copy()
    for _ in range(3):
        pairs = cKDTree(V).query_pairs(gap, output_type="ndarray")
        if len(pairs):
            edges = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
            pairs = np.sort(pairs, axis=1)
            pairs = pairs[~np.isin(pairs[:, 0] * len(V) + pairs[:, 1], edges[:, 0] * len(V) + edges[:, 1])]
        if not len(pairs):
            break
        at = np.unique(pairs)
        way = _ring_mean(V, T) - V
        length = np.linalg.norm(way, axis=1)
        av = voxel.tri_geometry(V, T)[1]
        normal = np.zeros_like(V)
        for k in range(3):
            np.add.at(normal, T[:, k], av)
        normal /= np.maximum(np.linalg.norm(normal, axis=1), 1e-30)[:, None]
        flat = length < 2 * gap
        way[flat] = -normal[flat]
        way /= np.maximum(np.linalg.norm(way, axis=1), 1e-30)[:, None]
        V[at] += 0.7 * gap * way[at]
    return V


def _crossing(p, q, tri):
    """Does the segment p q pass through the inside of the triangle (vectorised)?"""
    a, d, e1, e2 = tri[:, 0], q - p, tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    h = np.cross(d, e2)
    det = np.einsum("ij,ij->i", e1, h)
    ok = np.abs(det) > 1e-14
    inv = np.where(ok, 1.0 / np.where(ok, det, 1), 0)
    s = p - a
    u = inv * np.einsum("ij,ij->i", s, h)
    k = np.cross(s, e1)
    v = inv * np.einsum("ij,ij->i", d, k)
    t = inv * np.einsum("ij,ij->i", e2, k)
    return ok & (u > 1e-7) & (v > 1e-7) & (u + v < 1 - 1e-7) & (t > 1e-7) & (t < 1 - 1e-7)


def defects(V, T, among=None):
    """Triangles folded onto a neighbour or passing through another one -> bool per triangle. among: only look for crossings of
    these triangle indices (with any other)."""
    bad = np.zeros(len(T), bool)
    cen, av = voxel.tri_geometry(V, T)
    n = av / np.maximum(np.linalg.norm(av, axis=1), 1e-30)[:, None]
    e = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    order = np.lexsort((e[:, 1], e[:, 0]))
    pair = np.tile(np.arange(len(T)), 3)[order].reshape(-1, 2)        # closed manifold: every edge exactly twice
    folded = np.einsum("ij,ij->i", n[pair[:, 0]], n[pair[:, 1]]) < -0.9
    bad[pair[folded].ravel()] = True
    radius = np.linalg.norm(V[T] - cen[:, None], axis=2).max(axis=1)
    ask = np.arange(len(T)) if among is None else among
    a, b, _ = voxel.near_triangles(cen[ask], V, T, float(np.percentile(radius, 99)))
    a = ask[a]
    keep = a != b if among is not None else a < b
    a, b = a[keep], b[keep]
    keep = ~(T[a][:, :, None] == T[b][:, None, :]).any(axis=(1, 2))
    a, b = a[keep], b[keep]
    A, B = V[T[a]], V[T[b]]
    hit = np.zeros(len(a), bool)
    for k in range(3):
        hit |= _crossing(A[:, k], A[:, (k + 1) % 3], B) | _crossing(B[:, k], B[:, (k + 1) % 3], A)
    bad[a[hit]] = bad[b[hit]] = True
    return bad


def relax(V, T, vertices):
    """Plain (shrinking) smoothing of a few vertices: unfolds and untangles them."""
    V = V.copy()
    V[vertices] += 0.6 * (_ring_mean(V, T)[vertices] - V[vertices])
    return V


def repair(V, T, gap, rounds=10):
    among = None
    for i in range(rounds):
        bad = defects(V, T, among)
        if not bad.any():
            break
        at = np.unique(T[bad])
        if i >= 3:                                              # stubborn: take the neighbours along
            at = np.unique(T[np.isin(T, at).any(axis=1)])
        V = uncoincide(relax(V, T, at), T, gap)
        touched = np.zeros(len(V), bool)
        touched[np.unique(T[np.isin(T, at).any(axis=1)])] = True
        among = np.nonzero(touched[T].any(axis=1))[0]            # only what moved can have new defects
    return V


def keep_volume(V, T, free, wanted, limit):
    """Re-meshing with longer edges than the surface's detail shifts the volume a little (chords of small voids and struts): move
    the free vertices along their normals, at most `limit`, until the volume is the body's again."""
    V = V.copy()
    for _ in range(2):
        av = voxel.tri_geometry(V, T)[1]
        normal = np.zeros_like(V)
        for k in range(3):
            np.add.at(normal, T[:, k], av / 3)                 # area vector per vertex: d(volume)/d(position)
        length = np.linalg.norm(normal, axis=1)
        area = float(length[free].sum())
        if not area > 0:
            break
        d = float(np.clip((wanted - voxel.mesh_volume(V, T)) / area, -limit, limit))
        V[free] += d * normal[free] / np.maximum(length[free], 1e-30)[:, None]
    return V


def remesh(V, T, F, size, default, passes=4):
    """-> (V, T, F) with well shaped triangles of about the wanted edge length; `size` {label: length} overrides `default`."""
    T = np.asarray(T, np.int64)
    gap = 0.015 * default
    V = uncoincide(np.asarray(V, float), T, gap)
    surface = _Surface(V, T)
    m = Remesher(V, T, F, size, default)
    for _ in range(passes):
        m.split()
        m.collapse_short()
        m.flips()
        m.smooth(surface, 0.4 * default)
    m.collapse_short()
    m.slivers()
    V, T, F, used = m.arrays()
    free = np.array([not m.feat.get(int(v)) for v in used])
    on_design = np.zeros(len(V), bool)
    on_design[T[F >= 0]] = True                                  # design faces stay exactly where they are
    wanted = voxel.mesh_volume(surface.V, surface.T)
    V = keep_volume(V, T, free & ~on_design, wanted, 0.08 * default)
    V, T, F = _drop_crumbs(V, T, F, default ** 3)
    return repair(uncoincide(V, T, gap), T, gap), T, F


# ---------------------------------------------------------------------------------------------- tetrahedra
def _shells(V, T):
    """Which closed shell each triangle belongs to."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    i, j = T[:, [0, 1, 2]].ravel(), T[:, [1, 2, 0]].ravel()
    label = connected_components(coo_matrix((np.ones(len(i), np.int8), (i, j)), shape=(len(V), len(V))), directed=False)[1]
    return np.unique(label[T[:, 0]], return_inverse=True)[1].reshape(-1)


def _drop_crumbs(V, T, F, limit):
    """Closed voids and loose bits smaller than `limit` mm3 only spoil the mesh."""
    shell = _shells(V, T)
    a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    vol = np.bincount(shell, np.einsum("ij,ij->i", a, np.cross(b, c)) / 6.0)
    keep = np.abs(vol[shell]) >= limit
    used, T2 = np.unique(T[keep], return_inverse=True)
    return V[used], T2.reshape(-1, 3), F[keep]


def _gmsh(V, T, algorithm, hmax, out):
    """Runs in the forked child: discrete closed surface -> linear tetrahedra, saved to `out`."""
    import gmsh
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.NumThreads", 1)
    # every shell is its own surface loop: closed voids must be holes of the volume around them, not filled
    shell = _shells(V, T)
    loops, signed, boxes = [], [], []
    for k in range(shell.max() + 1):
        tri = T[shell == k]
        ids = np.unique(tri)
        s = gmsh.model.addDiscreteEntity(2)
        gmsh.model.mesh.addNodes(2, s, (ids + 1).tolist(), V[ids].ravel())
        gmsh.model.mesh.addElementsByType(s, 2, [], (tri + 1).ravel())
        loops.append(gmsh.model.geo.addSurfaceLoop([s]))
        x = V[tri]
        signed.append(float(np.einsum("ij,ij->i", x[:, 0], np.cross(x[:, 1], x[:, 2])).sum() / 6))
        boxes.append((V[ids].min(axis=0), V[ids].max(axis=0)))
    outer = [k for k in range(len(loops)) if signed[k] > 0]
    holes = {k: [] for k in outer}
    for k in range(len(loops)):
        if signed[k] <= 0:
            around = [o for o in outer if (boxes[o][0] <= boxes[k][0]).all() and (boxes[o][1] >= boxes[k][1]).all()]
            holes[min(around or outer, key=lambda o: signed[o])].append(loops[k])
    vols = [gmsh.model.geo.addVolume([loops[o]] + holes[o]) for o in outer]
    gmsh.model.geo.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", hmax)
    gmsh.option.setNumber("Mesh.Algorithm3D", algorithm)
    gmsh.option.setNumber("Mesh.Optimize", 1)
    gmsh.model.mesh.generate(3)

    def quality():
        tags = gmsh.model.mesh.getElementsByType(4)[0]
        return np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSICN")) if len(tags) else np.zeros(0)

    q = quality()
    if len(q) and (q.min() <= 0 or np.percentile(q, 1) < 0.15):
        gmsh.model.mesh.optimize("Netgen")
        q = quality()
    tags, coords, _ = gmsh.model.mesh.getNodes()
    coords = np.asarray(coords, float).reshape(-1, 3)
    lookup = np.zeros(int(np.max(tags)) + 1, np.int64)
    lookup[np.asarray(tags, np.int64)] = np.arange(len(tags))
    tets = lookup[np.asarray(gmsh.model.mesh.getElementsByType(4)[1], np.int64)].reshape(-1, 4)
    np.savez(out, nodes=coords, tets=tets, quality=q)


def _in_child(V, T, algorithm, hmax, out, seconds):
    """gmsh can hang or crash on a bad surface: give it its own process and time limit. -> error text or None."""
    out.unlink(missing_ok=True)
    err = out.with_suffix(".err")
    err.unlink(missing_ok=True)
    sys.stdout.flush()
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            _gmsh(V, T, algorithm, hmax, out)
            code = 0
        except BaseException as ex:                     # noqa: B036 - the child must never return into the caller
            try:
                err.write_text(str(ex)[:200])
            except OSError:
                pass
        finally:
            os._exit(code)
    end = time.time() + seconds
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            break
        if time.time() > end:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            return f"gmsh needed more than {seconds:.0f} s"
        time.sleep(0.05)
    if status == 0 and out.is_file():
        return None
    return err.read_text() if err.is_file() else "gmsh crashed"


def _assemble(nodes, tets, surf_V, surf_T, surf_F):
    """Linear tetrahedra -> the C3D10 arrays of tet.npz; boundary triangles take the label of the surface triangle they are."""
    x = nodes[tets]
    six = np.einsum("ij,ij->i", x[:, 1] - x[:, 0], np.cross(x[:, 2] - x[:, 0], x[:, 3] - x[:, 0]))
    flip = six < 0
    tets[flip] = tets[flip][:, [0, 2, 1, 3]]
    used, tets = np.unique(tets, return_inverse=True)
    tets, nodes = tets.reshape(-1, 4), nodes[used]
    n = len(nodes)

    # boundary: tetrahedron faces that occur once, seen from outside
    faces = np.concatenate([tets[:, f] for f in ([0, 2, 1], [0, 1, 3], [1, 2, 3], [0, 3, 2])])
    s = np.sort(faces, axis=1)
    _, first, count = np.unique((s[:, 0] * n + s[:, 1]) * n + s[:, 2], return_index=True, return_counts=True)
    tri = faces[first[count == 1]]

    # which surface triangle each one is
    dist, near = cKDTree(surf_V).query(nodes[tri])
    ids = np.sort(near, axis=1)
    m = len(surf_V)
    want = np.sort(surf_T, axis=1)
    want = (want[:, 0] * m + want[:, 1]) * m + want[:, 2]
    order = np.argsort(want)
    have = (ids[:, 0] * m + ids[:, 1]) * m + ids[:, 2]
    at = np.minimum(np.searchsorted(want[order], have), len(want) - 1)
    hit = (want[order][at] == have) & (dist.max(axis=1) < 1e-6)
    label = np.where(hit, surf_F[order][at], -1)
    if not hit.all():                                                     # gmsh added points on the surface
        miss = ~hit
        cen = nodes[tri[miss]].mean(axis=1)
        label[miss] = surf_F[cKDTree(surf_V[surf_T].mean(axis=1)).query(cen)[1]]

    pairs = np.sort(np.concatenate([tets[:, [a, b]] for a, b in TET_EDGES]), axis=1)
    keys, inv = np.unique(pairs[:, 0] * n + pairs[:, 1], return_inverse=True)
    mids = (nodes[keys // n] + nodes[keys % n]) / 2
    tet10 = np.concatenate([tets, n + inv.reshape(6, -1).T], axis=1)
    tri6 = [tri]
    for a, b in ((0, 1), (1, 2), (2, 0)):
        p = np.sort(tri[:, [a, b]], axis=1)
        tri6.append((n + np.searchsorted(keys, p[:, 0] * n + p[:, 1]))[:, None])
    tri6 = np.concatenate(tri6, axis=1)
    av = voxel.tri_geometry(nodes, tri)[1]
    normal = av / np.maximum(np.linalg.norm(av, axis=1), 1e-30)[:, None]
    return np.concatenate([nodes, mids]), tet10, tri6, label.astype(np.int32), normal


def _label_areas(V, T, F):
    a = np.linalg.norm(voxel.tri_geometry(V, T)[1], axis=1)
    return {int(f): float(a[F == f].sum()) for f in np.unique(F) if f >= 0}


def mesh_stage(rundir, log=print):
    """result.npz + tet_job.json -> tet.npz + tet_info.json. Raises GenError when no attempt gives a usable mesh."""
    import manifold3d as m3

    from . import surface

    t_start = time.time()
    rundir = Path(rundir)
    job = json.loads((rundir / "tet_job.json").read_text())
    with np.load(rundir / job.get("body", "result.npz")) as z:
        V, T, F = np.asarray(z["V"], float), np.asarray(z["T"], np.int64), np.asarray(z["F"], np.int64)
    h = job.get("h")
    if not h:
        study = json.loads((rundir / "tet_study.json").read_text())
        h = voxel.grid_of(study, *voxel.load_design(study, rundir)[:2])[0]
    h = float(h)
    V, T, F = _drop_crumbs(V, T, F, (1.5 * h) ** 3)
    max_nodes = int(job.get("max_nodes") or MAX_NODES)
    needed = [int(f) for f in job.get("faces") or []]           # load and support faces
    volume = voxel.mesh_volume(V, T)
    if not volume > 0:
        raise GenError("the body has no volume")
    areas = _label_areas(V, T, F)
    supports = job.get("supports") or []
    missing = [f for f in needed if f not in areas and f not in supports]
    if missing:
        raise GenError(f"face {missing[0]} with a load is not on the body")
    if supports and not any(f in areas for f in supports):
        raise GenError("the shape does not reach any support")
    needed = [f for f in needed if f in areas]                  # a shape may leave a support unused
    area = float(np.linalg.norm(voxel.tri_geometry(V, T)[1], axis=1).sum())
    # element size: by the cell size, but within the node budget (10-node tetrahedra: about 1.6 nodes each, plus the surface)
    base = SIZE_CELLS * h
    budget = 0.8 * max_nodes
    while 1.7 * (volume / (0.12 * base ** 3)) + 1.5 * area / (0.43 * base ** 2) > budget:
        base *= 1.1
    if base > 3.5 * h:
        raise GenError(f"a tetrahedron mesh of this body would need more than {max_nodes} nodes: more than the memory allows")

    attempts, coarser = [], 1.0
    out = rundir / "tet_raw.npz"
    body = m3.Manifold(m3.Mesh64(vert_properties=np.ascontiguousarray(V), tri_verts=np.ascontiguousarray(T, np.uint64)))
    for tol, factor, algorithm in LADDER:
        left = TOTAL_SECONDS - (time.time() - t_start)
        if left < 10:
            break
        t0 = time.time()
        L = base * factor * coarser
        if factor < 0.7 and 1.7 * (volume / (0.12 * L ** 3)) + 1.5 * area / (0.43 * L ** 2) > budget:
            continue                                                # only shapes that stay within the node budget
        note = {"simplify": tol, "size": round(L, 4), "algorithm": algorithm}
        attempts.append(note)
        try:
            if body.status() == m3.Error.NoError and not body.is_empty():
                Vs, Ts = voxel.mesh_of(body.simplify(tol * h))
                Fs = surface.map_faces(Vs, Ts, V, T, F, max(1.5 * tol * h, surface.FACE_TOL))
            else:
                Vs, Ts, Fs = V, T, F
            # small faces (holes, small pads) need smaller elements to keep their area
            size = {f: min(L, max(1.2 * math.sqrt(a) / 3, 0.6 * h)) for f, a in _label_areas(Vs, Ts, Fs).items()}
            Vr, Tr, Fr = remesh(Vs, Ts, Fs, size, L)
            note["triangles"] = int(len(Tr))
            note["remesh_s"] = round(time.time() - t0, 2)
            why = _in_child(Vr, Tr, algorithm, 1.3 * L, out, min(TRY_SECONDS, left))
            for fix in range(LOCAL_FIXES):              # gmsh says where it fails: smooth that spot and try again
                spot = re.search(r"(?:near|at point) \(([^)]*)\)", why or "")
                if not spot or TOTAL_SECONDS - (time.time() - t_start) < 10:
                    break
                point = np.array([float(x) for x in spot.group(1).split(",")])
                at = np.nonzero(np.linalg.norm(Vr - point, axis=1) < (0.8 + 0.2 * fix) * L)[0]
                Vr = uncoincide(relax(Vr, Tr, at), Tr, 0.015 * L)
                Vr = repair(Vr, Tr, 0.015 * L, rounds=3)
                note["local_fixes"] = fix + 1
                why = _in_child(Vr, Tr, algorithm, 1.3 * L, out, min(TRY_SECONDS, left))
            if why:
                note["failed"] = why
                log(f"tet attempt {len(attempts)}: {why}")
                continue
            with np.load(out) as z:
                nodes, tets, q = z["nodes"], z["tets"].copy(), z["quality"]
            out.unlink()
            if not len(tets):
                note["failed"] = "no tetrahedra"
                continue
            nodes10, tet10, tri6, label, normal = _assemble(nodes, tets, Vr, Tr, Fr)
            x = nodes10[tet10[:, :4]]
            vol = np.einsum("ij,ij->i", x[:, 1] - x[:, 0], np.cross(x[:, 2] - x[:, 0], x[:, 3] - x[:, 0])) / 6
            p1 = float(np.percentile(q, 1))
            note.update(nodes=int(len(nodes10)), min_sicn=round(float(q.min()), 5), p1_sicn=round(p1, 4))
            got = _label_areas(nodes10, tri6[:, :3], label)
            bad_face = [f for f in needed if abs(got.get(f, 0) - areas[f]) > 0.05 * areas[f]]
            if len(nodes10) > max_nodes:
                note["failed"] = f"{len(nodes10)} nodes, more than {max_nodes}"
                coarser *= 1.05 * (len(nodes10) / max_nodes) ** (1 / 3)
            elif q.min() <= 0 or vol.min() <= 0:
                note["failed"] = "inverted elements"
            elif p1 <= MIN_P1:
                note["failed"] = f"poor elements (1 % below {p1:.3f})"
            elif abs(vol.sum() / volume - 1) > 0.01:
                note["failed"] = f"volume off by {vol.sum() / volume - 1:+.1%}"
            elif bad_face:
                f = bad_face[0]
                note["failed"] = f"face {f} has area {got.get(f, 0):.1f} instead of {areas[f]:.1f} mm2"
            if note.get("failed"):
                log(f"tet attempt {len(attempts)}: {note['failed']}")
                continue
        except GenError:
            raise
        except MemoryError:
            note["failed"] = "out of memory"
            coarser *= 1.2
            continue
        tmp = rundir / "tet.tmp.npz"
        np.savez(tmp, nodes=nodes10, tets=tet10, tri6=tri6, tri_face=label, tri_normal=normal, quality=q)
        os.replace(tmp, rundir / "tet.npz")
        info = {"nodes": int(len(nodes10)), "tets": int(len(tet10)), "size_mm": round(L, 4), "h_mm": h, "min_sicn": float(q.min()), "p1_sicn": p1,
                "volume_mm3": float(vol.sum()), "body_volume_mm3": volume, "seconds": round(time.time() - t_start, 2),
                "attempts": attempts}
        (rundir / "tet_info.json").write_text(json.dumps(info))
        log(f"tet mesh: {info['nodes']} nodes, {info['tets']} tetrahedra after {len(attempts)} attempt(s), {info['seconds']} s")
        return info
    (rundir / "tet_info.json").write_text(json.dumps({"attempts": attempts, "seconds": round(time.time() - t_start, 2)}))
    raise GenError(f"no usable tetrahedron mesh of this shape after {len(attempts)} attempts "
                   f"({attempts[-1].get('failed', 'out of time') if attempts else 'out of time'})")


# ---------------------------------------------------------------------------------------------- CalculiX
def write_inp(path, mesh, job, design, material):
    """One *STATIC step per load case. -> (fixed node ids, per case the nodal forces (n,3), own weight
    included)."""
    from ..sim import materials

    nodes, tets, tri6, tface = mesh["nodes"], mesh["tets"], mesh["tri6"], mesh["tri_face"]
    Vd, Td, Fd, info = design
    density = float(material["density"])
    out = ["*HEADING", "Clad generative check (mm, N, MPa, tonne)", "*NODE, NSET=NALL"]
    out += [f"{i + 1}, {x:.9g}, {y:.9g}, {z:.9g}" for i, (x, y, z) in enumerate(nodes.tolist())]
    out.append("*ELEMENT, TYPE=C3D10, ELSET=EB")
    order = tets[:, [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]] + 1        # gmsh -> CalculiX
    out += [f"{i + 1}, " + ", ".join(map(str, row)) for i, row in enumerate(order.tolist())]
    out += ["*MATERIAL, NAME=M", "*ELASTIC", f"{float(material['E']):.8g}, {float(material['nu']):.8g}",
            "*DENSITY", f"{density * 1e-9:.8g}", "*SOLID SECTION, ELSET=EB, MATERIAL=M"]
    supports = sorted({int(f) for s in job["supports"] for f in s.get("faces") or []})
    fixed = np.unique(tri6[np.isin(tface, supports)])
    if not len(fixed):
        raise GenError("the support faces are not on the tetrahedron mesh")
    ids = (fixed + 1).tolist()
    out.append("*NSET, NSET=NFIX")
    out += [", ".join(map(str, ids[i:i + 12])) for i in range(0, len(ids), 12)]
    out += ["*BOUNDARY", "NFIX, 1, 3"]
    fixed_mask = np.zeros(len(nodes), bool)
    fixed_mask[fixed] = True
    t = nodes[tets[:, :4]]
    evol = np.abs(np.einsum("ij,ij->i", t[:, 1] - t[:, 0], np.cross(t[:, 2] - t[:, 0], t[:, 3] - t[:, 0]))) / 6
    share = np.concatenate([np.full(4, -1 / 20), np.full(6, 1 / 5)])          # consistent loads of a C3D10 under gravity
    node_volume = np.zeros(len(nodes))                                        # the same, gathered per node (sums to the volume)
    np.add.at(node_volume, tets.ravel(), (evol[:, None] * share).ravel())

    sums = []
    for c in job["cases"]:
        force = np.zeros((len(nodes), 3))
        grav = np.zeros(3)                                    # in units of g
        for ld in c["loads"]:
            what = f"load '{ld.get('name') or ld['id']}'"
            if ld["kind"] == "weight":
                d = voxel._unit(voxel._dir(ld, [0, 0, -1]), what)
                grav += d * float(ld.get("g", 1.0))
                continue
            sel = np.isin(tface, ld.get("faces") or [])
            if not sel.any():
                raise GenError(f"{what}: its faces are not on the tetrahedron mesh")
            force += voxel.face_nodal_forces(Vd, Td, Fd, ld["faces"], ld, info, nodes, tris=tri6[sel])
        out += ["*STEP", "*STATIC", "*CLOAD, OP=NEW"]
        for n in np.nonzero(np.abs(force).max(axis=1) > 0)[0].tolist():
            out += [f"{n + 1}, {d + 1}, {force[n, d]:.10g}" for d in range(3) if force[n, d] != 0.0]
        out.append("*DLOAD, OP=NEW")
        mag = float(np.linalg.norm(grav))
        per_volume = grav * density * 1e-9 * materials.G_MM_S2                   # N per mm3
        if mag > 0 and density > 0:
            g = grav / mag
            out.append(f"EB, GRAV, {materials.G_MM_S2 * mag:.8g}, {g[0]:.8g}, {g[1]:.8g}, {g[2]:.8g}")
        out += ["*NODE FILE", "U", "*EL FILE", "S", "*NODE PRINT, NSET=NFIX, TOTALS=YES", "RF", "*END STEP"]
        force += node_volume[:, None] * per_volume                 # for the reaction check: everything that acts on the nodes
        sums.append(force)
    Path(path).write_text("\n".join(out) + "\n")
    return fixed, sums


def read_steps(rundir, n_nodes, n_cases):
    """job.frd and job.dat of a job with several steps, one step at a time through the sim solver's readers."""
    from ..sim.solvers import SolverError, ccx

    rundir = Path(rundir)
    part = rundir / "step.tmp"
    us, ss, buf, seen = [], [], [], set()

    def done():
        part.write_text("".join(buf))
        u, s = ccx.read_frd(part, n_nodes)
        us.append(u)
        ss.append(s)
        buf.clear()
        seen.clear()

    name = None
    with open(rundir / "job.frd", errors="replace") as f:
        for ln in f:
            if ln.startswith(" -4"):
                name = ln[5:13].strip()
            buf.append(ln)
            if ln.startswith(" -3") and name:
                seen.add(name)
                name = None
                if {"DISP", "STRESS"} <= seen:
                    done()
    if len(us) != n_cases:
        part.unlink(missing_ok=True)
        raise SolverError(f"the solver gave results for {len(us)} of {n_cases} load cases")
    reactions = []
    for chunk in (rundir / "job.dat").read_text(errors="replace").split("forces (fx,fy,fz) for set NFIX")[1:]:
        rows = [ln.split() for ln in chunk.split("total force")[0].splitlines()[1:]]
        rows = [r for r in rows if len(r) == 4]
        rf = np.zeros((n_nodes, 3))
        rf[np.array([int(r[0]) - 1 for r in rows])] = [[float(x) for x in r[1:]] for r in rows]
        reactions.append(rf)
    part.unlink(missing_ok=True)
    return us, ss, reactions


# ---------------------------------------------------------------------- stresses
def element_gradients(nodes, tets):
    """Straight-sided tetrahedra: gradients of the four barycentric coordinates (m,4,3) and volumes (m,)."""
    x = nodes[tets[:, :4]]
    edges = x[:, 1:] - x[:, :1]
    inv = np.linalg.inv(edges)                                   # edges @ inv = 1: the columns are grad L1..L3
    g = np.transpose(inv, (0, 2, 1))
    return np.concatenate([-g.sum(axis=1, keepdims=True), g], axis=1), np.abs(np.linalg.det(edges)) / 6


def element_stress(grad, tets, u, E, nu, bary):
    """Stress (m,k,6: xx yy zz xy yz zx) of every element at the barycentric points `bary` (k,4)."""
    lam, mu = E * nu / ((1 + nu) * (1 - 2 * nu)), E / (2 * (1 + nu))
    ue = u[tets]                                                 # (m,10,3)
    out = np.empty((len(tets), len(bary), 6))
    for k, L in enumerate(np.asarray(bary, float)):
        dN = np.empty((len(tets), 10, 3))
        dN[:, :4] = (4 * L - 1)[None, :, None] * grad
        for j, (a, b) in enumerate(TET_EDGES):
            dN[:, 4 + j] = 4 * (L[b] * grad[:, a] + L[a] * grad[:, b])
        H = np.einsum("mni,mnj->mij", ue, dN)                    # du_i / dx_j
        eps = (H + np.transpose(H, (0, 2, 1))) / 2
        sig = 2 * mu * eps + lam * np.trace(eps, axis1=1, axis2=2)[:, None, None] * np.eye(3)
        out[:, k] = sig[:, [0, 1, 2, 0, 1, 2], [0, 1, 2, 1, 2, 0]]
    return out


def _node_points():
    """Barycentric coordinates of the ten nodes."""
    out = np.zeros((10, 4))
    out[:4] = np.eye(4)
    for j, (a, b) in enumerate(TET_EDGES):
        out[4 + j, [a, b]] = 0.5
    return out


def nodal_stress(nodes, tets, good, u, E, nu):
    """Stress at the nodes averaged over the good elements only (as CalculiX averages over all of them). A node that touches no
    good element takes the mean of its neighbours. -> (n,6)"""
    grad, _ = element_gradients(nodes, tets[good])
    values = element_stress(grad, tets[good], u, E, nu, _node_points())
    total, count = np.zeros((len(nodes), 6)), np.zeros(len(nodes))
    np.add.at(total, tets[good].ravel(), values.reshape(-1, 6))
    np.add.at(count, tets[good].ravel(), 1)
    have = count > 0
    total[have] /= count[have][:, None]
    rest = tets[~good]
    for _ in range(20):
        if have[rest].all():
            break
        known = have[rest]                                       # (k,10)
        n_known = known.sum(axis=1)
        use = n_known > 0
        mean = (total[rest] * known[:, :, None]).sum(axis=1)[use] / n_known[use, None]
        add, times = np.zeros((len(nodes), 6)), np.zeros(len(nodes))
        np.add.at(add, rest[use].ravel(), np.repeat(mean, 10, axis=0))
        np.add.at(times, rest[use].ravel(), 1)
        new = ~have & (times > 0)
        total[new] = add[new] / times[new][:, None]
        have |= new
    return total


def read_stage(rundir):
    """tet.npz + job.frd + job.dat -> tet_solution.npz: per case displacement, recovered stress, reaction and load sums."""
    rundir = Path(rundir)
    study = json.loads((rundir / "tet_study.json").read_text())
    with np.load(rundir / "tet.npz") as z:
        nodes, tets, quality = z["nodes"], z["tets"], z["quality"]
    with np.load(rundir / "tet_deck.npz") as z:
        fixed, forces = z["fixed"], z["forces"]
    us, _, rf = read_steps(rundir, len(nodes), len(forces))
    if len(rf) != len(us):
        raise GenError("CalculiX gave no reaction forces")
    good = quality >= MIN_P1
    mat = study["material"]
    out = {k: [] for k in ("u", "stress", "reaction", "applied", "moment", "reaction_moment")}
    for u, force, r in zip(us, forces, rf):
        react = r[fixed] - force[fixed]                          # RF leaves out loads that act directly on the fixed nodes
        out["u"].append(u)
        out["stress"].append(nodal_stress(nodes, tets, good, u, float(mat["E"]), float(mat["nu"])))
        out["reaction"].append(react.sum(axis=0))
        out["applied"].append(force.sum(axis=0))
        out["moment"].append(np.cross(nodes, force).sum(axis=0))
        out["reaction_moment"].append(np.cross(nodes[fixed], react).sum(axis=0))
    np.savez(rundir / "tet_solution.npz", excluded=int((~good).sum()), **{k: np.array(v) for k, v in out.items()})


# ---------------------------------------------------------------------- results (the files of check.voxel_check)
def surface_weights(points, nodes, tri6, reach):
    """Where points of the body surface sit on the tetrahedron mesh: (n,6) node ids and quadratic shape function weights."""
    from .voxel import near_triangles
    tri = tri6[:, :3]
    pi, ti, dist = near_triangles(points, nodes, tri, reach)
    order = np.lexsort((dist, pi))
    pi, ti = pi[order], ti[order]
    first = np.r_[True, pi[1:] != pi[:-1]] if len(pi) else np.zeros(0, bool)
    pi, ti = pi[first], ti[first]
    ids, w = np.zeros((len(points), 6), np.int64), np.zeros((len(points), 6))
    t = nodes[tri[ti]]
    p = _closest(points[pi], t)
    e1, e2, d = t[:, 1] - t[:, 0], t[:, 2] - t[:, 0], p - t[:, 0]
    a, b, c = (e1 * e1).sum(1), (e1 * e2).sum(1), (e2 * e2).sum(1)
    d1, d2 = (d * e1).sum(1), (d * e2).sum(1)
    den = np.maximum(a * c - b * b, 1e-30)
    L1, L2 = (c * d1 - b * d2) / den, (a * d2 - b * d1) / den
    L = np.stack([1 - L1 - L2, L1, L2], axis=1)
    ids[pi] = tri6[ti]
    w[pi, :3] = L * (2 * L - 1)
    for j, (x, y) in enumerate(((0, 1), (1, 2), (2, 0))):
        w[pi, 3 + j] = 4 * L[:, x] * L[:, y]
    lost = np.ones(len(points), bool)
    lost[pi] = False
    if lost.any():                                               # dropped crumbs and voids: the nearest surface node
        used = np.unique(tri6)
        ids[lost] = used[cKDTree(nodes[used]).query(points[lost])[1]][:, None]
        w[lost, 0] = 1
    return ids, w


def cavity_vertices(V, T):
    """Vertex ids on the walls of closed cavities (the shells that face inwards)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    i, j = T.ravel(), T[:, [1, 2, 0]].ravel()
    n, label = connected_components(coo_matrix((np.ones(len(i), np.int8), (i, j)), shape=(len(V), len(V))), directed=False)
    a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    vol = np.bincount(label[T[:, 0]], np.einsum("ij,ij->i", a, np.cross(b, c)) / 6.0, minlength=n)
    return np.nonzero((vol < -1e-6)[label])[0]


def write_results(rundir):
    """tet.npz + tet_solution.npz -> case_<i>.bin and results.json, the layout and keys of the voxel check."""
    from ..sim.post import von_mises
    from . import check

    rundir = Path(rundir)
    job = json.loads((rundir / "tet_study.json").read_text())
    info = json.loads((rundir / "tet_info.json").read_text())
    with np.load(rundir / "check_in.npz") as z:
        V, T, F = np.asarray(z["V"], float), np.asarray(z["T"], np.int64), np.asarray(z["F"], np.int64)
    with np.load(rundir / "tet.npz") as z:
        nodes, tets, tri6, tface = z["nodes"], z["tets"], z["tri6"], z["tri_face"]
    with np.load(rundir / "tet_solution.npz") as z:
        sol = {k: z[k] for k in z.files}
    mat = job["material"]
    density = float(mat["density"])
    strength = float(mat["strength"]) * (float(mat.get("knockdown") or 1.0) if mat.get("printed") else 1.0)
    volume = abs(voxel.mesh_volume(V, T))
    h = float(info["h_mm"])
    diag = float(np.linalg.norm(V.max(axis=0) - V.min(axis=0))) or 1.0
    ids, weights = surface_weights(V, nodes, tri6, max(0.5 * info["size_mm"], 0.3))
    face_of_vertex = np.full(len(V), -1)
    for k in range(3):
        m = F >= 0
        face_of_vertex[T[m, k]] = F[m]

    def tree_of(faces):
        sel = np.isin(tface, sorted(faces))
        return cKDTree(nodes[np.unique(tri6[sel])]) if sel.any() else None

    support_tree = tree_of({int(f) for s in job["supports"] for f in s.get("faces") or []})
    on_surface = np.unique(tri6)
    order = np.concatenate([on_surface, np.setdiff1d(np.arange(len(nodes)), on_surface)])      # ties: report the surface
    excluded = int(sol["excluded"])
    surface_node = np.zeros(len(nodes), bool)
    surface_node[on_surface] = True
    walls = cavity_vertices(V, T)
    cavity_tree = cKDTree(V[walls]) if len(walls) else None
    cases_out = []
    for i, c in enumerate(job["cases"]):
        u, vm = sol["u"][i], von_mises(sol["stress"][i])
        um = np.linalg.norm(u, axis=1)
        disp = (u[ids] * weights[:, :, None]).sum(axis=1)
        vm_v = np.maximum((vm[ids] * weights).sum(axis=1), 0)     # quadratic weights can undershoot
        um_v = np.linalg.norm(disp, axis=1)
        top_vm, top_u = int(order[np.argmax(vm[order])]), int(np.argmax(um))
        check.pin_peaks(V, vm_v, [nodes[top_vm]], [vm[top_vm]])      # the mesh governs, not its samples on V
        check.pin_peaks(V, um_v, [nodes[top_u]], [um[top_u]])
        applied, react = sol["applied"][i], sol["reaction"][i]
        moment, react_moment = sol["moment"][i], sol["reaction_moment"][i]
        scale = max(np.linalg.norm(applied), np.linalg.norm(moment - np.cross(nodes.mean(axis=0), applied)) / diag, 1e-12)
        reaction = {"sum": [float(f"{x:.6g}") for x in react], "applied": [float(f"{x:.6g}") for x in applied],
                    "applied_moment": [float(f"{x:.6g}") for x in moment],
                    "moment_sum": [float(f"{x:.6g}") for x in react_moment],
                    "error_pct": round(float(np.linalg.norm(react + applied) / scale * 100), 3),
                    "moment_error_pct": round(float(np.linalg.norm(react_moment + moment) / (scale * diag) * 100), 3)}
        load_tree = tree_of({int(f) for ld in c["loads"] if ld["kind"] != "weight" for f in ld.get("faces") or []})
        spots = []
        for n in order[np.argsort(-vm[order], kind="stable")][:6000]:
            if len(spots) >= 3:
                break
            x = nodes[n]
            if any(np.linalg.norm(x - np.asarray(s["point"])) < max(3 * h, 0.04 * diag) for s in spots):
                continue
            where = "surface"
            if not surface_node[n]:                             # a wall of a closed cavity is surface too, and is drawn
                where = "inside"
            elif cavity_tree is not None and cavity_tree.query(x)[0] < h:
                where = "inside, at a closed cavity"
            if support_tree is not None and support_tree.query(x)[0] < 2 * h:
                where = "support"
            elif load_tree is not None and load_tree.query(x)[0] < 2 * h:
                where = "load"
            near = int(np.argmin(np.linalg.norm(V - x, axis=1)))
            spots.append({"value": float(f"{vm[n]:.5g}"), "point": [round(float(v), 2) for v in x],
                          "face": int(face_of_vertex[near]) if face_of_vertex[near] >= 0 else None, "where": where,
                          "singular": where in ("support", "load")})
        check.pin_peaks(V, vm_v, [s["point"] for s in spots], [s["value"] for s in spots])
        sf = strength / float(vm[top_vm]) if vm[top_vm] > 1e-12 else None
        cases_out.append({"id": c["id"], "name": c["name"],
                          "max_vm": {"value": float(f"{vm[top_vm]:.6g}"), "point": [round(float(x), 3) for x in nodes[top_vm]]},
                          "max_disp": {"value": float(f"{um[top_u]:.6g}"), "point": [round(float(x), 3) for x in nodes[top_u]]},
                          "safety_factor": None if sf is None else round(sf, 3), "reliable": True,
                          "reaction": reaction, "hotspots": spots})
        blob = b"".join(np.asarray(a, "<f4").tobytes() for a in (V, disp, vm_v, um_v)) + T.astype("<u4").tobytes() + \
            F.astype("<i4").tobytes() + np.zeros(len(T), "<i4").tobytes()
        (rundir / f"case_{i}.bin").write_bytes(blob)

    with_sf = [(c["safety_factor"], k) for k, c in enumerate(cases_out) if c["safety_factor"] is not None]
    worst = min(with_sf)[1] if with_sf else 0
    notes = ["Peaks at supports, load faces and sharp corners can be numerical: judge a single spot with care."]
    notes += [f"Support '{s.get('name') or s.get('id')}' holds nothing: the shape does not reach it." for s in job["supports"]
              if not np.isin(F, s.get("faces") or []).any()]
    if excluded:
        notes.append(f"{excluded} of {len(tets)} elements are too flat to give a reliable stress and were left out of the stress "
                     "values.")
    n_void, v_void = check.cavities(V, T)
    if n_void:
        notes.append(f"The shape has {n_void} closed cavit{'y' if n_void == 1 else 'ies'} ({v_void:.3g} mm3 in total): they trap "
                     "powder or resin and support inside them cannot be removed.")
    summary = {"cavities": {"count": n_void, "volume_mm3": round(v_void, 2)}, "method": "ccx", "approximate": False,
               "safety_margin": 1.0, "reliable": True,
               **check.wall_report(V, T)[2],
               "cases": cases_out, "safety_factor": cases_out[worst]["safety_factor"], "worst_case": cases_out[worst]["id"],
               "mass_g": round(volume * density / 1000.0, 3), "volume_mm3": round(volume, 2), "check_cells": int(len(tets)),
               "check_cell_mm": round(float(info["size_mm"]), 5), "nodes": int(len(nodes)), "elements": int(len(tets)),
               "excluded_elements": excluded, "notes": notes}
    layout = {"vertices": int(len(V)), "triangles": int(len(T)), "has_body": True, "bodies": 1,
              "bbox": [V.min(axis=0).round(4).tolist(), V.max(axis=0).round(4).tolist()]}
    (rundir / "results.json").write_text(json.dumps({"check": summary, "layout": layout}))
    return summary


# ---------------------------------------------------------------------- server side
def _stage(stage, rundir, ctl, timeout, mem_mb, log):
    """One sandboxed stage of this module. GenError with its message, runner.Cancelled."""
    from .. import sandbox
    from .runner import Cancelled as RunCancelled

    errors = []

    def line(ln):
        if ln.startswith("ERROR: "):
            errors.append(ln[7:].strip())
        elif ln.strip():
            log(ln[:500])

    if ctl is not None and ctl.cancelled:
        raise RunCancelled()
    res = sandbox.run(["server.gen.tetcheck", str(rundir), stage], rw_dir=rundir, timeout=timeout, mem_mb=mem_mb, ctl=ctl,
                      on_line=line, env={"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"})      # the mesh stage forks
    if ctl is not None and ctl.cancelled:
        raise RunCancelled()
    if errors:
        raise GenError(errors[-1])
    what = {"mesh": "meshing the result", "read": "reading the solution", "post": "writing the check results"}[stage]
    if res.timed_out:
        raise GenError(f"{what} took too long")
    if res.sandbox_error or res.returncode != 0:
        raise GenError(res.sandbox_error or f"{what} failed (out of memory?)")


def ccx_check(rundir, job, V, T, F, ctl=None, log=print):
    """The CalculiX method of check.run_check: same inputs, files and summary as the voxel method, plus nodes, elements and
    excluded_elements. Raises GenError (check with voxels instead) and runner.Cancelled."""
    rundir = Path(rundir)
    mem_mb = int(job.get("mem_mb") or 2560)
    (rundir / "job.json").write_text(json.dumps(job))
    np.savez(rundir / "check_in.npz", V=np.asarray(V, np.float64), T=np.asarray(T, np.int32), F=np.asarray(F, np.int32))
    (rundir / "results.json").unlink(missing_ok=True)
    try:
        run(rundir, job, voxel.load_design(job, rundir), ctl=ctl, mem_mb=mem_mb, log=log, body="check_in.npz")
        _stage("post", rundir, ctl, 300, mem_mb, log)
        try:
            return json.loads((rundir / "results.json").read_text())["check"]
        except (OSError, ValueError, KeyError):
            raise GenError("the CalculiX check left no results") from None
    finally:                                                    # tens of MB per run: only tet_info.json stays
        for name in SCRATCH:
            (rundir / name).unlink(missing_ok=True)


def run(rundir, job, design, ctl=None, timeout=600, mem_mb=2560, log=print, body="result.npz"):
    """Mesh rundir/<body> (V, T, F) and solve every load case of `job` with CalculiX. design = (V, T, F, faces info) of the design
    space. -> {u: [(n,3)], stress: [(n,6): xx yy zz xy yz zx, good elements only], reaction: [(3,)], applied: [(3,)], nodes,
    tets, tri6, tri_face, tri_normal, info}. Raises GenError when there is no usable mesh or solution (the caller then checks
    with voxels), and runner.Cancelled."""
    from ..sim import materials
    from ..sim.solvers import Cancelled, SolverError
    from ..sim.solvers.ccx import CcxSolver
    from .runner import Cancelled as RunCancelled

    rundir = Path(rundir)
    solver = CcxSolver()
    ok, msg = solver.available()
    if not ok:
        raise GenError(msg)
    try:
        material = materials.resolve(job["material"])
    except ValueError as ex:
        raise GenError(str(ex)) from None
    Vd, Td, Fd, info = design
    np.savez(rundir / "tet_design.npz", V=Vd, T=Td, F=Fd)
    (rundir / "tet_faces.json").write_text(json.dumps(info))
    (rundir / "tet_study.json").write_text(json.dumps(dict(job, material=material, design="tet_design.npz",
                                                           faces="tet_faces.json")))
    try:
        h = float(json.loads((rundir / "prep.json").read_text())["cell_mm"])
    except (OSError, ValueError, KeyError):
        h = None                                                 # the mesh stage works it out
    held = {int(f) for s in job["supports"] for f in s.get("faces") or []}
    faces = {int(f) for c in job["cases"] for ld in c["loads"] if ld["kind"] != "weight" for f in ld.get("faces") or []}
    held, faces = held - faces, faces | held                    # a face with a load must be on the body, a support need not be
    (rundir / "tet_job.json").write_text(json.dumps({"h": h, "material": material, "max_nodes": max_nodes_for(mem_mb),
                                                     "faces": sorted(faces), "supports": sorted(held),
                                                     "body": body, "deck": True}))
    for name in ("tet.npz", "tet_info.json", "tet_deck.npz", "tet_solution.npz", "job.inp", "job.frd", "job.dat"):
        (rundir / name).unlink(missing_ok=True)

    t0 = time.time()
    _stage("mesh", rundir, ctl, min(timeout, TOTAL_SECONDS + TRY_SECONDS), mem_mb, log)
    mesh_s = time.time() - t0
    log("solving with CalculiX")
    t0 = time.time()
    try:
        solver._run(rundir, ctl, max(timeout - mesh_s, 30), mem_mb, lambda ln: None)
    except Cancelled:
        raise RunCancelled() from None
    except SolverError as ex:
        raise GenError(str(ex)) from None
    solve_s = time.time() - t0
    _stage("read", rundir, ctl, 300, mem_mb, log)
    with np.load(rundir / "tet.npz") as z:
        mesh = {k: z[k] for k in ("nodes", "tets", "tri6", "tri_face", "tri_normal")}
    with np.load(rundir / "tet_solution.npz") as z:
        out = {k: list(z[k]) for k in ("u", "stress", "reaction", "applied")}
        excluded = int(z["excluded"])
    facts = json.loads((rundir / "tet_info.json").read_text())
    facts.update(mesh_s=round(mesh_s, 2), solve_s=round(solve_s, 2), excluded_elements=excluded)
    (rundir / "tet_info.json").write_text(json.dumps(facts))
    diag = float(np.linalg.norm(np.ptp(mesh["nodes"], axis=0))) or 1.0
    if any(float(np.abs(x).max()) > 50 * diag for x in out["u"]):
        raise GenError("the CalculiX solution is unstable: part of the mesh is not held by a support")
    return {**out, "info": facts, **mesh}


def deck_stage(rundir):
    """tet.npz + tet_study.json -> job.inp and tet_deck.npz (fixed nodes, nodal forces per case)."""
    rundir = Path(rundir)
    study = json.loads((rundir / "tet_study.json").read_text())
    with np.load(rundir / "tet.npz") as z:
        mesh = {k: z[k] for k in z.files}
    fixed, forces = write_inp(rundir / "job.inp", mesh, study, voxel.load_design(study, rundir), study["material"])
    np.savez(rundir / "tet_deck.npz", fixed=fixed, forces=np.array(forces))


def main(argv):
    stage = argv[2] if len(argv) == 3 else "mesh"
    if len(argv) not in (2, 3) or stage not in ("mesh", "read", "post"):
        print("usage: python -m server.gen.tetcheck <rundir> [mesh|read|post]", file=sys.stderr)
        return 2
    try:
        rundir = Path(argv[1])
        if stage == "mesh":
            mesh_stage(rundir, log=lambda s: print(s, flush=True))
            if json.loads((rundir / "tet_job.json").read_text()).get("deck"):
                deck_stage(rundir)
        elif stage == "read":
            read_stage(rundir)
        else:
            write_results(rundir)
    except GenError as ex:
        print(f"ERROR: {' '.join(str(ex).split())}", flush=True)
        return 1
    except MemoryError:
        print("ERROR: ran out of memory in the CalculiX check", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
