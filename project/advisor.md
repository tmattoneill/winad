# Advisor: ask WinAd questions in plain language

Status: A0 built (20 Dec), A1 built (22 Dec) and A2 built (30 Dec) on `function/advisor`, with history rating and export; A3-A6 not started. Plan agreed with Matt on 19 Dec.

## Branch and template
- Branch `function/advisor`, from `main` after the YieldScope rebrand merged (19 Dec), in its own worktree (`C:\dev\winad-advisor`) so it doesn't touch the UI work in `C:\dev\winad`.
- The pane follows `project/yieldscope.md`: Ink and Paper themes, Mint for actions, Manrope, IBM Plex Sans and mono, 24px rows, 4px spacing, `components/` and the drawer patterns, and a sample on `reference.html`. The user-facing name is "Advisor"; internal names stay `winad`.

## Shape
- An Advisor pane docks on the right of every screen, so a question carries the current session, screen and selection (an auction, a request, a finding). One hotkey opens it; I'll pick a free key in `keys.ts`, since 0 to 9 are all taken.
- The answer shows the tools it used and links each fact into Auctions, Brief, Requests or Creatives.
- Back end `src/winad/advisor/`: providers, read-only tools, reference knowledge, and a loop with step and token limits.
- Route module `api/routes/advisor.py` (added to the fixed list in `app.py`): `POST /api/advisor/ask` streamed over SSE, plus `GET` and `PUT /api/advisor/config`.

## Deployment: one install per customer, private repo by invite
- Each customer (Medal, a consultancy, a publisher) clones the repo and runs it on their own machines and network. Nothing customer-specific lives in code.
- `<data dir>/advisor.yaml` holds the provider, model and base URL, following the `rules.local.yaml` pattern; keys go in `secrets.env`. An admin can lock the provider for their team.
- For a hosted version later, per-user state stays keyed by user and out of module globals. Out of scope now.

## Providers (local by default)
- `local` (default): an OpenAI-compatible server on localhost, such as Ollama or LM Studio. It never falls back to the cloud. With `allow_lan: true` it may use a model server on your own network (see A2 as built). WinAd recommends a tool-calling model (Gemma 4 12B, `gemma4:12b` in Ollama; the default since 30 Dec, in place of Qwen2.5) and tests Ollama on the native x64 box first, then the ARM64 VM.
- Bring your own key (the main path): paste an Anthropic or OpenAI key. WinAd checks it with a small test call and shows the model list, then uses it. Keys go in `secrets.env` as `ANTHROPIC_API_KEY` and `OPENAI_API_KEY`, added to `KNOWN`.
- SSO / OAuth through a company account (later, milestone A6; not the short-term path):
  - Built now: the provider interface takes a credential source (`key` or `token`), so SSO can be added later without reworking the adapters, the Admin tab or the tools.
  - Anthropic: Claude Console sign-in through the org's SSO (`ant auth login`) gives a short-lived token for one workspace. WinAd would read it from `ant auth print-credentials --access-token` and never store it. That's the Console (API) org, not Claude Enterprise chat seats.
  - OpenAI: check, when this milestone starts, whether OpenAI offers any SSO or OAuth for API calls from third-party apps. Until then, OpenAI is key-only.
  - Generic OIDC (authorization code with PKCE through a loopback redirect on the `winad ui` port) for a customer gateway in front of a model, using the customer's own app registration. WinAd ships no client id.
  - Tokens are kept in memory; any refresh token goes in `secrets.env` and can be revoked from Admin.
- Later, not now: `custom`, meaning any OpenAI-compatible base URL, a self-hosted gateway or DeepSeek, with a warning about where the data goes.
- Two wire adapters (OpenAI-compatible and Anthropic Messages) on the standard library (`advisor/http.py`), so no new runtime dependency; `winad.enrich` stays isolated.
- Admin gets an Advisor tab: choose a provider, add a key or sign in, test it, see where each value comes from and its last four characters.

## Knowledge: captured plus reference
- Captured-data tools, all read-only over the `mode=ro` store: `sessions`, `session_summary`, `findings`, `auctions(filter)`, `bids(auction)`, `requests(query)` using the `core/query.py` language, `prebid_info` (versions, bidders, timeouts, from `checks.py`), `floors(session, ad_unit)`, `vendor_info(host)` from `rules.yaml`, and `ids_and_consent`.
- Reference tools: `reference_search` over curated docs shipped as package data. That's a WinAd glossary and the price-naming rules (spec section 3), Prebid bidder codes and adapter endpoints, the meaning of GAM key-values, and the hosts and ID modules of each vendor. Searched by keyword (no embeddings, no new dependency).
- Worked targets as golden tests:
  - "Why am I not seeing requests from Amazon?": vendor_info, then requests with `host:amazon-adsystem`, then findings, then the reference APS notes.
  - "What version of Prebid am I using?": prebid_info.
  - "What's the average floor CPM on this ad unit this session?": floors. Check that floors are kept per ad unit (`bids.py` gathers them per request today); add that to the parser if they aren't.
- If a session can't answer the question, the Advisor says so and names what to capture, rather than guessing.

## Privacy (principle 3)
- Every tool result passes through a redactor built on `cdp/redact.py`. It removes cookies, ID values, IPs, consent strings and user-agent detail, and keeps vendor, host, price and timing.
- The first time you switch to a cloud provider, it shows what will be sent and to whom, and asks you to confirm. A "sent" panel shows every payload exactly as it went out.
- History is saved as JSONL in `<data dir>/advisor/`, never in the session store.

## Milestones
1. A0: providers (local, Anthropic key, OpenAI key, with key checks) plus `winad ask "..."` against a stored session; tests use a fake provider.
2. A1: captured-data tools, redactor, the loop; golden tests on redacted fixtures (right tool called, nothing private sent).
3. A2: reference pack and `reference_search`; per-ad-unit floors if they're missing.
4. A3: API route with SSE, plus the Admin Advisor tab (add, test and remove a key).
5. A4: the Advisor pane in the YieldScope template, with vitest tests and a `reference.html` sample, checked in both themes at the yieldscope.md sizes.
6. A5: `project/advisor.md`, decisions.md, the README "Set up the Advisor" section, and a version bump.
7. A6 (later): SSO / OAuth sign-in (the Anthropic `ant` CLI token, then OIDC with PKCE for gateways, then OpenAI if it supports it), tested against a fake identity provider, with Admin sign-in and sign-out.

## A0 as built (20 Dec)

- `src/winad/advisor/`: `config.py` (`advisor.yaml`), `http.py` (standard-library transport; never follows a redirect), `providers.py` (`local`, `anthropic`, `openai`; a `Credential` is a key now or a token later), `ask.py` (session summary and prompt).
- `winad ask "question" [--session N] [--provider P] [--model M] [--dry-run]`. A0 sends only an aggregate summary: counts, vendor names, Prebid versions, bidder bid and win counts. No URLs, hosts, IDs or bodies. `--dry-run` sends nothing and prints a short account of what would go: where to, the question, the redacted session summary, the tool names and the size of the instructions; add `--json` for the full first request, tool schemas included.
- `winad advisor check` lists the provider's models (`GET /models`, no tokens used) and says whether the key and model work.
- Defaults: `local` at `http://localhost:11434/v1` with `qwen2.5:7b-instruct`; Anthropic `claude-opus-5-5`; OpenAI has no default model (pick one from `advisor check`). `local` refuses any base URL that isn't loopback; cloud base URLs must be https.
- Anthropic requests to models that take it carry the server-side refusal fallback (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`); a refusal is reported, not shown as an answer.
- `ANTHROPIC_API_KEY` and `OPENAI_API_KEY` are in `secrets.KNOWN`, so the Admin panel lists them and the launched app never inherits them.
- Tests: `tests/test_advisor.py` (fake transport, no network).
- Not yet tried against a real Ollama, Anthropic or OpenAI server.

## A1 as built (22 Dec)

- `advisor/tools.py`: 11 read-only tools over one session, each with a closed JSON schema and checked arguments: `list_sessions`, `session_summary`, `findings`, `list_auctions` (the Auctions filter), `auction_detail`, `search_requests` (the Requests query language, with totals by vendor, host and status), `prebid_info` (versions, the Prebid config the hooks saw, auction timeouts, hook counts per bidder), `vendor_activity` (`checks.vendor` plus the vendor's rules), `classify_host`, `floors` (per vendor, from bid request bodies; not per ad unit yet, A2), `ids_and_consent` (ID source shares, GAM consent signals; never ID values).
- `advisor/redact.py`: every tool result goes through `ResultRedactor`, built on the fixture redactor. URL query values, ID-like runs, emails, IPs and user folders become stable `rdx` tokens; cookies, headers, bodies, markup, initiators and user agents are dropped. Ad setup names (ad unit codes, GAM paths, vendors, bidders, hosts, sizes) stay readable. Tokens the model sends back in tool arguments are swapped for the originals, so an auction id still works.
- `search_requests` shows only `scheme://host/...` for requests with no ad vendor: the app's own API paths name the user's games and follows (seen on session 18), and short ids there pass the ID test.
- `advisor/loop.py`: at most 8 model calls (`--max-steps`) and 24 tool runs per question; each result is cut to 12,000 characters; the last step asks for an answer without tools. Bad arguments, unknown tools and tool crashes go back to the model as error results (a crash never sends its message). Anthropic assistant turns are sent back exactly as they came (thinking blocks included); OpenAI-format turns use `tool_calls` and `role: tool`.
- `winad ask` uses the tools by default (`--no-tools` for the A0 behaviour), prints each tool call as it runs, and appends the question, answer, steps and every payload sent to `<data dir>/advisor/history.jsonl`. `max_tokens` now defaults to 16,000.
- Checked on session 18 (real Medal data, not committed): no emails, IPs or user folders in any tool result; `check_lines` flags only a GAM ad unit path (kept on purpose) and a Pubx.ai parameter name.
- Tests: `tests/test_advisor_tools.py`: golden questions on the recorded fixture (Amazon requests, floors), planted private values never sent, wire formats for both providers, the limits.
- Still not tried against a real model.

## A2 as built: the reference pack (30 Dec)

The plan called for a small curated pack shipped as package data. Matt asked for the whole of Prebid's canonical material instead (30 Dec), so the pack is built on each machine from the public repositories and nothing is shipped or committed.

- `advisor/reference.py`: `winad advisor reference build` clones seven sources into `<data dir>/advisor/reference/src/` (shallow, blobless, sparse: only the files each source's patterns name) and indexes them in one SQLite FTS5 file, `<data dir>/advisor/reference.db`. Still keyword search, no embeddings, no new dependency; it needs `git`, which the install already does.

  | Source | Repository | What is indexed |
  | --- | --- | --- |
  | `prebid-docs` | prebid/prebid.github.io | every Markdown page of docs.prebid.org |
  | `prebid.js` | prebid/Prebid.js | `modules/`, `src/` and `libraries/` source, module docs |
  | `prebid-server` | prebid/prebid-server | docs, `static/bidder-info`, `static/bidder-params`, adapters, `openrtb_ext` |
  | `prebid-server-java` | prebid/prebid-server-java | docs, bidder config and params |
  | `openrtb` | InteractiveAdvertisingBureau/openrtb2.x | the 2.x spec and implementation guide |
  | `tcf` | InteractiveAdvertisingBureau/GDPR-Transparency-and-Consent-Framework | `TCFv2/` |
  | `gpp` | InteractiveAdvertisingBureau/Global-Privacy-Platform | core and section specs |
  | `notes` | `<data dir>/advisor/reference/notes/` | your own Markdown and text files |

- First build on 30 Dec: about 5,300 files and 28,000 passages, a 38 MB index and 52 MB of clones, in 13 seconds on a fast line. Run it again to update; each source is replaced whole.
- Version pinning: `--ref prebid.js=9.53.0` indexes a tag or branch in place of the default branch. One ref per source at a time. Every result carries its ref, and the instructions tell the model to compare it with the version `prebid_info` reports. Not built: choosing the ref from the session by itself.
- Passages: Markdown is cut by heading (title = path, page title, heading trail); code, YAML and JSON by whole lines; 1,800 characters at most. Tests, `AGENTS.md`, `CLAUDE.md`, `.github` and files over 400 KB are left out.
- Search: the question's words, quoted so nothing reads as FTS syntax; words of four letters or more also match as a prefix. All words first, then any word. BM25 with the title and the words inside the path (`rubiconBidAdapter` also counts as "rubicon bid adapter") weighted above the text, and written docs ranked ahead of source that matches equally well.
- Tool 12, `reference_search(query, source?, limit?)`. It is the first `public` tool: its results go through `ResultRedactor.public`, which keeps code, hashes and example URLs readable (the normal pass would turn them into tokens) and still removes emails, IPv4 addresses, user folders, dropped keys and any private value already seen in the conversation. A public tool must never echo its arguments, since the loop swaps tokens back to originals before running it.
- `winad advisor reference status` and `winad advisor reference search "..."` show what the pack holds and what the tool would return.
- `allow_lan: true` in `advisor.yaml` lets `local` use a base URL on a private network (a private, link-local or loopback address, or a name whose every address is one); public addresses are still refused, and without the setting only loopback works. For Ollama on the Mac mini: start it there with `OLLAMA_HOST=0.0.0.0`, then set `base_url: http://<mini's address>:11434/v1`. The traffic is plain HTTP on the LAN; what crosses it is the question, the session summary and redacted tool results. `winad ask` says where it is sending, and `--dry-run` shows it.
- The default local model is now `gemma4:12b` (was `qwen2.5:7b-instruct`): 7.6 GB at 4-bit, so it fits the 24 GB Mac mini with room to spare. Not yet tried with the Advisor's twelve tools; there are public reports of Gemma 4 12B stumbling on long system prompts with ten or more tools, so `winad ask` on a real session is the test, and `gemma4:26b` (18 GB) is the next step up if it does.
- Tests: `tests/test_advisor_reference.py` (a fake git, no network): globs, cutting, search and ranking, rebuilds, the tool and the loop (passages readable, planted private values never sent), LAN rules, the CLI.
- Tried for real: the build and searches against the live repositories on Linux. Not tried: a build on Windows, or the tool with a real model.

### The rest of A2 (30 Dec, later the same day)

- The `winad` source: `config/reference/glossary.md` and `prices.md`, shipped as package data and indexed by every build. The price names follow `ui-ux-spec.md` section 3; keep the two in step. Among passages that match about as well, `winad` and `notes` rank first, then written docs, then source code.
- `winad advisor reference build --for-session N` (0 for the latest) reads the Prebid.js version the session's hooks reported and indexes that release tag. A `--ref prebid.js=...` given by hand wins; a version that isn't a plain release (a `-pre` build) falls back to the default branch and says so.
- Floors per ad unit. Bid parser v7 keeps `imp_floors` for OpenRTB requests: each imp's `id`, `tagid`, `bidfloor` and `bidfloorcur`. The `floors` tool places each on an ad unit by the Prebid bid id in `imp.id` (from `bidRequested` hooks), else by `imp.tagid`, and says which it used; it reports count, min, median, mean and max per unit, by vendor, and takes an `ad_unit` filter. Sessions analysed before v7 need `winad analyse`; the tool says so. Bidders with their own request format stay in the per-vendor list only.
- The hooks now keep the price floors module's verdict on each `bidResponse` (`floor`: value, rule, rule value, currency, CPM after adjustments), read from `bid.floorData`. The tool reports it per ad unit as `prebid_floors_module`. Only captures made after this change have it.
- Golden question: "Why am I not seeing bids from Amazon?" runs `vendor_activity`, then `reference_search`, with nothing private sent (`test_golden_amazon_question_uses_the_session_then_the_reference`).

## History: rate answers, export training examples (30 Dec)

Built for the plan to tune a local model on answers a stronger model got right.

- `advisor/history.py`. Every saved exchange now has an 8-character `id`; older records get one from their time and question. Ratings live in `<data dir>/advisor/ratings.json`, so `history.jsonl` is still only appended to.
- `winad advisor history` lists exchanges (`--rating good|bad|unrated`, `--last N`); `show <id|number|last>` prints one in full; `rate <id|number|last> good|bad|none [--note ...]` rates it.
- `winad advisor history export --out train.jsonl` writes the exchanges rated good as training examples: one JSON object per line with `messages` and `tools` in the OpenAI chat format, the same shape whether a local model or Anthropic answered (Anthropic thinking blocks are dropped). Each is rebuilt from the last payload sent plus the answer, so it holds only what a model already saw: the question, the session summary and redacted tool results. It is still session data; check the file before it leaves the machine.
- Not built: the fine-tune itself. The export is the input to whatever does it (Unsloth, MLX, `llama.cpp` LoRA).

## Ad server: Google Ad Manager (30 Dec)

Matt asked for GAM knowledge in the pack and for all ad server data to be detected and extracted.

**What WinAd now reads from GAM**

- GAM parser v2 (`analysis/gam.py`). On top of slots, sizes and key-values: privacy flags (`npa`, `rdp`, `tfcd`, `tfua`, `ltd`), consent and identity signals as present or absent (`addtl_consent`, `ppid`, `a3p` secure signals), video settings (`vpos`, `vpmute`, `vpa`, `plcmt`, `sdkv` and the rest), the page host, whether the request was single request architecture, and the name of every parameter sent (`params`). Values that identify the user are never copied.
- `gam_response.served`: the line item, creative, yield group and mediation tag ids from GAM's `google-lineitem-id`, `google-creative-id`, `google-mediationgroup-id` and `google-mediationtag-id` response headers, one value per slot. These work on sessions with no hooks. Seen on the recorded Medal fixture: -2 and -1 where no reservation line item served. WinAd keeps the number and does not say which case each is.
- GPT hooks: every key-value on the slot (not only `hb_*`), page-level key-values at `slotRequested`, category exclusions, and on `slotRenderEnded` the creative template id, source-agnostic creative id, label, yield group and company ids, `slotContentChanged` and the response identifier. One new event, `slotVisibilityChanged`, with its in-view percentage. All reads; the hook tests still forbid every setter.
- Stored sessions need `winad analyse` for parser v2; the hook fields need a new capture.

**The `ad_server` tool** (tool 13): per ad unit, what was requested (sizes, key-values), what rendered (filled, empty, filled by Google's own demand, viewable), and the line items, orders, advertisers, creatives and yield groups that served; page key-values; privacy flags, consent and identity signals; video settings; every request parameter name seen. Filters: `ad_unit`, and `key` to list all values of one key.

Key-value values are returned as list items under their key's name, never as dict keys. The redactor reads values, not keys, and a publisher can put an identifier in a key-value: a first draft of this tool leaked a planted PPID that way, and `test_ad_server_keeps_the_ppid_from_the_model` now guards it. Any new tool that counts by a captured value must do the same.

**GAM knowledge in the pack**

- Four new sources: `gpt` (Google's own GPT type definitions, whose doc comments are the API reference; cut by interface), `gpt-samples`, `ima-samples` and `vast` (IAB VAST 4.x). Eleven cloned sources in all.
- `config/reference/gam.md`: what WinAd reads from GAM and what each value does and does not mean. Written from the parser and the GPT types.
- Not in the pack: Google's Ad Manager Help Center. It is not in a public repository, so a build cannot clone it. Pages you save as Markdown or text into `notes/` are indexed like any other note.

**What WinAd still cannot extract**

- Line item, order and advertiser names, priorities, rates and pacing: they are in GAM, reachable only through the Ad Manager API with Medal's credentials. That would be an enrichment source (`enrichment.md`), not capture.
- Prices paid, and AdX and Open Bidding bids.
- GAM's display response body (`ldjh`) beyond ad unit and size: undocumented.
- IMA and JW Player events for video (backlog, Phase 3).
- Ad servers other than GAM: none seen in Medal's traffic. A new one needs its own parser; unknown hosts are still recorded and flagged.

