"""Contract 38: project and chat JSON are built with one query per kind. The output must be byte-identical to the old
query-per-row code, which is kept here as the reference."""
import json
from contextlib import contextmanager

from conftest import BOX, PNG_URL


def old_part_json(a, con, p, part):
    total, open_ = a.part_edit_counts(con, p["id"]).get(part["id"], (0, 0))
    vers = a.visible_versions(con, part["id"])
    all_rows = con.execute("SELECT * FROM versions WHERE part_id=?", (part["id"],)).fetchall()
    last = vers[-1] if vers else None
    status = "failed" if a.build_failed(p["id"], part["id"], last) else "ok" if last else "empty"
    thumb = next((f"/api/versions/{v['id']}/thumbnail" for v in reversed(vers) if (a.vdir_row(v) / "thumb.png").exists()), None)
    g = a.part_geom(last)
    flex = a.springs.spec_of(last)
    return {**({"flex": flex} if flex else {}), "id": part["id"], "slug": part["slug"], "name": part["name"], "kind": part["kind"],
            "idx": part["idx"], "created": part["created"], "status": status, "thumbnail": thumb,
            "work_dir": str(a.work_dir(p["slug"], part["slug"])), "version_count": len(vers),
            "tokens_total": a.tokens.sum_tokens(all_rows), "edits": total, "open_edits": open_,
            "latest": a.version_json(last) if last else None,
            "mesh": f"/api/versions/{last['id']}/mesh" if last else None,
            "bbox": {"min": g["min"], "max": g["max"]} if g else None,
            "library": a.library.part_info(con, part), "group": part["grp"],
            "not_printed": a.printlist.not_printed(part["kind"], part["slug"], part["print_override"], last),
            "instances": con.execute("SELECT COUNT(*) FROM instances WHERE part_id=?", (part["id"],)).fetchone()[0]}


def old_instances(a, con, p):
    rows = con.execute("SELECT i.*, pt.slug AS pslug, pt.name AS pname, pt.kind AS pkind FROM instances i "
                       "JOIN parts pt ON pt.id=i.part_id WHERE i.project_id=? ORDER BY i.idx, i.id", (p["id"],)).fetchall()
    return [a.assembly.instance_json(con, p, r) for r in rows]     # no rows=: looks everything up itself


def old_message_json(a, con, m):
    sels = json.loads(m["selections"])
    v = con.execute("SELECT v.num, pt.slug AS pslug FROM versions v JOIN parts pt ON pt.id=v.part_id WHERE v.id=?",
                    (m["version_id"],)).fetchone() if m["version_id"] else None
    q = {"kind": m["kind"] or "message", "reply_to": m["reply_to"]}
    if m["kind"] == "question":
        ans = con.execute("SELECT id, text FROM messages WHERE reply_to=? ORDER BY id LIMIT 1", (m["id"],)).fetchone()
        q.update(options=json.loads(m["options"]) if m["options"] else [], comment_id=m["comment_id"], ask_part=m["ask_part"],
                 answer_id=ans["id"] if ans else None, answer=ans["text"] if ans else None)
    elif m["reply_to"]:
        r = con.execute("SELECT text FROM messages WHERE id=?", (m["reply_to"],)).fetchone()
        q["question_text"] = r["text"] if r else None
    return {"id": m["id"], "author": m["author"], "text": m["text"], "selections": sels,
            "description": [a.anchors.describe(s) for s in sels],
            "snapshot": f"/api/messages/{m['id']}/snapshot" if m["snapshot"] else None,
            "snapshot_path": m["snapshot"], "version_id": m["version_id"],
            "version_num": v["num"] if v else None, "part": v["pslug"] if v else None,
            "read_by_claude": bool(m["read_by_claude"]), "batch_id": m["batch_id"],
            "images": a.designer.message_images(con, m),
            "image_paths": a.designer.message_image_paths(m["project_id"], m["images"])
            if (a.auth.current() or {}).get("service") else [],
            "seen_by_claude_at": m["seen_by_claude_at"], "created": m["created"], **q}


def dump(x):
    return json.dumps(x, ensure_ascii=False).encode()


@contextmanager
def counting(a, out):
    with a.db() as con:
        con.set_trace_callback(out.append)
        yield con


def make_project(a, service):
    slug = service.post("/api/projects", json={"name": "Batched"}).json()["slug"]

    def ok(r):
        assert r.status_code in (200, 201), r.text
        return r.json()

    vids = []
    for part in ("base", "lid", "pin"):
        ok(service.post(f"/api/projects/{slug}/parts", json={"name": part}))
        for n in (1, 2, 3):
            vids.append(ok(service.post(f"/api/projects/{slug}/parts/{part}/versions",
                                        json={"source": BOX.replace("20", str(10 + n)), "message": f"v{n}"}))["version"]["id"])
    ok(service.post(f"/api/projects/{slug}/parts", json={"name": "not built"}))
    service.post(f"/api/projects/{slug}/parts/pin/versions", json={"source": "raise ValueError()", "message": "broken"})
    for part in ("base", "base", "lid", "pin"):
        ok(service.post(f"/api/projects/{slug}/assembly/instances", json={"part": part}))
    inst = ok(service.get(f"/api/projects/{slug}/assembly"))["instances"]
    ok(service.post(f"/api/projects/{slug}/mates", json={"type": "fastened", "a": f"{inst[0]['id']}:face:5",
                                                         "b": f"{inst[-1]['id']}:face:4"}))
    with a.db() as con:
        con.execute("UPDATE versions SET pruned=1 WHERE id IN (?,?)", (vids[0], vids[5]))     # one old, one newest
        con.execute("UPDATE versions SET tokens_in=5, tokens_out=7 WHERE id=?", (vids[1],))
        con.execute("UPDATE parts SET grp='Frame', print_override=0 WHERE slug='lid' AND project_id="
                    "(SELECT id FROM projects WHERE slug=?)", (slug,))
    c = ok(service.post(f"/api/projects/{slug}/comments",
                        json={"version_id": vids[2], "text": "here", "selections": [], "snapshot": PNG_URL}))
    ok(service.post(f"/api/projects/{slug}/messages", json={"text": "hello", "version_id": vids[2], "snapshot": PNG_URL}))
    ok(service.post(f"/api/projects/{slug}/ask", json={"question": "Which?", "options": ["a", "b"], "comment_id": c["id"]}))
    ok(service.post(f"/api/projects/{slug}/messages", json={"text": "a"}))              # answers it
    ok(service.post(f"/api/projects/{slug}/ask", json={"question": "Still open?"}))
    with a.db() as con:     # a second answer to the first question: the first one counts
        con.execute("INSERT INTO messages(project_id, author, text, selections, created, reply_to) "
                    "SELECT project_id, author, 'later', '[]', created, reply_to FROM messages WHERE text='a' AND project_id="
                    "(SELECT id FROM projects WHERE slug=?)", (slug,))
    return slug


def test_same_bytes_fewer_queries(appmod, service):
    a = appmod
    slug = make_project(a, service)
    service.get(f"/api/projects/{slug}")          # let geom.json and friends be written before comparing
    with a.db() as con:
        p = a.project_row(con, slug)
        parts = a.part_rows(con, p["id"])
        msgs = con.execute("SELECT * FROM messages WHERE project_id=? ORDER BY id", (p["id"],)).fetchall()
        old_sql, new_sql = [], []
        con.set_trace_callback(old_sql.append)
        old = (dump([old_part_json(a, con, p, x) for x in parts]), dump(old_instances(a, con, p)),
               dump([old_message_json(a, con, m) for m in msgs]))
        con.set_trace_callback(new_sql.append)
        rows = a.project_rows(con, p["id"])
        edits = a.part_edit_counts(con, p["id"])
        new = (dump([a.part_json(con, p, x, edits, rows) for x in parts]),
               dump(a.assembly.assembly_json(con, p)["instances"]), dump(a.messages_json(con, msgs)))
        con.set_trace_callback(None)
        assert new == old
        assert len(parts) == 4 and len(msgs) >= 7 and b'"answer": "a"' in new[2] and b'"question_text": "Which?"' in new[2]
        assert len(new_sql) <= 14 < len(old_sql), (len(new_sql), len(old_sql))
    # the routes use the batched code
    pj = service.get(f"/api/projects/{slug}").json()
    assert dump(pj["parts"]) == old[0] and dump(pj["assembly"]["instances"]) == old[1]
    assert dump(service.get(f"/api/projects/{slug}/parts").json()) == old[0]
