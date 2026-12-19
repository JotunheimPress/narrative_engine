# Text through Oracle's own API

Status: approved 2026-12-17 (owner)

Builds #31. Every text call narrative_engine makes still uses KoboldCPP's own API. Oracle passes that API through unchanged, so nothing is broken today. These calls stop working once Oracle serves text from an engine that isn't KoboldCPP (OpenRouter is next: ai-stack `TEXT_SERVICE_PLAN.md` S-7..S-12).

After this plan:
- narrative_engine speaks Oracle's API (`ai-stack/docs/wiki/text-api.md`).
- It reads what the engine can do from `GET /oracle/v1/capabilities`, and sends optional samplers only when the engine has them.
- It reports whether text leaves the machine.

What players and authors see doesn't change, except that the health answer gains three fields.

## Today
- **`services/kobold.py` `KoboldClient`** is the one client for the app, the campaigns, chat and the memory jobs (`main.kobold_client`).
  - `check_status` calls `GET /api/v1/info/version` and `GET /api/v1/model`.
  - `context_limit` calls `GET /api/extra/true_max_context_length`, cached for 30 s (10 s after a failure).
  - `generate_answer[_full]` and `chat_generate_stream` already use `/v1/chat/completions`. They send KoboldCPP's samplers as top-level fields, which is what Oracle expects.
  - `abort` calls `POST /api/extra/abort`.
  - Nothing calls `generate`, `generate_full`, `generate_stream` (`/api/v1/generate`, `/api/extra/generate/stream`) or `text_to_image` (`/api/extra/txt2img`). Images already go to ComfyUI (`main.py:1105`). The one reference is the pass-through `_YieldingKobold.generate[_full]` (`main.py:154-158`).
- **Who sends optional samplers:**
  - DRY: the campaign turn (`campaign/service.py:308-320`), chat (`chat/prompt.py:586`) and Rhapsode's story turns (`main.py:1015`).
  - `min_p`, `top_k`, `rep_pen` and `rep_pen_range` are sent everywhere.
- **`rhapsode/llm.py` `KoboldLLM`:**
  - `complete` calls `POST /api/v1/generate` with its own ChatML wrapper and the fields `max_length`, `max_context_length`, `stop_sequence`, `trim_stop`, `sampler_seed` and `grammar`. It reads `results[0].text` and `finish_reason`.
  - `status` calls the same two `/api/v1/...` calls as `check_status`.
- **Health.**
  - `main._health` (`main.py:327`) answers `GET /api/v1/health` with `model: {online, model, context}`.
  - Whimsy reads it in `whimsy/services/ne_client.py:129`.
  - `GET /api/kobold/status` (`main.py:426`) feeds the old UI's status dot (`static/js/app.js:1680`).
- **The address.**
  - `KOBOLD_URL` defaults to `http://koboldcpp:5001` in `models/schema.py:263`, `compose.yaml:32` and `run-podman.sh:127`.
  - On ai-net, `koboldcpp:5001` and `oracle:5001` reach the same Oracle.
- **Eval scripts:**
  - `eval/story_memory/run.py` calls `/api/v1/model`, `/api/extra/true_max_context_length` and `/api/extra/tokencount`.
  - `eval/chat/run.py:46` and `eval/chat/companion_side.py:42` call `/api/v1/model`.
- Oracle is live and answers capabilities (checked 2026-12-17: `koboldcpp`, `local`, context 32768, every feature true).

**Must not change:**
- What the turn, chat and memory calls send for the KoboldCPP engine. With every feature present, the request body is the same as today, so SmartCache reuse (#130) and the measured prose stay as they are.
- The `/api/v1` campaign routes, apart from the added health fields.

## Decisions
- **D-1: One capabilities read replaces the status, model and context calls.**
  - `KoboldClient.capabilities()` reads `GET /oracle/v1/capabilities` and caches the answer with the TTLs `context_limit` has today (30 s, 10 s after a failure). The last good answer is kept through a failure.
  - `check_status` and `context_limit` read from it. `online` is `engine_up`.
  - One cache, because the turn asks for the context on every call. (Claude)
- **D-2: The client keeps its name.**
  - `KoboldClient`, `main.kobold_client` and `KOBOLD_URL` keep their names. Only the paths and fields change.
  - A rename touches about 40 test patches for no change in behaviour. It is listed under "Not doing". (Claude)
- **D-3: Optional samplers are sent only when `features` says so.**
  - Without `features.dry`, every `dry_*` field is dropped, and without `features.xtc`, every `xtc_*` field. This happens in one place, the client, just before it sends. Callers keep building the parameters they build today.
  - Fields that every engine Oracle plans to support (`temperature`, `top_p`, `top_k`, `min_p`, `rep_pen`, `rep_pen_range`, `seed`) are always sent. Oracle drops what an engine lacks and names it in `X-Oracle-Dropped`. The client logs that header once per field name, at warning.
  - When `features` can't be read (Oracle is down), the fields are sent as they are. The call then fails on its own, as it does today. (Claude)
- **D-4: Remove the dead raw calls.**
  - `generate`, `generate_full`, `generate_stream` and `text_to_image` go from `KoboldClient`, and the two `_YieldingKobold` pass-throughs go with them.
  - Moving them would mean writing code nobody runs. (Claude)
- **D-5: Rhapsode moves to `/v1/completions` and keeps its own wrapper.**
  - `KoboldLLM.complete` sends:
    - `prompt` (the ChatML wrapper, unchanged);
    - `max_tokens` (was `max_length`);
    - `stop` (was `stop_sequence`);
    - `seed` (was `sampler_seed`);
    - `grammar`;
    - `temperature`, `top_p`, `top_k` and `rep_pen`.
  - It drops `trim_stop`, because Oracle already leaves the stop string out. It also drops `max_context_length`: Rhapsode's prompts are well under the window, and the `max_context_length` keyword argument stays only so existing callers keep working.
  - It reads `choices[0].text` and `choices[0].finish_reason`. `Generation.params` records what was sent.
  - Whether the ChatML wrapper suits the loaded model is a separate question. Changing it would change Rhapsode's output, so it stays as it is. (Claude)
- **D-6: Rhapsode refuses what the engine can't do, rather than silently getting something else.**
  - A call with `grammar` when `features.grammar` is false raises `LLMError("the text engine has no grammar support")`, without sending.
  - Any call when `features.raw_completions` is false raises `LLMError("the text engine has no raw completions")`.
  - A `seed` when `features.seed` is false is still sent, but `Generation.seed` is recorded as `None`, so the record doesn't claim the run can be repeated.
  - `KoboldLLM.status` reads capabilities, as in D-1.
  - An unchecked grammar would come back as a 422, and a dropped seed would quietly break the reproducible beats. (Claude)
- **D-7: Health reports where text goes.**
  - `GET /api/v1/health` `model` gains `engine`, `where` and `leaves_machine`. They are added, not replaced: Whimsy ignores fields it doesn't know.
  - `GET /api/kobold/status` gains the same three fields.
  - Showing them to the user is Whimsy's part, so a Whimsy issue is opened (S-5). narrative_engine's own old UI shows "leaves this machine" next to the model when `leaves_machine` is true.
  - The text API page says "Say so to the user", and narrative_engine is headless for the campaigns. (Claude)
- **D-8: The default address becomes `http://oracle:5001`.**
  - This changes `models/schema.py`, `compose.yaml` and `run-podman.sh` (the host form stays `http://localhost:5001`).
  - A saved `kobold_settings.json` that holds `http://koboldcpp:5001` still works, because both names reach Oracle.
  - The text API page's step 4 allows this once no `/api/...` path is left. (Claude)
- **D-9: The eval scripts move too.** `/api/extra/tokencount` becomes `POST /oracle/v1/tokencount` (`{"text"}` → `{"tokens", "exact"}`), and the model and context come from capabilities. "No `/api/...` path left" (#31) covers them. (Claude)

## Open questions
None. Every step can be built now. S-6 changes the running service and asks first.

## Steps
### [x] S-1: The client reads capabilities, and status, context and health come from it
- Files: `services/kobold.py`, `main.py` (`_health`, `/api/kobold/status`), `campaign/api.py` (the health route's schema, if typed), `openapi/v1.json`, new `campaign/tests/test_oracle_client.py`
- Interfaces:
  - `async KoboldClient.capabilities() -> dict | None`: the last good answer, or `None` if it was never read.
  - `check_status() -> {online, version, model, engine, where, leaves_machine}`, where `version` is `/health`'s `version`, or `""`.
  - `context_limit() -> int | None`: `capabilities.context`.
  - The health `model` adds `engine: str`, `where: str` and `leaves_machine: bool`.
- Values: TTL 30 s, 10 s after a failure; probe timeout 3 s.
- Check:
  - The new tests use an `httpx.MockTransport` Oracle. They check that the only paths called are `/oracle/v1/capabilities` (plus `/health` for the version), that `engine_up: false` reads as offline, that the cache keeps the last good answer when a probe fails, and that the health answer carries the three fields.
  - `.venv/bin/python -m unittest discover -s campaign/tests -t .` passes. The health test (`campaign/tests/test_api.py`) is updated.
- Needs: nothing
- Ticket: #158
- Done 2026-12-17: `unittest campaign.tests.test_oracle_client` → 6 OK (two mutations caught); campaign suite OK (1250, 46 skipped); chat OK (19 skipped); `rhapsode.tests.test_health` OK.

### [x] S-2: Calls send only what the engine supports, and abort goes to Oracle
- Files: `services/kobold.py`, `main.py` (remove `_YieldingKobold.generate[_full]`), `campaign/tests/test_oracle_client.py`
- Interfaces:
  - `abort(genkey)` calls `POST /oracle/v1/abort {"genkey"}`.
  - A private `_fit(params) -> dict` applies D-3, and every chat call uses it.
  - `generate`, `generate_full`, `generate_stream` and `text_to_image` are removed.
- Values: `dry` covers the fields that start with `dry_`; `xtc` covers the fields that start with `xtc_`. `X-Oracle-Dropped` is logged once per field name.
- Check:
  - With every feature true, the body that `chat_generate_stream` and `generate_answer_full` send matches today's byte for byte (built from `campaign.service`'s turn parameters).
  - With `dry: false`, no `dry_*` field is sent.
  - Abort hits `/oracle/v1/abort`.
  - A grep finds no `/api/` path left in `services/kobold.py`.
  - The campaign, chat and rhapsode suites pass.
- Needs: S-1
- Ticket: #159
- Done 2026-12-17: `unittest campaign.tests.test_oracle_client` → 15 OK (four mutations caught: no fit, the fit skipped in the stream, the log not deduped, abort to the old path); no `/api/` path in `services/kobold.py`; campaign OK (46 skipped), chat OK (19 skipped), rhapsode OK.

### [x] S-3: Rhapsode completes through `/v1/completions` and checks features
- Files: `rhapsode/llm.py` (and the docstring at its top), `rhapsode/tests/test_llm_oracle.py` (new)
- Interfaces: `KoboldLLM.complete` keeps its signature. `KoboldLLM.status()` returns what `check_status` returns. The `LLMError` wording is as in D-6.
- Check:
  - The MockTransport tests check the body that is sent (D-5's fields, with no `max_length`, `sampler_seed`, `trim_stop` or `max_context_length`).
  - They check that `choices[0]` is parsed and that `finish_reason == "length"` gives `truncated`.
  - They check the grammar refusal without a request, the raw-completions refusal, and that `seed` is recorded as `None` when `features.seed` is false.
  - `-s rhapsode/tests` passes.
- Needs: S-1 (it reads the same capabilities shape; it can share a small helper)
- Ticket: #160
- Done 2026-12-17: `unittest rhapsode.tests.test_llm_oracle` → 6 OK (three mutations caught: no grammar check, the seed always recorded, truncation not read); rhapsode suite OK; `python -m rhapsode.harness.play --help` OK. The live grammar call waits for S-6.

### [x] S-4: The eval scripts and the default address move to Oracle
- Files: `eval/story_memory/run.py`, `eval/chat/run.py`, `eval/chat/companion_side.py`, `models/schema.py`, `compose.yaml`, `run-podman.sh`, `CLAUDE.md` (the topology table, the `KOBOLD_URL` row, the text-generation flow, the window note under Muninn and the `rhapsode/llm.py` note under Build status, which all name KoboldCPP's own API)
- Values: the default is `http://oracle:5001` on ai-net and `http://localhost:5001` on the host.
- Check:
  - `grep -rnE '/api/(v1/(generate|model|info)|extra/)' --include=*.py --include=*.sh --include=*.yaml . --exclude-dir=.venv` finds only comments that name the old API.
  - `.venv/bin/python -m py_compile` passes on each eval script.
  - The three suites pass.
- Needs: S-2, S-3
- Ticket: #161
- Done 2026-12-17: the grep finds only `eval/campaign/prompt_cache.py:78`, a comment naming KoboldCPP's `/api/extra/perf`; the three eval scripts compile; `bash -n run-podman.sh` OK; campaign OK (46 skipped), chat OK (19 skipped), rhapsode OK. `oracle` and `koboldcpp` both resolve to Oracle from inside the running container (checked, read only).

### [x] S-5: Whimsy is asked to show where text goes
- Files: none here. This step opens a Whimsy issue (JotunheimPress/whimsy) asking it to show `model.leaves_machine` from `/api/v1/health` where it shows the model. narrative_engine's old UI (`static/js/app.js` near line 1680) shows "leaves this machine" next to the model.
- Check: the issue is open and linked from #31. With a mocked status of `leaves_machine: true`, the old UI's status label shows the note (manual check in a browser, or a unit check of the label function).
- Needs: S-1
- Ticket: #162
- Done 2026-12-17: JotunheimPress/whimsy#74 opened and linked from #31. The old UI's label is `koboldLabel(status)` in `static/js/app.js`: run under node, it gives "m · leaves this machine" for `leaves_machine: true`, "m" for false and "Text model" with no model; `node --check` OK.

### [x] S-6: Live on the workstation (changes the running service: ask first)
- What: rebuild the NE container from the merged code. This picks up the new default address unless a saved `kobold_settings.json` overrides it, which works either way. Tag a rollback image first, then `./run-podman.sh --rebuild`.
- Undo: run the tagged rollback image.
- Check:
  - `curl -s localhost:7866/api/v1/health` shows `engine: koboldcpp`, `where: local` and `leaves_machine: false`.
  - One campaign turn on the scratch project streams and saves (this uses the GPU: ask).
  - One Write for me works too.
  - Oracle's log shows no `/api/` paths from narrative_engine during the turn.
- Needs: S-1..S-4 merged
- Ticket: #163
- Done 2026-12-17: rollback image `localhost/narrative_engine:rollback-pre-oracle`, rebuilt from `a2eba39`; `KOBOLD_URL` in the container is `http://oracle:5001`. Health: `engine: koboldcpp`, `where: local`, `leaves_machine: false`. On a throwaway campaign in the scratch project: one turn streamed and saved (172 `text` events, `done`, 18.6 s), and one Write for me streamed (after turning on the throwaway player's actions and words). The container log showed no errors or dropped fields. One Rhapsode `complete` with a grammar and seed 11 gave `'YES'` twice. The throwaway campaign, world and player were deleted by id. Oracle keeps no access log, so the "no `/api/` paths" check rests on S-4's grep (D-12).

## Likely failures
1. **Oracle is down when narrative_engine starts.** `capabilities()` returns `None`, health reads offline and the turn fails as it does today. The next probe after 10 s recovers. → S-1's tests cover "never read" and "failed after a good read".
2. **KoboldCPP's chat endpoint behaves differently through `/v1/completions` for Rhapsode** (stop handling: the `<|im_end|>` stop string must still end the reply). → S-3 checks against a MockTransport. S-6's live turn uses the campaign path, not Rhapsode, so S-3 also runs `rhapsode/harness/play.py --help`, and one live `complete` with a grammar when the GPU is allowed (asked in S-6).
3. **The body changes for the local engine and breaks SmartCache reuse**, for example because the field order or `stream` changed. → S-2's byte-for-byte check with every feature present.
4. **A saved settings file holds an old address that isn't on ai-net** (a host-only `localhost:5001` inside the container). This is unchanged by this plan and is reported by health as today. → nothing to build. S-6's health check would show it.
5. **`X-Oracle-Dropped` floods the log on every turn.** It is logged once per field name per process. → S-2's test sends two calls and expects one log line.

## Not doing
- Renaming `KoboldClient`, `kobold_client` or `KOBOLD_URL` (D-2). That can be a separate tidy-up once OpenRouter is live.
- The assistant-prefill continuation in `chat_generate_stream` (a trailing assistant message). It works on KoboldCPP; whether OpenRouter honours it is ai-stack S-7's measurement. If it doesn't, the extra rounds come back as a new turn, and that becomes its own issue.
- Rhapsode's ChatML wrapper versus the loaded model's template (D-5).
- Removing KoboldCPP's endpoints from Oracle (a later ai-stack plan).
- Whimsy's own calls to the model, if any. They belong to Whimsy's own issue (El-Iguana/companion#162 lineage).

## Decided while building
- **D-10: The status check always probes, and reads `/health` beside it.** `check_status(fresh)` asks again even within the cache's 30 s, so health never reports a stale "online". The version comes from Oracle's `/health`, asked at the same time, so the health route's 2 s limit covers both. If wrong: one extra small call per health probe (health answers are already kept 5 s). (Claude)
- **D-11: Rhapsode keeps its own small capabilities cache rather than importing `services/kobold.py`.** The engine imports nothing from the app (CLAUDE.md, App integration), so `KoboldLLM.capabilities` repeats the 30 s / 10 s cache in about 20 lines. If wrong: two caches to keep in step. (Claude)
- **D-12: The live check for "no `/api/` paths" relies on the code, not Oracle's log.** Oracle keeps no access log (`oracle/server.py`, `log_message` is silenced because health is polled every few seconds), so S-6 couldn't read the paths it was called on. S-4's grep and the client tests' "no `/api/` path" check cover it. If wrong: a call the tests miss would still work through Oracle's pass-through until that is removed. (Claude)
