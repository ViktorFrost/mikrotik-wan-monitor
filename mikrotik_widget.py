from datetime import date
import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections import deque
import tkinter as tk
from tkinter import Menu, messagebox
import keyboard
import routeros_api
import pystray
from PIL import Image, ImageDraw

# Пути к файлам рядом со скриптом (или .exe)
BASE_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
STATE_FILE = os.path.join(BASE_DIR, "widget_state.json")
STATS_FILE = os.path.join(BASE_DIR, "traffic_stats.json")

DEFAULT_CONFIG = {
    "host": "192.168.88.1",
    "port": 8728,
    "username": "monitor",
    "password": "your_password",
    "use_ssl": False,
    "interfaces": ["lte1", "lte2"],
    "show_total": True,
    "use_router_daily": True,
    "hotkey": "ctrl+alt+m",
    "ping_host": "1.1.1.1",
    "ping_interval": 2.0,
    "interval": 1.0,
    "alpha": 0.90,
    "history_len": 60,
    "graph_width": 230,
    "graph_height": 54,
}


def load_config() -> dict:
    """Загружает config.json или создаёт шаблон при первом запуске."""
    if not os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_CONFIG, f, indent=2, ensure_ascii=False)
        except OSError:
            pass
        return DEFAULT_CONFIG.copy()

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            user_cfg = json.load(f)
        if not isinstance(user_cfg, dict):
            raise ValueError("Корневой элемент config.json должен быть объектом.")
        return {**DEFAULT_CONFIG, **user_cfg}
    except (json.JSONDecodeError, ValueError, OSError) as e:
        tmp_root = tk.Tk()
        tmp_root.withdraw()
        messagebox.showerror(
            "Ошибка config.json",
            f"Не удалось прочитать {CONFIG_FILE}:\n{e}\n\nБудут использованы настройки по умолчанию.",
        )
        tmp_root.destroy()
        return DEFAULT_CONFIG.copy()


CONFIG = load_config()


def _decode_ros_str(val) -> str:
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="ignore")
    return "" if val is None else str(val)


def _parse_ros_bytes(val) -> float | None:
    """Безопасно парсит счётчик байт из RouterOS (включая 64-битные значения)."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(max(0, val))
    s = _decode_ros_str(val).strip()
    if not s:
        return None
    try:
        return float(max(0, int(s)))
    except ValueError:
        try:
            return float(max(0.0, float(s)))
        except ValueError:
            return None


def format_speed(bps: int) -> str:
    """Форматирует биты в секунду в читаемый вид."""
    if bps >= 1_000_000_000:
        return f"{bps / 1_000_000_000:6.2f} Gbps"
    elif bps >= 1_000_000:
        return f"{bps / 1_000_000:6.2f} Mbps"
    elif bps >= 1_000:
        return f"{bps / 1_000:6.1f} Kbps"
    return f"{bps:6d} bps "


def format_bytes(num_bytes: float) -> str:
    """Форматирует объём данных в читаемый вид (КБ / МБ / ГБ)."""
    if num_bytes >= 1024**3:
        return f"{num_bytes / (1024**3):.2f} ГБ"
    elif num_bytes >= 1024**2:
        return f"{num_bytes / (1024**2):.1f} МБ"
    elif num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} КБ"
    return f"{int(num_bytes)} Б"


def format_scale(bps: int) -> str:
    """Короткий формат для подписи масштаба на графике."""
    if bps >= 1_000_000_000:
        return f"{bps / 1_000_000_000:.1f}G"
    elif bps >= 1_000_000:
        return f"{bps / 1_000_000:.1f}M"
    elif bps >= 1_000:
        return f"{bps / 1_000:.0f}K"
    return f"{bps}b"


def load_color(percent: int) -> str:
    """Возвращает цвет индикатора в зависимости от нагрузки."""
    if percent >= 90:
        return "#f38ba8"  # Красный
    if percent >= 70:
        return "#f9e2af"  # Жёлтый
    return "#a6adc8"      # Нейтральный светло-серый


def ping_color(ms: int | None) -> str:
    """Возвращает цвет индикатора пинга."""
    if ms is None or ms >= 150:
        return "#f38ba8"  # Красный
    if ms >= 80:
        return "#f9e2af"  # Жёлтый
    return "#a6e3a1"      # Зелёный


def create_tray_image() -> Image.Image:
    """Создаёт иконку 64x64 для системного трея."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle([4, 4, 60, 60], radius=12, fill="#1e1e2e", outline="#89b4fa", width=3)
    draw.rectangle([16, 18, 28, 48], fill="#a6e3a1")
    draw.rectangle([36, 28, 48, 48], fill="#fab387")
    return img


class MikroTikWidget:
    def __init__(self):
        self.root = tk.Tk()
        self.running = True
        self.visible = True
        self.tray_icon = None
        self._drag_x = 0
        self._drag_y = 0
        self._last_stats_save = time.monotonic()
        self.router_total_active = False

        state = self._load_state()
        self.topmost = state.get("topmost", True)
        self.compact = state.get("compact", False)
        self.saved_x = state.get("x")
        self.saved_y = state.get("y")

        self.compact_var = tk.BooleanVar(value=self.compact)
        self.topmost_var = tk.BooleanVar(value=self.topmost)

        self.history = {
            iface: {
                "rx": deque([0] * CONFIG["history_len"], maxlen=CONFIG["history_len"]),
                "tx": deque([0] * CONFIG["history_len"], maxlen=CONFIG["history_len"]),
            }
            for iface in CONFIG["interfaces"]
        }
        self.total_history = {
            "rx": deque([0] * CONFIG["history_len"], maxlen=CONFIG["history_len"]),
            "tx": deque([0] * CONFIG["history_len"], maxlen=CONFIG["history_len"]),
        }

        self.current_day = date.today().isoformat()
        self.session_bytes = {
            iface: {"rx": 0.0, "tx": 0.0}
            for iface in CONFIG["interfaces"]
        }
        self.total_session_bytes = {"rx": 0.0, "tx": 0.0}
        self._load_stats()

        self._setup_window()
        self._build_ui()
        self._refresh_vol_labels()
        self._apply_layout_mode()
        self._setup_bindings()
        self._start_tray()
        self._setup_hotkey()

        self.worker_thread = threading.Thread(target=self._poll_mikrotik, daemon=True)
        self.worker_thread.start()

        if str(CONFIG.get("ping_host", "")).strip():
            self.ping_thread = threading.Thread(target=self._poll_ping, daemon=True)
            self.ping_thread.start()

    def _load_state(self) -> dict:
        """Загружает сохранённую позицию и настройки окна."""
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}

    def _save_state(self):
        """Сохраняет текущую позицию и состояние окна в JSON."""
        try:
            state = {
                "x": self.root.winfo_x(),
                "y": self.root.winfo_y(),
                "topmost": self.topmost,
                "compact": self.compact,
            }
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)
        except OSError:
            pass

    def _load_stats(self):
        """Загружает накопленный за сегодня объём трафика из traffic_stats.json."""
        try:
            with open(STATS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return

        if not isinstance(data, dict) or data.get("date") != self.current_day:
            return

        ifaces_data = data.get("interfaces", {})
        if isinstance(ifaces_data, dict):
            for iface in self.session_bytes:
                entry = ifaces_data.get(iface, {})
                if isinstance(entry, dict):
                    self.session_bytes[iface]["rx"] = float(entry.get("rx", 0.0))
                    self.session_bytes[iface]["tx"] = float(entry.get("tx", 0.0))

        total_data = data.get("total", {})
        if isinstance(total_data, dict):
            self.total_session_bytes["rx"] = float(total_data.get("rx", 0.0))
            self.total_session_bytes["tx"] = float(total_data.get("tx", 0.0))

    def _save_stats(self, force: bool = False):
        """Сохраняет локальный суточный объём трафика на диск."""
        now = time.monotonic()
        if not force and (now - self._last_stats_save) < 15.0:
            return
        self._last_stats_save = now

        payload = {
            "date": self.current_day,
            "total": {
                "rx": round(self.total_session_bytes["rx"], 1),
                "tx": round(self.total_session_bytes["tx"], 1),
            },
            "interfaces": {
                iface: {
                    "rx": round(vals["rx"], 1),
                    "tx": round(vals["tx"], 1),
                }
                for iface, vals in self.session_bytes.items()
            },
        }
        try:
            with open(STATS_FILE, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
        except OSError:
            pass

    def _check_day_rollover(self):
        """Сбрасывает локальные счётчики трафика при наступлении нового дня."""
        today = date.today().isoformat()
        if today != self.current_day:
            self.current_day = today
            for iface in self.session_bytes:
                self.session_bytes[iface]["rx"] = 0.0
                self.session_bytes[iface]["tx"] = 0.0
            self.total_session_bytes["rx"] = 0.0
            self.total_session_bytes["tx"] = 0.0
            self._refresh_vol_labels()
            self._save_stats(force=True)

    def _refresh_vol_labels(self):
        """Обновляет текстовые подписи объёма трафика во всех карточках."""
        for iface, (_, _, vol_lbl, _) in self.iface_widgets.items():
            vol_lbl.config(
                text=(
                    f"Σ ↓ {format_bytes(self.session_bytes[iface]['rx'])}  "
                    f"↑ {format_bytes(self.session_bytes[iface]['tx'])}"
                )
            )
        _, _, t_vol_lbl, _ = self.total_widgets
        prefix = "Σ(MT)" if self.router_total_active else "Σ"
        t_vol_lbl.config(
            text=(
                f"{prefix} ↓ {format_bytes(self.total_session_bytes['rx'])}  "
                f"↑ {format_bytes(self.total_session_bytes['tx'])}"
            )
        )

    def _setup_window(self):
        self.root.title("MikroTik WAN Monitor")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", self.topmost)
        self.root.attributes("-alpha", CONFIG["alpha"])
        self.root.configure(bg="#1e1e2e")

        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()

        if (
            isinstance(self.saved_x, int)
            and isinstance(self.saved_y, int)
            and -50 <= self.saved_x <= screen_w - 60
            and 0 <= self.saved_y <= screen_h - 60
        ):
            x, y = self.saved_x, self.saved_y
        else:
            x, y = screen_w - 300, 40

        self.root.geometry(f"+{x}+{y}")

    def _create_traffic_block(self, parent, title: str, title_color: str, border_color: str = "#313244"):
        """Создаёт карточку интерфейса (или блока Total) со скоростями, объёмом и графиком."""
        frame = tk.Frame(
            parent, bg="#181825", padx=10, pady=8,
            highlightbackground=border_color, highlightthickness=1
        )
        frame.pack(fill="x", pady=4)

        tk.Label(
            frame, text=title, bg="#181825", fg=title_color,
            font=("Segoe UI", 10, "bold"), anchor="w"
        ).pack(fill="x", pady=(0, 2))

        rx_lbl = tk.Label(
            frame, text="↓    0.0 Kbps", bg="#181825", fg="#a6e3a1",
            font=("Consolas", 13, "bold"), anchor="w"
        )
        rx_lbl.pack(fill="x")

        tx_lbl = tk.Label(
            frame, text="↑    0.0 Kbps", bg="#181825", fg="#fab387",
            font=("Consolas", 13, "bold"), anchor="w"
        )
        tx_lbl.pack(fill="x")

        vol_lbl = tk.Label(
            frame, text="Σ ↓ 0 Б  ↑ 0 Б", bg="#181825", fg="#9399b2",
            font=("Consolas", 9), anchor="w"
        )
        vol_lbl.pack(fill="x", pady=(2, 6))

        canvas = tk.Canvas(
            frame,
            width=CONFIG["graph_width"],
            height=CONFIG["graph_height"],
            bg="#11111b",
            highlightthickness=1,
            highlightbackground="#313244",
        )
        canvas.pack(fill="x")

        return frame, rx_lbl, tx_lbl, vol_lbl, canvas

    def _build_ui(self):
        self.container = tk.Frame(
            self.root, bg="#1e1e2e", padx=14, pady=12,
            highlightbackground="#313244", highlightthickness=1
        )
        self.container.pack(fill="both", expand=True)

        # Верхняя строка заголовка: название и статус
        header = tk.Frame(self.container, bg="#1e1e2e")
        header.pack(fill="x", pady=(0, 2))

        tk.Label(
            header, text="MikroTik WAN", bg="#1e1e2e", fg="#cdd6f4",
            font=("Segoe UI", 11, "bold")
        ).pack(side="left")

        self.status_dot = tk.Label(
            header, text="●", bg="#1e1e2e", fg="#f9e2af", font=("Segoe UI", 12)
        )
        self.status_dot.pack(side="right")

        # Строка системных ресурсов: CPU, RAM и PING
        sys_bar = tk.Frame(self.container, bg="#1e1e2e")
        sys_bar.pack(fill="x", pady=(0, 8))

        self.cpu_lbl = tk.Label(
            sys_bar, text="CPU:--%", bg="#1e1e2e", fg="#a6adc8",
            font=("Consolas", 9, "bold")
        )
        self.cpu_lbl.pack(side="left")

        self.ping_lbl = tk.Label(
            sys_bar, text="PING:--ms", bg="#1e1e2e", fg="#a6adc8",
            font=("Consolas", 9, "bold")
        )
        if str(CONFIG.get("ping_host", "")).strip():
            self.ping_lbl.pack(side="right")

        self.ram_lbl = tk.Label(
            sys_bar, text="RAM:--%", bg="#1e1e2e", fg="#a6adc8",
            font=("Consolas", 9, "bold")
        )
        self.ram_lbl.pack(side="left", expand=True)

        # Блок суммарного трафика (Total)
        self.total_frame, t_rx, t_tx, t_vol, t_canvas = self._create_traffic_block(
            self.container,
            title="TOTAL WAN",
            title_color="#cba6f7",
            border_color="#45475a",
        )
        self.total_widgets = (t_rx, t_tx, t_vol, t_canvas)

        # Общий контейнер для отдельных интерфейсов
        self.ifaces_container = tk.Frame(self.container, bg="#1e1e2e")
        self.ifaces_container.pack(fill="x")

        self.iface_widgets = {}
        for iface in CONFIG["interfaces"]:
            _, rx_lbl, tx_lbl, vol_lbl, canvas = self._create_traffic_block(
                self.ifaces_container,
                title=iface,
                title_color="#89b4fa",
            )
            self.iface_widgets[iface] = (rx_lbl, tx_lbl, vol_lbl, canvas)

        # Контекстное меню виджета (ПКМ)
        self.menu = Menu(self.root, tearoff=0, bg="#1e1e2e", fg="#cdd6f4")
        self.menu.add_checkbutton(
            label="Компактный режим (только Total)",
            variable=self.compact_var,
            command=self._toggle_compact,
        )
        self.menu.add_checkbutton(
            label="Поверх всех окон",
            variable=self.topmost_var,
            command=self._toggle_topmost,
        )
        self.menu.add_command(label="Сбросить счётчик трафика", command=self._reset_session)
        self.menu.add_command(label="Открыть config.json", command=self._open_config)
        self.menu.add_command(label="Перезапустить", command=self._restart)
        self.menu.add_command(label="Свернуть в трей", command=self._hide_window)
        self.menu.add_separator()
        self.menu.add_command(label="Выход", command=self._close)

    def _apply_layout_mode(self):
        """Показывает или скрывает отдельные интерфейсы в зависимости от компактного режима."""
        if self.compact:
            self.total_frame.pack(fill="x", pady=4)
            self.ifaces_container.pack_forget()
        else:
            if CONFIG.get("show_total", True):
                self.total_frame.pack(fill="x", pady=4)
            else:
                self.total_frame.pack_forget()
            self.ifaces_container.pack(fill="x")

            for iface, (_, _, _, canvas) in self.iface_widgets.items():
                self._draw_graph(canvas, self.history[iface]["rx"], self.history[iface]["tx"])

    def _setup_bindings(self):
        self.root.bind("<ButtonPress-1>", self._start_drag)
        self.root.bind("<B1-Motion>", self._on_drag)
        self.root.bind("<ButtonRelease-1>", self._stop_drag)
        self.root.bind("<Double-Button-1>", self._on_double_click)
        self.root.bind("<Button-3>", self._show_menu)

    def _setup_hotkey(self):
        """Регистрирует глобальную горячую клавишу для показа/скрытия виджета."""
        hotkey = str(CONFIG.get("hotkey", "")).strip()
        if not hotkey:
            return
        try:
            keyboard.add_hotkey(
                hotkey,
                lambda: self.root.after(0, self._toggle_visibility),
            )
        except ValueError:
            pass

    def _start_tray(self):
        tray_menu = pystray.Menu(
            pystray.MenuItem("Показать / Скрыть", self._on_tray_toggle, default=True),
            pystray.MenuItem(
                "Компактный режим",
                self._on_tray_compact,
                checked=lambda item: self.compact,
            ),
            pystray.MenuItem(
                "Поверх всех окон",
                self._on_tray_topmost,
                checked=lambda item: self.topmost,
            ),
            pystray.MenuItem("Сбросить счётчик трафика", self._on_tray_reset_session),
            pystray.MenuItem("Открыть config.json", self._on_tray_open_config),
            pystray.MenuItem("Перезапустить", self._on_tray_restart),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Выход", self._on_tray_exit),
        )
        self.tray_icon = pystray.Icon(
            "mikrotik_wan_widget",
            create_tray_image(),
            "MikroTik WAN Monitor",
            tray_menu,
        )
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    # --- Обработчики событий из трея ---
    def _on_tray_toggle(self, icon, item):
        self.root.after(0, self._toggle_visibility)

    def _on_tray_compact(self, icon, item):
        self.root.after(0, self._toggle_compact)

    def _on_tray_topmost(self, icon, item):
        self.root.after(0, self._toggle_topmost)

    def _on_tray_reset_session(self, icon, item):
        self.root.after(0, self._reset_session)

    def _on_tray_open_config(self, icon, item):
        self.root.after(0, self._open_config)

    def _on_tray_restart(self, icon, item):
        self.root.after(0, self._restart)

    def _on_tray_exit(self, icon, item):
        self.root.after(0, self._close)

    # --- Управление окном ---
    def _hide_window(self):
        self.visible = False
        self.root.withdraw()

    def _show_window(self):
        self.visible = True
        self.root.deiconify()
        self.root.attributes("-topmost", self.topmost)
        self.root.lift()

    def _toggle_visibility(self):
        if self.visible:
            self._hide_window()
        else:
            self._show_window()

    def _toggle_compact(self):
        self.compact = not self.compact
        self.compact_var.set(self.compact)
        self._apply_layout_mode()
        self._save_state()

    def _on_double_click(self, event):
        self._toggle_compact()

    def _reset_session(self):
        """Обнуляет локальные счётчики объёма трафика."""
        for iface in self.session_bytes:
            self.session_bytes[iface]["rx"] = 0.0
            self.session_bytes[iface]["tx"] = 0.0
        self.total_session_bytes["rx"] = 0.0
        self.total_session_bytes["tx"] = 0.0
        self._refresh_vol_labels()
        self._save_stats(force=True)

    def _open_config(self):
        """Открывает config.json в Блокноте (или в редакторе по умолчанию)."""
        try:
            subprocess.Popen(["notepad.exe", CONFIG_FILE])
        except OSError:
            os.startfile(CONFIG_FILE)

    def _cleanup(self):
        """Освобождает ресурсы и сохраняет состояние перед выходом."""
        self.running = False
        self._save_state()
        self._save_stats(force=True)
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass
        if self.tray_icon is not None:
            self.tray_icon.stop()

    def _restart(self):
        """Перезапускает виджет для применения изменений из config.json."""
        self._cleanup()
        self.root.destroy()

        if getattr(sys, "frozen", False):
            subprocess.Popen([sys.executable] + sys.argv[1:])
        else:
            subprocess.Popen([sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
        os._exit(0)

    def _start_drag(self, event):
        self._drag_x = event.x
        self._drag_y = event.y

    def _on_drag(self, event):
        x = self.root.winfo_x() + (event.x - self._drag_x)
        y = self.root.winfo_y() + (event.y - self._drag_y)
        self.root.geometry(f"+{x}+{y}")

    def _stop_drag(self, event):
        self._save_state()

    def _show_menu(self, event):
        self.menu.tk_popup(event.x_root, event.y_root)

    def _toggle_topmost(self):
        self.topmost = not self.topmost
        self.topmost_var.set(self.topmost)
        self.root.attributes("-topmost", self.topmost)
        self._save_state()

    def _close(self):
        self._cleanup()
        self.root.destroy()

    def _draw_graph(self, canvas: tk.Canvas, rx_hist: deque, tx_hist: deque):
        canvas.delete("all")
        w = CONFIG["graph_width"]
        h = CONFIG["graph_height"]
        pad_top = 6
        pad_bottom = 3
        usable_h = h - pad_top - pad_bottom

        mid_y = pad_top + usable_h / 2
        canvas.create_line(0, mid_y, w, mid_y, fill="#1e1e2e", dash=(2, 4))

        max_val = max(max(rx_hist), max(tx_hist), 100_000)

        n = len(rx_hist)
        step_x = w / max(n - 1, 1)

        rx_points = []
        tx_points = []
        for i, (rx, tx) in enumerate(zip(rx_hist, tx_hist)):
            x = i * step_x
            y_rx = h - pad_bottom - (rx / max_val) * usable_h
            y_tx = h - pad_bottom - (tx / max_val) * usable_h
            rx_points.extend((x, y_rx))
            tx_points.extend((x, y_tx))

        if len(tx_points) >= 4:
            canvas.create_line(*tx_points, fill="#fab387", width=1.5, smooth=False)
        if len(rx_points) >= 4:
            canvas.create_line(*rx_points, fill="#a6e3a1", width=1.8, smooth=False)

        canvas.create_text(
            w - 4, 4, text=format_scale(max_val), anchor="ne",
            fill="#6c7086", font=("Consolas", 8)
        )

    def _update_ping_ui(self, ms: int | None):
        if not self.running:
            return
        if ms is None:
            self.ping_lbl.config(text="PING:ERR", fg=ping_color(None))
        else:
            self.ping_lbl.config(text=f"PING:{ms}ms", fg=ping_color(ms))

    def _poll_ping(self):
        """Измеряет TCP-задержку до ping_host:53 в отдельном потоке."""
        host = str(CONFIG.get("ping_host", "1.1.1.1")).strip()
        interval = max(float(CONFIG.get("ping_interval", 2.0)), 0.5)

        while self.running:
            start = time.perf_counter()
            ms = None
            try:
                with socket.create_connection((host, 53), timeout=1.5):
                    ms = max(1, int((time.perf_counter() - start) * 1000))
            except OSError:
                ms = None

            self.root.after(0, self._update_ping_ui, ms)
            time.sleep(interval)

    def _update_ui(
        self,
        traffic_data: dict,
        sys_data: dict,
        router_daily: tuple[float, float] | None,
        online: bool,
        dt: float = 0.0,
    ):
        if not self.running:
            return

        self._check_day_rollover()
        self.status_dot.config(fg="#a6e3a1" if online else "#f38ba8")

        if online and sys_data:
            cpu = sys_data.get("cpu", 0)
            ram = sys_data.get("ram", 0)
            self.cpu_lbl.config(text=f"CPU:{cpu:2d}%", fg=load_color(cpu))
            self.ram_lbl.config(text=f"RAM:{ram:2d}%", fg=load_color(ram))
        elif not online:
            self.cpu_lbl.config(text="CPU:--%", fg="#6c7086")
            self.ram_lbl.config(text="RAM:--%", fg="#6c7086")

        total_rx = 0
        total_tx = 0

        for iface, (rx_lbl, tx_lbl, vol_lbl, canvas) in self.iface_widgets.items():
            if online and iface in traffic_data:
                rx, tx = traffic_data[iface]
                total_rx += rx
                total_tx += tx

                if dt > 0:
                    self.session_bytes[iface]["rx"] += (rx / 8.0) * dt
                    self.session_bytes[iface]["tx"] += (tx / 8.0) * dt

                rx_lbl.config(text=f"↓ {format_speed(rx)}")
                tx_lbl.config(text=f"↑ {format_speed(tx)}")
                vol_lbl.config(
                    text=(
                        f"Σ ↓ {format_bytes(self.session_bytes[iface]['rx'])}  "
                        f"↑ {format_bytes(self.session_bytes[iface]['tx'])}"
                    )
                )

                self.history[iface]["rx"].append(rx)
                self.history[iface]["tx"].append(tx)
                if self.visible and not self.compact:
                    self._draw_graph(canvas, self.history[iface]["rx"], self.history[iface]["tx"])
            elif not online:
                rx_lbl.config(text="↓   Offline  ")
                tx_lbl.config(text="↑   Offline  ")

        # Обновляем блок Total (приоритетно из MikroTik, при отсутствии — локальный fallback)
        t_rx_lbl, t_tx_lbl, t_vol_lbl, t_canvas = self.total_widgets
        if online:
            if router_daily is not None:
                self.router_total_active = True
                shown_rx, shown_tx = router_daily
            else:
                self.router_total_active = False
                if dt > 0:
                    self.total_session_bytes["rx"] += (total_rx / 8.0) * dt
                    self.total_session_bytes["tx"] += (total_tx / 8.0) * dt
                shown_rx = self.total_session_bytes["rx"]
                shown_tx = self.total_session_bytes["tx"]

            prefix = "Σ(MT)" if self.router_total_active else "Σ"
            t_rx_lbl.config(text=f"↓ {format_speed(total_rx)}")
            t_tx_lbl.config(text=f"↑ {format_speed(total_tx)}")
            t_vol_lbl.config(
                text=f"{prefix} ↓ {format_bytes(shown_rx)}  ↑ {format_bytes(shown_tx)}"
            )
            self.total_history["rx"].append(total_rx)
            self.total_history["tx"].append(total_tx)
            if self.visible and (self.compact or CONFIG.get("show_total", True)):
                self._draw_graph(t_canvas, self.total_history["rx"], self.total_history["tx"])

            if not self.router_total_active:
                self._save_stats(force=False)
        else:
            t_rx_lbl.config(text="↓   Offline  ")
            t_tx_lbl.config(text="↑   Offline  ")

    def _poll_mikrotik(self):
        ifaces_param = ",".join(CONFIG["interfaces"])
        use_router_daily = bool(CONFIG.get("use_router_daily", True))
        pool = None
        last_tick = None

        while self.running:
            try:
                if pool is None:
                    pool = routeros_api.RouterOsApiPool(
                        host=CONFIG["host"],
                        username=CONFIG["username"],
                        password=CONFIG["password"],
                        port=CONFIG["port"],
                        use_ssl=CONFIG["use_ssl"],
                        plaintext_login=True,
                    )
                    api = pool.get_api()
                    iface_resource = api.get_resource("/interface")
                    sys_resource = api.get_resource("/system/resource")
                    env_resource = api.get_resource("/system/script/environment") if use_router_daily else None

                stats = iface_resource.call(
                    "monitor-traffic",
                    {"interface": ifaces_param, "once": ""}
                )

                now = time.monotonic()
                dt = (now - last_tick) if last_tick is not None else float(CONFIG["interval"])
                dt = max(0.0, min(dt, 10.0))
                last_tick = now

                traffic_data = {}
                for item in stats:
                    name = _decode_ros_str(item.get("name", ""))
                    rx = int(item.get("rx-bits-per-second", 0))
                    tx = int(item.get("tx-bits-per-second", 0))
                    traffic_data[name] = (rx, tx)

                sys_data = {}
                res_list = sys_resource.get()
                if res_list:
                    res = res_list[0]
                    cpu_load = int(res.get("cpu-load", 0))
                    total_mem = int(res.get("total-memory", 0))
                    free_mem = int(res.get("free-memory", 0))
                    ram_used_pct = (
                        int(((total_mem - free_mem) / total_mem) * 100)
                        if total_mem > 0 else 0
                    )
                    sys_data = {"cpu": cpu_load, "ram": ram_used_pct}

                router_daily = None
                if env_resource is not None:
                    try:
                        env_items = env_resource.get()
                        env_map = {
                            _decode_ros_str(item.get("name", "")): item.get("value")
                            for item in env_items
                        }
                        rx_b = _parse_ros_bytes(env_map.get("dailyRxTotal"))
                        tx_b = _parse_ros_bytes(env_map.get("dailyTxTotal"))
                        if rx_b is not None and tx_b is not None:
                            router_daily = (rx_b, tx_b)
                    except Exception:
                        router_daily = None

                self.root.after(0, self._update_ui, traffic_data, sys_data, router_daily, True, dt)
                time.sleep(CONFIG["interval"])

            except Exception:
                last_tick = None
                self.root.after(0, self._update_ui, {}, {}, None, False, 0.0)
                if pool is not None:
                    try:
                        pool.disconnect()
                    except Exception:
                        pass
                    pool = None
                time.sleep(3)

        if pool is not None:
            try:
                pool.disconnect()
            except Exception:
                pass

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    app = MikroTikWidget()
    app.run()