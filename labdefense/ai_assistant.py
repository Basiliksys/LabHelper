import sys
import threading
from pathlib import Path
from collections import deque
from typing import Optional, Callable

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from google.genai import types

from labdefense.prompts import (
    DEFENSE_SYSTEM_INSTRUCTION,
    CHAT_SYSTEM_INSTRUCTION,
    DUB_SYSTEM_INSTRUCTION,
    VALID_MODES,
    build_system_prompt,
)
from labdefense.model_router import (
    MODEL_CONFIGS,
    DEFAULT_FALLBACK_ORDER,
    FALLBACK_MODELS,
    ModelRouter,
)


class AIAssistant:
    """High-level facade coordinating prompts, conversation history, cancellation, and ModelRouter."""

    def __init__(
        self,
        api_key: str,
        model_name: str = "gemini-3.5-flash-lite",
        mode: str = "defense",
        auto_rank_models: bool = True,
        stats=None,
    ):
        self.router = ModelRouter(
            api_key=api_key,
            model_name=model_name,
            auto_rank_models=auto_rank_models,
            stats=stats,
        )
        self.mode = mode if mode in VALID_MODES else "defense"
        self.context_text = ""
        self.pdf_bytes: Optional[bytes] = None
        self.history = deque(maxlen=6)
        self._gen_lock = threading.Lock()
        self._active_gen_id: int = 0
        self._high_priority_active: bool = False
        self._wake_events: set[threading.Event] = set()

    # --- Proxy properties for backward compatibility with callers and tests ---
    @property
    def api_key(self) -> str:
        return self.router.api_key

    @api_key.setter
    def api_key(self, value: str):
        self.router.api_key = value

    @property
    def model_name(self) -> str:
        return self.router.model_name

    @model_name.setter
    def model_name(self, value: str):
        self.router.model_name = value

    @property
    def last_used_model(self) -> Optional[str]:
        return self.router.last_used_model

    @last_used_model.setter
    def last_used_model(self, value: Optional[str]):
        self.router.last_used_model = value

    @property
    def client(self):
        return self.router.client

    @client.setter
    def client(self, value):
        self.router.client = value

    @property
    def _model_cooldowns(self) -> dict[str, float]:
        return self.router._model_cooldowns

    @property
    def hedge_delay_sec(self) -> Optional[float]:
        return self.router.hedge_delay_sec

    @hedge_delay_sec.setter
    def hedge_delay_sec(self, value: Optional[float]):
        self.router.hedge_delay_sec = value

    def _reset_client(self):
        self.router._reset_client()

    def update_key(self, new_key: str):
        self.router.update_key(new_key)

    def update_model(self, new_model: str):
        self.router.update_model(new_model)

    def set_auto_rank_models(self, enabled: bool):
        self.router.auto_rank_models = bool(enabled)

    def reset_model_stats(self):
        if self.router.stats is not None:
            self.router.stats.reset()

    def set_mode(self, mode: str):
        if mode in VALID_MODES:
            self.mode = mode

    def set_context(self, context_text: str, pdf_bytes: Optional[bytes] = None):
        self.context_text = context_text
        self.pdf_bytes = pdf_bytes

    def clear_history(self):
        with self._gen_lock:
            self.history.clear()

    def cancel_current(self) -> int:
        """Cancels any active streaming generation immediately."""
        with self._gen_lock:
            self._active_gen_id += 1
            self._high_priority_active = False
            for ev in list(self._wake_events):
                ev.set()
            return self._active_gen_id

    def _begin_generation(self, high_priority: bool = False) -> Optional[int]:
        """Registers a new generation token. Manual/high-priority requests preempt background audio."""
        with self._gen_lock:
            if not high_priority and self._high_priority_active:
                return None
            self._active_gen_id += 1
            if high_priority:
                self._high_priority_active = True
            for ev in list(self._wake_events):
                ev.set()
            return self._active_gen_id

    def _finish_generation(self, gen_id: int):
        with self._gen_lock:
            if self._active_gen_id == gen_id:
                self._high_priority_active = False

    @property
    def is_high_priority_active(self) -> bool:
        with self._gen_lock:
            return self._high_priority_active

    def _is_cancelled(self, gen_id: Optional[int]) -> bool:
        if gen_id is None:
            return False
        return self._active_gen_id != gen_id

    def _register_wake_event(self, ev: threading.Event, add: bool):
        with self._gen_lock:
            if add:
                self._wake_events.add(ev)
            else:
                self._wake_events.discard(ev)

    def _get_fallback_chain(self) -> list[tuple[str, Optional[str]]]:
        return self.router.get_fallback_chain()

    @staticmethod
    def _classify_error(err_str: str) -> str:
        return ModelRouter.classify_error(err_str)

    def _build_system_prompt(self, mode: Optional[str] = None) -> str:
        return build_system_prompt(
            mode=mode or self.mode,
            context_text=self.context_text,
            has_pdf=bool(self.pdf_bytes),
            history=self.history,
        )

    def _stream_with_fallback(
        self,
        contents: list,
        system_prompt: str,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_model_used: Optional[Callable[[str], None]] = None,
        gen_id: Optional[int] = None,
    ) -> str:
        return self.router.stream_with_fallback(
            contents=contents,
            system_prompt=system_prompt,
            on_chunk=on_chunk,
            on_model_used=on_model_used,
            is_cancelled=lambda: self._is_cancelled(gen_id),
            register_wake_event=self._register_wake_event,
        )

    def _format_api_error(self, e: Exception) -> str:
        self._reset_client()
        err_str = str(e)
        if "10038" in err_str:
            return "Помилка зв'язку з Gemini (розрив сокета Windows). Спробуйте повторити запит ще раз."
        return f"Помилка Gemini API: {err_str}"

    def answer_audio_question(
        self,
        wav_bytes: bytes,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_model_used: Optional[Callable[[str], None]] = None,
    ) -> str:
        if not self.api_key:
            return "Помилка: Не вказано Gemini API Key у налаштуваннях."

        gen_id = self._begin_generation(high_priority=False)
        if gen_id is None:
            return "[CANCELLED]"

        if self.mode == "chat":
            prompt_instruction = (
                "Прослухай аудіозапис і дай чітку, точну відповідь на питання або запит з аудіо. "
                "Якщо на записі немає розбірливої мови (тільки тиша або шум) — поверни [SKIP]."
            )
        elif self.mode == "dub":
            prompt_instruction = (
                "Прослухай запис і миттєво підкажи природну усну відповідь живою розмовною мовою, "
                "яку можна одразу зачитати вголос слово в слово. "
                "Якщо на записі немає розбірливої мови (тільки тиша або шум) — поверни [SKIP]."
            )
        else:
            prompt_instruction = (
                "Прослухай запис. Напиши живу, природну відповідь своїми словами від імені студента, "
                "яку можна одразу зачитати вголос викладачу без книжних фраз і без емодзі. "
                "Якщо на записі немає слів (тільки тиша або шум) — поверни [SKIP]."
            )

        with self._gen_lock:
            effective_mode = self.mode
            full_system_prompt = self._build_system_prompt(mode=effective_mode)
            pdf_bytes = None if effective_mode == "dub" else self.pdf_bytes

        try:
            contents = []
            if pdf_bytes:
                contents.append(types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"))
            contents.append(types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"))
            contents.append(prompt_instruction)

            text = self._stream_with_fallback(
                contents,
                full_system_prompt,
                on_chunk=on_chunk,
                on_model_used=on_model_used,
                gen_id=gen_id,
            )
            if text == "[CANCELLED]" or self._is_cancelled(gen_id):
                return "[CANCELLED]"
            if not text or "[SKIP]" in text:
                return "[SKIP]"

            with self._gen_lock:
                self.history.append(text)
            return text
        except Exception as e:
            if self._is_cancelled(gen_id):
                return "[CANCELLED]"
            return self._format_api_error(e)
        finally:
            self._finish_generation(gen_id)

    def ask_question(
        self,
        question_text: str,
        mode: Optional[str] = None,
        image_bytes: Optional[bytes] = None,
        image_mime: str = "image/png",
        on_chunk: Optional[Callable[[str], None]] = None,
        on_model_used: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Universal method to ask anything (text and/or screenshot) in 'defense', 'dub', or 'chat' mode."""
        if not self.api_key:
            return "Помилка: Не вказано Gemini API Key у налаштуваннях."

        effective_mode = mode if mode in VALID_MODES else self.mode
        clean_question = (question_text or "").strip()
        if not clean_question and not image_bytes:
            return "Введіть питання або додайте скріншот."

        gen_id = self._begin_generation(high_priority=True)
        with self._gen_lock:
            full_system_prompt = self._build_system_prompt(mode=effective_mode)
            pdf_bytes = None if effective_mode == "dub" else self.pdf_bytes

        try:
            contents = []
            if pdf_bytes:
                contents.append(types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"))
            if image_bytes:
                contents.append(types.Part.from_bytes(data=image_bytes, mime_type=image_mime))

            if effective_mode == "dub":
                prompt_body = (
                    f"Питання співрозмовника/викладача: {clean_question}"
                    if clean_question
                    else "Подивись на скріншот і підкажи коротку природну усну відповідь, яку можна одразу сказати вголос."
                )
            elif effective_mode == "defense":
                prompt_body = (
                    f"Питання викладача: {clean_question}"
                    if clean_question
                    else "Подивись на скріншот і дай природну усну відповідь від імені студента, що пояснити викладачу."
                )
            else:
                prompt_body = (
                    clean_question
                    if clean_question
                    else "Проаналізуй цей скріншот: поясни, що на ньому, знайди проблему або розв'яжи завдання."
                )
            contents.append(prompt_body)

            text = self._stream_with_fallback(
                contents,
                full_system_prompt,
                on_chunk=on_chunk,
                on_model_used=on_model_used,
                gen_id=gen_id,
            )
            if text == "[CANCELLED]" or self._is_cancelled(gen_id):
                return "[CANCELLED]"
            if not text:
                return "Немає відповіді."

            history_q = clean_question or "[Скріншот екрана]"
            with self._gen_lock:
                self.history.append(f"Питання: {history_q}\nВідповідь: {text}")
            return text
        except Exception as e:
            if self._is_cancelled(gen_id):
                return "[CANCELLED]"
            return self._format_api_error(e)
        finally:
            self._finish_generation(gen_id)

    def answer_text_question(
        self,
        question_text: str,
        on_chunk: Optional[Callable[[str], None]] = None,
        image_bytes: Optional[bytes] = None,
        mode: Optional[str] = None,
        on_model_used: Optional[Callable[[str], None]] = None,
    ) -> str:
        return self.ask_question(
            question_text=question_text,
            mode=mode,
            image_bytes=image_bytes,
            on_chunk=on_chunk,
            on_model_used=on_model_used,
        )

    def generate_expected_questions(
        self,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_model_used: Optional[Callable[[str], None]] = None,
    ) -> str:
        if not self.context_text and not self.pdf_bytes:
            if not self.history:
                return (
                    "Спочатку вкажіть папку з кодом або файл звіту у налаштуваннях (`Налашт.`), "
                    "або поставте кілька питань у поточній розмові — тоді я зможу підказати наступні питання."
                )
            prompt = (
                "На основі поточної розмови та попередніх питань сформуй 5 імовірних наступних уточнюючих питань, "
                "які може поставити викладач або співрозмовник, і дай до кожного коротку природну відповідь (2-3 речення)."
            )
            return self.ask_question(
                question_text=prompt,
                mode="chat",
                on_chunk=on_chunk,
                on_model_used=on_model_used,
            )
        prompt = (
            "Проаналізуй завантажену лабораторну роботу (код і звіт) та сформуй 5 найімовірніших питань, "
            "які може поставити викладач на захисті. Для кожного питання дай коротку, природну відповідь "
            "живою студентською мовою (2-3 речення) з посиланням на конкретні файли та функції/класи роботи."
        )
        return self.ask_question(
            question_text=prompt,
            mode="chat",
            on_chunk=on_chunk,
            on_model_used=on_model_used,
        )

    def generate_lab_summary(
        self,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_model_used: Optional[Callable[[str], None]] = None,
    ) -> str:
        if not self.context_text and not self.pdf_bytes:
            if not self.history:
                return (
                    "Спочатку вкажіть папку з кодом або файл звіту у налаштуваннях (`Налашт.`), "
                    "щоб отримати огляд лабораторної роботи (у режимі «🎙 Дубляж» можна працювати одразу без файлів)."
                )
            prompt = (
                "Зроби стислий підсумок тез нашої поточної розмови (ключові питання та головні відповіді в 3-5 пунктах)."
            )
            return self.ask_question(
                question_text=prompt,
                mode="chat",
                on_chunk=on_chunk,
                on_model_used=on_model_used,
            )
        prompt = (
            "Зроби стислий структурований огляд завантаженої лабораторної роботи для підготовки до захисту:\n"
            "1. Мета та головна ідея роботи.\n"
            "2. Архітектура: ключові файли, класи та функції.\n"
            "3. Використані алгоритми / підходи та їхня складність.\n"
            "4. Вступне слово (2-3 природні речення, як коротко представити роботу викладачу)."
        )
        return self.ask_question(
            question_text=prompt,
            mode="chat",
            on_chunk=on_chunk,
            on_model_used=on_model_used,
        )

    def generate_code_review(
        self,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_model_used: Optional[Callable[[str], None]] = None,
    ) -> str:
        if not self.context_text and not self.pdf_bytes:
            return (
                "Спочатку вкажіть папку з кодом у налаштуваннях (`Налашт.`), "
                "щоб провести рев'ю та знайти потенційні слабкі місця."
            )
        prompt = (
            "Проведи технічне рев'ю коду цієї лабораторної роботи з точки зору вимогливого викладача:\n"
            "1. Потенційні баги, логічні недоліки або необроблені крайні випадки (edge cases) із точними файлами та номерами рядків.\n"
            "2. Слабкі місця архітектури чи продуктивності.\n"
            "3. 3 питання «на засипку», які викладач може поставити по цих місцях, і короткі готові відповіді студента."
        )
        return self.ask_question(
            question_text=prompt,
            mode="chat",
            on_chunk=on_chunk,
            on_model_used=on_model_used,
        )

    def transcribe_audio(
        self,
        audio_wav_bytes: bytes,
        on_chunk: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Transcribes recorded WAV speech into plain text without modifying conversation history."""
        if not audio_wav_bytes or not self.api_key:
            return ""
        contents = [
            types.Part.from_bytes(data=audio_wav_bytes, mime_type="audio/wav"),
            (
                "Транскрибуй це аудіо максимально точно мовою оригіналу (українська/англійська/російська). "
                "Поверни ТІЛЬКИ розпізнаний текст без лапок, пояснень чи форматування. "
                "Якщо мовлення немає, поверни порожній рядок."
            ),
        ]
        system_prompt = (
            "Ти точний двигун транскрипції мовлення в текст. Повертай лише розпізнаний текст."
        )
        try:
            text = self._stream_with_fallback(
                contents=contents,
                system_prompt=system_prompt,
                on_chunk=on_chunk,
                gen_id=None,
            )
            cleaned = (text or "").strip()
            if cleaned in ("[CANCELLED]", "[SKIP]"):
                return ""
            return cleaned
        except Exception as e:
            print(f"[AIAssistant] Transcription error: {e}")
            return ""
