"""Deleted library components are purged for good after CLAD_LIBRARY_TRASH_MINUTES (same path as the manual purge)."""
import time

from test_library import lib, other, SEEDS  # noqa: F401  (fixtures)


def upload(admin, name):
    step = admin.get("/api/library/bearing-608/step").content
    r = admin.post("/api/library", files={"file": (name + ".step", step, "application/step")}, data={"name": name, "folder_id": ""})
    assert r.status_code == 201, r.text
    return r.json()["slug"]


def count(appmod, slug):
    with appmod.db() as con:
        return con.execute("SELECT COUNT(*) FROM library_items WHERE slug=?", (slug,)).fetchone()[0]


def test_purge_expired(lib, admin, appmod):
    old, fresh, used, restored = (upload(admin, n) for n in ("Trash Old", "Trash Fresh", "Trash Used", "Trash Back"))
    pr = admin.post("/api/projects", json={"name": "Trash Uses"}).json()["slug"]
    assert admin.post(f"/api/projects/{pr}/library", json={"slug": used}).status_code == 201
    assert admin.post("/api/library/bulk-delete", json={"slugs": [old, fresh, used, restored]}).status_code == 200
    d = {i["slug"]: i for i in admin.get("/api/library", params={"deleted": 1}).json()["items"]}
    assert 0 < d[fresh]["purge_in_s"] <= 30 * 60
    admin.post(f"/api/library/{restored}/restore")
    with appmod.db() as con:
        assert con.execute("SELECT deleted_at FROM library_items WHERE slug=?", (restored,)).fetchone()[0] is None
        old_t = time.time() - 31 * 60
        con.execute("UPDATE library_items SET deleted_at=? WHERE slug IN (?,?)", (old_t, old, used))
        con.execute("UPDATE library_items SET deleted_at=? WHERE slug=?", (time.time() - 10 * 60, fresh))
    done = lib.purge_expired(appmod.db)
    assert old in done and fresh not in done and used not in done and restored not in done
    assert count(appmod, old) == 0 and count(appmod, fresh) == 1
    assert count(appmod, used) == 1                    # still used by a project: kept, like the manual purge
    assert count(appmod, restored) == 1
    assert not (lib.LIBDIR / "x").exists()
    assert lib.purge_expired(appmod.db) == []          # idempotent


def test_legacy_deleted_get_timestamp(lib, appmod):
    with appmod.db() as con:
        con.execute("UPDATE library_items SET deleted=1, deleted_at=NULL WHERE slug=?", (SEEDS[0],))
        lib.migrate(con)
        row = con.execute("SELECT deleted_at FROM library_items WHERE slug=?", (SEEDS[0],)).fetchone()
        assert row[0] and abs(row[0] - time.time()) < 60
        con.execute("UPDATE library_items SET deleted=0, deleted_at=NULL WHERE slug=?", (SEEDS[0],))
