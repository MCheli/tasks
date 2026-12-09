"""SPA fallback must only serve files inside the static directory."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import HashedAssets, static_file, static_headers, static_index


def test_page_and_manifest_revalidate_every_load():
    assert static_headers("index.html") == {"Cache-Control": "no-cache"}
    assert static_headers("manifest.webmanifest") == {"Cache-Control": "no-cache"}
    assert static_headers("favicon.svg") == {}
    assert static_headers("apple-touch-icon.png") == {}


def test_hashed_assets_are_immutable_and_missing_ones_are_not(tmp_path):
    (tmp_path / "index-abc123.js").write_text("1")
    app = FastAPI()
    app.mount("/assets", HashedAssets(directory=tmp_path), name="assets")
    client = TestClient(app)
    ok = client.get("/assets/index-abc123.js")
    assert ok.status_code == 200
    assert ok.headers["cache-control"] == "public, max-age=31536000, immutable"
    missing = client.get("/assets/index-old.js")
    assert missing.status_code == 404
    assert "cache-control" not in missing.headers


def test_serves_file_inside_static_dir(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "favicon.svg").write_text("<svg/>")
    assert static_file(static, "favicon.svg") == (static / "favicon.svg").resolve()


def test_serves_nested_file_by_url_path(tmp_path):
    static = tmp_path / "static"
    (static / "icons").mkdir(parents=True)
    (static / "icons" / "icon-192.png").write_bytes(b"png")
    expected = (static / "icons" / "icon-192.png").resolve()
    assert static_file(static, "icons/icon-192.png") == expected


def test_index_lists_only_files(tmp_path):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html/>")
    (static / "assets" / "app.js").write_text("1")
    assert set(static_index(static)) == {"index.html", "assets/app.js"}


def test_missing_file_returns_none(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    assert static_file(static, "cycle") is None


def test_directory_returns_none(tmp_path):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    assert static_file(static, "assets") is None
    assert static_file(static, "assets/") is None


def test_parent_traversal_is_refused(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (tmp_path / "secret.txt").write_text("nope")
    assert static_file(static, "../secret.txt") is None
    assert static_file(static, "assets/../../secret.txt") is None
    assert static_file(static, "..\\secret.txt") is None


def test_absolute_path_is_refused(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (tmp_path / "secret.txt").write_text("nope")
    assert static_file(static, str(tmp_path / "secret.txt")) is None
    assert static_file(static, "/etc/passwd") is None


def test_nul_byte_is_refused(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "favicon.svg").write_text("<svg/>")
    assert static_file(static, "favicon.svg\x00") is None


def test_symlink_out_of_static_dir_is_refused(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (tmp_path / "secret.txt").write_text("nope")
    (static / "link.txt").symlink_to(tmp_path / "secret.txt")
    assert static_file(static, "link.txt") is None
    assert "link.txt" not in static_index(static)


def test_symlink_inside_static_dir_is_served(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "favicon.svg").write_text("<svg/>")
    (static / "favicon.ico").symlink_to(static / "favicon.svg")
    assert static_file(static, "favicon.ico") == (static / "favicon.svg").resolve()


def test_sibling_prefix_dir_is_refused(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (tmp_path / "static-evil").mkdir()
    (tmp_path / "static-evil" / "x").write_text("nope")
    assert static_file(static, "../static-evil/x") is None


def test_file_added_after_indexing_is_not_served(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    index = static_index(static)
    (static / "late.txt").write_text("late")
    assert index.get("late.txt") is None
