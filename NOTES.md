# NOTES

<!-- MEMORY_UPDATE_START -->
### Update: 2026-12-10
* **Decisions/Changes**: Initial build of Tieline. Scope chosen as user-driven capture (extension) of pages the
  user visits, not automated OSINT discovery: avoids profiling strangers, ToS/GDPR exposure and bad joins.
  Stack: Python stdlib (http.server + sqlite3 + tomllib), zero runtime deps; MV3 extension shared by Chrome and
  Firefox; Obsidian vault export doubles as the map; built-in canvas force-graph UI. Tie strength = explicit (3)
  + co-mention (1) with 180-day half-life; warm-intro path = Dijkstra on 1/strength. Entities keyed on
  (kind, normalized name) with aliases via merge. Non-loopback bind requires `allow_remote = true`.
* **Known Bugs/Gaps**: Name suggestion is regex-heuristic (no NER/LLM); place names may be suggested as
  people. No entity attribute fields yet (title, email per person); identifiers live on captures.
  Store uses one SQLite connection behind a global lock (fine for single-user). Extension has no icons.
  Firefox path verified only by manifest review, not a live Firefox run. NixOS module verified by eval and
  config render, not on a real host. `flake.lock` not committed (sandbox could not reach the GitHub API);
  run `nix flake lock` on a real machine.
<!-- MEMORY_UPDATE_END -->

<!-- MEMORY_UPDATE_START -->
### Update: 2026-12-11
* **Decisions/Changes**: Photos: new `images` table (role photo|screenshot, content-addressed files in
  `<data_dir>/media/`), `entities.photo_image_id`, schema versioned via `PRAGMA user_version` (v1 migrates the
  old `captures.screenshot` column). Server sniffs type from bytes and strips EXIF/GPS/XMP/comments for PNG,
  JPEG, WebP, GIF; SVG refused. Clients re-encode through canvas (bakes rotation, 2048 px cap). Image IDs use
  AUTOINCREMENT because a reused ID served a stale browser-cached image after sample data was cleared.
  Extension: "Capture image" menu (fetch, crop-from-tab fallback), photo tray with profile assignment.
  UI: onboarding overlay instead of prompt(), sample-data loader, avatars on nodes, photo upload/promote,
  auto-fit view. Cross-platform: per-OS default dirs (APPDATA/Library/XDG), utf-8 everywhere, Windows
  reserved names in vault filenames. Added `site/index.html` landing page and a CI matrix.
* **Known Bugs/Gaps**: macOS and Windows verified only through CI, never on real hardware here. Firefox still
  not run live. HEIC depends on browser decode. GIF animation lost on re-encode. A JPEG posted straight to
  the API (not through a client) loses its EXIF orientation when stripped. No flake.lock committed.
  Landing page links assume the GitHub repo is public.
<!-- MEMORY_UPDATE_END -->

<!-- MEMORY_UPDATE_START -->
### Update: 2026-12-11 (positioning)
* **Decisions/Changes**: Landing page repositioned as "social intelligence for one" / "run your own intelligence
  desk": analyst vocabulary (collect, corroborate, assess, rules of engagement) without surveillance claims.
  Minimal monochrome design with one red accent, system fonts only, light and dark. Demo is playable: drag nodes,
  pick a target, log a contact and see the route change. Footer states no government affiliation.
* **Known Bugs/Gaps**: Data-ingest roadmap under discussion (own-data importers first: LinkedIn Connections.csv,
  vCard, ICS, mail metadata; then schema.org JSON-LD at capture; then user-triggered SEC EDGAR lookups).
  None built yet. Touch devices can tap nodes but not drag them.
<!-- MEMORY_UPDATE_END -->

<!-- MEMORY_UPDATE_START -->
### Update: 2026-12-11 (agents, watchlists, voice, imports)
* **Decisions/Changes**: Repositioned as social intelligence for a user and their agents. Schema v2: `settings`
  (self, voice), `watches`, `updates`, `entities.tone`, `captures.import_key` (unique; dedupes imports). New
  `service.py` holds every operation so HTTP and MCP share one code path and one set of guardrails. MCP
  (2024-11-05 to 2025-11-25) at `/mcp` with the API token, Origin check and sessions; `tieline mcp` is a
  stdio bridge. `agents.mode = "read"` hides write tools; agent writes are captures tagged `agent`/<name>;
  sensitive sources hidden from agents by default. Bots were scoped down on purpose to bounded watchlists
  (rss/page/edgar the user adds, off by default, SSRF guard on every hop, robots.txt, 1 s per host, size cap,
  min interval); findings need accept to enter the graph. Outreach: tone = per-person pin > close tie (casual)
  > formal relation > direct tie (warm) > cold (formal); each tone has its own default ask that a goal
  replaces, so drafts carry one ask. Style inferred from pasted samples. Drafts are never sent. Imports:
  LinkedIn CSV, vCard, ICS (past only, attendee cap), mbox headers (CLI only). Extension "Scan page" reads
  schema.org JSON-LD + microdata; results unticked, employer becomes a proposed works_at kept separate
  from user relations. Fixed: server_close crashed when bind failed (masked "address in use"); search box
  re-rendered the panel on blur and wiped typed input.
* **Known Bugs/Gaps**: Not run against a real Hermes or Claude client (stdio bridge and HTTP transport
  verified with our own JSON-RPC tests). Watch fetches verified only with stubbed fetchers and SSRF unit
  tests; no live RSS/EDGAR request made here. Google News RSS suggestions depend on an undocumented feed.
  Voices saved before default asks existed keep their old template text. Firefox scan path not run live.
  Name matching for watches is exact full-name (misses nicknames, catches namesakes; review step covers it).
  mbox import is CLI-only (browser upload of multi-GB files is impractical).
  Windows CI was red since the photos commit (test TOML paths with backslashes, read_text without utf-8);
  fixed. ICS times now use the file's own VTIMEZONE first (Windows has no tz database; Outlook TZIDs are
  unknown everywhere), then zoneinfo, then local time counted as `tz_assumed_local`. Floating times are
  local per RFC 5545 (were UTC).
<!-- MEMORY_UPDATE_END -->

<!-- MEMORY_UPDATE_START -->
### Update: 2026-12-12
* **Decisions/Changes**: v0.3.0. Research mode: the extension browses search results and pages in background tabs of the user's browser (user-started, capped, stoppable); the server (`research.py` + `service.py`) reads each page, filters findings and picks the next link. The line is code, not prompt: `research.filter_finding` keeps roles, offices, boards, memberships, education, connections, work locations and co-mentions; drops residence, family, age, personal accounts, emails/phones and special categories. People-search/broker domains are refused even for manual pages; LinkedIn and big social networks are never auto-opened (manual "add this page" allowed). Readers: built-in heuristics (`provider = "none"`) or Claude via stdlib urllib (`provider = "anthropic"`, structured outputs, `fallbacks: "default"`); key from env or `api_key_file`, `serve` exits 2 without it. Findings go to Updates (schema v3: `research` table; updates gain research_id/origin/category/proposal). MCP `tieline_propose_finding` uses the same filter. LinkedIn full-export imports: messages.csv (counts and dates only, never content) and Invitations.csv (no notes).
* **Known Bugs/Gaps**: Live Claude API call untested (fake opener only). Firefox, the real host-permission prompt and real DuckDuckGo/site layouts untested (E2E uses a local fake site with a pre-granted permission). Heuristic reader is English-only and pattern-based; expect misses. Only the Anthropic provider exists; other agents contribute through MCP.
<!-- MEMORY_UPDATE_END -->

<!-- MEMORY_UPDATE_START -->
### Update: 2026-12-11
* **Decisions/Changes**: `main` created from 5156491; work now goes dev branch -> PR -> main. Package moved to `nix/package.nix`; `nix/nixos.nix` is a non-flake entry (`import ./module.nix null`) so channels configs (MooreOS) can import the module from a pinned tarball and build with the system nixpkgs. Package src filters build/, dist/, *.egg-info, result*: a stale local `build/` made setuptools ship old modules.
* **Known Bugs/Gaps**: No flake.lock committed (this environment cannot reach the GitHub API to lock nixpkgs); flake consumers should `follows` their own nixpkgs. Default branch is still the claude branch until changed in repo Settings. Extension against a non-loopback (tailnet) server is untested.
<!-- MEMORY_UPDATE_END -->
