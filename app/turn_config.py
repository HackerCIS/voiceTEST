"""Turn detection shared by the 02 browser and 04 phone transports."""

from typing import Literal

PhoneProfile = Literal["adaptive_server", "legacy"]


def short_silence_vad() -> dict:
    # The app, rather than speech_started, decides when to stop and respond.
    return {
        "type": "server_vad", "silence_duration_ms": 120,
        "prefix_padding_ms": 300, "threshold": 0.45,
        "create_response": False, "interrupt_response": False,
    }
