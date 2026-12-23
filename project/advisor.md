# Advisor: ask WinAd questions in plain language

Status: A0 built (20 Dec) and A1 built (22 Dec) on `function/advisor`; A2-A6 not started. Plan agreed with Matt on 19 Dec.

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
- `local` (default): an OpenAI-compatible server on localhost, such as Ollama or LM Studio. It never falls back to the cloud. WinAd recommends a tool-calling model (the Qwen2.5 7B to 14B instruct models) and tests Ollama on the ARM64 VM and the x64 box.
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
