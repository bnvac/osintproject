# Tieline

Social intelligence for you and your agents. A personal relationship-intelligence graph. Clip snippets, whole pages, links,
photos and screenshots from any site with a browser extension, tag who and what they are about,
and Tieline builds a scored map of your professional network: who knows whom, who works
where, how strong each tie is, and the warmest introduction path between any two people.
Every fact links back to the page it came from. The graph exports to an Obsidian vault,
so Obsidian's graph view becomes your map.

Your AI agents (Hermes, Claude, Cursor, anything that speaks MCP) can use the same map: look people
up, find a warm path, and draft outreach in your voice, from formal to lowercase texting. Watchlists
keep an eye on sources you choose and bring back updates for you to accept.

Research mode reads the web the way you would: give it a name, and your own browser searches,
opens results in background tabs and brings back professional facts (roles, offices, boards, who
they work with, the town their employer is in) for you to accept.

Everything runs locally. No server-side crawling, no people-search, no data brokers, no cloud
unless you choose Claude as the page reader. Nothing is ever sent on your behalf: drafts come back to you.

```
 browser extension ──(you click)──▶ tieline serve (127.0.0.1) ──▶ SQLite + photos   
   context menu / popup              /api: captures, extract,        │
   suggests names, you confirm        graph, path, forget, export    ├─▶ built-in graph UI  (http://127.0.0.1:8765)
                                                                     └─▶ Obsidian vault     (<vault>/Tieline/…)
```

**Beta.** The data format may still change; upgrades migrate the database automatically.

## Quick start

Needs Python 3.11+ and Chrome, Edge, Brave or Firefox 128+. Runs on macOS, Windows and Linux.

```bash
pipx install git+https://github.com/bnvac/osintproject   # macOS, Windows, Linux
tieline serve
```

On Nix: `nix run github:bnvac/osintproject -- serve`. From a checkout with no install:
`PYTHONPATH=src python3 -m tieline.cli serve` (on Windows, `set PYTHONPATH=src` first).

To look around before capturing anything, open the map and click **Try it with sample data**.
It loads a small fictional network tagged `sample`; **Clear sample data** removes it again.

1. Start the server: `tieline serve`. It generates an API token on first run.
2. Print the token: `tieline token`.
3. Load the extension:
   - Chrome/Chromium: `chrome://extensions` → Developer mode → *Load unpacked* → `extension/`
     (or `nix build .#extension` and use `result/share/tieline/extension`).
   - Firefox (128+): `about:debugging` → *This Firefox* → *Load Temporary Add-on* → `extension/manifest.json`.
4. Open the extension's options, paste the token, click **Test connection**.
5. Capture: select text and right-click **Capture selection to Tieline**, or use the toolbar
   button (`Alt+Shift+T`). Tick the suggested names that the snippet is actually about,
   add connections (`works_at`, `knows`, `invested_in`…), add a note and tags, then save.
6. Browse: open <http://127.0.0.1:8765>, or set `paths.vault_dir` and run `tieline export`.

The first time you open the map, setup asks three things, each skippable (**You & voice** reopens it):
who you are (you become the centre of the map), how you write (paste a few real messages), and which
contacts to import.

## Capture modes

| Menu item | What is sent |
|---|---|
| Capture selection | highlighted text, page URL and title |
| Capture page | page text (first 20,000 chars) and meta description |
| Capture link | link text and target URL |
| Capture image | the image (downloaded, or cropped from the tab if the site blocks it), its alt text and caption |
| Capture page + screenshot | page or selection text plus a PNG of the visible tab |
| Scan page for people | the people and organisations the page publishes as schema.org data (JSON-LD, microdata), plus page text |
| Toolbar popup | current selection, with optional full-page text, **Scan page** and screenshot |

**Scan page** reads what the site already declares about people (name, job title, employer, profile
links), for example team pages and articles with author markup. Results arrive unticked and labelled
*from page data*; employers become suggested `works_at` connections. Nothing is saved until you tick
names and press Save, and the scan never follows links.

## You, your voice and outreach

Tell Tieline who you are (setup, or `tieline me "Your Name" --email you@work.com`). Then paste two or
three messages you've really sent: it reads your style (lowercase, contractions, sign-offs, final
periods, exclamation marks) and applies it to your everyday tone. Three tones ship, each a template
you can edit:

| Tone | Used for (automatic) |
|---|---|
| `formal` | no direct tie yet, or a formal relation (`invested_in`, `board_member_of`, `advises`) |
| `warm` | people you have a tie with |
| `casual` | close ties (strength >= `outreach.close_strength`): "hey maya! saw the series a news…" |

In a person's panel, **Reach out** drafts a message from facts on your map only (shared contact,
the latest source about them, their employer) and says why it chose the tone. Pin a tone per person
if the automatic choice is wrong. Drafts are copied, never sent.

## Imports

Bring in data you already own. Every record goes through the same redaction and sensitive-topic rules
as a capture, links to you, and keeps its source; re-importing updates instead of duplicating.

| Source | How | Becomes |
|---|---|---|
| LinkedIn `Connections.csv` | setup, or `tieline import linkedin FILE` | `knows` + `works_at`, dated by when you connected |
| Contacts `.vcf` | setup, or `tieline import vcard FILE` | people with their org |
| Calendar `.ics` | setup, or `tieline import ics FILE` | `met` ties for past meetings (future, cancelled and large events skipped) |
| Mail `.mbox` | `tieline import mail FILE` | `emails` ties from headers only; never bodies |
| LinkedIn `messages.csv` | setup, or `tieline import linkedin_messages FILE` | `messages` ties with sent/received counts and last date; only people you wrote to; message text is never read |
| LinkedIn `Invitations.csv` | setup, or `tieline import linkedin_invitations FILE` | `linkedin_invite` ties with direction; invitation notes are never read |

LinkedIn files come from Settings > Data privacy > Get a copy of your data. Ask for the full archive:
it includes `messages.csv` and `Invitations.csv`, which the quick export leaves out. For profiles,
open them yourself and use **Scan page** or **Research: add this page**; research runs never open
LinkedIn on their own.

## Research mode

Start a run from the extension (**Research…** in the popup) with a person or organization and optional
context ("works for the Town of Millis") or seed URLs. Then:

1. The extension asks once for permission to read sites, then opens search results in **background tabs
   of your browser**, reads only what is visible, closes each tab and sends the text to `tieline serve`.
2. The server reads the page (built-in heuristics, or Claude with `research.provider = "anthropic"`),
   keeps the findings that pass the line below, scores the links and tells the extension what to open next.
3. Every finding lands in **Updates** with its source URL, category and proposed entities and relations.
   Nothing enters the graph until you accept it.

Runs are bounded (`research.max_pages`, `max_searches`, `max_pages_per_host`, a delay between pages) and
you can stop one at any time. Right-click any page you are already on and pick **Research: add this page**
to run the same reader on it, including LinkedIn pages you opened yourself.

**The line, enforced in code on every finding whatever the reader returns:** roles, public offices,
boards, memberships, education, professional connections, the town where someone *works* and co-mentions
are kept. Home addresses, where someone lives, family members, age, personal social accounts, emails,
phone numbers and special categories (health, religion, politics, sexuality, criminal) are dropped.
People-search and data-broker sites are refused even when you open them yourself; LinkedIn and the big
social networks are never opened automatically. Agents can propose findings through MCP
(`tieline_propose_finding`) and they pass through the same filter.

Claude as the reader: set `research.provider = "anthropic"` and give the key through the `ANTHROPIC_API_KEY`
environment variable or `research.api_key_file` (sops-nix/agenix); it is never read from the config file,
and `serve` refuses to start without it. Calls go through Python's stdlib (`urllib`), keeping Tieline
dependency-free, with structured outputs and server-side refusal fallbacks. Page text is sent to the
Anthropic API only in this mode.
## Agents (MCP)

Tieline is an MCP server, so agents that act for you get the same context you have:
`tieline_search`, `tieline_dossier`, `tieline_intro_path`, `tieline_draft_outreach`, `tieline_voice`,
`tieline_updates`, `tieline_research_runs`, and in write mode `tieline_log_interaction`, `tieline_review_update`,
`tieline_add_watch`, `tieline_propose_finding` (a sourced finding that goes to Updates through the research filter).
The **Agents** tab in the UI shows the live list and copyable configs.

Stdio (Claude Desktop, Claude Code, Cursor and most clients) runs a small bridge to `tieline serve`:

```json
{ "mcpServers": { "tieline": { "command": "tieline", "args": ["mcp"] } } }
```

Hermes Agent (`~/.hermes/config.yaml`):

```yaml
mcp_servers:
  tieline:
    command: tieline
    args: ["mcp"]
```

Hermes passes stdio servers a filtered environment, so the bridge finds its token through the
default data dir or `server.token_file`, not `TIELINE_TOKEN`. Clients that speak Streamable HTTP can
use `http://127.0.0.1:8765/mcp` with `Authorization: Bearer <token>`.

Agents see what you see, minus sensitive sources (`agents.include_sensitive`), through the same
redaction rules. Anything an agent writes is tagged with its name and appears as a deletable source.
`agents.mode = "read"` removes the write tools. Drafts carry an instruction not to send without
your approval; Tieline itself has no way to send.

## Watchlists

Off by default (`watch.enabled = false`). When on, Tieline checks sources **you add**: an RSS/Atom
feed, a single page, or a company's SEC EDGAR filings by CIK. A person's panel can suggest a news
feed for them. Each check looks for people already on your map (full names for people), and each hit
lands in the **Updates** tab with its link. Accept turns it into a sourced capture; dismiss drops it.

Watches never search for people, follow links or log in. Fetches refuse private, loopback and
link-local addresses (checked again on every redirect), obey robots.txt for pages, cap response size,
wait 1 s between requests to one host and run at most every `watch.min_interval_hours`. SEC requires
a contact `watch.user_agent`.

## Photos

- Add photos in the capture window with **Add photos**, paste or drag and drop, or right-click
  any image and choose **Capture image to Tieline**. Mark a photo as a person's **profile** photo
  and it becomes their avatar on the map and in Obsidian.
- In the map's detail panel you can upload or drop a photo onto a person, or promote any
  captured image with **Use as photo**.
- Accepted: PNG, JPEG, WebP, GIF (SVG is refused). The browser bakes in rotation and downsizes
  to 2048 px, and the server strips EXIF, GPS, XMP, IPTC and comments before storing. Files are
  content-addressed under `<data_dir>/media/`.
- iPhone HEIC works only where the browser can decode it (Safari can, Chrome and Firefox
  mostly cannot); otherwise export as JPEG. Animated GIFs are stored as one still frame.
- Vault export copies images to `Tieline/Attachments/` and embeds them in notes. Images on
  sensitive captures stay out of the vault unless you pass `--include-sensitive`.

## How the graph is scored

- **Explicit** relations you declare weigh `explicit_weight` (default 3).
- **Co-mentions** (two entities confirmed on the same capture) weigh `co_mention_weight` (default 1).
- Evidence decays with a half-life (`half_life_days`, default 180), so stale ties fade.
- **Warm-intro path**: the strongest-tie route between two entities (Dijkstra, cost = 1/strength).

## CLI

| Command | Purpose |
|---|---|
| `tieline serve` | run the API and graph UI |
| `tieline token` | print the API token |
| `tieline check-config` | validate and print the effective config |
| `tieline export [--include-sensitive]` | write or refresh the Obsidian vault |
| `tieline forget NAME` | delete an entity, its links, and captures only about them |
| `tieline merge KEEP DROP` | merge duplicates; DROP's name becomes an alias |
| `tieline purge [--days N]` | apply retention now |
| `tieline me [NAME] [--email E ...]` | show or set who you are |
| `tieline import {linkedin,linkedin_messages,linkedin_invitations,vcard,ics,mail} FILE` | import your own exports |
| `tieline watch list` / `tieline watch run` | list watches, or check the due ones now |
| `tieline mcp [--url URL]` | MCP stdio server for agents (needs `tieline serve` running) |

## Configuration

Default locations:

| | Config | Data |
|---|---|---|
| Linux | `$XDG_CONFIG_HOME/tieline/config.toml` | `$XDG_DATA_HOME/tieline` |
| macOS | `~/Library/Application Support/tieline/config.toml` | `~/Library/Application Support/tieline` |
| Windows | `%APPDATA%\tieline\config.toml` | `%LOCALAPPDATA%\tieline` |

Explicit `XDG_*` variables win on every OS. See [`config.example.toml`](config.example.toml). Precedence: defaults < config file <
`TIELINE_*` env vars < CLI flags. Unknown keys fail at startup. The token is never read
from the config file: use `server.token_file` (sops-nix/agenix), `TIELINE_TOKEN`, or the
generated `<data_dir>/token`.

## NixOS

Channels-based config (no flakes): import the module from a pinned tarball. It builds with your
system's nixpkgs.

```nix
{
  imports = [
    "${fetchTarball "https://github.com/bnvac/osintproject/archive/<commit>.tar.gz"}/nix/nixos.nix"
  ];
  services.tieline.enable = true;   # settings as below
}
```

Flake config:

```nix
{
  inputs.tieline.url = "github:bnvac/osintproject/main";
  inputs.tieline.inputs.nixpkgs.follows = "nixpkgs";
  # ...
  imports = [ tieline.nixosModules.default ];
  services.tieline = {
    enable = true;
    user = "ben";                                  # so it can write into your vault
    tokenFile = config.sops.secrets.tieline-token.path;
    settings = {
      paths.vault_dir = "/home/ben/Obsidian/Main";
      privacy = { sensitive_policy = "block"; retention_days = 730; };
      agents.mode = "read";
      watch = { enabled = true; user_agent = "tieline (you@example.com)"; };
      research = { provider = "anthropic"; api_key_file = "/run/secrets/anthropic-api-key"; };
    };
  };
}
```

The unit is hardened (`ProtectSystem=strict`, no capabilities, syscall filter). The token
arrives through `LoadCredential`, and no firewall port is opened. Binding a non-loopback
address (for example a tailnet IP) also requires `settings.server.allow_remote = true`.
With `settings.watch.enabled` or a research provider other than `"none"`, the unit also waits for
`network-online.target` and points `SSL_CERT_FILE` at the system CA bundle. Point `api_key_file` at a
sops-nix/agenix secret readable by the service user, or pass `ANTHROPIC_API_KEY` through an `EnvironmentFile`.

## Guardrails (built in, not optional)

- **You decide what is collected.** Captures need a click. Watchlists are off by default, check only
  sources you added, and never add anything to the graph until you accept it. Research runs start only when
  you start them, run in your own browser, are capped, and send every finding to Updates. No server-side
  crawler, no people-search, no data brokers.
- **Professional facts only in research.** Homes, family, age, personal accounts and special categories
  are dropped in code, not by prompt.
- **You confirm entities.** Name suggestions start unticked, which keeps false joins out of the graph.
- **Provenance.** Every mention and relation stores the source URL and time.
- **Hard identifiers redacted.** SSNs and Luhn-valid card numbers are stripped before storage.
- **Sensitive categories** (health, religion, politics, sexuality, criminal, home address) are
  flagged in the popup, marked on the capture, and kept out of vault exports. Setting
  `sensitive_policy = "block"` refuses them outright.
- **Forget / retention.** `forget` removes a person completely, and `retention_days` ages data out.
- **Local by default.** The server binds to loopback, needs a bearer token, and allows CORS
  only from extension origins. `/mcp` uses the same token and rejects browser origins.
- **Agents are bounded.** Same redaction, sensitive sources hidden, writes tagged and deletable,
  a read-only mode, and no tool that sends anything.

Use it on people you actually deal with professionally. If you hold data on people in the
EU/UK for business purposes, GDPR applies (lawful basis, transparency, deletion requests);
`forget` and `retention_days` are there to help with that.

## Development

```bash
nix develop                         # python + pytest + node + ruff
pytest                              # unit + HTTP tests
nix flake check                     # builds the package and runs the tests in the sandbox
TIELINE_TOKEN=$(tieline token) node scripts/e2e-extension.js   # browser E2E (Playwright, a running server, empty data dir)
```

CI (`.github/workflows/ci.yml`) runs the tests on Linux, macOS and Windows with Python
3.11 to 3.13, plus `nix flake check`.

## Landing page

`site/index.html` is a single static page (no build, no external requests) with a live demo
graph. Host it anywhere, for example GitHub Pages pointed at `site/`.

## Not supported yet

Safari (it needs an Xcode-wrapped extension), Chrome Web Store / AMO listings (load unpacked
for now), and mobile browsers.
