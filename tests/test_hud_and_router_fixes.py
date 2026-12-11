import os
import sys
import time
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtCore, QtGui, QtWidgets

from labdefense.ai_assistant import AIAssistant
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
        assert scroll_areas[0].horizontalScrollBarPolicy() == QtCore.Qt.ScrollBarAlwaysOff
        assert len(dialog.findChildren(QtWidgets.QSizeGrip)) >= 1
        assert dialog.width() >= 600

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


def test_update_live_transcript_preserves_dictation_prefix():
    _ensure_qapp()
    hud = StealthHUD({"stealth_mode": False})
    try:
        hud.update_live_transcript("🎙 Привіт світ")
        assert hud.live_caption_label.isHidden() is False
        assert hud.live_caption_label.text() == "🎙 Привіт світ"

        hud.update_live_transcript("Тестове питання")
        assert hud.live_caption_label.text() == "⚡ Live: Тестове питання"
    finally:
        hud.close()


def test_transcribe_audio_forwards_on_chunk():
    assistant = AIAssistant(api_key="test-key")
    cb = MagicMock()
    with patch.object(assistant, "_stream_with_fallback", return_value="розпізнаний текст") as mock_stream:
        out = assistant.transcribe_audio(b"RIFF....", on_chunk=cb)
    assert out == "розпізнаний текст"
    assert mock_stream.call_args.kwargs["on_chunk"] is cb


def test_hud_font_size_range_up_to_36_and_settings_spinbox():
    _ensure_qapp()
    hud = StealthHUD({"stealth_mode": False, "hud_font_size": 30})
    try:
        assert hud.hud_font_size == 30
        hud._adjust_font_size(10)
        assert hud.hud_font_size == 36
        hud._adjust_font_size(-30)
        assert hud.hud_font_size == 10

        hud._adjust_font_size(22)  # 32px
        assert hud.hud_font_size == 32
        rendered = hud._format_markdown_to_html(
            "Почуто: Тест\nСкажи зараз: Коротко.\nДодати:\n```python\nx = 1\n```"
        )
        assert "font-size: 34px;" in rendered
        assert "font-size: 31px;" in rendered

        dlg = SettingsDialog({"stealth_mode": False, "hud_font_size": 28})
        try:
            assert dlg.input_font_size.minimum() == 10
            assert dlg.input_font_size.maximum() == 36
            assert dlg.input_font_size.value() == 28
            dlg.input_font_size.setValue(35)
            assert dlg.get_values()["hud_font_size"] == 35
        finally:
            dlg.close()
    finally:
        hud.close()


def test_hud_edge_resize_hit_test_and_geometry_anchoring():
    _ensure_qapp()
    hud = StealthHUD({"stealth_mode": False, "hud_width": 600, "hud_height": 500})
    try:
        hud.setGeometry(200, 150, 600, 500)
        assert hud._hit_test_resize_edges(QtCore.QPoint(2, 250)) == "L"
        assert hud._hit_test_resize_edges(QtCore.QPoint(598, 250)) == "R"
        assert hud._hit_test_resize_edges(QtCore.QPoint(300, 2)) == "T"
        assert hud._hit_test_resize_edges(QtCore.QPoint(300, 498)) == "B"
        assert hud._hit_test_resize_edges(QtCore.QPoint(2, 2)) == "TL"
        assert hud._hit_test_resize_edges(QtCore.QPoint(598, 2)) == "TR"
        assert hud._hit_test_resize_edges(QtCore.QPoint(2, 498)) == "BL"
        assert hud._hit_test_resize_edges(QtCore.QPoint(598, 498)) == "BR"
        assert hud._hit_test_resize_edges(QtCore.QPoint(300, 250)) == ""

        # Collapsed mode only allows horizontal resizing
        hud.is_collapsed = True
        assert hud._hit_test_resize_edges(QtCore.QPoint(2, 2)) == "L"
        assert hud._hit_test_resize_edges(QtCore.QPoint(300, 2)) == ""
        hud.is_collapsed = False

        # Dragging top-left corner anchors bottom-right and respects min size
        hud._resize_edges = "TL"
        hud._resize_start_global_pos = QtCore.QPoint(200, 150)
        hud._resize_start_geom = QtCore.QRect(200, 150, 600, 500)
        hud._apply_edge_resize(QtCore.QPoint(160, 120))
        assert hud.geometry() == QtCore.QRect(160, 120, 640, 530)

        # Trying to shrink below 550x400 clamps cleanly
        hud._apply_edge_resize(QtCore.QPoint(500, 450))
        assert hud.width() == 550
        assert hud.height() == 400
    finally:
        hud.close()


def test_stealth_mode_suppresses_pointing_and_resize_cursors():
    _ensure_qapp()
    hud = StealthHUD({"stealth_mode": True})
    try:
        assert hud.btn_settings.cursor().shape() == QtCore.Qt.ArrowCursor
        assert hud.btn_live.cursor().shape() == QtCore.Qt.ArrowCursor
        assert hud.size_grip.cursor().shape() == QtCore.Qt.ArrowCursor

        # Hovering a resize edge while stealth is ON must not leak a resize cursor
        hud.setGeometry(100, 100, 600, 500)
        move_ev = QtGui.QMouseEvent(
            QtCore.QEvent.MouseMove,
            QtCore.QPointF(2, 250),
            hud.mapToGlobal(QtCore.QPoint(2, 250)),
            QtCore.Qt.NoButton,
            QtCore.Qt.NoButton,
            QtCore.Qt.NoModifier,
        )
        hud.eventFilter(hud, move_ev)
        assert hud.cursor().shape() == QtCore.Qt.ArrowCursor

        # Turning stealth OFF restores interactive cursors
        hud._toggle_stealth_mode()
        assert hud.stealth_enabled is False
        assert hud.btn_settings.cursor().shape() == QtCore.Qt.PointingHandCursor
        assert hud.size_grip.cursor().shape() == QtCore.Qt.SizeFDiagCursor
    finally:
        hud.close()
