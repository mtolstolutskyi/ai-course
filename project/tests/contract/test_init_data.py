from app import init_data


def test_init_data_is_safe_to_repeat(env, capsys):
    assert init_data.main() == 0
    first = capsys.readouterr().out
    assert init_data.main() == 0
    second = capsys.readouterr().out
    assert "додано предметів 0" in second
    assert first.split("усього")[1] == second.split("усього")[1]


def test_init_data_reports_config_error(env, monkeypatch, capsys):
    monkeypatch.setenv("ACCESS_TOKENS", "")
    from app import settings as config
    config._current = None
    assert init_data.main() == 1
    assert "ACCESS_TOKENS" in capsys.readouterr().err
