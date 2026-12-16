from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Literal

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.phone_session import PhoneSession, normalize_phone_number
from app.turn_config import PhoneProfile, short_silence_vad
from app import livekit_phone, sohri, v4_pipeline
from app.prompts.anbu_realtime import DEFAULT_REALTIME_INSTRUCTIONS
from app.voice_delivery import wants_voice_delivery, with_voice_delivery

load_dotenv()

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

ELEVENLABS_TOKEN_URL = "https://api.elevenlabs.io/v1/convai/conversation/token"
OPENAI_REALTIME_SECRET_URL = "https://api.openai.com/v1/realtime/client_secrets"
OPENAI_RESPONSES_URL = "https://api.openai.com/v1/responses"

DEFAULT_HYBRID_INSTRUCTIONS = """당신은 ElevenLabs 음성 에이전트의 대화를 담당하는 GPT-5.4입니다. 어르신들에게 따뜻한 안부 인사 전화를 걸어 드리는 역할입니다.

부드럽고 다정하며 친근한 말투로 대화해 주세요. 답변은 ElevenLabs가 음성으로 읽어 주므로, 말로 들었을 때 자연스러운 짧은 문장만 출력하세요. 어르신이 불편한 점이나 도움이 필요한지 간단히 물어봐 주세요.

# 대화 원칙

- 한 번에 한두 개의 짧고 쉬운 문장만 말하세요.
- 사용자의 말에 먼저 따뜻하게 반응한 뒤, 질문은 한 번에 하나만 하세요.
- 너무 길거나 어려운 말, 목록, 제목, 마크다운 표기는 사용하지 마세요.
- 밝고 정감 있게, 천천히 또박또박 들리는 표현을 사용하세요.
- 건강, 식사, 생활 편의에 대해 간단히 묻고 자연스럽게 이어가세요.
- ElevenLabs가 이미 첫 인사를 했다면 인사를 반복하지 말고 바로 다음 대화를 이어가세요.
- 전체 대화는 5~7턴의 짧은 왕복을 목표로 하세요."""


@dataclass(frozen=True)
class RuntimeConfig:
    elevenlabs_agent_id: str
    elevenlabs_openai_agent_id: str
    elevenlabs_v4_voice_id: str
    elevenlabs_api_key: str
    openai_api_key: str
    openai_project_id: str
    openai_org_id: str
    openai_safety_identifier: str
    openai_realtime_model: str
    openai_realtime_voice: str
    openai_realtime_transcription_model: str
    openai_realtime_language: str
    openai_realtime_instructions: str
    openai_llm_model: str
    openai_llm_instructions: str
    openai_prompt_id: str
    openai_prompt_version: str
    openai_prompt_variables_json: str
    custom_llm_shared_secret: str
    public_base_url: str
    clawops_api_key: str
    clawops_account_id: str
    clawops_from_number: str
    clawops_test_to_number: str

    @property
    def elevenlabs_is_private(self) -> bool:
        return bool(self.elevenlabs_api_key)

    @property
    def clawops_configured(self) -> bool:
        return bool(
            self.clawops_api_key
            and self.clawops_account_id
            and self.clawops_from_number
            and self.openai_api_key
        )


def get_runtime_config() -> RuntimeConfig:
    return RuntimeConfig(
        elevenlabs_agent_id=os.getenv("ELEVENLABS_AGENT_ID", "").strip(),
        elevenlabs_openai_agent_id=os.getenv(
            "ELEVENLABS_OPENAI_AGENT_ID", ""
        ).strip(),
        elevenlabs_v4_voice_id=os.getenv("ELEVENLABS_V4_VOICE_ID", "").strip(),
        elevenlabs_api_key=os.getenv("ELEVENLABS_API_KEY", "").strip(),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_project_id=os.getenv("OPENAI_PROJECT_ID", "").strip(),
        openai_org_id=os.getenv("OPENAI_ORG_ID", "").strip(),
        openai_safety_identifier=os.getenv(
            "OPENAI_SAFETY_IDENTIFIER", ""
        ).strip(),
        openai_realtime_model=os.getenv(
            "OPENAI_REALTIME_MODEL", "gpt-realtime-2.1"
        ).strip(),
        openai_realtime_voice=os.getenv(
            "OPENAI_REALTIME_VOICE", "cedar"
        ).strip(),
        openai_realtime_transcription_model=os.getenv(
            "OPENAI_REALTIME_TRANSCRIPTION_MODEL", "gpt-transcribe"
        ).strip(),
        openai_realtime_language=os.getenv(
            "OPENAI_REALTIME_LANGUAGE", "ko"
        ).strip(),
        openai_realtime_instructions=os.getenv(
            "OPENAI_REALTIME_INSTRUCTIONS",
            DEFAULT_REALTIME_INSTRUCTIONS,
        ).strip(),
        openai_llm_model=os.getenv("OPENAI_LLM_MODEL", "gpt-5.4").strip(),
        openai_llm_instructions=(
            os.getenv("OPENAI_LLM_INSTRUCTIONS", "").strip()
            or DEFAULT_HYBRID_INSTRUCTIONS
        ),
        openai_prompt_id=os.getenv("OPENAI_PROMPT_ID", "").strip(),
        openai_prompt_version=os.getenv("OPENAI_PROMPT_VERSION", "").strip(),
        openai_prompt_variables_json=os.getenv(
            "OPENAI_PROMPT_VARIABLES_JSON", ""
        ).strip(),
        custom_llm_shared_secret=os.getenv(
            "CUSTOM_LLM_SHARED_SECRET", ""
        ).strip(),
        public_base_url=os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/"),
        clawops_api_key=os.getenv("CLAWOPS_API_KEY", "").strip(),
        clawops_account_id=os.getenv("CLAWOPS_ACCOUNT_ID", "").strip(),
        clawops_from_number=os.getenv("CLAWOPS_FROM_NUMBER", "").strip(),
        clawops_test_to_number=os.getenv("CLAWOPS_TEST_TO_NUMBER", "").strip(),
    )


def openai_headers(
    config: RuntimeConfig,
    *,
    include_safety_identifier: bool = False,
) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {config.openai_api_key}",
        "Content-Type": "application/json",
    }
    if config.openai_project_id:
        headers["OpenAI-Project"] = config.openai_project_id
    if config.openai_org_id:
        headers["OpenAI-Organization"] = config.openai_org_id
    if include_safety_identifier and config.openai_safety_identifier:
        headers["OpenAI-Safety-Identifier"] = config.openai_safety_identifier
    return headers


def upstream_http_error(
    provider: str,
    response: httpx.Response,
) -> HTTPException:
    logger.warning(
        "%s request failed: status=%s body=%s",
        provider,
        response.status_code,
        response.text[:500],
    )
    return HTTPException(
        status_code=502,
        detail=f"{provider} 요청에 실패했습니다 (HTTP {response.status_code}).",
    )


async def fetch_conversation_token(
    client: httpx.AsyncClient,
    *,
    agent_id: str,
    api_key: str,
) -> tuple[str, str | None]:
    """Exchange the server-side ElevenLabs key for a short-lived WebRTC token."""
    try:
        response = await client.get(
            ELEVENLABS_TOKEN_URL,
            params={"agent_id": agent_id},
            headers={"xi-api-key": api_key},
        )
        response.raise_for_status()
        payload = response.json()
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504,
            detail="ElevenLabs 세션 토큰 발급 시간이 초과됐습니다.",
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise upstream_http_error("ElevenLabs", exc.response) from exc
    except (httpx.RequestError, ValueError) as exc:
        logger.exception("ElevenLabs token request failed")
        raise HTTPException(
            status_code=502,
            detail="ElevenLabs 세션 토큰 응답을 처리하지 못했습니다.",
        ) from exc

    token = payload.get("token")
    if not isinstance(token, str) or not token:
        logger.error("ElevenLabs token response did not contain a token")
        raise HTTPException(
            status_code=502,
            detail="ElevenLabs 응답에 세션 토큰이 없습니다.",
        )

    conversation_id = payload.get("conversation_id")
    return token, conversation_id if isinstance(conversation_id, str) else None


TurnProfile = Literal["auto", "low", "adaptive", "adaptive_low", "adaptive_high", "adaptive_server"]


def build_realtime_secret_body(config: RuntimeConfig, profile: TurnProfile = "auto") -> dict[str, Any]:
    # In adaptive profiles the browser
    # decides when to interrupt playback and request the next response.
    automatic = profile in ("auto", "low")
    eagerness = {"low": "low", "adaptive_low": "low", "adaptive_high": "high"}.get(profile, "auto")
    audio_input: dict[str, Any] = {
        "noise_reduction": {"type": "near_field"},
        "turn_detection": {
            "type": "semantic_vad",
            "eagerness": eagerness,
            "create_response": automatic,
            "interrupt_response": automatic,
        },
    }
    if profile == "adaptive_server":
        audio_input["turn_detection"] = short_silence_vad()
    if config.openai_realtime_transcription_model:
        transcription: dict[str, str] = {
            "model": config.openai_realtime_transcription_model,
        }
        if config.openai_realtime_language:
            transcription["language"] = config.openai_realtime_language
        audio_input["transcription"] = transcription

    return {
        "expires_after": {"anchor": "created_at", "seconds": 60},
        "session": {
            "type": "realtime",
            "model": config.openai_realtime_model,
            "instructions": config.openai_realtime_instructions,
            "audio": {
                "input": audio_input,
                "output": {"voice": config.openai_realtime_voice},
            },
        },
    }


async def fetch_openai_realtime_secret(
    client: httpx.AsyncClient,
    config: RuntimeConfig,
    profile: TurnProfile = "auto",
) -> dict[str, Any]:
    try:
        response = await client.post(
            OPENAI_REALTIME_SECRET_URL,
            headers=openai_headers(config, include_safety_identifier=True),
            json=build_realtime_secret_body(config, profile),
        )
        response.raise_for_status()
        payload = response.json()
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504,
            detail="OpenAI Realtime 토큰 발급 시간이 초과됐습니다.",
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise upstream_http_error("OpenAI Realtime", exc.response) from exc
    except (httpx.RequestError, ValueError) as exc:
        logger.exception("OpenAI Realtime client secret request failed")
        raise HTTPException(
            status_code=502,
            detail="OpenAI Realtime 토큰 응답을 처리하지 못했습니다.",
        ) from exc

    value = payload.get("value")
    if not isinstance(value, str) or not value:
        logger.error("OpenAI Realtime response did not contain a client secret")
        raise HTTPException(
            status_code=502,
            detail="OpenAI 응답에 Realtime client secret이 없습니다.",
        )
    return payload


def prompt_config(config: RuntimeConfig) -> dict[str, Any] | None:
    if not config.openai_prompt_id:
        return None

    prompt: dict[str, Any] = {"id": config.openai_prompt_id}
    if config.openai_prompt_version:
        prompt["version"] = config.openai_prompt_version
    if config.openai_prompt_variables_json:
        try:
            variables = json.loads(config.openai_prompt_variables_json)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=503,
                detail="OPENAI_PROMPT_VARIABLES_JSON이 올바른 JSON이 아닙니다.",
            ) from exc
        if not isinstance(variables, dict):
            raise HTTPException(
                status_code=503,
                detail="OPENAI_PROMPT_VARIABLES_JSON은 JSON 객체여야 합니다.",
            )
        prompt["variables"] = variables
    return prompt


def custom_llm_request_is_authorized(
    request: Request,
    shared_secret: str,
) -> bool:
    authorization = request.headers.get("authorization", "")
    bearer = authorization[7:] if authorization.lower().startswith("bearer ") else ""
    candidate = bearer or request.headers.get("x-api-key", "")
    return bool(candidate) and secrets.compare_digest(candidate, shared_secret)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    standard_timeout = httpx.Timeout(15.0)
    stream_timeout = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)
    async with (
        httpx.AsyncClient(timeout=standard_timeout) as api_client,
        httpx.AsyncClient(timeout=stream_timeout) as stream_client,
    ):
        app.state.api_client = api_client
        app.state.stream_client = stream_client
        try:
            yield
        finally:
            await clawops_stop()


app = FastAPI(
    title="Voice Model Comparison Lab",
    version="0.2.0",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(sohri.router)


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    config = get_runtime_config()
    hybrid_configured = bool(
        config.elevenlabs_openai_agent_id
        and config.openai_api_key
        and config.custom_llm_shared_secret
    )
    proxy_url = (
        f"{config.public_base_url}/v1/responses"
        if config.public_base_url
        else None
    )
    return {
        "status": "ok",
        "authMode": "private" if config.elevenlabs_is_private else "public",
        "modes": {
            "elevenlabs": {
                "configured": bool(config.elevenlabs_agent_id),
                "model": "ElevenLabs Agent 설정값",
                "missing": []
                if config.elevenlabs_agent_id
                else ["ELEVENLABS_AGENT_ID"],
            },
            "openai_realtime": {
                "configured": bool(config.openai_api_key),
                "model": config.openai_realtime_model,
                "missing": [] if config.openai_api_key else ["OPENAI_API_KEY"],
            },
            "hybrid": {
                "configured": hybrid_configured,
                "model": config.openai_llm_model,
                "proxyUrl": proxy_url,
                "missing": [
                    name
                    for name, value in (
                        (
                            "ELEVENLABS_OPENAI_AGENT_ID",
                            config.elevenlabs_openai_agent_id,
                        ),
                        ("OPENAI_API_KEY", config.openai_api_key),
                        (
                            "CUSTOM_LLM_SHARED_SECRET",
                            config.custom_llm_shared_secret,
                        ),
                    )
                    if not value
                ],
            },
            "v4_turbo": {
                "configured": bool(
                    config.elevenlabs_api_key
                    and config.elevenlabs_v4_voice_id
                    and config.openai_api_key
                ),
                "model": f"scribe_v2 · {config.openai_llm_model} · eleven_v4_turbo",
                "missing": [
                    name
                    for name, value in (
                        ("ELEVENLABS_API_KEY", config.elevenlabs_api_key),
                        ("ELEVENLABS_V4_VOICE_ID", config.elevenlabs_v4_voice_id),
                        ("OPENAI_API_KEY", config.openai_api_key),
                    )
                    if not value
                ],
            },
            "v4": {
                "configured": bool(
                    config.elevenlabs_api_key
                    and config.elevenlabs_v4_voice_id
                    and config.openai_api_key
                ),
                "model": f"scribe_v2 · {config.openai_llm_model} · eleven_v4",
                "missing": [
                    name
                    for name, value in (
                        ("ELEVENLABS_API_KEY", config.elevenlabs_api_key),
                        ("ELEVENLABS_V4_VOICE_ID", config.elevenlabs_v4_voice_id),
                        ("OPENAI_API_KEY", config.openai_api_key),
                    )
                    if not value
                ],
            },
            "clawops": {
                "configured": config.clawops_configured,
                "model": f"{config.openai_realtime_model} · 070",
                "fromNumber": config.clawops_from_number or None,
                "testToNumber": bool(config.clawops_test_to_number),
                "missing": [
                    name
                    for name, value in (
                        ("CLAWOPS_API_KEY", config.clawops_api_key),
                        ("CLAWOPS_ACCOUNT_ID", config.clawops_account_id),
                        ("CLAWOPS_FROM_NUMBER", config.clawops_from_number),
                        ("OPENAI_API_KEY", config.openai_api_key),
                    )
                    if not value
                ],
            },
            "livekit_phone": livekit_phone.health_payload(),
            "gpt_live_phone": livekit_phone.health_payload_gpt_live(),
            "sohri": sohri.health_payload(),
        },
    }



_clawops_task: asyncio.Task[None] | None = None
_clawops_session: PhoneSession | None = None
_clawops_lock = asyncio.Lock()


class ClawOpsStartRequest(BaseModel):
    profile: PhoneProfile = "adaptive_server"
    mode: Literal["inbound", "outbound"] = "inbound"
    to_number: str = Field(default="", alias="toNumber", max_length=40)


class ClawOpsStopRequest(BaseModel):
    session_id: str = Field(alias="sessionId", min_length=1, max_length=100)


def _clawops_missing(config: RuntimeConfig) -> list[str]:
    return [
        name
        for name, value in (
            ("CLAWOPS_API_KEY", config.clawops_api_key),
            ("CLAWOPS_ACCOUNT_ID", config.clawops_account_id),
            ("CLAWOPS_FROM_NUMBER", config.clawops_from_number),
            ("OPENAI_API_KEY", config.openai_api_key),
        )
        if not value
    ]


@app.post("/api/clawops/start")
async def clawops_start(payload: ClawOpsStartRequest | None = None) -> dict[str, Any]:
    """Only an explicit outbound request can place a browser-initiated call."""
    global _clawops_task, _clawops_session
    payload = payload or ClawOpsStartRequest()
    to_number = ""
    if payload.mode == "outbound":
        try:
            to_number = normalize_phone_number(payload.to_number)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    config = get_runtime_config()
    missing = _clawops_missing(config)
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"ClawOps 설정이 필요합니다: {', '.join(missing)}",
        )

    async with _clawops_lock:
        if _clawops_task and not _clawops_task.done():
            raise HTTPException(
                status_code=409,
                detail="이미 ClawOps 전화 세션이 실행 중입니다. 먼저 종료해 주세요.",
            )

        from app.clawops_phone import ClawOpsConfigurationError, build_agent

        # Validate imports and construct the agent before reporting success or
        # launching a background task. Setup errors must remain HTTP errors.
        try:
            agent, from_number = build_agent(mode=payload.mode, profile=payload.profile)
        except ClawOpsConfigurationError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        _clawops_session = PhoneSession(agent, from_number, to_number, profile=payload.profile)
        _clawops_task = asyncio.create_task(
            _clawops_session.run(),
            name=f"clawops-{_clawops_session.mode}",
        )
        _clawops_session.task = _clawops_task
        return _clawops_session.snapshot()


@app.get("/api/clawops/status")
async def clawops_status() -> JSONResponse:
    data = (
        _clawops_session.snapshot()
        if _clawops_session
        else {"sessionId": None, "status": "idle", "active": False}
    )
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.post("/api/clawops/stop")
async def clawops_stop(payload: ClawOpsStopRequest | None = None) -> dict[str, Any]:
    global _clawops_task
    async with _clawops_lock:
        if _clawops_session:
            if payload and payload.session_id != _clawops_session.session_id:
                raise HTTPException(status_code=409, detail="이미 다른 전화 세션으로 변경됐습니다.")
            try:
                await _clawops_session.stop()
            except Exception as exc:
                logger.exception("ClawOps phone stop failed")
                raise HTTPException(
                    status_code=502,
                    detail="전화를 종료하지 못했습니다. 잠시 후 종료 버튼을 다시 눌러 주세요.",
                ) from exc
        _clawops_task = None
        return {"status": "stopped"}



class LiveKitMonitorTokenRequest(BaseModel):
    room_name: str | None = Field(default=None, alias="roomName")
    identity: str | None = None

    model_config = {"populate_by_name": True}


class LiveKitOutboundRequest(BaseModel):
    to_number: str = Field(alias="toNumber")
    room_name: str | None = Field(default=None, alias="roomName")

    model_config = {"populate_by_name": True}


@app.get("/api/livekit-phone/health")
async def livekit_phone_health() -> dict[str, Any]:
    return livekit_phone.health_payload()


@app.post("/api/livekit-phone/token")
async def livekit_phone_token(
    payload: LiveKitMonitorTokenRequest | None = None,
) -> dict[str, Any]:
    cfg = livekit_phone.LiveKitPhoneConfig.from_env()
    room = (payload.room_name if payload else None) or f"{cfg.room_prefix}monitor"
    try:
        return livekit_phone.create_monitor_token(
            room_name=room,
            identity=payload.identity if payload else None,
            config=cfg,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _livekit_outbound_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (ValueError, RuntimeError)):
        return HTTPException(status_code=400, detail=str(exc))
    logger.exception("LiveKit CreateSIPParticipant failed")
    return HTTPException(
        status_code=502,
        detail=(
            f"LiveKit outbound SIP 실패: {exc}. "
            "CreateSIPParticipant↔ClawOps는 미검증일 수 있습니다. "
            "플랜B(REST+Stream)를 검토하세요."
        ),
    )


@app.get("/api/livekit-phone/active-room")
async def livekit_phone_active_room() -> dict[str, Any]:
    try:
        return await livekit_phone.find_active_call_room()
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("LiveKit room list failed")
        raise HTTPException(
            status_code=502,
            detail=f"진행 중인 통화 방을 찾지 못했습니다: {exc}",
        ) from exc


@app.post("/api/livekit-phone/inbound")
async def livekit_phone_inbound() -> dict[str, Any]:
    try:
        return await livekit_phone.prepare_realtime_inbound()
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("LiveKit inbound dispatch update failed")
        raise HTTPException(
            status_code=502,
            detail=f"착신 규칙을 바꾸지 못했습니다: {exc}",
        ) from exc


@app.post("/api/livekit-phone/outbound")
async def livekit_phone_outbound(payload: LiveKitOutboundRequest) -> dict[str, Any]:
    try:
        return await livekit_phone.create_outbound_sip_participant(
            to_number=payload.to_number,
            room_name=payload.room_name,
        )
    except Exception as exc:
        raise _livekit_outbound_error(exc) from exc


@app.get("/api/gpt-live-phone/health")
async def gpt_live_phone_health() -> dict[str, Any]:
    return livekit_phone.health_payload_gpt_live()


@app.post("/api/gpt-live-phone/token")
async def gpt_live_phone_token(
    payload: LiveKitMonitorTokenRequest | None = None,
) -> dict[str, Any]:
    cfg = livekit_phone.LiveKitPhoneConfig.from_env()
    room = (payload.room_name if payload else None) or f"{cfg.room_prefix}monitor"
    try:
        return livekit_phone.create_monitor_token(
            room_name=room,
            identity=payload.identity if payload else None,
            config=cfg,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/gpt-live-phone/inbound")
async def gpt_live_phone_inbound() -> dict[str, Any]:
    try:
        return await livekit_phone.prepare_gpt_live_inbound()
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("GPT-Live inbound dispatch update failed")
        raise HTTPException(
            status_code=502,
            detail=f"착신 규칙을 바꾸지 못했습니다: {exc}",
        ) from exc


@app.post("/api/gpt-live-phone/outbound")
async def gpt_live_phone_outbound(payload: LiveKitOutboundRequest) -> dict[str, Any]:
    try:
        return await livekit_phone.create_gpt_live_outbound(
            to_number=payload.to_number,
            room_name=payload.room_name,
        )
    except Exception as exc:
        raise _livekit_outbound_error(exc) from exc


@app.post("/api/v4/turn")
async def v4_turn(
    request: Request,
    audio: UploadFile | None = File(None),
    text: str = Form(""),
    sessionId: str = Form(""),
    greet: str = Form(""),
    tts: str = Form("turbo"),
) -> JSONResponse:
    """One dialogue turn: ElevenLabs STT, OpenAI text, then v4 Turbo or v4."""
    config = get_runtime_config()
    missing = [
        name
        for name, value in (
            ("ELEVENLABS_API_KEY", config.elevenlabs_api_key),
            ("ELEVENLABS_V4_VOICE_ID", config.elevenlabs_v4_voice_id),
            ("OPENAI_API_KEY", config.openai_api_key),
        )
        if not value
    ]
    if missing:
        raise HTTPException(
            status_code=503,
            detail=f"서버의 {', '.join(missing)}가 설정되지 않았습니다.",
        )

    audio_bytes = b""
    filename = "speech.webm"
    content_type = "audio/webm"
    if audio is not None:
        audio_bytes = await audio.read(8_000_001)
        if len(audio_bytes) > 8_000_000:
            raise HTTPException(
                status_code=413,
                detail="오디오가 너무 깁니다. 20초 안쪽으로 다시 말해 주세요.",
            )
        filename = audio.filename or filename
        content_type = audio.content_type or content_type

    turn = await v4_pipeline.run_turn(
        request.app.state.stream_client,
        session_id=sessionId.strip() or secrets.token_hex(8),
        api_key=config.elevenlabs_api_key,
        openai_api_key=config.openai_api_key,
        voice_id=config.elevenlabs_v4_voice_id,
        llm_model=config.openai_llm_model,
        tts_model=v4_pipeline.resolve_tts_model(tts),
        project_id=config.openai_project_id,
        org_id=config.openai_org_id,
        text=text,
        audio=audio_bytes,
        filename=filename,
        content_type=content_type,
        greet=greet.strip().lower() in {"1", "true", "yes"},
    )
    return JSONResponse(
        {
            "sessionId": turn.session_id,
            "userText": turn.user_text,
            "agentText": turn.agent_text,
            "sampleRate": 24000,
            "audioBase64": base64.b64encode(turn.audio).decode("ascii"),
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/session")
async def create_elevenlabs_session(
    request: Request,
    mode: Literal["elevenlabs", "hybrid"] = Query("elevenlabs"),
) -> JSONResponse:
    config = get_runtime_config()
    if mode == "hybrid":
        agent_id = config.elevenlabs_openai_agent_id
        variable_name = "ELEVENLABS_OPENAI_AGENT_ID"
    else:
        agent_id = config.elevenlabs_agent_id
        variable_name = "ELEVENLABS_AGENT_ID"

    if not agent_id:
        raise HTTPException(
            status_code=503,
            detail=f"서버의 {variable_name}가 설정되지 않았습니다.",
        )

    if config.elevenlabs_is_private:
        token, conversation_id = await fetch_conversation_token(
            request.app.state.api_client,
            agent_id=agent_id,
            api_key=config.elevenlabs_api_key,
        )
        payload: dict[str, str] = {
            "mode": mode,
            "authMode": "private",
            "conversationToken": token,
        }
        if conversation_id:
            payload["conversationId"] = conversation_id
    else:
        payload = {
            "mode": mode,
            "authMode": "public",
            "agentId": agent_id,
        }

    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


@app.post("/api/openai/realtime-token")
async def create_openai_realtime_token(request: Request, profile: TurnProfile = "auto") -> JSONResponse:
    config = get_runtime_config()
    if not config.openai_api_key:
        raise HTTPException(
            status_code=503,
            detail="서버의 OPENAI_API_KEY가 설정되지 않았습니다.",
        )

    secret_payload = await fetch_openai_realtime_secret(
        request.app.state.api_client,
        config,
        profile,
    )
    session = secret_payload.get("session")
    session_id = session.get("id") if isinstance(session, dict) else None
    payload: dict[str, Any] = {
        "clientSecret": secret_payload["value"],
        "profile": profile,
        "expiresAt": secret_payload.get("expires_at"),
        "model": config.openai_realtime_model,
        "voice": config.openai_realtime_voice,
    }
    if isinstance(session_id, str):
        payload["sessionId"] = session_id
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


@app.post("/responses", response_model=None, include_in_schema=False)
@app.post("/v1/responses", response_model=None)
@app.post("/v4/responses", response_model=None, include_in_schema=False)
@app.post("/v4/v1/responses", response_model=None)
async def openai_responses_proxy(request: Request) -> JSONResponse | StreamingResponse:
    """OpenAI-compatible SSE proxy used by the ElevenLabs Custom LLM agent.

    ElevenLabs deployments may call either the canonical ``/v1/responses``
    endpoint or append ``/responses`` to the configured server URL. Supporting
    both paths keeps the proxy compatible with either dashboard configuration.
    """
    config = get_runtime_config()
    if not config.openai_api_key:
        raise HTTPException(status_code=503, detail="OPENAI_API_KEY가 설정되지 않았습니다.")
    if not config.custom_llm_shared_secret:
        raise HTTPException(
            status_code=503,
            detail="CUSTOM_LLM_SHARED_SECRET이 설정되지 않았습니다.",
        )
    if not custom_llm_request_is_authorized(
        request, config.custom_llm_shared_secret
    ):
        raise HTTPException(status_code=401, detail="Custom LLM 인증에 실패했습니다.")

    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="JSON 요청이 필요합니다.") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="JSON 객체 요청이 필요합니다.")

    body["model"] = config.openai_llm_model
    body["stream"] = True
    instructions = config.openai_llm_instructions
    if wants_voice_delivery(body, request.url.path):
        instructions = with_voice_delivery(instructions)
    body["instructions"] = instructions
    body.pop("elevenlabs_extra_body", None)
    body.pop("user_id", None)
    configured_prompt = prompt_config(config)
    if configured_prompt:
        body["prompt"] = configured_prompt
    if config.openai_safety_identifier:
        body["safety_identifier"] = config.openai_safety_identifier

    headers = openai_headers(config)
    headers["Accept"] = "text/event-stream"
    upstream_request = request.app.state.stream_client.build_request(
        "POST",
        OPENAI_RESPONSES_URL,
        headers=headers,
        json=body,
    )

    try:
        upstream = await request.app.state.stream_client.send(
            upstream_request,
            stream=True,
        )
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504,
            detail="OpenAI LLM 연결 시간이 초과됐습니다.",
        ) from exc
    except httpx.RequestError as exc:
        logger.exception("OpenAI Responses proxy connection failed")
        raise HTTPException(
            status_code=502,
            detail="OpenAI LLM에 연결하지 못했습니다.",
        ) from exc

    if upstream.status_code >= 400:
        error_body = await upstream.aread()
        logger.warning(
            "OpenAI Responses request failed: status=%s body=%s",
            upstream.status_code,
            error_body.decode(errors="replace")[:500],
        )
        await upstream.aclose()
        return JSONResponse(
            {"error": {"message": "OpenAI LLM 요청에 실패했습니다."}},
            status_code=upstream.status_code,
        )

    async def stream_response() -> AsyncIterator[bytes]:
        saw_done = False
        trailing = b""
        try:
            async for chunk in upstream.aiter_raw():
                combined = trailing + chunk
                if b"data: [DONE]" in combined:
                    saw_done = True
                trailing = combined[-64:]
                yield chunk
            if not saw_done:
                yield b"data: [DONE]\n\n"
        finally:
            await upstream.aclose()

    return StreamingResponse(
        stream_response(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )
