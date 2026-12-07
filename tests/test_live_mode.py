import asyncio
import time
from types import SimpleNamespace

from google.genai import types
from PyQt5 import QtWidgets

from labdefense.audio_capture import AudioCapture
from labdefense.config import LIVE_MODELS, DEFAULT_CONFIG
from labdefense.live_client import (
    LiveSessionManager,
    build_live_connect_config,
    extract_live_server_events,
    is_transcribe_model,
)
from labdefense.stealth_hud import SettingsDialog, StealthHUD


def test_live_models_and_build_connect_config():
    assert "gemini-3.5-transcribe-live" in LIVE_MODELS
    assert "gemini-3.8-live" in LIVE_MODELS
    assert "gemini-3.8-live-extended-thinking" in LIVE_MODELS
    assert DEFAULT_CONFIG["live_mode_enabled"] is False
    assert DEFAULT_CONFIG["live_model"] == "gemini-3.5-transcribe-live"

    assert is_transcribe_model("gemini-3.5-transcribe-live") is True
    assert is_transcribe_model("gemini-3.8-live") is False

    cfg_transcribe = build_live_connect_config(
        "gemini-3.5-transcribe-live",
        resume_handle="handle-123",
    )
    assert cfg_transcribe.response_modalities == ["TEXT"]
    assert str(cfg_transcribe.input_audio_transcription.mode).upper().endswith("VERBATIM")
    assert cfg_transcribe.session_resumption.handle == "handle-123"

    cfg_direct = build_live_connect_config(
        "gemini-3.8-live",
        system_instruction="Коротко відповідай українською.",
    )
    assert cfg_direct.response_modalities == [types.Modality.AUDIO]
    assert cfg_direct.input_audio_transcription is not None
    assert cfg_direct.output_audio_transcription is not None
    assert cfg_direct.context_window_compression is not None
    assert cfg_direct.system_instruction.parts[0].text == "Коротко відповідай українською."
    assert cfg_direct.thinking_config is None
    assert cfg_direct.realtime_input_config is None

    cfg_think = build_live_connect_config("gemini-3.8-live-extended-thinking")
    assert cfg_think.response_modalities == [types.Modality.AUDIO]
    assert cfg_think.thinking_config is not None
    assert str(cfg_think.thinking_config.thinking_level).lower().endswith("low")
    assert cfg_think.realtime_input_config is None


def test_extract_live_server_events_handles_all_fields():
    msg = SimpleNamespace(
        session_resumption_update=SimpleNamespace(new_handle="h-456", resumable=True),
        go_away=SimpleNamespace(time_left="30s"),
        server_content=SimpleNamespace(
            interim_input_transcription=SimpleNamespace(text="Що таке"),
            input_transcription=SimpleNamespace(text="Що таке МНК?"),
            output_transcription=SimpleNamespace(text="Метод найменших квадратів."),
            interrupted=True,
            turn_complete=True,
            interaction_status="IDLE",
            model_turn=SimpleNamespace(
                parts=[
                    SimpleNamespace(thought=True, text="internal thought"),
                    SimpleNamespace(thought=False, text="fallback text"),
                ]
            ),
        ),
    )

    ev = extract_live_server_events(msg)
    assert ev.new_resume_handle == "h-456"
    assert ev.go_away is True
    assert ev.interim_input_text == "Що таке"
    assert ev.final_input_text == "Що таке МНК?"
    assert ev.output_text == "Метод найменших квадратів."
    assert ev.interrupted is True
    assert ev.turn_complete is True
    assert ev.interaction_status == "IDLE"

    # When output_transcription is absent, non-thought model_turn text parts are extracted
    msg_parts_only = SimpleNamespace(
        server_content=SimpleNamespace(
            output_transcription=None,
            model_turn=SimpleNamespace(
                parts=[
                    SimpleNamespace(thought=True, text="secret"),
                    SimpleNamespace(thought=False, text="Привіт "),
                    SimpleNamespace(thought=False, text="світ"),
                ]
            ),
        )
    )
    ev2 = extract_live_server_events(msg_parts_only)
    assert ev2.output_text == "Привіт світ"


class _FakeLiveSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.sent_inputs = []

    async def send_realtime_input(self, **kwargs):
        self.sent_inputs.append(kwargs)

    async def receive(self):
        for r in self._responses:
            yield r
            await asyncio.sleep(0.01)
        # Keep the simulated WebSocket open until cancelled on stop()
        await asyncio.Event().wait()


class _FakeLiveConnectCtx:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _make_fake_client_factory(session):
    def _factory(_api_key):
        return SimpleNamespace(
            aio=SimpleNamespace(
                live=SimpleNamespace(
                    connect=lambda model, config: _FakeLiveConnectCtx(session)
                )
            )
        )
    return _factory


def test_live_session_manager_hybrid_transcribe_flow():
    responses = [
        SimpleNamespace(
            server_content=SimpleNamespace(
                interim_input_transcription=SimpleNamespace(text="Що таке"),
                input_transcription=None,
                output_transcription=None,
                turn_complete=False,
            )
        ),
        SimpleNamespace(
            server_content=SimpleNamespace(
                interim_input_transcription=None,
                input_transcription=SimpleNamespace(text="Що таке регресія?"),
                output_transcription=None,
                turn_complete=True,
            )
        ),
    ]
    fake_session = _FakeLiveSession(responses)
    interim_calls = []
    final_calls = []

    mgr = LiveSessionManager(
        api_key="test-key",
        model_name="gemini-3.5-transcribe-live",
        on_interim_transcript=interim_calls.append,
        on_final_transcript=final_calls.append,
        client_factory=_make_fake_client_factory(fake_session),
        debounce_seconds=0.05,
    )
    mgr.start()
    time.sleep(0.05)
    mgr.push_pcm_chunk(b"\x01\x02" * 160)
    mgr.end_audio_turn()
    time.sleep(0.18)
    mgr.stop()

    assert any("Що таке" in x for x in interim_calls)
    assert final_calls == ["Що таке регресія?"]
    assert any("audio" in call for call in fake_session.sent_inputs)
    assert any(call.get("audio_stream_end") is True for call in fake_session.sent_inputs)


def test_live_session_manager_direct_live_flow():
    responses = [
        SimpleNamespace(
            server_content=SimpleNamespace(
                input_transcription=SimpleNamespace(text="Поясни МНК"),
                output_transcription=SimpleNamespace(text="Це метод "),
                turn_complete=False,
                interaction_status="IN_PROGRESS",
            )
        ),
        SimpleNamespace(
            server_content=SimpleNamespace(
                input_transcription=None,
                output_transcription=SimpleNamespace(text="мінімізації квадратів похибок."),
                turn_complete=True,
                interaction_status="IDLE",
            )
        ),
    ]
    fake_session = _FakeLiveSession(responses)
    chunks = []
    done = []

    mgr = LiveSessionManager(
        api_key="test-key",
        model_name="gemini-3.8-live-extended-thinking",
        on_live_answer_chunk=chunks.append,
        on_live_answer_done=done.append,
        client_factory=_make_fake_client_factory(fake_session),
    )
    mgr.start()
    time.sleep(0.18)
    mgr.stop()

    assert chunks[-1] == "Це метод мінімізації квадратів похибок."
    assert done == ["Це метод мінімізації квадратів похибок."]


def test_live_session_manager_preserves_output_on_interrupted():
    responses = [
        SimpleNamespace(
            server_content=SimpleNamespace(
                output_transcription=SimpleNamespace(text="Початок відповіді."),
                interrupted=False,
                turn_complete=False,
            )
        ),
        SimpleNamespace(
            server_content=SimpleNamespace(
                output_transcription=None,
                interrupted=True,
                turn_complete=False,
            )
        ),
        SimpleNamespace(
            server_content=SimpleNamespace(
                output_transcription=SimpleNamespace(text="Продовження після паузи."),
                interrupted=False,
                turn_complete=True,
            )
        ),
    ]
    fake_session = _FakeLiveSession(responses)
    done = []

    mgr = LiveSessionManager(
        api_key="test-key",
        model_name="gemini-3.8-live",
        on_live_answer_done=done.append,
        client_factory=_make_fake_client_factory(fake_session),
    )
    mgr.start()
    time.sleep(0.18)
    mgr.stop()

    assert done == ["Початок відповіді.", "Продовження після паузи."]


def test_live_session_manager_skips_audio_stream_end_for_direct_live():
    fake_session = _FakeLiveSession([])
    mgr = LiveSessionManager(
        api_key="test-key",
        model_name="gemini-3.8-live",
        client_factory=_make_fake_client_factory(fake_session),
    )
    mgr.start()
    time.sleep(0.05)
    mgr.push_pcm_chunk(b"\x01\x02" * 160)
    mgr.end_audio_turn()
    time.sleep(0.1)
    mgr.stop()

    assert any("audio" in call for call in fake_session.sent_inputs)
    assert not any(call.get("audio_stream_end") is True for call in fake_session.sent_inputs)


def test_audio_capture_and_hud_live_ui_integration():
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    cap = AudioCapture()
    assert cap._live_streaming is False
    cap.set_live_streaming(True)
    assert cap._live_streaming is True

    toggled = []
    conf = {
        "gemini_api_key": "k",
        "gemini_model": "gemini-3.5-flash-lite",
        "live_mode_enabled": False,
        "live_model": "gemini-3.5-transcribe-live",
        "stealth_mode": False,
    }
    hud = StealthHUD(config=conf, on_toggle_live=toggled.append)
    assert hud.btn_live.text() == "⚡ Live"
    assert hud.live_caption_label.isVisible() is False

    hud.update_live_transcript("Яка складність алгоритму?")
    assert hud.live_caption_label.text() == "⚡ Live: Яка складність алгоритму?"

    hud.update_live_transcript("А" * 300)
    assert len(hud.live_caption_label.text()) <= 230
    assert "…" in hud.live_caption_label.text()

    hud.display_answer("[CANCELLED]")
    assert hud.live_caption_label.text() == ""
    assert hud.live_caption_label.isVisible() is False

    hud.btn_live.click()
    assert hud.live_enabled is True
    assert hud.btn_live.text() == "⚡ Live: ON"
    assert toggled == [True]

    dlg = SettingsDialog(conf, hud)
    idx = dlg.combo_live_model.findData("gemini-3.8-live")
    assert idx >= 0
    dlg.combo_live_model.setCurrentIndex(idx)
    values = dlg.get_values()
    assert values["live_model"] == "gemini-3.8-live"

    hud.close()


def test_default_live_client_uses_v1alpha(monkeypatch):
    captured = {}

    def _fake_client(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr("labdefense.live_client.genai.Client", _fake_client)
    mgr = LiveSessionManager(api_key="test-key")
    mgr._client_factory("test-key")
    assert captured["api_key"] == "test-key"
    assert captured["http_options"] == {"api_version": "v1alpha"}
