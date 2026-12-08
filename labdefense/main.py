import sys
import html
import threading
import webbrowser
from pathlib import Path
from PyQt5 import QtCore, QtGui, QtWidgets

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

try:
    import keyboard
except ImportError as e:
    keyboard = None
    print(f"[Hotkeys] keyboard module not available ({e}); global hotkeys disabled.")

from labdefense.config import SUPPORTED_MODELS, load_config, save_config, normalize_model_name
from labdefense.context_loader import ContextLoader
from labdefense.audio_capture import AudioCapture
from labdefense.ai_assistant import AIAssistant, MODEL_CONFIGS
from labdefense.live_client import LiveSessionManager, is_transcribe_model
from labdefense.prompts import DEFENSE_SYSTEM_INSTRUCTION, DUB_SYSTEM_INSTRUCTION
from labdefense.model_stats import ModelStats
from labdefense.stealth_hud import StealthHUD
from labdefense.first_run import FirstRunWizard
from labdefense.updater import apply_windows_exe_update, check_for_update, download_update


class LabDefenseApp:
    def __init__(self):
        self.app = QtWidgets.QApplication(sys.argv)
        self.app.setOverrideCursor(QtGui.QCursor(QtCore.Qt.ArrowCursor))
        self.config = load_config()

        if not self.config.get("gemini_api_key"):
            wizard = FirstRunWizard(self.config)
            if wizard.exec_() == QtWidgets.QDialog.Accepted:
                self.config.update(wizard.get_values())
                save_config(self.config)

        # 1. Context Loader
        self.context_loader = ContextLoader(
            lab_dir=self.config.get("lab_directory"),
            report_path=self.config.get("report_file")
        )
        self.context_loader.reload()
        self._context_lock = threading.Lock()

        # 2. AI Assistant + self-learning model stats
        self.model_stats = ModelStats()
        self.ai = AIAssistant(
            api_key=self.config.get("gemini_api_key", ""),
            model_name=self.config.get("gemini_model", "gemini-3.5-flash-lite"),
            mode=self.config.get("assistant_mode", "defense"),
            auto_rank_models=bool(self.config.get("auto_rank_models", True)),
            stats=self.model_stats,
        )
        self.ai.set_context(self.context_loader.cached_context, self.context_loader.pdf_bytes)

        # 3. Stealth HUD GUI
        self.hud = StealthHUD(
            config=self.config,
            on_ask_text=self._handle_text_question,
            on_ask_screen=self._handle_screen_question,
            on_generate_questions=self._handle_generate_questions,
            on_generate_summary=self._handle_generate_summary,
            on_generate_review=self._handle_generate_review,
            on_change_mode=self._handle_change_mode,
            on_toggle_listen=self._handle_toggle_listening,
            on_toggle_live=self._handle_toggle_live,
            on_force_answer=self._handle_force_answer,
            on_change_source=self._handle_change_source,
            on_change_wait_mode=self._handle_change_wait_mode,
            on_toggle_dictation=self._handle_toggle_dictation,
            on_change_target_app=self._handle_change_target_app,
            on_start_update=self._handle_start_update,
            on_list_microphones=lambda: self.audio.list_microphones(),
            on_clear_history=self._handle_clear_history,
            on_save_config=self._handle_save_config,
            on_reload_context=self._handle_reload_context,
            on_reset_stats=self.ai.reset_model_stats,
            on_close_app=self._handle_close_app,
        )
        self.hud.set_context_text(self.context_loader.cached_context)

        # 4. Audio Capture
        self._pynput_hotkeys = None
        self.audio = AudioCapture(
            silence_threshold=float(self.config.get("vad_silence_threshold", 90)),
            silence_duration=float(self.config.get("vad_silence_duration", 0.55)),
            max_speech_duration=float(self.config.get("vad_max_speech_duration", 45.0)),
            target_sample_rate=int(self.config.get("sample_rate", 16000)),
            audio_source=self.config.get("audio_source", "both"),
            microphone_device=self.config.get("microphone_device"),
            wait_mode=self.config.get("vad_wait_mode", "fast"),
            on_speech_detected=self._on_speech_detected,
            on_speech_cancelled=self._on_speech_cancelled,
            on_question_ready=self._on_question_ready,
            on_level_update=self._on_level_update,
            on_pcm_chunk=self._on_pcm_chunk,
            on_utterance_pause=self._on_utterance_pause,
            on_target_app_lost=self._on_target_app_lost,
        )

        # 4b. Live API Session Manager (optional WebSocket real-time mode)
        self._is_dictating = False
        self._dictation_live_parts: list[str] = []
        self.live_client = LiveSessionManager(
            api_key=self.config.get("gemini_api_key", ""),
            model_name=self.config.get("live_model", "gemini-3.5-transcribe-live"),
            system_instruction=self._get_live_system_instruction(),
            on_interim_transcript=self._on_live_interim_transcript,
            on_final_transcript=self._on_live_final_transcript,
            on_live_answer_chunk=self._on_live_answer_chunk,
            on_live_answer_done=self._on_live_answer_done,
            on_status=self.hud.signal_status.emit,
            on_error=self._on_live_error,
        )

        # 5. Register Hotkeys
        self._setup_hotkeys()

        # Initial context summary in HUD
        if self.context_loader.file_list:
            summary = html.escape(self.context_loader.get_summary())
            self.hud.append_info(f"<div style='color: #6e7681; font-size: 11px; margin-bottom: 4px;'>{summary}</div>")
        else:
            self.hud.append_info(
                "<div style='color: #8b949e; font-size: 11px; margin-bottom: 4px;'>"
                "Файли не вибрані — можна одразу слухати в режимі «🎙 Дубляж» / «🎤 Суфлер» або питати в полі вводу."
                "</div>"
            )

    @staticmethod
    def _to_pynput_hotkey(hotkey: str) -> str:
        special = {
            "ctrl": "<ctrl>",
            "control": "<ctrl>",
            "shift": "<shift>",
            "alt": "<alt>",
            "option": "<alt>",
            "cmd": "<cmd>",
            "command": "<cmd>",
            "win": "<cmd>",
            "super": "<cmd>",
            "space": "<space>",
            "enter": "<enter>",
            "return": "<enter>",
            "tab": "<tab>",
            "esc": "<esc>",
            "escape": "<esc>",
        }
        parts = [p.strip().lower() for p in (hotkey or "").split("+") if p.strip()]
        return "+".join(special.get(p, p) for p in parts)

    def _setup_hotkeys(self):
        h_toggle = self.config.get("hotkey_toggle_hud", "ctrl+shift+h")
        h_clear = self.config.get("hotkey_clear", "ctrl+shift+c")
        h_listen = self.config.get("hotkey_toggle_listen", "ctrl+shift+l")
        h_force = self.config.get("hotkey_force_answer", "ctrl+shift+space")
        h_focus = self.config.get("hotkey_focus_input", "ctrl+shift+q")
        h_clip = self.config.get("hotkey_ask_clipboard", "ctrl+shift+v")
        h_screen = self.config.get("hotkey_ask_screen", "ctrl+shift+s")
        h_dictate = self.config.get("hotkey_dictate", "ctrl+shift+d")

        if sys.platform == "win32" and keyboard is not None:
            try:
                keyboard.add_hotkey(h_toggle, self._hotkey_toggle_visibility)
                keyboard.add_hotkey(h_clear, self._hotkey_clear)
                keyboard.add_hotkey(h_listen, self._hotkey_toggle_listen)
                keyboard.add_hotkey(h_force, self._handle_force_answer)
                keyboard.add_hotkey(h_focus, self._hotkey_focus_input)
                keyboard.add_hotkey(h_clip, self._hotkey_ask_clipboard)
                keyboard.add_hotkey(h_screen, self._hotkey_ask_screen)
                keyboard.add_hotkey(h_dictate, self._hotkey_toggle_dictation)
                print(
                    f"[Hotkeys] Registered: {h_toggle} (Show/Hide), {h_clear} (Clear), "
                    f"{h_listen} (Pause/Resume), {h_force} (Force Answer), "
                    f"{h_focus} (Focus Input), {h_clip} (Clipboard), {h_screen} (Screen), {h_dictate} (Dictate)"
                )
            except Exception as e:
                print(f"[Hotkeys] Could not register global hotkeys: {e}")
            return

        try:
            from pynput import keyboard as pynput_kb
            mapping = {
                self._to_pynput_hotkey(h_toggle): self._hotkey_toggle_visibility,
                self._to_pynput_hotkey(h_clear): self._hotkey_clear,
                self._to_pynput_hotkey(h_listen): self._hotkey_toggle_listen,
                self._to_pynput_hotkey(h_force): self._handle_force_answer,
                self._to_pynput_hotkey(h_focus): self._hotkey_focus_input,
                self._to_pynput_hotkey(h_clip): self._hotkey_ask_clipboard,
                self._to_pynput_hotkey(h_screen): self._hotkey_ask_screen,
                self._to_pynput_hotkey(h_dictate): self._hotkey_toggle_dictation,
            }
            self._pynput_hotkeys = pynput_kb.GlobalHotKeys(mapping)
            self._pynput_hotkeys.daemon = True
            self._pynput_hotkeys.start()
            print("[Hotkeys] Registered macOS/pynput global hotkeys.")
        except Exception as e:
            print(f"[Hotkeys] Global hotkeys disabled ({e}).")

    def _hotkey_toggle_visibility(self):
        self.hud.signal_toggle_visibility.emit()

    def _hotkey_clear(self):
        self.hud.signal_clear.emit()

    def _hotkey_toggle_listen(self):
        self.hud.signal_toggle_listen.emit()

    def _hotkey_focus_input(self):
        self.hud.signal_focus_input.emit()

    def _hotkey_ask_clipboard(self):
        self.hud.signal_ask_clipboard.emit()

    def _hotkey_ask_screen(self):
        self.hud.signal_ask_screen.emit()

    def _hotkey_toggle_dictation(self):
        self.hud.signal_toggle_dictation.emit()

    def _handle_force_answer(self):
        self.audio.force_flush()

    def _handle_change_source(self, source: str):
        self.audio.set_audio_source(source)

    def _handle_change_target_app(self, pid: int | None, app_name: str):
        self.audio.set_target_process(pid, app_name)

    def _on_target_app_lost(self, app_name: str):
        self.hud.signal_target_app_lost.emit(app_name)

    def _check_updates_worker(self):
        threading.Event().wait(2.0)
        release = check_for_update()
        if release is not None:
            self.hud.signal_update_available.emit(release)

    def _handle_start_update(self, release):
        if sys.platform != "win32":
            target_url = getattr(release, "exe_url", "") or getattr(
                release, "html_url", "https://github.com/Basiliksys/LabHelper/releases/latest"
            )
            webbrowser.open(target_url)
            return
        if not getattr(sys, "frozen", False) or not getattr(release, "exe_url", ""):
            webbrowser.open(getattr(release, "html_url", "https://github.com/Basiliksys/LabHelper/releases/latest"))
            return
        threading.Thread(
            target=self._download_and_apply_update_worker,
            args=(release,),
            daemon=True,
        ).start()

    def _download_and_apply_update_worker(self, release):
        try:
            target_exe = Path(sys.executable).resolve()
            new_exe = target_exe.with_name(f"{target_exe.name}.new")
            self.hud.signal_update_status.emit("Завантаження оновлення: 0%")
            download_update(
                release,
                new_exe,
                on_progress=lambda pct: self.hud.signal_update_status.emit(f"Завантаження оновлення: {pct}%"),
            )
            self.hud.signal_update_status.emit("Перезапуск...")
            if apply_windows_exe_update(new_exe, current_exe_path=target_exe):
                self.hud.signal_request_close.emit()
        except Exception as e:
            self.hud.signal_update_status.emit(f"Помилка оновлення: {e}")

    def _handle_change_wait_mode(self, mode: str):
        self.audio.set_wait_mode(mode)
        self.config["vad_wait_mode"] = mode
        save_config(self.config)

    def _handle_toggle_dictation(self, enabled: bool):
        if enabled:
            self._is_dictating = True
            self._dictation_live_parts = []
            self.audio.start_dictation()
            self.hud.signal_status.emit("Диктування...", "#ef4444")
            self.hud.signal_live_transcript.emit("🎙 Диктування... говоріть (натисніть ⏹ для вставки)")
            return
        self._is_dictating = False
        wav_bytes = self.audio.stop_dictation()
        if self.live_client.is_running and is_transcribe_model(self.live_client.model_name):
            self.live_client.end_audio_turn()
        live_text = " ".join(self._dictation_live_parts).strip()
        self._dictation_live_parts = []
        if live_text:
            self.hud.signal_dictation_text.emit(live_text)
            self.hud.signal_live_transcript.emit("")
            self._restore_listening_status()
            return
        if not wav_bytes:
            self.hud.signal_live_transcript.emit("")
            self._restore_listening_status()
            return
        self.hud.signal_status.emit("Транскрипція...", "#b388ff")
        self.hud.signal_live_transcript.emit("🎙 Розпізнавання...")
        threading.Thread(
            target=self._process_dictation_worker,
            args=(wav_bytes,),
            daemon=True,
        ).start()

    def _process_dictation_worker(self, wav_bytes: bytes):
        try:
            text = self.ai.transcribe_audio(
                wav_bytes,
                on_chunk=lambda t: self.hud.signal_live_transcript.emit(f"🎙 {t}"),
            )
            if text:
                self.hud.signal_dictation_text.emit(text)
                self.hud.signal_live_transcript.emit("")
            else:
                self.hud.signal_live_transcript.emit("🎙 Мовлення не розпізнано — спробуйте ще раз")
        except Exception as e:
            print(f"[Dictation] Error: {e}")
            self.hud.signal_live_transcript.emit("")
        finally:
            self._restore_listening_status()

    def _restore_listening_status(self):
        if self.hud.is_listening:
            self.hud.signal_status.emit("Слухаю", "#00e676")
        else:
            self.hud.signal_status.emit("Пауза", "#ffaa00")

    def _handle_change_mode(self, mode: str):
        self.ai.set_mode(mode)
        if self.live_client.is_running:
            self.live_client.update_settings(
                api_key=self.config.get("gemini_api_key", ""),
                model_name=self.config.get("live_model", "gemini-3.5-transcribe-live"),
                system_instruction=self._get_live_system_instruction(),
            )

    def _get_live_system_instruction(self) -> str:
        mode = self.config.get("assistant_mode", "defense")
        ctx = (self.context_loader.cached_context or "").strip()
        has_context = bool(ctx or self.context_loader.pdf_bytes)
        if mode == "dub" or not has_context:
            return DUB_SYSTEM_INSTRUCTION
        if ctx:
            if len(ctx) > 80_000:
                ctx = ctx[:80_000] + "\n...[контекст скорочено для Live API]"
            return f"{DEFENSE_SYSTEM_INSTRUCTION}\n\n=== КОНТЕКСТ ЛАБОРАТОРНОЇ РОБОТИ ===\n{ctx}"
        return DEFENSE_SYSTEM_INSTRUCTION

    def _handle_toggle_live(self, enabled: bool):
        self.config["live_mode_enabled"] = bool(enabled)
        save_config(self.config)
        if enabled:
            api_key = (self.config.get("gemini_api_key") or "").strip()
            if not api_key:
                self.hud.live_enabled = False
                self.hud._update_live_button_ui()
                self.config["live_mode_enabled"] = False
                save_config(self.config)
                self.hud.append_info(
                    "<div style='color: #fbbf24; font-size: 11px; margin-bottom: 4px;'>"
                    "Вкажіть Gemini API Key у Налаштуваннях, щоб увімкнути Live-режим.</div>"
                )
                return

            live_model = self.config.get("live_model", "gemini-3.5-transcribe-live")
            self.live_client.update_settings(
                api_key=api_key,
                model_name=live_model,
                system_instruction=self._get_live_system_instruction(),
            )
            self.audio.set_live_streaming(True)
            self.live_client.start()
            mode_desc = (
                "гібридна транскрипція → відповідь основною моделлю"
                if is_transcribe_model(live_model)
                else "прямий WebSocket-діалог"
            )
            self.hud.append_info(
                f"<div style='color: #22d3ee; font-size: 11px; margin-bottom: 4px;'>"
                f"⚡ Live увімкнено ({html.escape(live_model)}: {mode_desc}).</div>"
            )
        else:
            self.live_client.stop()
            self.audio.set_live_streaming(False)
            self.hud.signal_live_transcript.emit("")
            if self.hud.is_listening:
                self.hud.signal_status.emit("Слухаю", "#00e676")
            else:
                self.hud.signal_status.emit("Пауза", "#ffaa00")

    def _on_pcm_chunk(self, pcm_bytes: bytes, rms: float, is_speaking: bool):
        if self._is_dictating and not is_transcribe_model(self.live_client.model_name):
            return
        if self.live_client.is_running:
            self.live_client.push_pcm_chunk(pcm_bytes)

    def _on_utterance_pause(self):
        if self.live_client.is_running:
            self.live_client.end_audio_turn()

    def _on_live_interim_transcript(self, text: str):
        if self._is_dictating:
            cleaned = (text or "").strip()
            parts = self._dictation_live_parts + ([cleaned] if cleaned else [])
            preview = " ".join(parts).strip()
            if preview:
                self.hud.signal_live_transcript.emit(f"🎙 {preview}")
            return
        self.hud.signal_live_transcript.emit(text)

    def _on_live_final_transcript(self, transcript: str):
        cleaned = (transcript or "").strip()
        if len(cleaned) < 2:
            return
        if self._is_dictating:
            self._dictation_live_parts.append(cleaned)
            self.hud.signal_live_transcript.emit(f"🎙 {' '.join(self._dictation_live_parts)}")
            return
        self.hud.signal_live_transcript.emit(cleaned)
        self.hud.signal_status.emit("Обробка...", "#b388ff")
        threading.Thread(target=self._process_text_worker, args=(cleaned,), daemon=True).start()

    def _on_live_answer_chunk(self, text: str):
        self.hud.signal_model_used.emit(self.live_client.model_name)
        self.hud.signal_stream_update.emit(text)

    def _on_live_answer_done(self, text: str):
        self.hud.signal_model_used.emit(self.live_client.model_name)
        self.hud.signal_answer.emit(text)

    def _on_live_error(self, message: str):
        self.hud.signal_answer.emit(f"Помилка Live API: {message}")

    def _handle_clear_history(self):
        self.ai.cancel_current()
        self.ai.clear_history()

    def _sync_context_if_changed(self):
        with self._context_lock:
            if self.context_loader.refresh_if_changed():
                self.ai.set_context(
                    self.context_loader.cached_context,
                    self.context_loader.pdf_bytes,
                )
                self.hud.set_context_text(self.context_loader.cached_context)
                print("[ContextLoader] Auto-reloaded modified lab files.")

    def _emit_answer_if_active(self, answer: str):
        if answer != "[CANCELLED]":
            self.hud.signal_answer.emit(answer)

    def _on_speech_detected(self):
        if self.ai.is_high_priority_active:
            return
        self.hud.signal_status.emit("Запис...", "#ffaa00")

    def _on_speech_cancelled(self):
        if self.hud.is_listening:
            self.hud.signal_status.emit("Слухаю", "#00e676")
        else:
            self.hud.signal_status.emit("Пауза", "#ffaa00")

    def _on_level_update(self, rms: float):
        self.hud.signal_level.emit(rms)

    def _on_question_ready(self, wav_bytes: bytes):
        if self.ai.is_high_priority_active:
            return
        self.hud.signal_status.emit("Обробка...", "#b388ff")
        threading.Thread(target=self._process_audio_worker, args=(wav_bytes,), daemon=True).start()

    def _process_audio_worker(self, wav_bytes: bytes):
        try:
            self._sync_context_if_changed()
            answer = self.ai.answer_audio_question(
                wav_bytes,
                on_chunk=self.hud.signal_stream_update.emit,
                on_model_used=self.hud.signal_model_used.emit,
            )
            self._emit_answer_if_active(answer)
        except Exception as e:
            self.hud.signal_answer.emit(f"Помилка: {e}")

    def _handle_text_question(self, text: str):
        threading.Thread(target=self._process_text_worker, args=(text,), daemon=True).start()

    def _process_text_worker(self, text: str):
        try:
            self._sync_context_if_changed()
            answer = self.ai.answer_text_question(
                text,
                on_chunk=self.hud.signal_stream_update.emit,
                on_model_used=self.hud.signal_model_used.emit,
            )
            self._emit_answer_if_active(answer)
        except Exception as e:
            self.hud.signal_answer.emit(f"Помилка: {e}")

    def _handle_screen_question(self, text: str, png_bytes: bytes):
        threading.Thread(
            target=self._process_screen_worker,
            args=(text, png_bytes),
            daemon=True,
        ).start()

    def _process_screen_worker(self, text: str, png_bytes: bytes):
        try:
            self._sync_context_if_changed()
            answer = self.ai.ask_question(
                question_text=text,
                image_bytes=png_bytes,
                on_chunk=self.hud.signal_stream_update.emit,
                on_model_used=self.hud.signal_model_used.emit,
            )
            self._emit_answer_if_active(answer)
        except Exception as e:
            self.hud.signal_answer.emit(f"Помилка: {e}")

    def _handle_generate_questions(self):
        threading.Thread(target=self._process_questions_worker, daemon=True).start()

    def _process_questions_worker(self):
        try:
            self._sync_context_if_changed()
            answer = self.ai.generate_expected_questions(
                on_chunk=self.hud.signal_stream_update.emit,
                on_model_used=self.hud.signal_model_used.emit,
            )
            self._emit_answer_if_active(answer)
        except Exception as e:
            self.hud.signal_answer.emit(f"Помилка: {e}")

    def _handle_generate_summary(self):
        threading.Thread(target=self._process_summary_worker, daemon=True).start()

    def _process_summary_worker(self):
        try:
            self._sync_context_if_changed()
            answer = self.ai.generate_lab_summary(
                on_chunk=self.hud.signal_stream_update.emit,
                on_model_used=self.hud.signal_model_used.emit,
            )
            self._emit_answer_if_active(answer)
        except Exception as e:
            self.hud.signal_answer.emit(f"Помилка: {e}")

    def _handle_generate_review(self):
        threading.Thread(target=self._process_review_worker, daemon=True).start()

    def _process_review_worker(self):
        try:
            self._sync_context_if_changed()
            answer = self.ai.generate_code_review(
                on_chunk=self.hud.signal_stream_update.emit,
                on_model_used=self.hud.signal_model_used.emit,
            )
            self._emit_answer_if_active(answer)
        except Exception as e:
            self.hud.signal_answer.emit(f"Помилка: {e}")

    def _handle_toggle_listening(self, is_listening: bool):
        if is_listening:
            self.audio.resume()
            if self.config.get("live_mode_enabled", False) and not self.live_client.is_running:
                self.audio.set_live_streaming(True)
                self.live_client.start()
        else:
            self.audio.pause()
            if self.live_client.is_running:
                self.live_client.stop()
                self.audio.set_live_streaming(False)
                self.hud.signal_live_transcript.emit("")

    def _handle_save_config(self, new_config: dict):
        save_config(new_config)
        self.audio.set_microphone_device(new_config.get("microphone_device"))
        self.ai.update_key(new_config.get("gemini_api_key", ""))
        self.ai.update_model(new_config.get("gemini_model", "gemini-3.5-flash-lite"))
        self.ai.set_mode(new_config.get("assistant_mode", "defense"))
        self.ai.set_auto_rank_models(bool(new_config.get("auto_rank_models", True)))
        self.audio.silence_threshold = float(new_config.get("vad_silence_threshold", 90))
        self.audio.silence_duration = float(new_config.get("vad_silence_duration", 0.55))
        self.audio.max_speech_duration = float(new_config.get("vad_max_speech_duration", 45.0))
        self.live_client.update_settings(
            api_key=new_config.get("gemini_api_key", ""),
            model_name=new_config.get("live_model", "gemini-3.5-transcribe-live"),
            system_instruction=self._get_live_system_instruction(),
        )

    def _handle_reload_context(self) -> str:
        self.context_loader.set_paths(
            lab_dir=self.config.get("lab_directory"),
            report_path=self.config.get("report_file")
        )
        self.ai.set_context(self.context_loader.cached_context, self.context_loader.pdf_bytes)
        self.hud.set_context_text(self.context_loader.cached_context)
        if self.live_client.is_running:
            self.live_client.update_settings(
                api_key=self.config.get("gemini_api_key", ""),
                model_name=self.config.get("live_model", "gemini-3.5-transcribe-live"),
                system_instruction=self._get_live_system_instruction(),
            )
        return self.context_loader.get_summary()

    def _handle_close_app(self):
        if keyboard is not None:
            try:
                keyboard.unhook_all()
            except Exception:
                pass
        if self._pynput_hotkeys is not None:
            try:
                self._pynput_hotkeys.stop()
            except Exception:
                pass
            self._pynput_hotkeys = None
        self.live_client.stop()
        self.audio.stop()

    def run(self):
        self.hud.show()
        self.audio.start(paused=not self.hud.is_listening)
        if self.config.get("live_mode_enabled", False) and self.hud.is_listening:
            self._handle_toggle_live(True)
        if self.config.get("check_updates_on_startup", True):
            threading.Thread(target=self._check_updates_worker, daemon=True).start()
        sys.exit(self.app.exec_())


def _create_headless_assistant(mode: str = "chat", model_override: str | None = None):
    config = load_config()
    loader = ContextLoader(
        lab_dir=config.get("lab_directory"),
        report_path=config.get("report_file"),
    )
    loader.reload()

    model_name = normalize_model_name(model_override or config.get("gemini_model"))
    assistant = AIAssistant(
        api_key=config.get("gemini_api_key", ""),
        model_name=model_name,
        mode=mode,
        auto_rank_models=bool(config.get("auto_rank_models", True)),
        stats=ModelStats(),
    )
    assistant.set_context(loader.cached_context, loader.pdf_bytes)
    return config, loader, assistant


def run_cli_ask(question: str, mode: str = "chat", model_override: str | None = None):
    _, loader, assistant = _create_headless_assistant(mode=mode, model_override=model_override)
    print(f"[LabDefense CLI] {loader.get_summary()}")
    print(f"[LabDefense CLI] Режим: {assistant.mode} | Основна модель: {assistant.model_name}\n")

    answer = assistant.ask_question(question_text=question, mode=mode)
    if assistant.last_used_model:
        print(f"[Модель: {assistant.last_used_model}]")
    print(answer)


def run_cli_chat(mode: str = "chat", model_override: str | None = None):
    _, loader, assistant = _create_headless_assistant(mode=mode, model_override=model_override)
    print("=== LabDefense Interactive CLI ===")
    print(loader.get_summary())
    print(f"Основна модель: {assistant.model_name} | Режим: {assistant.mode}")
    print("Команди: /mode (перемкнути defense/dub/chat), /questions (типові питання), /summary (огляд лаби), /review (рев'ю коду), /clear, /exit\n")

    while True:
        try:
            user_input = input("Ви > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nВихід.")
            break

        if not user_input:
            continue
        low = user_input.lower()
        if low in ("/exit", "exit", "quit", "/quit"):
            break
        if low == "/clear":
            assistant.clear_history()
            print("Історію очищено.\n")
            continue
        if low == "/mode":
            order = ("defense", "dub", "chat")
            idx = order.index(assistant.mode) if assistant.mode in order else 0
            new_mode = order[(idx + 1) % len(order)]
            assistant.set_mode(new_mode)
            print(f"Режим змінено на: {new_mode}\n")
            continue
        if low == "/questions":
            ans = assistant.generate_expected_questions()
        elif low == "/summary":
            ans = assistant.generate_lab_summary()
        elif low == "/review":
            ans = assistant.generate_code_review()
        else:
            ans = assistant.ask_question(user_input)

        model_tag = f" [{assistant.last_used_model}]" if assistant.last_used_model else ""
        print(f"\nAI{model_tag} >\n{ans}\n")


def run_check_models(model_override: str | None = None):
    config = load_config()
    selected = normalize_model_name(model_override or config.get("gemini_model"))
    assistant = AIAssistant(
        api_key=config.get("gemini_api_key", ""),
        model_name=selected,
        mode=config.get("assistant_mode", "defense"),
        auto_rank_models=bool(config.get("auto_rank_models", True)),
        stats=ModelStats(),
    )

    print("=== Діагностика моделей LabDefense ===")
    print(f"Обрана модель у конфігу: {config.get('gemini_model')} -> активна: {selected}")
    print(f"API ключ заданий: {'Так' if bool(assistant.api_key) else 'Ні'}")
    print("\nПідтримувані моделі:")
    for mid, desc in SUPPORTED_MODELS.items():
        think = MODEL_CONFIGS.get(mid)
        print(f"  - {mid:<24} | thinking={think or 'default':<8} | {desc}")

    print("\nЛанцюжок fallback для поточної конфігурації:")
    for idx, (mid, think) in enumerate(assistant._get_fallback_chain(), 1):
        role = "PRIMARY" if idx == 1 else f"FALLBACK #{idx - 1}"
        print(f"  {idx}. [{role}] {mid} (thinking_level={think or 'none'})")


def main():
    app = LabDefenseApp()
    app.run()


if __name__ == "__main__":
    main()
