# MikroTik WAN Monitor
![MikroTik WAN Monitor](assets/social-preview.png)
**Switch language / Переключить язык:** **[🇷🇺 Русский](#ru-doc)** · **[🇬🇧 English](#en-doc)**

---

<a id="ru-doc"></a>
## 🇷🇺 Инструкция

> **[🇬🇧 Switch to English](#en-doc)**

Виджет мониторинга трафика, ресурсов (`CPU` / `RAM`), пинга и суточного объёма трафика (`Σ(MT)` / `Σ`) для роутеров MikroTik.

### Быстрый старт
1. Импортируйте `mikrotik_daily_wan.rsc` на роутер MikroTik и выдайте пользователю API необходимые права (`read`, `api`, `write`).
2. Скопируйте `config.example.json` в `config.json` и укажите параметры подключения и интерфейсы.
3. Установите зависимости из `requirements.txt` и запустите `mikrotik_widget.py` (через `pythonw.exe` без консоли) или соберите `.exe` через `PyInstaller`.

---

<a id="en-doc"></a>
## 🇬🇧 Documentation

> **[🇷🇺 Переключиться на русский](#ru-doc)**

Windows desktop widget for real-time MikroTik traffic rates, sparkline graphs, `CPU` / `RAM` load, `PING` latency, and daily traffic totals (`Σ(MT)` / `Σ`).

### Quick Start
1. Import `mikrotik_daily_wan.rsc` on MikroTik and grant the API user required permissions (`read`, `api`, `write`).
2. Copy `config.example.json` to `config.json` and fill in connection settings and target interfaces.
3. Install dependencies from `requirements.txt` and run `mikrotik_widget.py` (via `pythonw.exe` without console) or build an `.exe` with `PyInstaller`.
