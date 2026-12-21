# Contract 10: images (snips) on comments

The user's request: "I at least want to be able to add the snips to comments."
Today a snip (`web/snip.js`, key C) is attached only to the chat composer (`CladAccount.addImages`, `web/newproject.js`).
Comments only carry the automatic viewer snapshot (`comments.snapshot`). Chat messages already take up to 6 images
(`server/designer.py`: `read_images`, `sniff_image`, `store_images`, `message_images`, `message_image_paths`).

## Server
- Schema (additive, idempotent, at startup like the other migrations): `comments.images TEXT` (JSON list of stored file names, NULL = none).
  Back up the live DB before the first live restart (`~/clad/backup-pre-comment-images-<ts>`).
- `CommentIn.images: list[str] = []`: data URLs. Same limits and checks as chat images (at most 6, 5 MB each, PNG/JPEG/WebP/GIF by
  sniffing the bytes, not by the data URL's MIME type). 400 with a clear message otherwise. Reuse the designer.py helpers (move the shared
  bits into a small module if that's cleaner, without changing chat behaviour).
- `PATCH /api/comments/{cid}` accepts `images` (the full new list: kept names plus new data URLs) so drafts in the Edits tray and open
  comments can gain or lose images. Only for user-authored comments.
- `comment_json`: `images` = list of URLs (`/api/comments/{cid}/images/{name}`), and `image_paths` (absolute paths) only for service
  access, like `snapshot_path`. New GET route `/api/comments/{cid}/images/{name}` (covered by the auth middleware's `/api/comments/{id}/` prefix:
  verify with a test that another user gets 404). Correct content type, no path traversal.
- Files are removed when the comment, its version, its part or the project is deleted (follow how snapshots are cleaned up).
- `pending_events` / inbox / batch payloads carry the images the same way.

## CLI (`bin/clad`)
- `clad comments`, `clad inbox` and `clad batch` print one `    image: <absolute path>` line per comment image, right after `snapshot:`.
- Update `~/clad/CLAUDE.md`: comments can carry user images (snips, pasted screenshots); read each `image:` PNG like the snapshot.

## Designer (`server/designer.py`)
- Comment images go to the model as image blocks next to the snapshot, labelled `image N: attached by the user to comment #ID`.
  Count them against the same image budget as snapshots (new comments first). One small, targeted edit; don't touch SYSTEM_PROMPT
  except one sentence saying comments may carry user images.

## Web
- The comment composer (`web/app.js` `postComment`) gets: an attach button, paste (Ctrl+V) and drag-and-drop of images, thumbnails with
  a remove ×, the same limits as chat (client-side check plus a clear server error).
- **Snip (C) goes to the comment composer when one is open** (a selection is made and the comment box is shown); otherwise to the chat
  as now. The snip toast says where it went ("Snip attached to the comment" / "...to the chat message"). Expose a small hook (for example
  `window.CladApp.addCommentImages(files) -> bool`) and use it from snip.js; keep snip.js's capture code unchanged.
- Show image thumbnails on comments in the comment list, in the Edits tray rows (and allow add/remove there via PATCH) and in the batch
  view. Click opens the image large (reuse the chat image viewer if there is one).
- Works in Part view and Assembly view.

## Rules
- Read `docs/COORDINATION.md` and follow it: small targeted Edits in shared files, re-read each file before editing, log in
  COORDINATION before any live restart, check `pgrep -f server.worker` and `systemctl --user list-units 'clad-build-*' --no-legend`
  first. Test on your own port **8819** with a copy of the live data, never against the live DB.
- Tests in `tests/` (`.venv/bin/python -m pytest tests`) for: create with images, bad type/too many/too big, PATCH add/remove,
  serving + other-user 404, cleanup on delete, CLI output, designer content blocks. The whole suite must still pass.
- Browser-check the UI headlessly (attach, paste, snip into comment vs chat, draft tray, assembly view).
- When done and tested: log in COORDINATION, restart live once (`systemctl --user restart clad`), verify :8801 answers, stop your test server.
