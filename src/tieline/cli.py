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
    return p


def _store(cfg) -> Store:
    return Store(cfg.paths.data_dir / "tieline.sqlite3", cfg.paths.data_dir / "screenshots")


def _serve(cfg) -> int:
    from .server import make_server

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
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
