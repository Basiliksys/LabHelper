import sys
import threading
from pathlib import Path
from PyQt5 import QtCore, QtWidgets

_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from google import genai
from google.genai import types

from labdefense.dropdown import Dropdown
from labdefense.stealth_hud import apply_window_stealth


class FirstRunWizard(QtWidgets.QDialog):
    """First-run setup dialog shown when no Gemini API key is configured."""

    _signal_verify_done = QtCore.pyqtSignal(bool, str)

    def __init__(self, config: dict, parent=None):
        super().__init__(parent)
        self.config = config
        self.setWindowTitle("Перше налаштування LabDefense Copilot")
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.WindowStaysOnTopHint)
        self.resize(500, 400)
        self.setStyleSheet("""
            QDialog {
                background-color: #161922;
                color: #e2e8f0;
            }
            QLabel {
                color: #cbd5e1;
                font-size: 12px;
            }
            QLineEdit, QComboBox {
                background: #222733;
                border: 1px solid #3b4456;
                border-radius: 4px;
                color: white;
                padding: 6px 8px;
                font-size: 12px;
            }
            QListView#dropdownList {
                background-color: #191e28;
                color: #e2e8f0;
                border: 1px solid #3b4456;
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

        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(10)

        title = QtWidgets.QLabel("Ласкаво просимо до LabDefense Copilot")
        title.setStyleSheet("font-size: 15px; font-weight: bold; color: #f8fafc;")
        layout.addWidget(title)

        subtitle = QtWidgets.QLabel(
            "Вкажіть ваш Gemini API Key (він збережеться у безпечному сховищі Windows, а не у config.json)."
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: #94a3b8; font-size: 11px;")
        layout.addWidget(subtitle)

        # 1. API Key + Verify button
        layout.addWidget(QtWidgets.QLabel("1. Gemini API Key (обов'язково):"))
        key_row = QtWidgets.QHBoxLayout()
        self.input_key = QtWidgets.QLineEdit(config.get("gemini_api_key", ""))
        self.input_key.setEchoMode(QtWidgets.QLineEdit.Password)
        self.input_key.setPlaceholderText("Вставте ваш Gemini API Key...")
        self.btn_verify = QtWidgets.QPushButton("Перевірити")
        self.btn_verify.clicked.connect(self._verify_key)
        key_row.addWidget(self.input_key, 1)
        key_row.addWidget(self.btn_verify)
        layout.addLayout(key_row)

        self.verify_status = QtWidgets.QLabel("")
        self.verify_status.setStyleSheet("font-size: 11px; color: #94a3b8;")
        layout.addWidget(self.verify_status)

        # 2. Optional Lab Folder & Report
        layout.addWidget(QtWidgets.QLabel("2. Папка з кодом лабораторної (необов'язково):"))
        lab_row = QtWidgets.QHBoxLayout()
        self.input_lab_dir = QtWidgets.QLineEdit(config.get("lab_directory", ""))
        self.input_lab_dir.setPlaceholderText("Можна пропустити для режиму «🎙 Дубляж»")
        btn_lab = QtWidgets.QPushButton("Огляд...")
        btn_lab.clicked.connect(self._browse_lab)
        lab_row.addWidget(self.input_lab_dir, 1)
        lab_row.addWidget(btn_lab)
        layout.addLayout(lab_row)

        layout.addWidget(QtWidgets.QLabel("Файл звіту (.md, .txt, .docx, .pdf — необов'язково):"))
        rep_row = QtWidgets.QHBoxLayout()
        self.input_report = QtWidgets.QLineEdit(config.get("report_file", ""))
        btn_rep = QtWidgets.QPushButton("Огляд...")
        btn_rep.clicked.connect(self._browse_report)
        rep_row.addWidget(self.input_report, 1)
        rep_row.addWidget(btn_rep)
        layout.addLayout(rep_row)

        # 3. Starting Mode
        layout.addWidget(QtWidgets.QLabel("3. Стартовий режим роботи:"))
        self.combo_mode = Dropdown()
        self.combo_mode.addItem("🎤 Суфлер (захист лабораторної за кодом і звітом)", "defense")
        self.combo_mode.addItem("🎙 Дубляж (усна підказка без файлів — іспит / співбесіда)", "dub")
        self.combo_mode.addItem("💬 Чат (детальний AI-асистент)", "chat")
        current_mode = config.get("assistant_mode", "defense")
        idx = self.combo_mode.findData(current_mode)
        if idx >= 0:
            self.combo_mode.setCurrentIndex(idx)
        layout.addWidget(self.combo_mode)

        layout.addStretch()

        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

        self._signal_verify_done.connect(self._on_verify_done)

    def showEvent(self, event):
        super().showEvent(event)
        if self.config.get("stealth_mode", True):
            apply_window_stealth(self, enable=True)

    def _verify_key(self):
        key = self.input_key.text().strip()
        if not key:
            self._on_verify_done(False, "Введіть ключ перед перевіркою.")
            return
        self.btn_verify.setEnabled(False)
        self.verify_status.setStyleSheet("font-size: 11px; color: #93c5fd;")
        self.verify_status.setText("Перевіряю ключ...")

        def _worker():
            try:
                client = genai.Client(
                    api_key=key,
                    http_options=types.HttpOptions(
                        timeout=10000,
                        retry_options=types.HttpRetryOptions(attempts=1),
                    ),
                )
                try:
                    # Lightweight list check verifies auth without consuming generation quota
                    next(iter(client.models.list()), None)
                finally:
                    client.close()
                self._signal_verify_done.emit(True, "Ключ валідний!")
            except Exception as e:
                self._signal_verify_done.emit(False, f"Помилка перевірки: {str(e)[:120]}")

        threading.Thread(target=_worker, daemon=True).start()

    @QtCore.pyqtSlot(bool, str)
    def _on_verify_done(self, ok: bool, message: str):
        self.btn_verify.setEnabled(True)
        color = "#4ade80" if ok else "#f87171"
        self.verify_status.setStyleSheet(f"font-size: 11px; color: {color};")
        self.verify_status.setText(message)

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

    def _on_accept(self):
        if not self.input_key.text().strip():
            self._on_verify_done(False, "API ключ обов'язковий для роботи.")
            return
        self.accept()

    def get_values(self) -> dict:
        return {
            "gemini_api_key": self.input_key.text().strip(),
            "lab_directory": self.input_lab_dir.text().strip(),
            "report_file": self.input_report.text().strip(),
            "assistant_mode": self.combo_mode.currentData() or "defense",
        }
