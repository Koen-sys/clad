# Clad 1b: start page, Claude presence, chat, measuring. API contract

Both the backend and the frontend agent build against this. Don't change it without updating this file.
All JSON. `ref` = project id or slug. Timestamps are unix seconds (float).

## Presence ("is Claude connected")
Claude works through the `clad` CLI inside a Claude Code session. Every CLI call sends a heartbeat.

- `POST /api/presence` body `{"agent":"claude","project":"<slug>|null","activity":"<text>|null","clear_activity":false}`
  Updates last_seen. If `activity` is given, it sets the activity text (with its project); `clear_activity:true` clears it.
  Activity auto-expires after 10 min. Returns the GET payload.
- `GET /api/presence` →
  `{"connected":bool, "last_seen":float|null, "seconds_ago":float|null, "waiting":bool, "activity":str|null, "activity_project":str|null}`
  `connected` = last_seen within 120 s **or** a `/api/wait` call is currently blocking.
  `waiting` = a `/api/wait` long-poll is in progress (Claude is listening for messages right now).

## Chat (one thread per project)
Message object:
```json
{"id":1,"author":"user|claude|system","text":"...","selections":[...],"description":["face #3 plane ..."],
 "snapshot":"/api/messages/1/snapshot|null","snapshot_path":"/abs/path.png|null",
 "version_id":12,"version_num":3,"read_by_claude":false,"created":1797700000.0}
```
`selections` uses the same format as comments and is fingerprinted server-side with `anchors.fingerprint`
against the given version's mesh. `description` = `anchors.describe()` for each selection.

- `GET /api/projects/{ref}/messages?after=<id>` → list ordered by id (only messages with id > after).
- `POST /api/projects/{ref}/messages` body `{"text":str, "author":"user", "version_id":int|null, "selections":[], "snapshot":"data:image/png;base64,..."|null}` → message (201).
- `POST /api/projects/{ref}/messages/read` body `{"upto":int}` → marks user messages with id ≤ upto as read_by_claude.
- `GET /api/messages/{id}/snapshot` → PNG.
- **System messages:** when a version builds successfully, the server adds
  `{"author":"system","text":"v3 built: <message>"}` to the project's chat.

## Waiting for the user (Claude side, long-poll)
- `GET /api/wait?project=<slug optional>&timeout=<s, default 60, max 600>` blocks until at least one event exists, then returns
  `{"events":[{"type":"message","project":"slug","id":5,"text":"..."},{"type":"comment","project":"slug","id":9,"text":"..."}]}`,
  or `{"events":[]}` on timeout. Events = user chat messages with read_by_claude=0, plus comments with seen_by_claude=0
  (author user, status open). Polls the DB about once a second and doesn't block other requests (async endpoint).
  Waiting counts as presence.
- Comments get a `seen_by_claude` column (migration: add it if missing, existing rows = 1).
  `POST /api/comments/seen` body `{"ids":[...]}` marks them seen. The comment JSON gains `"seen_by_claude":bool`.

## Thumbnails
- `POST /api/versions/{vid}/thumbnail` body `{"image":"data:image/png;base64,..."}` stores `thumb.png` in the version dir
  (only if none exists yet; returns `{"ok":true,"stored":bool}`).
- `GET /api/versions/{vid}/thumbnail` → PNG or 404.
- Project JSON (list + detail) gains `"thumbnail":"/api/versions/<vid>/thumbnail"|null` (the newest version that has one),
  `"last_activity":float` (max of project created, newest version, comment, or message), and
  `"unread_for_user":int` (claude messages newer than the user's last view; may be 0, optional).
  `GET /api/projects` is sorted by last_activity desc.

## Exact measurement (CAD kernel)
- `POST /api/versions/{vid}/measure` body `{"a":<selection>,"b":<selection>|null}`. A selection is `{"kind":"face|edge|vertex|point","id":int,"point":[x,y,z]?}`.
  A point selection measures from its exact `point`. Face/edge/vertex selections use the BREP entity with that index.
  Response:
  ```json
  {"exact":true,
   "a":{"kind":"face","type":"PLANE","area":..,"length":null,"radius":..,"diameter":..,"center":[..]},
   "b":{...}|null,
   "distance":12.5, "point_a":[x,y,z], "point_b":[x,y,z], "delta":[dx,dy,dz],
   "angle_deg":90.0|null, "parallel":bool|null}
  ```
  Single entity (b null): only `a` properties. `distance` = minimum distance between the two shapes, with the closest points.
  `angle_deg` is given when both are planar faces (angle between normals, 0–90 folded is NOT applied: report 0–180)
  or both are linear edges (angle between directions, 0–90).
  Implemented in a subprocess (the CAD kernel can't run inside the server process), loading `part.brep` that the worker saves
  next to part.step. Entity indices must match mesh.json (faces(), edges(), vertices() order). Verify this on reload.
  Timeout 30 s → 504.

## CLI additions (bin/clad)
- Every command sends a heartbeat (`POST /api/presence`, errors ignored).
- `clad inbox [PROJECT]`: unread user chat messages (all projects if omitted): text, selection descriptions, snapshot path.
  Marks them read. Also lists unseen open comments and marks them seen.
- `clad say PROJECT "text"`: post a chat message as claude.
- `clad wait [-p PROJECT] [-t SECONDS]`: block via /api/wait, print events, exit 0 when there are events, 2 on timeout.
- `clad activity PROJECT "text"`: set the activity shown in the UI (e.g. "Building v3…"); `clad activity PROJECT --clear`.
- `clad build` sets the activity "Building…" before the request and clears it afterwards.
- `clad measure PROJECT A [B] [-v N]`: A/B like `face:3`, `edge:7`, `vertex:2`, `point:x,y,z@face:3`. Prints the measure result.
