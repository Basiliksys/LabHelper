import re
import time
import threading
from typing import Optional, Callable

from google import genai
from google.genai import types

from labdefense.config import normalize_model_name

# Official recommended thinking_level per supported model for low-latency responses
MODEL_CONFIGS: dict[str, Optional[str]] = {
    "gemini-3.5-flash-lite": "minimal",
    "gemini-3.6-flash": "minimal",
    "gemini-3.5-flash": "minimal",
    "gemini-3.8-flash": "low",
    "gemini-4-hydrogen": "low",
    "gemini-3.1-flash-lite": "minimal",
    "gemini-4-carbon": "low",
}

DEFAULT_FALLBACK_ORDER: list[str] = [
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-4-carbon",
]

# Keep backward-compatible symbol for callers/tests inspecting FALLBACK_MODELS
FALLBACK_MODELS: list[tuple[str, Optional[str]]] = [
    (m, MODEL_CONFIGS.get(m)) for m in DEFAULT_FALLBACK_ORDER
]


class ModelRouter:
    """Manages Gemini client lifecycle, cooldowns, error classification, and hedged fallback."""

    def __init__(
        self,
        api_key: str,
        model_name: str = "gemini-3.5-flash-lite",
        auto_rank_models: bool = True,
        stats=None,
    ):
        self.api_key = api_key.strip() if api_key else ""
        self.model_name = normalize_model_name(model_name)
        self.last_used_model: Optional[str] = None
        self.client: Optional[genai.Client] = None
        self._model_cooldowns: dict[str, float] = {}
        self._disabled_models: set[str] = set()
        self.hedge_delay_sec: Optional[float] = None
        self.auto_rank_models = bool(auto_rank_models)
        self.stats = stats
        self._client_lock = threading.Lock()
        self._reset_client()

    def _reset_client(self, close_existing: bool = True):
        """Creates a fresh Gemini client; optionally closes the old pool when not shared by hedged threads."""
        with self._client_lock:
            old_client = self.client
            self.client = None
            if close_existing and old_client is not None:
                try:
                    old_client.close()
                except Exception:
                    pass

            if self.api_key:
                try:
                    # 10s timeout + attempts=1 disables SDK's hidden 5x exponential retry so fallback switches immediately
                    self.client = genai.Client(
                        api_key=self.api_key,
                        http_options=types.HttpOptions(
                            timeout=10000,
                            retry_options=types.HttpRetryOptions(attempts=1),
                        ),
                    )
                except Exception as e:
                    print(f"[ModelRouter] Error initializing Gemini client: {e}")
                    self.client = None

    def _get_client(self) -> Optional[genai.Client]:
        with self._client_lock:
            if self.client is not None or not self.api_key:
                return self.client
        self._reset_client()
        with self._client_lock:
            return self.client

    def update_key(self, new_key: str):
        cleaned = new_key.strip() if new_key else ""
        if cleaned != self.api_key:
            self.api_key = cleaned
            self._disabled_models.clear()
            self._model_cooldowns.clear()
            self._reset_client()

    def update_model(self, new_model: str):
        self.model_name = normalize_model_name(new_model)

    def _is_in_cooldown(self, model: str) -> bool:
        until = self._model_cooldowns.get(model)
        if until is None:
            return False
        if time.monotonic() >= until:
            self._model_cooldowns.pop(model, None)
            return False
        return True

    def _mark_model_cooldown(self, model: str, err_kind: str, err_str: str = ""):
        low = (err_str or "").lower()
        if err_kind == "switch_model":
            if any(tok in low for tok in ("404", "not_found", "not found", "no longer available")):
                self._disabled_models.add(model)
                self._model_cooldowns[model] = time.monotonic() + 86400.0
                return
            if "limit: 0" in low or "retrydelay" in low or "free_tier" in low:
                if "limit: 0" in low:
                    self._disabled_models.add(model)
                delay = 3600.0
                m = re.search(r"retrydelay['\":\s]+(\d+)s", low)
                if m:
                    delay = max(3600.0, min(86400.0, float(m.group(1))))
                self._model_cooldowns[model] = time.monotonic() + delay
                return

        durations = {
            "overload": 90.0,
            "switch_model": 120.0,
        }
        duration = durations.get(err_kind)
        if duration:
            self._model_cooldowns[model] = time.monotonic() + duration

    def get_fallback_chain(self) -> list[tuple[str, Optional[str]]]:
        """Returns ordered (model_id, thinking_level) prioritizing healthy non-cooldown models."""
        primary = normalize_model_name(self.model_name)
        ordered_ids: list[str] = [primary] + [m for m in DEFAULT_FALLBACK_ORDER if m != primary]
        active_ids = [m for m in ordered_ids if m not in self._disabled_models]
        if active_ids:
            ordered_ids = active_ids
        healthy_ids = [m for m in ordered_ids if not self._is_in_cooldown(m)]
        cooled_ids = [m for m in ordered_ids if self._is_in_cooldown(m)]

        if self.auto_rank_models and self.stats is not None and healthy_ids:
            healthy_ids = self.stats.rank_models(healthy_ids, primary=primary)

        healthy = [(m, MODEL_CONFIGS.get(m)) for m in healthy_ids]
        cooled = [(m, MODEL_CONFIGS.get(m)) for m in cooled_ids]
        return healthy + cooled

    @staticmethod
    def extract_chunk_text(chunk) -> str:
        """Safely extracts non-thought text from a streaming chunk without crashing on thought parts."""
        try:
            candidates = getattr(chunk, "candidates", None)
            if candidates:
                content = getattr(candidates[0], "content", None)
                parts = getattr(content, "parts", None) if content else None
                if parts:
                    pieces = []
                    for part in parts:
                        if getattr(part, "thought", False):
                            continue
                        part_text = getattr(part, "text", None)
                        if isinstance(part_text, str) and part_text:
                            pieces.append(part_text)
                    if pieces:
                        return "".join(pieces)
        except Exception:
            pass

        try:
            text = getattr(chunk, "text", None)
            return text if isinstance(text, str) else ""
        except Exception:
            return ""

    @staticmethod
    def classify_error(err_str: str) -> str:
        """Classifies Gemini API / transport errors for smart retry vs model fallback."""
        low = err_str.lower()

        if any(tok in low for tok in ("api_key_invalid", "api key not valid", "401", "unauthenticated")):
            return "auth"

        if any(tok in low for tok in ("400", "invalid_argument")):
            return "invalid_arg"

        if any(
            tok in low
            for tok in (
                "429", "resource_exhausted", "quota", "rate limit",
                "404", "not_found", "not found",
                "403", "permission_denied",
            )
        ):
            return "switch_model"

        if any(
            tok in low
            for tok in (
                "500", "502", "503", "504",
                "unavailable", "internal", "deadline_exceeded",
                "overloaded", "capacity",
                "timeout", "timed out", "read operation",
            )
        ):
            return "overload"

        if any(
            tok in low
            for tok in (
                "10038", "socket",
                "connection", "remote", "ssl", "eof", "reset by peer",
            )
        ):
            return "socket"

        return "other"

    def _compute_hedge_delay(self, model: str, contents: list, system_prompt: str, idx: int = 0) -> float:
        if self.hedge_delay_sec is not None:
            return float(self.hedge_delay_sec)
        has_heavy_media = any(not isinstance(c, str) for c in contents)
        base = 2.5 if (len(system_prompt) > 20000 or has_heavy_media) else 1.5
        if idx >= 1:
            base = min(base, 1.2)
        if model == "gemini-4-carbon":
            return max(base, 3.5)
        return base

    def _run_single_model(
        self,
        model: str,
        default_think_level: Optional[str],
        contents: list,
        system_prompt: str,
        worker_id: int,
        claim_winner: Callable[[int], bool],
        is_winner: Callable[[int], bool],
        on_chunk: Optional[Callable[[str], None]] = None,
        allow_client_reset: bool = False,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> tuple[bool, Optional[str], Optional[Exception], bool]:
        """Executes streaming for a single model. Returns (ok, text, error, is_auth_error)."""
        think_level = default_think_level
        attempt = 0
        last_error: Optional[Exception] = None

        while attempt < 2:
            if (is_cancelled and is_cancelled()) or not is_winner(worker_id):
                return False, None, None, False

            client = self._get_client()
            if not client:
                err = RuntimeError("Не вказано або недійсний Gemini API Key.")
                return False, None, err, False

            req_start = time.monotonic()
            ttft: Optional[float] = None
            try:
                accumulated = []
                config_kwargs = {"system_instruction": system_prompt}
                if think_level:
                    config_kwargs["thinking_config"] = types.ThinkingConfig(
                        thinking_level=think_level
                    )

                stream = client.models.generate_content_stream(
                    model=model,
                    contents=contents,
                    config=types.GenerateContentConfig(**config_kwargs),
                )
                for chunk in stream:
                    if (is_cancelled and is_cancelled()) or not is_winner(worker_id):
                        return False, None, None, False
                    piece = self.extract_chunk_text(chunk)
                    if piece:
                        if ttft is None:
                            ttft = max(0.01, time.monotonic() - req_start)
                        if (is_cancelled and is_cancelled()) or not claim_winner(worker_id):
                            return False, None, None, False
                        accumulated.append(piece)
                        current_text = "".join(accumulated).strip()
                        if on_chunk and current_text and not current_text.startswith("[SKIP"):
                            on_chunk(current_text)

                if (is_cancelled and is_cancelled()) or not claim_winner(worker_id):
                    return False, None, None, False
                total_time = max(0.01, time.monotonic() - req_start)
                if self.stats is not None:
                    self.stats.record_success(model, ttft or total_time, total_time)
                return True, "".join(accumulated).strip(), None, False

            except Exception as e:
                last_error = e
                err_str = str(e)
                err_kind = self.classify_error(err_str)
                print(
                    f"[ModelRouter] Model {model} (attempt {attempt + 1}, kind={err_kind}) error: {err_str}"
                )

                if err_kind == "auth":
                    return (
                        False,
                        None,
                        RuntimeError("Недійсний Gemini API Key. Перевірте ключ у налаштуваннях."),
                        True,
                    )

                if err_kind == "invalid_arg":
                    if think_level is not None:
                        think_level = None
                        attempt += 1
                        continue
                    if self.stats is not None:
                        self.stats.record_failure(model, err_kind)
                    break

                if err_kind in ("switch_model", "overload"):
                    self._mark_model_cooldown(model, err_kind, err_str)
                    if self.stats is not None:
                        self.stats.record_failure(model, err_kind)
                    break

                if err_kind == "socket":
                    if allow_client_reset or (accumulated and is_winner(worker_id)):
                        self._reset_client(close_existing=False)
                    if attempt == 0:
                        attempt += 1
                        continue
                    self._mark_model_cooldown(model, "overload")
                    if self.stats is not None:
                        self.stats.record_failure(model, "timeout")
                    break

                if self.stats is not None:
                    self.stats.record_failure(model, err_kind)
                break

        return False, None, last_error, False

    def stream_with_fallback(
        self,
        contents: list,
        system_prompt: str,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_model_used: Optional[Callable[[str], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
        register_wake_event: Optional[Callable[[threading.Event, bool], None]] = None,
    ) -> str:
        fallback_chain = self.get_fallback_chain()
        if not fallback_chain:
            raise RuntimeError("Усі моделі Gemini недоступні.")

        state_lock = threading.Lock()
        wake_event = threading.Event()
        if register_wake_event is not None:
            register_wake_event(wake_event, True)

        winner_idx: Optional[int] = None
        winner_done = False
        winner_result: Optional[str] = None
        auth_error: Optional[Exception] = None
        last_error: Optional[Exception] = None
        started_indices: set[int] = set()
        finished_indices: set[int] = set()

        def check_cancelled() -> bool:
            return bool(is_cancelled and is_cancelled())

        def claim_winner(wid: int) -> bool:
            nonlocal winner_idx
            with state_lock:
                if check_cancelled():
                    return False
                if winner_idx is None:
                    winner_idx = wid
                    # Any earlier-started model that had a head start and still lost -> put in cooldown
                    for other_idx in started_indices:
                        if other_idx < wid and other_idx not in finished_indices:
                            lost_model = fallback_chain[other_idx][0]
                            self._mark_model_cooldown(lost_model, "overload")
                            if self.stats is not None:
                                self.stats.record_failure(lost_model, "timeout")
                    wake_event.set()
                    return True
                return winner_idx == wid

        def is_winner(wid: int) -> bool:
            if check_cancelled():
                return False
            with state_lock:
                return winner_idx is None or winner_idx == wid

        def run_worker(idx: int, model: str, think_level: Optional[str]):
            nonlocal winner_idx, winner_done, winner_result, auth_error, last_error
            ok, text, err, is_auth = self._run_single_model(
                model,
                think_level,
                contents,
                system_prompt,
                worker_id=idx,
                claim_winner=claim_winner,
                is_winner=is_winner,
                on_chunk=on_chunk,
                allow_client_reset=False,
                is_cancelled=check_cancelled,
            )
            with state_lock:
                finished_indices.add(idx)
                if is_auth and err is not None:
                    auth_error = err
                elif ok and text is not None and winner_idx == idx:
                    winner_done = True
                    winner_result = text
                else:
                    if err is not None:
                        last_error = err
                    if winner_idx == idx:
                        winner_idx = None
                wake_event.set()

        def launch_next(idx: int):
            model, think_level = fallback_chain[idx]
            started_indices.add(idx)
            if idx > 0:
                print(f"[ModelRouter] Fast/hedged fallback to {model}...")
            threading.Thread(
                target=run_worker,
                args=(idx, model, think_level),
                daemon=True,
            ).start()

        try:
            next_to_launch = 0
            launch_next(next_to_launch)
            last_launch_model = fallback_chain[next_to_launch][0]
            next_to_launch += 1
            last_launch_time = time.monotonic()

            while True:
                wait_timeout: Optional[float] = None
                with state_lock:
                    if check_cancelled():
                        return "[CANCELLED]"

                    if auth_error is not None:
                        raise auth_error

                    if winner_done and winner_result is not None and winner_idx is not None:
                        winning_model = fallback_chain[winner_idx][0]
                        self.last_used_model = winning_model
                        if on_model_used:
                            on_model_used(winning_model)
                        return winner_result

                    if len(finished_indices) >= len(fallback_chain) and winner_idx is None:
                        break

                    if winner_idx is None and next_to_launch < len(fallback_chain):
                        all_launched_failed = all(i in finished_indices for i in range(next_to_launch))
                        current_delay = self._compute_hedge_delay(
                            last_launch_model, contents, system_prompt, idx=next_to_launch - 1
                        )
                        next_model = fallback_chain[next_to_launch][0]
                        if not all_launched_failed and self._is_in_cooldown(next_model) and self.hedge_delay_sec is None:
                            current_delay = max(current_delay, 5.0)
                        elapsed = time.monotonic() - last_launch_time

                        if all_launched_failed or elapsed >= current_delay:
                            launch_next(next_to_launch)
                            last_launch_model = fallback_chain[next_to_launch][0]
                            next_to_launch += 1
                            last_launch_time = time.monotonic()
                            continue
                        wait_timeout = max(0.01, current_delay - elapsed)
                    else:
                        wait_timeout = 0.5

                    wake_event.clear()

                wake_event.wait(timeout=wait_timeout)
        finally:
            if register_wake_event is not None:
                register_wake_event(wake_event, False)

        if last_error is not None:
            raise last_error
        raise RuntimeError("Усі моделі Gemini недоступні.")
