"""Mode 04's PCMU speech timing and Korean turn rules, paired with openai-turns.js."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


# One G.711 mu-law code expands to one signed 16-bit sample. The sign bit
# drops out when calculating power. No audio history is needed.
def _power(code: int) -> float:
    value = (~code) & 0x7f
    amplitude = ((132 + ((value & 15) << 3)) << (value >> 4)) - 132
    return (amplitude / 32768) ** 2


_POWER = tuple(map(_power, range(256)))
_ACK = re.compile(
    r"(?:네|넵|예|응|음|어|아|으응|맞아(?:요)?|그래(?:요)?|그렇지(?:요)?|그렇군요|그렇구나|"
    r"그럼요|그쵸|그죠|아하|알겠어요){1,3}"
)
_ENGLISH_ACK = re.compile(r"(?:(?:yeah|yes|uh-huh)[\s,.!]*){1,3}", re.I)
_ENDING = re.compile(r"[요죠다네까군어지야래해임음?？][.!,…\s]*$")


def is_acknowledgement(text: str) -> bool:
    if "?" in text or "？" in text:
        return False
    if _ENGLISH_ACK.fullmatch(text.strip()):
        return True
    words = "".join(c for c in unicodedata.normalize("NFC", text)
                    if not c.isspace() and not unicodedata.category(c).startswith("P"))
    return bool(_ACK.fullmatch(words))


class VoiceActivity:
    """Follow the incoming 8 kHz media clock, even when packets arrive in bursts."""

    def __init__(self) -> None:
        self.first: int | None = None
        self.last: int | None = None
        self.last_at: float | None = None
        self.strong_start: int | None = None
        self.strong_samples = 0

    def observe(self, audio: bytes, timestamp: int, now: float) -> bool:
        sustained = False
        for offset in range(0, len(audio), 160):
            frame = audio[offset:offset + 160]
            power = sum(_POWER[x] for x in frame) / len(frame)
            if power <= 0.0000631:  # -42 dBFS
                continue
            at = timestamp + offset // 8
            if self.last is None or at < self.last or at - self.last > 200:
                self.first = at
                self.strong_start = None
                self.strong_samples = 0
            self.last = at
            self.last_at = now - (len(audio) - offset - len(frame)) / 8000
            if power >= 0.001:  # -30 dBFS
                if self.strong_start is None:
                    self.strong_start = at
                self.strong_samples += len(frame)
                if self.strong_samples >= 1600 and at - self.strong_start >= 460:
                    sustained = True
            if self.first is not None and at - self.first >= 620:
                sustained = True
        return sustained

    def span_ms(self) -> int:
        if self.first is None or self.last is None:
            return 0
        return self.last - self.first


@dataclass
class PhoneTurn:
    item_id: str
    started: float
    overlap: bool
    resumed: bool = False
    cut: bool = False
    committed: bool = False
    transcript: str | None = None
    last_voice: float | None = None
    stopped: float | None = None
    audio_start_ms: int | None = None
    duration_ms: int | None = None
    onset: float | None = None
    waited_for_vad: bool = False

    def decision(self, now: float) -> tuple[str, float]:
        """Return the next action and, for a hold, the time left in seconds."""
        assert self.last_voice is not None and self.stopped is not None
        duration = self.duration_ms
        if duration is None:
            duration = round((self.last_voice - self.started) * 1000) + 250
        if self.cut or (not self.overlap and (self.resumed or duration < 700)):
            return "respond", 0
        if self.transcript is None:
            return "wait", max(0, self.stopped + 1.25 - now)
        if self.overlap:
            if is_acknowledgement(self.transcript):
                return "ignore", 0
            return "respond", 0
        # Leave room for a second phrase. A new VAD start cancels the timer.
        remaining = self.last_voice + 2.6 - now
        if remaining > 0 and not _ENDING.search(self.transcript.strip()):
            return "wait", remaining
        return "respond", 0
