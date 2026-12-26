"""The assembly tools of MCP and server/designer.py: the web routes' own functions, as text results.

Every function takes (appmod, project row, tool arguments) and returns the result text or raises AsmError. The caller has
already checked the arguments against its tool schema and that the project is the user's; the routes check that every
instance and part id belongs to that project.
"""
import inspect
import json

from fastapi import HTTPException
from fastapi.responses import JSONResponse


class AsmError(Exception):
    pass


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _ref(appmod, p):
    """The route ref of exactly this project (a project named e.g. '7' has a slug that also reads as an id)."""
    with appmod.db() as con:
        for ref in (p["slug"], str(p["id"])):
            if appmod.project_row(con, ref)["id"] == p["id"]:
                return ref
    raise AsmError("this project's name is ambiguous: rename it")


def _route(appmod, method, path):
    for r in appmod.app.routes:
        if getattr(r, "path", None) == path and method in (getattr(r, "methods", None) or ()):
            return r.endpoint
    raise RuntimeError(f"no route {method} {path}")


def _call(appmod, p, method, path, *args, body=None, **kw):
    """Call the route /api/projects/{ref}/assembly<path>; `body` = dict for its pydantic model."""
    fn = _route(appmod, method, "/api/projects/{ref}/assembly" + path)
    if body is not None:
        args += (inspect.signature(fn).parameters["body"].annotation(**body),)
    try:
        return fn(_ref(appmod, p), *args, **kw)
    except HTTPException as ex:
        raise AsmError(str(ex.detail)) from ex


def _asm_line(i):
    return {"instance": i["id"], "name": i["name"], "part": i["part"], "at": i.get("at"), "rot": i.get("rot"), "bbox": i.get("bbox"),
            **({"spring": i["flex"]} if i.get("flex") else {})}


def list_instances(appmod, p, args, limit=None):
    lines = [_asm_line(i) for i in _call(appmod, p, "GET", "")["instances"]]
    out = _json({"instances": lines})
    if limit is None or len(out) <= limit:
        return out
    lines = [{k: v for k, v in x.items() if k != "bbox"} for x in lines]
    return _fit({"note": "shortened: bbox left out"}, {"instances": lines}, limit)


def add(appmod, p, args):
    body = {k: args[k] for k in ("part", "name", "at", "rot") if args.get(k) is not None}
    return _json(_asm_line(_call(appmod, p, "POST", "/instances", body=body)))


def move(appmod, p, args):
    body = {k: args[k] for k in ("name", "at", "rot") if args.get(k) is not None}
    try:
        out = _call(appmod, p, "PATCH", "/instances/{iid}", args["instance"], body=body, place=True)   # the Designer may place a grounded root
    except AsmError as ex:
        cause = ex.__cause__
        if getattr(cause, "status_code", None) == 409 and "mates" in str(ex):
            raise AsmError(f"instance {args['instance']} is positioned by mates: use mate_update (value) or mate_remove, "
                           "or ground it with instance_ground") from cause
        if getattr(cause, "status_code", None) == 409 and "between two seats" in str(ex):
            raise AsmError(f"instance {args['instance']} is a spring between two seats and follows them: move the parts it sits "
                           "between, or release it with spring_set (free=true)") from cause
        raise
    return _json(_asm_line(out))


def remove(appmod, p, args):
    _call(appmod, p, "DELETE", "/instances/{iid}", args["instance"])
    return f"removed instance {args['instance']}"


def check(appmod, p, args, limit=None):
    res = _call(appmod, p, "GET", "/check")
    if isinstance(res, JSONResponse):
        raise AsmError(json.loads(res.body).get("detail") or "check failed")
    out = _json(res)
    if limit is None or len(out) <= limit:
        return out
    # too long: verdict and totals first, then as many findings as fit, the serious ones first
    hits = sorted(res.get("interferences") or [], key=lambda h: -(h.get("volume_mm3") or float("inf")))
    lists = {"failed": res.get("failed") or [], "mates": res.get("mates") or [], **({"springs": res["springs"]} if "springs" in res else {}),
             "interferences": [{k: v for k, v in h.items() if k != "bbox"} for h in hits],
             "floating": res.get("floating") or []}
    lists.update({k: v for k, v in res.items() if isinstance(v, list) and k not in lists})
    head = {**{k: v for k, v in res.items() if k not in lists}, "totals": {k: len(v) for k, v in lists.items()},
            "note": "shortened: interference boxes left out, largest overlaps first"}
    return _fit(head, lists, limit)


def _fit(head, lists, limit):
    """head + as many list items (in the order of `lists`) as fit in `limit` characters; stays valid JSON."""
    out = {**head, **{k: [] for k in lists}, "omitted": {k: len(v) for k, v in lists.items()}}
    size = len(_json(out))
    for key, items in lists.items():
        for x in items:
            n = len(_json(x)) + 1
            if size + n > limit:
                break
            out[key].append(x)
            out["omitted"][key] -= 1
            size += n
    return _json(out)


def measure(appmod, p, args):
    from .designer import _parse_ref
    sels = []
    for ref in args["refs"]:
        head, _, rest = str(ref).partition(":")
        try:
            sels.append({**_parse_ref(rest), "instance": int(head)})
        except ValueError:
            raise AsmError(f"bad ref {ref!r}: use INSTANCE:face:6, INSTANCE:edge:3 or INSTANCE:vertex:2")
    body = {"a": sels[0], "b": sels[1] if len(sels) > 1 else None}
    return _json(_call(appmod, p, "POST", "/measure", body=body))
