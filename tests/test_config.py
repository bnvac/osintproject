import sys
from pathlib import Path

import pytest

from tieline.config import ConfigError, load_config, resolve_token


def write(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_defaults_without_file(tmp_path):
    cfg = load_config(path=tmp_path / "missing.toml", env={}, cli={})
    assert cfg.server.host == "127.0.0.1"
    assert cfg.server.port == 8765
    assert cfg.privacy.sensitive_policy == "flag"


def test_explicit_missing_file_is_an_error(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(path=tmp_path / "missing.toml", env={}, cli={}, required=True)


def test_file_overrides_defaults(tmp_path):
    p = write(tmp_path, "[server]\nport = 9000\n")
    cfg = load_config(path=p, env={}, cli={})
    assert cfg.server.port == 9000


def test_env_overrides_file(tmp_path):
    p = write(tmp_path, "[server]\nport = 9000\n")
    cfg = load_config(path=p, env={"TIELINE_PORT": "9100"}, cli={})
    assert cfg.server.port == 9100


def test_cli_overrides_env(tmp_path):
    p = write(tmp_path, "[server]\nport = 9000\n")
    cfg = load_config(path=p, env={"TIELINE_PORT": "9100"}, cli={"port": 9200})
    assert cfg.server.port == 9200


def test_unknown_key_is_rejected_by_name(tmp_path):
    p = write(tmp_path, "[server]\nprot = 9000\n")
    with pytest.raises(ConfigError, match="server.prot"):
        load_config(path=p, env={}, cli={})


def test_wrong_type_is_rejected(tmp_path):
    p = write(tmp_path, '[server]\nport = "high"\n')
    with pytest.raises(ConfigError, match="server.port"):
        load_config(path=p, env={}, cli={})


def test_bad_policy_is_rejected(tmp_path):
    p = write(tmp_path, '[privacy]\nsensitive_policy = "ignore"\n')
    with pytest.raises(ConfigError, match="sensitive_policy"):
        load_config(path=p, env={}, cli={})


def test_all_errors_reported_together(tmp_path):
    p = write(tmp_path, '[server]\nport = 70000\n[privacy]\nretention_days = -1\n')
    with pytest.raises(ConfigError) as exc:
        load_config(path=p, env={}, cli={})
    assert "server.port" in str(exc.value)
    assert "privacy.retention_days" in str(exc.value)


def test_paths_follow_xdg(tmp_path):
    env = {"XDG_DATA_HOME": str(tmp_path / "data"), "XDG_CACHE_HOME": str(tmp_path / "cache")}
    cfg = load_config(path=tmp_path / "missing.toml", env=env, cli={})
    assert cfg.paths.data_dir == tmp_path / "data" / "tieline"
    assert cfg.paths.cache_dir == tmp_path / "cache" / "tieline"


def test_token_from_env_wins(tmp_path):
    cfg = load_config(path=tmp_path / "missing.toml", env={}, cli={})
    assert resolve_token(cfg, env={"TIELINE_TOKEN": "abc"}) == "abc"


def test_token_from_file(tmp_path):
    tok = tmp_path / "tok"
    tok.write_text("secret\n", encoding="utf-8")
    p = write(tmp_path, f'[server]\ntoken_file = "{tok.as_posix()}"\n')
    cfg = load_config(path=p, env={}, cli={})
    assert resolve_token(cfg, env={}) == "secret"


def test_missing_token_file_is_an_error(tmp_path):
    p = write(tmp_path, f'[server]\ntoken_file = "{(tmp_path / "nope").as_posix()}"\n')
    cfg = load_config(path=p, env={}, cli={})
    with pytest.raises(ConfigError, match="token"):
        resolve_token(cfg, env={})


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_token_generated_in_data_dir_when_unset(tmp_path):
    cfg = load_config(path=tmp_path / "missing.toml", env={}, cli={"data_dir": str(tmp_path / "d")})
    first = resolve_token(cfg, env={})
    assert len(first) >= 32
    assert resolve_token(cfg, env={}) == first
    assert (tmp_path / "d" / "token").stat().st_mode & 0o777 == 0o600


def test_non_loopback_bind_needs_explicit_opt_in(tmp_path):
    p = write(tmp_path, '[server]\nhost = "0.0.0.0"\n')
    with pytest.raises(ConfigError, match="allow_remote"):
        load_config(path=p, env={}, cli={})


def test_non_loopback_bind_allowed_when_opted_in(tmp_path):
    p = write(tmp_path, '[server]\nhost = "100.64.0.5"\nallow_remote = true\n')
    assert load_config(path=p, env={}, cli={}).server.host == "100.64.0.5"


def test_unreadable_config_path_is_a_clean_error(tmp_path):
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(path=tmp_path, env={}, cli={})


def test_windows_defaults(tmp_path):
    env = {"APPDATA": str(tmp_path / "Roaming"), "LOCALAPPDATA": str(tmp_path / "Local")}
    cfg = load_config(env=env, cli={}, platform="win32")
    assert cfg.paths.data_dir == tmp_path / "Local" / "tieline"
    assert cfg.paths.cache_dir == tmp_path / "Local" / "tieline" / "cache"
    from tieline.config import default_config_path
    assert default_config_path(env, platform="win32") == tmp_path / "Roaming" / "tieline" / "config.toml"


def test_macos_defaults(tmp_path):
    env = {"HOME": str(tmp_path)}
    cfg = load_config(env=env, cli={}, platform="darwin")
    assert cfg.paths.data_dir == tmp_path / "Library" / "Application Support" / "tieline"
    assert cfg.paths.cache_dir == tmp_path / "Library" / "Caches" / "tieline"


def test_macos_respects_explicit_xdg(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path / "xdg")}
    cfg = load_config(env=env, cli={}, platform="darwin")
    assert cfg.paths.data_dir == tmp_path / "xdg" / "tieline"


def test_config_file_read_as_utf8(tmp_path):
    p = tmp_path / "c.toml"
    p.write_bytes('[paths]\nvault_dir = "/home/zoë/Vault"\n'.encode("utf-8"))
    assert load_config(path=p, env={}, cli={}).paths.vault_dir == Path("/home/zoë/Vault")


def test_new_sections_have_safe_defaults(tmp_path):
    cfg = load_config(path=tmp_path / "missing.toml", env={}, cli={})
    assert cfg.agents.mode == "write" and cfg.agents.include_sensitive is False
    assert cfg.watch.enabled is False and cfg.watch.respect_robots is True
    assert cfg.watch.min_interval_hours >= 1
    assert cfg.outreach.close_strength > 0
    assert "invested_in" in cfg.outreach.formal_relations
    assert cfg.imports.max_attendees == 25


def test_new_sections_are_validated(tmp_path):
    p = write(tmp_path, '[agents]\nmode = "admin"\n[watch]\ntick_minutes = 0\nmax_bytes = -1\n[outreach]\nclose_strength = -2\n')
    with pytest.raises(ConfigError) as e:
        load_config(path=p, env={}, cli={})
    msg = str(e.value)
    for key in ("agents.mode", "watch.tick_minutes", "watch.max_bytes", "outreach.close_strength"):
        assert key in msg


def test_watch_settings_from_file_and_env(tmp_path):
    p = write(tmp_path, '[watch]\nenabled = true\nuser_agent = "Tieline/0.2 me@example.com"\n')
    cfg = load_config(path=p, env={"TIELINE_AGENTS_MODE": "read"}, cli={})
    assert cfg.watch.enabled and cfg.watch.user_agent.startswith("Tieline")
    assert cfg.agents.mode == "read"
