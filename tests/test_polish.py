"""Contract 9: version retention, token accounting (transcript + designer), API fields."""
import json
import sqlite3
import time
from datetime import datetime, timezone

import pytest

from conftest import BOX, FakeClient, PNG_URL, new_user, text_msg, tool_msg


def box(n):
    return BOX.replace("size = 20", f"size = {10 + n}")


def mkproject(service, name):
    r = service.post("/api/projects", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["slug"]


def build(service, slug, n, **kw):
    r = service.post(f"/api/projects/{slug}/versions", json={"source": box(n), "message": f"m{n}", **kw})
    assert r.status_code == 201, r.text
    return r.json()["version"]["id"]


def nums(service, slug):
    return [v["num"] for v in service.get(f"/api/projects/{slug}/versions").json()]


def test_retention_keeps_v1_and_newest_three(service, appmod):
    slug = mkproject(service, "Retention A")
    vids = [build(service, slug, n) for n in range(1, 8)]
    assert nums(service, slug) == [1, 5, 6, 7]
    part = service.get(f"/api/projects/{slug}/parts").json()[0]
    assert part["version_count"] == 4 and part["latest"]["num"] == 7
    proj = service.get(f"/api/projects/{slug}").json()
    assert [v["num"] for v in proj["versions"]] == [1, 5, 6, 7]
    # pruned: 410 on mesh/files/version/thumbnail, dirs are gone; kept ones are fine
    for vid in vids[1:4]:
        assert service.get(f"/api/versions/{vid}/mesh").status_code == 410
        assert service.get(f"/api/versions/{vid}/files/part.py").status_code == 410
        assert service.get(f"/api/versions/{vid}").status_code == 410
    assert service.get(f"/api/versions/{vids[0]}/mesh").status_code == 200
    assert service.get(f"/api/versions/{vids[6]}/mesh").status_code == 200
    con = sqlite3.connect(appmod.DB_PATH)
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT * FROM versions WHERE part_id=? ORDER BY num", (part["id"],)).fetchall()
    assert [r["pruned"] for r in rows] == [0, 1, 1, 1, 0, 0, 0]
    for r in rows:
        assert (appmod.vdir_row(r).exists()) == (not r["pruned"])
        assert r["source"] and "size = " in r["source"]          # minimal row keeps the source
    # idempotent (also at startup)
    assert appmod.retention.prune_all(appmod.db, appmod.vdir_row) == 0
    assert nums(service, slug) == [1, 5, 6, 7]


def test_diff_works_with_pruned_versions(service):
    slug = mkproject(service, "Retention Diff")
    for n in range(1, 7):
        build(service, slug, n)
    assert nums(service, slug) == [1, 4, 5, 6]
    d = service.get(f"/api/projects/{slug}/versions/3/diff", params={"against": "2"})
    assert d.status_code == 200, d.text
    j = d.json()
    assert j["from"] == 2 and j["to"] == 3 and any(p["name"] == "size" for p in j["params"])
    assert service.get(f"/api/projects/{slug}/versions/6/diff", params={"against": "1"}).status_code == 200


def test_open_comment_survives_pruning_with_pin_and_snapshot(service, appmod):
    slug = mkproject(service, "Retention Comments")
    v1 = build(service, slug, 1)
    v2 = build(service, slug, 2)
    sel = [{"type": "face", "id": 0}]
    c_open = service.post(f"/api/projects/{slug}/comments", json={"version_id": v2, "text": "open one", "selections": sel,
                                                                  "snapshot": PNG_URL}).json()
    c_res = service.post(f"/api/projects/{slug}/comments", json={"version_id": v2, "text": "done one", "selections": sel}).json()
    service.patch(f"/api/comments/{c_res['id']}", json={"status": "resolved"})
    for n in range(3, 8):
        build(service, slug, n)
    assert nums(service, slug) == [1, 5, 6, 7]           # v2 pruned
    cs = {c["id"]: c for c in service.get(f"/api/projects/{slug}/comments", params={"status": "open,resolved"}).json()}
    assert cs[c_open["id"]]["version_num"] == 2 and cs[c_open["id"]]["version_pruned"] is True
    assert cs[c_open["id"]]["match"] != "not-yet"        # re-anchored to the newest version: the pin is there
    assert cs[c_open["id"]]["selections"] and cs[c_open["id"]]["snapshot"]
    assert service.get(cs[c_open["id"]]["snapshot"]).status_code == 200
    assert cs[c_res["id"]]["version_pruned"] is True
    con = sqlite3.connect(appmod.DB_PATH)
    newest = con.execute("SELECT id FROM versions WHERE part_id=(SELECT part_id FROM versions WHERE id=?) ORDER BY num DESC LIMIT 1", (v1,)).fetchone()[0]
    assert con.execute("SELECT 1 FROM comment_anchors WHERE comment_id=? AND version_id=?", (c_open["id"], newest)).fetchone()


def test_unanchored_open_comment_protects_its_version(service, appmod):
    """A comment with no anchor on any kept version (re-anchoring did not move it) keeps its version."""
    slug = mkproject(service, "Retention Protect")
    build(service, slug, 1)
    v2 = build(service, slug, 2)
    c = service.post(f"/api/projects/{slug}/comments", json={"version_id": v2, "text": "x", "selections": []}).json()
    for n in range(3, 7):
        build(service, slug, n)
    con = sqlite3.connect(appmod.DB_PATH)
    con.execute("DELETE FROM comment_anchors WHERE comment_id=? AND version_id!=?", (c["id"], v2))
    con.commit()
    con.execute("UPDATE versions SET pruned=0 WHERE id=?", (v2,))
    con.commit()
    with appmod.db() as db:
        pid = db.execute("SELECT part_id FROM versions WHERE id=?", (v2,)).fetchone()[0]
        assert appmod.retention.prune_part(db, pid, appmod.vdir_row) == []
    assert 2 in nums(service, slug)
    service.patch(f"/api/comments/{c['id']}", json={"status": "resolved"})
    with appmod.db() as db:
        assert appmod.retention.prune_part(db, pid, appmod.vdir_row) == [2]


def test_keep_setting(appmod, monkeypatch):
    assert appmod.retention.KEEP == 3


# ------------------------------------------------------------------ transcripts
def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def line(t, mid, i, o, cr, cw, typ="assistant"):
    return json.dumps({"type": typ, "timestamp": iso(t), "requestId": "r" + mid,
                       "message": {"id": mid, "usage": {"input_tokens": i, "output_tokens": o,
                                                         "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw}}}) + "\n"


@pytest.fixture()
def transcripts(tmp_path, monkeypatch):
    from server import tokens
    sid = "sess-1"
    (tmp_path / sid / "subagents").mkdir(parents=True)
    monkeypatch.setenv("CLAD_CLAUDE_TRANSCRIPTS", str(tmp_path))
    monkeypatch.setenv("CLAD_RESIDENT_SESSION", sid)
    tokens._T["files"].clear()
    tokens._T["msgs"].clear()
    return tmp_path, sid


def test_transcript_sum_window_dedupe_and_incremental(transcripts):
    from server import tokens
    root, sid = transcripts
    main, sub = root / f"{sid}.jsonl", root / sid / "subagents" / "agent-a.jsonl"
    main.write_text(line(100, "m1", 1, 10, 100, 5) + line(100.5, "m1", 1, 20, 100, 5)       # same message twice: last wins
                    + line(110, "m2", 2, 30, 200, 0) + line(120, "m3", 4, 40, 0, 10)
                    + line(130, "u1", 9, 9, 9, 9, typ="user") + "not json\n")
    sub.write_text(line(115, "s1", 1, 1, 1, 1))
    t = tokens.transcript_sum(100, 120)         # (100, 120]: m1 (ts 100.5), m2, s1, m3 at 120 included, m1 first line is dropped
    assert t == {"in": 1 + 2 + 1 + 4, "out": 20 + 30 + 1 + 40, "cr": 100 + 200 + 1, "cw": 5 + 0 + 1 + 10}
    assert tokens.transcript_sum(120, 200) == tokens.zero()
    # incremental: a partial last line is not consumed until complete
    with open(main, "a") as f:
        f.write(line(150, "m4", 7, 7, 7, 7)[:30])
    assert tokens.transcript_sum(140, 200)["in"] == 0
    with open(main, "a") as f:
        f.write(line(150, "m4", 7, 7, 7, 7)[30:])
    assert tokens.transcript_sum(140, 200) == {"in": 7, "out": 7, "cr": 7, "cw": 7}
    off = tokens._T["files"][str(main)][0]
    assert off == main.stat().st_size


def test_transcript_missing_gives_none(monkeypatch, tmp_path):
    from server import tokens
    monkeypatch.setenv("CLAD_CLAUDE_TRANSCRIPTS", str(tmp_path / "nope"))
    monkeypatch.setenv("CLAD_RESIDENT_SESSION", "x")
    assert tokens.transcript_sum(0, time.time()) is None


def test_resident_build_gets_tokens(service, appmod, transcripts):
    from server import tokens
    root, sid = transcripts
    slug = mkproject(service, "Tokens Resident")
    pid = service.get(f"/api/projects/{slug}").json()["id"]
    now = time.time()
    (root / f"{sid}.jsonl").write_text(line(now - 5, "a1", 3, 100, 1000, 50) + line(now - 4, "a2", 2, 50, 500, 0)
                                       + line(now - 500, "old", 99, 99, 99, 99))
    tokens._last_end[pid] = now - 60
    build(service, slug, 1)
    v = service.get(f"/api/projects/{slug}/versions").json()[-1]
    assert v["tokens"] == {"in": 5, "out": 150, "cache_read": 1500, "cache_write": 50, "total": 1705}
    part = service.get(f"/api/projects/{slug}/parts").json()[0]
    assert part["tokens_total"]["total"] == 1705
    # the next build starts where the previous ended: nothing new => zeros
    build(service, slug, 2)
    assert service.get(f"/api/projects/{slug}/versions").json()[-1]["tokens"]["total"] == 0
    assert service.get(f"/api/projects/{slug}/parts").json()[0]["tokens_total"]["total"] == 1705


def test_tokens_null_without_transcript(service, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAD_CLAUDE_TRANSCRIPTS", str(tmp_path / "none"))
    monkeypatch.setenv("CLAD_RESIDENT_SESSION", "none")
    slug = mkproject(service, "Tokens None")
    build(service, slug, 1)
    assert service.get(f"/api/projects/{slug}/versions").json()[-1]["tokens"] is None
    assert service.get(f"/api/projects/{slug}/parts").json()[0]["tokens_total"] is None


def test_pruned_tokens_still_counted_in_total(service, appmod, transcripts):
    from server import tokens
    root, sid = transcripts
    slug = mkproject(service, "Tokens Pruned")
    pid = service.get(f"/api/projects/{slug}").json()["id"]
    (root / f"{sid}.jsonl").write_text("")
    con = sqlite3.connect(appmod.DB_PATH)
    for n in range(1, 7):
        now = time.time()
        with open(root / f"{sid}.jsonl", "a") as f:
            f.write(line(now - 1, f"p{n}", 1, 10, 0, 0))
        tokens._last_end[pid] = now - 2
        build(service, slug, n)
    assert nums(service, slug) == [1, 4, 5, 6]
    assert service.get(f"/api/projects/{slug}/parts").json()[0]["tokens_total"]["total"] == 6 * 11


# ------------------------------------------------------------------ designer attribution (fake client)
def test_designer_attribution_split_per_build(appmod, admin, monkeypatch):
    from server import designer, keys
    holder = {"client": FakeClient([])}
    monkeypatch.setattr(keys, "make_client", lambda key: holder["client"])
    from server import auth
    saved = dict(auth._FAILS)
    auth._FAILS.clear()                      # the suite signs up many users from one address
    u = new_user(appmod, f"tok{int(time.time() * 1000) % 10**9}@example.com")
    auth._FAILS.update(saved)
    assert u.put("/api/me/settings", json={"api_key": "sk-ant-api03-" + "z" * 40, "model": "claude-opus-5-5"}).status_code == 200
    holder["client"] = FakeClient([tool_msg("build_part", {"part": "cube", "code": box(1), "message": "a"}),
                                   tool_msg("build_part", {"part": "cube", "code": box(2), "message": "b"}, tid="toolu_2"),
                                   text_msg("Done.")])
    r = u.post("/api/projects/generate", data={"prompt": "two builds"})
    assert r.status_code == 201, r.text
    slug, pid = r.json()["slug"], r.json()["id"]
    assert designer.wait_idle(pid, 120)
    vs = u.get(f"/api/projects/{slug}/parts/cube/versions").json()
    assert [v["num"] for v in vs] == [1, 2]
    assert all(v["tokens"] and v["tokens"]["total"] > 0 for v in vs)
    con = sqlite3.connect(appmod.DB_PATH)
    run = con.execute("SELECT input_tokens, output_tokens, cache_read_tokens, cache_write_tokens FROM designer_runs "
                      "WHERE project_id=? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    assert sum(run) == sum(v["tokens"]["total"] for v in vs)         # the whole run is attributed, nothing lost
    part = u.get(f"/api/projects/{slug}/parts/cube").json()
    assert part["tokens_total"]["total"] == sum(run)
