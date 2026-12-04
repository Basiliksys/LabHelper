from PyQt5 import QtCore, QtWidgets

from labdefense.config import load_config
from labdefense.stealth_hud import SettingsDialog, StealthHUD

_QAPP = None


def _get_app():
    global _QAPP
    _QAPP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    return _QAPP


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
    dlg.close()
