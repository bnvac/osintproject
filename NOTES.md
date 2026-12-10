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
