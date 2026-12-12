"""Layered configuration: code defaults < TOML file < environment < CLI flags.

Secrets are never read from the config file itself; the file may only point
at a token file. Validation collects every problem and fails once, loudly.
"""

from __future__ import annotations

import ipaddress
import os
import secrets
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

POLICIES = ("flag", "block")
AGENT_MODES = ("read", "write")
RESEARCH_PROVIDERS = ("none", "anthropic")
EFFORTS = ("low", "medium", "high", "xhigh", "max")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    allow_remote: bool = False
    token_file: Path | None = None
    allowed_origin_schemes: tuple[str, ...] = ("chrome-extension", "moz-extension")
    max_body_bytes: int = 15_000_000


@dataclass(frozen=True)
class PathsConfig:
    data_dir: Path = Path()
    cache_dir: Path = Path()
    vault_dir: Path | None = None


@dataclass(frozen=True)
class PrivacyConfig:
    sensitive_policy: str = "flag"
    retention_days: int = 0
    export_sensitive: bool = False


@dataclass(frozen=True)
class ScoringConfig:
    half_life_days: float = 180.0
    explicit_weight: float = 3.0
    co_mention_weight: float = 1.0


@dataclass(frozen=True)
class AgentsConfig:
    mode: str = "write"               # "read" hides every tool that changes data
    include_sensitive: bool = False   # sensitive captures stay out of agent answers


@dataclass(frozen=True)
class WatchConfig:
    enabled: bool = False             # watchlists only run when you turn them on
    tick_minutes: int = 15            # how often the scheduler looks for due watches
    min_interval_hours: int = 6       # floor for any watch's own interval
    default_interval_hours: int = 24
    user_agent: str = ""              # SEC EDGAR requires a contact, e.g. "Tieline you@example.com"
    max_bytes: int = 2_000_000
    timeout_seconds: int = 15
    respect_robots: bool = True
    max_watches: int = 200


@dataclass(frozen=True)
class OutreachConfig:
    close_strength: float = 4.0       # tie strength at which drafts switch to your casual voice
    formal_relations: tuple[str, ...] = ("invested_in", "board_member_of", "board", "advises")


@dataclass(frozen=True)
class ImportsConfig:
    max_attendees: int = 25           # calendar events bigger than this are treated as noise


@dataclass(frozen=True)
class ResearchConfig:
    enabled: bool = True              # you start each run yourself; it reads pages in your browser's tabs
    provider: str = "none"            # "none": built-in heuristics; "anthropic": Claude reads each page
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    api_key_env: str = "ANTHROPIC_API_KEY"   # the key comes from this variable ...
    api_key_file: Path | None = None         # ... or this file (sops-nix / agenix), never from this config
    api_url: str = "https://api.anthropic.com/v1/messages"
    fallbacks: bool = True            # let the API retry a declined page on a fallback model
    max_pages: int = 25               # per run, search result pages included
    max_searches: int = 4
    max_pages_per_host: int = 5
    search_url: str = "https://html.duckduckgo.com/html/?q={query}"
    blocked_domains: tuple[str, ...] = ()   # filled from research.DEFAULT_BLOCKED when not set
    delay_ms: int = 1500              # pause between pages
    page_timeout_ms: int = 25_000
    max_text_chars: int = 60_000      # longer pages are cut, and the run log says so


@dataclass(frozen=True)
class Config:
    server: ServerConfig = field(default_factory=ServerConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    agents: AgentsConfig = field(default_factory=AgentsConfig)
    watch: WatchConfig = field(default_factory=WatchConfig)
    outreach: OutreachConfig = field(default_factory=OutreachConfig)
    imports: ImportsConfig = field(default_factory=ImportsConfig)
    research: ResearchConfig = field(default_factory=ResearchConfig)
    source: Path | None = None


# section -> key -> (type, validator or None)
_SCHEMA: dict[str, dict[str, tuple[type | tuple[type, ...], Any]]] = {
    "server": {
        "host": (str, lambda v: v != "" or "must not be empty"),
        "port": (int, lambda v: 0 <= v <= 65535 or "must be 0-65535"),
        "allow_remote": (bool, None),
        "token_file": (str, None),
        "allowed_origin_schemes": (list, None),
        "max_body_bytes": (int, lambda v: v > 0 or "must be positive"),
    },
    "paths": {
        "data_dir": (str, None),
        "cache_dir": (str, None),
        "vault_dir": (str, None),
    },
    "privacy": {
        "sensitive_policy": (str, lambda v: v in POLICIES or f"must be one of {', '.join(POLICIES)}"),
        "retention_days": (int, lambda v: v >= 0 or "must be >= 0 (0 keeps forever)"),
        "export_sensitive": (bool, None),
    },
    "scoring": {
        "half_life_days": ((int, float), lambda v: v >= 0 or "must be >= 0 (0 disables decay)"),
        "explicit_weight": ((int, float), lambda v: v >= 0 or "must be >= 0"),
        "co_mention_weight": ((int, float), lambda v: v >= 0 or "must be >= 0"),
    },
    "agents": {
        "mode": (str, lambda v: v in AGENT_MODES or f"must be one of {', '.join(AGENT_MODES)}"),
        "include_sensitive": (bool, None),
    },
    "watch": {
        "enabled": (bool, None),
        "tick_minutes": (int, lambda v: v >= 1 or "must be >= 1"),
        "min_interval_hours": (int, lambda v: v >= 1 or "must be >= 1"),
        "default_interval_hours": (int, lambda v: v >= 1 or "must be >= 1"),
        "user_agent": (str, None),
        "max_bytes": (int, lambda v: v > 0 or "must be positive"),
        "timeout_seconds": (int, lambda v: 1 <= v <= 120 or "must be 1-120"),
        "respect_robots": (bool, None),
        "max_watches": (int, lambda v: v >= 1 or "must be >= 1"),
    },
    "outreach": {
        "close_strength": ((int, float), lambda v: v > 0 or "must be > 0"),
        "formal_relations": (list, lambda v: all(isinstance(x, str) for x in v) or "must be a list of strings"),
    },
    "imports": {
        "max_attendees": (int, lambda v: v >= 1 or "must be >= 1"),
    },
    "research": {
        "enabled": (bool, None),
        "provider": (str, lambda v: v in RESEARCH_PROVIDERS or f"must be one of {', '.join(RESEARCH_PROVIDERS)}"),
        "model": (str, lambda v: bool(v.strip()) or "must not be empty"),
        "effort": (str, lambda v: v in EFFORTS or f"must be one of {', '.join(EFFORTS)}"),
        "api_key_env": (str, None),
        "api_key_file": (str, None),
        "api_url": (str, lambda v: v.startswith(("https://", "http://")) or "must be an http(s) URL"),
        "fallbacks": (bool, None),
        "max_pages": (int, lambda v: 1 <= v <= 200 or "must be 1-200"),
        "max_searches": (int, lambda v: 0 <= v <= 10 or "must be 0-10"),
        "max_pages_per_host": (int, lambda v: v >= 1 or "must be >= 1"),
        "search_url": (str, lambda v: v.startswith(("https://", "http://")) and "{query}" in v
                       or "must be an http(s) URL containing {query}"),
        "blocked_domains": (list, lambda v: all(isinstance(x, str) for x in v) or "must be a list of strings"),
        "delay_ms": (int, lambda v: 0 <= v <= 60_000 or "must be 0-60000"),
        "page_timeout_ms": (int, lambda v: 1000 <= v <= 120_000 or "must be 1000-120000"),
        "max_text_chars": (int, lambda v: 1000 <= v <= 500_000 or "must be 1000-500000"),
    },
}

# env var -> (section, key, parser)
_ENV = {
    "TIELINE_HOST": ("server", "host", str),
    "TIELINE_PORT": ("server", "port", int),
    "TIELINE_TOKEN_FILE": ("server", "token_file", str),
    "TIELINE_DATA_DIR": ("paths", "data_dir", str),
    "TIELINE_CACHE_DIR": ("paths", "cache_dir", str),
    "TIELINE_VAULT_DIR": ("paths", "vault_dir", str),
    "TIELINE_SENSITIVE_POLICY": ("privacy", "sensitive_policy", str),
    "TIELINE_AGENTS_MODE": ("agents", "mode", str),
    "TIELINE_WATCH_ENABLED": ("watch", "enabled", lambda v: _parse_bool(v)),
    "TIELINE_RESEARCH_PROVIDER": ("research", "provider", str),
}

# cli key -> (section, key)
_CLI = {
    "host": ("server", "host"),
    "port": ("server", "port"),
    "data_dir": ("paths", "data_dir"),
    "vault_dir": ("paths", "vault_dir"),
}


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or env.get("USERPROFILE") or "~").expanduser()


def _platform_dir(env: Mapping[str, str], kind: str, platform: str) -> Path:
    """Per-OS default for kind in {config, data, cache}. Explicit XDG_* vars always win."""
    xdg = {"config": "XDG_CONFIG_HOME", "data": "XDG_DATA_HOME", "cache": "XDG_CACHE_HOME"}[kind]
    if env.get(xdg):
        return Path(env[xdg]) / "tieline"
    if platform == "win32":
        roaming = Path(env.get("APPDATA") or _home(env) / "AppData" / "Roaming")
        local = Path(env.get("LOCALAPPDATA") or _home(env) / "AppData" / "Local")
        return {"config": roaming / "tieline", "data": local / "tieline", "cache": local / "tieline" / "cache"}[kind]
    if platform == "darwin":
        lib = _home(env) / "Library"
        return {"config": lib / "Application Support" / "tieline", "data": lib / "Application Support" / "tieline",
                "cache": lib / "Caches" / "tieline"}[kind]
    fallback = {"config": ".config", "data": ".local/share", "cache": ".cache"}[kind]
    return _home(env) / fallback / "tieline"


def default_config_path(env: Mapping[str, str], platform: str | None = None) -> Path:
    if "TIELINE_CONFIG" in env:
        return Path(env["TIELINE_CONFIG"])
    return _platform_dir(env, "config", platform or sys.platform) / "config.toml"


def _parse_bool(v: str) -> bool:
    low = v.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise ValueError(v)


def _merge(raw: dict, section: str, key: str, value: Any) -> None:
    raw.setdefault(section, {})[key] = value


def load_config(
    path: Path | None = None,
    env: Mapping[str, str] | None = None,
    cli: Mapping[str, Any] | None = None,
    required: bool = False,
    platform: str | None = None,
) -> Config:
    env = dict(os.environ) if env is None else env
    platform = platform or sys.platform
    cli = cli or {}
    path = Path(path) if path else default_config_path(env, platform)

    raw: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    if path.exists():
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except OSError as e:
            raise ConfigError(f"{path}: cannot read config: {e.strerror}") from e
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"{path}: invalid TOML: {e}") from e
    elif required:
        raise ConfigError(f"config file not found: {path}")

    for var, (section, key, parse) in _ENV.items():
        if var in env:
            try:
                _merge(raw, section, key, parse(env[var]))
            except ValueError:
                errors.append(f"{var}: cannot parse {env[var]!r}")

    for ck, value in cli.items():
        if value is None:
            continue
        if ck not in _CLI:
            errors.append(f"unknown CLI option {ck}")
            continue
        _merge(raw, *_CLI[ck], value)

    for section, values in raw.items():
        if section not in _SCHEMA:
            errors.append(f"{section}: unknown section")
            continue
        if not isinstance(values, dict):
            errors.append(f"{section}: must be a table")
            continue
        for key, value in values.items():
            name = f"{section}.{key}"
            if key not in _SCHEMA[section]:
                errors.append(f"{name}: unknown key")
                continue
            typ, check = _SCHEMA[section][key]
            if isinstance(value, bool) and typ is not bool and bool not in (typ if isinstance(typ, tuple) else (typ,)):
                errors.append(f"{name}: expected {_typename(typ)}, got bool")
                continue
            if not isinstance(value, typ):
                errors.append(f"{name}: expected {_typename(typ)}, got {type(value).__name__}")
                continue
            if check is not None:
                verdict = check(value)
                if verdict is not True:
                    errors.append(f"{name}: {verdict}")

    host = raw.get("server", {}).get("host", "127.0.0.1")
    if isinstance(host, str) and not _is_loopback(host) and raw.get("server", {}).get("allow_remote") is not True:
        errors.append(f"server.host: {host!r} is not loopback; set server.allow_remote = true to expose the API")

    if errors:
        raise ConfigError("invalid configuration" + (f" ({path})" if path.exists() else "") + ":\n  " + "\n  ".join(errors))

    s, p, pr, sc = (raw.get(k, {}) for k in ("server", "paths", "privacy", "scoring"))
    ag, wa, ou, im, rs = (raw.get(k, {}) for k in ("agents", "watch", "outreach", "imports", "research"))
    rs = dict(rs)
    if rs.get("api_key_file"):
        rs["api_key_file"] = Path(rs["api_key_file"]).expanduser()
    from .research import DEFAULT_BLOCKED
    rs["blocked_domains"] = tuple(x.strip().lower() for x in rs.get("blocked_domains", DEFAULT_BLOCKED) if x.strip())
    return Config(
        server=ServerConfig(
            host=s.get("host", "127.0.0.1"),
            port=s.get("port", 8765),
            allow_remote=s.get("allow_remote", False),
            token_file=Path(s["token_file"]).expanduser() if s.get("token_file") else None,
            allowed_origin_schemes=tuple(s.get("allowed_origin_schemes", ServerConfig.allowed_origin_schemes)),
            max_body_bytes=s.get("max_body_bytes", ServerConfig.max_body_bytes),
        ),
        paths=PathsConfig(
            data_dir=Path(p["data_dir"]).expanduser() if p.get("data_dir") else _platform_dir(env, "data", platform),
            cache_dir=Path(p["cache_dir"]).expanduser() if p.get("cache_dir") else _platform_dir(env, "cache", platform),
            vault_dir=Path(p["vault_dir"]).expanduser() if p.get("vault_dir") else None,
        ),
        privacy=PrivacyConfig(**pr),
        scoring=ScoringConfig(**{k: float(v) for k, v in sc.items()}),
        agents=AgentsConfig(**ag),
        watch=WatchConfig(**wa),
        outreach=OutreachConfig(**{k: (tuple(v) if k == "formal_relations" else float(v)) for k, v in ou.items()}),
        imports=ImportsConfig(**im),
        research=ResearchConfig(**rs),
        source=path if path.exists() else None,
    )


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _typename(typ) -> str:
    if isinstance(typ, tuple):
        return " or ".join(t.__name__ for t in typ)
    return typ.__name__


def resolve_token(cfg: Config, env: Mapping[str, str] | None = None) -> str:
    """Token precedence: TIELINE_TOKEN env > server.token_file > generated <data_dir>/token."""
    env = dict(os.environ) if env is None else env
    if env.get("TIELINE_TOKEN"):
        return env["TIELINE_TOKEN"].strip()
    if cfg.server.token_file is not None:
        try:
            tok = cfg.server.token_file.read_text(encoding="utf-8").strip()
        except OSError as e:
            raise ConfigError(f"cannot read token file {cfg.server.token_file}: {e.strerror}") from e
        if not tok:
            raise ConfigError(f"token file {cfg.server.token_file} is empty")
        return tok
    path = cfg.paths.data_dir / "token"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(tok + "\n")
    return tok
