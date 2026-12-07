import os
import sys
import time
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtWidgets

from labdefense.context_loader import ContextLoader
from labdefense.dropdown import Dropdown
from labdefense.first_run import FirstRunWizard
from labdefense.model_router import ModelRouter
from labdefense.stealth_hud import SettingsDialog, StealthHUD


def _ensure_qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication(sys.argv)
    return app


def test_format_inline_styles_renders_italic_bold_code_and_latex():
    _ensure_qapp()
    hud = StealthHUD({"stealth_mode": False})
    try:
        rendered = hud._format_inline_styles(
            "Use *plt.figure()* with **figsize** and `*args` for $x^2$"
        )
        assert "<i>plt.figure()</i>" in rendered
        assert "<b>figsize</b>" in rendered
        assert "*args" in rendered
        assert "<i>args" not in rendered
        assert "x²" in rendered
    finally:
        hud.close()


def test_set_update_progress_reenables_retry_on_error():
    _ensure_qapp()
    hud = StealthHUD({"stealth_mode": False})
    try:
        release = types.SimpleNamespace(tag="v1.1.4", version="1.1.4", exe_url="https://example.com/app.exe")
        hud.show_update_available(release)
        hud._handle_install_update()
        assert not hud.btn_install_update.isEnabled()

        hud.set_update_progress("Помилка оновлення: timeout")
        assert hud.btn_install_update.isEnabled()
        assert hud.btn_install_update.text() == "Повторити"
    finally:
        hud.close()


def test_settings_dialog_update_check_is_non_blocking_and_scrollable():
    app = _ensure_qapp()
    dialog = SettingsDialog({"stealth_mode": False, "gemini_model": "gemini-3.5-flash-lite"})
    try:
        scroll_areas = dialog.findChildren(QtWidgets.QScrollArea)
        assert len(scroll_areas) == 1

        fake_release = types.SimpleNamespace(tag="v1.1.5", version="1.1.5")
        with patch("labdefense.stealth_hud.check_for_update", return_value=fake_release):
            dialog._handle_check_update()
            assert not dialog.btn_check_update.isEnabled()
            assert dialog.btn_check_update.text() == "Перевірка..."
            deadline = time.monotonic() + 2.0
            while not dialog.btn_check_update.isEnabled() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)

        assert dialog.btn_check_update.isEnabled()
        assert "v1.1.5" in dialog.btn_check_update.text()
    finally:
        dialog.close()


def test_model_router_reset_client_without_closing_sibling_pool():
    router = ModelRouter(api_key="test-key")
    old_client = MagicMock()
    router.client = old_client

    router._reset_client(close_existing=False)
    old_client.close.assert_not_called()
    assert router.client is not None
    assert router.client is not old_client


def test_first_run_wizard_uses_stealth_dropdown():
    _ensure_qapp()
    wizard = FirstRunWizard({"stealth_mode": False})
    try:
        assert isinstance(wizard.combo_mode, Dropdown)
    finally:
        wizard.close()


def test_context_loader_reads_pdf_text_with_pypdf(tmp_path: Path):
    loader = ContextLoader()
    pdf_path = tmp_path / "report.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%fake")

    fake_page = MagicMock()
    fake_page.extract_text.return_value = "Lab report content line 1"
    fake_reader = MagicMock()
    fake_reader.pages = [fake_page]

    with patch("pypdf.PdfReader", return_value=fake_reader):
        text = loader._read_pdf_text(pdf_path)

    assert "Lab report content line 1" in text


def test_open_settings_skips_context_reload_when_paths_unchanged():
    _ensure_qapp()
    on_save = MagicMock()
    on_reload = MagicMock(return_value="Контекст: 1 файлів")
    base_conf = {
        "stealth_mode": False,
        "gemini_model": "gemini-3.5-flash-lite",
        "lab_directory": "C:/lab1",
        "report_file": "C:/lab1/rep.pdf",
        "show_hover_tooltips": True,
    }
    hud = StealthHUD(dict(base_conf), on_save_config=on_save, on_reload_context=on_reload)
    try:
        # 1. Identical values -> neither save nor reload
        fake_dlg = MagicMock()
        fake_dlg.exec_.return_value = QtWidgets.QDialog.Accepted
        fake_dlg.get_values.return_value = {
            "gemini_model": "gemini-3.5-flash-lite",
            "lab_directory": "C:/lab1",
            "report_file": "C:/lab1/rep.pdf",
            "show_hover_tooltips": True,
        }
        with patch("labdefense.stealth_hud.SettingsDialog", return_value=fake_dlg):
            hud._open_settings()
        on_save.assert_not_called()
        on_reload.assert_not_called()

        # 2. Only model changed -> save called, reload NOT called
        fake_dlg.get_values.return_value = {
            "gemini_model": "gemini-3.6-flash",
            "lab_directory": "C:/lab1",
            "report_file": "C:/lab1/rep.pdf",
            "show_hover_tooltips": True,
        }
        with patch("labdefense.stealth_hud.SettingsDialog", return_value=fake_dlg):
            hud._open_settings()
        assert on_save.call_count == 1
        on_reload.assert_not_called()

        # 3. Report path changed -> both save and reload called
        fake_dlg.get_values.return_value = {
            "gemini_model": "gemini-3.6-flash",
            "lab_directory": "C:/lab1",
            "report_file": "C:/lab1/rep2.pdf",
            "show_hover_tooltips": True,
        }
        with patch("labdefense.stealth_hud.SettingsDialog", return_value=fake_dlg):
            hud._open_settings()
        assert on_save.call_count == 2
        assert on_reload.call_count == 1
    finally:
        hud.close()
