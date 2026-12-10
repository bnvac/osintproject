# CLAUDE.md

Tieline: personal relationship graph. Python stdlib server + MV3 browser extension + Obsidian export.

## Layout
- `src/tieline/config.py`   layered config (defaults < TOML < env < CLI), strict schema, token resolution
- `src/tieline/extract.py`  heuristic entity suggestions, identifier extraction, redaction, sensitive flags (pure)
- `src/tieline/scoring.py`  tie strength with decay, strongest-path (pure)
- `src/tieline/store.py`    SQLite: captures, entities, aliases, mentions, relations
- `src/tieline/vault.py`    Obsidian export under `<vault>/Tieline/`, only touches `tieline: managed` notes
- `src/tieline/server.py`   http.server API + serves `web/index.html` graph UI
- `src/tieline/cli.py`      entry point
- `extension/`              MV3 (Chrome + Firefox 121+), no build step
- `nix/module.nix`          `services.tieline`; `flake.nix` package, extension, devShell, checks

## Rules
- No runtime Python dependencies. Keep it stdlib.
- TDD: tests in `tests/` first. Run `pytest` and `nix flake check` before committing.
- Captured text is untrusted. UI and extension render via textContent/DOM nodes only, never innerHTML.
- Guardrails are product requirements: manual capture only, provenance on every fact, hard-identifier
  redaction, sensitive-category flag/block, loopback + token by default. Do not add crawling or
  automated third-party enrichment without an explicit design discussion.
- Logs must not contain entity names, IDs or query strings.
