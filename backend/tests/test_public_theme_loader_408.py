"""Spec 408 PUBLIC-THEME-LOADER-1: backend theme manifest, containment, and routes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.theme_loader import (
    ThemeManifest,
    get_theme_descriptor,
    resolve_theme_asset,
)
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]
FAKE_THEME_DIR = REPO_ROOT / "backend" / "tests" / "fixtures" / "fake_theme"


@pytest.fixture(autouse=True)
def _clean_theme_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVISOS_THEME_DIR", raising=False)
    monkeypatch.delenv("JARVISOS_VAULT_PATH", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _write_theme(root: Path, manifest: dict[str, object], files: dict[str, bytes | str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in (files or {}).items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    (root / "theme.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def test_unconfigured_theme_returns_disabled_descriptor_and_404_assets() -> None:
    client = TestClient(create_app())

    desc_resp = client.get("/system/theme")
    assert desc_resp.status_code == 200
    body = desc_resp.json()
    assert body == {
        "configured": False,
        "available": False,
        "id": None,
        "name": None,
        "version": None,
        "stylesheets": [],
        "presence_module": None,
        "fallback_reason": "not_configured",
    }

    asset_resp = client.get("/system/theme/assets/anything")
    assert asset_resp.status_code == 404
    assert "not found" in asset_resp.json()["detail"].lower()


def test_fake_theme_fixture_serves_manifest_and_listed_assets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_THEME_DIR", str(FAKE_THEME_DIR))
    get_settings.cache_clear()
    client = TestClient(create_app())

    desc_resp = client.get("/system/theme")
    assert desc_resp.status_code == 200
    body = desc_resp.json()
    assert body == {
        "configured": True,
        "available": True,
        "id": "synthetic-test-theme",
        "name": "Synthetic Test Theme",
        "version": "1.0.0",
        "stylesheets": ["/system/theme/assets/fake.css"],
        "presence_module": "/system/theme/assets/presence.mjs",
        "fallback_reason": None,
    }
    assert str(FAKE_THEME_DIR) not in json.dumps(body)

    css_resp = client.get("/system/theme/assets/fake.css")
    assert css_resp.status_code == 200
    assert css_resp.headers["content-type"].startswith("text/css")
    assert css_resp.headers["x-content-type-options"] == "nosniff"
    assert "--jarvis-fake-theme-active" in css_resp.text

    mjs_resp = client.get("/system/theme/assets/presence.mjs")
    assert mjs_resp.status_code == 200
    assert mjs_resp.headers["content-type"].startswith("text/javascript")
    assert mjs_resp.headers["x-content-type-options"] == "nosniff"
    assert "mountPresence" in mjs_resp.text


def test_allowed_asset_extensions_and_mime_types(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    theme_dir = _write_theme(
        tmp_path / "theme",
        {
            "id": "asset-types-test",
            "name": "Asset Types Test",
            "version": "0.2.0",
            "stylesheets": ["styles/base.css"],
            "assets": [
                "fonts/a.woff2",
                "img/icon.svg",
                "img/p.png",
                "img/j.jpg",
                "img/j2.jpeg",
                "img/w.webp",
                "meta.json",
                "helper.js",
            ],
            "presence_module": "slot.mjs",
        },
        {
            "styles/base.css": "body {}",
            "fonts/a.woff2": b"wOF2",
            "img/icon.svg": "<svg xmlns='http://www.w3.org/2000/svg'/>",
            "img/p.png": b"\x89PNG\r\n\x1a\n",
            "img/j.jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
            "img/j2.jpeg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
            "img/w.webp": b"RIFF\x00\x00\x00\x00WEBP",
            "meta.json": '{"ok":true}',
            "helper.js": "export const x = 1;",
            "slot.mjs": "export function mountPresence() {}",
        },
    )
    monkeypatch.setenv("JARVISOS_THEME_DIR", str(theme_dir))
    get_settings.cache_clear()
    client = TestClient(create_app())

    expected_types = {
        "styles/base.css": "text/css",
        "fonts/a.woff2": "font/woff2",
        "img/icon.svg": "image/svg+xml",
        "img/p.png": "image/png",
        "img/j.jpg": "image/jpeg",
        "img/j2.jpeg": "image/jpeg",
        "img/w.webp": "image/webp",
        "meta.json": "application/json",
        "helper.js": "text/javascript",
        "slot.mjs": "text/javascript",
    }
    for rel, mime in expected_types.items():
        resp = client.get(f"/system/theme/assets/{rel}")
        assert resp.status_code == 200, rel
        assert resp.headers["content-type"].startswith(mime), (rel, resp.headers["content-type"])
        assert resp.headers["x-content-type-options"] == "nosniff"


def test_traversal_unlisted_and_unsafe_requests_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = tmp_path / "secret.css"
    outside.write_text("/* secret */", encoding="utf-8")
    theme_dir = _write_theme(
        tmp_path / "theme",
        {
            "id": "traversal-test",
            "name": "Traversal Test",
            "version": "1.0.0",
            "stylesheets": ["ok.css"],
        },
        {
            "ok.css": "body {}",
            "unlisted.css": "body { color: red; }",
        },
    )
    monkeypatch.setenv("JARVISOS_THEME_DIR", str(theme_dir))
    get_settings.cache_clear()
    client = TestClient(create_app())

    for bad_path in (
        "../secret.css",
        "sub/../../secret.css",
        r"sub\ok.css",
        "/etc/passwd",
        "ok.css?v=1",
        "ok.css#frag",
        "https://example.com/a.css",
        "data:text/css,body{}",
    ):
        with pytest.raises(PermissionError):
            resolve_theme_asset(bad_path)

    for encoded_bad in ("%2e%2e/secret.css", "..%2fsecret.css", "sub%5cok.css"):
        resp = client.get(f"/system/theme/assets/{encoded_bad}")
        assert resp.status_code in {403, 404}
        assert str(tmp_path) not in resp.text

    unlisted_resp = client.get("/system/theme/assets/unlisted.css")
    assert unlisted_resp.status_code == 404
    assert str(theme_dir) not in unlisted_resp.text


def test_escaping_symlink_in_theme_dir_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = tmp_path / "outside.css"
    outside.write_text("/* outside */", encoding="utf-8")
    theme_dir = _write_theme(
        tmp_path / "theme",
        {
            "id": "symlink-test",
            "name": "Symlink Test",
            "version": "1.0.0",
            "stylesheets": ["escape.css"],
        },
    )
    (theme_dir / "escape.css").symlink_to(outside)

    monkeypatch.setenv("JARVISOS_THEME_DIR", str(theme_dir))
    get_settings.cache_clear()
    client = TestClient(create_app())

    desc = client.get("/system/theme").json()
    assert desc["configured"] is True
    assert desc["available"] is False
    assert desc["stylesheets"] == []
    assert str(tmp_path) not in json.dumps(desc)

    with pytest.raises(PermissionError):
        resolve_theme_asset("escape.css")
    resp = client.get("/system/theme/assets/escape.css")
    assert resp.status_code == 403
    assert str(tmp_path) not in resp.text


@pytest.mark.parametrize(
    "bad_manifest",
    [
        {"id": "BAD_ID", "name": "Bad", "version": "1.0", "stylesheets": ["a.css"]},
        {"id": "ok-id", "name": "Bad", "version": "1.0", "stylesheets": ["https://evil.example/a.css"]},
        {"id": "ok-id", "name": "Bad", "version": "1.0", "stylesheets": ["//evil.example/a.css"]},
        {"id": "ok-id", "name": "Bad", "version": "1.0", "stylesheets": ["data:text/css,a{}"]},
        {"id": "ok-id", "name": "Bad", "version": "1.0", "stylesheets": ["../secret.css"]},
        {"id": "ok-id", "name": "Bad", "version": "1.0", "stylesheets": ["a.html"]},
        {"id": "ok-id", "name": "Bad", "version": "1.0", "stylesheets": ["a.css"], "assets": ["javascript:alert(1)"]},
        {"id": "ok-id", "name": "Bad", "version": "1.0", "stylesheets": ["a.css"], "presence_module": "file:///tmp/x.mjs"},
        {"id": "ok-id", "name": "Bad", "version": "1.0", "stylesheets": ["a.css"], "presence_module": "slot.css"},
        {"id": "ok-id", "name": "Bad", "version": "1.0", "stylesheets": ["a.css"], "unknown_key": True},
    ],
)
def test_invalid_or_remote_manifest_rejected_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_manifest: dict[str, object],
) -> None:
    theme_dir = _write_theme(tmp_path / "theme", bad_manifest, {"a.css": "body {}", "slot.css": "body {}"})
    monkeypatch.setenv("JARVISOS_THEME_DIR", str(theme_dir))
    get_settings.cache_clear()

    desc = get_theme_descriptor()
    assert desc["configured"] is True
    assert desc["available"] is False
    assert desc["fallback_reason"] == "manifest_invalid"
    assert str(tmp_path) not in json.dumps(desc)

    with pytest.raises(LookupError):
        resolve_theme_asset("a.css")


def test_vault_overlap_rejected_without_path_disclosure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault_dir = tmp_path / "private-vault"
    vault_dir.mkdir()
    (vault_dir / "jarvis_vault.toml").write_text("", encoding="utf-8")
    nested_theme = _write_theme(
        vault_dir / "nested-theme",
        {"id": "vault-theme", "name": "Vault Theme", "version": "1.0", "stylesheets": ["a.css"]},
        {"a.css": "body {}"},
    )
    parent_theme = _write_theme(
        tmp_path,
        {"id": "parent-theme", "name": "Parent Theme", "version": "1.0", "stylesheets": ["a.css"]},
        {"a.css": "body {}"},
    )
    sibling_theme = _write_theme(
        tmp_path / "sibling-theme",
        {"id": "sibling-theme", "name": "Sibling Theme", "version": "1.0", "stylesheets": ["a.css"]},
    )
    (sibling_theme / "a.css").symlink_to(nested_theme / "a.css")

    monkeypatch.setenv("JARVISOS_VAULT_PATH", str(vault_dir))
    client = TestClient(create_app())

    for candidate in (vault_dir, nested_theme, parent_theme):
        monkeypatch.setenv("JARVISOS_THEME_DIR", str(candidate))
        get_settings.cache_clear()
        desc = client.get("/system/theme").json()
        assert desc["configured"] is True
        assert desc["available"] is False
        assert desc["fallback_reason"] == "vault_overlap_rejected"
        assert str(tmp_path) not in json.dumps(desc)

        resp = client.get("/system/theme/assets/a.css")
        assert resp.status_code == 403
        assert str(tmp_path) not in resp.text

    monkeypatch.setenv("JARVISOS_THEME_DIR", str(sibling_theme))
    get_settings.cache_clear()
    desc = client.get("/system/theme").json()
    assert desc["available"] is False
    assert str(tmp_path) not in json.dumps(desc)
    assert client.get("/system/theme/assets/a.css").status_code == 403


def test_missing_theme_dir_never_leaks_host_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing_dir = tmp_path / "does-not-exist"
    monkeypatch.setenv("JARVISOS_THEME_DIR", str(missing_dir))
    get_settings.cache_clear()

    desc = get_theme_descriptor()
    assert desc["configured"] is True
    assert desc["available"] is False
    assert desc["fallback_reason"] == "theme_dir_unavailable"
    assert str(tmp_path) not in json.dumps(desc)


def test_manifest_limits_enforced() -> None:
    with pytest.raises(ValidationError):
        ThemeManifest.model_validate(
            {
                "id": "too-many-sheets",
                "name": "Too Many",
                "version": "1.0",
                "stylesheets": [f"s{i}.css" for i in range(17)],
            }
        )
    with pytest.raises(ValidationError):
        ThemeManifest.model_validate(
            {
                "id": "too-many-assets",
                "name": "Too Many Assets",
                "version": "1.0",
                "stylesheets": ["a.css"],
                "assets": [f"a{i}.png" for i in range(129)],
            }
        )


def test_theme_routes_are_strictly_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_THEME_DIR", str(FAKE_THEME_DIR))
    get_settings.cache_clear()
    client = TestClient(create_app())

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        resp = client.request(method, "/system/theme", json={"theme_dir": "/tmp/other"})
        assert resp.status_code == 405


def test_pinned_fd_rejects_toctou_symlink_swap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import theme_loader

    outside = tmp_path / "outside.css"
    outside.write_text("body { color: red; }\n", encoding="utf-8")
    theme_dir = tmp_path / "theme"
    theme_dir.mkdir()
    asset = theme_dir / "style.css"
    asset.write_text("body { color: blue; }\n", encoding="utf-8")
    (theme_dir / "theme.json").write_text(
        json.dumps({"id": "swap-test", "name": "Swap Test", "version": "1.0", "stylesheets": ["style.css"]}),
        encoding="utf-8",
    )

    # Simulate a TOCTOU race where the validated file is replaced by a symlink
    # between resolve_theme_asset() and _open_pinned_regular_file().
    orig_resolve = theme_loader.resolve_theme_asset

    def _racy_resolve(asset_path: str, theme_dir: str | None = None) -> tuple[Path, str]:
        resolved, media_type = orig_resolve(asset_path, theme_dir=theme_dir)
        resolved.unlink()
        resolved.symlink_to(outside)
        return resolved, media_type

    monkeypatch.setenv("JARVISOS_THEME_DIR", str(theme_dir))
    get_settings.cache_clear()
    monkeypatch.setattr(theme_loader, "resolve_theme_asset", _racy_resolve)

    client = TestClient(create_app())
    resp = client.get("/system/theme/assets/style.css")
    assert resp.status_code == 403
    assert str(tmp_path) not in resp.text


def test_pinned_fd_rejects_toctou_root_symlink_swap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    from app.core import theme_loader

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    (outside_dir / "style.css").write_text("body { color: red; }\n", encoding="utf-8")

    theme_dir = tmp_path / "theme"
    theme_dir.mkdir()
    (theme_dir / "style.css").write_text("body { color: blue; }\n", encoding="utf-8")
    (theme_dir / "theme.json").write_text(
        json.dumps({"id": "root-swap", "name": "Root Swap", "version": "1.0", "stylesheets": ["style.css"]}),
        encoding="utf-8",
    )

    orig_resolve = theme_loader.resolve_theme_asset

    def _racy_root_resolve(asset_path: str, theme_dir: str | None = None) -> tuple[Path, str]:
        resolved, media_type = orig_resolve(asset_path, theme_dir=theme_dir)
        shutil.rmtree(Path(theme_dir_path))
        Path(theme_dir_path).symlink_to(outside_dir)
        return resolved, media_type

    theme_dir_path = str(theme_dir)
    monkeypatch.setenv("JARVISOS_THEME_DIR", theme_dir_path)
    get_settings.cache_clear()
    monkeypatch.setattr(theme_loader, "resolve_theme_asset", _racy_root_resolve)

    client = TestClient(create_app())
    resp = client.get("/system/theme/assets/style.css")
    assert resp.status_code == 403
    assert str(tmp_path) not in resp.text


def test_jpeg_unlisted_traversal_and_escaping_symlink_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside_jpg = tmp_path / "outside.jpg"
    outside_jpg.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF")
    outside_jpeg = tmp_path / "outside.jpeg"
    outside_jpeg.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF")

    theme_dir = _write_theme(
        tmp_path / "theme",
        {
            "id": "jpeg-security-test",
            "name": "JPEG Security Test",
            "version": "1.0.0",
            "stylesheets": ["ok.css"],
            "assets": ["img/ok.jpg"],
        },
        {
            "ok.css": "body {}",
            "img/ok.jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
            "img/unlisted.jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
            "img/unlisted.jpeg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
        },
    )

    monkeypatch.setenv("JARVISOS_THEME_DIR", str(theme_dir))
    get_settings.cache_clear()
    client = TestClient(create_app())

    for rel in ("img/unlisted.jpg", "img/unlisted.jpeg"):
        resp = client.get(f"/system/theme/assets/{rel}")
        assert resp.status_code == 404
        assert str(tmp_path) not in resp.text

    for bad_rel in ("../outside.jpg", "img/../../outside.jpeg", "%2e%2e/outside.jpg"):
        resp = client.get(f"/system/theme/assets/{bad_rel}")
        assert resp.status_code in {403, 404}
        assert str(tmp_path) not in resp.text

    escape_theme_dir = _write_theme(
        tmp_path / "escape-theme",
        {
            "id": "jpeg-symlink-test",
            "name": "JPEG Symlink Test",
            "version": "1.0.0",
            "stylesheets": ["ok.css"],
            "assets": ["img/escape.jpeg"],
        },
        {"ok.css": "body {}"},
    )
    (escape_theme_dir / "img").mkdir(parents=True, exist_ok=True)
    (escape_theme_dir / "img" / "escape.jpeg").symlink_to(outside_jpeg)

    monkeypatch.setenv("JARVISOS_THEME_DIR", str(escape_theme_dir))
    get_settings.cache_clear()
    with pytest.raises(PermissionError):
        resolve_theme_asset("img/escape.jpeg")
    escape_resp = client.get("/system/theme/assets/img/escape.jpeg")
    assert escape_resp.status_code == 403
    assert str(tmp_path) not in escape_resp.text
