# CLAUDE.md

Tieline: personal relationship graph for a user and their AI agents. Python stdlib server + MCP endpoint +
MV3 browser extension + Obsidian export.

## Layout
- `src/tieline/config.py`   layered config (defaults < TOML < env < CLI), strict schema, token resolution
- `src/tieline/imaging.py`  image sniffing (PNG/JPEG/WebP/GIF), data-URL decode, metadata stripping (pure)
- `src/tieline/sample.py`   fictional sample network (tag `sample`), identicon avatars
- `src/tieline/extract.py`  heuristic entity suggestions, identifier extraction, redaction, sensitive flags (pure)
- `src/tieline/scoring.py`  tie strength with decay, strongest-path (pure)
- `src/tieline/store.py`    SQLite: captures, entities, aliases, mentions, relations, settings, watches, updates
- `src/tieline/imports.py`  LinkedIn CSV, vCard, ICS, mbox-header parsers -> records (pure except mbox read)
- `src/tieline/outreach.py` voice profile, tone choice, templates, humanize (pure)
- `src/tieline/research.py` research line filter, domain rules, link scoring, heuristic reader, Claude client (urllib)
- `src/tieline/watch.py`    bounded watchlists: SSRF-guarded fetch, feed/page/EDGAR parsing, scheduler thread
- `src/tieline/service.py`  operations shared by HTTP and MCP (capture prep, graph, dossier, imports, outreach)
- `src/tieline/mcp.py`      MCP JSON-RPC tools over service.py; served at `/mcp`, stdio bridge in cli.py
- `src/tieline/vault.py`    Obsidian export under `<vault>/Tieline/`, only touches `tieline: managed` notes
- `src/tieline/server.py`   http.server API + `/mcp` + serves `web/index.html` (graph, setup, updates, watches, agents)
- `src/tieline/cli.py`      entry point
- `extension/`              MV3 (Chrome + Firefox 128+), no build step; `scan.js` is injected only on "Scan page" and research;
                            `research.html/js` runs research in background tabs
- `scripts/e2e-extension.js` Playwright E2E against a running server with an empty data dir
- `site/`                  static landing page with demo graph, no build step
- `.github/workflows/ci.yml` pytest on Linux/macOS/Windows x py3.11-3.13 + nix flake check
- `nix/module.nix`          `services.tieline`; `flake.nix` package, extension, devShell, checks

## Rules
- No runtime Python dependencies. Keep it stdlib.
- TDD: tests in `tests/` first. Run `pytest` and `nix flake check` before committing.
- Captured text is untrusted. UI and extension render via textContent/DOM nodes only, never innerHTML.
- Guardrails are product requirements: manual capture only, provenance on every fact, hard-identifier
  redaction, sensitive-category flag/block, loopback + token by default. Do not add crawling or
  automated third-party enrichment without an explicit design discussion.
- Logs must not contain entity names, IDs or query strings.
- HTTP routes and MCP tools both call `service.py`; put new behaviour there, not in a transport.
- Agents never get a tool that sends messages or contacts anyone. Drafts only.
- Research is user-started, bounded, runs in the user's browser and keeps professional and public-role facts
  only. `research.filter_finding` is the line; every path (reader, manual page, MCP agent) goes through it.
  Never add home address, family, age, personal accounts, or people-search/broker sources.
- Watchlists stay bounded: user-added sources only, off by default, results go to Updates for review.
- Images: type comes from the bytes, never the declared MIME. Strip metadata server-side even though
  clients also re-encode. Image IDs must never be reused (AUTOINCREMENT): URLs are browser-cached.
- Platform paths go through `config._platform_dir`; read and write text as utf-8 explicitly.
