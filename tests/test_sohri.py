import asyncio
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app

SDP = {"Content-Type": "application/sdp"}
OFFER = b"v=0\r\ns=offer\r\n"
ANSWER = b"v=0\r\ns=answer\r\n"


@contextmanager
def mock_sohri(handler):
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with TestClient(app) as client:
            app.state.api_client = upstream
            yield client
    finally:
        asyncio.run(upstream.aclose())


def test_missing_sohri_key_disables_only_sohri(monkeypatch):
    monkeypatch.setenv("SOHRI_API_KEY", "  ")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test")
    with mock_sohri(lambda _: pytest.fail("unexpected upstream call")) as client:
        modes = client.get("/api/health").json()["modes"]
        assert modes["sohri"] == {
            "configured": False, "missing": ["SOHRI_API_KEY"], "model": "Sohri Realtime",
        }
        assert modes["openai_realtime"]["configured"]
        assert client.get("/api/sohri/options").status_code == 503
        assert client.post("/api/sohri/connect", headers=SDP, content=OFFER).status_code == 503


def test_sdp_proxy_forwards_raw_bytes_and_keeps_key_server_side(monkeypatch):
    monkeypatch.setenv("SOHRI_API_KEY", " private-credential ")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def handler(request):
        assert request.method == "POST"
        assert str(request.url) == "https://webrtc.magosohri.com/v1/realtime/calls"
        assert request.headers["authorization"] == "Bearer private-credential"
        assert request.headers["content-type"] == "application/sdp"
        assert request.content == OFFER
        return httpx.Response(201, content=ANSWER, headers={**SDP, "X-Secret": "private-credential"})

    with mock_sohri(handler) as client:
        health = client.get("/api/health")
        assert health.json()["modes"]["sohri"]["configured"]
        assert "private-credential" not in health.text
        response = client.post("/api/sohri/connect", headers=SDP, content=OFFER)

    assert response.status_code == 201
    assert response.content == ANSWER
    assert response.headers["content-type"] == "application/sdp"
    assert response.headers["cache-control"] == "no-store"
    assert "x-secret" not in response.headers


@pytest.mark.parametrize("query", [
    "speechInput=conformer&bargeInEnabled=true", "speechInput=conformer",
    "speechInput=conformer&bargeInEnabled=false", "speechInput=epd&bargeInEnabled=false",
])
def test_connect_forwards_documented_input_options(monkeypatch, query):
    monkeypatch.setenv("SOHRI_API_KEY", "private-credential")
    urls = []

    def handler(request):
        urls.append(str(request.url))
        return httpx.Response(201, content=ANSWER, headers=SDP)

    with mock_sohri(handler) as client:
        assert client.post(f"/api/sohri/connect?{query}", headers=SDP, content=OFFER).status_code == 201
    assert urls == [f"https://webrtc.magosohri.com/v1/realtime/calls?{query}"]


@pytest.mark.parametrize("query", [
    "bargeInEnabled=true", "speechInput=epd&bargeInEnabled=true", "speechInput=other",
    "speechInput=conformer&bargeInEnabled=1", "speechInput=conformer&debug=true",
    "speechInput=epd&speechInput=conformer",
])
def test_connect_rejects_unsupported_input_options(monkeypatch, query):
    monkeypatch.setenv("SOHRI_API_KEY", "private-credential")
    with mock_sohri(lambda _: pytest.fail("unexpected upstream call")) as client:
        assert client.post(f"/api/sohri/connect?{query}", headers=SDP, content=OFFER).status_code == 400


def test_options_return_only_the_korean_display_and_session_fields(monkeypatch):
    monkeypatch.setenv("SOHRI_API_KEY", "private-credential")
    scenario = {"slug": "general_conversation", "name": "자유 대화", "description": "말벗"}
    voice = {"presetCode": "female_warm", "presetName": "메인 여성", "gender": "F"}

    def handler(request):
        assert request.method == "GET"
        assert request.headers["authorization"] == "Bearer private-credential"
        assert request.headers["accept-language"] == "ko"
        item = {
            "https://api.magosohri.com/v1/scenario-templates?page=1&size=100": scenario,
            "https://api.magosohri.com/v1/voice-presets": voice,
        }[str(request.url)]
        return httpx.Response(200, json={"list": [{**item, "internal": "private-credential"}]})

    with mock_sohri(handler) as client:
        response = client.get("/api/sohri/options")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"scenarios": [scenario], "voices": [voice]}


def test_reject_missing_or_invalid_offer_without_calling_provider(monkeypatch):
    monkeypatch.setenv("SOHRI_API_KEY", "private-credential")
    with mock_sohri(lambda _: pytest.fail("unexpected upstream call")) as client:
        assert client.post("/api/sohri/connect", headers=SDP, content=b"  ").status_code == 400
        assert client.post("/api/sohri/connect", json={"sdp": "offer"}).status_code == 415


@pytest.mark.parametrize("status", [400, 401, 502, 504])
def test_sohri_errors_are_sanitized(monkeypatch, status):
    monkeypatch.setenv("SOHRI_API_KEY", "private-credential")

    def handler(request):
        if status == 504:
            raise httpx.ReadTimeout("private-credential")
        return httpx.Response(status, content=b"private-credential " + OFFER)

    with mock_sohri(handler) as client:
        response = client.post("/api/sohri/connect", headers=SDP, content=OFFER)
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert "private-credential" not in response.text
    assert "s=offer" not in response.text


def test_malformed_success_responses_are_not_forwarded(monkeypatch):
    monkeypatch.setenv("SOHRI_API_KEY", "private-credential")

    def handler(request):
        status = 201 if request.method == "POST" else 200
        return httpx.Response(status, json={"error": "private-credential"})

    with mock_sohri(handler) as client:
        for response in (
            client.get("/api/sohri/options"),
            client.post("/api/sohri/connect", headers=SDP, content=OFFER),
        ):
            assert response.status_code == 502
            assert "private-credential" not in response.text
