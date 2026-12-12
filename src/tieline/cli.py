"""Command line entry point: `tieline <command>`."""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import signal
import sys
import threading
from pathlib import Path

from .config import ConfigError, load_config, resolve_token
from .store import Store


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tieline", description="Personal relationship intelligence graph.")
    p.add_argument("--config", type=Path, help="config file (default: $TIELINE_CONFIG or XDG config dir)")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument("--data-dir")
    p.add_argument("--vault-dir")
    p.add_argument("--log-level", default="INFO")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the local API and graph UI")
    sub.add_parser("token", help="print the API token (generates one on first use)")
    sub.add_parser("check-config", help="validate config and print the effective settings")
    e = sub.add_parser("export", help="write the Obsidian vault")
    e.add_argument("--include-sensitive", action="store_true")
    pu = sub.add_parser("purge", help="delete captures older than N days")
    pu.add_argument("--days", type=int, help="default: privacy.retention_days")
    f = sub.add_parser("forget", help="remove a person/org and everything only about them")
    f.add_argument("name")
    m = sub.add_parser("merge", help="merge DROP into KEEP (same real-world entity)")
    m.add_argument("keep")
    m.add_argument("drop")
    me = sub.add_parser("me", help="tell Tieline who you are (the centre of your map)")
    me.add_argument("name", nargs="?", help="your full name; omit to print the current one")
    me.add_argument("--email", action="append", default=None, help="an address you send mail from (repeatable)")
    im = sub.add_parser("import", help="import data you own: LinkedIn export files, vcard, ics or mail")
    im.add_argument("kind", choices=["linkedin", "linkedin_messages", "linkedin_invitations", "vcard", "ics", "mail"])
    im.add_argument("file", type=Path, help="Connections.csv, messages.csv, Invitations.csv, contacts.vcf, "
                                            "calendar.ics or an mbox file")
    w = sub.add_parser("watch", help="list watchlists, or check the due ones now")
    w.add_argument("action", choices=["list", "run"])
    mc = sub.add_parser("mcp", help="MCP server over stdio for agents (bridges to a running `tieline serve`)")
    mc.add_argument("--url", help="MCP endpoint (default: http://<server.host>:<server.port>/mcp)")
    return p


def _store(cfg) -> Store:
    return Store(cfg.paths.data_dir / "tieline.sqlite3", cfg.paths.data_dir / "media")


def _check_research(cfg) -> None:
    """With a model provider configured, a missing key is a startup error, not a surprise mid-run."""
    import os

    from .research import ResearchError, make_extractor

    if cfg.research.enabled and cfg.research.provider != "none":
        try:
            make_extractor(cfg.research, os.environ)
        except ResearchError as e:
            raise ConfigError(str(e)) from None


def _serve(cfg) -> int:
    from .server import make_server

    _check_research(cfg)
    token = resolve_token(cfg)
    srv = make_server(cfg, token)
    log = logging.getLogger("tieline")
    host, port = srv.server_address[:2]
    log.info("listening on http://%s:%d (data: %s)", host, port, cfg.paths.data_dir)
    if cfg.server.token_file is None:
        log.info("API token stored in %s; run `tieline token` to print it", cfg.paths.data_dir / "token")

    def stop(signum, _frame):
        log.info("received %s, shutting down", signal.Signals(signum).name)
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
    return 0


def _mcp_bridge(cfg, url: str | None) -> int:
    """Newline-delimited JSON-RPC on stdin/stdout, forwarded to the server's /mcp endpoint."""
    import urllib.error
    import urllib.request
    from urllib.parse import urlsplit

    token = resolve_token(cfg)
    host = cfg.server.host if cfg.server.host not in ("0.0.0.0", "::") else "127.0.0.1"
    url = url or f"http://{host}:{cfg.server.port}/mcp"
    loopback = urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1")
    opener = urllib.request.build_opener(*([urllib.request.ProxyHandler({})] if loopback else []))
    log = logging.getLogger("tieline.mcp")
    session = None

    def reply(obj) -> None:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        mid = msg.get("id") if isinstance(msg, dict) else None
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if session:
            headers["Mcp-Session-Id"] = session
        req = urllib.request.Request(url, data=line.encode(), method="POST", headers=headers)
        try:
            with opener.open(req, timeout=120) as r:
                body = r.read()
                session = r.headers.get("Mcp-Session-Id") or session
        except urllib.error.HTTPError as e:
            body = b""
            if mid is not None:
                reply({"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message":
                       "Tieline rejected the token (check `tieline token`)" if e.code == 401 else f"Tieline HTTP {e.code}"}})
            if e.code == 404:
                session = None
            continue
        except (urllib.error.URLError, OSError):
            log.error("cannot reach %s", url)
            if mid is not None:
                reply({"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message":
                       f"Tieline is not running at {url}. Start it with `tieline serve`."}})
            continue
        if body.strip():
            sys.stdout.write(body.decode("utf-8") + "\n")
            sys.stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    try:
        cfg = load_config(
            path=args.config,
            cli={"host": args.host, "port": args.port, "data_dir": args.data_dir, "vault_dir": args.vault_dir},
            required=args.config is not None and args.cmd == "serve",
        )
        if args.cmd == "serve":
            return _serve(cfg)
        if args.cmd == "token":
            print(resolve_token(cfg))
            return 0
        if args.cmd == "check-config":
            print(json.dumps(dataclasses.asdict(cfg), default=str, indent=2))
            return 0
        if args.cmd == "mcp":
            return _mcp_bridge(cfg, args.url)
    except ConfigError as e:
        print(f"tieline: {e}", file=sys.stderr)
        return 2

    store = _store(cfg)
    try:
        if args.cmd == "export":
            if cfg.paths.vault_dir is None:
                print("tieline: set paths.vault_dir or pass --vault-dir", file=sys.stderr)
                return 2
            from .vault import export_vault

            res = export_vault(store, cfg.paths.vault_dir,
                               include_sensitive=args.include_sensitive or cfg.privacy.export_sensitive)
            print(f"wrote {res['written']} notes, removed {res['removed']} stale notes in {cfg.paths.vault_dir}")
        elif args.cmd == "purge":
            days = args.days if args.days is not None else cfg.privacy.retention_days
            if not days:
                print("tieline: no retention set; pass --days", file=sys.stderr)
                return 2
            print(f"purged {store.purge(days)} captures")
        elif args.cmd == "forget":
            eid = store.find_entity(args.name)
            if eid is None:
                print(f"tieline: no entity named {args.name!r}", file=sys.stderr)
                return 1
            res = store.forget_entity(eid)
            print(f"forgot {args.name!r}; removed {res['captures_removed']} captures that were only about them")
        elif args.cmd == "merge":
            keep, drop = store.find_entity(args.keep), store.find_entity(args.drop)
            if keep is None or drop is None:
                print("tieline: both names must exist", file=sys.stderr)
                return 1
            store.merge_entities(keep, drop)
            print(f"merged {args.drop!r} into {args.keep!r}")
        elif args.cmd == "me":
            if args.name:
                store.set_self(args.name, args.email)
            me = store.get_self()
            if me is None:
                print("tieline: not set yet; run `tieline me \"Your Name\" --email you@example.com`", file=sys.stderr)
                return 1
            print(f"{me['name']}" + (f" <{', '.join(me['emails'])}>" if me["emails"] else ""))
        elif args.cmd == "import":
            from .service import ApiError, run_import

            try:
                if args.kind == "mail":
                    res = run_import(store, cfg, "mail", path=args.file)
                else:
                    res = run_import(store, cfg, args.kind, text=args.file.read_text(encoding="utf-8", errors="replace"))
            except ApiError as e:
                print(f"tieline: {e}", file=sys.stderr)
                return 1
            except OSError as e:
                print(f"tieline: cannot read {args.file}: {e.strerror}", file=sys.stderr)
                return 1
            print(f"{res['records']} records: {res['added']} added, {res['updated']} updated, "
                  f"{res['skipped']} already there, {res['blocked']} blocked as sensitive, {res['expired']} past retention")
            if res["details"].get("self_emails"):
                print(f"treated as you: {', '.join(res['details']['self_emails'])}")
        elif args.cmd == "watch":
            from datetime import datetime, timezone

            from .watch import fetch, run_due

            if args.action == "list":
                for w in store.list_watches():
                    state = "on " if w["enabled"] else "off"
                    print(f"{w['id']:>4} {state} {w['kind']:<5} every {w['interval_hours']}h  {w['label'] or w['target']}"
                          + (f"  [last error: {w['last_error']}]" if w["last_error"] else ""))
            else:
                res = run_due(store, cfg.watch, lambda url, kind: fetch(url, kind, cfg.watch), datetime.now(timezone.utc))
                print(f"checked {res['checked']}, {res['new_updates']} new updates, {res['errors']} errors")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
