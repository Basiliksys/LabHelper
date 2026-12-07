<div align="center">

<img src="assets/banner.svg" alt="LabHelper Banner" width="100%" />

<br />

**[🇬🇧 English](README.md) · [🇺🇦 Українська](README.uk.md)**

<br />

[![Tests](https://github.com/Basiliksys/LabHelper/actions/workflows/tests.yml/badge.svg)](https://github.com/Basiliksys/LabHelper/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/Python-3.12%2B-3776ab?style=flat-square&logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078d6?style=flat-square&logo=windows&logoColor=white)
![UI](https://img.shields.io/badge/UI-PyQt5-41cd52?style=flat-square&logo=qt&logoColor=white)
![AI](https://img.shields.io/badge/AI-Google%20Gemini%20API-4285f4?style=flat-square&logo=googlegemini&logoColor=white)
[![License: MIT](https://img.shields.io/badge/License-MIT-22c55e?style=flat-square)](LICENSE)

</div>

---

**LabHelper** (*LabDefense Copilot*) — це невидимий у реальному часі AI-суфлер для **Windows**, створений для онлайн-захисту лабораторних робіт, технічних співбесід, іспитів та усних колоквіумів у **Zoom, Google Meet, Discord і Microsoft Teams**.

Програма захоплює звук безпосередньо із системного аудіовиходу (WASAPI Loopback) та/або мікрофона, поєднує його з вашим проіндексованим вихідним кодом і звітом та виводить короткі, природні для читання вголос відповіді у **невидимий при демонстрації екрана HUD-оверлей**.

---

## Ключові можливості

1. **Стелс-режим HUD (`WDA_EXCLUDEFROMCAPTURE`)**
   - Використовує нативний Windows API `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)`: вікно оверлею відкрите прямо на вашому моніторі, але **абсолютно невидиме** під час демонстрації екрана в Zoom, Google Meet, Discord, Teams або OBS.
   - Налаштування прозорості, розміру вікна та масштабу шрифту, а також копіювання блоків коду в один клік.
   - Вбудована **верифікація посилань на код** (`AnswerParser`) перевіряє згадки `файл:рядок` за реальним контекстом і автоматично приховує вигадані номери рядків.

2. **Три спеціалізовані режими роботи**
   - **`Defense` (Суфлер по лабі):** Формує живі розмовні відповіді на основі вашого коду та звіту у двоступеневому форматі (**СКАЖИ ЗАРАЗ** — швидкий старт одним реченням, **ДОДАТИ** — технічні деталі, **УТОЧНЕННЯ** — перевірене посилання `файл:рядок`).
   - **`Dub` (Дубляж без файлів):** Миттєві відповіді для читання вголос на співбесідах, іспитах чи колоквіумах без завантаження файлів проєкту.
   - **`Chat` (AI-ментор):** Універсальний асистент із програмування, математики, пошуку багів і пояснення коду.

3. **Аудіо-пайплайн у реальному часі та Gemini Live API**
   - **WASAPI Loopback + Мікрофон:** Перехоплює голос викладача прямо з динаміків/навушників без віртуальних кабелів (VB-Cable) з адаптивним детектором мови (VAD).
   - **Опціональний режим Gemini Live WebSocket:** Підтримує потокову транскрипцію та прямі Live-сесії (`gemini-3.5-transcribe-live`, `gemini-3.8-live`, `gemini-3.8-live-extended-thinking`) з автоматичним відновленням сесії (`session_resumption`).

4. **Розумний маршрутизатор моделей (`ModelRouter` + `ModelStats`)**
   - Паралельний **hedged fallback** між моделями Gemini 3.5, 3.6, 3.8 та Gemini 4 (`gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `gemini-3.6-flash`, `gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-4-argon`, `gemini-4-carbon`).
   - Відстежує реальну затримку (EWMA) та частоту помилок кожної моделі у `model_stats.json`, автоматично ранжує здорові моделі та ставить проблемні на cooldown.

5. **Індексація контексту та підготовка до захисту**
   - Автоматично індексує код (`.py`, `.c`, `.cpp`, `.cs`, `.java`, `.js`, `.ts`, `.go`, `.rs`, `.ipynb` тощо) з **точною нумерацією рядків 1-в-1 як в IDE**, а також звіти (`.md`, `.txt`, `.docx`, `.pdf`).
   - Підтримка **Профілів лабораторних** (`lab_profiles`) для миттєвого перемикання між проєктами.
   - Аналіз **скріншоту екрана** (`Ctrl+Shift+S`), швидкі питання з **буфера обміну** (`Ctrl+Shift+V`), **голосове диктування (StT)** у поле вводу (`Ctrl+Shift+D` / тогл `🎙`), режими очікування довгих питань (`Швидко / Довго / Ручний`), **вибір конкретної програми** для прослуховування (Zoom/браузер тощо), **старт на паузі** за замовчуванням, **автооновлення** через GitHub Releases, а також кнопки **згортання** (`—`) та **поверх усіх вікон** (`📌`).

6. **Безпечне зберігання ключів**
   - `GEMINI_API_KEY` зберігається у **Windows Credential Manager** через `keyring` (або в `.env`, ніколи у відкритому вигляді в `config.json`), із зручним майстром першого запуску (`FirstRunWizard`).

---

## Архітектура

```mermaid
flowchart LR
    A["WASAPI Loopback / Mic"] --> B["AudioCapture (Adaptive VAD)"]
    S["Screen / Clipboard / Text"] --> E["AIAssistant"]
    C["Lab Code + Report (PDF/DOCX/MD)"] --> D["ContextLoader"]
    B -->|"Audio WAV"| E
    B -->|"PCM Stream"| L["LiveSessionManager (WebSocket)"]
    D -->|"Indexed Context"| E
    L -->|"Transcript / Live Answer"| E
    E --> R["ModelRouter (Hedged Fallback + ModelStats)"]
    R --> P["AnswerParser (Two-Tier + Line Verification)"]
    P --> H["StealthHUD (WDA_EXCLUDEFROMCAPTURE)"]
```

---

## Швидкий запуск

### Вимоги
- **Windows 10 / 11** (потрібно для WASAPI Loopback та `WDA_EXCLUDEFROMCAPTURE`)
- **Google Gemini API Key**
- **Python 3.12+** *(потрібен лише для запуску з вихідного коду)*

### Варіант 1: Завантажити `.exe` (Рекомендовано)
1. Завантажте `LabDefense.exe` зі сторінки [останнього релізу](https://github.com/Basiliksys/LabHelper/releases/latest).
2. Покладіть `LabDefense.exe` у будь-яку зручну папку (Робочий стіл, Завантаження тощо) та запустіть (встановлювати Python не потрібно).
3. Файли `config.json` та `model_stats.json` зберігаються у `%APPDATA%\LabDefense\` (папка запуску залишається чистою), а Gemini API-ключ безпечно зберігається у Windows Credential Manager.

### Варіант 2: Запуск із вихідного коду

```powershell
git clone https://github.com/Basiliksys/LabHelper.git
cd LabHelper

python -m venv .venv
.venv\Scripts\activate

pip install -r requirements.txt
python run.py
```

Щоб зібрати `dist/LabDefense.exe` локально:
```powershell
pip install pyinstaller
.\build_exe.bat
```

### Перше налаштування
1. При першому запуску `FirstRunWizard` попросить вказати **Gemini API Key** (ключ збережеться у Windows Credential Manager).
2. Натисніть **⚙** у верхній панелі оверлею, щоб обрати **папку з кодом лабораторної** та за потреби **файл звіту** (`.md`, `.txt`, `.docx`, `.pdf`), або збережіть набір як **Профіль**.
3. Оберіть потрібний **Режим** (`Defense`, `Dub` або `Chat`), **Джерело звуку** (`PC + Mic`, `PC only`, `Mic only`) та за потреби увімкніть **Live Mode**.

---

## Глобальні гарячі клавіші

| Клавіші | Дія |
| :--- | :--- |
| `Ctrl + Shift + H` | Показати / приховати Stealth HUD |
| `Ctrl + Shift + C` | Очистити екран підказок та історію |
| `Ctrl + Shift + L` | Пауза / відновлення прослуховування |
| `Ctrl + Shift + Space` | Примусово дати відповідь на поточний буфер мовлення |
| `Ctrl + Shift + Q` | Фокус у поле ручного введення питання |
| `Ctrl + Shift + V` | Запитати текст із буфера обміну |
| `Ctrl + Shift + S` | Зробити скріншот екрана та проаналізувати його |
| `Ctrl + Shift + D` | Увімкнути / вимкнути голосове диктування в поле вводу |

Усі комбінації клавіш можна змінити в `config.json` (шаблон — у `config.example.json`).

---

## Структура проєкту

```text
LabHelper/
├── assets/
│   └── banner.svg                # Dark-mode банер для GitHub
├── labdefense/
│   ├── __init__.py
│   ├── ai_assistant.py           # Високорівневий фасад AI, історія та скасування
│   ├── answer_parser.py          # Парсер відповідей та перевірка file:line
│   ├── audio_capture.py          # WASAPI Loopback + Mic з адаптивним VAD
│   ├── config.py                 # Конфігурація, keyring-сховище, профілі лаб
│   ├── context_loader.py         # Індексатор коду та читач PDF/DOCX/MD
│   ├── first_run.py              # Майстер першого налаштування
│   ├── live_client.py            # Менеджер WebSocket-сесій Gemini Live API
│   ├── main.py                   # Головний оркестратор та гарячі клавіші
│   ├── model_router.py           # Hedged fallback, cooldowns та класифікація помилок
│   ├── model_stats.py            # EWMA-статистика затримок і помилок моделей
│   ├── prompts.py                # Системні промпти для Defense / Dub / Chat
│   └── stealth_hud.py            # PyQt5 Stealth HUD із WDA_EXCLUDEFROMCAPTURE
├── tests/
│   ├── conftest.py
│   ├── test_answer_parser.py
│   ├── test_audio_pipeline.py
│   ├── test_config.py
│   ├── test_context_loader.py
│   ├── test_fallback.py
│   ├── test_hud.py
│   ├── test_live_mode.py
│   ├── test_model_stats.py
│   └── test_modes.py
├── .github/
│   ├── workflows/tests.yml       # Windows CI із запуском pytest
│   ├── ISSUE_TEMPLATE/
│   └── PULL_REQUEST_TEMPLATE.md
├── config.example.json           # Приклад конфігурації без секретів
├── requirements.txt
├── run.py                        # Точка входу
└── LICENSE                       # Ліцензія MIT
```

---

## Тестування

```powershell
pytest -q
```

У CI тести запускаються на `windows-latest` зі змінною `QT_QPA_PLATFORM=offscreen`.

---

## Ліцензія

Проєкт поширюється за вільною ліцензією **MIT** — детальніше у файлі [LICENSE](LICENSE).
