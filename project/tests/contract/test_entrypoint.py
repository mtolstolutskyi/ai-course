from app import __main__ as entry


def test_port_and_host_from_dotenv(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("HOST=0.0.0.0\nPORT=8123\n", encoding="utf-8")
    monkeypatch.setenv("HOST", "")
    monkeypatch.setenv("PORT", "")
    monkeypatch.delenv("HOST")
    monkeypatch.delenv("PORT")
    monkeypatch.setattr(entry, "ROOT", tmp_path)
    seen = {}
    monkeypatch.setattr(entry.uvicorn, "run", lambda *a, **k: seen.update(k))
    entry.main()
    assert seen["host"] == "0.0.0.0" and seen["port"] == 8123 and seen["reload"] is False
