"""Pure geometry of the section profile and lasso (contract 16): runs the node tests. CLAD_NODE names a node binary."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = os.environ.get("CLAD_NODE") or shutil.which("node")


@pytest.mark.skipif(not NODE, reason="node is not installed (set CLAD_NODE)")
def test_section_and_lasso_geometry():
    r = subprocess.run([NODE, "--test", str(Path(__file__).with_name("section_lasso.test.mjs"))], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
