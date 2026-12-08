"""The trial run of B (08.12, Q-0005): the race's product host is `127.0.0.1:8080` — with a port — and team-fetch compared
the URL's hostname (no port) with that entry: «host 127.0.0.1 is not allowed», the reviewer could not open the site. An
allowed entry with a port allows its host (on that port); a bare host allows it on any port."""
import http.server
import socket
import threading

import pytest

from team import fetch

pytestmark = pytest.mark.nv


def _serve():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    httpd = http.server.HTTPServer(("127.0.0.1", port), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


@pytest.mark.parametrize("entry", ["127.0.0.1:{port}", "127.0.0.1"])
def test_an_allowed_host_with_a_port_lets_its_site_be_read(monkeypatch, tmp_path, entry):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "index.html").write_text("<h1>La Liga</h1>\n", encoding="utf-8")
    httpd, port = _serve()
    try:
        monkeypatch.setenv("TEAM_ALLOWED_HOSTS", entry.format(port=port))
        monkeypatch.setenv("TEAM_PAUSE", "0")
        assert fetch.main([f"http://127.0.0.1:{port}/"]) == 0
    finally:
        httpd.shutdown()


def test_a_port_in_the_entry_does_not_open_another_port(monkeypatch):
    monkeypatch.setenv("TEAM_ALLOWED_HOSTS", "127.0.0.1:8080")
    monkeypatch.setenv("TEAM_PAUSE", "0")
    assert fetch.main(["http://127.0.0.1:9999/"]) == 3
    assert fetch.main(["http://evil.example/"]) == 3
