"""Element size and size estimates shared by the server (before a run) and the mesher worker (inside the sandbox).
Pure python/math: no gmsh, no numpy needed. Units: mm."""
import math

LEVELS = {"coarse": dict(div=12.0, thick=1.2, curv=8), "medium": dict(div=22.0, thick=2.0, curv=12),
          "fine": dict(div=40.0, thick=3.5, curv=18)}
TET_VOL = 1 / (6 * math.sqrt(2))      # volume of a regular tetrahedron with edge 1


def auto_size(diag, bbox_dims, level, override, thin_hint=None):
    """Element size in mm from the bounding box and the smallest overall dimension (thin plates and beams need >= 2 elements
    through the thickness), never below diag/220."""
    if override:
        return float(override)
    L = LEVELS[level]
    h = diag / L["div"]
    dims = sorted(d for d in bbox_dims if d > 1e-6)
    if dims:
        h = min(h, dims[0] / L["thick"])
    if thin_hint:
        h = min(h, thin_hint / L["thick"])
    return max(h, diag / 220.0)


def est_tets(volume, h):
    """Tetrahedra of edge h that fill the volume (the real mesh has about 0.58 of them: gmsh grows elements beyond h)."""
    return volume / (TET_VOL * h ** 3)


def est_elements(tets):
    return tets * 0.58


def est_dof(tets):
    """Quadratic tetrahedra carry about 1.5 nodes per element, 3 DOF per node (calibrated on boxes at 2.5 to 6 mm)."""
    return est_elements(tets) * 1.53 * 3


def est_mem_mb(dof):
    """CalculiX/SPOOLES peak memory of a solve: measured 185 MB at 22k, 486 MB at 45k, 947 MB at 76k DOF (a direct solver:
    memory grows like dof^1.3)."""
    return 30.0 + 3.85e-4 * dof ** 1.31


def body_estimate(volume, dims, level, size):
    diag = math.sqrt(sum(d * d for d in dims)) or 1.0
    h = auto_size(diag, dims, level, size)
    t = est_tets(volume, h)
    return {"element_size": round(h, 4), "elements": int(est_elements(t)), "dof": int(est_dof(t))}


def limits():
    """(memory limit MB, max DOF) from the environment (same variables as the runner)."""
    import os
    return int(os.environ.get("CLAD_SIM_MEM_MB", "3072")), int(os.environ.get("CLAD_SIM_MAX_DOF", "400000"))
