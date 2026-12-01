"""LiveKit turn-taking policy for Aqlyra's voice worker.

Keep this module side-effect free so its behavior can be contract-tested
without importing the worker's environment/bootstrap code.
"""
from livekit.agents import TurnHandlingOptions


def voice_turn_handling_options() -> TurnHandlingOptions:
    return TurnHandlingOptions(
        turn_detection="vad",
        interruption={
            "enabled": True,
            "mode": "vad",
            "min_duration": 0.3,
            "min_words": 1,
            "false_interruption_timeout": 1.5,
            "resume_false_interruption": True,
        },
        # The chat executor persists turns and memory; speculative runs are
        # intentionally disabled until those side effects are idempotent.
        preemptive_generation={
            "enabled": False,
        },
    )
