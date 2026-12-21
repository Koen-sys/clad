"""Contact + interference analysis of the bodies of a study (runs sandboxed: python -m server.sim.contactworker <dir>).
Reads <dir>/job.json {tol, bodies: [{id, vdir, matrix}]}, writes <dir>/result.json {contacts, interference}. The server process
never loads geometry for this: bbox prefilters keep the work small, all heavy lifting (tessellation distances, volume sampling)
is here, with the sandbox's memory and time limits."""
import json
import sys
from pathlib import Path

import numpy as np

from . import multibody


def main(d):
    d = Path(d)
    job = json.loads((d / "job.json").read_text())
    bodies = [{"id": b["id"], "vdir": Path(b["vdir"]), "matrix": np.array(b["matrix"], float), "version": {"id": b["vdir"]}}
              for b in job["bodies"]]
    contacts = multibody.detect_contacts(bodies, job["tol"])
    (d / "result.json").write_text(json.dumps({"contacts": contacts, "interference": [], "interference_checked": False}))
    try:                                         # phase 2 may be killed by the memory limit: the contacts are already saved
        interference = multibody.interference(bodies)
        (d / "result.json").write_text(json.dumps({"contacts": contacts, "interference": interference, "interference_checked": True,
                                                   "interference_skipped": getattr(multibody.interference, "skipped", [])}))
    except Exception as ex:
        print(f"interference check failed: {ex}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
