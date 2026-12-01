import base64
import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import (
    DownloadRequest,
    analyze_formats,
    app,
    create_mp4,
    friendly_error,
    human_size,
    probe,
    validate_url,
)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "example.com/video",
        "file:///etc/passwd",
        "http://localhost/video",
        "http://127.0.0.1/video",
    ],
)
def test_rejects_bad_or_private_urls(url):
    with pytest.raises(ValueError):
        validate_url(url)


def test_trims_url_whitespace():
    assert validate_url("  https://example.com/video  ") == "https://example.com/video"


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@example.com/video",
        "https://example.com:8443/video",
        "http://[::1]/video",
    ],
)
def test_rejects_credentialed_custom_port_and_private_ip_urls(url):
    with pytest.raises(ValueError):
        validate_url(url)


def test_security_headers_are_added_to_api_responses():
    response = TestClient(app).get("/api/health")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"


def test_production_requires_basic_auth_except_for_health(monkeypatch):
    from app import main

    salt = b"0123456789abcdef"
    password = "correct horse battery"
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100_000).hex()
    encoded_hash = f"pbkdf2_sha256$100000${salt.hex()}${digest}"
    monkeypatch.setattr(main, "APP_ENV", "production")
    monkeypatch.setattr(main, "GRABFLOW_USERNAME", "admin")
    monkeypatch.setattr(main, "GRABFLOW_PASSWORD_HASH", encoded_hash)
    client = TestClient(app)

    denied = client.get("/")
    assert denied.status_code == 401
    assert denied.headers["www-authenticate"].startswith("Basic realm=")
    assert client.get("/api/health").status_code == 200

    credentials = base64.b64encode(f"admin:{password}".encode()).decode()
    allowed = client.get("/", headers={"Authorization": f"Basic {credentials}"})
    assert allowed.status_code != 401


def test_production_rejects_missing_password_hash(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "check_media_tools", lambda: None)
    monkeypatch.setattr(main, "APP_ENV", "production")
    monkeypatch.setattr(main, "GRABFLOW_USERNAME", "admin")
    monkeypatch.setattr(main, "GRABFLOW_PASSWORD_HASH", "")
    with pytest.raises(RuntimeError, match="GRABFLOW_PASSWORD_HASH"):
        with TestClient(app):
            pass


def test_production_accepts_well_formed_password_hash(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "check_media_tools", lambda: None)
    monkeypatch.setattr(main, "APP_ENV", "production")
    monkeypatch.setattr(main, "GRABFLOW_USERNAME", "admin")
    salt = b"0123456789abcdef"
    digest = hashlib.pbkdf2_hmac("sha256", b"a private test password", salt, 100_000).hex()
    monkeypatch.setattr(
        main,
        "GRABFLOW_PASSWORD_HASH",
        f"pbkdf2_sha256$100000${salt.hex()}${digest}",
    )

    with TestClient(app):
        assert main.parse_password_hash(main.GRABFLOW_PASSWORD_HASH) is not None


def test_rate_limit_blocks_repeated_analysis_requests(monkeypatch):
    from app import main

    main.request_times.clear()
    monkeypatch.setattr(main, "RATE_LIMIT_PER_MINUTE", 1)
    client = TestClient(app)
    request = {"url": "http://127.0.0.1/video"}
    assert client.post("/api/analyze", json=request).status_code == 422
    limited = client.post("/api/analyze", json=request)
    assert limited.status_code == 429
    assert limited.headers["x-content-type-options"] == "nosniff"


def test_quality_dedup_and_audio():
    info = {
        "title": "Demo",
        "duration": 10,
        "formats": [
            {
                "format_id": "1",
                "height": 1080,
                "vcodec": "avc1",
                "acodec": "none",
                "ext": "mp4",
                "fps": 60,
                "tbr": 3000,
            },
            {
                "format_id": "2",
                "height": 1080,
                "vcodec": "avc1",
                "acodec": "none",
                "ext": "mp4",
                "fps": 30,
                "tbr": 1000,
            },
            {
                "format_id": "3",
                "vcodec": "none",
                "acodec": "mp4a",
                "ext": "m4a",
                "abr": 128,
            },
        ],
    }
    result = analyze_formats(info)
    assert len(result["qualities"]) == 1
    assert result["qualities"][0]["fps"] == 60
    assert result["qualities"][0]["formatId"] == "1"
    assert result["qualities"][0]["container"] == "MP4"
    assert result["qualities"][0]["size"] > 3_750_000
    assert result["audioOptions"][0]["format"] == "M4A"


def test_8k_and_12k_quality_labels():
    result = analyze_formats(
        {
            "title": "High resolution source",
            "duration": 30,
            "formats": [
                {
                    "format_id": "8k",
                    "height": 4320,
                    "vcodec": "av01.0.17M.08",
                    "acodec": "none",
                    "ext": "webm",
                    "tbr": 50000,
                    "fps": 30,
                },
                {
                    "format_id": "12k",
                    "height": 6480,
                    "vcodec": "av01.0.17M.08",
                    "acodec": "none",
                    "ext": "webm",
                    "tbr": 80000,
                    "fps": 30,
                },
                {"format_id": "audio", "vcodec": "none", "acodec": "opus", "abr": 192},
            ],
        }
    )
    assert [q["label"] for q in result["qualities"]] == ["12K · 6480p", "8K · 4320p"]
    assert all(q["container"] == "MP4" for q in result["qualities"])


def test_portrait_reel_quality_tiers_are_detected_and_kept():
    result = analyze_formats(
        {
            "title": "Instagram Reel",
            "formats": [
                {
                    "format_id": "reel-1080",
                    "width": 1080,
                    "height": 1920,
                    "vcodec": "vp9",
                    "acodec": "none",
                    "ext": "mp4",
                },
                {
                    "format_id": "reel-720",
                    "width": 720,
                    "height": 1280,
                    "vcodec": "vp9",
                    "acodec": "none",
                    "ext": "mp4",
                },
                {
                    "format_id": "reel-540",
                    "width": 540,
                    "height": 960,
                    "vcodec": "vp9",
                    "acodec": "none",
                    "ext": "mp4",
                },
                {"format_id": "reel-audio", "vcodec": "none", "acodec": "aac"},
            ],
        }
    )
    assert [q["height"] for q in result["qualities"]] == [1080, 720, 540]
    assert [q["formatId"] for q in result["qualities"]] == [
        "reel-1080",
        "reel-720",
        "reel-540",
    ]
    assert all(q["container"] == "MP4" for q in result["qualities"])


def test_format_id_validation_prevents_format_selector_injection():
    with pytest.raises(ValueError):
        DownloadRequest(
            url="https://example.com/video",
            height=720,
            formatId="720+bestaudio",
        )


@pytest.mark.parametrize("copy_fails", [False, True])
def test_mp4_export_always_includes_merged_audio_and_video(
    tmp_path, monkeypatch, copy_fails
):
    source = tmp_path / "source.mkv"
    target = tmp_path / "result.mp4"
    source.touch()
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        if copy_fails and "copy" in args:
            raise subprocess.CalledProcessError(1, args)
        Path(args[-1]).touch()

    monkeypatch.setattr("app.main.subprocess.run", fake_run)
    monkeypatch.setattr(
        "app.main.probe",
        lambda _path: {
            "streams": [
                {"codec_type": "video", "codec_name": "h264"},
                {"codec_type": "audio", "codec_name": "aac"},
            ]
        },
    )
    result = create_mp4(source, target)

    assert result["streams"][0]["codec_type"] == "video"
    assert result["streams"][1]["codec_type"] == "audio"
    assert calls[0][calls[0].index("-map") + 1] == "0:v:0"
    assert calls[0][calls[0].index("-map", calls[0].index("-map") + 1) + 1] == "0:a:0"
    assert target.exists()
    if copy_fails:
        assert len(calls) == 2
        assert "libx264" in calls[1]
        assert "aac" in calls[1]
    else:
        assert len(calls) == 1


def test_mp4_export_converts_a_reel_to_h264_aac_for_playback_compatibility(
    tmp_path, monkeypatch
):
    source = tmp_path / "reel.mkv"
    target = tmp_path / "reel.mp4"
    source.touch()
    calls = []

    def fake_probe(path):
        if path == source:
            return {
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "vp9",
                        "width": 720,
                        "height": 1280,
                    },
                    {"codec_type": "audio", "codec_name": "aac"},
                ]
            }
        return {
            "streams": [
                {"codec_type": "video", "codec_name": "h264"},
                {"codec_type": "audio", "codec_name": "aac"},
            ]
        }

    def fake_run(args, **kwargs):
        calls.append(args)
        Path(args[-1]).touch()

    monkeypatch.setattr("app.main.probe", fake_probe)
    monkeypatch.setattr("app.main.subprocess.run", fake_run)
    create_mp4(source, target)

    assert "libx264" in calls[0]
    assert calls[0][calls[0].index("-c:a") + 1] == "copy"
    assert target.exists()


def test_human_size():
    assert human_size(1024) == "1.0 KB"


def test_friendly_403_error_explains_retry_and_cookies():
    message = friendly_error(RuntimeError("HTTP Error 403: Forbidden"))
    assert "HTTP 403" in message
    assert "COOKIES_FILE" in message


def test_ffprobe_accepts_playable_audio_video(tmp_path, monkeypatch):
    media = tmp_path / "clip.mp4"
    media.touch()

    class Result:
        returncode = 0
        stdout = json.dumps(
            {
                "streams": [
                    {"codec_type": "video", "codec_name": "h264"},
                    {"codec_type": "audio", "codec_name": "aac"},
                ],
                "format": {"duration": "12.0"},
            }
        )

    monkeypatch.setattr("app.main.subprocess.run", lambda *args, **kwargs: Result())
    result = probe(media)
    assert len(result["streams"]) == 2


def test_ffprobe_rejects_corrupt_media(tmp_path, monkeypatch):
    media = tmp_path / "broken.mp4"
    media.touch()

    class Result:
        returncode = 1
        stdout = ""

    monkeypatch.setattr("app.main.subprocess.run", lambda *args, **kwargs: Result())
    with pytest.raises(RuntimeError, match="ffprobe could not read"):
        probe(media)
