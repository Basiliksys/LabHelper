from PyQt5 import QtCore, QtGui, QtWidgets

from labdefense.config import load_config
from labdefense.stealth_hud import SettingsDialog, StealthHUD

_QAPP = None


def _get_app():
    global _QAPP
    _QAPP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    return _QAPP


def test_hover_tooltips_follow_saved_setting_and_stealth(monkeypatch):
    app = _get_app()
    saved = []
    hud = StealthHUD(config={"stealth_mode": False}, on_save_config=lambda config: saved.append(dict(config)))
    monkeypatch.setattr(hud, "_apply_stealth_mode", lambda: None)
    settings = SettingsDialog(hud.config, hud)

    class HoverTarget(QtWidgets.QWidget):
        def event(self, event):
            if event.type() == QtCore.QEvent.ToolTip:
                event.ignore()
                return True
            return super().event(event)

    def tooltip_is_blocked(widget):
        event = QtGui.QHelpEvent(QtCore.QEvent.ToolTip, QtCore.QPoint(), QtCore.QPoint())
        app.sendEvent(widget, event)
        return event.isAccepted()

    targets = [HoverTarget(hud), HoverTarget(settings)]
    try:
        assert settings.check_hover_tooltips.isChecked()
        assert not any(map(tooltip_is_blocked, targets))

        def reject(dialog):
            dialog.check_hover_tooltips.setChecked(False)
            return QtWidgets.QDialog.Rejected

        monkeypatch.setattr(SettingsDialog, "exec_", reject)
        hud._open_settings()
        assert not saved
        assert not any(map(tooltip_is_blocked, targets))

        def accept(dialog):
            dialog.check_hover_tooltips.setChecked(False)
            return QtWidgets.QDialog.Accepted

        monkeypatch.setattr(SettingsDialog, "exec_", accept)
        hud._open_settings()
        assert saved[-1]["show_hover_tooltips"] is False
        assert all(map(tooltip_is_blocked, targets))

        hud.config["show_hover_tooltips"] = True
        hud._toggle_stealth_mode()
        assert all(map(tooltip_is_blocked, targets))
        hud._toggle_stealth_mode()
        assert not any(map(tooltip_is_blocked, targets))
    finally:
        app.removeEventFilter(hud)


def test_microphone_dropdown_refreshes_on_each_open_and_retains_selection():
    app = _get_app()
    microphones = ["USB (WASAPI)"]
    dialog = SettingsDialog(
        {"stealth_mode": False, "microphone_device": microphones[0]},
        on_list_microphones=lambda: list(microphones),
    )
    try:
        dialog.show()
        app.processEvents()
        combo = dialog.combo_microphone
        combo.showPopup()
        assert combo.currentData() == "USB (WASAPI)"
        combo.hidePopup()

        microphones[:] = ["Headset (WASAPI)"]
        combo.showPopup()
        assert combo.listView.isVisible()
        assert "недоступний" in combo.currentText()
        combo.selectIndex(combo.model().index(combo.findData(microphones[0]), 0))
        assert dialog.get_values()["microphone_device"] == microphones[0]
    finally:
        dialog.close()


def test_settings_dropdown_is_child_and_closes_with_dialog():
    app = _get_app()
    dialog = SettingsDialog({"stealth_mode": False})
    dialog.show()
    app.processEvents()
    combo = dialog.combo_model
    original = combo.currentIndex()
    combo.showPopup()
    app.processEvents()
    assert combo.listView.isVisible()
    assert combo.listView.window() is dialog
    combo.selectIndex(combo.model().index((original + 1) % combo.count(), 0))
    assert combo.currentIndex() != original
    combo.showPopup()
    dialog.hide()
    app.processEvents()
    assert not combo.listView.isVisible()
    dialog.show()
    app.processEvents()
    assert not combo.listView.isVisible()
    dialog.close()


def test_hud_two_tier_rendering_and_copy(monkeypatch):
    _get_app()
    cfg = load_config()
    hud = StealthHUD(config=cfg)
    hud.set_context_text("=== [FILE] app.py ===\n10: def work():\n11:     return 42\n")

    # Verified reference appears
    hud.display_answer(
        "Почуто: Як працює work?\n"
        "СКАЖИ ЗАРАЗ: Вона просто повертає 42.\n"
        "ДОДАТИ: У файлі `app.py` ця функція є точкою входу.\n"
        "УТОЧНЕННЯ: app.py:10 — функція work"
    )
    rendered = hud.text_display.toHtml()
    assert "Вона просто повертає 42." in rendered
    assert "app.py:10" in rendered

    # Hallucinated reference is hidden
    hud.display_answer(
        "Почуто: Друге питання\n"
        "СКАЖИ ЗАРАЗ: Коротка відповідь.\n"
        "УТОЧНЕННЯ: fake_file.py:999 — неіснуючий рядок"
    )
    rendered2 = hud.text_display.toHtml()
    assert "fake_file.py:999" not in rendered2

    # Code block copy & answer copy
    hud.display_answer("Ось код:\n```python\nprint(1)\nprint(2)\n```")
    assert hud._copied_code_blocks[-1] == "print(1)\nprint(2)"
    idx = len(hud._copied_code_blocks) - 1
    hud._handle_anchor_clicked(QtCore.QUrl(f"copycode:{idx}"))
    assert QtWidgets.QApplication.clipboard().text() == "print(1)\nprint(2)"

    # Mode cycling: defense -> dub -> chat -> defense
    hud.assistant_mode = "defense"
    hud._toggle_assistant_mode()
    assert hud.assistant_mode == "dub"
    hud._toggle_assistant_mode()
    assert hud.assistant_mode == "chat"
    hud._toggle_assistant_mode()
    assert hud.assistant_mode == "defense"

    # Font scaling
    orig_font = hud.hud_font_size
    hud._adjust_font_size(2)
    assert hud.hud_font_size == min(20, orig_font + 2)

    # Inline LaTeX cleanup
    cleaned = hud._clean_inline_latex(r"Я заклав параметри $\beta_1 = 2$ та $\beta_2 = 0.5$ і $x^2 \le 10$.")
    assert "$" not in cleaned
    assert "β₁ = 2" in cleaned
    assert "β₂ = 0.5" in cleaned
    assert "x² ≤ 10" in cleaned
    hud.close()


def test_settings_dialog_profiles_and_auto_rank():
    _get_app()
    cfg = load_config()
    cfg["gemini_model"] = "gemini-3.8-flash"
    cfg["auto_rank_models"] = False
    cfg["lab_profiles"] = [{"name": "TestLab", "lab_directory": "C:/Lab1", "report_file": "C:/Lab1/rep.docx"}]

    reset_called = []
    dlg = SettingsDialog(cfg, on_reset_stats=lambda: reset_called.append(True))
    assert dlg.combo_profile.count() == 2
    dlg.combo_profile.setCurrentIndex(1)
    assert dlg.input_lab_dir.text() == "C:/Lab1"
    assert dlg.check_auto_rank.isChecked() is False

    dlg.btn_reset_stats.click()
    assert reset_called == [True]
    vals = dlg.get_values()
    assert vals["gemini_model"] == "gemini-3.8-flash"
    assert vals["auto_rank_models"] is False
    assert vals["auto_start_listening"] is False
    assert vals["vad_silence_duration"] == 0.55
    assert vals["vad_max_speech_duration"] == 45.0

    dlg.input_silence_duration.setValue(2.4)
    dlg.input_max_speech.setValue(75)
    dlg.check_auto_start.setChecked(True)
    vals2 = dlg.get_values()
    assert vals2["vad_silence_duration"] == 2.4
    assert vals2["vad_max_speech_duration"] == 75.0
    assert vals2["auto_start_listening"] is True
    dlg.close()


def test_hud_collapse_pin_wait_mode_and_dictation():
    _get_app()
    cfg = {"always_on_top": True, "vad_wait_mode": "fast", "auto_start_listening": False}
    wait_modes = []
    dictation_states = []
    hud = StealthHUD(
        config=cfg,
        on_change_wait_mode=lambda m: wait_modes.append(m),
        on_toggle_dictation=lambda s: dictation_states.append(s),
    )
    hud.show()

    # Issue #3: collapse & restore + always_on_top pin toggle
    orig_height = hud.height()
    hud.btn_collapse.click()
    assert hud.is_collapsed is True
    assert hud.body_widget.isVisible() is False
    assert hud.height() <= 60
    hud.btn_collapse.click()
    assert hud.is_collapsed is False
    assert hud.body_widget.isVisible() is True
    assert hud.height() == orig_height

    assert hud.always_on_top is True
    hud.btn_pin.click()
    assert hud.always_on_top is False
    assert not bool(hud.windowFlags() & QtCore.Qt.WindowStaysOnTopHint)
    hud.btn_pin.click()
    assert hud.always_on_top is True
    assert bool(hud.windowFlags() & QtCore.Qt.WindowStaysOnTopHint)

    # Issue #1: wait mode cycle fast -> long -> manual -> fast
    assert hud.wait_mode == "fast"
    hud.btn_wait_mode.click()
    assert hud.wait_mode == "long"
    hud.btn_wait_mode.click()
    assert hud.wait_mode == "manual"
    hud.btn_wait_mode.click()
    assert hud.wait_mode == "fast"
    assert wait_modes == ["long", "manual", "fast"]

    # Issue #2: dictation toggle & text insertion into input field
    hud.btn_dictate.click()
    assert hud.is_dictating is True
    hud.btn_dictate.click()
    assert hud.is_dictating is False
    assert dictation_states == [True, False]

    hud.input_field.setText("Поясни")
    hud.append_dictated_text("як працює цей цикл")
    assert hud.input_field.text() == "Поясни як працює цей цикл"

    # Issue #7: default start-paused when auto_start_listening=False
    assert hud.is_listening is False
    assert hud.btn_listen.text() == "Старт"

    # Issue #8: app selector Dropdown refreshes on popup and triggers callback
    target_changes = []
    hud.on_change_target_app = lambda pid, label: target_changes.append((pid, label))
    hud.combo_app.on_before_popup = lambda: (
        hud.combo_app.blockSignals(True),
        hud.combo_app.clear(),
        hud.combo_app.addItem("🔊 Усі програми", None),
        hud.combo_app.addItem("Zoom — Meeting", (9999, "Zoom — Meeting")),
        hud.combo_app.blockSignals(False),
    )
    hud.combo_app.showPopup()
    assert hud.combo_app.count() == 2
    hud.combo_app.selectIndex(hud.combo_app.model().index(1, 0))
    assert target_changes == [(9999, "Zoom — Meeting")]

    # Auto-update banner
    from labdefense.updater import ReleaseInfo
    rel = ReleaseInfo(version="9.9.9", tag="v9.9.9", html_url="https://example.com", exe_url="https://example.com/app.exe")
    hud.show_update_available(rel)
    assert hud.update_banner.isVisible() is True
    assert "v9.9.9" in hud.update_label.text()
    hud.close()


def test_hud_toolbar_buttons_ignore_space_shortcut():
    app = _get_app()
    cfg = load_config()
    hud = StealthHUD(config=cfg)
    hud.show()
    app.processEvents()

    for btn in (
        hud.btn_wait_mode,
        hud.btn_listen,
        hud.btn_source,
        hud.combo_app,
        hud.btn_live,
        hud.btn_force,
        hud.btn_clear,
        hud.btn_mode,
    ):
        assert btn.focusPolicy() == QtCore.Qt.NoFocus

    orig_wait = hud.wait_mode
    orig_listen = hud.is_listening
    orig_source = hud.audio_source

    hud.btn_wait_mode.click()
    assert hud.wait_mode != orig_wait
    after_click_wait = hud.wait_mode

    # Sending Ctrl+Shift+Space to the window or input_field must not trigger any toolbar button
    hud.input_field.setFocus()
    ev = QtGui.QKeyEvent(
        QtCore.QEvent.KeyPress,
        QtCore.Qt.Key_Space,
        QtCore.Qt.ControlModifier | QtCore.Qt.ShiftModifier,
        " ",
    )
    app.sendEvent(hud.input_field, ev)
    app.processEvents()

    assert hud.wait_mode == after_click_wait
    assert hud.is_listening == orig_listen
    assert hud.audio_source == orig_source
    assert hud.input_field.text() == ""
    hud.close()


def test_hud_stream_throttling_and_final_answer():
    _get_app()
    cfg = load_config()
    hud = StealthHUD(config=cfg)
    hud.display_stream_chunk("Часткова відповідь 1")
    hud.display_stream_chunk("Часткова відповідь 2")
    assert hud._stream_render_timer.isActive() is True
    assert hud._pending_stream_markdown == "Часткова відповідь 2"

    hud._flush_stream_chunk()
    assert hud._pending_stream_markdown is None
    assert "Часткова відповідь 2" in hud.text_display.toHtml()

    hud.display_stream_chunk("Ще не завершено")
    hud.display_answer("Фінальна відповідь")
    assert hud._stream_render_timer.isActive() is False
    assert hud._pending_stream_markdown is None
    assert "Фінальна відповідь" in hud.text_display.toHtml()
    hud.close()
