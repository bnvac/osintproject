import json

from tieline.cli import main


def run(capsys, tmp_path, *args):
    base = ["--data-dir", str(tmp_path / "d"), "--vault-dir", str(tmp_path / "v"), "--config", str(tmp_path / "none.toml")]
    code = main(base + list(args))
    return code, capsys.readouterr()


def seed(tmp_path):
    from tieline.store import Store
    s = Store(tmp_path / "d" / "tieline.sqlite3", tmp_path / "d" / "media")
    s.add_capture(url="https://x", title="x", entities=[{"name": "Jane Doe", "kind": "person"}])
    s.close()


def test_check_config_prints_effective_settings(capsys, tmp_path):
    code, out = run(capsys, tmp_path, "check-config")
    assert code == 0
    assert json.loads(out.out)["server"]["port"] == 8765


def test_bad_config_exits_nonzero_with_message(capsys, tmp_path):
    (tmp_path / "bad.toml").write_text("[server]\nprot = 1\n", encoding="utf-8")
    code = main(["--config", str(tmp_path / "bad.toml"), "check-config"])
    assert code == 2
    assert "server.prot" in capsys.readouterr().err


def test_token_prints_generated_token(capsys, tmp_path):
    code, out = run(capsys, tmp_path, "token")
    assert code == 0
    assert out.out.strip() == (tmp_path / "d" / "token").read_text(encoding="utf-8").strip()


def test_export_writes_vault(capsys, tmp_path):
    seed(tmp_path)
    code, _ = run(capsys, tmp_path, "export")
    assert code == 0
    assert (tmp_path / "v" / "Tieline" / "People" / "Jane Doe.md").exists()


def test_forget_by_name(capsys, tmp_path):
    seed(tmp_path)
    code, out = run(capsys, tmp_path, "forget", "jane doe")
    assert code == 0
    code, out = run(capsys, tmp_path, "forget", "jane doe")
    assert code == 1
    assert "no entity" in out.err


def test_me_and_import(capsys, tmp_path):
    from test_imports import LINKEDIN
    (tmp_path / "c.csv").write_text(LINKEDIN, encoding="utf-8")
    code, out = run(capsys, tmp_path, "import", "linkedin", str(tmp_path / "c.csv"))
    assert code == 1 and "who you are" in out.err
    code, out = run(capsys, tmp_path, "me", "Ben Vaccaro", "--email", "ben@example.com")
    assert code == 0 and out.out.strip() == "Ben Vaccaro <ben@example.com>"
    code, out = run(capsys, tmp_path, "import", "linkedin", str(tmp_path / "c.csv"))
    assert code == 0 and "2 added" in out.out
    code, out = run(capsys, tmp_path, "watch", "list")
    assert code == 0


def test_serve_refuses_to_start_when_the_research_key_is_missing(capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("TIELINE_RESEARCH_PROVIDER", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    (tmp_path / "none.toml").write_text("", encoding="utf-8")
    code, out = run(capsys, tmp_path, "serve")
    assert code == 2 and "ANTHROPIC_API_KEY" in out.err
