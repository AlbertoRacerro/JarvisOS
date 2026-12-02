"""Spec 414 PUBLIC-APPEARANCE-EDITOR-1: backend profiles, image pipeline, contrast, and fallback."""

from __future__ import annotations

import io
import json
import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin

from app.core.appearance_profiles import (
    MAX_APPEARANCE_ASSET_BYTES,
    evaluate_profile_contrast,
)
from app.core.config import get_settings
from app.main import create_app


@pytest.fixture(autouse=True)
def _isolated_appearance_data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_root = tmp_path / "data_root"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    monkeypatch.delenv("JARVISOS_THEME_DIR", raising=False)
    get_settings.cache_clear()
    yield data_root
    get_settings.cache_clear()


def _make_png_bytes(
    width: int = 32,
    height: int = 24,
    *,
    color: tuple[int, int, int, int] = (40, 110, 80, 255),
    text_comment: str | None = None,
    trailing_payload: bytes = b"",
) -> bytes:
    img = Image.new("RGBA", (width, height), color)
    buf = io.BytesIO()
    pnginfo = None
    if text_comment is not None:
        pnginfo = PngImagePlugin.PngInfo()
        pnginfo.add_text("Comment", text_comment)
    img.save(buf, format="PNG", pnginfo=pnginfo)
    return buf.getvalue() + trailing_payload


def _make_jpeg_bytes(width: int = 24, height: int = 24, *, comment: bytes | None = None) -> bytes:
    img = Image.new("RGB", (width, height), (60, 90, 140))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    raw = buf.getvalue()
    if comment:
        # Insert a COM marker right after SOI (\xff\xd8) so original differs from re-encoded safe copy.
        marker = b"\xff\xfe" + (len(comment) + 2).to_bytes(2, "big") + comment
        raw = raw[:2] + marker + raw[2:]
    return raw


def _make_webp_bytes(width: int = 20, height: int = 20) -> bytes:
    img = Image.new("RGBA", (width, height), (90, 140, 60, 255))
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=85)
    return buf.getvalue()


def test_profile_crud_duplicate_rename_revision_restore_and_reset(
    _isolated_appearance_data_root: Path,
) -> None:
    data_root = _isolated_appearance_data_root
    client = TestClient(create_app())

    initial = client.get("/system/appearance/profiles")
    assert initial.status_code == 200
    assert initial.json() == {
        "profiles": [],
        "active_profile_id": None,
        "last_working_profile_id": None,
        "active_profile": None,
        "fallback_used": False,
        "fallback_reason": None,
    }

    created_resp = client.post(
        "/system/appearance/profiles",
        json={
            "name": "  Daylight Studio  ",
            "settings": {
                "background_hex": "#eef6f0",
                "surface_hex": "#ffffff",
                "text_hex": "#132318",
                "accent_hex": "#357d4d",
                "text_scale": 115,
                "sidebar_width_px": 220,
                "sidecar_width_px": 360,
                "panel_density": "compact",
            },
            "textures": {},
            "activate": True,
        },
    )
    assert created_resp.status_code == 201
    created = created_resp.json()
    profile_id = created["id"]
    assert created["name"] == "Daylight Studio"
    assert created["settings"]["background_hex"] == "#EEF6F0"
    assert created["settings"]["text_scale"] == 115
    assert created["settings"]["sidebar_width_px"] == 220
    assert created["settings"]["sidecar_width_px"] == 360
    assert created["settings"]["panel_density"] == "compact"
    assert len(created["revisions"]) == 1
    assert created["revisions"][0]["revision"] == 1
    assert created["contrast"]["below_wcag_aa"] is False
    assert str(data_root) not in json.dumps(created)

    # Storage directory permissions 0o700
    storage_dir = data_root / "appearance_profiles"
    assert storage_dir.is_dir()
    assert stat.S_IMODE(os.stat(storage_dir).st_mode) == 0o700

    # Update appends revision 2
    updated_resp = client.put(
        f"/system/appearance/profiles/{profile_id}",
        json={
            "settings": {
                "background_hex": "#101820",
                "surface_hex": "#182430",
                "text_hex": "#F5F7FA",
                "accent_hex": "#4EA8DE",
                "text_scale": 135,
                "sidebar_width_px": 260,
                "sidecar_width_px": 420,
                "panel_density": "spacious",
            },
            "textures": {"shell_background": None},
        },
    )
    assert updated_resp.status_code == 200
    updated = updated_resp.json()
    assert len(updated["revisions"]) == 2
    assert updated["revisions"][0]["revision"] == 1
    assert updated["revisions"][0]["settings"]["background_hex"] == "#EEF6F0"
    assert updated["revisions"][1]["revision"] == 2
    assert updated["revisions"][1]["settings"]["background_hex"] == "#101820"
    assert updated["settings"]["text_scale"] == 135

    # Rename preserves revisions
    renamed_resp = client.post(
        f"/system/appearance/profiles/{profile_id}/rename",
        json={"name": "Night Contrast"},
    )
    assert renamed_resp.status_code == 200
    assert renamed_resp.json()["name"] == "Night Contrast"
    assert len(renamed_resp.json()["revisions"]) == 2

    # Duplicate creates independent profile
    dup_resp = client.post(
        f"/system/appearance/profiles/{profile_id}/duplicate",
        json={"name": "Night Copy"},
    )
    assert dup_resp.status_code == 201
    dup = dup_resp.json()
    assert dup["id"] != profile_id
    assert dup["name"] == "Night Copy"
    assert dup["settings"] == updated["settings"]
    assert len(dup["revisions"]) == 1

    # Restore revision 1 appends revision 3 on original profile
    restore_resp = client.post(
        f"/system/appearance/profiles/{profile_id}/restore",
        json={"revision": 1},
    )
    assert restore_resp.status_code == 200
    restored = restore_resp.json()
    assert len(restored["revisions"]) == 3
    assert restored["revisions"][2]["revision"] == 3
    assert restored["settings"]["background_hex"] == "#EEF6F0"
    assert restored["settings"]["panel_density"] == "compact"

    # One-step reset to default look
    reset_resp = client.post("/system/appearance/active", json={"profile_id": None})
    assert reset_resp.status_code == 200
    reset_data = reset_resp.json()
    assert reset_data["active_profile_id"] is None
    assert reset_data["active_profile"] is None
    assert reset_data["last_working_profile_id"] == profile_id
    assert reset_data["fallback_used"] is False

    # Re-activate then delete active profile -> resets to default
    assert client.post("/system/appearance/active", json={"profile_id": profile_id}).status_code == 200
    del_resp = client.delete(f"/system/appearance/profiles/{profile_id}")
    assert del_resp.status_code == 200
    assert del_resp.json()["active_profile_id"] is None
    assert del_resp.json()["active_profile"] is None


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"name": "   ", "settings": {}, "textures": {}},
        {"name": "x" * 81, "settings": {}, "textures": {}},
        {"name": "Extra Root", "settings": {}, "textures": {}, "unexpected": 1},
        {"name": "Bad Hex", "settings": {"background_hex": "url(https://evil.example)"}, "textures": {}},
        {"name": "Bad Hex 3", "settings": {"text_hex": "#123"}, "textures": {}},
        {"name": "Extra Setting", "settings": {"custom_css": "body{color:red}"}, "textures": {}},
        {"name": "Bad Scale", "settings": {"text_scale": 110}, "textures": {}},
        {"name": "Bool Scale", "settings": {"text_scale": True}, "textures": {}},
        {"name": "Small Sidebar", "settings": {"sidebar_width_px": 179}, "textures": {}},
        {"name": "Big Sidebar", "settings": {"sidebar_width_px": 361}, "textures": {}},
        {"name": "Small Sidecar", "settings": {"sidecar_width_px": 299}, "textures": {}},
        {"name": "Big Sidecar", "settings": {"sidecar_width_px": 641}, "textures": {}},
        {"name": "Bad Density", "settings": {"panel_density": "ultra"}, "textures": {}},
        {"name": "Bad Texture Area", "settings": {}, "textures": {"unknown_area": "a" * 32 + ".png"}},
        {"name": "Remote Texture URL", "settings": {}, "textures": {"shell_background": "https://evil.example/a.png"}},
        {"name": "SVG Texture", "settings": {}, "textures": {"panel_surface": "a" * 32 + ".svg"}},
        {"name": "Traversal Texture", "settings": {}, "textures": {"header_banner": "../" + "a" * 32 + ".png"}},
    ],
)
def test_strict_schema_rejects_invalid_and_css_injection_inputs(bad_payload: dict[str, object]) -> None:
    client = TestClient(create_app())
    resp = client.post("/system/appearance/profiles", json=bad_payload)
    assert resp.status_code == 422


def test_valid_png_jpeg_webp_uploads_preserve_originals_and_strip_safe_copies(
    _isolated_appearance_data_root: Path,
) -> None:
    data_root = _isolated_appearance_data_root
    client = TestClient(create_app())

    png_raw = _make_png_bytes(
        40,
        30,
        text_comment="origin-metadata-payload",
        trailing_payload=b"<!-- trailing polyglot payload -->",
    )
    jpg_raw = _make_jpeg_bytes(28, 20, comment=b"EXIF-ORIGIN-MARKER")
    webp_raw = _make_webp_bytes(24, 24)

    uploads = [
        ("sample.png", png_raw, "image/png", ".png"),
        ("photo.jpeg", jpg_raw, "image/jpeg", ".jpg"),
        ("tile.webp", webp_raw, "image/webp", ".webp"),
    ]

    for fname, raw, expected_mime, expected_ext in uploads:
        resp = client.post(
            "/system/appearance/assets",
            files={"file": (fname, raw, expected_mime)},
        )
        assert resp.status_code == 201, resp.text
        meta = resp.json()
        asset_id = meta["asset_id"]
        assert asset_id.endswith(expected_ext)
        assert meta["media_type"] == expected_mime
        assert meta["url"] == f"/system/appearance/assets/{asset_id}"
        assert str(data_root) not in json.dumps(meta)

        orig_path = data_root / "appearance_profiles" / "assets" / "originals" / asset_id
        safe_path = data_root / "appearance_profiles" / "assets" / "safe" / asset_id
        assert orig_path.read_bytes() == raw
        assert safe_path.is_file()

        served = client.get(meta["url"])
        assert served.status_code == 200
        assert served.headers["content-type"].startswith(expected_mime)
        assert served.headers["x-content-type-options"] == "nosniff"
        assert served.headers["cache-control"] == "private, max-age=300"
        assert served.content == safe_path.read_bytes()

        # Metadata / trailing payloads stripped in safe copy
        if fname == "sample.png":
            assert b"origin-metadata-payload" not in served.content
            assert b"trailing polyglot payload" not in served.content
        if fname == "photo.jpeg":
            assert b"EXIF-ORIGIN-MARKER" not in served.content

        with Image.open(io.BytesIO(served.content)) as decoded:
            assert decoded.size == (meta["width"], meta["height"])


@pytest.mark.parametrize(
    ("filename", "payload", "mime"),
    [
        ("empty.png", b"", "image/png"),
        ("icon.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "image/svg+xml"),
        ("fake.png", b'<svg xmlns="http://www.w3.org/2000/svg"></svg>', "image/png"),
        ("page.html", b"<!doctype html><script>alert(1)</script>", "text/html"),
        ("script.js", b"alert(1);", "text/javascript"),
        ("style.css", b"body { background: red; }", "text/css"),
        ("corrupt.png", b"\x89PNG\r\n\x1a\nnot-valid-png", "image/png"),
        ("spoofed.svg", _make_png_bytes(16, 16), "image/svg+xml"),
        ("spoofed.jpg", _make_png_bytes(16, 16), "image/jpeg"),
    ],
)
def test_upload_rejects_disallowed_corrupt_and_spoofed_files(
    filename: str,
    payload: bytes,
    mime: str,
) -> None:
    client = TestClient(create_app())
    resp = client.post(
        "/system/appearance/assets",
        files={"file": (filename, payload, mime)},
    )
    assert resp.status_code == 400
    assert resp.json()["detail"]


def test_upload_rejects_oversize_and_pixel_limits() -> None:
    client = TestClient(create_app())

    oversized = b"\x89PNG\r\n\x1a\n" + (b"\x00" * MAX_APPEARANCE_ASSET_BYTES)
    resp_size = client.post(
        "/system/appearance/assets",
        files={"file": ("huge.png", oversized, "image/png")},
    )
    assert resp_size.status_code == 400

    # 4097px wide exceeds 4096 max dimension
    too_wide = _make_png_bytes(4097, 2)
    resp_wide = client.post(
        "/system/appearance/assets",
        files={"file": ("wide.png", too_wide, "image/png")},
    )
    assert resp_wide.status_code == 400

    # 4096 x 4096 = 16,777,216 pixels > 16,000,000 max pixel limit
    bomb_png = _make_png_bytes(4096, 4096)
    resp_bomb = client.post(
        "/system/appearance/assets",
        files={"file": ("bomb.png", bomb_png, "image/png")},
    )
    assert resp_bomb.status_code == 400


def test_asset_serving_refuses_traversal_invalid_ids_and_symlinks(
    tmp_path: Path,
    _isolated_appearance_data_root: Path,
) -> None:
    data_root = _isolated_appearance_data_root
    client = TestClient(create_app())

    upload = client.post(
        "/system/appearance/assets",
        files={"file": ("ok.png", _make_png_bytes(16, 16), "image/png")},
    )
    assert upload.status_code == 201
    asset_id = upload.json()["asset_id"]

    for bad_id in (
        "not-a-uuid.png",
        "A" * 32 + ".png",
        "a" * 32 + ".svg",
        "a" * 32 + ".css",
        "../secret.png",
        "%2e%2e/secret.png",
    ):
        resp = client.get(f"/system/appearance/assets/{bad_id}")
        assert resp.status_code in {403, 404}
        assert str(data_root) not in resp.text

    missing_valid_id = "0" * 32 + ".png"
    assert client.get(f"/system/appearance/assets/{missing_valid_id}").status_code == 404

    # Replace safe asset with symlink pointing outside storage root -> 403 via O_NOFOLLOW
    outside_secret = tmp_path / "outside.png"
    outside_secret.write_bytes(_make_png_bytes(8, 8))
    safe_file = data_root / "appearance_profiles" / "assets" / "safe" / asset_id
    safe_file.unlink()
    safe_file.symlink_to(outside_secret)

    symlink_resp = client.get(f"/system/appearance/assets/{asset_id}")
    assert symlink_resp.status_code == 403
    assert str(tmp_path) not in symlink_resp.text


def test_wcag_contrast_evaluation_warns_below_4_5() -> None:
    good = evaluate_profile_contrast(
        {
            "background_hex": "#FFFFFF",
            "surface_hex": "#F4F7F5",
            "text_hex": "#132318",
            "accent_hex": "#357D4D",
        }
    )
    assert good["below_wcag_aa"] is False
    assert good["warnings"] == []
    assert good["text_on_background_ratio"] >= 4.5
    assert good["text_on_surface_ratio"] >= 4.5

    low = evaluate_profile_contrast(
        {
            "background_hex": "#888888",
            "surface_hex": "#7A7A7A",
            "text_hex": "#999999",
        }
    )
    assert low["below_wcag_aa"] is True
    assert len(low["warnings"]) == 2
    assert low["text_on_background_ratio"] < 4.5
    assert low["text_on_surface_ratio"] < 4.5


def test_corrupt_profile_falls_back_to_last_working_then_default(
    _isolated_appearance_data_root: Path,
) -> None:
    data_root = _isolated_appearance_data_root
    client = TestClient(create_app())

    p1 = client.post(
        "/system/appearance/profiles",
        json={"name": "Working Backup", "settings": {"text_scale": 100}, "activate": True},
    ).json()
    p2 = client.post(
        "/system/appearance/profiles",
        json={"name": "Broken Active", "settings": {"text_scale": 125}, "activate": False},
    ).json()

    # Activate p2 via the real API; last_working_profile_id must preserve p1 automatically
    act_resp = client.post("/system/appearance/active", json={"profile_id": p2["id"]})
    assert act_resp.status_code == 200
    assert act_resp.json()["active_profile_id"] == p2["id"]
    assert act_resp.json()["last_working_profile_id"] == p1["id"]
    # Saving the active profile must keep p1 as the distinct fallback.
    save_resp = client.put(
        f"/system/appearance/profiles/{p2['id']}",
        json={"settings": {"text_scale": 150}},
    )
    assert save_resp.status_code == 200
    state_after_save = client.get("/system/appearance/profiles").json()
    assert state_after_save["last_working_profile_id"] == p1["id"]
    (data_root / "appearance_profiles" / "profiles" / f"{p2['id']}.json").write_text(
        "{corrupt json",
        encoding="utf-8",
    )

    fallback_one = client.get("/system/appearance/profiles")
    assert fallback_one.status_code == 200
    body_one = fallback_one.json()
    assert body_one["fallback_used"] is True
    assert body_one["fallback_reason"] == "active_profile_invalid_fallback_to_last_working"
    assert body_one["active_profile_id"] == p1["id"]
    assert body_one["active_profile"]["id"] == p1["id"]

    # Corrupt p1 as well -> falls back cleanly to default (null)
    (data_root / "appearance_profiles" / "profiles" / f"{p1['id']}.json").write_text(
        json.dumps({"id": p1["id"], "unexpected_bad_schema": True}),
        encoding="utf-8",
    )
    fallback_default = client.get("/system/appearance/profiles")
    assert fallback_default.status_code == 200
    body_default = fallback_default.json()
    assert body_default["fallback_used"] is True
    assert body_default["active_profile"] is None
    assert body_default["active_profile_id"] is None
    assert str(data_root) not in json.dumps(body_default)
