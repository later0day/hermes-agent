"""The versioned documentation export is same-origin static content, never the SPA shell."""
import asyncio
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _client(monkeypatch, dist: Path) -> TestClient:
    from hermes_cli import web_server as server
    from hermes_cli.web_server_dashboard import mount_spa

    (dist / "index.html").write_text("<html><body>spa shell</body></html>")
    docs = dist / "documentation"
    (docs / "guide").mkdir(parents=True)
    (docs / "alias").mkdir()
    (docs / "_next" / "static").mkdir(parents=True)
    (dist / "assets").mkdir()
    (docs / "index.html").write_text(
        '<html><head><script src="/documentation/_next/static/app.js"></script>'
        '<link href="/documentation/_next/static/app.css" rel="stylesheet"></head>'
        '<body><h1>Hermes documentation</h1><a href="/documentation/guide">Guide</a>'
        '<a href="/documentation">Home</a></body></html>'
    )
    (docs / "404.html").write_text(
        '<html><head><script src="/documentation/_next/static/app.js"></script></head>'
        '<body>Documentation page not found</body></html>'
    )
    (docs / "guide" / "index.html").write_text(
        '<html><body><h1>Installation guide</h1><a href="/documentation/">Home</a></body></html>'
    )
    (docs / "alias" / "index.html").write_text(
        '<html><head><meta http-equiv="refresh" content="0;url=/documentation/guide">'
        '<script src="/documentation/_next/static/app.js"></script></head>'
        '<body><a href="/documentation/guide">Guide</a></body></html>'
    )
    (docs / "guide.txt").write_text('0:["/documentation"]\n1:["/documentation/guide/"]\n')
    (docs / "_next" / "static" / "app.js").write_text(
        'const docsPath = "/documentation/guide/";'
    )
    (docs / "_next" / "static" / "app.css").write_text(
        '.docs{background-image:url("/documentation/_next/static/bg.svg")}'
        '.single{src:url(\'/documentation/fonts/inter.woff2\')}'
        '.unquoted{src:url(/documentation/fonts/inter.woff2)}'
    )
    app = FastAPI()
    app.state.web_dist = dist
    monkeypatch.setattr(server, "app", app)
    monkeypatch.delenv("HERMES_SERVE_HEADLESS", raising=False)
    mount_spa(app)
    return TestClient(app)


def test_prefixed_documentation_reads_text_off_the_event_loop(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    read_text = Path.read_text
    read_on_loop = []

    def checked_read(path, *args, **kwargs):
        if path == tmp_path / "documentation" / "index.html":
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                read_on_loop.append(False)
            else:
                read_on_loop.append(True)
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", checked_read)
    response = client.get("/documentation/", headers={"X-Forwarded-Prefix": "/hermes"})

    assert response.status_code == 200
    assert 'href="/hermes/documentation"' in response.text
    assert read_on_loop == [False]


def test_documentation_index_deep_link_and_assets_bypass_the_spa(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)

    index = client.get("/documentation/")
    root = client.get("/documentation?x=1", follow_redirects=False)
    root_head = client.head("/documentation?x=1", follow_redirects=False)
    guide = client.get("/documentation/guide/")
    script = client.get("/documentation/_next/static/app.js")
    stylesheet = client.get("/documentation/_next/static/app.css")

    assert index.status_code == 200
    assert "Hermes documentation" in index.text
    assert "spa shell" not in index.text
    assert root.status_code == 307
    assert root.headers["location"] == "/documentation/?x=1"
    assert "spa shell" not in root.text
    assert root_head.status_code == 307
    assert root_head.headers["location"] == "/documentation/?x=1"
    assert root_head.content == b""
    assert guide.status_code == 200
    assert "Installation guide" in guide.text
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/javascript")
    assert '"/documentation/guide/"' in script.text
    assert stylesheet.status_code == 200
    assert stylesheet.headers["content-type"].startswith("text/css")


def test_documentation_urls_honour_the_forwarded_prefix(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    headers = {"X-Forwarded-Prefix": "/hermes"}

    index = client.get("/documentation/", headers=headers)
    root = client.get("/documentation?x=1", headers=headers, follow_redirects=False)
    root_head = client.head("/documentation?x=1", headers=headers, follow_redirects=False)
    alias = client.get("/documentation/alias/", headers=headers)
    script = client.get("/documentation/_next/static/app.js", headers=headers)
    stylesheet = client.get("/documentation/_next/static/app.css", headers=headers)

    assert 'src="/hermes/documentation/_next/static/app.js"' in index.text
    assert 'href="/hermes/documentation/guide"' in index.text
    assert 'href="/hermes/documentation"' in index.text
    assert root.status_code == 307
    assert root.headers["location"] == "/hermes/documentation/?x=1"
    assert root_head.status_code == 307
    assert root_head.headers["location"] == "/hermes/documentation/?x=1"
    assert root_head.content == b""
    assert 'content="0;url=/hermes/documentation/guide"' in alias.text
    assert 'src="/hermes/documentation/_next/static/app.js"' in alias.text
    assert 'href="/hermes/documentation/guide"' in alias.text
    assert '"/hermes/documentation/guide/"' in script.text
    assert 'url("/hermes/documentation/_next/static/bg.svg")' in stylesheet.text
    assert "url('/hermes/documentation/fonts/inter.woff2')" in stylesheet.text
    assert 'url(/hermes/documentation/fonts/inter.woff2)' in stylesheet.text


def test_prefixed_documentation_rewrites_rsc_and_directory_redirects(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    headers = {"X-Forwarded-Prefix": "/hermes"}

    payload = client.get("/documentation/guide.txt", headers=headers)
    redirect = client.get("/documentation/guide", headers=headers, follow_redirects=False)

    assert payload.status_code == 200
    assert '0:["/hermes/documentation"]' in payload.text
    assert '1:["/hermes/documentation/guide/"]' in payload.text
    assert redirect.status_code == 307
    assert redirect.headers["location"] == "/hermes/documentation/guide/"
    assert redirect.headers["vary"] == "x-forwarded-prefix"


def test_prefixed_documentation_does_not_reuse_unprefixed_conditional_responses(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)

    plain = client.get("/documentation/")
    prefixed = client.get("/documentation/", headers={
        "X-Forwarded-Prefix": "/hermes",
        "If-None-Match": plain.headers["etag"],
    })
    dated = client.get("/documentation/", headers={
        "X-Forwarded-Prefix": "/hermes",
        "If-Modified-Since": plain.headers["last-modified"],
    })
    head = client.head("/documentation/", headers={"X-Forwarded-Prefix": "/hermes"})

    assert plain.headers["vary"] == "x-forwarded-prefix"
    assert prefixed.status_code == 200
    assert 'href="/hermes/documentation"' in prefixed.text
    assert prefixed.headers["vary"] == "x-forwarded-prefix"
    assert dated.status_code == 200
    assert 'href="/hermes/documentation"' in dated.text
    assert head.status_code == 200
    assert head.content == b""
    assert head.headers["content-length"] == prefixed.headers["content-length"]


def test_prefixed_documentation_head_sends_no_asgi_body(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    expected_length = client.get(
        "/documentation/", headers={"X-Forwarded-Prefix": "/hermes"}
    ).headers["content-length"]
    messages = []

    async def request_head():
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        await client.app({
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "HEAD",
            "scheme": "http",
            "path": "/documentation/",
            "raw_path": b"/documentation/",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"testserver"), (b"x-forwarded-prefix", b"/hermes")],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
        }, receive, send)

    asyncio.run(request_head())

    start = next(message for message in messages if message["type"] == "http.response.start")
    headers = {name.decode(): value.decode() for name, value in start["headers"]}
    assert start["status"] == 200
    assert headers["content-length"] == expected_length
    assert b"".join(
        message.get("body", b"") for message in messages if message["type"] == "http.response.body"
    ) == b""


def test_prefixed_documentation_404_rewrites_its_assets(monkeypatch, tmp_path):
    response = _client(monkeypatch, tmp_path).get(
        "/documentation/missing/", headers={"X-Forwarded-Prefix": "/hermes"}
    )

    assert response.status_code == 404
    assert 'src="/hermes/documentation/_next/static/app.js"' in response.text
    assert response.headers["vary"] == "x-forwarded-prefix"


@pytest.mark.parametrize("path", [
    "/documentation/missing/",
    "/documentation/_next/static/missing.js",
    "/documentation/%2e%2e/%2e%2e/pyproject.toml",
    "/documentation/..%2f..%2fpyproject.toml",
])
def test_missing_or_traversing_documentation_is_404_not_the_spa(monkeypatch, tmp_path, path):
    response = _client(monkeypatch, tmp_path).get(path)

    assert response.status_code == 404
    assert "spa shell" not in response.text
