"""One temp dir per test process, removed on exit (pass, fail or sys.exit). Import it before anything makes a temp file.

TMPDIR points into it, so the servers, browsers and fake printers a test starts put their files there too, also the
ones a killed process cannot remove itself."""
import atexit
import os
import shutil
import tempfile

TMP = tempfile.mkdtemp(prefix="clad-test-")
os.environ["TMPDIR"] = tempfile.tempdir = TMP
atexit.register(shutil.rmtree, TMP, ignore_errors=True)        # registered first, so it runs after the other exit hooks
