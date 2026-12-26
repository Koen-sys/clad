# Contract 36: faster loading

User, 2026-12-26: approved as one batch, built after contract 35 (viewer memory) is finished; merge branch `viewer-memory` in first.
Measured on desktop-cnc: JS + CSS 2757 KB (631 KB gzipped), project JSON 180 KB (28), start page list 202 KB (33), chat 359 KB (53),
84 mesh revalidations (304) per assembly load.

## 1. Compression
- Gzip text responses (JS, CSS, HTML, JSON, SVG) when the client accepts it. Never the event stream (`text/event-stream`), `/mcp` streaming, images,
  downloads that are already compressed, or responses that already have a Content-Encoding (`mesh.bin`).
- Static files keep ETag and 304 (correct per encoding, `Vary: Accept-Encoding`), and are not compressed again on every request.
- Range requests and HEAD keep working. No secret that a login response carries may become guessable through compression: leave auth and OAuth routes out.
## 2. Unchanged models are not asked for again
- When the mesh address carries the content key (`mesh_key`), and it matches what is served, answer `private, immutable` with a long max-age. Without a key,
  or with one that does not match, keep today's no-cache + ETag. `--remesh` rewrites sidecars: the key must change with the content, prove that.
- Access is still checked on every request that reaches the server. Decide and write down what a logout means for models in the browser's own cache.
- Spring lengths (`?length=`) and the JSON fallback keep working.
## 3. Light project list
- The start page and the library's project picker get a list without the full assembly: only what they use (count of placed parts, the part fields shown,
  filtered and searched). `GET /api/projects` keeps its full answer for `bin/clad` and other callers: add an opt-in, do not change the default.
## 4. Recent chat first
- Opening a project loads the newest messages (about 50); older ones load when scrolling up, without the view jumping. `?after=` polling and the default
  answer of the route stay the same for `clad inbox`, `clad wait` and agents.
- Open questions (`clad ask`), their answers, unread counts, edit batch cards and the Designer's status must be right even when they belong to an older message.
## Limits
- No visible change apart from loading older chat. No new dependency. Not in this batch: simpler display models, slower idle redraw (user: rotating is smooth).
- `server/app.py` and `web/app.js` are also edited by other sessions: small diffs, no merge into main without the main session.
## Proof
Bytes and request counts before/after for: start page, desktop-cnc first open, second open. API tests for each point, browser tests for 3 and 4.
Each test is run at most 20 times.

## As built
- **Compression** (`server/compress.py`): UI files are gzipped once per file change, with their own ETag (`-gz`). Other
  answers are gzipped only when they declare a Content-Length and are JSON or text, so streams (event stream, MCP) are never
  held back. Never under `/api/auth/`, `/api/me/`, `/api/printer`, `/oauth`, `/.well-known/`, `/mcp`.
- **Kept meshes**: only `mesh.bin?k=<hash of exactly what is served>` is `private, immutable`, for 30 days, with
  `Vary: Accept-Encoding, Cookie`. The assembly and the part view send the key; the render window does not (it revalidates).
- **Logout and lost access.** Every request that reaches the server is checked. What a browser was already sent stays in its
  private cache, for at most 30 days:
  - After a logout or another login the cookie differs, so the browser does not reuse the copy: it asks, and gets 401 / 404.
    Logout also sends `Clear-Site-Data: "cache"`, which removes the copies from disk (https and localhost only; over plain
    http the files stay on disk until they expire, reachable by someone with access to the browser profile).
  - Access taken away while the same session stays logged in: the app cannot open the project any more (the project answers
    404), but the exact keyed address would still be served from that browser's cache until it expires. It is only the
    geometry that user was already shown.
- **Light list**: `GET /api/projects?light=1`; without it the answer is unchanged.
- **Chat**: `GET .../messages?limit=N[&before=ID]` answers `{messages, open, more}`; `open` (first page only) are the unanswered
  questions older than the page, shown above it. Without `limit` the answer is unchanged.
