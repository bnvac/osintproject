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
