"""Dependency-free turn-taking policy for Aqlyra's LiveKit voice worker.

Keeping policy data separate from the optional LiveKit runtime package lets
the standard backend test suite validate interruption behavior without
installing or importing the separately deployed voice-worker extras.
"""
from typing import Any


def voice_turn_handling_options() -> dict[str, Any]:
    return {
        "turn_detection": "vad",
        "interruption": {
            "enabled": True,
            "mode": "vad",
            "min_duration": 0.3,
            "min_words": 1,
            "false_interruption_timeout": 1.5,
            "resume_false_interruption": True,
        },
        # Chat execution persists turns and memory; speculative runs stay
        # disabled until those side effects are idempotent.
        "preemptive_generation": {
            "enabled": False,
        },
    }
