import asyncio
import threading
from dataclasses import dataclass
from typing import Any, Callable, Optional

from google import genai
from google.genai import types

_SENTINEL_END_TURN = b"__END_TURN__"
_SENTINEL_STOP = None


def is_transcribe_model(model_name: str | None) -> bool:
    """Returns True when the selected Live model is a streaming transcription model."""
    return "transcribe" in (model_name or "").lower()


def build_live_connect_config(
    model_name: str,
    system_instruction: str = "",
    resume_handle: str | None = None,
) -> types.LiveConnectConfig:
    """Builds a LiveConnectConfig tailored to transcribe vs native-audio Live models."""
    resumption = types.SessionResumptionConfig(handle=resume_handle) if resume_handle else types.SessionResumptionConfig()

    if is_transcribe_model(model_name):
        return types.LiveConnectConfig(
            response_modalities=["TEXT"],
            input_audio_transcription=types.AudioTranscriptionConfig(mode="verbatim"),
            session_resumption=resumption,
        )

    kwargs: dict[str, Any] = {
        "response_modalities": [types.Modality.AUDIO],
        "input_audio_transcription": types.AudioTranscriptionConfig(),
        "output_audio_transcription": types.AudioTranscriptionConfig(),
        "session_resumption": resumption,
        "context_window_compression": types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow()
        ),
        "realtime_input_config": types.RealtimeInputConfig(
            activity_handling=types.ActivityHandling.NO_INTERRUPTION
        ),
    }

    cleaned_instruction = (system_instruction or "").strip()
    if cleaned_instruction:
        kwargs["system_instruction"] = types.Content(
            parts=[types.Part(text=cleaned_instruction)]
        )

    if "extended-thinking" in (model_name or "").lower():
        kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="low")

    return types.LiveConnectConfig(**kwargs)


@dataclass
class LiveServerEvent:
    interim_input_text: str = ""
    final_input_text: str = ""
    output_text: str = ""
    interrupted: bool = False
    turn_complete: bool = False
    interaction_status: str = ""
    new_resume_handle: Optional[str] = None
    go_away: bool = False


def extract_live_server_events(response: Any) -> LiveServerEvent:
    """Extracts transcriptions, model output text, lifecycle flags, and resumption handles."""
    event = LiveServerEvent()
    if response is None:
        return event

    resumption_update = getattr(response, "session_resumption_update", None)
    if resumption_update is not None:
        handle = getattr(resumption_update, "new_handle", None)
        resumable = getattr(resumption_update, "resumable", None)
        if handle and (resumable is None or bool(resumable)):
            event.new_resume_handle = str(handle)

    if getattr(response, "go_away", None):
        event.go_away = True

    content = getattr(response, "server_content", None)
    if content is None:
        return event

    interim = getattr(content, "interim_input_transcription", None)
    if interim is not None and getattr(interim, "text", None):
        event.interim_input_text = str(interim.text)

    final_in = getattr(content, "input_transcription", None)
    if final_in is not None and getattr(final_in, "text", None):
        event.final_input_text = str(final_in.text)

    out_trans = getattr(content, "output_transcription", None)
    if out_trans is not None and getattr(out_trans, "text", None):
        event.output_text = str(out_trans.text)
    else:
        model_turn = getattr(content, "model_turn", None)
        parts = getattr(model_turn, "parts", None) if model_turn is not None else None
        if parts:
            text_chunks: list[str] = []
            for part in parts:
                if getattr(part, "thought", False):
                    continue
                part_text = getattr(part, "text", None)
                if part_text:
                    text_chunks.append(str(part_text))
            if text_chunks:
                event.output_text = "".join(text_chunks)

    event.interrupted = bool(getattr(content, "interrupted", False))
    event.turn_complete = bool(getattr(content, "turn_complete", False))
    event.interaction_status = str(getattr(content, "interaction_status", "") or "")
    return event


def _is_fatal_auth_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(tok in msg for tok in ("401", "403", "api_key_invalid", "permission_denied", "unauthenticated"))


def _is_fatal_config_error(exc: Exception) -> bool:
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(tok in msg for tok in ("status_code=404", "404", "not found"))


class LiveSessionManager:
    """Manages an async WebSocket Gemini Live API session in a background daemon thread."""

    def __init__(
        self,
        api_key: str,
        model_name: str = "gemini-3.5-transcribe-live",
        system_instruction: str = "",
        on_interim_transcript: Optional[Callable[[str], None]] = None,
        on_final_transcript: Optional[Callable[[str], None]] = None,
        on_live_answer_chunk: Optional[Callable[[str], None]] = None,
        on_live_answer_done: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[str, str], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        client_factory: Optional[Callable[[str], Any]] = None,
        debounce_seconds: float = 0.45,
    ):
        self.api_key = (api_key or "").strip()
        self.model_name = (model_name or "gemini-3.5-transcribe-live").strip()
        self.system_instruction = system_instruction or ""

        self.on_interim_transcript = on_interim_transcript
        self.on_final_transcript = on_final_transcript
        self.on_live_answer_chunk = on_live_answer_chunk
        self.on_live_answer_done = on_live_answer_done
        self.on_status = on_status
        self.on_error = on_error
        self._client_factory = client_factory or (
            lambda key: genai.Client(api_key=key, http_options={"api_version": "v1alpha"})
        )
        self.debounce_seconds = debounce_seconds

        self.is_running = False
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._queue: Optional[asyncio.Queue] = None
        self._resume_handle: Optional[str] = None
        self._reconnect_requested = False

    def start(self):
        with self._lock:
            if self.is_running:
                return
            if not self.api_key:
                if self.on_error:
                    self.on_error("Не вказано Gemini API Key для Live-режиму.")
                return
            self.is_running = True
            self._reconnect_requested = False
            self._thread = threading.Thread(target=self._run_thread, daemon=True)
            self._thread.start()

    def stop(self):
        with self._lock:
            if not self.is_running:
                return
            self.is_running = False
            self._reconnect_requested = False
            loop = self._loop
            queue = self._queue
            thread = self._thread

        if loop and loop.is_running() and queue is not None:
            def _push_stop():
                try:
                    queue.put_nowait(_SENTINEL_STOP)
                except asyncio.QueueFull:
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                    try:
                        queue.put_nowait(_SENTINEL_STOP)
                    except asyncio.QueueFull:
                        pass
            try:
                loop.call_soon_threadsafe(_push_stop)
            except RuntimeError:
                pass

        if thread and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=2.0)

    def update_settings(self, api_key: str, model_name: str, system_instruction: str = ""):
        was_running = self.is_running
        new_key = (api_key or "").strip()
        new_model = (model_name or "gemini-3.5-transcribe-live").strip()
        new_inst = system_instruction or ""

        changed = (
            new_key != self.api_key
            or new_model != self.model_name
            or new_inst != self.system_instruction
        )
        self.api_key = new_key
        self.model_name = new_model
        self.system_instruction = new_inst
        if changed:
            self._resume_handle = None

        if was_running and changed:
            self.stop()
            self.start()

    def push_pcm_chunk(self, pcm_bytes: bytes):
        if not self.is_running or not pcm_bytes:
            return
        loop = self._loop
        queue = self._queue
        if loop is None or queue is None or not loop.is_running():
            return

        def _enqueue():
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(pcm_bytes)
            except asyncio.QueueFull:
                pass

        try:
            loop.call_soon_threadsafe(_enqueue)
        except RuntimeError:
            pass

    def end_audio_turn(self):
        if not self.is_running:
            return
        loop = self._loop
        queue = self._queue
        if loop is None or queue is None or not loop.is_running():
            return

        def _enqueue_end():
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(_SENTINEL_END_TURN)
            except asyncio.QueueFull:
                pass

        try:
            loop.call_soon_threadsafe(_enqueue_end)
        except RuntimeError:
            pass

    def _emit_status(self, text: str, color: str):
        if self.on_status:
            self.on_status(text, color)

    def _run_thread(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._queue = asyncio.Queue(maxsize=64)
        try:
            loop.run_until_complete(self._session_loop())
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()
            except Exception:
                pass
            self._loop = None
            self._queue = None

    async def _session_loop(self):
        backoffs = (0.5, 1.0, 2.0, 5.0)
        attempt = 0

        while self.is_running:
            try:
                client = self._client_factory(self.api_key)
                config = build_live_connect_config(
                    self.model_name,
                    system_instruction=self.system_instruction,
                    resume_handle=self._resume_handle,
                )
                self._emit_status("Live: підключення...", "#38bdf8")

                async with client.aio.live.connect(model=self.model_name, config=config) as session:
                    attempt = 0
                    self._emit_status("Live ⚡", "#22d3ee")
                    await self._run_single_session(session)

            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[LiveSession] {self.model_name} error: {type(exc).__name__}: {exc}")
                if _is_fatal_auth_error(exc):
                    self.is_running = False
                    self._emit_status("Live: помилка ключа", "#ef4444")
                    if self.on_error:
                        self.on_error(f"Live API помилка авторизації: {exc}")
                    break
                if _is_fatal_config_error(exc):
                    self.is_running = False
                    self._emit_status("Live: модель недоступна", "#ef4444")
                    if self.on_error:
                        self.on_error(f"Live API модель або endpoint недоступні (404): {exc}")
                    break
                if not self.is_running:
                    break
                delay = backoffs[min(attempt, len(backoffs) - 1)]
                attempt += 1
                self._emit_status(f"Live: перепідкл. ({delay:.1f}с)...", "#fbbf24")
                await asyncio.sleep(delay)

    async def _run_single_session(self, session: Any):
        transcribe_only = is_transcribe_model(self.model_name)
        is_extended_thinking = "extended-thinking" in self.model_name.lower()

        pending_final_parts: list[str] = []
        current_interim = ""
        current_output = ""
        last_flushed_text = ""
        debounce_task: Optional[asyncio.Task] = None
        stop_session = asyncio.Event()

        def _strip_already_flushed(text: str) -> str:
            cleaned = (text or "").strip()
            if last_flushed_text and cleaned.startswith(last_flushed_text):
                return cleaned[len(last_flushed_text):].lstrip(" .,!?:;\n")
            return cleaned

        def _flush_transcribe():
            nonlocal current_interim, last_flushed_text
            raw_text = " ".join(p.strip() for p in pending_final_parts if p and p.strip()).strip()
            full_text = _strip_already_flushed(raw_text)
            pending_final_parts.clear()
            current_interim = ""
            if raw_text:
                last_flushed_text = raw_text
            if full_text and self.on_final_transcript:
                self.on_final_transcript(full_text)

        async def _debounced_flush():
            try:
                await asyncio.sleep(self.debounce_seconds)
                _flush_transcribe()
            except asyncio.CancelledError:
                pass

        def _schedule_debounce():
            nonlocal debounce_task
            if debounce_task and not debounce_task.done():
                debounce_task.cancel()
            debounce_task = asyncio.create_task(_debounced_flush())

        async def _sender():
            assert self._queue is not None
            while self.is_running and not stop_session.is_set():
                item = await self._queue.get()
                if item is _SENTINEL_STOP:
                    stop_session.set()
                    break
                if item == _SENTINEL_END_TURN:
                    await session.send_realtime_input(audio_stream_end=True)
                elif isinstance(item, (bytes, bytearray)) and len(item) > 0:
                    await session.send_realtime_input(
                        audio=types.Blob(data=bytes(item), mime_type="audio/pcm;rate=16000")
                    )

        async def _receiver():
            nonlocal current_interim, current_output, debounce_task
            async for response in session.receive():
                if not self.is_running or stop_session.is_set():
                    break
                ev = extract_live_server_events(response)

                if ev.new_resume_handle:
                    self._resume_handle = ev.new_resume_handle

                if transcribe_only:
                    if ev.interim_input_text:
                        current_interim = _strip_already_flushed(ev.interim_input_text)
                        preview = " ".join(pending_final_parts + ([current_interim] if current_interim else [])).strip()
                        if preview and self.on_interim_transcript:
                            self.on_interim_transcript(preview)

                    if ev.final_input_text:
                        final_piece = _strip_already_flushed(ev.final_input_text)
                        if final_piece:
                            pending_final_parts.append(final_piece)
                        current_interim = ""
                        preview = " ".join(pending_final_parts).strip()
                        if preview and self.on_interim_transcript:
                            self.on_interim_transcript(preview)
                        if pending_final_parts:
                            _schedule_debounce()

                    if ev.turn_complete and pending_final_parts:
                        if debounce_task and not debounce_task.done():
                            debounce_task.cancel()
                        _flush_transcribe()
                else:
                    if ev.interim_input_text and self.on_interim_transcript:
                        self.on_interim_transcript(ev.interim_input_text.strip())
                    if ev.final_input_text and self.on_interim_transcript:
                        self.on_interim_transcript(ev.final_input_text.strip())

                    if ev.interrupted:
                        partial_out = current_output.strip()
                        current_output = ""
                        if partial_out and self.on_live_answer_done:
                            self.on_live_answer_done(partial_out)

                    if ev.output_text:
                        current_output += ev.output_text
                        if self.on_live_answer_chunk:
                            self.on_live_answer_chunk(current_output)

                    status_upper = ev.interaction_status.upper()
                    is_done = (
                        (status_upper == "IDLE" or (ev.turn_complete and not status_upper))
                        if is_extended_thinking
                        else ev.turn_complete
                    )
                    if is_done:
                        final_out = current_output.strip()
                        current_output = ""
                        if final_out and self.on_live_answer_done:
                            self.on_live_answer_done(final_out)

                if ev.go_away:
                    stop_session.set()
                    break

        sender_task = asyncio.create_task(_sender())
        receiver_task = asyncio.create_task(_receiver())
        try:
            done, pending = await asyncio.wait(
                {sender_task, receiver_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, asyncio.CancelledError):
                    raise exc
        finally:
            if debounce_task and not debounce_task.done():
                debounce_task.cancel()
            if transcribe_only and pending_final_parts and self.is_running:
                _flush_transcribe()
