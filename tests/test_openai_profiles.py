from fastapi.testclient import TestClient
import pytest

from app.main import app, build_realtime_secret_body, get_runtime_config


@pytest.mark.parametrize("profile, eagerness, automatic", [
    ("auto", "auto", True), ("low", "low", True),
    ("adaptive", "auto", False), ("adaptive_low", "low", False), ("adaptive_high", "high", False),
])
def test_browser_profiles_only_change_turn_detection(profile, eagerness, automatic):
    config = get_runtime_config()
    body = build_realtime_secret_body(config, profile)
    default = build_realtime_secret_body(config)
    vad = body["session"]["audio"]["input"].pop("turn_detection")
    assert vad == {"type": "semantic_vad", "eagerness": eagerness,
                   "interrupt_response": automatic, "create_response": automatic}
    assert default["session"]["audio"]["input"].pop("turn_detection")["create_response"]
    assert body == default


def test_unsupported_profile_never_issues_a_secret():
    with TestClient(app) as client:
        assert client.post("/api/openai/realtime-token?profile=unknown").status_code == 422


def test_short_silence_only_changes_vad_and_leaves_response_control_to_browser():
    config = get_runtime_config()
    body = build_realtime_secret_body(config, "adaptive_server")
    original = build_realtime_secret_body(config, "adaptive")
    original["session"]["audio"]["input"]["turn_detection"] = {
        "type": "server_vad", "threshold": 0.45, "silence_duration_ms": 120,
        "prefix_padding_ms": 300, "interrupt_response": False, "create_response": False,
    }
    assert body == original
