"""tools/local/sources.py: what needs source is found in an archive's own lists, and an unknown part stops the release."""
import sys

import pytest
from conftest import ROOT

sys.path.append(str(ROOT / "tools/local"))
import sources  # noqa: E402

INDEX = """Licences of what this archive holds. Texts are in this folder.

gmsh 5.0.0: AGPLv3+  [COPYLEFT]  (no licence file in the package)
libgomp 16.2.0: GPL-3.0-only WITH GCC-exception-3.1  [COPYLEFT]
arpack 3.9.1: BSD-3-Clause
libgtk-3-0t64 (Ubuntu 24.04, 3.24.41-4ubuntu1.3, source gtk+3.0 3.24.41-4ubuntu1.3): see deb-libgtk-3-0t64.copyright
zlib1g (Ubuntu 24.04, 1:1.3-1, source zlib 1:1.3-1): see deb-zlib1g.copyright

A note about GPL things.
"""
COPYRIGHTS = {"libgtk-3-0t64": "License: LGPL-2+", "zlib1g": "License: Zlib"}


def plan(index=INDEX, libs=()):
    return sources.plan(sources.index_rows(index), set(libs), COPYRIGHTS.__getitem__, "9.0.0")


def test_plan_takes_the_copyleft_parts():
    items = plan(libs={("libgfortran", sources.GCC_ALMA), ("freetype", "2.9.1")})
    names = {(i["group"], i["name"]) for i in items}
    assert {("sim", "gmsh"), ("sim", "libgomp"), ("ubuntu", "gtk+3.0")} <= names
    assert [i["group"] for i in items].count("wheels") == 1
    assert not any(i["name"] in ("arpack", "zlib") for i in items)
    text = sources.sources_txt(items, "9.0.0")
    assert "clad-sources-9.0.0-clad.tar" in text and "clad-sources-9.0.0-ubuntu.tar" in text
    assert "https://gmsh.info/src/gmsh-5.0.0-source.tgz" in text
    assert "/releases/tag/sources-9.0.0" in text and "/releases/tag/v9.0.0" not in text


@pytest.mark.parametrize("index, libs, said", [
    (INDEX.replace("gmsh 5.0.0", "gmsh 5.0.1"), (), "update it"),
    (INDEX.replace("arpack 3.9.1: BSD-3-Clause", "newthing 1.0: GPL-2.0"), (), "no known source for newthing"),
    (INDEX.replace("(Ubuntu 24.04, 3.24.41-4ubuntu1.3, source gtk+3.0 3.24.41-4ubuntu1.3)", "(Ubuntu 24.04)"), (), "source package"),
    (INDEX, {("libmystery", "1")}, "libmystery"),
    (INDEX, {("libgfortran", "99")}, "libgfortran is|carries libgfortran 99"),
])
def test_plan_stops_at_what_it_cannot_source(index, libs, said):
    with pytest.raises(sources.Missing, match=said):
        plan(index, libs)


def test_recipe_sources():
    text = """package:
  name: x
source:
  - url:
      - https://a.example/x-1.tar.gz
      - https://b.example/x-1.tar.gz
    sha256: %s
    patches:
      - patches/one.patch
  - url: https://c.example/z.tar.gz
    sha256: %s
build:
  number: 1
""" % ("a" * 64, "b" * 64)
    assert sources.recipe_sources(text) == [(["https://a.example/x-1.tar.gz", "https://b.example/x-1.tar.gz"], "a" * 64),
                                            (["https://c.example/z.tar.gz"], "b" * 64)]


def test_build_scripts_are_read_not_run(tmp_path):
    (tmp_path / "50-x.sh").write_text('SCRIPT_REPO="https://a.example/x.git"\nSCRIPT_COMMIT="abc"\ntouch %s/ran\n'
                                      'x() { echo "git submodule update --init --depth 1 third_party/y"; }\n' % tmp_path)
    (tmp_path / "50-fdk-aac.sh").write_text('SCRIPT_REPO="https://a.example/fdk.git"\nSCRIPT_COMMIT="abc"\n')
    (tmp_path / "99-final.sh").write_text('SCRIPT_SKIP="1"\n')
    jobs = sources.btbn_plan(tmp_path)
    assert [(j[0], j[1], j[2]) for j in jobs] == [("50-x", [("repo", "git", "https://a.example/x.git", "abc")], {"third_party/y"})]
    assert not (tmp_path / "ran").exists()
    (tmp_path / "60-y.sh").write_text('SCRIPT_REPO="https://a.example/y.git"\n')
    with pytest.raises(sources.Missing, match="without a commit"):
        sources.btbn_plan(tmp_path)
