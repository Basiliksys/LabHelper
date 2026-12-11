import re
import sys
import html
import ctypes
import threading
from pathlib import Path
from PyQt5 import QtCore, QtGui, QtWidgets
from typing import Callable, Optional

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from labdefense.config import APP_VERSION, SUPPORTED_MODELS, LIVE_MODELS, normalize_model_name, upsert_lab_profile
from labdefense.answer_parser import parse_answer, verify_code_reference
from labdefense.dropdown import Dropdown
from labdefense.process_audio import list_audio_apps
from labdefense.updater import check_for_update

# Win32 Constants for stealth screen sharing
WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011  # Windows 10 version 2004+

MIN_HUD_FONT_SIZE = 10
MAX_HUD_FONT_SIZE = 36
RESIZE_MARGIN = 7


CLOSE_BUTTON_STYLE = """
    QPushButton {
        background: rgba(255, 75, 75, 30);
        border: 1px solid rgba(255, 75, 75, 60);
        border-radius: 4px;
        color: #ff9999;
        font-size: 13px;
        font-weight: bold;
        padding: 1px 7px;
    }
    QPushButton:hover {
        background: rgba(255, 75, 75, 80);
        color: #ffffff;
    }
"""


def apply_window_stealth(widget: QtWidgets.QWidget, enable: bool = True) -> bool:
    """Applies Windows API WDA_EXCLUDEFROMCAPTURE to hide a window from Zoom/Meet/OBS."""
    try:
        hwnd = int(widget.winId())
        try:
            pref = ctypes.c_int(2)  # DWMWCP_ROUND = 2
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)
        except Exception:
            pass

        flag = WDA_EXCLUDEFROMCAPTURE if enable else WDA_NONE
        res = ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, flag)
        return bool(res)
    except Exception as e:
        print(f"[StealthHUD] Error applying stealth mode: {e}")
        return False


def _short_model_name(model_name: str) -> str:
    if not model_name:
        return "auto"
    short = model_name.replace("gemini-", "")
    short = short.replace("-flash-lite", "-lite")
    return short


class StealthHUD(QtWidgets.QWidget):
    signal_status = QtCore.pyqtSignal(str, str)  # text, color
    signal_stream_update = QtCore.pyqtSignal(str)
    signal_answer = QtCore.pyqtSignal(str)
    signal_level = QtCore.pyqtSignal(float)
    signal_toggle_visibility = QtCore.pyqtSignal()
    signal_clear = QtCore.pyqtSignal()
    signal_toggle_listen = QtCore.pyqtSignal()
    signal_focus_input = QtCore.pyqtSignal()
    signal_ask_clipboard = QtCore.pyqtSignal()
    signal_ask_screen = QtCore.pyqtSignal()
    signal_model_used = QtCore.pyqtSignal(str)
    signal_live_transcript = QtCore.pyqtSignal(str)
    signal_dictation_text = QtCore.pyqtSignal(str)
    signal_toggle_dictation = QtCore.pyqtSignal()
    signal_target_app_lost = QtCore.pyqtSignal(str)
    signal_update_available = QtCore.pyqtSignal(object)
    signal_update_status = QtCore.pyqtSignal(str)
    signal_request_close = QtCore.pyqtSignal()

    def __init__(
        self,
        config: dict,
        on_ask_text: Optional[Callable[[str], None]] = None,
        on_ask_screen: Optional[Callable[[str, bytes], None]] = None,
        on_generate_questions: Optional[Callable[[], None]] = None,
        on_generate_summary: Optional[Callable[[], None]] = None,
        on_generate_review: Optional[Callable[[], None]] = None,
        on_change_mode: Optional[Callable[[str], None]] = None,
        on_toggle_listen: Optional[Callable[[bool], None]] = None,
        on_toggle_live: Optional[Callable[[bool], None]] = None,
        on_force_answer: Optional[Callable[[], None]] = None,
        on_change_source: Optional[Callable[[str], None]] = None,
        on_change_wait_mode: Optional[Callable[[str], None]] = None,
        on_toggle_dictation: Optional[Callable[[bool], None]] = None,
        on_change_target_app: Optional[Callable[[Optional[int], str], None]] = None,
        on_start_update: Optional[Callable[[object], None]] = None,
        on_clear_history: Optional[Callable[[], None]] = None,
        on_save_config: Optional[Callable[[dict], None]] = None,
        on_reload_context: Optional[Callable[[], str]] = None,
        on_reset_stats: Optional[Callable[[], None]] = None,
        on_close_app: Optional[Callable[[], None]] = None,
        on_list_microphones: Optional[Callable[[], Optional[list[str]]]] = None,
    ):
        super().__init__()
        self.config = config
        self.on_ask_text = on_ask_text
        self.on_ask_screen = on_ask_screen
        self.on_generate_questions = on_generate_questions
        self.on_generate_summary = on_generate_summary
        self.on_generate_review = on_generate_review
        self.on_change_mode = on_change_mode
        self.on_toggle_listen = on_toggle_listen
        self.on_toggle_live = on_toggle_live
        self.on_force_answer = on_force_answer
        self.on_change_source = on_change_source
        self.on_change_wait_mode = on_change_wait_mode
        self.on_toggle_dictation = on_toggle_dictation
        self.on_change_target_app = on_change_target_app
        self.on_start_update = on_start_update
        self.on_clear_history = on_clear_history
        self.on_save_config = on_save_config
        self.on_reload_context = on_reload_context
        self.on_reset_stats = on_reset_stats
        self.on_close_app = on_close_app
        self.on_list_microphones = on_list_microphones

        self.stealth_enabled = bool(self.config.get("stealth_mode", True))
        self.always_on_top = bool(self.config.get("always_on_top", True))
        self.is_collapsed = False
        self._expanded_height: Optional[int] = None
        self.live_enabled = bool(self.config.get("live_mode_enabled", False))
        self.audio_source = self.config.get("audio_source", "both")
        raw_wait_mode = self.config.get("vad_wait_mode", "fast")
        self.wait_mode = raw_wait_mode if raw_wait_mode in ("fast", "long", "manual") else "fast"
        self.is_dictating = False
        self._pending_release = None
        self.assistant_mode = (
            self.config.get("assistant_mode", "defense")
            if self.config.get("assistant_mode") in ("defense", "dub", "chat")
            else "defense"
        )
        self.active_model_name = normalize_model_name(self.config.get("gemini_model"))
        self.hud_font_size = max(
            MIN_HUD_FONT_SIZE,
            min(MAX_HUD_FONT_SIZE, int(self.config.get("hud_font_size", 13))),
        )

        self.is_stealth_active = False
        self.is_listening = bool(self.config.get("auto_start_listening", False))
        self._last_status_text = "Слухаю" if self.is_listening else "Пауза"
        self._last_status_color = "#00e676" if self.is_listening else "#ffaa00"
        self.drag_position = None
        self._resize_edges = ""
        self._resize_start_global_pos: Optional[QtCore.QPoint] = None
        self._resize_start_geom: Optional[QtCore.QRect] = None
        self._pointer_widgets: list[QtWidgets.QWidget] = []
        self._completed_html = ""
        self.context_text = ""
        self._copied_code_blocks: list[str] = []
        self._copied_answers: list[str] = []

        self._resize_save_timer = QtCore.QTimer(self)
        self._resize_save_timer.setSingleShot(True)
        self._resize_save_timer.timeout.connect(self._persist_window_size)

        self._pending_stream_markdown: Optional[str] = None
        self._stream_render_timer = QtCore.QTimer(self)
        self._stream_render_timer.setSingleShot(True)
        self._stream_render_timer.timeout.connect(self._flush_stream_chunk)

        self._init_ui()
        self._connect_signals()
        QtWidgets.QApplication.instance().installEventFilter(self)

    def _build_window_flags(self):
        flags = QtCore.Qt.FramelessWindowHint | QtCore.Qt.Tool
        if self.always_on_top:
            flags |= QtCore.Qt.WindowStaysOnTopHint
        return flags

    def _init_ui(self):
        self.setWindowFlags(self._build_window_flags())
        self.setMinimumSize(550, 400)
        self.setMouseTracking(True)
        self.setWindowOpacity(self.config.get("hud_opacity", 0.92))
        screen_obj = QtWidgets.QApplication.primaryScreen()
        avail = screen_obj.availableGeometry() if screen_obj is not None else QtCore.QRect(0, 0, 1920, 1080)
        init_w = max(550, min(avail.width(), int(self.config.get("hud_width", 560))))
        init_h = max(400, min(avail.height(), int(self.config.get("hud_height", 560))))
        self.resize(init_w, init_h)
        self.setStyleSheet("""
            StealthHUD {
                background-color: #12151c;
            }
            QListView#dropdownList {
                background-color: #181c26;
                color: #eef2f7;
                border: 1px solid #334155;
                outline: none;
                border-radius: 6px;
                padding: 4px;
                font-size: 11px;
            }
            QListView#dropdownList::item {
                padding: 5px 8px;
                min-height: 20px;
                border-radius: 4px;
            }
            QListView#dropdownList::item:hover {
                background: #242c3a;
                color: #ffffff;
            }
            QListView#dropdownList::item:selected {
                color: #f8fafc;
                background: #253d5f;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 6px;
                margin: 2px 0;
            }
            QScrollBar::handle:vertical {
                background: rgba(148, 163, 184, 70);
                border-radius: 3px;
                min-height: 24px;
            }
            QScrollBar::handle:vertical:hover {
                background: rgba(148, 163, 184, 120);
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
                background: transparent;
            }
        """)

        screen = QtWidgets.QApplication.primaryScreen().geometry()
        self.move(max(0, screen.width() - self.width() - 30), 60)

        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        self.container = QtWidgets.QFrame(self)
        self.container.setObjectName("container")
        self.container.setMouseTracking(True)
        self.container.setStyleSheet("""
            #container {
                background-color: #12151c;
                border: 1px solid rgba(255, 255, 255, 30);
                border-radius: 8px;
            }
        """)

        container_layout = QtWidgets.QVBoxLayout(self.container)
        container_layout.setContentsMargins(12, 9, 12, 6)
        container_layout.setSpacing(6)

        # 1. Title Bar (Row 1): Status + Live/Stealth + Window Controls
        header_row1 = QtWidgets.QHBoxLayout()
        header_row1.setSpacing(5)

        self.indicator = QtWidgets.QLabel("●")
        self.indicator.setStyleSheet("color: #00e676; font-size: 12px;")

        self.title_label = QtWidgets.QLabel("LabDefense")
        self.title_label.setStyleSheet("color: #e0e6ed; font-weight: bold; font-size: 12px;")

        self.status_label = QtWidgets.QLabel()
        self.status_label.setStyleSheet("color: #8da2b5; font-size: 11px;")

        self.stealth_badge = QtWidgets.QPushButton("STEALTH: ON")
        self.stealth_badge.setCursor(QtCore.Qt.PointingHandCursor)
        self.stealth_badge.setToolTip("Приховати від демонстрації екрана та скріншотів (Увімк/Вимк)")
        self.stealth_badge.clicked.connect(self._toggle_stealth_mode)

        self.btn_live = QtWidgets.QPushButton("⚡ Live")
        self.btn_live.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_live.setToolTip("Увімкнути/вимкнути Live API (потокова транскрипція або прямий WebSocket-діалог)")
        self.btn_live.clicked.connect(self._toggle_live_mode)
        self._update_live_button_ui()

        btn_style = """
            QPushButton {
                background: rgba(255, 255, 255, 11);
                border: 1px solid rgba(255, 255, 255, 20);
                border-radius: 5px;
                color: #d6dde6;
                font-size: 11px;
                padding: 3px 8px;
                min-height: 18px;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 26);
                color: #ffffff;
            }
        """
        self.btn_font_down = QtWidgets.QPushButton("A-")
        self.btn_font_down.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_font_down.setToolTip("Зменшити шрифт відповіді")
        self.btn_font_down.setStyleSheet(btn_style)
        self.btn_font_down.clicked.connect(lambda: self._adjust_font_size(-1))

        self.btn_font_up = QtWidgets.QPushButton("A+")
        self.btn_font_up.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_font_up.setToolTip("Збільшити шрифт відповіді")
        self.btn_font_up.setStyleSheet(btn_style)
        self.btn_font_up.clicked.connect(lambda: self._adjust_font_size(1))

        self.btn_source = QtWidgets.QPushButton()
        self.btn_source.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_source.setToolTip("Джерело звуку: ПК + Мікрофон / Тільки ПК / Тільки Мікрофон")
        self.btn_source.setStyleSheet(btn_style)
        self.btn_source.clicked.connect(self._cycle_audio_source)
        self._update_source_button_label()

        self.btn_force = QtWidgets.QPushButton("Відповідь")
        self.btn_force.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_force.setToolTip("Примусово обробити запитане зараз (Ctrl+Shift+Space)")
        self.btn_force.setStyleSheet(btn_style)
        self.btn_force.clicked.connect(self._handle_force_answer)

        self.btn_listen = QtWidgets.QPushButton("Пауза" if self.is_listening else "Старт")
        self.btn_listen.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_listen.setToolTip("Пауза / Старт прослуховування (Ctrl+Shift+L)")
        self.btn_listen.setStyleSheet(btn_style)
        self.btn_listen.clicked.connect(self._toggle_listening)

        self.btn_clear = QtWidgets.QPushButton("Очистити")
        self.btn_clear.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_clear.setToolTip("Очистити екран та історію (Ctrl+Shift+C)")
        self.btn_clear.setStyleSheet(btn_style)
        self.btn_clear.clicked.connect(self.clear_content)

        self.btn_settings = QtWidgets.QPushButton("⚙")
        self.btn_settings.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_settings.setToolTip("Налаштування API ключа, моделі, профілів та файлів")
        self.btn_settings.setStyleSheet(btn_style)
        self.btn_settings.clicked.connect(self._open_settings)

        self.btn_wait_mode = QtWidgets.QPushButton()
        self.btn_wait_mode.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_wait_mode.clicked.connect(self._cycle_wait_mode)
        self._update_wait_mode_button_ui()

        self.btn_pin = QtWidgets.QPushButton("📌")
        self.btn_pin.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_pin.clicked.connect(self._toggle_always_on_top)
        self._update_pin_button_ui()

        self.btn_collapse = QtWidgets.QPushButton("—")
        self.btn_collapse.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_collapse.setToolTip("Згорнути в компактну смужку")
        self.btn_collapse.setStyleSheet(btn_style)
        self.btn_collapse.clicked.connect(self._toggle_collapsed)

        self.btn_close = QtWidgets.QPushButton("×")
        self.btn_close.setStyleSheet(CLOSE_BUTTON_STYLE)
        self.btn_close.clicked.connect(self.close)

        header_row1.addWidget(self.indicator)
        header_row1.addWidget(self.title_label)
        header_row1.addWidget(self.status_label)
        header_row1.addStretch()
        header_row1.addWidget(self.btn_live)
        header_row1.addWidget(self.stealth_badge)
        header_row1.addWidget(self.btn_settings)
        header_row1.addWidget(self.btn_pin)
        header_row1.addWidget(self.btn_collapse)
        header_row1.addWidget(self.btn_close)

        self.combo_app = Dropdown(on_before_popup=self._refresh_audio_apps, min_popup_width=240)
        self.combo_app.setCursor(QtCore.Qt.PointingHandCursor)
        self.combo_app.setToolTip("Програма для прослуховування (замість загального звуку ПК)")
        self.combo_app.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_app.setMinimumContentsLength(11)
        self.combo_app.setFixedHeight(26)
        self.combo_app.setMaximumWidth(145)
        self.combo_app.setStyleSheet("""
            QComboBox {
                background: rgba(255, 255, 255, 11);
                border: 1px solid rgba(255, 255, 255, 20);
                border-radius: 5px;
                color: #d6dde6;
                font-size: 11px;
                padding: 2px 6px;
            }
            QComboBox:hover {
                background: rgba(255, 255, 255, 26);
                color: #ffffff;
            }
            QComboBox::drop-down {
                border: none;
                width: 14px;
            }
        """)
        self.combo_app.addItem("🔊 Усі програми", None)
        self.combo_app.currentIndexChanged.connect(self._on_target_app_changed)

        header_row2 = QtWidgets.QHBoxLayout()
        header_row2.setSpacing(5)
        header_row2.addWidget(self.btn_source)
        header_row2.addWidget(self.combo_app)
        header_row2.addWidget(self.btn_wait_mode)
        header_row2.addStretch()
        header_row2.addWidget(self.btn_listen)
        header_row2.addWidget(self.btn_force)
        header_row2.addWidget(self.btn_clear)

        container_layout.addLayout(header_row1)

        self.body_widget = QtWidgets.QWidget()
        body_layout = QtWidgets.QVBoxLayout(self.body_widget)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(6)
        body_layout.addLayout(header_row2)

        # Optional Auto-Update Banner (hidden until a newer GitHub Release is detected)
        self.update_banner = QtWidgets.QFrame()
        self.update_banner.setStyleSheet(
            "QFrame { background: #172554; border: 1px solid #3b82f6; border-radius: 5px; }"
        )
        update_layout = QtWidgets.QHBoxLayout(self.update_banner)
        update_layout.setContentsMargins(8, 4, 6, 4)
        update_layout.setSpacing(6)
        self.update_label = QtWidgets.QLabel("Доступне оновлення")
        self.update_label.setStyleSheet("color: #dbeafe; font-size: 11px; border: none;")
        self.btn_install_update = QtWidgets.QPushButton("Оновити")
        self.btn_install_update.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_install_update.setStyleSheet(
            "QPushButton { background: #2563eb; border: none; border-radius: 3px; "
            "color: white; font-size: 11px; font-weight: bold; padding: 2px 8px; }"
            "QPushButton:hover { background: #1d4ed8; }"
        )
        self.btn_install_update.clicked.connect(self._handle_install_update)
        self.btn_dismiss_update = QtWidgets.QPushButton("×")
        self.btn_dismiss_update.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_dismiss_update.setStyleSheet(
            "QPushButton { background: transparent; border: none; color: #93c5fd; "
            "font-size: 13px; font-weight: bold; padding: 0px 4px; }"
            "QPushButton:hover { color: #ffffff; }"
        )
        self.btn_dismiss_update.clicked.connect(self.update_banner.hide)
        update_layout.addWidget(self.update_label, 1)
        update_layout.addWidget(self.btn_install_update)
        update_layout.addWidget(self.btn_dismiss_update)
        self.update_banner.setVisible(False)
        body_layout.addWidget(self.update_banner)

        # 2. Main Answer Display
        self.text_display = QtWidgets.QTextBrowser()
        self.text_display.setOpenExternalLinks(False)
        self.text_display.setOpenLinks(False)
        self.text_display.anchorClicked.connect(self._handle_anchor_clicked)
        self._apply_display_font_size()
        body_layout.addWidget(self.text_display)

        # 3. Audio level progress bar
        self.level_bar = QtWidgets.QProgressBar()
        self.level_bar.setRange(0, 100)
        self.level_bar.setValue(0)
        self.level_bar.setFixedHeight(3)
        self.level_bar.setTextVisible(False)
        self.level_bar.setStyleSheet("""
            QProgressBar {
                background: rgba(255, 255, 255, 10);
                border: none;
            }
            QProgressBar::chunk {
                background: #00e676;
            }
        """)
        body_layout.addWidget(self.level_bar)

        # 3b. Live interim transcription caption bar (visible only while Live transcripts arrive)
        self.live_caption_label = QtWidgets.QLabel("")
        self.live_caption_label.setWordWrap(True)
        self.live_caption_label.setStyleSheet(
            "background: #10202b; color: #67e8f9; font-size: 11px; "
            "padding: 4px 8px; border-radius: 4px; border: 1px solid rgba(34, 211, 238, 45);"
        )
        self.live_caption_label.setVisible(False)
        body_layout.addWidget(self.live_caption_label)

        # 4. Quick Actions Bar (Mode Switch + Smart Queries + Clipboard + Screen + Refresh)
        actions_layout = QtWidgets.QHBoxLayout()
        actions_layout.setSpacing(4)

        quick_btn_style = """
            QPushButton {
                background: rgba(255, 255, 255, 9);
                border: 1px solid rgba(255, 255, 255, 20);
                border-radius: 4px;
                color: #cbd5e1;
                font-size: 11px;
                padding: 3px 6px;
            }
            QPushButton:hover {
                background: rgba(255, 255, 255, 24);
                color: #ffffff;
            }
        """

        self.btn_mode = QtWidgets.QPushButton()
        self.btn_mode.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_mode.setToolTip(
            "Перемкнути режим AI: 'Суфлер' (по лабі) ↔ 'Дубляж' (без файлів, для будь-якої розмови) ↔ 'Чат' (детальний AI)"
        )
        self.btn_mode.clicked.connect(self._toggle_assistant_mode)

        self.btn_quick_questions = QtWidgets.QPushButton("🎯 Питання")
        self.btn_quick_questions.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_quick_questions.setToolTip("Згенерувати 5 імовірних питань викладача по цій лабі")
        self.btn_quick_questions.setStyleSheet(quick_btn_style)
        self.btn_quick_questions.clicked.connect(self._handle_quick_questions)

        self.btn_quick_summary = QtWidgets.QPushButton("📋 Огляд")
        self.btn_quick_summary.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_quick_summary.setToolTip("Короткий огляд коду, алгоритмів та вступне слово")
        self.btn_quick_summary.setStyleSheet(quick_btn_style)
        self.btn_quick_summary.clicked.connect(self._handle_quick_summary)

        self.btn_review = QtWidgets.QPushButton("🔍 Рев'ю")
        self.btn_review.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_review.setToolTip("Знайти потенційні баги, слабкі місця та питання «на засипку»")
        self.btn_review.setStyleSheet(quick_btn_style)
        self.btn_review.clicked.connect(self._handle_quick_review)

        self.btn_clipboard = QtWidgets.QPushButton("📎 Буфер")
        self.btn_clipboard.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_clipboard.setToolTip("Запитати по скопійованому тексту з буфера обміну (Ctrl+Shift+V)")
        self.btn_clipboard.setStyleSheet(quick_btn_style)
        self.btn_clipboard.clicked.connect(self._handle_ask_clipboard)

        self.btn_screen = QtWidgets.QPushButton("📸 Екран")
        self.btn_screen.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_screen.setToolTip(
            "Зробити скріншот екрана (без цього вікна) і надіслати в Gemini (Ctrl+Shift+S)"
        )
        self.btn_screen.setStyleSheet(quick_btn_style)
        self.btn_screen.clicked.connect(self._handle_ask_screen)

        self.btn_refresh = QtWidgets.QPushButton("🔄")
        self.btn_refresh.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_refresh.setToolTip("Перезавантажити файли лабораторної з диска")
        self.btn_refresh.setStyleSheet(quick_btn_style)
        self.btn_refresh.clicked.connect(self._handle_manual_refresh)

        actions_layout.addWidget(self.btn_mode)
        actions_layout.addWidget(self.btn_quick_questions)
        actions_layout.addWidget(self.btn_quick_summary)
        actions_layout.addWidget(self.btn_review)
        actions_layout.addWidget(self.btn_clipboard)
        actions_layout.addWidget(self.btn_screen)
        actions_layout.addWidget(self.btn_refresh)
        actions_layout.addStretch()
        actions_layout.addWidget(self.btn_font_down)
        actions_layout.addWidget(self.btn_font_up)

        body_layout.addLayout(actions_layout)

        # 5. Quick input for manual question
        input_layout = QtWidgets.QHBoxLayout()
        input_layout.setSpacing(6)

        self.input_field = QtWidgets.QLineEdit()
        self.input_field.setStyleSheet("""
            QLineEdit {
                background-color: #1c1f26;
                border: 1px solid rgba(255, 255, 255, 20);
                border-radius: 4px;
                color: #ffffff;
                padding: 5px 8px;
                font-size: 12px;
            }
            QLineEdit:focus {
                border: 1px solid #4da3ff;
            }
        """)
        self.input_field.returnPressed.connect(self._handle_manual_ask)

        self.btn_dictate = QtWidgets.QPushButton("🎙")
        self.btn_dictate.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_dictate.setToolTip("Голосове диктування в поле вводу (Ctrl+Shift+D)")
        self.btn_dictate.clicked.connect(self._toggle_dictation)
        self._update_dictate_button_ui()

        self.btn_send = QtWidgets.QPushButton("OK")
        self.btn_send.setStyleSheet("""
            QPushButton {
                background: #2563eb;
                border: none;
                border-radius: 4px;
                color: white;
                font-size: 12px;
                padding: 5px 12px;
            }
            QPushButton:hover {
                background: #1d4ed8;
            }
        """)
        self.btn_send.clicked.connect(self._handle_manual_ask)

        input_layout.addWidget(self.input_field)
        input_layout.addWidget(self.btn_dictate)
        input_layout.addWidget(self.btn_send)
        body_layout.addLayout(input_layout)

        # 6. Thin resize grip row
        grip_layout = QtWidgets.QHBoxLayout()
        grip_layout.setContentsMargins(0, 0, 0, 0)
        grip_layout.addStretch()
        self.size_grip = QtWidgets.QSizeGrip(self.container)
        self.size_grip.setFixedSize(12, 10)
        self.size_grip.setStyleSheet("background: transparent;")
        grip_layout.addWidget(self.size_grip)
        body_layout.addLayout(grip_layout)

        container_layout.addWidget(self.body_widget)
        main_layout.addWidget(self.container)

        self._pointer_widgets = [
            self.stealth_badge,
            self.btn_live,
            self.btn_font_down,
            self.btn_font_up,
            self.btn_source,
            self.combo_app,
            self.btn_wait_mode,
            self.btn_force,
            self.btn_listen,
            self.btn_clear,
            self.btn_settings,
            self.btn_pin,
            self.btn_collapse,
            self.btn_close,
            self.btn_mode,
            self.btn_quick_questions,
            self.btn_quick_summary,
            self.btn_review,
            self.btn_clipboard,
            self.btn_screen,
            self.btn_refresh,
            self.btn_dictate,
            self.btn_send,
            self.btn_install_update,
            self.btn_dismiss_update,
        ]
        for _btn in self._pointer_widgets:
            _btn.setFocusPolicy(QtCore.Qt.NoFocus)

        self._sync_stealth_cursors()
        self._update_mode_ui()
        if self.is_listening:
            self.update_status("Слухаю", "#00e676")
        else:
            self.update_status("Пауза", "#ffaa00")

    def _connect_signals(self):
        self.signal_status.connect(self.update_status)
        self.signal_stream_update.connect(self.display_stream_chunk)
        self.signal_answer.connect(self.display_answer)
        self.signal_level.connect(self.update_audio_level)
        self.signal_toggle_visibility.connect(self._toggle_visibility_slot)
        self.signal_clear.connect(self.clear_content)
        self.signal_toggle_listen.connect(self._toggle_listening)
        self.signal_focus_input.connect(self._focus_input_slot)
        self.signal_ask_clipboard.connect(self._handle_ask_clipboard)
        self.signal_ask_screen.connect(self._handle_ask_screen)
        self.signal_model_used.connect(self._on_model_used_slot)
        self.signal_live_transcript.connect(self.update_live_transcript)
        self.signal_dictation_text.connect(self.append_dictated_text)
        self.signal_toggle_dictation.connect(self._toggle_dictation)
        self.signal_target_app_lost.connect(self._on_target_app_lost_slot)
        self.signal_update_available.connect(self.show_update_available)
        self.signal_update_status.connect(self.set_update_progress)
        self.signal_request_close.connect(self.close)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.ToolTip and (
            self.stealth_enabled or not self.config.get("show_hover_tooltips", True)
        ):
            event.accept()
            return True
        if watched in (self, self.container):
            etype = event.type()
            if etype == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
                local_pos = self.mapFromGlobal(event.globalPos())
                edges = self._hit_test_resize_edges(local_pos)
                if edges:
                    self._resize_edges = edges
                    self._resize_start_global_pos = event.globalPos()
                    self._resize_start_geom = self.geometry()
                    event.accept()
                    return True
            elif etype == QtCore.QEvent.MouseMove:
                if self._resize_edges and (event.buttons() & QtCore.Qt.LeftButton):
                    self._apply_edge_resize(event.globalPos())
                    event.accept()
                    return True
                if event.buttons() == QtCore.Qt.NoButton:
                    if self.stealth_enabled:
                        self.unsetCursor()
                        self.container.unsetCursor()
                    else:
                        local_pos = self.mapFromGlobal(event.globalPos())
                        cursor_shape = self._cursor_for_edges(self._hit_test_resize_edges(local_pos))
                        if cursor_shape is not None:
                            self.setCursor(cursor_shape)
                            self.container.setCursor(cursor_shape)
                        else:
                            self.unsetCursor()
                            self.container.unsetCursor()
            elif etype == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton:
                if self._resize_edges:
                    self._resize_edges = ""
                    self._resize_start_global_pos = None
                    self._resize_start_geom = None
                    self._resize_save_timer.start(200)
                    event.accept()
                    return True
            elif etype == QtCore.QEvent.Leave and not self._resize_edges:
                self.unsetCursor()
                self.container.unsetCursor()
        if event.type() == QtCore.QEvent.KeyPress and watched in (
            self, self.input_field, self.text_display
        ):
            mods = event.modifiers()
            if (
                event.key() == QtCore.Qt.Key_Space
                and (mods & QtCore.Qt.ControlModifier)
                and (mods & QtCore.Qt.ShiftModifier)
            ):
                return True
        return super().eventFilter(watched, event)

    def _apply_display_font_size(self):
        self.text_display.setStyleSheet(f"""
            QTextBrowser {{
                background-color: #0e1015;
                border: 1px solid rgba(255, 255, 255, 14);
                border-radius: 6px;
                color: #e6edf3;
                font-family: 'Segoe UI', sans-serif;
                font-size: {self.hud_font_size}px;
                padding: 8px;
            }}
        """)

    def _adjust_font_size(self, delta: int):
        new_size = max(MIN_HUD_FONT_SIZE, min(MAX_HUD_FONT_SIZE, self.hud_font_size + delta))
        if new_size == self.hud_font_size:
            return
        self.hud_font_size = new_size
        self.config["hud_font_size"] = new_size
        self._apply_display_font_size()
        if self.on_save_config:
            self.on_save_config(self.config)

    def _hit_test_resize_edges(self, local_pos: QtCore.QPoint) -> str:
        """Returns combination of 'L', 'R', 'T', 'B' if local_pos is within RESIZE_MARGIN of a window edge."""
        w = self.width()
        h = self.height()
        x = local_pos.x()
        y = local_pos.y()
        if x < 0 or y < 0 or x > w or y > h:
            return ""
        edges = ""
        if not self.is_collapsed and y <= RESIZE_MARGIN:
            edges += "T"
        elif not self.is_collapsed and y >= h - RESIZE_MARGIN:
            edges += "B"
        if x <= RESIZE_MARGIN:
            edges += "L"
        elif x >= w - RESIZE_MARGIN:
            edges += "R"
        return edges

    @staticmethod
    def _cursor_for_edges(edges: str) -> Optional[QtCore.Qt.CursorShape]:
        if edges in ("TL", "BR"):
            return QtCore.Qt.SizeFDiagCursor
        if edges in ("TR", "BL"):
            return QtCore.Qt.SizeBDiagCursor
        if edges in ("L", "R"):
            return QtCore.Qt.SizeHorCursor
        if edges in ("T", "B"):
            return QtCore.Qt.SizeVerCursor
        return None

    def _apply_edge_resize(self, global_pos: QtCore.QPoint):
        if not self._resize_edges or self._resize_start_global_pos is None or self._resize_start_geom is None:
            return
        delta = global_pos - self._resize_start_global_pos
        rect = QtCore.QRect(self._resize_start_geom)
        min_w = max(1, self.minimumWidth())
        min_h = max(1, self.minimumHeight())

        if "L" in self._resize_edges:
            new_left = min(rect.left() + delta.x(), rect.right() - min_w + 1)
            rect.setLeft(new_left)
        elif "R" in self._resize_edges:
            new_right = max(rect.right() + delta.x(), rect.left() + min_w - 1)
            rect.setRight(new_right)

        if "T" in self._resize_edges:
            new_top = min(rect.top() + delta.y(), rect.bottom() - min_h + 1)
            rect.setTop(new_top)
        elif "B" in self._resize_edges:
            new_bottom = max(rect.bottom() + delta.y(), rect.top() + min_h - 1)
            rect.setBottom(new_bottom)

        self.setGeometry(rect)

    def _sync_stealth_cursors(self):
        """Replaces pointing-hand / resize cursors with ArrowCursor in stealth mode so cursor shape never leaks."""
        btn_cursor = QtCore.Qt.ArrowCursor if self.stealth_enabled else QtCore.Qt.PointingHandCursor
        for widget in getattr(self, "_pointer_widgets", ()):
            widget.setCursor(btn_cursor)
        if hasattr(self, "size_grip"):
            self.size_grip.setCursor(
                QtCore.Qt.ArrowCursor if self.stealth_enabled else QtCore.Qt.SizeFDiagCursor
            )
        if self.stealth_enabled:
            self.unsetCursor()
            if hasattr(self, "container"):
                self.container.unsetCursor()

    def _persist_window_size(self):
        if self.is_collapsed:
            return
        self.config["hud_width"] = self.width()
        self.config["hud_height"] = self.height()
        if self.on_save_config:
            self.on_save_config(self.config)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.isVisible():
            self._resize_save_timer.start(500)

    def _handle_anchor_clicked(self, url: QtCore.QUrl):
        target = url.toString()
        if target.startswith("copycode:"):
            try:
                idx = int(target.split(":", 1)[1])
                if 0 <= idx < len(self._copied_code_blocks):
                    QtWidgets.QApplication.clipboard().setText(self._copied_code_blocks[idx])
                    self._flash_copied_status("Скопійовано код!")
            except (ValueError, IndexError):
                pass
            return

        if target.startswith("copyans:"):
            try:
                idx = int(target.split(":", 1)[1])
                if 0 <= idx < len(self._copied_answers):
                    QtWidgets.QApplication.clipboard().setText(self._copied_answers[idx])
                    self._flash_copied_status("Скопійовано відповідь!")
            except (ValueError, IndexError):
                pass
            return

        if url.scheme() in ("http", "https"):
            QtGui.QDesktopServices.openUrl(url)

    def _flash_copied_status(self, message: str):
        prev_text = self._last_status_text
        prev_color = self._last_status_color
        self.status_label.setText(f"{message} [{_short_model_name(self.active_model_name)}]")
        self.indicator.setStyleSheet("color: #38ef7d; font-size: 12px;")

        def _restore():
            # Only restore if another active status didn't supersede the flash
            if self.status_label.text().startswith(message):
                self.update_status(prev_text, prev_color)

        QtCore.QTimer.singleShot(1400, _restore)

    def _update_mode_ui(self):
        if self.assistant_mode == "chat":
            self.btn_mode.setText("💬 Чат")
            self.btn_mode.setStyleSheet(
                "QPushButton { color: #93c5fd; font-size: 11px; font-weight: bold; padding: 3px 7px; "
                "background: rgba(59, 130, 246, 32); border: 1px solid rgba(59, 130, 246, 85); border-radius: 4px; }"
                "QPushButton:hover { background: rgba(59, 130, 246, 55); }"
            )
            self.input_field.setPlaceholderText("Запитайте будь-що (Enter) або Ctrl+Shift+Q...")
        elif self.assistant_mode == "dub":
            self.btn_mode.setText("🎙 Дубляж")
            self.btn_mode.setStyleSheet(
                "QPushButton { color: #fcd34d; font-size: 11px; font-weight: bold; padding: 3px 7px; "
                "background: rgba(245, 158, 11, 30); border: 1px solid rgba(245, 158, 11, 85); border-radius: 4px; }"
                "QPushButton:hover { background: rgba(245, 158, 11, 52); }"
            )
            self.input_field.setPlaceholderText("Режим дубляжу без файлів (Enter) або слухаю голос...")
        else:
            self.btn_mode.setText("🎤 Суфлер")
            self.btn_mode.setStyleSheet(
                "QPushButton { color: #6ee7b7; font-size: 11px; font-weight: bold; padding: 3px 7px; "
                "background: rgba(16, 185, 129, 28); border: 1px solid rgba(16, 185, 129, 80); border-radius: 4px; }"
                "QPushButton:hover { background: rgba(16, 185, 129, 48); }"
            )
            self.input_field.setPlaceholderText("Питання викладача (Enter) або Ctrl+Shift+Q...")

    def _toggle_assistant_mode(self):
        order = ("defense", "dub", "chat")
        idx = order.index(self.assistant_mode) if self.assistant_mode in order else 0
        self.assistant_mode = order[(idx + 1) % len(order)]
        self.config["assistant_mode"] = self.assistant_mode
        self._update_mode_ui()
        if self.on_change_mode:
            self.on_change_mode(self.assistant_mode)
        if self.on_save_config:
            self.on_save_config(self.config)

    def _apply_stealth_mode(self):
        if self.stealth_enabled:
            ok = apply_window_stealth(self, enable=True)
            self.is_stealth_active = ok
            if ok:
                self.stealth_badge.setText("STEALTH: ON")
                self.stealth_badge.setStyleSheet(
                    "QPushButton { color: #38ef7d; font-size: 10px; font-weight: bold; padding: 3px 6px; "
                    "background: rgba(56, 239, 125, 20); border: 1px solid rgba(56, 239, 125, 50); border-radius: 4px; }"
                    "QPushButton:hover { background: rgba(56, 239, 125, 40); }"
                )
            else:
                self.stealth_badge.setText("STEALTH: ERR")
                self.stealth_badge.setStyleSheet(
                    "QPushButton { color: #ffaa00; font-size: 10px; font-weight: bold; padding: 3px 6px; "
                    "background: rgba(255, 170, 0, 20); border: 1px solid rgba(255, 170, 0, 50); border-radius: 4px; }"
                )
        else:
            apply_window_stealth(self, enable=False)
            self.is_stealth_active = False
            self.stealth_badge.setText("STEALTH: OFF")
            self.stealth_badge.setStyleSheet(
                "QPushButton { color: #90a4ae; font-size: 10px; font-weight: bold; padding: 3px 6px; "
                "background: rgba(255, 255, 255, 10); border: 1px solid rgba(255, 255, 255, 25); border-radius: 4px; }"
                "QPushButton:hover { background: rgba(255, 255, 255, 25); }"
            )
        self._sync_stealth_cursors()

    def _update_live_button_ui(self):
        if self.live_enabled:
            self.btn_live.setText("⚡ Live: ON")
            self.btn_live.setStyleSheet(
                "QPushButton { color: #22d3ee; font-size: 10px; font-weight: bold; padding: 3px 6px; "
                "background: rgba(34, 211, 238, 28); border: 1px solid rgba(34, 211, 238, 90); border-radius: 4px; }"
                "QPushButton:hover { background: rgba(34, 211, 238, 48); }"
            )
        else:
            self.btn_live.setText("⚡ Live")
            self.btn_live.setStyleSheet(
                "QPushButton { color: #90a4ae; font-size: 10px; font-weight: bold; padding: 3px 6px; "
                "background: rgba(255, 255, 255, 10); border: 1px solid rgba(255, 255, 255, 25); border-radius: 4px; }"
                "QPushButton:hover { background: rgba(255, 255, 255, 25); color: #ffffff; }"
            )

    def _toggle_live_mode(self):
        self.live_enabled = not self.live_enabled
        self.config["live_mode_enabled"] = self.live_enabled
        self._update_live_button_ui()
        if not self.live_enabled:
            self.update_live_transcript("")
        if self.on_toggle_live:
            self.on_toggle_live(self.live_enabled)
        if self.on_save_config:
            self.on_save_config(self.config)

    @QtCore.pyqtSlot(str)
    def update_live_transcript(self, text: str):
        cleaned = (text or "").strip()
        if cleaned:
            if len(cleaned) > 220:
                cleaned = "…" + cleaned[-219:].lstrip()
            display = cleaned if cleaned.startswith("🎙") else f"⚡ Live: {cleaned}"
            self.live_caption_label.setText(display)
            self.live_caption_label.setVisible(True)
        else:
            self.live_caption_label.clear()
            self.live_caption_label.setVisible(False)

    def _toggle_stealth_mode(self):
        self.stealth_enabled = not self.stealth_enabled
        self.config["stealth_mode"] = self.stealth_enabled
        if self.stealth_enabled:
            QtWidgets.QToolTip.hideText()
        self._apply_stealth_mode()
        if self.on_save_config:
            self.on_save_config(self.config)

    def _update_source_button_label(self):
        labels = {
            "both": "Звук: Все",
            "loopback": "Звук: ПК",
            "mic": "Звук: Мікр",
        }
        self.btn_source.setText(labels.get(self.audio_source, "Звук: Все"))

    def _cycle_audio_source(self):
        order = ["both", "loopback", "mic"]
        idx = order.index(self.audio_source) if self.audio_source in order else 0
        self.audio_source = order[(idx + 1) % len(order)]
        self.config["audio_source"] = self.audio_source
        self._update_source_button_label()
        if self.on_change_source:
            self.on_change_source(self.audio_source)
        if self.on_save_config:
            self.on_save_config(self.config)

    def _update_pin_button_ui(self):
        if self.always_on_top:
            self.btn_pin.setStyleSheet(
                "QPushButton { color: #93c5fd; font-size: 11px; padding: 2px 6px; "
                "background: rgba(59, 130, 246, 30); border: 1px solid rgba(59, 130, 246, 80); border-radius: 4px; }"
                "QPushButton:hover { background: rgba(59, 130, 246, 50); }"
            )
            self.btn_pin.setToolTip("Поверх усіх вікон: Увімк (натисніть, щоб відкріпити)")
        else:
            self.btn_pin.setStyleSheet(
                "QPushButton { color: #90a4ae; font-size: 11px; padding: 2px 6px; "
                "background: rgba(255, 255, 255, 10); border: 1px solid rgba(255, 255, 255, 22); border-radius: 4px; }"
                "QPushButton:hover { background: rgba(255, 255, 255, 25); color: #ffffff; }"
            )
            self.btn_pin.setToolTip("Поверх усіх вікон: Вимк (натисніть, щоб закріпити)")

    def _toggle_always_on_top(self):
        was_visible = self.isVisible()
        self.always_on_top = not self.always_on_top
        self.config["always_on_top"] = self.always_on_top
        self._update_pin_button_ui()
        self.setWindowFlags(self._build_window_flags())
        if was_visible:
            self.show()
        self._apply_stealth_mode()
        if self.on_save_config:
            self.on_save_config(self.config)

    def _toggle_collapsed(self):
        self.is_collapsed = not self.is_collapsed
        if self.is_collapsed:
            self._expanded_height = self.height()
            self.body_widget.setVisible(False)
            self.setMinimumHeight(40)
            self.resize(self.width(), 42)
            self.btn_collapse.setText("□")
            self.btn_collapse.setToolTip("Розгорнути вікно")
        else:
            self.body_widget.setVisible(True)
            self.setMinimumSize(550, 400)
            restore_h = max(400, self._expanded_height or int(self.config.get("hud_height", 560)))
            self.resize(self.width(), restore_h)
            self.btn_collapse.setText("—")
            self.btn_collapse.setToolTip("Згорнути в компактну смужку")

    def _update_wait_mode_button_ui(self):
        if self.wait_mode == "long":
            self.btn_wait_mode.setText("⏳ Довго")
            self.btn_wait_mode.setStyleSheet(
                "QPushButton { color: #fcd34d; font-size: 11px; padding: 3px 8px; min-height: 18px; "
                "background: rgba(245, 158, 11, 28); border: 1px solid rgba(245, 158, 11, 80); border-radius: 5px; }"
                "QPushButton:hover { background: rgba(245, 158, 11, 48); }"
            )
            self.btn_wait_mode.setToolTip("Очікування питання: Довго (терпить паузи в довгих питаннях)")
        elif self.wait_mode == "manual":
            self.btn_wait_mode.setText("✋ Ручний")
            self.btn_wait_mode.setStyleSheet(
                "QPushButton { color: #c4b5fd; font-size: 11px; padding: 3px 8px; min-height: 18px; "
                "background: rgba(139, 92, 246, 30); border: 1px solid rgba(139, 92, 246, 85); border-radius: 5px; }"
                "QPushButton:hover { background: rgba(139, 92, 246, 50); }"
            )
            self.btn_wait_mode.setToolTip("Очікування питання: Ручний (чекає натискання «Відповідь» або Ctrl+Shift+Space)")
        else:
            self.btn_wait_mode.setText("⚡ Швидко")
            self.btn_wait_mode.setStyleSheet(
                "QPushButton { color: #d6dde6; font-size: 11px; padding: 3px 8px; min-height: 18px; "
                "background: rgba(255, 255, 255, 11); border: 1px solid rgba(255, 255, 255, 20); border-radius: 5px; }"
                "QPushButton:hover { background: rgba(255, 255, 255, 26); color: #ffffff; }"
            )
            self.btn_wait_mode.setToolTip("Очікування питання: Швидко (коротка пауза після фрази)")

    def _cycle_wait_mode(self):
        order = ("fast", "long", "manual")
        idx = order.index(self.wait_mode) if self.wait_mode in order else 0
        self.wait_mode = order[(idx + 1) % len(order)]
        self.config["vad_wait_mode"] = self.wait_mode
        self._update_wait_mode_button_ui()
        if self.on_change_wait_mode:
            self.on_change_wait_mode(self.wait_mode)
        if self.on_save_config:
            self.on_save_config(self.config)

    def _update_dictate_button_ui(self):
        if self.is_dictating:
            self.btn_dictate.setText("⏹")
            self.btn_dictate.setStyleSheet(
                "QPushButton { background: rgba(239, 68, 68, 170); border: 1px solid #f87171; "
                "border-radius: 4px; color: #ffffff; font-size: 12px; padding: 5px 9px; }"
                "QPushButton:hover { background: rgba(239, 68, 68, 220); }"
            )
            self.btn_dictate.setToolTip("Зупинити диктування та вставити текст у поле вводу (Ctrl+Shift+D)")
        else:
            self.btn_dictate.setText("🎙")
            self.btn_dictate.setStyleSheet(
                "QPushButton { background: rgba(255, 255, 255, 14); border: 1px solid rgba(255, 255, 255, 24); "
                "border-radius: 4px; color: #cfd8dc; font-size: 12px; padding: 5px 9px; }"
                "QPushButton:hover { background: rgba(255, 255, 255, 30); color: #ffffff; }"
            )
            self.btn_dictate.setToolTip("Голосове диктування в поле вводу (Ctrl+Shift+D)")

    @QtCore.pyqtSlot()
    def _toggle_dictation(self):
        self.is_dictating = not self.is_dictating
        self._update_dictate_button_ui()
        if self.on_toggle_dictation:
            self.on_toggle_dictation(self.is_dictating)

    @QtCore.pyqtSlot(str)
    def append_dictated_text(self, text: str):
        cleaned = (text or "").strip()
        if not cleaned:
            return
        existing = self.input_field.text()
        combined = f"{existing.rstrip()} {cleaned}" if existing.strip() else cleaned
        self.input_field.setText(combined)
        self.input_field.setFocus()
        self.input_field.setCursorPosition(len(combined))

    def _refresh_audio_apps(self):
        current_data = self.combo_app.currentData()
        current_pid = current_data[0] if isinstance(current_data, tuple) else None
        apps = list_audio_apps()
        self.combo_app.blockSignals(True)
        self.combo_app.clear()
        self.combo_app.addItem("🔊 Усі програми", None)
        selected_idx = 0
        for idx, app in enumerate(apps, start=1):
            self.combo_app.addItem(app["label"], (app["pid"], app["label"]))
            if current_pid is not None and app["pid"] == current_pid:
                selected_idx = idx
        self.combo_app.setCurrentIndex(selected_idx)
        self.combo_app.blockSignals(False)

    def _on_target_app_changed(self, idx: int):
        data = self.combo_app.itemData(idx)
        if isinstance(data, tuple) and len(data) == 2:
            pid, label = data
        else:
            pid, label = None, ""
        if self.on_change_target_app:
            self.on_change_target_app(pid, label)

    @QtCore.pyqtSlot(str)
    def _on_target_app_lost_slot(self, app_name: str):
        self.combo_app.blockSignals(True)
        self.combo_app.setCurrentIndex(0)
        self.combo_app.blockSignals(False)
        safe_name = html.escape(app_name or "Обрана програма")
        self.append_info(
            f"<div style='color: #fbbf24; font-size: 11px; margin-bottom: 4px;'>"
            f"Програму «{safe_name}» закрито або недоступна — повернено системний звук.</div>"
        )

    @QtCore.pyqtSlot(object)
    def show_update_available(self, release):
        if release is None:
            return
        self._pending_release = release
        ver = getattr(release, "tag", "") or getattr(release, "version", "")
        self.update_label.setText(f"Доступне оновлення {ver}")
        self.btn_install_update.setEnabled(True)
        self.btn_install_update.setText("Оновити")
        self.update_banner.setVisible(True)

    @QtCore.pyqtSlot(str)
    def set_update_progress(self, text: str):
        self.update_label.setText(text)
        self.update_banner.setVisible(True)
        if text.strip().lower().startswith("помилка") and self._pending_release is not None:
            self.btn_install_update.setEnabled(True)
            self.btn_install_update.setText("Повторити")

    def _handle_install_update(self):
        if self._pending_release is None:
            return
        self.btn_install_update.setEnabled(False)
        self.btn_install_update.setText("...")
        if self.on_start_update:
            self.on_start_update(self._pending_release)

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_stealth_mode()

    def closeEvent(self, event):
        if self._resize_save_timer.isActive():
            self._resize_save_timer.stop()
            self._persist_window_size()
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if self.on_close_app:
            self.on_close_app()
        event.accept()
        QtWidgets.QApplication.quit()

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self.drag_position = event.globalPos() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if event.buttons() == QtCore.Qt.LeftButton and self.drag_position is not None:
            self.move(event.globalPos() - self.drag_position)
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self.drag_position = None
            event.accept()

    @QtCore.pyqtSlot()
    def _toggle_visibility_slot(self):
        self.setVisible(not self.isVisible())

    @QtCore.pyqtSlot()
    def _focus_input_slot(self):
        if not self.isVisible():
            self.show()
        self.raise_()
        self.activateWindow()
        self.input_field.setFocus()

    @QtCore.pyqtSlot()
    def _toggle_listening(self):
        self.is_listening = not self.is_listening
        if self.is_listening:
            self.btn_listen.setText("Пауза")
            self.update_status("Слухаю", "#00e676")
        else:
            self.btn_listen.setText("Старт")
            self.update_status("Пауза", "#ffaa00")

        if self.on_toggle_listen:
            self.on_toggle_listen(self.is_listening)

    def _handle_force_answer(self):
        if self.on_force_answer:
            self.on_force_answer()

    def append_info(self, html_str: str):
        self._completed_html += html_str
        self.text_display.setHtml(self._completed_html)
        self.text_display.verticalScrollBar().setValue(
            self.text_display.verticalScrollBar().maximum()
        )

    def _append_user_question(self, label: str, text: str):
        safe_label = html.escape(label)
        safe_text = html.escape(text.strip())
        if len(safe_text) > 500:
            safe_text = safe_text[:500] + "…"
        self._completed_html += (
            "<div style='background: #1a2233; padding: 6px 10px; margin-bottom: 6px; "
            "border-right: 2px solid #60a5fa; border-radius: 4px; color: #dbeafe;'>"
            f"<span style='color: #93c5fd; font-weight: bold; font-size: 11px;'>{safe_label}: </span>"
            f"<span>{safe_text}</span>"
            "</div>"
        )
        self.text_display.setHtml(self._completed_html)
        self.text_display.verticalScrollBar().setValue(
            self.text_display.verticalScrollBar().maximum()
        )

    def _handle_manual_ask(self):
        text = self.input_field.text().strip()
        if not text:
            return
        self.input_field.clear()
        self._append_user_question("Ви", text)
        self.update_status("Обробка...", "#b388ff")
        if self.on_ask_text:
            self.on_ask_text(text)

    @QtCore.pyqtSlot()
    def _handle_ask_clipboard(self):
        clip_text = QtWidgets.QApplication.clipboard().text().strip()
        if not clip_text:
            self.append_info(
                "<div style='color: #fbbf24; font-size: 11px; margin-bottom: 4px;'>"
                "Буфер обміну порожній — спочатку скопіюйте текст питання або помилку.</div>"
            )
            return

        typed = self.input_field.text().strip()
        if typed:
            self.input_field.clear()
            prompt = f"{typed}\n\n{clip_text}"
        else:
            prompt = clip_text

        self._append_user_question("📎 З буфера", prompt)
        self.update_status("Обробка...", "#b388ff")
        if self.on_ask_text:
            self.on_ask_text(prompt)

    def _capture_screen_png(self) -> Optional[bytes]:
        try:
            screen = (
                QtWidgets.QApplication.screenAt(self.frameGeometry().center())
                or QtWidgets.QApplication.primaryScreen()
            )
            if not screen:
                return None
            pixmap = screen.grabWindow(0)
            if pixmap.isNull():
                return None
            if pixmap.width() > 1920:
                pixmap = pixmap.scaledToWidth(1920, QtCore.Qt.SmoothTransformation)
            ba = QtCore.QByteArray()
            buf = QtCore.QBuffer(ba)
            buf.open(QtCore.QIODevice.WriteOnly)
            pixmap.save(buf, "PNG")
            buf.close()
            return bytes(ba)
        except Exception as e:
            print(f"[StealthHUD] Screen capture error: {e}")
            return None

    @QtCore.pyqtSlot()
    def _handle_ask_screen(self):
        png_bytes = self._capture_screen_png()
        if not png_bytes:
            self.append_info(
                "<div style='color: #f87171; font-size: 11px; margin-bottom: 4px;'>"
                "Не вдалося зробити скріншот екрана.</div>"
            )
            return

        typed = self.input_field.text().strip()
        if typed:
            self.input_field.clear()
        label_text = typed or "Проаналізувати те, що зараз на екрані"
        self._append_user_question("📸 Екран", label_text)
        self.update_status("Аналіз екрана...", "#b388ff")
        if self.on_ask_screen:
            self.on_ask_screen(typed, png_bytes)

    def _handle_quick_questions(self):
        self._append_user_question("🎯 Запит", "Типові питання викладача по лабораторній")
        self.update_status("Генерація...", "#b388ff")
        if self.on_generate_questions:
            self.on_generate_questions()

    def _handle_quick_summary(self):
        self._append_user_question("📋 Запит", "Стислий огляд лабораторної роботи")
        self.update_status("Аналіз лаби...", "#b388ff")
        if self.on_generate_summary:
            self.on_generate_summary()

    def _handle_quick_review(self):
        self._append_user_question("🔍 Запит", "Пошук слабких місць, багів та питань «на засипку»")
        self.update_status("Рев'ю коду...", "#b388ff")
        if self.on_generate_review:
            self.on_generate_review()

    def _handle_manual_refresh(self):
        if self.on_reload_context:
            summary = html.escape(self.on_reload_context())
            self.append_info(
                f"<div style='color: #8b949e; font-size: 11px; margin-bottom: 4px;'>🔄 {summary}</div>"
            )

    @QtCore.pyqtSlot()
    def clear_content(self):
        self._stream_render_timer.stop()
        self._pending_stream_markdown = None
        self._completed_html = ""
        self._copied_code_blocks.clear()
        self._copied_answers.clear()
        self.text_display.clear()
        self.update_live_transcript("")
        if self.on_clear_history:
            self.on_clear_history()

    @QtCore.pyqtSlot(str)
    def _on_model_used_slot(self, model_name: str):
        self.active_model_name = model_name
        self.update_status(self._last_status_text, self._last_status_color)

    @QtCore.pyqtSlot(str, str)
    def update_status(self, text: str, color: str = "#8da2b5"):
        self._last_status_text = text
        self._last_status_color = color
        short_model = _short_model_name(self.active_model_name)
        self.status_label.setText(f"{text} [{short_model}]")
        self.indicator.setStyleSheet(f"color: {color}; font-size: 12px;")

    @QtCore.pyqtSlot(float)
    def update_audio_level(self, rms: float):
        threshold = max(20.0, float(self.config.get("vad_silence_threshold", 90.0)))
        norm = min(100, int((rms / (threshold * 4.0)) * 100))
        self.level_bar.setValue(norm)

    @QtCore.pyqtSlot(str)
    def display_stream_chunk(self, partial_markdown: str):
        self._pending_stream_markdown = partial_markdown
        if not self._stream_render_timer.isActive():
            self._stream_render_timer.start(50)

    def _flush_stream_chunk(self):
        if self._pending_stream_markdown is None:
            return
        partial = self._pending_stream_markdown
        self._pending_stream_markdown = None
        html_block = self._format_markdown_to_html(partial, register_copy=False)
        self.text_display.setHtml(self._completed_html + html_block)
        self.text_display.verticalScrollBar().setValue(
            self.text_display.verticalScrollBar().maximum()
        )

    @QtCore.pyqtSlot(str)
    def display_answer(self, markdown_text: str):
        self._stream_render_timer.stop()
        self._pending_stream_markdown = None
        cleaned = markdown_text.strip()
        if cleaned in ("[SKIP]", "[CANCELLED]"):
            self.text_display.setHtml(self._completed_html)
            self.update_live_transcript("")
            if self.is_listening:
                self.update_status("Слухаю", "#00e676")
            return

        html_block = self._format_markdown_to_html(markdown_text, register_copy=True)
        self._completed_html += html_block
        self.text_display.setHtml(self._completed_html)
        self.text_display.verticalScrollBar().setValue(
            self.text_display.verticalScrollBar().maximum()
        )
        self.update_live_transcript("")
        if self.is_listening:
            self.update_status("Слухаю", "#00e676")
        else:
            self.update_status("Пауза", "#ffaa00")

    @staticmethod
    def _clean_inline_latex(text: str) -> str:
        """Converts raw $...$ LaTeX fragments into readable Unicode for speaking aloud."""
        if "$" not in text and "\\" not in text:
            return text

        replacements = {
            r"\alpha": "α", r"\beta": "β", r"\gamma": "γ", r"\delta": "δ",
            r"\epsilon": "ε", r"\theta": "θ", r"\lambda": "λ", r"\mu": "μ",
            r"\pi": "π", r"\sigma": "σ", r"\phi": "φ", r"\omega": "ω",
            r"\sum": "∑", r"\prod": "∏", r"\sqrt": "√",
            r"\leq": "≤", r"\le": "≤", r"\geq": "≥", r"\ge": "≥",
            r"\neq": "≠", r"\approx": "≈", r"\times": "×", r"\cdot": "·",
            r"\pm": "±", r"\infty": "∞", r"\rightarrow": "→", r"\to": "→",
        }
        subscripts = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")

        def _convert_math(expr: str) -> str:
            res = re.sub(r"\\frac\{([^}]+)\}\{([^}]+)\}", r"(\1)/(\2)", expr)
            for cmd, uni in replacements.items():
                res = res.replace(cmd, uni)
            res = re.sub(r"_\{([0-9]+)\}", lambda m: m.group(1).translate(subscripts), res)
            res = re.sub(r"_([0-9])", lambda m: m.group(1).translate(subscripts), res)
            res = res.replace("^2", "²").replace("^3", "³").replace("^n", "ⁿ")
            return res

        return re.sub(r"\$([^$]+)\$", lambda m: _convert_math(m.group(1)), text)

    def _format_inline_styles(self, safe_line: str) -> str:
        safe_line = self._clean_inline_latex(safe_line)
        code_spans: list[str] = []

        def _stash_code(match: re.Match) -> str:
            idx = len(code_spans)
            code_spans.append(
                "<span style='background: #1e2430; color: #79c0ff; padding: 1px 4px; "
                f"font-family: Consolas, monospace;'>{match.group(1)}</span>"
            )
            return f"\x00CODE{idx}\x00"

        safe_line = re.sub(r"`([^`]+)`", _stash_code, safe_line)
        safe_line = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", safe_line)
        safe_line = re.sub(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", safe_line)
        for idx, span in enumerate(code_spans):
            safe_line = safe_line.replace(f"\x00CODE{idx}\x00", span)
        return safe_line

    def _render_code_block_html(self, raw_code_lines: list[str], register_copy: bool) -> str:
        escaped_lines = [html.escape(l).replace(" ", "&nbsp;") for l in raw_code_lines]
        code_html = "<br>".join(escaped_lines)
        header_html = ""
        if register_copy:
            code_idx = len(self._copied_code_blocks)
            self._copied_code_blocks.append("\n".join(raw_code_lines))
            header_html = (
                "<div style='background: #0d1117; border-bottom: 1px solid #262b36; "
                "padding: 2px 6px; text-align: right;'>"
                f"<a href='copycode:{code_idx}' style='color: #79c0ff; font-size: 10px; "
                "text-decoration: none;'>[📋 Копіювати код]</a></div>"
            )
        code_size = max(MIN_HUD_FONT_SIZE, self.hud_font_size - 1)
        return (
            "<div style='background: #090b0f; border: 1px solid #262b36; margin: 4px 0;'>"
            f"{header_html}"
            f"<div style='padding: 6px 8px; font-family: Consolas, monospace; "
            f"font-size: {code_size}px; color: #a5d6ff;'>{code_html}</div></div>"
        )

    def set_context_text(self, context_text: str):
        self.context_text = context_text or ""

    def _render_markdown_lines(self, text: str, register_copy: bool = False) -> list[str]:
        lines = text.split("\n")
        formatted = []
        in_code_block = False
        code_lines: list[str] = []

        for line in lines:
            stripped = line.strip()
            if stripped.startswith("```"):
                if not in_code_block:
                    in_code_block = True
                    code_lines = []
                else:
                    in_code_block = False
                    formatted.append(self._render_code_block_html(code_lines, register_copy))
                continue

            if in_code_block:
                code_lines.append(line)
                continue

            if not stripped:
                continue

            safe = self._format_inline_styles(html.escape(stripped))
            if stripped.lower().startswith(("питання:", "почуто:")):
                formatted.append(f"<div style='color: #90caf9; font-weight: bold; margin-bottom: 4px;'>{safe}</div>")
            elif stripped.startswith("#"):
                clean = self._format_inline_styles(html.escape(stripped.lstrip("# ")))
                formatted.append(f"<div style='color: #90caf9; font-weight: bold; margin-top: 5px; margin-bottom: 2px;'>{clean}</div>")
            elif stripped.startswith(("• ", "* ", "- ")):
                clean = self._format_inline_styles(html.escape(stripped[2:].lstrip()))
                formatted.append(f"<div style='margin-left: 8px; margin-top: 3px; color: #c9d1d9;'>– {clean}</div>")
            else:
                formatted.append(f"<div style='margin-bottom: 3px; color: #f0f6fc;'>{safe}</div>")

        if in_code_block and code_lines:
            formatted.append(self._render_code_block_html(code_lines, register_copy))

        return formatted

    def _format_markdown_to_html(self, text: str, register_copy: bool = False) -> str:
        parsed = parse_answer(text)
        if parsed.is_structured:
            formatted = []
            if parsed.heard:
                safe_heard = self._format_inline_styles(html.escape(parsed.heard))
                formatted.append(
                    f"<div style='color: #90caf9; font-weight: bold; margin-bottom: 4px;'>"
                    f"Почуто: {safe_heard}</div>"
                )
            if parsed.say_now:
                safe_say = self._format_inline_styles(html.escape(parsed.say_now))
                say_size = min(MAX_HUD_FONT_SIZE + 4, self.hud_font_size + 2)
                formatted.append(
                    "<div style='background: rgba(16, 185, 129, 18); border-left: 3px solid #10b981; "
                    f"padding: 6px 8px; margin: 4px 0; font-size: {say_size}px; "
                    f"font-weight: 600; color: #f8fafc;'>{safe_say}</div>"
                )
            if parsed.add_more:
                formatted.extend(self._render_markdown_lines(parsed.add_more, register_copy))
            verified_ref = verify_code_reference(parsed.reference, self.context_text)
            if verified_ref:
                safe_ref = html.escape(verified_ref)
                formatted.append(
                    f"<div style='color: #94a3b8; font-size: 11px; margin-top: 4px; "
                    f"font-family: Consolas, monospace;'>Уточнення: {safe_ref}</div>"
                )
        else:
            formatted = self._render_markdown_lines(text, register_copy)

        copy_ans_bar = ""
        if register_copy and text.strip():
            ans_idx = len(self._copied_answers)
            self._copied_answers.append(text.strip())
            copy_ans_bar = (
                "<div style='text-align: right; margin-bottom: 2px;'>"
                f"<a href='copyans:{ans_idx}' style='color: #7dd3fc; font-size: 10px; "
                "text-decoration: none;'>[📋 Копіювати]</a></div>"
            )

        return (
            "<div style='background: #151821; padding: 8px 10px; "
            "margin-bottom: 8px; border-left: 2px solid #3b82f6;'>"
            f"{copy_ans_bar}{''.join(formatted)}"
            "</div>"
        )

    def _open_settings(self):
        dialog = SettingsDialog(
            self.config, self, on_reset_stats=self.on_reset_stats,
            on_list_microphones=self.on_list_microphones,
        )
        if dialog.exec_() == QtWidgets.QDialog.Accepted:
            new_conf = dialog.get_values()
            prev_lab_dir = (self.config.get("lab_directory") or "").strip()
            prev_report = (self.config.get("report_file") or "").strip()
            config_changed = any(self.config.get(k) != v for k, v in new_conf.items())
            context_paths_changed = (
                (new_conf.get("lab_directory") or "").strip() != prev_lab_dir
                or (new_conf.get("report_file") or "").strip() != prev_report
            )
            self.config.update(new_conf)
            if not self.config["show_hover_tooltips"]:
                QtWidgets.QToolTip.hideText()
            new_font = max(
                MIN_HUD_FONT_SIZE,
                min(MAX_HUD_FONT_SIZE, int(self.config.get("hud_font_size", self.hud_font_size))),
            )
            if new_font != self.hud_font_size:
                self.hud_font_size = new_font
                self._apply_display_font_size()
            self.active_model_name = normalize_model_name(self.config.get("gemini_model"))
            self.update_status(self._last_status_text, self._last_status_color)
            if config_changed and self.on_save_config:
                self.on_save_config(self.config)
            if context_paths_changed and self.on_reload_context:
                summary = html.escape(self.on_reload_context())
                self.append_info(f"<div style='color: #8b949e; font-size: 11px; margin-bottom: 4px;'>{summary}</div>")


class SettingsDialog(QtWidgets.QDialog):
    _signal_update_check_done = QtCore.pyqtSignal(object)

    def __init__(
        self, config: dict, parent=None,
        on_reset_stats: Optional[Callable[[], None]] = None,
        on_list_microphones: Optional[Callable[[], Optional[list[str]]]] = None,
    ):
        super().__init__(parent)
        self.config = config
        self.on_reset_stats = on_reset_stats
        self.on_list_microphones = on_list_microphones
        self.profiles: list[dict] = [
            dict(p) for p in (config.get("lab_profiles") or []) if isinstance(p, dict)
        ]
        self.setWindowTitle("Налаштування LabDefense")
        self.setWindowFlags(QtCore.Qt.Dialog | QtCore.Qt.FramelessWindowHint | QtCore.Qt.WindowStaysOnTopHint | QtCore.Qt.Tool)
        self.dragPosition = None
        screen = QtWidgets.QApplication.primaryScreen()
        avail_h = screen.availableGeometry().height() if screen is not None else 800
        self.setMinimumSize(540, 460)
        self.resize(620, min(780, max(540, avail_h - 60)))
        self.setStyleSheet("""
            QDialog {
                background-color: #14161c;
                color: #e0e6ed;
            }
            QScrollArea {
                background: transparent;
                border: none;
            }
            QScrollArea > QWidget > QWidget {
                background: transparent;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 6px;
                margin: 2px 0;
            }
            QScrollBar::handle:vertical {
                background: rgba(148, 163, 184, 70);
                border-radius: 3px;
                min-height: 24px;
            }
            QScrollBar::handle:vertical:hover {
                background: rgba(148, 163, 184, 120);
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
                height: 0px;
                background: transparent;
            }
            QLabel {
                color: #cfd8dc;
                font-size: 12px;
            }
            QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
                background: #252932;
                border: 1px solid #3d4452;
                border-radius: 4px;
                color: white;
                padding: 6px;
                font-size: 12px;
            }
            QListView#dropdownList {
                background-color: #191e28;
                color: #e0e6ed;
                border: 1px solid #3d4452;
                outline: none;
                border-radius: 6px;
                padding: 3px;
            }
            QListView#dropdownList::item {
                padding: 6px;
                min-height: 20px;
            }
            QListView#dropdownList::item:hover {
                background: #232d3c;
            }
            QListView#dropdownList::item:selected {
                color: #f1f5ff;
                background: #253d5f;
            }
            QPushButton {
                background: #2563eb;
                border: none;
                border-radius: 4px;
                color: white;
                padding: 6px 12px;
                font-size: 12px;
            }
            QPushButton:hover {
                background: #1d4ed8;
            }
        """)

        outer_layout = QtWidgets.QVBoxLayout(self)
        outer_layout.setContentsMargins(12, 10, 12, 12)
        outer_layout.setSpacing(8)

        header = QtWidgets.QHBoxLayout()
        indicator = QtWidgets.QLabel("●")
        indicator.setStyleSheet("color: #00e676; font-size: 12px;")
        title = QtWidgets.QLabel("LabDefense")
        title.setStyleSheet("color: #e0e6ed; font-weight: bold; font-size: 12px;")
        subtitle = QtWidgets.QLabel(f"Налаштування · v{APP_VERSION}")
        subtitle.setStyleSheet("color: #8da2b5; font-size: 11px;")
        closeButton = QtWidgets.QPushButton("×")
        closeButton.setStyleSheet(CLOSE_BUTTON_STYLE)
        closeButton.clicked.connect(self.reject)
        header.addWidget(indicator)
        header.addWidget(title)
        header.addWidget(subtitle)
        header.addStretch()
        header.addWidget(closeButton)
        outer_layout.addLayout(header)

        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll_content = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(scroll_content)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(9)

        layout.addWidget(QtWidgets.QLabel("Gemini API Key:"))
        self.input_key = QtWidgets.QLineEdit(config.get("gemini_api_key", ""))
        self.input_key.setEchoMode(QtWidgets.QLineEdit.Password)
        layout.addWidget(self.input_key)

        layout.addWidget(QtWidgets.QLabel("Основна модель Gemini (при збої автоматично спрацює fallback):"))
        self.combo_model = Dropdown()
        self.combo_model.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_model.setMinimumContentsLength(18)
        self.combo_model.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        current_model = normalize_model_name(config.get("gemini_model"))
        for model_id, description in SUPPORTED_MODELS.items():
            self.combo_model.addItem(f"{model_id} — {description}", model_id)
        if current_model not in SUPPORTED_MODELS:
            self.combo_model.addItem(current_model, current_model)
        idx = self.combo_model.findData(current_model)
        if idx >= 0:
            self.combo_model.setCurrentIndex(idx)
        layout.addWidget(self.combo_model)

        layout.addWidget(QtWidgets.QLabel("Live API модель (для режиму ⚡ Live):"))
        self.combo_live_model = Dropdown()
        self.combo_live_model.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_live_model.setMinimumContentsLength(18)
        self.combo_live_model.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        current_live_model = (config.get("live_model") or "gemini-3.5-transcribe-live").strip()
        for model_id, description in LIVE_MODELS.items():
            self.combo_live_model.addItem(f"{model_id} — {description}", model_id)
        if current_live_model not in LIVE_MODELS:
            self.combo_live_model.addItem(current_live_model, current_live_model)
        live_idx = self.combo_live_model.findData(current_live_model)
        if live_idx >= 0:
            self.combo_live_model.setCurrentIndex(live_idx)
        layout.addWidget(self.combo_live_model)

        layout.addWidget(QtWidgets.QLabel("Профіль лабораторної (швидке перемикання між предметами):"))
        profile_layout = QtWidgets.QHBoxLayout()
        self.combo_profile = Dropdown()
        self.combo_profile.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_profile.setMinimumContentsLength(18)
        self.combo_profile.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.combo_profile.currentIndexChanged.connect(self._on_profile_selected)
        btn_save_prof = QtWidgets.QPushButton("💾 Зберегти")
        btn_save_prof.setToolTip("Зберегти поточну папку та звіт як профіль")
        btn_save_prof.clicked.connect(self._save_current_profile)
        btn_del_prof = QtWidgets.QPushButton("🗑")
        btn_del_prof.setToolTip("Видалити обраний профіль")
        btn_del_prof.clicked.connect(self._delete_selected_profile)
        profile_layout.addWidget(self.combo_profile, 1)
        profile_layout.addWidget(btn_save_prof)
        profile_layout.addWidget(btn_del_prof)
        layout.addLayout(profile_layout)

        layout.addWidget(QtWidgets.QLabel("Папка з кодом лабораторної:"))
        lab_dir_layout = QtWidgets.QHBoxLayout()
        self.input_lab_dir = QtWidgets.QLineEdit(config.get("lab_directory", ""))
        btn_browse_lab = QtWidgets.QPushButton("Огляд...")
        btn_browse_lab.clicked.connect(self._browse_lab)
        lab_dir_layout.addWidget(self.input_lab_dir)
        lab_dir_layout.addWidget(btn_browse_lab)
        layout.addLayout(lab_dir_layout)

        layout.addWidget(QtWidgets.QLabel("Файл звіту / документації (.md, .txt, .docx, .pdf):"))
        report_layout = QtWidgets.QHBoxLayout()
        self.input_report = QtWidgets.QLineEdit(config.get("report_file", ""))
        btn_browse_rep = QtWidgets.QPushButton("Огляд...")
        btn_browse_rep.clicked.connect(self._browse_report)
        report_layout.addWidget(self.input_report)
        report_layout.addWidget(btn_browse_rep)
        layout.addLayout(report_layout)

        layout.addWidget(QtWidgets.QLabel("Поріг чутливості звуку (RMS, менше = чутливіше, станд. 90):"))
        self.input_threshold = QtWidgets.QSpinBox()
        self.input_threshold.setRange(15, 3000)
        self.input_threshold.setSingleStep(15)
        self.input_threshold.setValue(int(config.get("vad_silence_threshold", 90)))
        layout.addWidget(self.input_threshold)

        vad_timing_row = QtWidgets.QHBoxLayout()
        silence_col = QtWidgets.QVBoxLayout()
        silence_col.addWidget(QtWidgets.QLabel("Пауза до відповіді (сек):"))
        self.input_silence_duration = QtWidgets.QDoubleSpinBox()
        self.input_silence_duration.setRange(0.3, 5.0)
        self.input_silence_duration.setSingleStep(0.1)
        self.input_silence_duration.setDecimals(2)
        self.input_silence_duration.setSuffix(" с")
        self.input_silence_duration.setValue(float(config.get("vad_silence_duration", 0.55)))
        silence_col.addWidget(self.input_silence_duration)

        max_speech_col = QtWidgets.QVBoxLayout()
        max_speech_col.addWidget(QtWidgets.QLabel("Макс. довжина питання (сек):"))
        self.input_max_speech = QtWidgets.QSpinBox()
        self.input_max_speech.setRange(15, 120)
        self.input_max_speech.setSingleStep(5)
        self.input_max_speech.setSuffix(" с")
        self.input_max_speech.setValue(int(round(float(config.get("vad_max_speech_duration", 45.0)))))
        max_speech_col.addWidget(self.input_max_speech)

        vad_timing_row.addLayout(silence_col, 1)
        vad_timing_row.addLayout(max_speech_col, 1)
        layout.addLayout(vad_timing_row)

        font_row = QtWidgets.QHBoxLayout()
        font_row.addWidget(QtWidgets.QLabel("Розмір шрифту HUD (px):"))
        self.input_font_size = QtWidgets.QSpinBox()
        self.input_font_size.setRange(MIN_HUD_FONT_SIZE, MAX_HUD_FONT_SIZE)
        self.input_font_size.setSingleStep(1)
        self.input_font_size.setSuffix(" px")
        self.input_font_size.setValue(
            max(MIN_HUD_FONT_SIZE, min(MAX_HUD_FONT_SIZE, int(config.get("hud_font_size", 13))))
        )
        font_row.addWidget(self.input_font_size)
        layout.addLayout(font_row)

        microphone_row = QtWidgets.QHBoxLayout()
        microphone_label = QtWidgets.QLabel("&Мікрофон")
        self.combo_microphone = Dropdown(on_before_popup=self._refresh_microphones, min_popup_width=360)
        self.combo_microphone.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo_microphone.setMinimumContentsLength(18)
        self.combo_microphone.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        microphone_label.setBuddy(self.combo_microphone)
        microphone_row.addWidget(microphone_label)
        microphone_row.addWidget(self.combo_microphone, 1)
        layout.addLayout(microphone_row)
        self._set_microphone_options([], config.get("microphone_device"), listing_available=False)

        stats_row = QtWidgets.QHBoxLayout()
        self.check_auto_rank = QtWidgets.QCheckBox("Авто-рейтинг моделей за реальною швидкістю")
        self.check_auto_rank.setChecked(bool(config.get("auto_rank_models", True)))
        self.check_auto_rank.setStyleSheet("color: #cfd8dc; font-size: 12px;")
        self.btn_reset_stats = QtWidgets.QPushButton("Скинути статистику")
        self.btn_reset_stats.clicked.connect(self._handle_reset_stats)
        stats_row.addWidget(self.check_auto_rank, 1)
        stats_row.addWidget(self.btn_reset_stats)
        layout.addLayout(stats_row)

        auto_start_row = QtWidgets.QHBoxLayout()
        self.check_auto_start = QtWidgets.QCheckBox("Автоматично починати слухати при запуску")
        self.check_auto_start.setChecked(bool(config.get("auto_start_listening", False)))
        self.check_auto_start.setStyleSheet("color: #cfd8dc; font-size: 12px;")
        self.btn_check_update = QtWidgets.QPushButton("Перевірити оновлення")
        self.btn_check_update.clicked.connect(self._handle_check_update)
        auto_start_row.addWidget(self.check_auto_start, 1)
        auto_start_row.addWidget(self.btn_check_update)
        layout.addLayout(auto_start_row)

        self.check_hover_tooltips = QtWidgets.QCheckBox("Показувати підказки при наведенні")
        self.check_hover_tooltips.setChecked(bool(config.get("show_hover_tooltips", True)))
        self.check_hover_tooltips.setStyleSheet("color: #cfd8dc; font-size: 12px;")
        layout.addWidget(self.check_hover_tooltips)

        self._refresh_profile_combo()

        layout.addStretch()
        scroll.setWidget(scroll_content)
        outer_layout.addWidget(scroll, 1)

        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        bottom_row = QtWidgets.QHBoxLayout()
        bottom_row.addWidget(btns, 1)
        size_grip = QtWidgets.QSizeGrip(self)
        size_grip.setFixedSize(14, 14)
        if self.config.get("stealth_mode", True):
            size_grip.setCursor(QtCore.Qt.ArrowCursor)
        bottom_row.addWidget(size_grip, 0, QtCore.Qt.AlignBottom | QtCore.Qt.AlignRight)
        outer_layout.addLayout(bottom_row)

        self._signal_update_check_done.connect(self._on_update_check_done)

    def showEvent(self, event):
        super().showEvent(event)
        if self.config.get("stealth_mode", True):
            apply_window_stealth(self, enable=True)

    def _refresh_microphones(self):
        if self.on_list_microphones:
            devices = self.on_list_microphones()
            if devices is not None:
                self._set_microphone_options(devices, self.combo_microphone.currentData())

    def _set_microphone_options(self, devices, selected, listing_available=True):
        self.combo_microphone.clear()
        self.combo_microphone.addItem("Системний за замовчуванням", None)
        for device in devices:
            self.combo_microphone.addItem(device, device)
        if selected and selected not in devices:
            label = f"{selected} (недоступний)" if listing_available else selected
            self.combo_microphone.addItem(label, selected)
        self.combo_microphone.setCurrentIndex(max(0, self.combo_microphone.findData(selected)))

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton and event.pos().y() < 40:
            self.dragPosition = event.globalPos() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.dragPosition is not None and event.buttons() & QtCore.Qt.LeftButton:
            self.move(event.globalPos() - self.dragPosition)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.dragPosition = None
        super().mouseReleaseEvent(event)

    def _refresh_profile_combo(self, select_idx: int = 0):
        self.combo_profile.blockSignals(True)
        self.combo_profile.clear()
        self.combo_profile.addItem("— Оберіть збережений профіль —", None)
        for i, prof in enumerate(self.profiles):
            name = prof.get("name") or Path(prof.get("lab_directory", "")).name or f"Профіль {i + 1}"
            self.combo_profile.addItem(name, i)
        if 0 < select_idx < self.combo_profile.count():
            self.combo_profile.setCurrentIndex(select_idx)
        else:
            self.combo_profile.setCurrentIndex(0)
        self.combo_profile.blockSignals(False)

    def _on_profile_selected(self, combo_idx: int):
        prof_idx = self.combo_profile.itemData(combo_idx)
        if prof_idx is None or not (0 <= prof_idx < len(self.profiles)):
            return
        prof = self.profiles[prof_idx]
        self.input_lab_dir.setText(prof.get("lab_directory", ""))
        self.input_report.setText(prof.get("report_file", ""))

    def _save_current_profile(self):
        lab_dir = self.input_lab_dir.text().strip()
        rep = self.input_report.text().strip()
        if not lab_dir and not rep:
            return
        default_name = Path(lab_dir).name if lab_dir else Path(rep).stem
        name, ok = QtWidgets.QInputDialog.getText(
            self,
            "Зберегти профіль",
            "Назва профілю (напр. ООП ЛР5):",
            text=default_name,
        )
        if not ok:
            return
        self.profiles = upsert_lab_profile(self.profiles, lab_dir, rep, name=name)
        self._refresh_profile_combo(select_idx=1)

    def _delete_selected_profile(self):
        prof_idx = self.combo_profile.currentData()
        if prof_idx is None or not (0 <= prof_idx < len(self.profiles)):
            return
        self.profiles.pop(prof_idx)
        self._refresh_profile_combo(select_idx=0)

    def _browse_lab(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Оберіть папку з кодом лабораторної")
        if d:
            self.input_lab_dir.setText(d)

    def _browse_report(self):
        f, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Оберіть файл звіту", "", "Documents (*.md *.txt *.docx *.pdf)"
        )
        if f:
            self.input_report.setText(f)

    def _handle_reset_stats(self):
        if self.on_reset_stats:
            self.on_reset_stats()
        self.btn_reset_stats.setText("Скинуто ✓")

    def _handle_check_update(self):
        self.btn_check_update.setEnabled(False)
        self.btn_check_update.setText("Перевірка...")

        def _worker():
            try:
                rel = check_for_update()
            except Exception:
                rel = None
            try:
                self._signal_update_check_done.emit(rel)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    @QtCore.pyqtSlot(object)
    def _on_update_check_done(self, rel):
        self.btn_check_update.setEnabled(True)
        if rel is not None:
            self.btn_check_update.setText(f"Доступна {rel.tag} ✓")
            parent = self.parent()
            if parent is not None and hasattr(parent, "show_update_available"):
                parent.show_update_available(rel)
        else:
            self.btn_check_update.setText(f"Остання версія (v{APP_VERSION}) ✓")

    def get_values(self) -> dict:
        lab_dir = self.input_lab_dir.text().strip()
        rep = self.input_report.text().strip()
        updated_profiles = upsert_lab_profile(self.profiles, lab_dir, rep)
        return {
            "gemini_api_key": self.input_key.text().strip(),
            "gemini_model": self.combo_model.currentData(),
            "live_model": self.combo_live_model.currentData(),
            "lab_directory": lab_dir,
            "report_file": rep,
            "vad_silence_threshold": self.input_threshold.value(),
            "vad_silence_duration": round(self.input_silence_duration.value(), 2),
            "vad_max_speech_duration": float(self.input_max_speech.value()),
            "hud_font_size": self.input_font_size.value(),
            "auto_rank_models": self.check_auto_rank.isChecked(),
            "auto_start_listening": self.check_auto_start.isChecked(),
            "show_hover_tooltips": self.check_hover_tooltips.isChecked(),
            "microphone_device": self.combo_microphone.currentData(),
            "lab_profiles": updated_profiles,
        }
