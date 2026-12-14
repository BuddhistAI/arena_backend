"""The existing `python main.py` host command is production-safe."""
import pytest


@pytest.mark.parametrize("configured, expected", [(None, 8000), ("10000", 10000)])
def test_native_entrypoint_honors_host_port_without_reload_or_extra_workers(app, monkeypatch, configured, expected):
    import main
    if configured is None:
        monkeypatch.delenv("PORT", raising=False)
    else:
        monkeypatch.setenv("PORT", configured)
    calls = []
    monkeypatch.setattr(main.uvicorn, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    main.run_server()
    assert calls == [(("main:app",), {"host": "0.0.0.0", "port": expected, "reload": False, "workers": 1, "log_level": "info"})]


@pytest.mark.parametrize("invalid", ["0", "65536", "not-a-port"])
def test_invalid_host_port_fails_before_starting_server(app, monkeypatch, invalid):
    import main
    monkeypatch.setenv("PORT", invalid)
    calls = []
    monkeypatch.setattr(main.uvicorn, "run", lambda *args, **kwargs: calls.append(True))
    with pytest.raises(ValueError):
        main.run_server()
    assert calls == []
