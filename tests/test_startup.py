import os
import sys

import run
from backend.app.launcher import validate_bind_host


def test_launcher_refuses_non_loopback_bind_hosts():
    try:
        validate_bind_host("0.0.0.0")
    except ValueError as error:
        assert "127.0.0.1" in str(error)
    else:
        raise AssertionError("non-loopback bind host was accepted")


def test_launcher_accepts_loopback_hosts():
    assert validate_bind_host("127.0.0.1") == "127.0.0.1"
    assert validate_bind_host("::1") == "::1"


def test_windows_conda_launcher_avoids_duplicate_openmp_runtime(monkeypatch, tmp_path):
    (tmp_path / 'conda-meta').mkdir()
    monkeypatch.setattr(sys, 'prefix', str(tmp_path))
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setattr(sys, 'argv', ['run.py', '--no-browser'])
    monkeypatch.setattr(os, 'environ', dict(os.environ))
    os.environ.pop('MKL_THREADING_LAYER', None)
    monkeypatch.setattr(run, 'find_available_port', lambda host, port: port)
    def start(*args, **kwargs):
        assert os.environ.get('MKL_THREADING_LAYER') == 'SEQUENTIAL'
    monkeypatch.setattr(run.uvicorn, 'run', start)
    assert run.main() == 0
