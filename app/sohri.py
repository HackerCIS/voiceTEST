"""MAGO Sohri Realtime signaling and Korean scenario/voice catalogs."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api/sohri")
CALLS_URL = "https://webrtc.magosohri.com/v1/realtime/calls"
API_URL = "https://api.magosohri.com/v1"
NO_STORE = {"Cache-Control": "no-store"}
# Fixed for the life of a call, so MAGO takes them on the SDP URL instead of
# session.update. Omitting both keeps the original half-duplex EPD input.
CONNECT_OPTIONS = {
    "speechInput": {"epd", "conformer"},
    "bargeInEnabled": {"true", "false"},
}


def _api_key() -> str:
    return os.getenv("SOHRI_API_KEY", "").strip()


def health_payload() -> dict[str, Any]:
    configured = bool(_api_key())
    return {
        "configured": configured,
        "missing": [] if configured else ["SOHRI_API_KEY"],
        "model": "Sohri Realtime",
    }


def _error(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail=message, headers=NO_STORE)


async def _request(
    client: httpx.AsyncClient, url: str, *, offer: bytes | None = None
) -> httpx.Response:
    key = _api_key()
    if not key:
        raise _error(503, "서버에 SOHRI_API_KEY를 설정해 주세요.")
    headers = {"Authorization": f"Bearer {key}"}
    try:
        if offer is None:
            headers["Accept-Language"] = "ko"
            response = await client.get(url, headers=headers)
        else:
            headers["Content-Type"] = "application/sdp"
            response = await client.post(url, headers=headers, content=offer)
    except httpx.TimeoutException as exc:
        raise _error(504, "Sohri 요청 시간이 초과됐습니다.") from exc
    except httpx.RequestError as exc:
        raise _error(502, "Sohri 서버에 연결하지 못했습니다.") from exc

    # Never relay upstream error bodies, which may echo credentials or SDP.
    status = response.status_code
    expected_status = 200 if offer is None else 201
    if status != expected_status:
        if status in (401, 403):
            raise _error(status, "Sohri 인증에 실패했습니다. SOHRI_API_KEY를 확인해 주세요.")
        raise _error(status if response.is_error else 502, f"Sohri 요청 실패 (HTTP {status})")
    return response


def _connect_url(request: Request) -> str:
    """Forward only documented options, never an arbitrary client query."""
    query = request.query_params
    for name, value in query.multi_items():
        if value not in CONNECT_OPTIONS.get(name, ()) or len(query.getlist(name)) > 1:
            raise _error(400, "Sohri 음성 입력 설정을 확인해 주세요.")
    if query.get("bargeInEnabled") == "true" and query.get("speechInput") != "conformer":
        raise _error(400, "끼어들기는 Conformer 음성 입력에서만 사용할 수 있습니다.")
    return str(httpx.URL(CALLS_URL, params=dict(query))) if query else CALLS_URL


@router.post("/connect", status_code=201, response_class=Response)
async def connect(request: Request) -> Response:
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type != "application/sdp":
        raise _error(415, "연결 요청의 Content-Type은 application/sdp여야 합니다.")
    offer = await request.body()
    if not offer.strip():
        raise _error(400, "Sohri 연결 요청에 SDP가 비어 있습니다.")
    url = _connect_url(request)
    response = await _request(request.app.state.api_client, url, offer=offer)
    if not response.content.lstrip().startswith(b"v="):
        raise _error(502, "Sohri 연결 응답에 SDP가 없습니다.")
    return Response(
        response.content, status_code=201, media_type="application/sdp", headers=NO_STORE
    )


def _catalog(
    response: httpx.Response, code: str, name: str, extra: str
) -> list[dict[str, str]]:
    try:
        items = response.json()["list"]
        if not isinstance(items, list):
            raise ValueError
        return [
            {code: item[code], name: item[name], extra: item.get(extra) or ""}
            for item in items
            if isinstance(item, dict)
            and isinstance(item.get(code), str)
            and isinstance(item.get(name), str)
            and isinstance(item.get(extra) or "", str)
        ]
    except (ValueError, KeyError, TypeError) as exc:
        raise _error(502, "Sohri 시나리오 또는 음색 목록을 읽지 못했습니다.") from exc


@router.get("/options")
async def options(request: Request) -> JSONResponse:
    client = request.app.state.api_client
    scenarios, voices = await asyncio.gather(
        _request(client, f"{API_URL}/scenario-templates?page=1&size=100"),
        _request(client, f"{API_URL}/voice-presets"),
    )
    return JSONResponse(
        {
            "scenarios": _catalog(scenarios, "slug", "name", "description"),
            "voices": _catalog(voices, "presetCode", "presetName", "gender"),
        },
        headers=NO_STORE,
    )
