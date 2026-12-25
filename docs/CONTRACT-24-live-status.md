# Contract 24: true live status of the resident Claude

## Problem
The banner (`#workbanner`) shows "Done" or disappears while the resident Claude still works. `server/activity.py` infers the end of work from
`clad` calls: a second `clad say` (`on_say`), `clad activity --done` (also sent by subagents), every finished build (`Build._finish`) and timeouts.
Between those calls it does not know that subagents are running. The timer restarts at each build and the timeline shows old requests.

## 1. New `server/resident.py`: reads the resident's transcript
Files as in `tokens.transcript_files()`: main `<root>/<sid>.jsonl`, agents `<root>/<sid>/subagents/agent-<id>.jsonl`. Reuse that lookup (split a helper out if handy).
Tail incrementally by offset, complete lines only. The main file is 40+ MB: on first use start about 2 MB before the end, never read it whole.
Handle truncation/replacement/session change. Unreadable or not configured = `available()` False. Every parse error is swallowed. Thread-safe. Polled at most once per second.
Main file lines (all have `timestamp`, ISO Z, unless noted):
- turn open: `type:"user"` whose `message.content` is a string, or any `type:"assistant"` line. Ignore lines with `isSidechain: true`.
- turn end: `type:"system", subtype:"turn_duration"`; field `pendingBackgroundAgentCount` (absent = 0). When 0, drop every running agent (self-healing).
  A user message starting with `[Request interrupted by user` (string or text block) also ends the turn.
- agent start: assistant `tool_use` named `Agent` (`input.description`, `input.prompt`, block `id`). Its result is a `type:"user"` line with
  `toolUseResult` = `{status:"async_launched", agentId, description}` for background agents (keep running, remember agentId); any other result for that tool_use id ends it.
- agent resumed: `tool_use` `SendMessage` with `input.to` equal to a known agent id: running again.
- agent end: `type:"queue-operation", operation:"enqueue"` with `content` starting `<task-notification>`, `<task-id>` = agent id and a `<status>` (completed, failed, killed, stopped).
  `TaskStop` for its id too.
- a user message starting "You were restarted" clears all agents and opens a turn.
- current action: the newest `tool_use` of the main session; text = `input.description`, else for Read/Edit/Write "Reading|Editing|Writing <basename>", else none. Never expose commands, prompts or file contents.
  Skip descriptions of Agent calls themselves and tools without useful text. Same for each running agent, from the tail of its own file.
- stale guard: nothing written to the main file or any running agent's file for `CLAD_RESIDENT_STALE` (900 s) = not busy.
API: `available()`, `snapshot()` -> `{turn_open, turn_ended_at, action:{text,ts}|None, agents:[{id, description, prompt, started_at, action:{text,ts}|None}]}` (`prompt` is internal: only for matching below).

## 2. `server/activity.py`: a job per request
Only for projects answered by the resident (not builtin, not the user's own Claude/MCP), and only when `resident.available()`. In all other cases behaviour stays exactly as it is.
- `_J[pid] = {since, started_at, message_id, comment_ids, title, kind}`. `read_steps` creates it. A later pickup during the job makes the newest message/edits current
  (`started_at`, `title`, ids are replaced) and keeps `since`. Title: message text on one line, max 120 chars; edits: "3 edits" or the comment text.
- A resident-side `step`/build without a job creates one (title None) if the resident is busy at that moment.
- **Busy** = turn open, or a running agent of this project started at or after `since`. An agent belongs to a project when its prompt mentions that project's slug (whole word); an agent whose
  prompt mentions no slug of a project with an open job belongs to all of them.
- While a job is open: `on_say`, `end_work("Done")` from `--done` and a finished or failed build do NOT end the work. The state returns to `working` with the job's `started_at`. `result` and the `version` event are still published.
  ACK_GRACE and WORK_TTL do not apply while busy.
- **End**: a turn ended after `started_at`, not busy, and this has been so for 3 s (`CLAD_SETTLE`). Then `end_work(pid, "Done")` (batch holds keep their own rules). The ticker checks this.
  If the resident never shows a turn after the pickup (stopped at a dialog), the old WORK_TTL applies.
- "Stop waiting", switching the assistant and deleting the project end the job at once.
- `state_json` gets `"request": {kind, title, started_at, message_id, comment_ids} | None` and `"agents": [{description, action, elapsed}]` (this project's running agents). `step` = what happens right now: the build
  stage while building; otherwise the newest of the explicit `clad activity` step (stays at least 10 s) and the live action of the main turn or an agent. `kind="auto"` steps only count if there was no live action in the last 60 s.
  With the main turn over and agents running, it is the most recently active agent: "<description>: <action>".
- The ticker publishes `activity` when step/agents/state changed (compare without elapsed/now, at most once per second), so the UI needs no polling.

## 3. `web/live.js`, `web/live.css`: a simpler bar
Same `#workbanner`, same style (dark, peach accent, Exo 2, no new buttons).
- Collapsed, one line: dot, `step`, part name, "2 agents" when agents run, elapsed since the current request was picked up. Build segments as now.
- Expanded: the request in quotes ("Your message: ..." or "Your edits: ..."), one row per running agent (description, current action, elapsed), then at most 5 steps **of this request only**
  (`ts >= request.started_at`, else the state's `started_at`). Drop build stage rows (keep built/failed), merge equal neighbours, no "Done"/"Answered" rows. Keep the build error view.
- The chat typing line and the pill use the same state and must agree with the bar. No "Done" flash while the state is working.
- Escape all text.

## Tests
`tests/test_resident_status.py` with a synthetic transcript in a temp dir (short CLAD_SETTLE via monkeypatch). Cover: agents keep it working after turn end, `say`, `--done` and a build; ends after the last agent's notification and the closing turn;
two agents, one ends; new message during a job switches title and start time; the slug matching; pendingBackgroundAgentCount 0 heals; stale guard; no transcript = old behaviour; partial last line; prompts and commands never in `state_json`.
A replay of the real shape: turn end with 2 pending agents, 70 s of silence, agent builds, `--done` from one agent, both hand back, final turn.
