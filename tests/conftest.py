import sys
from pathlib import Path

import pytest

PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from labdefense.ai_assistant import AIAssistant


class FakeChunk:
    def __init__(self, text: str):
        self.text = text


class FakeModels:
    def __init__(self, behavior):
        self.behavior = behavior
        self.calls = []

    def generate_content_stream(self, model, contents, config):
        self.calls.append((model, getattr(config, "thinking_config", None)))
        return self.behavior(model, config, self.calls)


class FakeClient:
    def __init__(self, behavior):
        self.models = FakeModels(behavior)

    def close(self):
        pass


def make_assistant(primary_model: str, behavior, mode: str = "chat", stats=None, auto_rank: bool = True):
    assistant = AIAssistant(
        api_key="test-key",
        model_name=primary_model,
        mode=mode,
        auto_rank_models=auto_rank,
        stats=stats,
    )
    assistant.client = FakeClient(behavior)
    assistant._reset_client = lambda: None
    return assistant
