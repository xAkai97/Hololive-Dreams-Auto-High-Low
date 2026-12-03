import contextlib
import ctypes

# Configure DPI before Tk or any capture/input library creates a window. This
# keeps template coordinates aligned on scaled and multi-monitor desktops.
with contextlib.suppress(Exception):
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

with contextlib.suppress(Exception):
    # SetPreferredAppMode (ordinal 135): 2 = ForceDark
    # Instructs Windows 10/11 Desktop Window Manager to render Win32 popup
    # menus with dark backgrounds and text. Note: on Windows 10, the native
    # Win32 popup menu non-client border outline is still rendered white/light
    # by the OS DWM for TrackPopupMenu.
    uxtheme = ctypes.windll.uxtheme
    uxtheme[135](2)  # type: ignore[index]
    uxtheme[136]()  # type: ignore[index]

import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import keyboard
from PIL import Image, ImageDraw, ImageTk

# Ensure src directory is accessible when running from source or bundle
SRC_DIR = Path(__file__).resolve().parent / "src"
if SRC_DIR.exists() and str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

# Configure Numba cache directory for frozen packaging before importing modules that use Numba
if getattr(sys, "frozen", False):
    with contextlib.suppress(Exception):
        app_data = os.getenv("APPDATA")
        numba_cache = (
            (Path(app_data) / "HololiveDreamsAuto" / "numba_cache")
            if app_data
            else (Path(sys.executable).parent / "numba_cache")
        )
        numba_cache.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("NUMBA_CACHE_DIR", str(numba_cache))

import auto_bot
import localization
from strategies import STRATEGY_REGISTRY

STRATEGY_KEYS: tuple[str, ...] = tuple(STRATEGY_REGISTRY.keys())

# Must be executed before window creation: Notify Windows this is an independent app to bind its taskbar icon
with contextlib.suppress(Exception):
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("hololive.dreams.autobot.v1")

TRANSLATIONS = localization.TRANSLATIONS


from src.ui import (
    THEME_PALETTES,
    CanvasCheckbutton,
    CanvasHeaderLabel,
    CanvasSegmentedPill,
    DummyFrame,
    ModernMenu,
    RedirectText,
    SegmentProxy,
    ToolTip,
    clean_old_logs,
    discover_backgrounds,
    draw_glass_card,
    get_available_ui_font_families,
    get_locale_font_family,
    is_trivial_log_content,
    is_windows_dark_mode,
    load_background_image,
    load_saved_stats,
    rotate_previous_log,
    set_window_dark_titlebar,
)
from src.ui import (
    export_benchmark_csv as ui_export_benchmark_csv,
)
from src.ui import (
    export_benchmark_json as ui_export_benchmark_json,
)
from src.ui import (
    open_custom_parametric_dialog as ui_open_custom_parametric_dialog,
)
from src.ui import (
    open_settings_dialog as ui_open_settings_dialog,
)
from src.ui import (
    show_benchmark_results_dialog as ui_show_benchmark_results_dialog,
)
from src.ui import (
    show_help_about as ui_show_help_about,
)
from src.ui import (
    show_help_rules as ui_show_help_rules,
)
from src.ui import (
    show_help_strategies as ui_show_help_strategies,
)
from src.ui import (
    show_settlement_modal as ui_show_settlement_modal,
)


class HololiveBotUI(tk.Tk):
    def __init__(self):
        saved_config = auto_bot.load_config()
        self.current_lang = saved_config.get("language", localization.get_lang())
        localization.set_lang(self.current_lang)

        self.log_retention_days = auto_bot.cfg_get_int(saved_config, "log_retention_days", 14, min_val=0)
        self.log_max_size_mb = auto_bot.cfg_get_int(saved_config, "log_max_size_mb", 20, min_val=0)
        self.settlement_recovery_mode = str(saved_config.get("settlement_recovery_mode", "auto"))
        self.settlement_ocr_timeout = auto_bot.cfg_get_float(saved_config, "settlement_ocr_timeout", 8.0, min_val=1.0)

        rotate_previous_log(
            max_days=self.log_retention_days,
            max_size_mb=self.log_max_size_mb,
            lang=self.current_lang,
        )
        with contextlib.suppress(Exception):
            log_file = auto_bot.APP_DIR / "log.txt"
            start_time_str = auto_bot.format_session_timestamp()
            if log_file.exists() and log_file.stat().st_size > 0:
                with open(log_file, "a", encoding="utf-8", errors="replace") as f:
                    f.write(f"\n=== UI Session Resumed: {start_time_str} ===\n")
            else:
                log_file.write_text(f"=== UI Session Started: {start_time_str} ===\n", encoding="utf-8")

        super().__init__()

        self.bot_thread = None
        self.is_running = False
        self.custom_font_family = str(saved_config.get("custom_font_family", "auto"))
        self.font_scale = auto_bot.cfg_get_int(saved_config, "font_scale", 100, min_val=80, max_val=130)
        self.font_family = self.get_effective_font_family()
        self.show_bg = False

        self.current_coins, self.current_fails, self.current_profit = load_saved_stats()

        self.title(TRANSLATIONS.get(self.current_lang, {}).get("title", "Hololive Dreams Auto Bot"))
        # Prefer PNG icon so taskbar icon never falls back to blank placeholder
        try:
            icon_candidates = [
                auto_bot.RESOURCE_DIR / "assets" / "icons" / "icon_transparent.png",
                auto_bot.RESOURCE_DIR / "icon_transparent.png",
                auto_bot.RESOURCE_DIR / "assets" / "icons" / "icon.png",
                auto_bot.RESOURCE_DIR / "icon.png",
                auto_bot.RESOURCE_DIR / "assets" / "icons" / "icon.ico",
                auto_bot.RESOURCE_DIR / "icon.ico",
            ]
            for candidate in icon_candidates:
                if candidate.exists():
                    if candidate.suffix.lower() == ".ico":
                        self.iconbitmap(str(candidate))
                    else:
                        self._app_icon = ImageTk.PhotoImage(file=str(candidate))
                        self.iconphoto(True, self._app_icon)  # type: ignore[arg-type]
                    break
        except Exception as e:  # noqa: BLE001
            print(f"[Warning] Failed to load application icon: {e}")

        self.layout_mode = str(saved_config.get("layout_mode", "adaptive")).strip().lower()
        if self.layout_mode not in ("adaptive", "single", "two_col"):
            self.layout_mode = "adaptive"
        self.layout_var = tk.StringVar(value=self.layout_mode)
        self.show_log = bool(saved_config.get("show_log", False))
        self.var_show_log = tk.BooleanVar(value=self.show_log)

        if self.layout_mode == "two_col":
            init_h = self.get_adaptive_two_col_height()
            self.geometry(f"920x{init_h}")
            self.minsize(760, 500)
        else:
            try:
                screen_h = self.winfo_screenheight()
            except Exception:  # noqa: BLE001
                screen_h = 1080
            init_h = min(980, max(700, screen_h - 80)) if self.show_log else 850
            self.geometry(f"480x{init_h}")
            self.minsize(420, 620)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

        self.last_w = 0
        self.last_h = 0

        self.menubar_frame = tk.Frame(self, bg="#18181B")
        self.menubar_frame.pack(side="top", fill="x")

        self.canvas = tk.Canvas(self, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)

        self.bg_candidates = self._discover_backgrounds()
        saved_bg = auto_bot.cfg_get_int(saved_config, "background_index", -1)
        self.bg_index = saved_bg if (-1 <= saved_bg < len(self.bg_candidates)) else -1
        self.theme_mode = saved_config.get("theme_mode", "system")
        if self.theme_mode not in ("system", "light", "dark"):
            self.theme_mode = "system"
        self.theme_var = tk.StringVar(value=self.theme_mode)
        self.field_box_opacity = auto_bot.cfg_get_int(saved_config, "field_box_opacity", 30, min_val=0, max_val=100)
        self.original_bg = None
        self._load_current_bg()

        self.bg_id = self.canvas.create_image(0, 0, anchor="nw")
        self.stats_card_id = self.canvas.create_rectangle(0, 0, 0, 0, fill="#FFFFFF", outline="#E2E8F0", width=1)
        self.settings_card_id = self.canvas.create_rectangle(0, 0, 0, 0, fill="#FFFFFF", outline="#E2E8F0", width=1)

        self.style = ttk.Style(self)
        for theme_name in ("vista", "clam"):
            with contextlib.suppress(Exception):
                self.style.theme_use(theme_name)
                break
        self.style.configure("TButton", font=(self.font_family, 9, "bold"), padding=(6, 3))
        self.style.configure("Hotkey.TButton", font=(self.font_family, 10, "bold"), padding=(8, 2))
        self.style.configure("Tab.TButton", font=(self.font_family, 9, "bold"), padding=(4, 3))
        self.style.configure("ActiveTab.TButton", font=(self.font_family, 9, "bold"), padding=(4, 3))
        self.style.configure("Config.TButton", font=(self.font_family, 9, "bold"), padding=(4, 2))
        self.style.configure("ModifierDrawer.TButton", font=(self.font_family, 9, "bold"), padding=(8, 4))
        self.style.configure("ModifierCard.TFrame", background="#FFFFFF")
        self.style.configure("ModifierCard.TLabel", background="#FFFFFF")
        self.style.configure("ModifierCard.TCheckbutton", background="#FFFFFF")

        font_normal = (self.font_family, 12, "bold")
        font_log = (self.font_family, 12, "bold")

        self.title_id = self.canvas.create_text(0, 0, text="", state="hidden")

        self.lang_label_id = self.canvas.create_text(0, 0, text="", state="hidden")
        available_langs = localization.load_external_locales()
        self.lang_keys = [code for code, _ in available_langs]
        lang_values = [name for _, name in available_langs]
        self.combo_lang = ttk.Combobox(self, values=lang_values, state="readonly")
        initial_idx = self.lang_keys.index(self.current_lang) if self.current_lang in self.lang_keys else 0
        self.combo_lang.current(initial_idx)
        self.current_lang = self.lang_keys[initial_idx]
        localization.set_lang(self.current_lang)
        self.combo_lang.bind("<<ComboboxSelected>>", self.change_language)
        self.combo_window = self.canvas.create_window(0, 0, window=self.combo_lang, anchor="e", state="hidden")

        self.lbl_setting_bg_id = self.canvas.create_text(0, 0, text="", state="hidden")
        self.combo_bg = ttk.Combobox(self, state="readonly")
        self.combo_bg.bind("<<ComboboxSelected>>", self.on_bg_combo_change)
        self.combo_bg_win = self.canvas.create_window(0, 0, window=self.combo_bg, anchor="e", state="hidden")

        self.lbl_setting_layout_id = self.canvas.create_text(0, 0, text="", state="hidden")
        self._layout_keys = ["adaptive", "single", "two_col"]
        self.combo_setting_layout = ttk.Combobox(self, state="readonly")
        self.combo_setting_layout.bind("<<ComboboxSelected>>", self._on_setting_layout_change)
        self.combo_setting_layout_win = self.canvas.create_window(
            0, 0, window=self.combo_setting_layout, anchor="e", state="hidden"
        )

        self.bg_var = tk.IntVar(value=self._get_bg_var_value())
        self.lang_var = tk.StringVar(value=self.current_lang)

        self.hotkey_label_id = self.canvas.create_text(
            0, 0, font=(self.font_family, 8, "bold"), fill="#111111", anchor="center"
        )
        saved_hotkey = saved_config.get("hotkey", "INSERT")
        self.current_hotkey = saved_hotkey if saved_hotkey else "INSERT"
        self.is_listening = False

        self.btn_hotkey = ttk.Button(
            self,
            text=f"[ {self.current_hotkey} ]",
            command=self.start_listen_hotkey,
            style="Hotkey.TButton",
        )
        self.hotkey_window = self.canvas.create_window(0, 0, window=self.btn_hotkey, anchor="center")
        ToolTip(self.btn_hotkey, lambda: localization.tr("hotkey_prompt", self.current_lang))

        try:
            keyboard.add_hotkey(self.current_hotkey, self._on_hotkey_pressed)
        except Exception as e:  # noqa: BLE001
            print(f"[Warning] Failed to register saved hotkey '{self.current_hotkey}': {e}. Falling back to INSERT.")
            self.current_hotkey = "INSERT"
            with contextlib.suppress(Exception):
                keyboard.add_hotkey(self.current_hotkey, self._on_hotkey_pressed)

        self.companion_hotkey_label_id = self.canvas.create_text(
            0, 0, font=(self.font_family, 8, "bold"), fill="#111111", anchor="center"
        )
        saved_companion_hotkey = saved_config.get("hotkey_companion", "F9")
        self.current_companion_hotkey = saved_companion_hotkey if saved_companion_hotkey else "F9"
        self.is_listening_companion = False

        self.btn_companion_hotkey = ttk.Button(
            self,
            text=f"[ {self.current_companion_hotkey} ]",
            command=self.start_listen_companion_hotkey,
            style="Hotkey.TButton",
        )
        self.companion_hotkey_window = self.canvas.create_window(
            0, 0, window=self.btn_companion_hotkey, anchor="center"
        )
        ToolTip(
            self.btn_companion_hotkey,
            lambda: localization.tr("hotkey_companion_prompt", self.current_lang),
        )

        try:
            keyboard.add_hotkey(self.current_companion_hotkey, self._on_companion_hotkey_pressed)
        except Exception as e:  # noqa: BLE001
            print(
                f"[Warning] Failed to register saved companion hotkey '{self.current_companion_hotkey}': {e}. Falling back to F9."
            )
            self.current_companion_hotkey = "F9"
            with contextlib.suppress(Exception):
                keyboard.add_hotkey(self.current_companion_hotkey, self._on_companion_hotkey_pressed)

        self.var_scan_mode = tk.BooleanVar(value=False)

        # Persistent user settings
        saved_target = auto_bot.cfg_get_int(saved_config, "target_limit", 20000, min_val=1000, max_val=50000)
        self.target_limit = 20000 if saved_target == 19800 else saved_target
        self.ticket_cost = auto_bot.cfg_get_int(saved_config, "ticket_cost", 50, min_val=0, max_val=1000)
        self.param_min_win_rate = auto_bot.cfg_get_int(saved_config, "param_min_win_rate", 60, min_val=10, max_val=95)
        saved_cushion = auto_bot.cfg_get_int(saved_config, "param_cushion_target", 19800, min_val=1000, max_val=50000)
        self.param_cushion_target = 19800 if saved_cushion == 20000 else saved_cushion
        self.param_sprint_target = auto_bot.cfg_get_int(
            saved_config, "param_sprint_target", 10000, min_val=1000, max_val=100000
        )
        self.param_max_doubles = auto_bot.cfg_get_int(saved_config, "param_max_doubles", 10, min_val=0, max_val=20)
        self.hunt_14k_attempts = auto_bot.cfg_get_int(saved_config, "hunt_14k_attempts", 0, min_val=0, max_val=10000)
        self.param_drop_seven_eight = auto_bot.cfg_get_bool(saved_config, "param_drop_seven_eight", False)
        self.modifiers_expanded = auto_bot.cfg_get_bool(saved_config, "modifiers_expanded", True)
        self.cat_cards_expanded = auto_bot.cfg_get_bool(saved_config, "mod_cat_cards_expanded", True)
        self.cat_bail_expanded = auto_bot.cfg_get_bool(saved_config, "mod_cat_bail_expanded", True)
        self.cat_prog_expanded = auto_bot.cfg_get_bool(saved_config, "mod_cat_prog_expanded", True)
        self.mod_fast_build = auto_bot.cfg_get_bool(saved_config, "mod_fast_build", False)
        self.mod_drop_78 = auto_bot.cfg_get_bool(saved_config, "mod_drop_78", self.param_drop_seven_eight)
        self.mod_drop_6789 = auto_bot.cfg_get_bool(saved_config, "mod_drop_6789", False)
        self.mod_drop_8 = auto_bot.cfg_get_bool(saved_config, "mod_drop_8", False)
        self.mod_free_roll = auto_bot.cfg_get_bool(saved_config, "mod_free_roll", False)
        self.mod_sprint_floor = auto_bot.cfg_get_bool(saved_config, "mod_sprint_floor", False)
        self.mod_mega_sprint = auto_bot.cfg_get_bool(saved_config, "mod_mega_sprint", False)
        self.mod_force_19900 = auto_bot.cfg_get_bool(saved_config, "mod_force_19900", False)
        self.mod_hunt_14k = auto_bot.cfg_get_bool(saved_config, "mod_hunt_14k", False)
        self.var_mod_fast_build = tk.BooleanVar(value=self.mod_fast_build)
        self.var_mod_drop_78 = tk.BooleanVar(value=self.mod_drop_78)
        self.var_mod_drop_6789 = tk.BooleanVar(value=self.mod_drop_6789)
        self.var_mod_drop_8 = tk.BooleanVar(value=self.mod_drop_8)
        self.var_mod_free_roll = tk.BooleanVar(value=self.mod_free_roll)
        self.var_mod_sprint_floor = tk.BooleanVar(value=self.mod_sprint_floor)
        self.var_mod_mega_sprint = tk.BooleanVar(value=self.mod_mega_sprint)
        self.var_mod_force_19900 = tk.BooleanVar(value=self.mod_force_19900)
        self.var_mod_hunt_14k = tk.BooleanVar(value=self.mod_hunt_14k)
        self.debug_logging = bool(saved_config.get("debug_logging", False))
        self.var_debug_logging = tk.BooleanVar(value=self.debug_logging)
        auto_bot._debug_logging_enabled = self.debug_logging
        default_a2 = saved_config.get("opp_a2", True)
        default_3k = saved_config.get("opp_3k", False)
        default_4q = saved_config.get("opp_4q", False)
        default_5j = saved_config.get("opp_5j", False)
        default_610 = saved_config.get("opp_610", False)
        default_79 = saved_config.get("opp_79", False)
        default_8 = saved_config.get("opp_8", False)
        self.opp_a2 = bool(default_a2)
        self.opp_3k = bool(default_3k)
        self.opp_4q = bool(default_4q)
        self.opp_5j = bool(default_5j)
        self.opp_610 = bool(default_610)
        self.opp_79 = bool(default_79)
        self.opp_8 = bool(default_8)
        self.var_opp_a2 = tk.BooleanVar(value=self.opp_a2)
        self.var_opp_3k = tk.BooleanVar(value=self.opp_3k)
        self.var_opp_4q = tk.BooleanVar(value=self.opp_4q)
        self.var_opp_5j = tk.BooleanVar(value=self.opp_5j)
        self.var_opp_610 = tk.BooleanVar(value=self.opp_610)
        self.var_opp_79 = tk.BooleanVar(value=self.opp_79)
        self.var_opp_8 = tk.BooleanVar(value=self.opp_8)

        self.last_benchmark_results: list[dict] = []
        self.is_simulating = False
        self.tooltips: dict[str, ToolTip] = {}

        # --- Top Menu Bar ---
        self.menubar = ModernMenu(self)
        self.file_menu = ModernMenu(self.menubar, tearoff=0)
        self.open_folders_menu = ModernMenu(self.file_menu, tearoff=0)
        self.logs_menu = ModernMenu(self.menubar, tearoff=0)
        self.settings_menu = ModernMenu(self.menubar, tearoff=0)
        self.layout_menu = ModernMenu(self.menubar, tearoff=0)
        self.bg_menu = ModernMenu(self.menubar, tearoff=0)
        self.lang_menu = ModernMenu(self.menubar, tearoff=0)
        self.sim_menu = ModernMenu(self.menubar, tearoff=0)
        self.help_menu = ModernMenu(self.menubar, tearoff=0)
        self.menubar.add_cascade(label="File", menu=self.file_menu)
        self.menubar.add_cascade(label="Logs", menu=self.logs_menu)
        self.menubar.add_cascade(label="Settings", menu=self.settings_menu)
        self.menubar.add_cascade(label="Layout", menu=self.layout_menu)
        self.menubar.add_cascade(label="Background", menu=self.bg_menu)
        self.menubar.add_cascade(label="Language", menu=self.lang_menu)
        self.menubar.add_cascade(label="Help", menu=self.help_menu)

        self._active_menu_key: str | None = None
        self.menu_buttons: dict[str, tk.Label] = {}
        self.menu_targets: dict[str, tk.Menu] = {
            "file": self.file_menu,
            "logs": self.logs_menu,
            "settings": self.settings_menu,
            "layout": self.layout_menu,
            "bg": self.bg_menu,
            "lang": self.lang_menu,
            "help": self.help_menu,
        }
        for key, default_lbl in (
            ("file", "File"),
            ("logs", "Logs"),
            ("settings", "Settings"),
            ("layout", "Layout"),
            ("bg", "Background"),
            ("lang", "Language"),
            ("help", "Help"),
        ):
            lbl = tk.Label(
                self.menubar_frame,
                text=default_lbl,
                bg="#18181B",
                fg="#F8FAFC",
                font=(self.font_family, 9),
                padx=8,
                pady=2,
                cursor="hand2",
            )
            lbl.pack(side="left")
            lbl.bind("<Button-1>", lambda e, k=key: self._on_menu_button_click(k))
            lbl.bind("<Enter>", lambda e, k=key: self._on_menu_button_enter(k))
            lbl.bind("<Leave>", lambda e, k=key: self._on_menu_button_leave(k))
            self.menu_buttons[key] = lbl

        # Quick Direct Layout Toggle Button (Far right of menubar)
        self.btn_menubar_layout = tk.Label(
            self.menubar_frame,
            text="⚏ 2-Col",
            bg="#27272A",
            fg="#38BDF8",
            font=(self.font_family, 8, "bold"),
            padx=8,
            pady=2,
            cursor="hand2",
            relief="flat",
        )
        self.btn_menubar_layout.pack(side="right", padx=6, pady=2)
        self.btn_menubar_layout.bind("<Button-1>", lambda e: self.toggle_layout_mode())
        self.btn_menubar_layout.bind("<Enter>", self._on_layout_toggle_enter)
        self.btn_menubar_layout.bind("<Leave>", self._on_layout_toggle_leave)

        # --- Tab Switcher (Auto Bot & Simulation segmented pill) ---
        self.current_tab = "bot"
        self.pill_main_tabs = CanvasSegmentedPill(
            self.canvas,
            segments=[
                ("bot", localization.tr("tab_bot", self.current_lang)),
                ("sim", localization.tr("tab_simulation", self.current_lang)),
            ],
            initial_key=self.current_tab,
            command=self.switch_tab,
            font=(self.font_family, 10, "bold"),
            theme_mode=self.theme_mode,
        )
        self.tab_btn_bot = SegmentProxy(self.pill_main_tabs, "bot", localization.tr("tab_bot", self.current_lang))
        self.tab_btn_sim = SegmentProxy(
            self.pill_main_tabs,
            "sim",
            localization.tr("tab_simulation", self.current_lang),
        )
        self.tab_btn_settings = ttk.Button(self, command=lambda: self.switch_tab("settings"))
        self.tab_win_bot = self.canvas.create_window(0, 0, window=tk.Frame(self), state="hidden")
        self.tab_win_sim = self.canvas.create_window(0, 0, window=tk.Frame(self), state="hidden")
        self.tab_win_settings = self.canvas.create_window(0, 0, window=self.tab_btn_settings, state="hidden")

        # --- Bot Tab Widgets ---
        self.status_pill_id = self.canvas.create_polygon(
            0, 0, 0, 0, 0, 0, fill="#1E293B", outline="#334155", smooth=True
        )
        self.status_dot_id = self.canvas.create_oval(0, 0, 0, 0, fill="#94A3B8", outline="#94A3B8")
        self.status_id = self.canvas.create_text(
            0,
            0,
            font=(self.font_family, 9, "bold"),
            fill=self.theme_palette.get("badge_idle_fg", "#CBD5E1"),
            anchor="w",
        )

        # Row 1: Coins
        self.coins_label_id = self.canvas.create_text(0, 0, font=font_normal, fill="#111111", anchor="w")
        self.entry_coins = ttk.Entry(
            self,
            width=8,
            justify="center",
            font=(self.font_family, 10, "bold"),
            style="Stats.TEntry",
        )
        self.entry_coins.insert(0, str(self.current_coins))
        self.entry_coins.bind("<FocusOut>", self.on_stats_manual_edit)
        self.entry_coins.bind("<Return>", self.on_stats_manual_edit)
        self.entry_coins_win = self.canvas.create_window(0, 0, window=self.entry_coins, anchor="w")
        self.coins_max_id = self.canvas.create_text(
            0,
            0,
            font=font_normal,
            fill="#111111",
            anchor="w",
            text=f"/ {self.target_limit:,}",
        )

        # Row 2: Fails & Net Profit
        self.fails_label_id = self.canvas.create_text(0, 0, font=font_normal, fill="#111111", anchor="w")
        self.entry_fails = ttk.Entry(
            self,
            width=5,
            justify="center",
            font=(self.font_family, 10, "bold"),
            style="Stats.TEntry",
        )
        self.entry_fails.insert(0, str(self.current_fails))
        self.entry_fails.bind("<FocusOut>", self.on_stats_manual_edit)
        self.entry_fails.bind("<Return>", self.on_stats_manual_edit)
        self.entry_fails_win = self.canvas.create_window(0, 0, window=self.entry_fails, anchor="w")
        self.profit_id = self.canvas.create_text(0, 0, font=font_normal, fill="#111111", anchor="w")

        self.btn_start = tk.Button(
            self,
            command=self.toggle_bot,
            font=(self.font_family, 10, "bold"),
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            padx=10,
            pady=8,
        )
        self.btn_companion = tk.Button(
            self,
            command=self.toggle_companion_bot,
            font=(self.font_family, 10, "bold"),
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            padx=10,
            pady=8,
        )
        self.btn_intercept = tk.Button(
            self,
            command=self.trigger_adaptive_intercept,
            font=(self.font_family, 9, "bold"),
            relief="flat",
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            padx=8,
            pady=8,
        )
        self._update_start_stop_button_state()
        self.btn_stop = self.btn_start
        self.btn_bg = ttk.Button(self, command=self.toggle_bg)
        self.btn_exit = ttk.Button(self, command=self.destroy)

        self.btn_start_win = self.canvas.create_window(0, 0, window=self.btn_start)
        self.btn_companion_win = self.canvas.create_window(0, 0, window=self.btn_companion)
        self.btn_intercept_win = self.canvas.create_window(0, 0, window=self.btn_intercept, state="hidden")
        self.btn_stop_win = self.canvas.create_window(0, 0, window=tk.Frame(self), state="hidden")
        self.btn_bg_win = self.canvas.create_window(0, 0, window=self.btn_bg, state="hidden")
        self.btn_exit_win = self.canvas.create_window(0, 0, window=self.btn_exit, state="hidden")

        def _on_btn_start_enter(e):
            if self.is_running:
                if not getattr(auto_bot, "bot_running", False):
                    self.btn_start.configure(bg="#7F1D1D")
                else:
                    self.btn_start.configure(bg="#B91C1C")
            else:
                self.btn_start.configure(bg="#15803D")

        def _on_btn_start_leave(e):
            if self.is_running:
                if not getattr(auto_bot, "bot_running", False):
                    self.btn_start.configure(bg="#991B1B")
                else:
                    self.btn_start.configure(bg="#DC2626")
            else:
                self.btn_start.configure(bg="#16A34A")

        def _on_btn_companion_enter(e):
            if self.is_running:
                if not getattr(auto_bot, "bot_running", False):
                    return
                is_comp = bool(self.var_scan_mode.get())
                self.btn_companion.configure(bg="#15803D" if is_comp else "#0E7490")
            else:
                self.btn_companion.configure(bg="#0E7490")

        def _on_btn_companion_leave(e):
            if self.is_running:
                if not getattr(auto_bot, "bot_running", False):
                    return
                is_comp = bool(self.var_scan_mode.get())
                self.btn_companion.configure(bg="#16A34A" if is_comp else "#0891B2")
            else:
                self.btn_companion.configure(bg="#0891B2")

        self.btn_start.bind("<Enter>", _on_btn_start_enter)
        self.btn_start.bind("<Leave>", _on_btn_start_leave)
        self.btn_companion.bind("<Enter>", _on_btn_companion_enter)
        self.btn_companion.bind("<Leave>", _on_btn_companion_leave)

        self.combo_strategy = ttk.Combobox(
            self,
            state="readonly",
            values=localization.get_strategy_labels(self.current_lang),
        )
        saved_strat = saved_config.get("strategy_index", 0)
        saved_key = saved_config.get("strategy_key")
        default_play_style = "default"
        if saved_key in ("true_max_profit", "true_max_coins_possible"):
            saved_key = "true_max_coins"
        elif saved_key in ("aggressive_balanced", "aggressivebalanced"):
            saved_key = "balanced"
            if "play_style" not in saved_config:
                default_play_style = "aggressive"
        if saved_key in STRATEGY_KEYS:
            initial_strat = STRATEGY_KEYS.index(saved_key)
        else:
            try:
                initial_strat = max(0, min(len(STRATEGY_KEYS) - 1, int(saved_strat)))
            except (ValueError, TypeError):
                initial_strat = 0
        self.combo_strategy.current(initial_strat)
        self.combo_strategy.bind("<<ComboboxSelected>>", self.on_strategy_change)
        self.strategy_window = self.canvas.create_window(0, 0, window=self.combo_strategy, anchor="nw")
        self.active_mode = STRATEGY_KEYS[initial_strat]

        raw_play_style = str(saved_config.get("play_style", default_play_style)).strip().lower()
        self.play_style = raw_play_style if raw_play_style in ("aggressive", "default", "conservative") else "default"
        self.var_style_aggressive = tk.BooleanVar(value=(self.play_style == "aggressive"))
        self.var_style_default = tk.BooleanVar(value=(self.play_style == "default"))
        self.var_style_conservative = tk.BooleanVar(value=(self.play_style == "conservative"))

        self.btn_config_strat = ttk.Button(self, command=self.open_custom_parametric_dialog, style="Config.TButton")
        self.btn_config_strat_win = self.canvas.create_window(0, 0, window=self.btn_config_strat, anchor="nw")

        font_desc = (self.font_family, 9)
        self.strategy_desc_id = self.canvas.create_text(0, 0, font=font_desc, fill="#222222", anchor="nw")

        # --- Strategy Play Style Section (Always visible above Strategy Modifiers) ---
        self.lbl_sec_play_style = CanvasHeaderLabel(
            self.canvas,
            text=localization.tr("sec_play_style", self.current_lang),
        )
        self.pill_play_style = CanvasSegmentedPill(
            self.canvas,
            segments=[
                (
                    "aggressive",
                    localization.tr("chk_style_aggressive", self.current_lang),
                ),
                ("default", localization.tr("chk_style_default", self.current_lang)),
                (
                    "conservative",
                    localization.tr("chk_style_conservative", self.current_lang),
                ),
            ],
            initial_key=self.play_style,
            command=self.on_play_style_toggle,
            font=(self.font_family, 9),
            theme_mode=self.theme_mode,
        )
        self.chk_style_aggressive = SegmentProxy(
            self.pill_play_style,
            "aggressive",
            localization.tr("chk_style_aggressive", self.current_lang),
        )
        self.chk_style_default = SegmentProxy(
            self.pill_play_style,
            "default",
            localization.tr("chk_style_default", self.current_lang),
        )
        self.chk_style_conservative = SegmentProxy(
            self.pill_play_style,
            "conservative",
            localization.tr("chk_style_conservative", self.current_lang),
        )
        self._style_canvas_widgets = [
            self.lbl_sec_play_style,
            self.pill_play_style,
            self.chk_style_aggressive,
            self.chk_style_default,
            self.chk_style_conservative,
        ]

        # Trace BooleanVars so programmatic updates sync to the segmented pill
        for _sn, _v in (
            ("aggressive", self.var_style_aggressive),
            ("default", self.var_style_default),
            ("conservative", self.var_style_conservative),
        ):

            def _make_tracer(sn, v):
                return lambda *_: (
                    self.pill_play_style.set_selected(sn) if (v.get() and hasattr(self, "pill_play_style")) else None
                )

            _v.trace_add("write", _make_tracer(_sn, _v))

        # Strategy Modifiers Drawer on Auto Bot Tab
        self.btn_toggle_modifiers = ttk.Button(
            self,
            text="",
            command=self.toggle_modifiers_drawer,
            style="ModifierDrawer.TButton",
            takefocus=False,
        )
        self.btn_toggle_modifiers_win = self.canvas.create_window(0, 0, window=self.btn_toggle_modifiers, anchor="nw")

        self.btn_reset_modifiers = ttk.Button(
            self,
            text=localization.tr("btn_reset_modifiers", self.current_lang),
            command=self.reset_strategy_modifiers,
            style="Config.TButton",
            takefocus=False,
        )
        self.btn_reset_modifiers_win = self.canvas.create_window(0, 0, window=self.btn_reset_modifiers, anchor="nw")

        self.opp_frame = ttk.Frame(self)
        self.sec_cards_frame = DummyFrame()
        self.frame_cards_grid = DummyFrame()
        self.frame_cards1 = self.frame_cards_grid
        self.frame_cards2 = self.frame_cards_grid
        self.frame_cards = self.frame_cards_grid

        self.lbl_sec_cards = CanvasHeaderLabel(self.canvas)
        self.lbl_sec_cards.bind("<Button-1>", lambda e: self.toggle_mod_cat("cards"))

        self.chk_opp_a2 = CanvasCheckbutton(self.canvas, variable=self.var_opp_a2, command=self.on_opp_toggle)
        self.chk_opp_3k = CanvasCheckbutton(self.canvas, variable=self.var_opp_3k, command=self.on_opp_toggle)
        self.chk_opp_4q = CanvasCheckbutton(self.canvas, variable=self.var_opp_4q, command=self.on_opp_toggle)
        self.chk_opp_5j = CanvasCheckbutton(self.canvas, variable=self.var_opp_5j, command=self.on_opp_toggle)
        self.chk_opp_610 = CanvasCheckbutton(self.canvas, variable=self.var_opp_610, command=self.on_opp_toggle)
        self.chk_opp_79 = CanvasCheckbutton(self.canvas, variable=self.var_opp_79, command=self.on_opp_toggle)
        self.chk_opp_8 = CanvasCheckbutton(self.canvas, variable=self.var_opp_8, command=self.on_opp_toggle)

        # --- Section 2: Defensive Bailouts ---
        self.sec_bail_frame = DummyFrame()
        self.frame_bail_grid = DummyFrame()
        self.frame_bail = self.frame_bail_grid
        self.frame_mods = self.frame_bail_grid

        self.lbl_sec_bail = CanvasHeaderLabel(self.canvas)
        self.lbl_sec_bail.bind("<Button-1>", lambda e: self.toggle_mod_cat("bail"))

        self.chk_mod_drop_78 = CanvasCheckbutton(
            self.canvas, variable=self.var_mod_drop_78, command=self.on_modifier_toggle
        )
        self.chk_mod_drop_6789 = CanvasCheckbutton(
            self.canvas,
            variable=self.var_mod_drop_6789,
            command=self.on_modifier_toggle,
        )
        self.chk_mod_drop_8 = CanvasCheckbutton(
            self.canvas, variable=self.var_mod_drop_8, command=self.on_modifier_toggle
        )

        # --- Section 3: Progression & Sprint Phase ---
        self.sec_prog_frame = DummyFrame()
        self.frame_prog_grid = DummyFrame()
        self.frame_prog1 = self.frame_prog_grid
        self.frame_prog2 = self.frame_prog_grid

        self.lbl_sec_prog = CanvasHeaderLabel(self.canvas)
        self.lbl_sec_prog.bind("<Button-1>", lambda e: self.toggle_mod_cat("prog"))

        self.chk_mod_fast_build = CanvasCheckbutton(
            self.canvas,
            variable=self.var_mod_fast_build,
            command=self.on_modifier_toggle,
        )
        self.chk_mod_free_roll = CanvasCheckbutton(
            self.canvas,
            variable=self.var_mod_free_roll,
            command=self.on_modifier_toggle,
        )
        self.chk_mod_sprint_floor = CanvasCheckbutton(
            self.canvas,
            variable=self.var_mod_sprint_floor,
            command=self.on_modifier_toggle,
        )
        self.chk_mod_mega_sprint = CanvasCheckbutton(
            self.canvas,
            variable=self.var_mod_mega_sprint,
            command=self.on_modifier_toggle,
        )
        self.chk_mod_force_19900 = CanvasCheckbutton(
            self.canvas,
            variable=self.var_mod_force_19900,
            command=self.on_modifier_toggle,
        )
        self.chk_mod_hunt_14k = CanvasCheckbutton(
            self.canvas, variable=self.var_mod_hunt_14k, command=self.on_modifier_toggle
        )

        self._mod_canvas_widgets = [
            self.lbl_sec_cards,
            self.chk_opp_a2,
            self.chk_opp_3k,
            self.chk_opp_4q,
            self.chk_opp_5j,
            self.chk_opp_610,
            self.chk_opp_79,
            self.chk_opp_8,
            self.lbl_sec_bail,
            self.chk_mod_drop_78,
            self.chk_mod_drop_6789,
            self.chk_mod_drop_8,
            self.lbl_sec_prog,
            self.chk_mod_fast_build,
            self.chk_mod_free_roll,
            self.chk_mod_sprint_floor,
            self.chk_mod_mega_sprint,
            self.chk_mod_force_19900,
            self.chk_mod_hunt_14k,
        ]

        self.opp_frame_win = self.canvas.create_window(0, 0, window=self.opp_frame, anchor="nw")
        self.canvas.itemconfig(self.opp_frame_win, state="hidden")

        # --- Simulation Tab Specific Widgets ---
        font_setting = (self.font_family, 9, "bold")
        self.sim_days_label_id = self.canvas.create_text(0, 0, font=font_setting, fill="#111111", anchor="w")
        self.spin_sim_days = ttk.Spinbox(self, from_=10, to=2000, increment=50, width=8, justify="center")
        self.spin_sim_days.set("100")
        self.spin_sim_days_win = self.canvas.create_window(0, 0, window=self.spin_sim_days, anchor="w")

        self.btn_sim_run = ttk.Button(self, command=self.start_simulation)
        self.btn_sim_run_win = self.canvas.create_window(0, 0, window=self.btn_sim_run)
        self.btn_simulate = self.btn_sim_run
        self.btn_sim_compare = ttk.Button(self, command=self.start_full_benchmark)
        self.btn_sim_compare_win = self.canvas.create_window(0, 0, window=self.btn_sim_compare)
        self.btn_sim_export_csv = ttk.Button(self, command=self.export_benchmark_csv)
        self.btn_sim_export_csv_win = self.canvas.create_window(0, 0, window=self.btn_sim_export_csv, state="hidden")
        self.btn_sim_export_json = ttk.Button(self, command=self.export_benchmark_json)
        self.btn_sim_export_json_win = self.canvas.create_window(0, 0, window=self.btn_sim_export_json, state="hidden")
        self.btn_clear_logs = ttk.Button(self, command=self.clear_logs)
        self.btn_clear_logs_win = self.canvas.create_window(0, 0, window=self.btn_clear_logs, state="hidden")

        # --- Settings Tab Specific Widgets (Global Settings Only) ---
        font_setting = (self.font_family, 9, "bold")
        self.lbl_setting_title_id = self.canvas.create_text(0, 0, font=font_normal, fill="#111111", anchor="w")

        # Section Headers (CanvasHeaderLabel)
        self.lbl_sec_appearance = CanvasHeaderLabel(
            self.canvas,
            text=localization.tr("sec_setting_appearance", self.current_lang),
            cursor="arrow",
        )
        self.lbl_sec_gameplay = CanvasHeaderLabel(
            self.canvas,
            text=localization.tr("sec_setting_gameplay", self.current_lang),
            cursor="arrow",
        )
        self.lbl_sec_diagnostics = CanvasHeaderLabel(
            self.canvas,
            text=localization.tr("sec_setting_diagnostics", self.current_lang),
            cursor="arrow",
        )

        self.lbl_setting_target_id = self.canvas.create_text(0, 0, font=font_setting, fill="#222222", anchor="w")
        self.entry_setting_target = ttk.Entry(self, width=12, justify="center")
        self.entry_setting_target.insert(0, str(self.target_limit))
        self.entry_setting_target_win = self.canvas.create_window(0, 0, window=self.entry_setting_target, anchor="e")

        self.lbl_setting_ticket_id = self.canvas.create_text(0, 0, font=font_setting, fill="#222222", anchor="w")
        self.entry_setting_ticket = ttk.Entry(self, width=12, justify="center")
        self.entry_setting_ticket.insert(0, str(self.ticket_cost))
        self.entry_setting_ticket_win = self.canvas.create_window(0, 0, window=self.entry_setting_ticket, anchor="e")

        self.lbl_setting_opacity_id = self.canvas.create_text(0, 0, font=font_setting, fill="#222222", anchor="w")
        self.frame_setting_opacity = ttk.Frame(self)
        self.scale_setting_opacity = ttk.Scale(
            self.frame_setting_opacity,
            from_=0,
            to=100,
            value=self.field_box_opacity,
            command=self._on_opacity_scale_change,
        )
        self.scale_setting_opacity.bind("<ButtonRelease-1>", self._on_opacity_scale_release)
        self.scale_setting_opacity.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.lbl_setting_opacity_val = ttk.Label(
            self.frame_setting_opacity,
            text=f"{self.field_box_opacity}%",
            width=5,
            font=font_setting,
        )
        self.lbl_setting_opacity_val.pack(side="right")
        self.scale_setting_opacity_win = self.canvas.create_window(0, 0, window=self.frame_setting_opacity, anchor="e")

        # Font & Typography settings
        self.lbl_setting_font_id = self.canvas.create_text(0, 0, font=font_setting, fill="#222222", anchor="w")
        self._font_options = [("auto", localization.tr("font_family_auto", self.current_lang))]
        for fam in get_available_ui_font_families():
            self._font_options.append((fam, fam))
        self._font_keys = [k for k, _ in self._font_options]
        self._font_labels = [lbl for _, lbl in self._font_options]
        self.combo_setting_font = ttk.Combobox(self, values=self._font_labels, state="readonly", width=18)
        cur_font = getattr(self, "custom_font_family", "auto")
        cur_font_idx = self._font_keys.index(cur_font) if cur_font in self._font_keys else 0
        self.combo_setting_font.current(cur_font_idx)
        self.combo_setting_font.bind("<<ComboboxSelected>>", self._on_setting_font_change)
        self.combo_setting_font_win = self.canvas.create_window(0, 0, window=self.combo_setting_font, anchor="e")

        self.lbl_setting_font_scale_id = self.canvas.create_text(0, 0, font=font_setting, fill="#222222", anchor="w")
        self.frame_setting_font_scale = ttk.Frame(self)
        self.scale_setting_font = ttk.Scale(
            self.frame_setting_font_scale,
            from_=80,
            to=130,
            value=self.font_scale,
            command=self._on_font_scale_change,
        )
        self.scale_setting_font.bind("<ButtonRelease-1>", self._on_font_scale_release)
        self.scale_setting_font.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.lbl_setting_font_scale_val = ttk.Label(
            self.frame_setting_font_scale,
            text=f"{self.font_scale}%",
            width=5,
            font=font_setting,
        )
        self.lbl_setting_font_scale_val.pack(side="right")
        self.scale_setting_font_win = self.canvas.create_window(0, 0, window=self.frame_setting_font_scale, anchor="e")

        self.lbl_setting_companion_hotkey_id = self.canvas.create_text(
            0, 0, font=font_setting, fill="#222222", anchor="w"
        )
        self.btn_setting_companion_hotkey = ttk.Button(
            self,
            text=f"[ {self.current_companion_hotkey} ]",
            command=self.start_listen_companion_hotkey,
            style="Hotkey.TButton",
        )
        self.btn_setting_companion_hotkey_win = self.canvas.create_window(
            0, 0, window=self.btn_setting_companion_hotkey, anchor="e", state="hidden"
        )
        ToolTip(
            self.btn_setting_companion_hotkey,
            lambda: localization.tr("hotkey_companion_prompt", self.current_lang),
        )

        self.btn_open_custom_dialog = ttk.Button(self, command=self.open_custom_parametric_dialog)
        self.btn_open_custom_dialog_win = self.canvas.create_window(
            0, 0, window=self.btn_open_custom_dialog, state="hidden"
        )

        self.chk_setting_show_log = CanvasCheckbutton(
            self.canvas,
            variable=self.var_show_log,
            command=self.toggle_log_console,
            font=(self.font_family, 9),
            style_tag="setting_log",
        )
        self.chk_setting_show_log_win = self.canvas.create_window(0, 0, window=tk.Frame(self), state="hidden")

        self.chk_setting_debug_log = CanvasCheckbutton(
            self.canvas,
            variable=self.var_debug_logging,
            command=self.on_debug_logging_toggle,
            font=(self.font_family, 9),
            style_tag="setting_debug",
        )
        self.chk_setting_debug_log_win = self.canvas.create_window(0, 0, window=tk.Frame(self), state="hidden")

        self._settings_canvas_widgets = [
            self.lbl_sec_appearance,
            self.lbl_sec_gameplay,
            self.lbl_sec_diagnostics,
            self.chk_setting_show_log,
            self.chk_setting_debug_log,
        ]

        self.btn_save_settings = ttk.Button(self, command=self.save_user_settings)
        self.btn_save_settings_win = self.canvas.create_window(0, 0, window=self.btn_save_settings)
        self.btn_restore_defaults = ttk.Button(self, command=self.restore_default_settings)
        self.btn_restore_defaults_win = self.canvas.create_window(0, 0, window=self.btn_restore_defaults)
        self.btn_back_to_bot = ttk.Button(self, command=lambda: self.switch_tab("bot"))
        self.btn_back_to_bot_win = self.canvas.create_window(0, 0, window=self.btn_back_to_bot)
        self.settings_feedback_id = self.canvas.create_text(0, 0, font=font_setting, fill="#007700", anchor="center")

        # --- Shared Log Console & Scrollbar ---
        self.log_lines = []
        self.log_max_lines = 13
        self.log_view_start = 0
        self.canvas_log_lines = []
        self.canvas_log_offset = None
        self._current_log_h = 120
        self._current_log_w = 400

        self.log_canvas_text_id = self.canvas.create_text(
            0, 0, font=font_log, fill="#111827", anchor="nw", state="hidden"
        )

        self.log_text = tk.Text(
            self,
            font=font_log,
            wrap="word",
            relief="flat",
            bd=0,
            highlightthickness=0,
            bg="#FFFFFF",
            fg="#111827",
            padx=10,
            pady=8,
            spacing1=3,
            spacing2=2,
            spacing3=3,
            selectbackground="#2563EB",
            selectforeground="#FFFFFF",
            state="disabled",
            cursor="xterm",
        )
        self.log_text_win = self.canvas.create_window(0, 0, window=self.log_text, anchor="nw")
        self.log_text_id = self.log_text_win

        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self._on_log_scroll)
        self.log_text.configure(yscrollcommand=self.scrollbar.set)
        self.scrollbar_win = self.canvas.create_window(0, 0, window=self.scrollbar, anchor="nw")

        def _select_all_log(e=None):
            self.log_text.tag_add("sel", "1.0", "end")
            return "break"

        def _copy_log_selection(e=None):
            try:
                selected = self.log_text.get("sel.first", "sel.last")
            except tk.TclError:
                selected = self.log_text.get("1.0", "end-1c")
            if not selected and hasattr(self, "canvas_log_lines") and self.canvas_log_lines:
                selected = "\n".join(self.canvas_log_lines)
            if selected:
                self.clipboard_clear()
                self.clipboard_append(selected)
            return "break"

        def _show_log_context_menu(e):
            menu = ModernMenu(self, tearoff=0)
            copy_label = localization.tr("menu_copy", self.current_lang) if hasattr(localization, "tr") else "Copy"
            sel_all_label = (
                localization.tr("menu_select_all", self.current_lang) if hasattr(localization, "tr") else "Select All"
            )
            save_label = (
                localization.tr("menu_save_logs", self.current_lang)
                if hasattr(localization, "tr")
                else "Save Log to File..."
            )
            clear_label = (
                localization.tr("menu_clear_logs", self.current_lang) if hasattr(localization, "tr") else "Clear Logs"
            )
            menu.add_command(label=f"{copy_label} (Ctrl+C)", command=_copy_log_selection)
            menu.add_command(label=f"{sel_all_label} (Ctrl+A)", command=_select_all_log)
            menu.add_separator()
            menu.add_command(label=save_label, command=self.save_logs_to_file)
            menu.add_command(label=clear_label, command=self.clear_logs)
            menu.tk_popup(e.x_root, e.y_root)

        self.log_text.bind("<Control-a>", _select_all_log)
        self.log_text.bind("<Control-A>", _select_all_log)
        self.log_text.bind("<Control-c>", _copy_log_selection)
        self.log_text.bind("<Control-C>", _copy_log_selection)
        self.log_text.bind("<Button-3>", _show_log_context_menu)
        self.canvas.tag_bind(self.log_canvas_text_id, "<Button-3>", _show_log_context_menu)
        self.canvas.tag_bind(
            self.log_canvas_text_id,
            "<Double-Button-1>",
            lambda e: _copy_log_selection(),
        )
        self.canvas.bind("<MouseWheel>", self.on_mouse_wheel)
        self.bind("<Control-l>", lambda e: self.toggle_log_console())
        self.bind("<Control-L>", lambda e: self.toggle_log_console())

        # Tab widget membership lists for clean visibility switching
        self._bot_items = [
            self.hotkey_label_id,
            self.hotkey_window,
            self.companion_hotkey_label_id,
            self.companion_hotkey_window,
            self.stats_card_id,
            self.status_pill_id,
            self.status_dot_id,
            self.status_id,
            self.coins_label_id,
            self.entry_coins_win,
            self.coins_max_id,
            self.fails_label_id,
            self.entry_fails_win,
            self.profit_id,
            self.btn_start_win,
            self.btn_companion_win,
            self.btn_intercept_win,
            self.btn_stop_win,
            self.btn_config_strat_win,
            self.btn_toggle_modifiers_win,
            self.btn_reset_modifiers_win,
            self.opp_frame_win,
        ]

        self._sim_items = [
            self.btn_toggle_modifiers_win,
            self.btn_reset_modifiers_win,
            self.opp_frame_win,
            self.sim_days_label_id,
            self.spin_sim_days_win,
            self.btn_sim_run_win,
            self.btn_sim_compare_win,
        ]

        self._settings_items = [
            self.settings_card_id,
            self.lbl_setting_title_id,
            self.lang_label_id,
            self.combo_window,
            self.lbl_setting_bg_id,
            self.combo_bg_win,
            self.lbl_setting_layout_id,
            self.combo_setting_layout_win,
            self.lbl_setting_font_id,
            self.combo_setting_font_win,
            self.lbl_setting_font_scale_id,
            self.scale_setting_font_win,
            self.lbl_setting_target_id,
            self.entry_setting_target_win,
            self.lbl_setting_ticket_id,
            self.entry_setting_ticket_win,
            self.lbl_setting_opacity_id,
            self.scale_setting_opacity_win,
            self.chk_setting_show_log_win,
            self.chk_setting_debug_log_win,
            self.lbl_setting_companion_hotkey_id,
            self.btn_setting_companion_hotkey_win,
            self.btn_save_settings_win,
            self.btn_restore_defaults_win,
            self.btn_back_to_bot_win,
            self.settings_feedback_id,
        ]

        self.ui_queue = queue.Queue()
        self._is_destroyed = False
        self.last_game_date = auto_bot.get_game_date()
        self._process_ui_queue()

        self.sys_redirector = RedirectText(self)
        self.original_stdout = sys.stdout
        sys.stdout = self.sys_redirector

        with contextlib.suppress(Exception):
            log_file = auto_bot.APP_DIR / "log.txt"
            if log_file.exists() and log_file.stat().st_size > 0:
                existing_text = log_file.read_text(encoding="utf-8", errors="replace")
                if not is_trivial_log_content(existing_text):
                    self._load_existing_daily_log(existing_text)

        self.canvas.bind("<Configure>", self.on_resize)
        self.resize_after_id = None

        # Register widget hover tooltips
        self.tooltips["style_aggressive"] = ToolTip(self.chk_style_aggressive)
        self.tooltips["style_default"] = ToolTip(self.chk_style_default)
        self.tooltips["style_conservative"] = ToolTip(self.chk_style_conservative)
        self.tooltips["opp_a2"] = ToolTip(self.chk_opp_a2)
        self.tooltips["opp_3k"] = ToolTip(self.chk_opp_3k)
        self.tooltips["opp_4q"] = ToolTip(self.chk_opp_4q)
        self.tooltips["opp_5j"] = ToolTip(self.chk_opp_5j)
        self.tooltips["opp_610"] = ToolTip(self.chk_opp_610)
        self.tooltips["opp_79"] = ToolTip(self.chk_opp_79)
        self.tooltips["opp_8"] = ToolTip(self.chk_opp_8)
        self.tooltips["mod_drop_78"] = ToolTip(self.chk_mod_drop_78)
        self.tooltips["mod_drop_6789"] = ToolTip(self.chk_mod_drop_6789)
        self.tooltips["mod_drop_8"] = ToolTip(self.chk_mod_drop_8)
        self.tooltips["mod_fast_build"] = ToolTip(self.chk_mod_fast_build)
        self.tooltips["mod_free_roll"] = ToolTip(self.chk_mod_free_roll)
        self.tooltips["mod_sprint_floor"] = ToolTip(self.chk_mod_sprint_floor)
        self.tooltips["mod_mega_sprint"] = ToolTip(self.chk_mod_mega_sprint)
        self.tooltips["mod_force_19900"] = ToolTip(self.chk_mod_force_19900)
        self.tooltips["mod_hunt_14k"] = ToolTip(self.chk_mod_hunt_14k)
        self.tooltips["btn_start"] = ToolTip(self.btn_start)
        self.tooltips["btn_companion"] = ToolTip(self.btn_companion)
        self.tooltips["btn_intercept"] = ToolTip(self.btn_intercept)
        self.tooltips["btn_toggle_modifiers"] = ToolTip(self.btn_toggle_modifiers)
        self.tooltips["btn_reset_modifiers"] = ToolTip(self.btn_reset_modifiers)
        self.tooltips["btn_config_strat"] = ToolTip(self.btn_config_strat)
        self.tooltips["field_box_opacity"] = ToolTip(self.scale_setting_opacity)
        self.tooltips["show_log"] = ToolTip(self.chk_setting_show_log)
        self.tooltips["debug_log"] = ToolTip(self.chk_setting_debug_log)
        if hasattr(self, "btn_menubar_layout"):
            self.tooltips["btn_menubar_layout"] = ToolTip(self.btn_menubar_layout)

        self.apply_theme()
        self.refresh_texts()
        self.draw_ui(480, 850)
        threading.Thread(target=self._warm_up_engine, daemon=True).start()

    def _warm_up_engine(self):
        with contextlib.suppress(Exception):
            import poker_core

            poker_core.warm_up()
            auto_bot.preload_templates()

    def _process_ui_queue(self):
        if getattr(self, "_is_destroyed", False):
            return

        current_game_date = auto_bot.get_game_date()
        if getattr(self, "last_game_date", None) != current_game_date:
            self.last_game_date = current_game_date
            if not self.is_running:
                self.current_coins, self.current_fails, self.current_profit = load_saved_stats()
                self.update_stats_display()

        for _ in range(100):
            try:
                item = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                msg_type, payload = item
                if msg_type == "log":
                    self.sys_redirector._write(payload)
                elif msg_type == "clear_log":
                    self.clear_log_text()
                elif msg_type == "stats":
                    c, f, p = payload
                    self.update_stats_display(c, f, p)
                elif msg_type == "callback":
                    payload()
            except Exception:  # noqa: BLE001
                auto_bot.log_debug(f"[UI Queue Callback Exception]\n{traceback.format_exc()}")
            finally:
                self.ui_queue.task_done()
        if not getattr(self, "_is_destroyed", False):
            self._queue_timer_id = self.after(30, self._process_ui_queue)

    def _on_hotkey_pressed(self):
        auto_bot.bot_running = False
        if hasattr(self, "ui_queue"):
            self.ui_queue.put(("callback", self.stop_bot))
        else:
            self.after(0, self.stop_bot)

    def start_listen_hotkey(self):
        if self.is_running:
            return
        if getattr(self, "is_listening_companion", False):
            self._cancel_listen_companion_hotkey()
        if self.is_listening:
            self._cancel_listen_hotkey()
            return

        self.is_listening = True
        self.btn_hotkey.configure(text=localization.tr("hotkey_listening", self.current_lang))
        print(localization.tr("hotkey_prompt", self.current_lang))

        threading.Thread(target=self._listen_worker, daemon=True).start()

    def _listen_worker(self):
        time.sleep(0.1)
        q = queue.Queue()
        hooked = keyboard.hook(q.put)
        key = None
        start_time = time.time()
        timeout = 10.0
        try:
            while self.is_listening and (time.time() - start_time < timeout):
                try:
                    event = q.get(timeout=0.2)
                    if event.event_type == keyboard.KEY_DOWN:
                        key = event.name.upper()
                        break
                except queue.Empty:
                    continue
        finally:
            with contextlib.suppress(Exception):
                keyboard.unhook(hooked)

        if key:
            self.ui_queue.put(("callback", lambda: self._apply_new_hotkey(key)))
        else:
            self.ui_queue.put(("callback", self._cancel_listen_hotkey))

    def _cancel_listen_hotkey(self):
        self.is_listening = False
        with contextlib.suppress(Exception):
            self.btn_hotkey.configure(text=f"[ {self.current_hotkey} ]")

    def _apply_new_hotkey(self, new_key):
        self.is_listening = False
        with contextlib.suppress(Exception):
            keyboard.remove_hotkey(self.current_hotkey)

        self.current_hotkey = new_key
        try:
            keyboard.add_hotkey(self.current_hotkey, self._on_hotkey_pressed)
            self.btn_hotkey.configure(text=f"[ {self.current_hotkey} ]")
            print(localization.tr("hotkey_success", self.current_lang, key=self.current_hotkey))
        except Exception:  # noqa: BLE001
            print(localization.tr("hotkey_fallback", self.current_lang, key=new_key))
            self.current_hotkey = "F11"
            with contextlib.suppress(Exception):
                keyboard.add_hotkey(self.current_hotkey, self._on_hotkey_pressed)
            self.btn_hotkey.configure(text=f"[ {self.current_hotkey} ]")
        self.save_settings()

    def _on_companion_hotkey_pressed(self):
        if self.is_running:

            def _toggle_mode_on_main():
                new_mode = auto_bot.toggle_scan_mode()
                self._on_scan_mode_changed(new_mode)

            self.ui_queue.put(("callback", _toggle_mode_on_main))
        else:
            self.ui_queue.put(("callback", self.toggle_companion_bot))

    def _on_scan_mode_changed(self, active_scan: bool):
        if hasattr(self, "var_scan_mode"):
            self.var_scan_mode.set(active_scan)
        if self.is_running:
            self._update_status_chip("scanning" if active_scan else "running")
        self._update_start_stop_button_state()

    def start_listen_companion_hotkey(self):
        if self.is_running:
            return
        if getattr(self, "is_listening", False):
            self._cancel_listen_hotkey()
        if getattr(self, "is_listening_companion", False):
            self._cancel_listen_companion_hotkey()
            return

        self.is_listening_companion = True
        listening_txt = localization.tr("hotkey_listening", self.current_lang)
        if hasattr(self, "btn_companion_hotkey"):
            self.btn_companion_hotkey.configure(text=listening_txt)
        if hasattr(self, "btn_setting_companion_hotkey"):
            self.btn_setting_companion_hotkey.configure(text=listening_txt)
        print(localization.tr("hotkey_companion_prompt", self.current_lang))

        threading.Thread(target=self._listen_companion_worker, daemon=True).start()

    def _listen_companion_worker(self):
        time.sleep(0.1)
        q = queue.Queue()
        hooked = keyboard.hook(q.put)
        key = None
        start_time = time.time()
        timeout = 10.0
        try:
            while getattr(self, "is_listening_companion", False) and (time.time() - start_time < timeout):
                try:
                    event = q.get(timeout=0.2)
                    if event.event_type == keyboard.KEY_DOWN:
                        key = event.name.upper()
                        break
                except queue.Empty:
                    continue
        finally:
            with contextlib.suppress(Exception):
                keyboard.unhook(hooked)

        if key:
            self.ui_queue.put(("callback", lambda: self._apply_new_companion_hotkey(key)))
        else:
            self.ui_queue.put(("callback", self._cancel_listen_companion_hotkey))

    def _cancel_listen_companion_hotkey(self):
        self.is_listening_companion = False
        with contextlib.suppress(Exception):
            if hasattr(self, "btn_companion_hotkey"):
                self.btn_companion_hotkey.configure(text=f"[ {self.current_companion_hotkey} ]")
            if hasattr(self, "btn_setting_companion_hotkey"):
                self.btn_setting_companion_hotkey.configure(text=f"[ {self.current_companion_hotkey} ]")

    def _apply_new_companion_hotkey(self, new_key):
        self.is_listening_companion = False
        with contextlib.suppress(Exception):
            keyboard.remove_hotkey(self.current_companion_hotkey)

        self.current_companion_hotkey = new_key
        try:
            keyboard.add_hotkey(self.current_companion_hotkey, self._on_companion_hotkey_pressed)
            if hasattr(self, "btn_companion_hotkey"):
                self.btn_companion_hotkey.configure(text=f"[ {self.current_companion_hotkey} ]")
            if hasattr(self, "btn_setting_companion_hotkey"):
                self.btn_setting_companion_hotkey.configure(text=f"[ {self.current_companion_hotkey} ]")
            print(
                localization.tr(
                    "hotkey_companion_success",
                    self.current_lang,
                    key=self.current_companion_hotkey,
                )
            )
        except Exception:  # noqa: BLE001
            print(localization.tr("hotkey_companion_fallback", self.current_lang, key=new_key))
            self.current_companion_hotkey = "F9"
            with contextlib.suppress(Exception):
                keyboard.add_hotkey(self.current_companion_hotkey, self._on_companion_hotkey_pressed)
            if hasattr(self, "btn_companion_hotkey"):
                self.btn_companion_hotkey.configure(text=f"[ {self.current_companion_hotkey} ]")
            if hasattr(self, "btn_setting_companion_hotkey"):
                self.btn_setting_companion_hotkey.configure(text=f"[ {self.current_companion_hotkey} ]")
        self.save_settings()

    def _is_canvas_log_active(self) -> bool:
        return bool(
            self.show_bg
            and self.original_bg
            and 0 <= self.bg_index < len(self.bg_candidates)
            and self.field_box_opacity < 100
        )

    def _update_canvas_log_display(self, log_h: int | None = None):
        if not hasattr(self, "log_canvas_text_id"):
            return
        if not hasattr(self, "canvas_log_lines") or not self.canvas_log_lines:
            self.canvas.itemconfig(self.log_canvas_text_id, text="")
            if hasattr(self, "scrollbar"):
                self.scrollbar.set(0.0, 1.0)
            return

        effective_h = log_h if log_h is not None else getattr(self, "_current_log_h", 120)
        line_h = 24
        visible_count = max(3, int((effective_h - 16) / line_h))
        total = len(self.canvas_log_lines)

        if total <= visible_count:
            visible_lines = self.canvas_log_lines
            if hasattr(self, "scrollbar"):
                self.scrollbar.set(0.0, 1.0)
        else:
            max_offset = total - visible_count
            offset = getattr(self, "canvas_log_offset", None)
            if offset is None:
                offset = max_offset
            else:
                offset = max(0, min(max_offset, offset))
            visible_lines = self.canvas_log_lines[offset : offset + visible_count]
            if hasattr(self, "scrollbar"):
                first = offset / float(total)
                last = (offset + visible_count) / float(total)
                self.scrollbar.set(first, last)

        self.canvas.itemconfig(self.log_canvas_text_id, text="\n".join(visible_lines))

    def _on_log_scroll(self, action, *args):
        if self._is_canvas_log_active():
            total = len(getattr(self, "canvas_log_lines", []))
            log_h = getattr(self, "_current_log_h", 120)
            visible_count = max(3, int((log_h - 16) / 24))
            max_offset = max(0, total - visible_count)
            curr = getattr(self, "canvas_log_offset", None)
            if curr is None:
                curr = max_offset
            if action == "moveto" and args:
                with contextlib.suppress(Exception):
                    fraction = float(args[0])
                    self.canvas_log_offset = int(fraction * max_offset)
            elif action == "scroll" and len(args) >= 2:
                with contextlib.suppress(Exception):
                    count = int(args[0])
                    unit = args[1]
                    step = visible_count if unit == "pages" else 2
                    self.canvas_log_offset = max(0, min(max_offset, curr + count * step))
            self._update_canvas_log_display()
        elif hasattr(self, "log_text"):
            self.log_text.yview(action, *args)

    def _load_existing_daily_log(self, text: str):
        if hasattr(self, "log_text"):
            self.log_text.configure(state="normal")
            self.log_text.insert("end", text)
            total_lines = int(self.log_text.index("end-1c").split(".")[0])
            if total_lines > 500:
                self.log_text.delete("1.0", f"{total_lines - 400}.0")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        if not hasattr(self, "canvas_log_lines"):
            self.canvas_log_lines = []
        for line in text.splitlines():
            if line.strip() or not self.canvas_log_lines or self.canvas_log_lines[-1] != "":
                self.canvas_log_lines.append(line)
        if len(self.canvas_log_lines) > 500:
            self.canvas_log_lines = self.canvas_log_lines[-400:]
        self.canvas_log_offset = None
        self._update_canvas_log_display()

    def append_log_text(self, text):
        if hasattr(self, "log_text"):
            self.log_text.configure(state="normal")
            self.log_text.insert("end", text)
            total_lines = int(self.log_text.index("end-1c").split(".")[0])
            if total_lines > 500:
                self.log_text.delete("1.0", f"{total_lines - 400}.0")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        if not hasattr(self, "canvas_log_lines"):
            self.canvas_log_lines = []
        for line in text.splitlines():
            if line.strip() or not self.canvas_log_lines or self.canvas_log_lines[-1] != "":
                self.canvas_log_lines.append(line)
        if len(self.canvas_log_lines) > 500:
            self.canvas_log_lines = self.canvas_log_lines[-400:]
        self.canvas_log_offset = None
        self._update_canvas_log_display()

        with contextlib.suppress(Exception):
            log_file = auto_bot.APP_DIR / "log.txt"
            if (
                getattr(self, "log_max_size_mb", 20) > 0
                and log_file.exists()
                and log_file.stat().st_size > self.log_max_size_mb * 1024 * 1024
            ):
                rotate_previous_log(
                    max_days=self.log_retention_days,
                    max_size_mb=self.log_max_size_mb,
                    lang=self.current_lang,
                    force=True,
                )
            with open(log_file, "a", encoding="utf-8", errors="replace") as f:
                f.write(text)

    def clear_log_text(self, clear_file: bool = False):
        if hasattr(self, "log_text"):
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")
        if hasattr(self, "canvas_log_lines"):
            self.canvas_log_lines.clear()
        self.canvas_log_offset = 0
        self._update_canvas_log_display()
        if clear_file:
            with contextlib.suppress(Exception):
                log_file = auto_bot.APP_DIR / "log.txt"
                if log_file.exists():
                    log_file.write_text("", encoding="utf-8")

    def save_logs_to_file(self):
        if not hasattr(self, "log_text"):
            return
        text = self.log_text.get("1.0", "end-1c")
        if not text.strip() and hasattr(self, "canvas_log_lines") and self.canvas_log_lines:
            text = "\n".join(self.canvas_log_lines)
        if not text.strip():
            print(localization.tr("log_empty_save", self.current_lang))
            return

        file_path = filedialog.asksaveasfilename(
            parent=self,
            title=localization.tr("menu_save_logs", self.current_lang),
            initialdir=str(auto_bot.APP_DIR),
            initialfile="log.txt",
            filetypes=[("Text Files (*.txt)", "*.txt"), ("All Files (*.*)", "*.*")],
            defaultextension=".txt",
        )
        if file_path:
            try:
                Path(file_path).write_text(text, encoding="utf-8")
                print(localization.tr("log_saved_success", self.current_lang, path=file_path))
            except Exception as e:  # noqa: BLE001
                print(f"[Error] Failed to save log: {e}")

    def on_mouse_wheel(self, event):
        if self._is_canvas_log_active():
            direction = -1 if event.delta > 0 else 1
            total = len(getattr(self, "canvas_log_lines", []))
            log_h = getattr(self, "_current_log_h", 120)
            visible_count = max(3, int((log_h - 16) / 24))
            max_offset = max(0, total - visible_count)
            curr = getattr(self, "canvas_log_offset", None)
            if curr is None:
                curr = max_offset
            self.canvas_log_offset = max(0, min(max_offset, curr + direction * 2))
            self._update_canvas_log_display()
        elif hasattr(self, "log_text"):
            direction = -1 if event.delta > 0 else 1
            self.log_text.yview_scroll(direction * 3, "units")

    def on_resize(self, event):
        if event.widget != self.canvas:
            return
        w, h = event.width, event.height
        if w <= 50 or h <= 50:
            return
        if w == self.last_w and h == self.last_h:
            return
        self.last_w, self.last_h = w, h
        resize_job = getattr(self, "resize_after_id", None)
        if resize_job:
            with contextlib.suppress(Exception):
                self.after_cancel(resize_job)
        self.resize_after_id = self.after(50, lambda: self._debounced_resize(w, h))

    def _debounced_resize(self, w, h):
        self.resize_after_id = None
        self.draw_ui(w, h)

    def _hide_style_widgets(self):
        for w in getattr(self, "_style_canvas_widgets", []):
            with contextlib.suppress(Exception):
                w.hide()

    def _hide_settings_canvas_widgets(self):
        for w in getattr(self, "_settings_canvas_widgets", []):
            with contextlib.suppress(Exception):
                w.hide()

    def _draw_play_style_section(self, pad_x, content_w, style_top, w, img, card_fill, card_border):
        style_y1 = style_top
        curr_y = style_y1 + 10
        inner_pad_x = pad_x + 8
        inner_w = content_w - 16
        pill_h = 28

        self.lbl_sec_play_style.place(inner_pad_x, curr_y)
        curr_y += 18
        self.pill_play_style.place(inner_pad_x, curr_y, width=inner_w, height=pill_h)
        curr_y += pill_h + 8

        style_x1 = pad_x - 4
        style_x2 = pad_x + content_w + 4
        style_y2 = curr_y + 2
        img = draw_glass_card(
            img,
            (style_x1, style_y1, style_x2, style_y2),
            fill=card_fill,
            outline=card_border,
            radius=8,
        )
        return (style_y2 + 6), img

    def _hide_mod_widgets(self):
        for w in getattr(self, "_mod_canvas_widgets", []):
            with contextlib.suppress(Exception):
                w.hide()

    def _draw_modifiers_drawer(self, pad_x, content_w, mod_btn_y, mod_btn_h, w, img, card_fill, card_border):
        if self.modifiers_expanded:
            opp_y1 = mod_btn_y + mod_btn_h + 6
            curr_y = opp_y1 + 14
            inner_pad_x = pad_x + 8
            inner_w = content_w - 16
            col3_w = inner_w / 3.0
            col2_w = inner_w / 2.0
            row_h = 22

            # Section 1: Cards
            self.lbl_sec_cards.place(inner_pad_x, curr_y)
            curr_y += 18
            if self.cat_cards_expanded:
                self.chk_opp_a2.place(inner_pad_x, curr_y, width=col3_w, height=row_h)
                self.chk_opp_3k.place(inner_pad_x + col3_w, curr_y, width=col3_w, height=row_h)
                self.chk_opp_4q.place(inner_pad_x + 2 * col3_w, curr_y, width=col3_w, height=row_h)
                curr_y += row_h + 2
                self.chk_opp_5j.place(inner_pad_x, curr_y, width=col3_w, height=row_h)
                self.chk_opp_610.place(inner_pad_x + col3_w, curr_y, width=col3_w, height=row_h)
                self.chk_opp_79.place(inner_pad_x + 2 * col3_w, curr_y, width=col3_w, height=row_h)
                curr_y += row_h + 2
                self.chk_opp_8.place(inner_pad_x, curr_y, width=col3_w, height=row_h)
                curr_y += row_h + 14
            else:
                curr_y += 14
                for c in (
                    self.chk_opp_a2,
                    self.chk_opp_3k,
                    self.chk_opp_4q,
                    self.chk_opp_5j,
                    self.chk_opp_610,
                    self.chk_opp_79,
                    self.chk_opp_8,
                ):
                    c.hide()

            # Section 2: Bailouts
            self.lbl_sec_bail.place(inner_pad_x, curr_y)
            curr_y += 18
            if self.cat_bail_expanded:
                self.chk_mod_drop_78.place(inner_pad_x, curr_y, width=col2_w, height=row_h)
                self.chk_mod_drop_6789.place(inner_pad_x + col2_w, curr_y, width=col2_w, height=row_h)
                curr_y += row_h + 2
                self.chk_mod_drop_8.place(inner_pad_x, curr_y, width=col2_w, height=row_h)
                curr_y += row_h + 14
            else:
                curr_y += 14
                for c in (
                    self.chk_mod_drop_78,
                    self.chk_mod_drop_6789,
                    self.chk_mod_drop_8,
                ):
                    c.hide()

            # Section 3: Progression & Sprint
            self.lbl_sec_prog.place(inner_pad_x, curr_y)
            curr_y += 18
            if self.cat_prog_expanded:
                self.chk_mod_fast_build.place(inner_pad_x, curr_y, width=col2_w, height=row_h)
                self.chk_mod_free_roll.place(inner_pad_x + col2_w, curr_y, width=col2_w, height=row_h)
                curr_y += row_h + 2
                self.chk_mod_sprint_floor.place(inner_pad_x, curr_y, width=col2_w, height=row_h)
                self.chk_mod_mega_sprint.place(inner_pad_x + col2_w, curr_y, width=col2_w, height=row_h)
                curr_y += row_h + 2
                self.chk_mod_force_19900.place(inner_pad_x, curr_y, width=col2_w, height=row_h)
                self.chk_mod_hunt_14k.place(inner_pad_x + col2_w, curr_y, width=col2_w, height=row_h)
                curr_y += row_h + 10
            else:
                curr_y += 10
                for c in (
                    self.chk_mod_fast_build,
                    self.chk_mod_free_roll,
                    self.chk_mod_sprint_floor,
                    self.chk_mod_mega_sprint,
                    self.chk_mod_force_19900,
                    self.chk_mod_hunt_14k,
                ):
                    c.hide()

            opp_x1 = pad_x - 4
            opp_x2 = pad_x + content_w + 4
            opp_y2 = curr_y + 4
            img = draw_glass_card(
                img,
                (opp_x1, opp_y1, opp_x2, opp_y2),
                fill=card_fill,
                outline=card_border,
                radius=8,
            )
            self.canvas.itemconfig(self.opp_frame_win, state="hidden")
            return (opp_y2 + 8), img
        else:
            self._hide_mod_widgets()
            self.canvas.itemconfig(self.opp_frame_win, state="hidden")
            return (mod_btn_y + mod_btn_h + 8), img

    def _draw_log_box(self, pad_x, content_w, log_y, h, w, img, card_fill, card_border):
        log_bottom = h - max(16, int(h * 0.025))
        log_h = max(60, log_bottom - log_y)
        scrollbar_w = 16
        log_w = content_w - scrollbar_w - 4
        self._current_log_h = log_h
        self._current_log_w = log_w

        if self.show_log:
            log_card_x1 = pad_x - 4
            log_card_y1 = log_y - 4
            log_card_x2 = pad_x + log_w + scrollbar_w + 8
            log_card_y2 = log_y + log_h + 4
            img = draw_glass_card(
                img,
                (log_card_x1, log_card_y1, log_card_x2, log_card_y2),
                fill=card_fill,
                outline=card_border,
                radius=8,
            )

            self.canvas.coords(self.scrollbar_win, pad_x + log_w + 4, log_y)
            self.canvas.itemconfig(self.scrollbar_win, width=scrollbar_w, height=log_h, state="normal")

            if self._is_canvas_log_active():
                self.canvas.itemconfig(self.log_text_win, state="hidden")
                self.canvas.coords(self.log_canvas_text_id, pad_x + 6, log_y + 4)
                self.canvas.itemconfig(self.log_canvas_text_id, width=log_w - 8, state="normal")
                self._update_canvas_log_display(log_h)
            else:
                self.canvas.itemconfig(self.log_canvas_text_id, state="hidden")
                self.canvas.coords(self.log_text_win, pad_x, log_y)
                self.canvas.itemconfig(self.log_text_win, width=log_w, height=log_h, state="normal")
                self.log_text.configure(bg=self.theme_palette["log_bg"], fg=self.theme_palette["log_fg"])
        else:
            self.canvas.itemconfig(self.log_text_win, state="hidden")
            self.canvas.itemconfig(self.log_canvas_text_id, state="hidden")
            self.canvas.itemconfig(self.scrollbar_win, state="hidden")
        return img

    def is_two_col_active(self, w: int | None = None) -> bool:
        mode = getattr(self, "layout_mode", "adaptive")
        if mode == "two_col":
            return True
        if mode == "single":
            return False
        eff_w = w if (w is not None and w > 50) else (self.last_w if getattr(self, "last_w", 0) > 50 else 480)
        return eff_w >= 780

    def get_adaptive_two_col_height(self) -> int:
        """Calculate the ideal window height in 2-column mode so Column 1 has no trailing dead space."""
        desc_h = 60
        if hasattr(self, "canvas") and hasattr(self, "strategy_desc_id"):
            with contextlib.suppress(Exception):
                bbox = self.canvas.bbox(self.strategy_desc_id)
                if bbox and len(bbox) == 4:
                    desc_h = max(40, bbox[3] - bbox[1])
        base_h = 400 + desc_h

        if not getattr(self, "modifiers_expanded", True):
            return min(max(500, base_h + 30), 950)

        drawer_h = 24
        if getattr(self, "cat_cards_expanded", True):
            drawer_h += 104
        else:
            drawer_h += 32

        if getattr(self, "cat_bail_expanded", True):
            drawer_h += 80
        else:
            drawer_h += 32

        if getattr(self, "cat_prog_expanded", True):
            drawer_h += 104
        else:
            drawer_h += 28

        total_h = base_h + drawer_h + 24
        try:
            screen_h = self.winfo_screenheight()
        except Exception:  # noqa: BLE001
            screen_h = 1080
        return min(max(500, total_h), max(500, screen_h - 80))

    def set_layout_mode(self, mode: str, resize_window: bool = True):
        if mode not in ("adaptive", "single", "two_col"):
            mode = "adaptive"
        self.layout_mode = mode
        if hasattr(self, "layout_var"):
            self.layout_var.set(mode)
        if hasattr(self, "combo_setting_layout") and hasattr(self, "_layout_keys"):
            idx = self._layout_keys.index(mode) if mode in self._layout_keys else 0
            self.combo_setting_layout.current(idx)

        w = (
            self.last_w
            if (getattr(self, "last_w", 0) > 50)
            else (self.winfo_width() if self.winfo_width() > 50 else 480)
        )
        h = (
            self.last_h
            if (getattr(self, "last_h", 0) > 50)
            else (self.winfo_height() if self.winfo_height() > 50 else 850)
        )
        if resize_window:
            try:
                screen_h = self.winfo_screenheight()
            except Exception:  # noqa: BLE001
                screen_h = 1080
            if mode == "two_col":
                with contextlib.suppress(Exception):
                    self.minsize(760, 500)
                target_h = self.get_adaptive_two_col_height()
                w = max(w, 920)
                h = target_h
                self.last_w, self.last_h = w, h
                with contextlib.suppress(Exception):
                    self.geometry(f"{w}x{h}")
            elif mode == "single":
                with contextlib.suppress(Exception):
                    self.minsize(420, 620)
                target_h = min(980, max(700, screen_h - 80)) if self.show_log else 850
                if w >= 760 or h < target_h:
                    w = 480
                    h = target_h
                    self.last_w, self.last_h = w, h
                    with contextlib.suppress(Exception):
                        self.geometry(f"{w}x{h}")
            else:
                with contextlib.suppress(Exception):
                    self.minsize(420, 620)
        self.draw_ui(w, h)
        self._update_layout_toggle_btn()
        self.save_settings()

    def toggle_layout_mode(self):
        """Directly toggle between single-column and two-column layout modes."""
        if self.is_two_col_active():
            self.set_layout_mode("single")
        else:
            self.set_layout_mode("two_col")

    def _update_layout_toggle_btn(self, is_two: bool | None = None):
        if not hasattr(self, "btn_menubar_layout"):
            return
        if is_two is None:
            is_two = self.is_two_col_active()
        if is_two:
            txt = localization.tr("btn_switch_to_1col", self.current_lang)
            tip = localization.tr("tip_switch_to_1col", self.current_lang)
        else:
            txt = localization.tr("btn_switch_to_2col", self.current_lang)
            tip = localization.tr("tip_switch_to_2col", self.current_lang)
        self.btn_menubar_layout.configure(text=txt)
        if "btn_menubar_layout" in getattr(self, "tooltips", {}):
            self.tooltips["btn_menubar_layout"].update_text(tip)

    def _on_layout_toggle_enter(self, event=None):
        if hasattr(self, "btn_menubar_layout"):
            is_dark = self.theme_palette.get("is_dark", True)
            self.btn_menubar_layout.configure(bg="#3F3F46" if is_dark else "#CBD5E1")

    def _on_layout_toggle_leave(self, event=None):
        if hasattr(self, "btn_menubar_layout"):
            is_dark = self.theme_palette.get("is_dark", True)
            self.btn_menubar_layout.configure(bg="#27272A" if is_dark else "#E2E8F0")

    def _on_setting_layout_change(self, event=None):
        if not hasattr(self, "combo_setting_layout") or not hasattr(self, "_layout_keys"):
            return
        idx = self.combo_setting_layout.current()
        if 0 <= idx < len(self._layout_keys):
            self.set_layout_mode(self._layout_keys[idx])

    def _update_combo_layout_values(self):
        if not hasattr(self, "combo_setting_layout") or not hasattr(self, "_layout_keys"):
            return
        labels = [
            localization.tr("layout_adaptive", self.current_lang),
            localization.tr("layout_single", self.current_lang),
            localization.tr("layout_two_col", self.current_lang),
        ]
        self.combo_setting_layout.configure(values=labels)
        cur = getattr(self, "layout_mode", "adaptive")
        idx = self._layout_keys.index(cur) if cur in self._layout_keys else 0
        self.combo_setting_layout.current(idx)

    def draw_ui(self, w, h):
        if w <= 50 or h <= 50:
            return
        # 1. Background image (Plain neutral background if no custom background selected)
        bg_img = None
        palette = self.theme_palette
        if self.show_bg and self.original_bg and 0 <= self.bg_index < len(self.bg_candidates):
            bg_img = self.original_bg.resize((w, h), Image.Resampling.LANCZOS).convert("RGB")
            img = bg_img.convert("RGBA")
            card_border = None
        else:
            img = Image.new("RGBA", (w, h), color=palette["bg_plain"])
            card_border = palette["card_border"]

        # Dynamic opacity values & card fill color
        op_ratio = self.field_box_opacity / 100.0
        alpha = int(255 * op_ratio)
        card_fill = (*palette["card_fill_rgb"], alpha) if self.field_box_opacity > 0 else (*palette["card_fill_rgb"], 0)

        # 2. Responsive layout dimensions (Single Column vs Two Columns / Adaptive)
        two_col = self.is_two_col_active(w)
        self._update_layout_toggle_btn(two_col)
        pad_x = max(16, int(w * (0.03 if two_col else 0.06)))
        content_w = w - 2 * pad_x
        if two_col:
            col_gap = max(18, int(w * 0.025))
            avail_w = content_w - col_gap
            min_left_w = 430
            if avail_w > min_left_w:
                left_w = max(min_left_w, min(500, int(avail_w * 0.48)))
                right_w = max(200, avail_w - left_w)
            else:
                left_w = avail_w
                right_w = avail_w
            left_x = pad_x
            right_x = pad_x + left_w + col_gap
        else:
            left_w = content_w
            right_w = content_w
            left_x = pad_x
            right_x = pad_x

        # Top 2-Tab Bar (Auto Bot & Simulation segmented pill)
        tab_btn_h = max(34, min(40, int(h * 0.046)))
        tab_y = max(24, int(h * 0.038))
        tab_top = int(tab_y - tab_btn_h / 2)
        if hasattr(self, "pill_main_tabs"):
            self.pill_main_tabs.place(pad_x, tab_top, width=content_w, height=tab_btn_h)

        self.canvas.itemconfig(self.tab_win_bot, state="hidden")
        self.canvas.itemconfig(self.tab_win_sim, state="hidden")
        self.canvas.itemconfig(self.tab_win_settings, state="hidden")

        field_h = max(28, min(32, int(h * 0.040)))

        if self.current_tab == "bot":
            self._set_items_visible(self._bot_items, True)
            self._set_items_visible(self._sim_items, False)
            self._set_items_visible(self._settings_items, False)
            self._hide_settings_canvas_widgets()

            # Ensure widgets moved to File menu remain hidden on canvas
            self.canvas.itemconfig(self.lang_label_id, state="hidden")
            self.canvas.itemconfig(self.combo_window, state="hidden")
            self.canvas.itemconfig(self.lbl_setting_bg_id, state="hidden")
            self.canvas.itemconfig(self.combo_bg_win, state="hidden")
            self.canvas.itemconfig(self.lbl_setting_layout_id, state="hidden")
            self.canvas.itemconfig(self.combo_setting_layout_win, state="hidden")
            self.canvas.itemconfig(self.btn_bg_win, state="hidden")
            self.canvas.itemconfig(self.btn_clear_logs_win, state="hidden")
            self.canvas.itemconfig(self.btn_open_custom_dialog_win, state="hidden")

            col_x = left_x
            col_w = left_w

            # Combined Top Stats Card Header (Status Chip on Left, Stop & Observer Hotkeys on Right with Labels above)
            tab_bottom = tab_y + tab_btn_h / 2
            stats_card_top = tab_bottom + 10
            card_inner_x = col_x + 8
            scale = getattr(self, "font_scale", 100) / 100.0
            hotkey_btn_h = max(30, round(30 * scale))
            hotkey_btn_w = max(84, min(115, int(col_w * 0.25)))
            hk_gap = 8

            lbl_hk_y = stats_card_top + max(13, round(13 * scale))
            row1_y = lbl_hk_y + max(10, round(10 * scale)) + hotkey_btn_h / 2

            self._status_coords = (card_inner_x, row1_y)
            self._update_status_chip()

            hk2_cx = col_x + col_w - 8 - hotkey_btn_w / 2
            hk1_cx = hk2_cx - hotkey_btn_w - hk_gap

            self.canvas.coords(self.hotkey_label_id, hk1_cx, lbl_hk_y)
            self.canvas.itemconfig(self.hotkey_label_id, anchor="center", state="normal")
            self.canvas.coords(self.hotkey_window, hk1_cx, row1_y)
            self.canvas.itemconfig(
                self.hotkey_window,
                width=hotkey_btn_w,
                height=hotkey_btn_h,
                anchor="center",
                state="normal",
            )

            self.canvas.coords(self.companion_hotkey_label_id, hk2_cx, lbl_hk_y)
            self.canvas.itemconfig(self.companion_hotkey_label_id, anchor="center", state="normal")
            self.canvas.coords(self.companion_hotkey_window, hk2_cx, row1_y)
            self.canvas.itemconfig(
                self.companion_hotkey_window,
                width=hotkey_btn_w,
                height=hotkey_btn_h,
                anchor="center",
                state="normal",
            )

            # Calculate unified label column width so Coins and Fails inputs are perfectly left-aligned
            coins_lbl_box = self.canvas.bbox(self.coins_label_id)
            fails_lbl_box = self.canvas.bbox(self.fails_label_id)
            c_w = (coins_lbl_box[2] - coins_lbl_box[0]) if coins_lbl_box else 50
            f_w = (fails_lbl_box[2] - fails_lbl_box[0]) if fails_lbl_box else 50
            lbl_col_w = max(c_w, f_w)

            entry_h = max(26, round(26 * scale))
            entry_w = max(70, round(70 * scale))
            entry_x = card_inner_x + lbl_col_w + 14

            # Row 2: Coins Row
            coins_y = row1_y + max(34, round(34 * scale))
            self.canvas.coords(self.coins_label_id, card_inner_x, coins_y)
            self.canvas.coords(self.entry_coins_win, entry_x, coins_y)
            self.canvas.itemconfig(self.entry_coins_win, width=entry_w, height=entry_h)
            self.canvas.coords(self.coins_max_id, entry_x + entry_w + 12, coins_y)

            # Row 3: Fails & Net Profit Row (38px gap guarantees 12px outline padding between boxes)
            fails_y = coins_y + max(38, round(38 * scale))
            self.canvas.coords(self.fails_label_id, card_inner_x, fails_y)
            self.canvas.coords(self.entry_fails_win, entry_x, fails_y)
            self.canvas.itemconfig(self.entry_fails_win, width=entry_w, height=entry_h)
            self.canvas.coords(self.profit_id, entry_x + entry_w + 12, fails_y)

            stats_card_bottom = fails_y + max(20, round(20 * scale))

            sc_x1 = col_x - 4
            sc_y1 = stats_card_top
            sc_x2 = col_x + col_w + 4
            sc_y2 = stats_card_bottom

            self.canvas.itemconfig(self.stats_card_id, state="hidden")
            if sc_x2 > sc_x1 and sc_y2 > sc_y1:
                overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
                draw = ImageDraw.Draw(overlay)
                draw.rounded_rectangle(
                    (sc_x1, sc_y1, sc_x2, sc_y2),
                    radius=8,
                    fill=card_fill,
                    outline=card_border,
                    width=1,
                )
                img = Image.alpha_composite(img, overlay)

            # 2-Column Action Row: Start Bot (left) & Observer Mode (right)
            btn_h = 40
            btn_row_top = stats_card_bottom + 12
            btn_row_y = btn_row_top + btn_h / 2
            btn_gap = 8
            col_btn_w = (col_w - btn_gap) / 2

            self.canvas.coords(self.btn_start_win, col_x + col_btn_w / 2, btn_row_y)
            self.canvas.itemconfig(self.btn_start_win, width=col_btn_w, height=btn_h, state="normal")
            self.canvas.coords(
                self.btn_companion_win,
                col_x + col_btn_w + btn_gap + col_btn_w / 2,
                btn_row_y,
            )
            self.canvas.itemconfig(self.btn_companion_win, width=col_btn_w, height=btn_h, state="normal")

            show_intercept = (
                self.active_mode in ("true_max_coins", "true_max_profit")
                or bool(self.var_mod_hunt_14k.get())
                or bool(self.var_mod_force_19900.get())
            )
            if show_intercept:
                intercept_h = 32
                intercept_top = btn_row_top + btn_h + 6
                intercept_y = intercept_top + intercept_h / 2
                self.canvas.coords(self.btn_intercept_win, col_x + col_w / 2, intercept_y)
                self.canvas.itemconfig(
                    self.btn_intercept_win,
                    width=col_w,
                    height=intercept_h,
                    state="normal",
                )
                strat_top = intercept_top + intercept_h + 8
            else:
                self.canvas.itemconfig(self.btn_intercept_win, state="hidden")
                strat_top = btn_row_top + btn_h + 10
            self.canvas.itemconfig(self.btn_stop_win, state="hidden")
            self.canvas.itemconfig(self.btn_exit_win, state="hidden")

            # Strategy Row (full width dropdown or with config button if custom parametric / true max coins / hunt 14k active)
            strat_field_h = 30
            is_custom = (self.active_mode in ("custom_parametric", "true_max_coins", "true_max_profit")) or bool(
                self.var_mod_hunt_14k.get()
            )
            if is_custom:
                config_btn_w = max(100, min(120, int(col_w * 0.28)))
                combo_strat_w = col_w - config_btn_w - 8
                self.canvas.coords(self.strategy_window, col_x, strat_top)
                self.canvas.itemconfig(
                    self.strategy_window,
                    width=combo_strat_w,
                    height=strat_field_h,
                    state="normal",
                )
                self.canvas.coords(self.btn_config_strat_win, col_x + combo_strat_w + 8, strat_top)
                self.canvas.itemconfig(
                    self.btn_config_strat_win,
                    width=config_btn_w,
                    height=strat_field_h,
                    state="normal",
                )
            else:
                self.canvas.coords(self.strategy_window, col_x, strat_top)
                self.canvas.itemconfig(
                    self.strategy_window,
                    width=col_w,
                    height=strat_field_h,
                    state="normal",
                )
                self.canvas.itemconfig(self.btn_config_strat_win, state="hidden")

            # Strategy Description (with clear guidance)
            desc_y = strat_top + strat_field_h + 8
            self.canvas.coords(self.strategy_desc_id, col_x + 6, desc_y)
            self.canvas.itemconfig(self.strategy_desc_id, width=col_w - 12, state="normal")

            desc_bbox = self.canvas.bbox(self.strategy_desc_id)
            desc_bottom = desc_bbox[3] if (desc_bbox and desc_bbox[3] > desc_y) else (desc_y + 26)

            if desc_bbox and (desc_bottom + 4) > (strat_top + strat_field_h + 4):
                d_x1 = col_x - 4
                d_y1 = strat_top + strat_field_h + 4
                d_x2 = col_x + col_w + 4
                d_y2 = desc_bottom + 4
                overlay_desc = Image.new("RGBA", img.size, (0, 0, 0, 0))
                draw_desc = ImageDraw.Draw(overlay_desc)
                draw_desc.rounded_rectangle(
                    (d_x1, d_y1, d_x2, d_y2),
                    radius=6,
                    fill=card_fill,
                    outline=card_border,
                    width=1,
                )
                img = Image.alpha_composite(img, overlay_desc)

            # Strategy Play Style Section
            mod_btn_y, img = self._draw_play_style_section(
                col_x, col_w, desc_bottom + 8, w, img, card_fill, card_border
            )
            mod_btn_h = 30

            if two_col and not self.show_log:
                # 2-Column with Log Console hidden: place Strategy Modifiers in Column 2
                mod_col_x = right_x
                mod_col_w = right_w
                mod_top_y = stats_card_top
                reset_btn_w = max(76, min(90, int(mod_col_w * 0.18)))
                btn_gap = 6
                toggle_w = mod_col_w - reset_btn_w - btn_gap
                self.canvas.coords(self.btn_toggle_modifiers_win, mod_col_x, mod_top_y)
                self.canvas.itemconfig(
                    self.btn_toggle_modifiers_win,
                    width=toggle_w,
                    height=mod_btn_h,
                    state="normal",
                )
                self.canvas.coords(
                    self.btn_reset_modifiers_win,
                    mod_col_x + toggle_w + btn_gap,
                    mod_top_y,
                )
                self.canvas.itemconfig(
                    self.btn_reset_modifiers_win,
                    width=reset_btn_w,
                    height=mod_btn_h,
                    state="normal",
                )
                _, img = self._draw_modifiers_drawer(
                    mod_col_x,
                    mod_col_w,
                    mod_top_y,
                    mod_btn_h,
                    w,
                    img,
                    card_fill,
                    card_border,
                )
                img = self._draw_log_box(
                    right_x,
                    right_w,
                    stats_card_top + 4,
                    h,
                    w,
                    img,
                    card_fill,
                    card_border,
                )
            elif two_col and self.show_log:
                # 2-Column with Log Console visible: Modifiers in Column 1, Full-Height Log Console in Column 2
                reset_btn_w = max(76, min(90, int(col_w * 0.18)))
                btn_gap = 6
                toggle_w = col_w - reset_btn_w - btn_gap
                self.canvas.coords(self.btn_toggle_modifiers_win, col_x, mod_btn_y)
                self.canvas.itemconfig(
                    self.btn_toggle_modifiers_win,
                    width=toggle_w,
                    height=mod_btn_h,
                    state="normal",
                )
                self.canvas.coords(self.btn_reset_modifiers_win, col_x + toggle_w + btn_gap, mod_btn_y)
                self.canvas.itemconfig(
                    self.btn_reset_modifiers_win,
                    width=reset_btn_w,
                    height=mod_btn_h,
                    state="normal",
                )
                _, img = self._draw_modifiers_drawer(col_x, col_w, mod_btn_y, mod_btn_h, w, img, card_fill, card_border)
                img = self._draw_log_box(
                    right_x,
                    right_w,
                    stats_card_top + 4,
                    h,
                    w,
                    img,
                    card_fill,
                    card_border,
                )
            else:
                # Single Column layout
                reset_btn_w = max(76, min(90, int(col_w * 0.18)))
                btn_gap = 6
                toggle_w = col_w - reset_btn_w - btn_gap
                self.canvas.coords(self.btn_toggle_modifiers_win, col_x, mod_btn_y)
                self.canvas.itemconfig(
                    self.btn_toggle_modifiers_win,
                    width=toggle_w,
                    height=mod_btn_h,
                    state="normal",
                )
                self.canvas.coords(self.btn_reset_modifiers_win, col_x + toggle_w + btn_gap, mod_btn_y)
                self.canvas.itemconfig(
                    self.btn_reset_modifiers_win,
                    width=reset_btn_w,
                    height=mod_btn_h,
                    state="normal",
                )
                log_y, img = self._draw_modifiers_drawer(
                    col_x, col_w, mod_btn_y, mod_btn_h, w, img, card_fill, card_border
                )
                img = self._draw_log_box(col_x, col_w, log_y, h, w, img, card_fill, card_border)

        elif self.current_tab == "sim":
            self._set_items_visible(self._bot_items, False)
            self._set_items_visible(self._sim_items, True)
            self._set_items_visible(self._settings_items, False)
            self._hide_settings_canvas_widgets()

            self.canvas.itemconfig(self.lang_label_id, state="hidden")
            self.canvas.itemconfig(self.combo_window, state="hidden")
            self.canvas.itemconfig(self.lbl_setting_bg_id, state="hidden")
            self.canvas.itemconfig(self.combo_bg_win, state="hidden")
            self.canvas.itemconfig(self.lbl_setting_layout_id, state="hidden")
            self.canvas.itemconfig(self.combo_setting_layout_win, state="hidden")
            self.canvas.itemconfig(self.btn_bg_win, state="hidden")
            self.canvas.itemconfig(self.btn_clear_logs_win, state="hidden")
            self.canvas.itemconfig(self.btn_open_custom_dialog_win, state="hidden")

            col_x = left_x
            col_w = left_w

            # Strategy Row (full width or with config button if custom parametric / true max coins / hunt 14k active)
            strat_top = tab_y + tab_btn_h / 2 + 10
            strat_field_h = 30
            is_custom = (self.active_mode in ("custom_parametric", "true_max_coins", "true_max_profit")) or bool(
                self.var_mod_hunt_14k.get()
            )
            if is_custom:
                config_btn_w = max(100, min(120, int(col_w * 0.28)))
                combo_strat_w = col_w - config_btn_w - 8
                self.canvas.coords(self.strategy_window, col_x, strat_top)
                self.canvas.itemconfig(
                    self.strategy_window,
                    width=combo_strat_w,
                    height=strat_field_h,
                    state="normal",
                )
                self.canvas.coords(self.btn_config_strat_win, col_x + combo_strat_w + 8, strat_top)
                self.canvas.itemconfig(
                    self.btn_config_strat_win,
                    width=config_btn_w,
                    height=strat_field_h,
                    state="normal",
                )
            else:
                self.canvas.coords(self.strategy_window, col_x, strat_top)
                self.canvas.itemconfig(
                    self.strategy_window,
                    width=col_w,
                    height=strat_field_h,
                    state="normal",
                )
                self.canvas.itemconfig(self.btn_config_strat_win, state="hidden")

            # Strategy Description
            desc_y = strat_top + strat_field_h + 6
            self.canvas.coords(self.strategy_desc_id, col_x, desc_y)
            self.canvas.itemconfig(self.strategy_desc_id, width=col_w, state="normal")

            # Dynamic spacing to guarantee no overlap with description text
            desc_bbox = self.canvas.bbox(self.strategy_desc_id)
            desc_bottom = desc_bbox[3] if (desc_bbox and desc_bbox[3] > desc_y) else (desc_y + 30)

            # Strategy Play Style Section & Strategy Modifiers Drawer on Simulation Tab
            mod_btn_y, img = self._draw_play_style_section(
                col_x, col_w, desc_bottom + 8, w, img, card_fill, card_border
            )
            mod_btn_h = 30

            if two_col and not self.show_log:
                # 2-Column with Log Console hidden: Modifiers in Column 2, Sim Days + Buttons in Column 1
                mod_col_x = right_x
                mod_col_w = right_w
                mod_top_y = strat_top
                reset_btn_w = max(76, min(90, int(mod_col_w * 0.18)))
                btn_gap = 6
                toggle_w = mod_col_w - reset_btn_w - btn_gap
                self.canvas.coords(self.btn_toggle_modifiers_win, mod_col_x, mod_top_y)
                self.canvas.itemconfig(
                    self.btn_toggle_modifiers_win,
                    width=toggle_w,
                    height=mod_btn_h,
                    state="normal",
                )
                self.canvas.coords(
                    self.btn_reset_modifiers_win,
                    mod_col_x + toggle_w + btn_gap,
                    mod_top_y,
                )
                self.canvas.itemconfig(
                    self.btn_reset_modifiers_win,
                    width=reset_btn_w,
                    height=mod_btn_h,
                    state="normal",
                )
                _, img = self._draw_modifiers_drawer(
                    mod_col_x,
                    mod_col_w,
                    mod_top_y,
                    mod_btn_h,
                    w,
                    img,
                    card_fill,
                    card_border,
                )
                days_row_top = mod_btn_y + 4
            else:
                reset_btn_w = max(76, min(90, int(col_w * 0.18)))
                btn_gap = 6
                toggle_w = col_w - reset_btn_w - btn_gap
                self.canvas.coords(self.btn_toggle_modifiers_win, col_x, mod_btn_y)
                self.canvas.itemconfig(
                    self.btn_toggle_modifiers_win,
                    width=toggle_w,
                    height=mod_btn_h,
                    state="normal",
                )
                self.canvas.coords(self.btn_reset_modifiers_win, col_x + toggle_w + btn_gap, mod_btn_y)
                self.canvas.itemconfig(
                    self.btn_reset_modifiers_win,
                    width=reset_btn_w,
                    height=mod_btn_h,
                    state="normal",
                )
                days_row_top, img = self._draw_modifiers_drawer(
                    col_x, col_w, mod_btn_y, mod_btn_h, w, img, card_fill, card_border
                )

            # Days input row (Sim Days + Spinbox on left)
            days_row_h = 30
            days_y = days_row_top + days_row_h / 2
            self.canvas.coords(self.sim_days_label_id, col_x, days_y)

            lbl_bbox = self.canvas.bbox(self.sim_days_label_id)
            spin_x = (lbl_bbox[2] + 8) if lbl_bbox else (col_x + 90)
            self.canvas.coords(self.spin_sim_days_win, spin_x, days_y)
            self.canvas.itemconfig(self.spin_sim_days_win, width=76, height=days_row_h)
            self.canvas.itemconfig(self.btn_clear_logs_win, state="hidden")

            # Action Buttons: Run Simulation & Compare All
            btn_row1_top = days_row_top + days_row_h + 14
            btn_row1_h = 36
            btn_row1_y = btn_row1_top + btn_row1_h / 2
            action_gap = 10
            sim_btn_w = (col_w - action_gap) / 2
            self.canvas.coords(self.btn_sim_run_win, col_x + sim_btn_w / 2, btn_row1_y)
            self.canvas.coords(
                self.btn_sim_compare_win,
                col_x + sim_btn_w + action_gap + sim_btn_w / 2,
                btn_row1_y,
            )
            self.canvas.itemconfig(self.btn_sim_run_win, width=sim_btn_w, height=btn_row1_h)
            self.canvas.itemconfig(self.btn_sim_compare_win, width=sim_btn_w, height=btn_row1_h)

            self.canvas.itemconfig(self.btn_sim_export_csv_win, state="hidden")
            self.canvas.itemconfig(self.btn_sim_export_json_win, state="hidden")

            if two_col:
                img = self._draw_log_box(right_x, right_w, strat_top + 4, h, w, img, card_fill, card_border)
            else:
                sim_log_y = btn_row1_top + btn_row1_h + 16
                img = self._draw_log_box(col_x, col_w, sim_log_y, h, w, img, card_fill, card_border)

        elif self.current_tab == "settings":
            self._set_items_visible(self._bot_items, False)
            self._set_items_visible(self._sim_items, False)
            self._set_items_visible(self._settings_items, True)
            self._hide_style_widgets()
            self._hide_mod_widgets()

            self.canvas.itemconfig(self.log_text_win, state="hidden")
            self.canvas.itemconfig(self.log_canvas_text_id, state="hidden")
            self.canvas.itemconfig(self.scrollbar_win, state="hidden")
            self.canvas.itemconfig(self.strategy_window, state="hidden")
            self.canvas.itemconfig(self.strategy_desc_id, state="hidden")
            self.canvas.itemconfig(self.btn_config_strat_win, state="hidden")
            self.canvas.itemconfig(self.btn_open_custom_dialog_win, state="hidden")

            sett_start_y = tab_y + tab_btn_h / 2 + 14
            self.canvas.coords(self.lbl_setting_title_id, pad_x, sett_start_y)
            self.canvas.itemconfig(self.settings_card_id, state="hidden")

            c1_x = left_x
            c1_w = left_w
            c1_card_x1 = c1_x - 6
            c1_card_x2 = c1_x + c1_w + 6
            c1_inner_x = c1_x + 8
            c1_input_w = max(130, min(170, int(c1_w * 0.44)))

            c2_x = right_x if two_col else left_x
            c2_w = right_w if two_col else left_w
            c2_card_x1 = c2_x - 6
            c2_card_x2 = c2_x + c2_w + 6
            c2_inner_x = c2_x + 8
            c2_inner_w = c2_w - 16
            c2_input_w = max(130, min(170, int(c2_w * 0.44)))

            row_gap = 31
            field_h = max(25, min(28, int(h * 0.035)))

            curr_y = sett_start_y + 16

            # --- Card 1: Appearance & Display ---
            c1_top = curr_y
            self.lbl_sec_appearance.place(c1_inner_x, curr_y + 4)
            curr_y += 24

            # Row 1: Language
            r1_y = curr_y + field_h // 2
            self.canvas.coords(self.lang_label_id, c1_inner_x, r1_y)
            self.canvas.coords(self.combo_window, c1_card_x2 - 12, r1_y)
            self.canvas.itemconfig(self.combo_window, width=c1_input_w, height=field_h, state="normal")
            curr_y += row_gap

            # Row 2: Background
            r2_y = curr_y + field_h // 2
            self.canvas.coords(self.lbl_setting_bg_id, c1_inner_x, r2_y)
            self.canvas.coords(self.combo_bg_win, c1_card_x2 - 12, r2_y)
            self.canvas.itemconfig(self.combo_bg_win, width=c1_input_w, height=field_h, state="normal")
            curr_y += row_gap

            # Row 3: Window Layout
            r_layout_y = curr_y + field_h // 2
            self.canvas.coords(self.lbl_setting_layout_id, c1_inner_x, r_layout_y)
            self.canvas.coords(self.combo_setting_layout_win, c1_card_x2 - 12, r_layout_y)
            self.canvas.itemconfig(
                self.combo_setting_layout_win,
                width=c1_input_w,
                height=field_h,
                state="normal",
            )
            curr_y += row_gap

            # Row 4: Font Family
            r3_y = curr_y + field_h // 2
            self.canvas.coords(self.lbl_setting_font_id, c1_inner_x, r3_y)
            self.canvas.coords(self.combo_setting_font_win, c1_card_x2 - 12, r3_y)
            self.canvas.itemconfig(
                self.combo_setting_font_win,
                width=c1_input_w,
                height=field_h,
                state="normal",
            )
            curr_y += row_gap

            # Row 5: Font Scale
            r4_y = curr_y + field_h // 2
            self.canvas.coords(self.lbl_setting_font_scale_id, c1_inner_x, r4_y)
            self.canvas.coords(self.scale_setting_font_win, c1_card_x2 - 12, r4_y)
            self.canvas.itemconfig(
                self.scale_setting_font_win,
                width=c1_input_w,
                height=field_h,
                state="normal",
            )
            curr_y += row_gap

            # Row 6: Field Box Opacity
            r5_y = curr_y + field_h // 2
            self.canvas.coords(self.lbl_setting_opacity_id, c1_inner_x, r5_y)
            self.canvas.coords(self.scale_setting_opacity_win, c1_card_x2 - 12, r5_y)
            self.canvas.itemconfig(
                self.scale_setting_opacity_win,
                width=c1_input_w,
                height=field_h,
                state="normal",
            )
            curr_y += row_gap + 4

            c1_bottom = curr_y
            img = draw_glass_card(
                img,
                (c1_card_x1, c1_top, c1_card_x2, c1_bottom),
                fill=card_fill,
                outline=card_border,
                radius=8,
            )

            if two_col:
                curr_y = sett_start_y + 16
            else:
                curr_y += 10

            # --- Card 2: Gameplay & Automation ---
            c2_top = curr_y
            self.lbl_sec_gameplay.place(c2_inner_x, curr_y + 4)
            curr_y += 24

            # Row 1: Target limit
            r6_y = curr_y + field_h // 2
            self.canvas.coords(self.lbl_setting_target_id, c2_inner_x, r6_y)
            self.canvas.coords(self.entry_setting_target_win, c2_card_x2 - 12, r6_y)
            self.canvas.itemconfig(
                self.entry_setting_target_win,
                width=c2_input_w,
                height=field_h,
                state="normal",
            )
            curr_y += row_gap

            # Row 2: Ticket Cost
            r7_y = curr_y + field_h // 2
            self.canvas.coords(self.lbl_setting_ticket_id, c2_inner_x, r7_y)
            self.canvas.coords(self.entry_setting_ticket_win, c2_card_x2 - 12, r7_y)
            self.canvas.itemconfig(
                self.entry_setting_ticket_win,
                width=c2_input_w,
                height=field_h,
                state="normal",
            )
            curr_y += row_gap

            # Row 3: Companion Hotkey
            r8_y = curr_y + field_h // 2
            self.canvas.coords(self.lbl_setting_companion_hotkey_id, c2_inner_x, r8_y)
            self.canvas.coords(self.btn_setting_companion_hotkey_win, c2_card_x2 - 12, r8_y)
            self.canvas.itemconfig(
                self.btn_setting_companion_hotkey_win,
                width=c2_input_w,
                height=field_h,
                state="normal",
            )
            curr_y += row_gap + 4

            c2_bottom = curr_y
            img = draw_glass_card(
                img,
                (c2_card_x1, c2_top, c2_card_x2, c2_bottom),
                fill=card_fill,
                outline=card_border,
                radius=8,
            )
            curr_y += 10

            # --- Card 3: Diagnostics & Logging ---
            c3_top = curr_y
            self.lbl_sec_diagnostics.place(c2_inner_x, curr_y + 4)
            curr_y += 24

            tog_w = int((c2_inner_w - 8) / 2)
            self.chk_setting_show_log.place(c2_inner_x, curr_y, width=tog_w, height=22)
            self.chk_setting_debug_log.place(c2_inner_x + tog_w + 8, curr_y, width=tog_w, height=22)
            curr_y += 30

            c3_bottom = curr_y
            img = draw_glass_card(
                img,
                (c2_card_x1, c3_top, c2_card_x2, c3_bottom),
                fill=card_fill,
                outline=card_border,
                radius=8,
            )
            curr_y += 14

            # --- Action Buttons ---
            btn_sett_w = (c2_w - 8) / 2
            btn_sett_h = 34
            btn_sett_y = curr_y + btn_sett_h // 2
            self.canvas.coords(self.btn_save_settings_win, c2_x + btn_sett_w / 2, btn_sett_y)
            self.canvas.coords(
                self.btn_restore_defaults_win,
                c2_x + btn_sett_w + 8 + btn_sett_w / 2,
                btn_sett_y,
            )
            self.canvas.itemconfig(
                self.btn_save_settings_win,
                width=btn_sett_w,
                height=btn_sett_h,
                state="normal",
            )
            self.canvas.itemconfig(
                self.btn_restore_defaults_win,
                width=btn_sett_w,
                height=btn_sett_h,
                state="normal",
            )
            curr_y += btn_sett_h + 8

            btn_back_h = 34
            btn_back_y = curr_y + btn_back_h // 2
            self.canvas.coords(self.btn_back_to_bot_win, c2_x + c2_w / 2, btn_back_y)
            self.canvas.itemconfig(self.btn_back_to_bot_win, width=c2_w, height=btn_back_h, state="normal")

            # Feedback label
            self.canvas.coords(
                self.settings_feedback_id,
                c2_x + c2_w / 2,
                btn_back_y + btn_back_h // 2 + 16,
            )

        # 3. Final background PhotoImage update (including any composited cards)
        self.bg_photo = ImageTk.PhotoImage(img)
        self.canvas.itemconfig(self.bg_id, image=self.bg_photo)

    def _discover_backgrounds(self) -> list[Path]:
        return discover_backgrounds(auto_bot.APP_DIR, auto_bot.RESOURCE_DIR)

    def get_effective_font_family(self) -> str:
        if getattr(self, "custom_font_family", "auto") != "auto":
            return self.custom_font_family
        return get_locale_font_family(getattr(self, "current_lang", "en"))

    def apply_font_settings(self, font_family: str | None = None, font_scale: int | None = None):
        if font_family is not None:
            self.custom_font_family = font_family
        if font_scale is not None:
            self.font_scale = max(80, min(130, int(font_scale)))
        self.font_family = self.get_effective_font_family()
        if hasattr(self, "combo_setting_font") and hasattr(self, "_font_keys"):
            idx = self._font_keys.index(self.custom_font_family) if self.custom_font_family in self._font_keys else 0
            self.combo_setting_font.current(idx)
        if hasattr(self, "scale_setting_font") and hasattr(self, "lbl_setting_font_scale_val"):
            self.scale_setting_font.set(self.font_scale)
            self.lbl_setting_font_scale_val.configure(text=f"{self.font_scale}%")
        self._apply_locale_fonts()
        self.apply_theme()
        w = self.last_w if getattr(self, "last_w", None) else 480
        h = self.last_h if getattr(self, "last_h", None) else 850
        self.draw_ui(w, h)
        self.save_settings()

    def _load_current_bg(self):
        palette = self.theme_palette if hasattr(self, "theme_palette") else THEME_PALETTES["light"]
        bg_path = self.bg_candidates[self.bg_index] if (0 <= self.bg_index < len(self.bg_candidates)) else None
        self.original_bg, self.show_bg = load_background_image(bg_path, fallback_hex=palette["bg_plain_hex"])

    def get_active_theme(self) -> str:
        if getattr(self, "theme_mode", "system") == "system":
            return "dark" if is_windows_dark_mode() else "light"
        return getattr(self, "theme_mode", "light")

    @property
    def theme_palette(self) -> dict:
        return THEME_PALETTES.get(self.get_active_theme(), THEME_PALETTES["light"])

    def apply_theme(self, theme_mode: str | None = None):
        if theme_mode is not None and theme_mode in ("system", "light", "dark"):
            self.theme_mode = theme_mode
            if hasattr(self, "theme_var"):
                self.theme_var.set(theme_mode)

        palette = self.theme_palette
        is_dark = palette["is_dark"]
        set_window_dark_titlebar(self, is_dark)

        if is_dark:
            with contextlib.suppress(Exception):
                self.style.theme_use("clam")
            font_button = (self.font_family, 9, "bold")
            font_hotkey = (self.font_family, 9, "bold")
            self.style.configure(
                "TButton",
                font=font_button,
                background="#27272A",
                foreground="#F8FAFC",
                bordercolor="#3F3F46",
                lightcolor="#27272A",
                darkcolor="#27272A",
                padding=(6, 3),
            )
            self.style.map(
                "TButton",
                background=[("active", "#3F3F46"), ("disabled", "#18181B")],
                foreground=[("disabled", "#71717A")],
            )
            self.style.configure(
                "Hotkey.TButton",
                font=font_hotkey,
                background="#1E293B",
                foreground="#38BDF8",
                bordercolor="#334155",
                lightcolor="#1E293B",
                darkcolor="#1E293B",
                padding=(8, 2),
            )
            self.style.map(
                "Hotkey.TButton",
                background=[("active", "#334155"), ("disabled", "#18181B")],
                foreground=[("disabled", "#64748B")],
                bordercolor=[("focus", "#38BDF8"), ("active", "#38BDF8")],
            )
            self.style.configure(
                "Stats.TEntry",
                fieldbackground="#1E293B",
                foreground="#F8FAFC",
                bordercolor="#334155",
                lightcolor="#1E293B",
                darkcolor="#1E293B",
                insertcolor="#F8FAFC",
                padding=(4, 2),
            )
            self.style.map(
                "Stats.TEntry",
                fieldbackground=[("readonly", "#18181B"), ("disabled", "#18181B")],
                foreground=[("disabled", "#94A3B8")],
                bordercolor=[("focus", "#3B82F6")],
            )
            self.style.configure(
                "Tab.TButton",
                font=font_button,
                background="#27272A",
                foreground="#CBD5E1",
                bordercolor="#3F3F46",
                lightcolor="#27272A",
                darkcolor="#27272A",
                padding=(4, 3),
            )
            self.style.configure(
                "ActiveTab.TButton",
                font=font_button,
                background="#2563EB",
                foreground="#FFFFFF",
                bordercolor="#1D4ED8",
                lightcolor="#2563EB",
                darkcolor="#2563EB",
                padding=(4, 3),
            )
            self.style.configure(
                "Config.TButton",
                font=font_button,
                background="#27272A",
                foreground="#F8FAFC",
                bordercolor="#3F3F46",
                lightcolor="#27272A",
                darkcolor="#27272A",
                padding=(4, 2),
            )
            self.style.configure(
                "ModifierDrawer.TButton",
                font=font_button,
                background="#27272A",
                foreground="#F8FAFC",
                bordercolor="#3F3F46",
                lightcolor="#27272A",
                darkcolor="#27272A",
                padding=(8, 4),
            )
            self.style.configure("ModifierCard.TFrame", background="#27272A")
            self.style.configure("ModifierCard.TLabel", background="#27272A", foreground="#F8FAFC")
            self.style.configure("ModifierCard.TCheckbutton", background="#27272A", foreground="#F8FAFC")
            self.style.configure(
                "TCombobox",
                fieldbackground="#27272A",
                background="#27272A",
                foreground="#F8FAFC",
                arrowcolor="#F8FAFC",
                bordercolor="#3F3F46",
            )
            self.style.map(
                "TCombobox",
                fieldbackground=[
                    ("readonly", "focus", "#27272A"),
                    ("readonly", "#27272A"),
                    ("disabled", "#18181B"),
                ],
                foreground=[
                    ("disabled", "#71717A"),
                    ("readonly", "focus", "#F8FAFC"),
                    ("readonly", "#F8FAFC"),
                ],
                background=[
                    ("active", "#3F3F46"),
                    ("pressed", "#3F3F46"),
                    ("readonly", "#27272A"),
                ],
                bordercolor=[
                    ("focus", "#3B82F6"),
                    ("!focus", "#3F3F46"),
                ],
                arrowcolor=[
                    ("disabled", "#71717A"),
                    ("!disabled", "#F8FAFC"),
                ],
                selectbackground=[
                    ("readonly", "#3F3F46"),
                ],
                selectforeground=[
                    ("readonly", "#F8FAFC"),
                ],
            )
            self.style.configure(
                "TEntry",
                fieldbackground="#27272A",
                foreground="#F8FAFC",
                bordercolor="#3F3F46",
                insertcolor="#F8FAFC",
            )
            self.style.map(
                "TEntry",
                fieldbackground=[("readonly", "#27272A"), ("disabled", "#18181B")],
                foreground=[("disabled", "#71717A")],
            )
            self.style.configure(
                "TSpinbox",
                fieldbackground="#27272A",
                background="#27272A",
                foreground="#F8FAFC",
                arrowcolor="#F8FAFC",
                bordercolor="#3F3F46",
            )
            self.style.map(
                "TSpinbox",
                fieldbackground=[("readonly", "#27272A"), ("disabled", "#18181B")],
                background=[("readonly", "#27272A")],
                foreground=[("disabled", "#71717A")],
                arrowcolor=[("disabled", "#71717A"), ("!disabled", "#F8FAFC")],
            )
            self.style.configure(
                "TScrollbar",
                background="#3F3F46",
                troughcolor="#18181B",
                arrowcolor="#F8FAFC",
                bordercolor="#27272A",
                lightcolor="#3F3F46",
                darkcolor="#3F3F46",
            )
            self.style.map(
                "TScrollbar",
                background=[("active", "#52525B"), ("disabled", "#18181B")],
            )
            self.style.configure(
                "Vertical.TScrollbar",
                background="#3F3F46",
                troughcolor="#18181B",
                arrowcolor="#F8FAFC",
                bordercolor="#27272A",
                lightcolor="#3F3F46",
                darkcolor="#3F3F46",
            )
            self.style.map(
                "Vertical.TScrollbar",
                background=[("active", "#52525B"), ("disabled", "#18181B")],
            )
            self.style.configure("TLabel", background="#27272A", foreground="#F8FAFC")
            self.style.configure("TFrame", background="#27272A")
            self.style.configure("TLabelframe", background="#27272A", bordercolor="#3F3F46")
            self.style.configure("TLabelframe.Label", background="#27272A", foreground="#F8FAFC")
            self.style.configure(
                "Treeview",
                background="#27272A",
                foreground="#F8FAFC",
                fieldbackground="#27272A",
                bordercolor="#3F3F46",
            )
            self.style.configure(
                "Treeview.Heading",
                background="#18181B",
                foreground="#F8FAFC",
                bordercolor="#3F3F46",
            )
            self.style.map(
                "Treeview",
                background=[("selected", "#2563EB")],
                foreground=[("selected", "#FFFFFF")],
            )
            self.option_add("*TCombobox*Listbox.background", "#27272A")
            self.option_add("*TCombobox*Listbox.foreground", "#F8FAFC")
            self.option_add("*TCombobox*Listbox.selectBackground", "#2563EB")
            self.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
        else:
            for theme_name in ("vista", "clam"):
                with contextlib.suppress(Exception):
                    self.style.theme_use(theme_name)
                    break
            font_button = (self.font_family, 9, "bold")
            font_hotkey = (self.font_family, 9, "bold")
            self.style.configure("TButton", font=font_button, padding=(6, 3))
            self.style.configure(
                "Hotkey.TButton",
                font=font_hotkey,
                background="#F1F5F9",
                foreground="#0284C7",
                bordercolor="#CBD5E1",
                lightcolor="#F1F5F9",
                darkcolor="#F1F5F9",
                padding=(8, 2),
            )
            self.style.map(
                "Hotkey.TButton",
                background=[("active", "#E2E8F0"), ("disabled", "#F8FAFC")],
                foreground=[("disabled", "#94A3B8")],
                bordercolor=[("focus", "#0284C7"), ("active", "#0284C7")],
            )
            self.style.configure(
                "Stats.TEntry",
                fieldbackground="#FFFFFF",
                foreground="#0F172A",
                bordercolor="#CBD5E1",
                lightcolor="#FFFFFF",
                darkcolor="#FFFFFF",
                insertcolor="#0F172A",
                padding=(4, 2),
            )
            self.style.map(
                "Stats.TEntry",
                fieldbackground=[("readonly", "#F1F5F9"), ("disabled", "#F1F5F9")],
                foreground=[("disabled", "#64748B")],
                bordercolor=[("focus", "#2563EB")],
            )
            self.style.configure("Tab.TButton", font=font_button, padding=(4, 3))
            self.style.configure("ActiveTab.TButton", font=font_button, padding=(4, 3))
            self.style.configure("Config.TButton", font=font_button, padding=(4, 2))
            self.style.configure("ModifierDrawer.TButton", font=font_button, padding=(8, 4))
            self.style.configure("ModifierCard.TFrame", background="#FFFFFF")
            self.style.configure("ModifierCard.TLabel", background="#FFFFFF")
            self.style.configure("ModifierCard.TCheckbutton", background="#FFFFFF")
            self.style.configure(
                "TCombobox",
                fieldbackground="#FFFFFF",
                background="#FFFFFF",
                foreground="#0F172A",
                arrowcolor="#0F172A",
                bordercolor="#CBD5E1",
            )
            self.style.map(
                "TCombobox",
                fieldbackground=[
                    ("readonly", "focus", "#FFFFFF"),
                    ("readonly", "#FFFFFF"),
                    ("disabled", "#F1F5F9"),
                ],
                foreground=[
                    ("disabled", "#94A3B8"),
                    ("readonly", "focus", "#0F172A"),
                    ("readonly", "#0F172A"),
                ],
                background=[
                    ("active", "#E2E8F0"),
                    ("pressed", "#CBD5E1"),
                    ("readonly", "#FFFFFF"),
                ],
                bordercolor=[
                    ("focus", "#2563EB"),
                    ("!focus", "#CBD5E1"),
                ],
                arrowcolor=[
                    ("disabled", "#94A3B8"),
                    ("!disabled", "#0F172A"),
                ],
                selectbackground=[
                    ("readonly", "#2563EB"),
                ],
                selectforeground=[
                    ("readonly", "#FFFFFF"),
                ],
            )
            self.style.configure(
                "TEntry",
                fieldbackground="#FFFFFF",
                foreground="#0F172A",
                bordercolor="#CBD5E1",
                insertcolor="#0F172A",
            )
            self.style.map(
                "TEntry",
                fieldbackground=[("readonly", "#FFFFFF"), ("disabled", "#F1F5F9")],
                foreground=[("disabled", "#94A3B8")],
            )
            self.style.configure(
                "TSpinbox",
                fieldbackground="#FFFFFF",
                background="#FFFFFF",
                foreground="#0F172A",
                arrowcolor="#0F172A",
                bordercolor="#CBD5E1",
            )
            self.style.map(
                "TSpinbox",
                fieldbackground=[("readonly", "#FFFFFF"), ("disabled", "#F1F5F9")],
                background=[("readonly", "#FFFFFF")],
                foreground=[("disabled", "#94A3B8")],
                arrowcolor=[("disabled", "#94A3B8"), ("!disabled", "#0F172A")],
            )
            self.style.configure(
                "TScrollbar",
                background="#E2E8F0",
                troughcolor="#F1F5F9",
                arrowcolor="#0F172A",
                bordercolor="#CBD5E1",
            )
            self.style.configure(
                "Vertical.TScrollbar",
                background="#E2E8F0",
                troughcolor="#F1F5F9",
                arrowcolor="#0F172A",
                bordercolor="#CBD5E1",
            )
            self.style.configure("TLabel", background="#FFFFFF", foreground="#0F172A")
            self.style.configure("TFrame", background="#FFFFFF")
            self.style.configure("TLabelframe", background="#FFFFFF")
            self.style.configure("TLabelframe.Label", background="#FFFFFF", foreground="#0F172A")
            self.style.configure(
                "Treeview",
                background="#FFFFFF",
                foreground="#0F172A",
                fieldbackground="#FFFFFF",
            )
            self.style.configure("Treeview.Heading", background="#F1F5F9", foreground="#0F172A")
            self.option_add("*TCombobox*Listbox.background", "#FFFFFF")
            self.option_add("*TCombobox*Listbox.foreground", "#0F172A")
            self.option_add("*TCombobox*Listbox.selectBackground", "#2563EB")
            self.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")

        menu_bg = "#27272A" if is_dark else "#FFFFFF"
        menu_fg = "#F8FAFC" if is_dark else "#0F172A"
        menu_active_bg = "#3F3F46" if is_dark else "#E2E8F0"
        menu_active_fg = "#FFFFFF" if is_dark else "#0F172A"
        bar_bg = "#18181B" if is_dark else "#F8FAFC"
        bar_fg = "#F8FAFC" if is_dark else "#0F172A"

        all_menus = [
            getattr(self, "file_menu", None),
            getattr(self, "open_folders_menu", None),
            getattr(self, "logs_menu", None),
            getattr(self, "settings_menu", None),
            getattr(self, "bg_menu", None),
            getattr(self, "opacity_menu", None),
            getattr(self, "lang_menu", None),
            getattr(self, "sim_menu", None),
            getattr(self, "help_menu", None),
        ]
        for m in all_menus:
            if m:
                with contextlib.suppress(Exception):
                    m.configure(
                        bg=menu_bg,
                        fg=menu_fg,
                        activebackground=menu_active_bg,
                        activeforeground=menu_active_fg,
                        selectcolor="#3B82F6" if is_dark else "#2563EB",
                        bd=0,
                        activeborderwidth=0,
                        relief="flat",
                    )

        if hasattr(self, "menubar_frame"):
            self.menubar_frame.configure(bg=bar_bg)
            for btn in getattr(self, "menu_buttons", {}).values():
                btn.configure(bg=bar_bg, fg=bar_fg)
            if hasattr(self, "btn_menubar_layout"):
                btn_bg = "#27272A" if is_dark else "#E2E8F0"
                btn_fg = "#38BDF8" if is_dark else "#0284C7"
                self.btn_menubar_layout.configure(bg=btn_bg, fg=btn_fg)

        with contextlib.suppress(Exception):
            self.configure(bg=palette["bg_plain_hex"])
            self.canvas.configure(bg=palette["bg_plain_hex"])

        text_primary_items = [
            getattr(self, "coins_label_id", None),
            getattr(self, "coins_max_id", None),
            getattr(self, "fails_label_id", None),
            getattr(self, "profit_id", None),
            getattr(self, "sim_days_label_id", None),
            getattr(self, "lbl_setting_title_id", None),
        ]
        for it in text_primary_items:
            if it:
                with contextlib.suppress(Exception):
                    self.canvas.itemconfig(it, fill=palette["text_primary"])

        text_sec_items = [
            getattr(self, "hotkey_label_id", None),
            getattr(self, "companion_hotkey_label_id", None),
            getattr(self, "strategy_desc_id", None),
            getattr(self, "lbl_setting_target_id", None),
            getattr(self, "lbl_setting_ticket_id", None),
            getattr(self, "lbl_setting_companion_hotkey_id", None),
            getattr(self, "lbl_setting_opacity_id", None),
        ]
        for it in text_sec_items:
            if it:
                with contextlib.suppress(Exception):
                    self.canvas.itemconfig(it, fill=palette["text_secondary"])

        if getattr(self, "status_id", None):
            with contextlib.suppress(Exception):
                self._update_status_chip()

        if getattr(self, "log_canvas_text_id", None):
            with contextlib.suppress(Exception):
                self.canvas.itemconfig(self.log_canvas_text_id, fill=palette["log_fg"])

        if getattr(self, "log_text", None):
            with contextlib.suppress(Exception):
                self.log_text.configure(bg=palette["log_bg"], fg=palette["log_fg"])

        for w in (
            list(getattr(self, "_style_canvas_widgets", []))
            + list(getattr(self, "_mod_canvas_widgets", []))
            + list(getattr(self, "_settings_canvas_widgets", []))
            + [getattr(self, "pill_main_tabs", None)]
        ):
            if hasattr(w, "set_theme"):
                if isinstance(w, CanvasHeaderLabel):
                    w.set_theme(palette["header_fill"])
                elif isinstance(w, (CanvasCheckbutton, CanvasSegmentedPill, SegmentProxy)):
                    w.set_theme(palette["name"])

        if not self.show_bg:
            self.original_bg = Image.new("RGB", (480, 850), color=palette["bg_plain_hex"])

        w = (
            self.last_w
            if (getattr(self, "last_w", 0) and self.last_w > 50)
            else (self.winfo_width() if self.winfo_width() > 50 else 480)
        )
        h = (
            self.last_h
            if (getattr(self, "last_h", 0) and self.last_h > 50)
            else (self.winfo_height() if self.winfo_height() > 50 else 850)
        )
        if hasattr(self, "draw_ui"):
            self.draw_ui(w, h)

    def _get_bg_var_value(self) -> int:
        if self.show_bg and 0 <= self.bg_index < len(self.bg_candidates):
            return self.bg_index
        return -1

    def set_theme_mode(self, mode: str):
        if mode in ("system", "light", "dark"):
            self.theme_mode = mode
            if hasattr(self, "theme_var"):
                self.theme_var.set(mode)
            self.apply_theme()
            w = self.last_w if (getattr(self, "last_w", 0) and self.last_w > 50) else self.winfo_width()
            h = self.last_h if (getattr(self, "last_h", 0) and self.last_h > 50) else self.winfo_height()
            if hasattr(self, "draw_ui") and w > 50 and h > 50:
                self.draw_ui(w, h)
            self._update_combo_bg_values()
            self.save_settings()

    def select_theme(self, mode: str):
        self.set_theme_mode(mode)

    def select_theme_background(self, mode: str):
        self.set_theme_mode(mode)
        self.select_background(-1)

    def select_background(self, idx: int):
        self.bg_index = idx
        if hasattr(self, "bg_var"):
            self.bg_var.set(idx)
        if idx < 0:
            self.show_bg = False
            self._load_current_bg()
            self.apply_theme()
        else:
            self.show_bg = True
            self._load_current_bg()
            w = self.last_w if self.last_w else self.winfo_width()
            h = self.last_h if self.last_h else self.winfo_height()
            self.draw_ui(w, h)
        self._update_combo_bg_values()
        self.save_settings()

    def set_field_box_opacity(self, opacity: int, save: bool = True):
        self.field_box_opacity = max(0, min(100, int(opacity)))
        if hasattr(self, "opacity_var"):
            with contextlib.suppress(Exception):
                self.opacity_var.set(self.field_box_opacity)
        if hasattr(self, "scale_setting_opacity") and not getattr(self, "_in_opacity_callback", False):
            with contextlib.suppress(Exception):
                curr = int(float(self.scale_setting_opacity.get()))
                if abs(curr - self.field_box_opacity) >= 1:
                    self.scale_setting_opacity.set(self.field_box_opacity)
        if hasattr(self, "lbl_setting_opacity_val"):
            with contextlib.suppress(Exception):
                self.lbl_setting_opacity_val.configure(text=f"{self.field_box_opacity}%")
        w = (
            self.last_w
            if (self.last_w and self.last_w > 50)
            else (self.winfo_width() if self.winfo_width() > 50 else 480)
        )
        h = (
            self.last_h
            if (self.last_h and self.last_h > 50)
            else (self.winfo_height() if self.winfo_height() > 50 else 850)
        )
        self.draw_ui(w, h)
        if save:
            self.save_settings()

    def _on_opacity_scale_change(self, val):
        self._in_opacity_callback = True
        try:
            v = int(float(val))
        except (ValueError, TypeError):
            v = 80
        if hasattr(self, "lbl_setting_opacity_val"):
            with contextlib.suppress(Exception):
                self.lbl_setting_opacity_val.configure(text=f"{v}%")
        try:
            self.set_field_box_opacity(v, save=False)
        finally:
            self._in_opacity_callback = False

    def _on_opacity_scale_release(self, event=None):
        self.save_settings()

    def _on_setting_font_change(self, event=None):
        idx = self.combo_setting_font.current()
        if hasattr(self, "_font_keys") and 0 <= idx < len(self._font_keys):
            new_fam = self._font_keys[idx]
            self.apply_font_settings(font_family=new_fam)

    def _on_font_scale_change(self, val):
        try:
            scale_val = int(float(val))
        except (ValueError, TypeError):
            scale_val = 100
        if hasattr(self, "lbl_setting_font_scale_val"):
            with contextlib.suppress(Exception):
                self.lbl_setting_font_scale_val.configure(text=f"{scale_val}%")

    def _on_font_scale_release(self, event=None):
        try:
            scale_val = int(float(self.scale_setting_font.get()))
        except (ValueError, TypeError):
            scale_val = 100
        self.apply_font_settings(font_scale=scale_val)

    def toggle_log_console(self):
        self.show_log = not self.show_log
        if hasattr(self, "var_show_log"):
            self.var_show_log.set(self.show_log)
        w = self.last_w if self.last_w else self.winfo_width()
        h = self.last_h if self.last_h else self.winfo_height()
        if not self.is_two_col_active(w):
            try:
                screen_h = self.winfo_screenheight()
            except Exception:  # noqa: BLE001
                screen_h = 1080
            if self.show_log:
                target_h = min(980, max(700, screen_h - 80))
                if h < target_h:
                    h = target_h
                    self.last_h = h
                    with contextlib.suppress(Exception):
                        self.geometry(f"{w}x{h}")
            else:
                if h >= 950:
                    h = 850
                    self.last_h = h
                    with contextlib.suppress(Exception):
                        self.geometry(f"{w}x{h}")
        self.draw_ui(w, h)
        self.save_settings()

    def _update_combo_bg_values(self):
        if not hasattr(self, "combo_bg"):
            return
        bg_names = [
            localization.tr("theme_system", self.current_lang),
            localization.tr("theme_light", self.current_lang),
            localization.tr("theme_dark", self.current_lang),
        ]
        for i, cand in enumerate(self.bg_candidates):
            bg_label = (
                "Minato Aqua"
                if cand.stem.lower() in ("default", "minato_aqua")
                else cand.stem.replace("_", " ").title()
            )
            bg_names.append(f"{i + 1}. {bg_label}")
        self.combo_bg.configure(values=bg_names)
        if self.show_bg and 0 <= self.bg_index < len(self.bg_candidates):
            current_sel = 3 + self.bg_index
        elif self.theme_mode == "light":
            current_sel = 1
        elif self.theme_mode == "dark":
            current_sel = 2
        else:
            current_sel = 0
        if 0 <= current_sel < len(bg_names):
            self.combo_bg.current(current_sel)

    def on_bg_combo_change(self, event=None):
        idx = self.combo_bg.current()
        if idx == 0:
            self.select_theme_background("system")
        elif idx == 1:
            self.select_theme_background("light")
        elif idx == 2:
            self.select_theme_background("dark")
        elif idx >= 3:
            self.select_background(idx - 3)

    def toggle_bg(self):
        if not self.show_bg:
            if self.theme_mode == "system":
                self.select_theme_background("light")
            elif self.theme_mode == "light":
                self.select_theme_background("dark")
            elif self.theme_mode == "dark":
                if self.bg_candidates:
                    self.select_background(0)
                else:
                    self.select_theme_background("system")
        else:
            if self.bg_index + 1 < len(self.bg_candidates):
                self.select_background(self.bg_index + 1)
            else:
                self.select_theme_background("system")
        self.save_settings()

    def select_language(self, lang_code: str):
        self.current_lang = lang_code
        self.lang_var.set(lang_code)
        if self.current_lang in self.lang_keys:
            idx = self.lang_keys.index(self.current_lang)
            self.combo_lang.current(idx)
        localization.set_lang(self.current_lang)
        self.refresh_texts()
        self.save_settings()

    def _set_items_visible(self, items: list, visible: bool):
        state = "normal" if visible else "hidden"
        for item in items:
            self.canvas.itemconfigure(item, state=state)

    def switch_tab(self, tab: str):
        if tab not in ("bot", "sim", "settings"):
            return
        self.current_tab = tab
        if hasattr(self, "pill_main_tabs"):
            self.pill_main_tabs.set_selected(tab)
        self.refresh_texts()
        w = self.last_w if self.last_w else 480
        h = self.last_h if self.last_h else 850
        self.draw_ui(w, h)

    def _safe_open_path(self, path: Path):
        try:
            path = Path(path)
            if path.exists():
                if not path.is_file():
                    path.mkdir(parents=True, exist_ok=True)
            else:
                if path.suffix:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.touch(exist_ok=True)
                else:
                    path.mkdir(parents=True, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(path)
            else:
                import subprocess

                subprocess.run(["xdg-open", str(path)], check=False)
        except Exception as e:  # noqa: BLE001
            print(f"[Warning] Unable to open path {path}: {e}")

    def _setup_menus(self):
        # File Menu
        self.file_menu.delete(0, "end")
        self.file_menu.add_command(
            label=localization.tr("menu_reset_stats", self.current_lang),
            command=self.menu_reset_stats,
        )
        self.file_menu.add_separator()

        # Open Folders Submenu
        self.open_folders_menu.delete(0, "end")
        self.open_folders_menu.add_command(
            label=localization.tr("menu_open_config_dir", self.current_lang),
            command=lambda: self._safe_open_path(auto_bot.APP_DIR),
        )
        self.open_folders_menu.add_command(
            label=localization.tr("menu_open_logs_dir", self.current_lang),
            command=lambda: self._safe_open_path(auto_bot.LOGS_DIR),
        )
        self.open_folders_menu.add_command(
            label=localization.tr("menu_open_bg_dir", self.current_lang),
            command=lambda: self._safe_open_path(
                auto_bot.BACKGROUNDS_DIR if auto_bot.BACKGROUNDS_DIR.exists() else auto_bot.APP_DIR
            ),
        )
        self.open_folders_menu.add_command(
            label=localization.tr("menu_open_debug_dir", self.current_lang),
            command=self._open_debug_dir,
        )
        self.file_menu.add_cascade(
            label=localization.tr("menu_open_folders", self.current_lang),
            menu=self.open_folders_menu,
        )
        self.file_menu.add_separator()
        self.file_menu.add_command(
            label=localization.tr("menu_exit", self.current_lang),
            command=self.destroy,
        )

        # Logs Menu (Dedicated top-level menu)
        self.logs_menu.delete(0, "end")
        self.logs_menu.add_command(
            label=localization.tr("menu_save_logs", self.current_lang),
            command=self.save_logs_to_file,
        )
        self.logs_menu.add_command(
            label=localization.tr("menu_clear_logs", self.current_lang),
            command=self.clear_logs,
        )
        self.logs_menu.add_separator()
        self.logs_menu.add_command(
            label=localization.tr("menu_clean_old_logs", self.current_lang),
            command=self.menu_clean_old_logs,
        )
        self.logs_menu.add_command(
            label=localization.tr("menu_open_logs_dir", self.current_lang),
            command=lambda: self._safe_open_path(auto_bot.LOGS_DIR),
        )
        self.logs_menu.add_command(
            label=localization.tr("menu_open_debug_log", self.current_lang),
            command=self.open_debug_log,
        )
        self.logs_menu.add_separator()
        self.logs_menu.add_checkbutton(
            label=f"    {localization.tr('menu_toggle_log', self.current_lang)} (Ctrl+L)",
            variable=self.var_show_log,
            command=self.toggle_log_console,
        )
        self.logs_menu.add_checkbutton(
            label=f"    {localization.tr('menu_enable_debug_log', self.current_lang)}",
            variable=self.var_debug_logging,
            command=self.on_debug_logging_toggle,
        )

        # Background & Theme Menu (Top-level in menubar)
        self.bg_menu.delete(0, "end")
        self.bg_menu.add_radiobutton(
            label=f"    {localization.tr('theme_system', self.current_lang)}",
            variable=self.theme_var,
            value="system",
            command=lambda: self.select_theme("system"),
        )
        self.bg_menu.add_radiobutton(
            label=f"    {localization.tr('theme_light', self.current_lang)}",
            variable=self.theme_var,
            value="light",
            command=lambda: self.select_theme("light"),
        )
        self.bg_menu.add_radiobutton(
            label=f"    {localization.tr('theme_dark', self.current_lang)}",
            variable=self.theme_var,
            value="dark",
            command=lambda: self.select_theme("dark"),
        )
        self.bg_menu.add_separator()
        self.bg_menu.add_radiobutton(
            label=f"    {localization.tr('menu_bg_disabled', self.current_lang)}",
            variable=self.bg_var,
            value=-1,
            command=lambda: self.select_background(-1),
        )
        if self.bg_candidates:
            for i, cand in enumerate(self.bg_candidates):
                label_text = (
                    "Minato Aqua"
                    if cand.stem.lower() in ("default", "minato_aqua")
                    else cand.stem.replace("_", " ").title()
                )
                self.bg_menu.add_radiobutton(
                    label=f"    {i + 1}. {label_text}",
                    variable=self.bg_var,
                    value=i,
                    command=lambda idx=i: self.select_background(idx),
                )

        # Field Box Opacity Submenu
        self.opacity_menu = ModernMenu(self.bg_menu, tearoff=0)
        self.opacity_var = tk.IntVar(value=self.field_box_opacity)
        presets = [
            (100, localization.tr("opacity_100", self.current_lang)),
            (85, localization.tr("opacity_85", self.current_lang)),
            (70, localization.tr("opacity_70", self.current_lang)),
            (50, localization.tr("opacity_50", self.current_lang)),
            (30, localization.tr("opacity_30", self.current_lang)),
            (0, localization.tr("opacity_0", self.current_lang)),
        ]
        for val, label in presets:
            self.opacity_menu.add_radiobutton(
                label=f"    {label}",
                variable=self.opacity_var,
                value=val,
                command=lambda v=val: self.set_field_box_opacity(v),
            )
        self.bg_menu.add_separator()
        self.bg_menu.add_cascade(
            label=localization.tr("menu_field_box_opacity", self.current_lang),
            menu=self.opacity_menu,
        )

        # Window Layout Submenu
        self.layout_menu.delete(0, "end")
        if not hasattr(self, "layout_var"):
            self.layout_var = tk.StringVar(value=getattr(self, "layout_mode", "adaptive"))
        else:
            self.layout_var.set(getattr(self, "layout_mode", "adaptive"))
        layout_presets = [
            ("adaptive", localization.tr("layout_adaptive", self.current_lang)),
            ("single", localization.tr("layout_single", self.current_lang)),
            ("two_col", localization.tr("layout_two_col", self.current_lang)),
        ]
        for val, label in layout_presets:
            self.layout_menu.add_radiobutton(
                label=f"    {label}",
                variable=self.layout_var,
                value=val,
                command=lambda v=val: self.set_layout_mode(v),
            )

        # Language Menu (Top-level in menubar)
        self.lang_menu.delete(0, "end")
        available_langs = localization.load_external_locales()
        for code, name in available_langs:
            self.lang_menu.add_radiobutton(
                label=f"    {name}",
                variable=self.lang_var,
                value=code,
                command=lambda c=code: self.select_language(c),
            )

        # Settings Menu (Top-level in menubar)
        self.settings_menu.delete(0, "end")
        self.settings_menu.add_command(
            label=localization.tr("menu_open_settings", self.current_lang),
            command=self.open_settings_dialog,
        )
        self.settings_menu.add_separator()
        self.settings_menu.add_command(
            label=localization.tr("menu_reset_defaults", self.current_lang),
            command=self.restore_default_settings,
        )

        # Simulation Menu
        self.sim_menu.delete(0, "end")
        self.sim_menu.add_command(
            label=localization.tr("menu_run_sim", self.current_lang),
            command=self.start_simulation,
        )
        self.sim_menu.add_command(
            label=localization.tr("menu_compare_all", self.current_lang),
            command=self.start_full_benchmark,
        )
        self.sim_menu.add_separator()
        self.sim_menu.add_command(
            label=localization.tr("menu_export_csv", self.current_lang),
            command=self.export_benchmark_csv,
        )
        self.sim_menu.add_command(
            label=localization.tr("menu_export_json", self.current_lang),
            command=self.export_benchmark_json,
        )
        self.sim_menu.add_separator()
        self.sim_menu.add_command(
            label=localization.tr("menu_clear_logs", self.current_lang),
            command=self.clear_logs,
        )

        # Help Menu
        self.help_menu.delete(0, "end")
        self.help_menu.add_command(
            label=localization.tr("menu_rules_guide", self.current_lang),
            command=self.show_help_rules,
        )
        self.help_menu.add_command(
            label=localization.tr("menu_strategy_guide", self.current_lang),
            command=self.show_help_strategies,
        )
        self.help_menu.add_separator()
        self.help_menu.add_command(
            label=localization.tr("menu_online_docs", self.current_lang),
            command=lambda: webbrowser.open("https://github.com/xAkai97/Hololive-Dreams-Auto-High-Low#readme"),
        )
        self.help_menu.add_separator()
        self.help_menu.add_command(
            label=localization.tr("menu_about", self.current_lang),
            command=self.show_help_about,
        )

        # Update top cascade headers (0-indexed)
        self.menubar.entryconfig(0, label=localization.tr("menu_file", self.current_lang))
        self.menubar.entryconfig(1, label=localization.tr("menu_logs", self.current_lang))
        self.menubar.entryconfig(2, label=localization.tr("menu_settings", self.current_lang))
        self.menubar.entryconfig(3, label=localization.tr("menu_layout_header", self.current_lang))
        self.menubar.entryconfig(4, label=localization.tr("menu_background", self.current_lang))
        self.menubar.entryconfig(5, label=localization.tr("menu_language", self.current_lang))
        self.menubar.entryconfig(6, label=localization.tr("menu_help", self.current_lang))

        if hasattr(self, "menu_buttons"):
            self.menu_buttons["file"].configure(text=localization.tr("menu_file", self.current_lang))
            self.menu_buttons["logs"].configure(text=localization.tr("menu_logs", self.current_lang))
            self.menu_buttons["settings"].configure(text=localization.tr("menu_settings", self.current_lang))
            if "layout" in self.menu_buttons:
                self.menu_buttons["layout"].configure(text=localization.tr("menu_layout_header", self.current_lang))
            self.menu_buttons["bg"].configure(text=localization.tr("menu_background", self.current_lang))
            self.menu_buttons["lang"].configure(text=localization.tr("menu_language", self.current_lang))
            self.menu_buttons["help"].configure(text=localization.tr("menu_help", self.current_lang))
        self._update_layout_toggle_btn()

    def _on_menu_button_click(self, key: str):
        if getattr(self, "_active_menu_key", None) == key and ModernMenu._active_popups:
            ModernMenu.close_all()
            self._active_menu_key = None
            return
        self._open_menu(key)

    def _open_menu(self, key: str):
        btn = getattr(self, "menu_buttons", {}).get(key)
        menu = getattr(self, "menu_targets", {}).get(key)
        if btn and menu:
            with contextlib.suppress(Exception):
                x = btn.winfo_rootx()
                y = btn.winfo_rooty() + btn.winfo_height()
                menu.post(x, y)
            self._active_menu_key = key

    def _on_menu_button_enter(self, key: str):
        btn = getattr(self, "menu_buttons", {}).get(key)
        if btn:
            is_dark = self.theme_palette.get("is_dark", True)
            hover_bg = "#27272A" if is_dark else "#E2E8F0"
            btn.configure(bg=hover_bg)
            if ModernMenu._active_popups and getattr(self, "_active_menu_key", None) != key:
                self._open_menu(key)

    def _on_menu_button_leave(self, key: str):
        btn = getattr(self, "menu_buttons", {}).get(key)
        if btn:
            is_dark = self.theme_palette.get("is_dark", True)
            normal_bg = "#18181B" if is_dark else "#F8FAFC"
            btn.configure(bg=normal_bg)

    def _open_debug_dir(self):
        self._safe_open_path(auto_bot.DEBUG_DIR)

    def clear_logs(self):
        self.sys_redirector.clear()
        with contextlib.suppress(Exception):
            log_file = auto_bot.APP_DIR / "log.txt"
            if log_file.exists():
                log_file.write_text("", encoding="utf-8")
            debug_file = auto_bot.DEBUG_LOG_FILE
            if debug_file.exists():
                debug_file.write_text("", encoding="utf-8")

    def show_help_rules(self):
        ui_show_help_rules(self)

    def show_help_strategies(self):
        ui_show_help_strategies(self, len(STRATEGY_KEYS))

    def show_help_about(self):
        ui_show_help_about(self, len(STRATEGY_KEYS))

    def menu_reset_stats(self):
        if self.is_running:
            return
        confirm = messagebox.askyesno(
            localization.tr("menu_reset_stats", self.current_lang),
            localization.tr("stats_reset_confirm", self.current_lang),
        )
        if not confirm:
            return
        self.current_coins = 0
        self.current_fails = 0
        self.current_profit = 0
        self.save_settings(rounds=0)
        self.update_stats_display()
        print(localization.tr("stats_reset_done", self.current_lang))

    def open_settings_dialog(self):
        """Open an interactive popup dialog for configuring global settings."""
        ui_open_settings_dialog(self)

    def open_custom_parametric_dialog(self):
        """Open an interactive popup dialog for fine-tuning custom strategy parameters."""
        ui_open_custom_parametric_dialog(self)

    def menu_clean_old_logs(self):
        count, freed_mb = clean_old_logs(
            max_days=self.log_retention_days,
            max_size_mb=self.log_max_size_mb,
            lang=self.current_lang,
        )
        msg = (
            localization.tr("log_cleanup_done", self.current_lang, count=count, size_mb=freed_mb)
            if count > 0
            else localization.tr("log_cleanup_none", self.current_lang)
        )
        if hasattr(self, "append_log_text"):
            self.append_log_text(f"{msg}\n")
        print(msg)

    def save_user_settings(self):
        try:
            self.target_limit = max(1000, min(50000, int(self.entry_setting_target.get().strip())))
            self.ticket_cost = max(0, min(1000, int(self.entry_setting_ticket.get().strip())))
            strat_idx = (
                STRATEGY_KEYS.index(self.active_mode)
                if (hasattr(self, "active_mode") and self.active_mode in STRATEGY_KEYS)
                else (self.combo_strategy.current() if 0 <= self.combo_strategy.current() < len(STRATEGY_KEYS) else 0)
            )

            user_settings = {
                "language": self.current_lang,
                "hotkey": self.current_hotkey,
                "hotkey_companion": self.current_companion_hotkey,
                "scan_mode": bool(self.var_scan_mode.get()),
                "background_index": self.bg_index,
                "strategy_key": self.active_mode,
                "strategy_index": strat_idx,
                "play_style": getattr(self, "play_style", "default"),
                "target_limit": self.target_limit,
                "ticket_cost": self.ticket_cost,
                "log_retention_days": self.log_retention_days,
                "log_max_size_mb": self.log_max_size_mb,
                "opp_a2": bool(self.var_opp_a2.get()),
                "opp_3k": bool(self.var_opp_3k.get()),
                "opp_4q": bool(self.var_opp_4q.get()),
                "opp_5j": bool(self.var_opp_5j.get()),
                "opp_610": bool(self.var_opp_610.get()),
                "opp_79": bool(self.var_opp_79.get()),
                "opp_8": bool(self.var_opp_8.get()),
                "modifiers_expanded": getattr(self, "modifiers_expanded", True),
                "mod_cat_cards_expanded": getattr(self, "cat_cards_expanded", True),
                "mod_cat_bail_expanded": getattr(self, "cat_bail_expanded", True),
                "mod_cat_prog_expanded": getattr(self, "cat_prog_expanded", True),
                "mod_fast_build": bool(self.var_mod_fast_build.get()),
                "mod_drop_78": bool(self.var_mod_drop_78.get()),
                "mod_drop_6789": bool(self.var_mod_drop_6789.get()),
                "mod_drop_8": bool(self.var_mod_drop_8.get()),
                "mod_free_roll": bool(self.var_mod_free_roll.get()),
                "mod_sprint_floor": bool(self.var_mod_sprint_floor.get()),
                "mod_mega_sprint": bool(self.var_mod_mega_sprint.get()),
                "mod_force_19900": bool(self.var_mod_force_19900.get()),
                "mod_hunt_14k": bool(self.var_mod_hunt_14k.get()),
                "hunt_14k_attempts": getattr(self, "hunt_14k_attempts", 0),
                "debug_logging": bool(self.var_debug_logging.get()),
                "param_min_win_rate": self.param_min_win_rate,
                "param_cushion_target": self.param_cushion_target,
                "param_sprint_target": self.param_sprint_target,
                "param_max_doubles": self.param_max_doubles,
                "param_drop_seven_eight": self.param_drop_seven_eight,
                "field_box_opacity": self.field_box_opacity,
                "show_log": self.show_log,
                "theme_mode": self.theme_mode,
                "layout_mode": getattr(self, "layout_mode", "adaptive"),
                "custom_font_family": getattr(self, "custom_font_family", "auto"),
                "font_scale": getattr(self, "font_scale", 100),
                "settlement_recovery_mode": self.settlement_recovery_mode,
                "settlement_ocr_timeout": self.settlement_ocr_timeout,
            }
            if self.is_running:
                auto_bot.save_settings_only(**user_settings)
            else:
                auto_bot.save_daily_data(self.current_coins, self.current_fails, None, **user_settings)
            auto_bot.TARGET_LIMIT = self.target_limit
            self.current_profit = self.current_coins - (self.current_fails * self.ticket_cost)
            self.update_stats_display()
            self.canvas.itemconfig(self.coins_max_id, text=f"/ {self.target_limit}")
            count, freed_mb = clean_old_logs(
                max_days=self.log_retention_days,
                max_size_mb=self.log_max_size_mb,
                lang=self.current_lang,
            )
            if count > 0 and hasattr(self, "append_log_text"):
                self.append_log_text(
                    f"{localization.tr('log_cleanup_done', self.current_lang, count=count, size_mb=freed_mb)}\n"
                )
            self.canvas.itemconfig(
                self.settings_feedback_id,
                text=localization.tr("settings_saved_msg", self.current_lang),
            )
            if hasattr(self, "_feedback_timer_id") and self._feedback_timer_id:
                with contextlib.suppress(Exception):
                    self.after_cancel(self._feedback_timer_id)
            self._feedback_timer_id = self.after(
                3000,
                lambda: (
                    self.canvas.itemconfig(self.settings_feedback_id, text="")
                    if not getattr(self, "_is_destroyed", False)
                    else None
                ),
            )
            print(f"[Settings] {localization.tr('settings_saved_msg', self.current_lang)}")
        except Exception as e:  # noqa: BLE001
            messagebox.showerror(
                localization.tr("settings_error_title", self.current_lang),
                localization.tr("settings_invalid_val", self.current_lang, error=e),
            )

    def restore_default_settings(self):
        self.entry_setting_target.delete(0, "end")
        self.entry_setting_target.insert(0, "20000")
        self.entry_setting_ticket.delete(0, "end")
        self.entry_setting_ticket.insert(0, "50")
        self.log_retention_days = 14
        self.log_max_size_mb = 20
        self.settlement_recovery_mode = "auto"
        self.settlement_ocr_timeout = 8.0
        self.theme_mode = "system"
        if hasattr(self, "theme_var"):
            self.theme_var.set("system")
        self.layout_mode = "adaptive"
        if hasattr(self, "layout_var"):
            self.layout_var.set("adaptive")
        if hasattr(self, "combo_setting_layout"):
            self.combo_setting_layout.current(0)
        self.apply_theme()
        self.custom_font_family = "auto"
        self.font_scale = 100
        if hasattr(self, "combo_setting_font"):
            self.combo_setting_font.current(0)
        if hasattr(self, "scale_setting_font"):
            self.scale_setting_font.set(100)
        if hasattr(self, "lbl_setting_font_scale_val"):
            self.lbl_setting_font_scale_val.configure(text="100%")
        self.font_family = self.get_effective_font_family()
        self._apply_locale_fonts()
        self.active_mode = "balanced"
        if "balanced" in STRATEGY_KEYS:
            self.combo_strategy.current(STRATEGY_KEYS.index("balanced"))
        self.play_style = "default"
        if hasattr(self, "var_style_aggressive"):
            self.var_style_aggressive.set(False)
            self.var_style_default.set(True)
            self.var_style_conservative.set(False)
        self.update_strategy_description()
        self.var_opp_a2.set(True)
        self.var_opp_3k.set(False)
        self.var_opp_4q.set(False)
        self.var_opp_5j.set(False)
        self.var_opp_610.set(False)
        self.var_opp_79.set(False)
        self.var_opp_8.set(False)
        self.var_mod_fast_build.set(False)
        self.var_mod_drop_78.set(False)
        self.var_mod_drop_6789.set(False)
        self.var_mod_drop_8.set(False)
        self.var_mod_free_roll.set(False)
        self.var_mod_sprint_floor.set(False)
        self.var_mod_mega_sprint.set(False)
        self.var_mod_force_19900.set(False)
        self.var_mod_hunt_14k.set(False)
        self.mod_force_19900 = False
        self.mod_hunt_14k = False
        self.hunt_14k_attempts = 0
        self.var_debug_logging.set(False)
        self.debug_logging = False
        auto_bot._debug_logging_enabled = False
        self.show_log = False
        self.var_show_log.set(False)
        self.refresh_modifiers_ui()
        self.param_min_win_rate = 60
        self.param_cushion_target = 19800
        self.param_sprint_target = 10000
        self.param_max_doubles = 10
        self.param_drop_seven_eight = False
        self.field_box_opacity = 30
        if hasattr(self, "scale_setting_opacity"):
            self.scale_setting_opacity.set(30)
        if hasattr(self, "lbl_setting_opacity_val"):
            self.lbl_setting_opacity_val.configure(text="30%")
        if hasattr(self, "opacity_var"):
            self.opacity_var.set(30)
        self.select_background(-1)
        self.save_user_settings()

    def _set_sim_buttons_state(self, state: str):
        with contextlib.suppress(Exception):
            self.btn_sim_run.configure(state=state)
            self.btn_sim_compare.configure(state=state)
            self.btn_simulate.configure(state=state)

    def start_full_benchmark(self):
        if self.is_running or self.is_simulating:
            return
        try:
            days = max(10, min(10000, int(self.spin_sim_days.get().strip())))
        except (ValueError, AttributeError):
            days = 100

        params = {
            "days": days,
            "target_limit": int(self.target_limit),
            "opp_a2": bool(self.var_opp_a2.get()),
            "opp_3k": bool(self.var_opp_3k.get()),
            "opp_4q": bool(self.var_opp_4q.get()),
            "opp_5j": bool(self.var_opp_5j.get()),
            "opp_610": bool(self.var_opp_610.get()),
            "opp_79": bool(self.var_opp_79.get()),
            "opp_8": bool(self.var_opp_8.get()),
            "mod_fast_build": bool(self.var_mod_fast_build.get()),
            "mod_drop_78": bool(self.var_mod_drop_78.get()),
            "mod_drop_6789": bool(self.var_mod_drop_6789.get()),
            "mod_drop_8": bool(self.var_mod_drop_8.get()),
            "mod_free_roll": bool(self.var_mod_free_roll.get()),
            "mod_sprint_floor": bool(self.var_mod_sprint_floor.get()),
            "mod_mega_sprint": bool(self.var_mod_mega_sprint.get()),
            "mod_force_19900": bool(self.var_mod_force_19900.get()),
            "mod_hunt_14k": bool(self.var_mod_hunt_14k.get()),
            "hunt_14k_attempts": int(getattr(self, "hunt_14k_attempts", 0)),
            "cushion_target": int(self.param_cushion_target),
            "play_style": getattr(self, "play_style", "default"),
        }
        self.is_simulating = True
        self._set_sim_buttons_state("disabled")
        threading.Thread(target=self._full_benchmark_worker, args=(params,), daemon=True).start()

    def _full_benchmark_worker(self, params: dict):
        try:
            import simulation

            sim = simulation.HighLowSimulator(
                num_decks=1,
                tie_loses=False,
                opp_a2=params["opp_a2"],
                opp_3k=params["opp_3k"],
                opp_4q=params["opp_4q"],
                opp_5j=params["opp_5j"],
                opp_610=params["opp_610"],
                opp_79=params["opp_79"],
                opp_8=params["opp_8"],
                mod_fast_build=params["mod_fast_build"],
                mod_drop_78=params["mod_drop_78"],
                mod_drop_6789=params["mod_drop_6789"],
                mod_drop_8=params["mod_drop_8"],
                mod_free_roll=params["mod_free_roll"],
                mod_sprint_floor=params["mod_sprint_floor"],
                mod_mega_sprint=params["mod_mega_sprint"],
                mod_force_19900=params["mod_force_19900"],
                mod_hunt_14k=params["mod_hunt_14k"],
                hunt_14k_attempts=params["hunt_14k_attempts"],
                cushion_target=params["cushion_target"],
            )
            days = params["days"]
            target_limit = params["target_limit"]
            play_style = params.get("play_style", "default")
            strat_kwargs = {"play_style": play_style} if play_style != "default" else None

            print(f"\n[Benchmark] Comparing all {len(STRATEGY_KEYS)} strategies ({days} days each)...")
            results = sim.run_comparison(days=days, target_limit=target_limit, strategy_kwargs=strat_kwargs)
            bench_results = [
                {
                    "Strategy": r.strategy_name,
                    "Days": r.days,
                    "MeanCoins": r.mean_coins,
                    "StdCoins": r.std_coins,
                    "MeanFails": r.mean_fails,
                    "HitCapPct": r.pct_hit_cap,
                    "Overflow30kPct": r.pct_overflow_30k,
                    "Overflow40kPct": r.pct_overflow_40k,
                    "MaxCoins": r.max_coins,
                }
                for r in results
            ]

            print(f"\n{'=' * 56}")
            print(f"📊 Strategy Benchmark Comparison ({days} Days Each)")
            print(f"{'=' * 56}")
            print(f"{'Rank':<5} {'Strategy':<26} {'Avg Coins':>11} {'Cap%':>7}")
            print(f"{'-' * 56}")
            sorted_res = sorted(bench_results, key=lambda x: x["MeanCoins"], reverse=True)
            for rank, r in enumerate(sorted_res, 1):
                clean_name = re.sub(r"^[^\w\s]+\s*", "", r["Strategy"])
                print(f"#{rank:<4} {clean_name[:25]:<26} {r['MeanCoins']:>11,.0f} {r['HitCapPct']:>6.1f}%")
            print(f"{'=' * 56}\n")

            def _show_results():
                self.last_benchmark_results = bench_results
                self.show_benchmark_results_dialog(self.last_benchmark_results)

            self.ui_queue.put(("callback", _show_results))
        except Exception as e:  # noqa: BLE001
            print(f"[Benchmark Error] {e}")
        finally:
            self.is_simulating = False
            self.ui_queue.put(("callback", lambda: self._set_sim_buttons_state("normal")))

    def show_benchmark_results_dialog(self, results):
        """Display comparative benchmark results in a clean, human-friendly GUI table window."""
        ui_show_benchmark_results_dialog(self, results)

    def export_benchmark_csv(self):
        ui_export_benchmark_csv(self, self.last_benchmark_results)

    def export_benchmark_json(self):
        ui_export_benchmark_json(self, self.last_benchmark_results)

    def on_strategy_change(self, event=None):
        idx = self.combo_strategy.current()
        if isinstance(idx, int) and 0 <= idx < len(STRATEGY_KEYS):
            self.active_mode = STRATEGY_KEYS[idx]
        self.update_strategy_description()
        self.save_settings()
        w = self.last_w if self.last_w else self.winfo_width()
        h = self.last_h if self.last_h else self.winfo_height()
        if self.is_two_col_active(w):
            h = self.get_adaptive_two_col_height()
            self.last_h = h
            with contextlib.suppress(Exception):
                self.geometry(f"{w}x{h}")
        self.draw_ui(w, h)

    def apply_strategy_preset(self, key: str):
        if self.is_running:
            return
        if key in STRATEGY_KEYS:
            idx = STRATEGY_KEYS.index(key)
            self.combo_strategy.current(idx)
            self.active_mode = key
            self.update_strategy_description()
            self.save_settings()
            w = self.last_w if self.last_w else self.winfo_width()
            h = self.last_h if self.last_h else self.winfo_height()
            if self.is_two_col_active(w):
                h = self.get_adaptive_two_col_height()
                self.last_h = h
                with contextlib.suppress(Exception):
                    self.geometry(f"{w}x{h}")
            self.draw_ui(w, h)

    def _update_preset_styles(self):
        pass

    def on_play_style_toggle(self, style: str):
        if style not in ("aggressive", "default", "conservative"):
            style = "default"
        var_map = {
            "aggressive": self.var_style_aggressive,
            "default": self.var_style_default,
            "conservative": self.var_style_conservative,
        }
        # If untoggling the currently active style, fall back to default
        if self.play_style == style and not bool(var_map[style].get()):
            self.play_style = "default"
        else:
            self.play_style = style

        self.var_style_aggressive.set(self.play_style == "aggressive")
        self.var_style_default.set(self.play_style == "default")
        self.var_style_conservative.set(self.play_style == "conservative")
        if hasattr(self, "pill_play_style"):
            self.pill_play_style.set_selected(self.play_style)

        self.update_strategy_description()
        self.save_settings()
        if self.is_running:
            style_display = localization.tr(f"chk_style_{self.play_style}", self.current_lang)
            print(f"\n{localization.tr('log_play_style_changed', self.current_lang, style=style_display)}\n")

    def _sync_modifier_states(self):
        fast_build = bool(self.var_mod_fast_build.get())
        drop_6789 = bool(self.var_mod_drop_6789.get())
        drop_78 = bool(self.var_mod_drop_78.get())
        drop_8 = bool(self.var_mod_drop_8.get())

        opp_610 = bool(self.var_opp_610.get())
        opp_79 = bool(self.var_opp_79.get())
        opp_8 = bool(self.var_opp_8.get())

        sprint_floor = bool(self.var_mod_sprint_floor.get())
        mega_sprint = bool(self.var_mod_mega_sprint.get())
        hunt_14k = bool(self.var_mod_hunt_14k.get())

        if fast_build:
            # Fast Build forces doubling on all cards under cushion,
            # superseding Card Overrides and Defensive Bailouts.
            state_drop_6789 = "disabled"
            state_drop_78 = "disabled"
            state_drop_8 = "disabled"
            state_opp_a2 = "disabled"
            state_opp_3k = "disabled"
            state_opp_4q = "disabled"
            state_opp_5j = "disabled"
            state_opp_610 = "disabled"
            state_opp_79 = "disabled"
            state_opp_8 = "disabled"
        else:
            state_drop_6789 = "normal"
            state_drop_78 = "normal"
            state_drop_8 = "normal"
            state_opp_a2 = "normal"
            state_opp_3k = "normal"
            state_opp_4q = "normal"
            state_opp_5j = "normal"
            state_opp_610 = "normal"
            state_opp_79 = "normal"
            state_opp_8 = "normal"

            if drop_6789:
                state_drop_78 = "disabled"
                state_drop_8 = "disabled"
                state_opp_610 = "disabled"
                state_opp_79 = "disabled"
                state_opp_8 = "disabled"
            elif drop_78:
                state_drop_6789 = "disabled"
                state_drop_8 = "disabled"
                state_opp_79 = "disabled"
                state_opp_8 = "disabled"
            elif drop_8:
                state_drop_6789 = "disabled"
                state_drop_78 = "disabled"
                state_opp_8 = "disabled"
            else:
                if opp_8:
                    state_drop_6789 = "disabled"
                    state_drop_78 = "disabled"
                    state_drop_8 = "disabled"
                elif opp_79:
                    state_drop_6789 = "disabled"
                    state_drop_78 = "disabled"
                elif opp_610:
                    state_drop_6789 = "disabled"

        state_sprint_floor = "disabled" if (mega_sprint or hunt_14k) else "normal"
        state_mega_sprint = "disabled" if (sprint_floor or hunt_14k) else "normal"
        state_hunt_14k = "disabled" if (sprint_floor or mega_sprint) else "normal"

        for widget, state in (
            (getattr(self, "chk_opp_a2", None), state_opp_a2),
            (getattr(self, "chk_opp_3k", None), state_opp_3k),
            (getattr(self, "chk_opp_4q", None), state_opp_4q),
            (getattr(self, "chk_opp_5j", None), state_opp_5j),
            (getattr(self, "chk_opp_610", None), state_opp_610),
            (getattr(self, "chk_opp_79", None), state_opp_79),
            (getattr(self, "chk_opp_8", None), state_opp_8),
            (getattr(self, "chk_mod_drop_6789", None), state_drop_6789),
            (getattr(self, "chk_mod_drop_78", None), state_drop_78),
            (getattr(self, "chk_mod_drop_8", None), state_drop_8),
            (getattr(self, "chk_mod_sprint_floor", None), state_sprint_floor),
            (getattr(self, "chk_mod_mega_sprint", None), state_mega_sprint),
            (getattr(self, "chk_mod_force_19900", None), "normal"),
            (getattr(self, "chk_mod_hunt_14k", None), state_hunt_14k),
        ):
            if widget:
                with contextlib.suppress(Exception):
                    widget.configure(state=state)

    def _get_cached_modifier_states(self) -> dict[str, bool]:
        return {
            "opp_a2": getattr(self, "opp_a2", True),
            "opp_3k": getattr(self, "opp_3k", False),
            "opp_4q": getattr(self, "opp_4q", False),
            "opp_5j": getattr(self, "opp_5j", False),
            "opp_610": getattr(self, "opp_610", False),
            "opp_79": getattr(self, "opp_79", False),
            "opp_8": getattr(self, "opp_8", False),
            "mod_fast_build": getattr(self, "mod_fast_build", False),
            "mod_free_roll": getattr(self, "mod_free_roll", False),
            "mod_force_19900": getattr(self, "mod_force_19900", False),
            "mod_sprint_floor": getattr(self, "mod_sprint_floor", False),
            "mod_mega_sprint": getattr(self, "mod_mega_sprint", False),
            "mod_hunt_14k": getattr(self, "mod_hunt_14k", False),
            "mod_drop_6789": getattr(self, "mod_drop_6789", False),
            "mod_drop_78": getattr(self, "mod_drop_78", False),
            "mod_drop_8": getattr(self, "mod_drop_8", False),
        }

    def _get_current_modifier_states(self) -> dict[str, bool]:
        return {
            "opp_a2": bool(self.var_opp_a2.get()),
            "opp_3k": bool(self.var_opp_3k.get()),
            "opp_4q": bool(self.var_opp_4q.get()),
            "opp_5j": bool(self.var_opp_5j.get()),
            "opp_610": bool(self.var_opp_610.get()),
            "opp_79": bool(self.var_opp_79.get()),
            "opp_8": bool(self.var_opp_8.get()),
            "mod_fast_build": bool(self.var_mod_fast_build.get()),
            "mod_free_roll": bool(self.var_mod_free_roll.get()),
            "mod_force_19900": bool(self.var_mod_force_19900.get()),
            "mod_sprint_floor": bool(self.var_mod_sprint_floor.get()),
            "mod_mega_sprint": bool(self.var_mod_mega_sprint.get()),
            "mod_hunt_14k": bool(self.var_mod_hunt_14k.get()),
            "mod_drop_6789": bool(self.var_mod_drop_6789.get()),
            "mod_drop_78": bool(self.var_mod_drop_78.get()),
            "mod_drop_8": bool(self.var_mod_drop_8.get()),
        }

    def _sync_cached_modifier_states(self):
        self.opp_a2 = bool(self.var_opp_a2.get())
        self.opp_3k = bool(self.var_opp_3k.get())
        self.opp_4q = bool(self.var_opp_4q.get())
        self.opp_5j = bool(self.var_opp_5j.get())
        self.opp_610 = bool(self.var_opp_610.get())
        self.opp_79 = bool(self.var_opp_79.get())
        self.opp_8 = bool(self.var_opp_8.get())
        self.mod_fast_build = bool(self.var_mod_fast_build.get())
        self.mod_drop_78 = bool(self.var_mod_drop_78.get())
        self.mod_drop_6789 = bool(self.var_mod_drop_6789.get())
        self.mod_drop_8 = bool(self.var_mod_drop_8.get())
        self.mod_free_roll = bool(self.var_mod_free_roll.get())
        self.mod_sprint_floor = bool(self.var_mod_sprint_floor.get())
        self.mod_mega_sprint = bool(self.var_mod_mega_sprint.get())
        self.mod_force_19900 = bool(self.var_mod_force_19900.get())
        self.mod_hunt_14k = bool(self.var_mod_hunt_14k.get())
        self.param_drop_seven_eight = self.mod_drop_78

    def _log_modifier_changes(self, prev_states: dict[str, bool]):
        if not self.is_running:
            return
        curr_states = self._get_current_modifier_states()
        for key, was_on in prev_states.items():
            now_on = curr_states.get(key, False)
            if was_on != now_on:
                state_str = localization.tr("state_on" if now_on else "state_off", self.current_lang)
                is_override = key.startswith("opp_")
                name_key = f"chk_{key}" if is_override else f"lbl_{key}"
                name = localization.tr(name_key, self.current_lang)
                tmpl = "log_override_toggled" if is_override else "log_modifier_toggled"
                print(localization.tr(tmpl, self.current_lang, name=name, state=state_str))

    def on_opp_toggle(self):
        prev_states = self._get_cached_modifier_states() if self.is_running else None
        if bool(self.var_opp_8.get()):
            self.var_mod_drop_8.set(False)
            self.var_mod_drop_78.set(False)
            self.var_mod_drop_6789.set(False)
            self.mod_drop_8 = False
            self.mod_drop_78 = False
            self.mod_drop_6789 = False
            self.param_drop_seven_eight = False
        if bool(self.var_opp_79.get()):
            self.var_mod_drop_78.set(False)
            self.var_mod_drop_6789.set(False)
            self.mod_drop_78 = False
            self.mod_drop_6789 = False
            self.param_drop_seven_eight = False
        if bool(self.var_opp_610.get()):
            self.var_mod_drop_6789.set(False)
            self.mod_drop_6789 = False

        self._sync_modifier_states()
        self._sync_cached_modifier_states()
        self.save_settings()
        self.refresh_modifiers_ui()
        if prev_states:
            self._log_modifier_changes(prev_states)

    def toggle_modifiers_drawer(self):
        self.modifiers_expanded = not self.modifiers_expanded
        self.save_settings()
        self.refresh_modifiers_ui()
        w = self.last_w if self.last_w else self.winfo_width()
        h = self.last_h if self.last_h else self.winfo_height()
        if self.is_two_col_active(w):
            h = self.get_adaptive_two_col_height()
            self.last_h = h
            with contextlib.suppress(Exception):
                self.geometry(f"{w}x{h}")
        self.draw_ui(w, h)

    def reset_strategy_modifiers(self):
        # 1. Progression & Sprint
        self.var_mod_fast_build.set(False)
        self.var_mod_free_roll.set(False)
        self.var_mod_force_19900.set(False)
        self.var_mod_sprint_floor.set(False)
        self.var_mod_mega_sprint.set(False)
        self.var_mod_hunt_14k.set(False)
        self.mod_force_19900 = False
        self.mod_hunt_14k = False
        self.hunt_14k_attempts = 0

        # 2. Defensive Bailouts
        self.var_mod_drop_6789.set(False)
        self.var_mod_drop_78.set(False)
        self.var_mod_drop_8.set(False)
        self.mod_drop_6789 = False
        self.mod_drop_78 = False
        self.mod_drop_8 = False
        self.param_drop_seven_eight = False

        # 3. Card Overrides (Default: A & 2 is ON, rest OFF)
        self.var_opp_a2.set(True)
        self.var_opp_3k.set(False)
        self.var_opp_4q.set(False)
        self.var_opp_5j.set(False)
        self.var_opp_610.set(False)
        self.var_opp_79.set(False)
        self.var_opp_8.set(False)

        self._sync_modifier_states()
        self._sync_cached_modifier_states()
        self.refresh_modifiers_ui()
        self.save_settings()
        if self.is_running:
            print(f"\n{localization.tr('log_modifiers_reset', self.current_lang)}\n")
        w = self.last_w if self.last_w else self.winfo_width()
        h = self.last_h if self.last_h else self.winfo_height()
        if self.is_two_col_active(w):
            h = self.get_adaptive_two_col_height()
            self.last_h = h
            with contextlib.suppress(Exception):
                self.geometry(f"{w}x{h}")
        self.draw_ui(w, h)

    def toggle_mod_cat(self, cat: str):
        if cat == "cards":
            self.cat_cards_expanded = not self.cat_cards_expanded
        elif cat == "bail":
            self.cat_bail_expanded = not self.cat_bail_expanded
        elif cat == "prog":
            self.cat_prog_expanded = not self.cat_prog_expanded
        self._update_mod_category_headers()
        self.save_settings()
        w = self.last_w if self.last_w else self.winfo_width()
        h = self.last_h if self.last_h else self.winfo_height()
        if self.is_two_col_active(w):
            h = self.get_adaptive_two_col_height()
            self.last_h = h
            with contextlib.suppress(Exception):
                self.geometry(f"{w}x{h}")
        self.draw_ui(w, h)

    def _update_mod_category_headers(self):
        arrow_cards = "▼" if getattr(self, "cat_cards_expanded", True) else "▶"
        arrow_bail = "▼" if getattr(self, "cat_bail_expanded", True) else "▶"
        arrow_prog = "▼" if getattr(self, "cat_prog_expanded", True) else "▶"

        if hasattr(self, "lbl_sec_cards"):
            self.lbl_sec_cards.configure(
                text=f"{arrow_cards} {localization.tr('sec_card_overrides', self.current_lang)}"
            )
        if hasattr(self, "lbl_sec_bail"):
            self.lbl_sec_bail.configure(
                text=f"{arrow_bail} {localization.tr('sec_defensive_bailouts', self.current_lang)}"
            )
        if hasattr(self, "lbl_sec_prog"):
            self.lbl_sec_prog.configure(
                text=f"{arrow_prog} {localization.tr('sec_progression_sprint', self.current_lang)}"
            )

    def on_modifier_toggle(self):
        prev_states = self._get_cached_modifier_states() if self.is_running else None
        curr_6789 = bool(self.var_mod_drop_6789.get())
        curr_78 = bool(self.var_mod_drop_78.get())
        curr_8 = bool(self.var_mod_drop_8.get())

        if curr_6789 and (not self.mod_drop_6789 or curr_78 or curr_8):
            self.var_mod_drop_78.set(False)
            self.var_mod_drop_8.set(False)
            self.var_opp_610.set(False)
            self.var_opp_79.set(False)
            self.var_opp_8.set(False)
        elif curr_78 and (not self.mod_drop_78 or curr_6789 or curr_8):
            self.var_mod_drop_6789.set(False)
            self.var_mod_drop_8.set(False)
            self.var_opp_79.set(False)
            self.var_opp_8.set(False)
        elif curr_8 and (not self.mod_drop_8 or curr_6789 or curr_78):
            self.var_mod_drop_6789.set(False)
            self.var_mod_drop_78.set(False)
            self.var_opp_8.set(False)

        curr_hunt14k = bool(self.var_mod_hunt_14k.get())
        curr_mega = bool(self.var_mod_mega_sprint.get())
        curr_sprint = bool(self.var_mod_sprint_floor.get())
        if curr_hunt14k and (not self.mod_hunt_14k or curr_mega or curr_sprint):
            self.var_mod_mega_sprint.set(False)
            self.var_mod_sprint_floor.set(False)
        elif curr_mega and (not self.mod_mega_sprint or curr_sprint or curr_hunt14k):
            self.var_mod_sprint_floor.set(False)
            self.var_mod_hunt_14k.set(False)
        elif curr_sprint and (not self.mod_sprint_floor or curr_mega or curr_hunt14k):
            self.var_mod_mega_sprint.set(False)
            self.var_mod_hunt_14k.set(False)

        self._sync_modifier_states()
        self._sync_cached_modifier_states()
        self.save_settings()
        self.refresh_modifiers_ui()
        if prev_states:
            self._log_modifier_changes(prev_states)
        w = self.last_w if self.last_w else 480
        h = self.last_h if self.last_h else 850
        self.draw_ui(w, h)

    def on_debug_logging_toggle(self):
        self.debug_logging = bool(self.var_debug_logging.get())
        auto_bot._debug_logging_enabled = self.debug_logging
        self.save_settings()

    def open_debug_log(self):
        debug_file = auto_bot.DEBUG_LOG_FILE
        if not debug_file.exists():
            debug_file.write_text(
                f"=== Hololive Dreams Debug Log ({auto_bot.format_session_timestamp()}) ===\n",
                encoding="utf-8",
            )
        self._safe_open_path(debug_file)

    def refresh_modifiers_ui(self):
        self._sync_modifier_states()
        fast_build = bool(self.var_mod_fast_build.get())
        if fast_build:
            active_list = [
                fast_build,
                bool(self.var_mod_free_roll.get()),
                bool(self.var_mod_sprint_floor.get()),
                bool(self.var_mod_mega_sprint.get()),
                bool(self.var_mod_force_19900.get()),
                bool(self.var_mod_hunt_14k.get()),
            ]
        else:
            active_list = [
                bool(self.var_opp_a2.get()),
                bool(self.var_opp_3k.get()),
                bool(self.var_opp_4q.get()),
                bool(self.var_opp_5j.get()),
                bool(self.var_opp_610.get()),
                bool(self.var_opp_79.get()),
                bool(self.var_opp_8.get()),
                bool(self.var_mod_drop_78.get()),
                bool(self.var_mod_drop_6789.get()),
                bool(self.var_mod_drop_8.get()),
                bool(self.var_mod_free_roll.get()),
                bool(self.var_mod_sprint_floor.get()),
                bool(self.var_mod_mega_sprint.get()),
                bool(self.var_mod_force_19900.get()),
                bool(self.var_mod_hunt_14k.get()),
            ]
        active = sum(active_list)
        arrow = "▼" if getattr(self, "modifiers_expanded", True) else "▶"
        header_text = f"{arrow} {localization.tr('lbl_modifiers_header', self.current_lang, active=active)}"
        if hasattr(self, "btn_toggle_modifiers"):
            self.btn_toggle_modifiers.configure(text=header_text)

    def save_settings(self, rounds: int | None = None):
        strat_idx = (
            STRATEGY_KEYS.index(self.active_mode)
            if (hasattr(self, "active_mode") and self.active_mode in STRATEGY_KEYS)
            else (self.combo_strategy.current() if 0 <= self.combo_strategy.current() < len(STRATEGY_KEYS) else 0)
        )
        settings_kwargs = {
            "language": self.current_lang,
            "hotkey": self.current_hotkey,
            "hotkey_companion": self.current_companion_hotkey,
            "scan_mode": bool(self.var_scan_mode.get()),
            "background_index": self.bg_index,
            "strategy_key": self.active_mode,
            "strategy_index": strat_idx,
            "play_style": getattr(self, "play_style", "default"),
            "target_limit": self.target_limit,
            "ticket_cost": self.ticket_cost,
            "opp_a2": bool(self.var_opp_a2.get()),
            "opp_3k": bool(self.var_opp_3k.get()),
            "opp_4q": bool(self.var_opp_4q.get()),
            "opp_5j": bool(self.var_opp_5j.get()),
            "opp_610": bool(self.var_opp_610.get()),
            "opp_79": bool(self.var_opp_79.get()),
            "opp_8": bool(self.var_opp_8.get()),
            "modifiers_expanded": self.modifiers_expanded,
            "mod_cat_cards_expanded": getattr(self, "cat_cards_expanded", True),
            "mod_cat_bail_expanded": getattr(self, "cat_bail_expanded", True),
            "mod_cat_prog_expanded": getattr(self, "cat_prog_expanded", True),
            "mod_fast_build": bool(self.var_mod_fast_build.get()),
            "mod_drop_78": bool(self.var_mod_drop_78.get()),
            "mod_drop_6789": bool(self.var_mod_drop_6789.get()),
            "mod_drop_8": bool(self.var_mod_drop_8.get()),
            "mod_free_roll": bool(self.var_mod_free_roll.get()),
            "mod_sprint_floor": bool(self.var_mod_sprint_floor.get()),
            "mod_mega_sprint": bool(self.var_mod_mega_sprint.get()),
            "mod_force_19900": bool(self.var_mod_force_19900.get()),
            "mod_hunt_14k": bool(self.var_mod_hunt_14k.get()),
            "hunt_14k_attempts": getattr(self, "hunt_14k_attempts", 0),
            "debug_logging": bool(self.var_debug_logging.get()),
            "param_min_win_rate": self.param_min_win_rate,
            "param_cushion_target": self.param_cushion_target,
            "param_sprint_target": self.param_sprint_target,
            "param_max_doubles": self.param_max_doubles,
            "param_drop_seven_eight": self.param_drop_seven_eight,
            "field_box_opacity": self.field_box_opacity,
            "show_log": self.show_log,
            "theme_mode": self.theme_mode,
            "layout_mode": getattr(self, "layout_mode", "adaptive"),
            "custom_font_family": getattr(self, "custom_font_family", "auto"),
            "font_scale": getattr(self, "font_scale", 100),
            "settlement_recovery_mode": getattr(self, "settlement_recovery_mode", "auto"),
            "settlement_ocr_timeout": getattr(self, "settlement_ocr_timeout", 8.0),
        }
        if self.is_running:
            auto_bot.save_settings_only(**settings_kwargs)
        else:
            auto_bot.save_daily_data(self.current_coins, self.current_fails, rounds=rounds, **settings_kwargs)

    def on_stats_manual_edit(self, event=None):
        if self.is_running:
            return
        try:
            raw_coins = self.entry_coins.get().strip()
            raw_fails = self.entry_fails.get().strip()
            new_coins = max(0, int(raw_coins)) if raw_coins else 0
            new_fails = max(0, int(raw_fails)) if raw_fails else 0
            self.current_coins = new_coins
            self.current_fails = new_fails
            self.current_profit = self.current_coins - (self.current_fails * self.ticket_cost)
            self.save_settings()
            self.update_stats_display()
        except ValueError:
            self.update_stats_display()

    def update_stats_display(self, coins=None, fails=None, profit=None):
        if coins is not None:
            self.current_coins = coins
        if fails is not None:
            self.current_fails = fails
        if profit is not None:
            self.current_profit = profit
        else:
            self.current_profit = self.current_coins - (self.current_fails * self.ticket_cost)

        coins_str = str(self.current_coins)
        if self.entry_coins.get() != coins_str:
            prev_state = str(self.entry_coins.cget("state"))
            if prev_state == "disabled":
                self.entry_coins.configure(state="normal")
            self.entry_coins.delete(0, "end")
            self.entry_coins.insert(0, coins_str)
            if prev_state == "disabled":
                self.entry_coins.configure(state="disabled")

        fails_str = str(self.current_fails)
        if self.entry_fails.get() != fails_str:
            prev_state = str(self.entry_fails.cget("state"))
            if prev_state == "disabled":
                self.entry_fails.configure(state="normal")
            self.entry_fails.delete(0, "end")
            self.entry_fails.insert(0, fails_str)
            if prev_state == "disabled":
                self.entry_fails.configure(state="disabled")

        profit_text = localization.tr("net_profit_prefix", self.current_lang, profit=self.current_profit)
        p_val = self.current_profit
        sign = "+" if p_val >= 0 else "-"
        fmt_num = f"{sign}{abs(p_val):,}"
        m = re.search(r"[+-]?\d+", profit_text)
        if m:
            profit_text = profit_text[: m.start()] + fmt_num + profit_text[m.end() :]
        self.canvas.itemconfig(self.profit_id, text=f"|  {profit_text}")
        palette = self.theme_palette
        if p_val > 0:
            fill_color = palette.get("profit_pos", "#10B981")
        elif p_val < 0:
            fill_color = palette.get("profit_neg", "#EF4444")
        else:
            fill_color = palette.get("text_secondary", "#94A3B8")
        self.canvas.itemconfig(self.profit_id, fill=fill_color)

    def _apply_locale_fonts(self):
        family = (
            self.get_effective_font_family()
            if hasattr(self, "get_effective_font_family")
            else get_locale_font_family(self.current_lang)
        )
        self.font_family = family
        scale = getattr(self, "font_scale", 100) / 100.0

        def sc(size):
            return max(7, round(size * scale))

        font_button = (family, sc(9), "bold")
        font_hotkey = (family, sc(9), "bold")
        font_normal = (family, sc(12), "bold")
        font_status = (family, sc(9), "bold")
        font_small_bold = (family, sc(9), "bold")
        font_desc = (family, sc(9))
        font_entry = (family, sc(10), "bold")

        self.style.configure("TButton", font=font_button)
        self.style.configure("Hotkey.TButton", font=font_hotkey, padding=(8, 2))
        self.style.configure("Tab.TButton", font=font_button)
        self.style.configure("ActiveTab.TButton", font=font_button)
        self.style.configure("Config.TButton", font=font_button)
        self.style.configure("ModifierDrawer.TButton", font=font_button, padding=(8, 4))
        if getattr(self, "pill_main_tabs", None):
            self.pill_main_tabs.font = (family, sc(10), "bold")
            self.pill_main_tabs.redraw()
        if getattr(self, "status_id", None):
            self.canvas.itemconfig(self.status_id, font=font_status)

        for item_id in (
            getattr(self, "coins_label_id", None),
            getattr(self, "coins_max_id", None),
            getattr(self, "fails_label_id", None),
            getattr(self, "profit_id", None),
            getattr(self, "lbl_setting_title_id", None),
        ):
            if item_id:
                with contextlib.suppress(Exception):
                    self.canvas.itemconfig(item_id, font=font_normal)

        font_hk_lbl = (family, sc(8), "bold")
        for hk_lbl_id in (
            getattr(self, "hotkey_label_id", None),
            getattr(self, "companion_hotkey_label_id", None),
        ):
            if hk_lbl_id:
                with contextlib.suppress(Exception):
                    self.canvas.itemconfig(hk_lbl_id, font=font_hk_lbl)

        if getattr(self, "strategy_desc_id", None):
            self.canvas.itemconfig(self.strategy_desc_id, font=font_desc)
        if getattr(self, "sim_days_label_id", None):
            self.canvas.itemconfig(self.sim_days_label_id, font=font_small_bold)
        if getattr(self, "lang_label_id", None):
            self.canvas.itemconfig(self.lang_label_id, font=font_small_bold)
        if getattr(self, "lbl_setting_bg_id", None):
            self.canvas.itemconfig(self.lbl_setting_bg_id, font=font_small_bold)
        if getattr(self, "lbl_setting_layout_id", None):
            self.canvas.itemconfig(self.lbl_setting_layout_id, font=font_small_bold)
        if getattr(self, "lbl_setting_font_id", None):
            self.canvas.itemconfig(self.lbl_setting_font_id, font=font_small_bold)
        if getattr(self, "lbl_setting_font_scale_id", None):
            self.canvas.itemconfig(self.lbl_setting_font_scale_id, font=font_small_bold)
        if getattr(self, "lbl_setting_font_scale_val", None):
            with contextlib.suppress(Exception):
                self.lbl_setting_font_scale_val.configure(font=font_small_bold)
        if getattr(self, "lbl_setting_opacity_val", None):
            with contextlib.suppress(Exception):
                self.lbl_setting_opacity_val.configure(font=font_small_bold)
        if getattr(self, "lbl_setting_opacity_id", None):
            self.canvas.itemconfig(self.lbl_setting_opacity_id, font=font_small_bold)
        if getattr(self, "lbl_setting_target_id", None):
            self.canvas.itemconfig(self.lbl_setting_target_id, font=font_small_bold)
        if getattr(self, "lbl_setting_ticket_id", None):
            self.canvas.itemconfig(self.lbl_setting_ticket_id, font=font_small_bold)
        if getattr(self, "lbl_setting_companion_hotkey_id", None):
            self.canvas.itemconfig(self.lbl_setting_companion_hotkey_id, font=font_small_bold)
        if getattr(self, "settings_feedback_id", None):
            self.canvas.itemconfig(self.settings_feedback_id, font=font_small_bold)
        font_section = (family, sc(8), "bold")
        for lbl in (
            getattr(self, "lbl_sec_play_style", None),
            getattr(self, "lbl_sec_cards", None),
            getattr(self, "lbl_sec_bail", None),
            getattr(self, "lbl_sec_prog", None),
            getattr(self, "lbl_sec_appearance", None),
            getattr(self, "lbl_sec_gameplay", None),
            getattr(self, "lbl_sec_diagnostics", None),
        ):
            if lbl:
                with contextlib.suppress(Exception):
                    lbl.configure(font=font_section)
        for chk in (
            getattr(self, "chk_style_aggressive", None),
            getattr(self, "chk_style_default", None),
            getattr(self, "chk_style_conservative", None),
            getattr(self, "chk_opp_a2", None),
            getattr(self, "chk_opp_3k", None),
            getattr(self, "chk_opp_4q", None),
            getattr(self, "chk_opp_5j", None),
            getattr(self, "chk_opp_610", None),
            getattr(self, "chk_opp_79", None),
            getattr(self, "chk_opp_8", None),
            getattr(self, "chk_mod_fast_build", None),
            getattr(self, "chk_mod_drop_78", None),
            getattr(self, "chk_mod_drop_6789", None),
            getattr(self, "chk_mod_drop_8", None),
            getattr(self, "chk_mod_free_roll", None),
            getattr(self, "chk_mod_sprint_floor", None),
            getattr(self, "chk_mod_mega_sprint", None),
            getattr(self, "chk_mod_force_19900", None),
            getattr(self, "chk_mod_hunt_14k", None),
            getattr(self, "chk_setting_show_log", None),
            getattr(self, "chk_setting_debug_log", None),
        ):
            if chk:
                with contextlib.suppress(Exception):
                    chk.configure(font=font_small_bold)
        if getattr(self, "btn_start", None):
            self.btn_start.configure(font=(self.font_family, sc(10), "bold"))
        if getattr(self, "btn_companion", None):
            self.btn_companion.configure(font=(self.font_family, sc(10), "bold"))
        if getattr(self, "btn_intercept", None):
            self.btn_intercept.configure(font=(self.font_family, sc(9), "bold"))
        if getattr(self, "log_text", None):
            self.log_text.configure(
                font=(self.font_family, sc(11), "bold"),
                spacing1=3,
                spacing2=2,
                spacing3=3,
            )

        for widget in (
            getattr(self, "entry_coins", None),
            getattr(self, "entry_fails", None),
            getattr(self, "spin_sim_days", None),
            getattr(self, "entry_setting_target", None),
            getattr(self, "entry_setting_ticket", None),
            getattr(self, "combo_setting_font", None),
            getattr(self, "combo_setting_layout", None),
        ):
            if widget:
                with contextlib.suppress(Exception):
                    widget.configure(font=font_entry)

    def refresh_texts(self):
        self._apply_locale_fonts()
        labels = localization.get_strategy_labels(self.current_lang)
        self.combo_strategy.configure(values=labels, state="disabled" if self.is_running else "readonly")
        if labels:
            if hasattr(self, "active_mode") and self.active_mode in STRATEGY_KEYS:
                valid_idx = STRATEGY_KEYS.index(self.active_mode)
            else:
                selected_strategy = self.combo_strategy.current()
                valid_idx = min(max(0, selected_strategy), len(labels) - 1)
                self.active_mode = STRATEGY_KEYS[valid_idx] if valid_idx < len(STRATEGY_KEYS) else "balanced"
            self.combo_strategy.current(valid_idx)
        title = localization.tr("title", self.current_lang)
        self.title(title)
        self.canvas.itemconfig(self.title_id, text="", state="hidden")
        self.canvas.itemconfig(self.lang_label_id, text=localization.tr("lang_label", self.current_lang))
        self.canvas.itemconfig(
            self.lbl_setting_bg_id,
            text=localization.tr("menu_background", self.current_lang),
        )
        if getattr(self, "lbl_setting_layout_id", None):
            self.canvas.itemconfig(
                self.lbl_setting_layout_id,
                text=localization.tr("layout_mode_label", self.current_lang),
            )
        self.canvas.itemconfig(
            self.hotkey_label_id,
            text=localization.tr("hotkey_label", self.current_lang),
        )
        if getattr(self, "companion_hotkey_label_id", None):
            self.canvas.itemconfig(
                self.companion_hotkey_label_id,
                text=localization.tr("hotkey_companion_label", self.current_lang),
            )
        self.canvas.itemconfig(self.coins_label_id, text=localization.tr("coins_label", self.current_lang))
        self.canvas.itemconfig(self.fails_label_id, text=localization.tr("fails_label", self.current_lang))
        self.canvas.itemconfig(self.coins_max_id, text=f"/ {self.target_limit}")
        self.bg_var.set(self._get_bg_var_value())
        self.lang_var.set(self.current_lang)
        self._update_combo_bg_values()
        self._update_combo_layout_values()

        # Tab titles & styles
        if hasattr(self, "pill_main_tabs"):
            self.pill_main_tabs.update_segment_text("bot", localization.tr("tab_bot", self.current_lang))
            self.pill_main_tabs.update_segment_text("sim", localization.tr("tab_simulation", self.current_lang))
            self.pill_main_tabs.set_selected(self.current_tab)
        bot_prefix = "● " if self.current_tab == "bot" else ""
        sim_prefix = "● " if self.current_tab == "sim" else ""
        self.tab_btn_bot.configure(
            text=f"{bot_prefix}{localization.tr('tab_bot', self.current_lang)}",
            style="ActiveTab.TButton" if self.current_tab == "bot" else "Tab.TButton",
        )
        self.tab_btn_sim.configure(
            text=f"{sim_prefix}{localization.tr('tab_simulation', self.current_lang)}",
            style="ActiveTab.TButton" if self.current_tab == "sim" else "Tab.TButton",
        )

        # Bot tab buttons
        self.btn_bg.configure(text=localization.tr("btn_bg", self.current_lang))
        self.btn_exit.configure(text=localization.tr("btn_exit", self.current_lang))
        self.btn_config_strat.configure(text=localization.tr("btn_config_params", self.current_lang))
        if hasattr(self, "btn_reset_modifiers"):
            self.btn_reset_modifiers.configure(text=localization.tr("btn_reset_modifiers", self.current_lang))
        if hasattr(self, "lbl_sec_play_style"):
            self.lbl_sec_play_style.configure(text=localization.tr("sec_play_style", self.current_lang))
        if hasattr(self, "chk_style_aggressive"):
            self.chk_style_aggressive.configure(text=localization.tr("chk_style_aggressive", self.current_lang))
        if hasattr(self, "chk_style_default"):
            self.chk_style_default.configure(text=localization.tr("chk_style_default", self.current_lang))
        if hasattr(self, "chk_style_conservative"):
            self.chk_style_conservative.configure(text=localization.tr("chk_style_conservative", self.current_lang))
        self._update_mod_category_headers()
        self.chk_opp_a2.configure(text=localization.tr("chk_opp_a2", self.current_lang))
        self.chk_opp_3k.configure(text=localization.tr("chk_opp_3k", self.current_lang))
        self.chk_opp_4q.configure(text=localization.tr("chk_opp_4q", self.current_lang))
        self.chk_opp_5j.configure(text=localization.tr("chk_opp_5j", self.current_lang))
        self.chk_opp_610.configure(text=localization.tr("chk_opp_610", self.current_lang))
        self.chk_opp_79.configure(text=localization.tr("chk_opp_79", self.current_lang))
        self.chk_opp_8.configure(text=localization.tr("chk_opp_8", self.current_lang))
        self.chk_mod_drop_78.configure(text=localization.tr("lbl_mod_drop_78", self.current_lang))
        self.chk_mod_drop_6789.configure(text=localization.tr("lbl_mod_drop_6789", self.current_lang))
        self.chk_mod_drop_8.configure(text=localization.tr("lbl_mod_drop_8", self.current_lang))
        self.chk_mod_fast_build.configure(text=localization.tr("lbl_mod_fast_build", self.current_lang))
        self.chk_mod_free_roll.configure(text=localization.tr("lbl_mod_free_roll", self.current_lang))
        self.chk_mod_sprint_floor.configure(text=localization.tr("lbl_mod_sprint_floor", self.current_lang))
        self.chk_mod_mega_sprint.configure(text=localization.tr("lbl_mod_mega_sprint", self.current_lang))
        self.chk_mod_force_19900.configure(text=localization.tr("lbl_mod_force_19900", self.current_lang))
        self.chk_mod_hunt_14k.configure(text=localization.tr("lbl_mod_hunt_14k", self.current_lang))
        self.refresh_modifiers_ui()
        self.update_strategy_description()
        self._update_preset_styles()

        # Update localized hover tooltips
        for key, tip in getattr(self, "tooltips", {}).items():
            if key == "btn_start":
                tip.update_text(localization.tr("tip_btn_start", self.current_lang, key=self.current_hotkey))
            elif key == "btn_companion":
                tip.update_text(
                    localization.tr(
                        "tip_btn_companion",
                        self.current_lang,
                        key=self.current_companion_hotkey,
                    )
                )
            elif key == "btn_menubar_layout":
                continue
            else:
                tip.update_text(localization.tr(f"tip_{key}", self.current_lang))

        # Simulation tab widgets
        self.canvas.itemconfig(
            self.sim_days_label_id,
            text=localization.tr("sim_days_label", self.current_lang),
        )
        self.btn_sim_run.configure(
            text=localization.tr("btn_run_sim", self.current_lang),
            state="disabled" if (self.is_running or self.is_simulating) else "normal",
        )
        self.btn_sim_compare.configure(
            text=localization.tr("btn_compare_all", self.current_lang),
            state="disabled" if (self.is_running or self.is_simulating) else "normal",
        )
        self.btn_sim_export_csv.configure(text=localization.tr("btn_export_csv", self.current_lang))
        self.btn_sim_export_json.configure(text=localization.tr("btn_export_json", self.current_lang))
        self.btn_clear_logs.configure(text=localization.tr("btn_clear_logs", self.current_lang))

        # Settings tab widgets (Global Settings & Custom Params Launcher)
        self.canvas.itemconfig(
            self.lbl_setting_title_id,
            text=localization.tr("settings_title", self.current_lang),
        )
        if hasattr(self, "lbl_sec_appearance"):
            self.lbl_sec_appearance.configure(text=localization.tr("sec_setting_appearance", self.current_lang))
        if hasattr(self, "lbl_sec_gameplay"):
            self.lbl_sec_gameplay.configure(text=localization.tr("sec_setting_gameplay", self.current_lang))
        if hasattr(self, "lbl_sec_diagnostics"):
            self.lbl_sec_diagnostics.configure(text=localization.tr("sec_setting_diagnostics", self.current_lang))
        self.canvas.itemconfig(
            self.lbl_setting_target_id,
            text=localization.tr("target_limit_label", self.current_lang),
        )
        self.canvas.itemconfig(
            self.lbl_setting_ticket_id,
            text=localization.tr("ticket_cost_label", self.current_lang),
        )
        if getattr(self, "lbl_setting_companion_hotkey_id", None):
            self.canvas.itemconfig(
                self.lbl_setting_companion_hotkey_id,
                text=localization.tr("hotkey_companion_label", self.current_lang),
            )
        self.canvas.itemconfig(
            self.lbl_setting_opacity_id,
            text=localization.tr("field_box_opacity_label", self.current_lang),
        )
        if getattr(self, "lbl_setting_font_id", None):
            self.canvas.itemconfig(
                self.lbl_setting_font_id,
                text=localization.tr("font_family_label", self.current_lang),
            )
        if getattr(self, "lbl_setting_font_scale_id", None):
            self.canvas.itemconfig(
                self.lbl_setting_font_scale_id,
                text=localization.tr("font_scale_label", self.current_lang),
            )
        if getattr(self, "combo_setting_font", None) and hasattr(self, "_font_keys"):
            auto_lbl = localization.tr("font_family_auto", self.current_lang)
            labels = [auto_lbl if k == "auto" else k for k in self._font_keys]
            self.combo_setting_font.configure(values=labels)
            cur_font = getattr(self, "custom_font_family", "auto")
            cur_idx = self._font_keys.index(cur_font) if cur_font in self._font_keys else 0
            self.combo_setting_font.current(cur_idx)
        self.btn_open_custom_dialog.configure(text=localization.tr("btn_custom_strategy_config", self.current_lang))
        self.chk_setting_show_log.configure(text=localization.tr("menu_toggle_log", self.current_lang))
        self.chk_setting_debug_log.configure(text=localization.tr("debug_logging_label", self.current_lang))
        self.btn_save_settings.configure(text=localization.tr("btn_save_settings", self.current_lang))
        self.btn_restore_defaults.configure(text=localization.tr("btn_restore_defaults", self.current_lang))
        self.btn_back_to_bot.configure(
            text=localization.tr("btn_back_to_bot", self.current_lang, default="← Back to Auto Bot")
        )

        self._setup_menus()
        self.update_stats_display()

        if not self.is_running:
            self.entry_coins.configure(state="normal")
            self.entry_fails.configure(state="normal")
            self._update_status_chip("idle")
            self.btn_hotkey.configure(state="normal")
            if hasattr(self, "btn_companion_hotkey"):
                self.btn_companion_hotkey.configure(state="normal")
        else:
            self.entry_coins.configure(state="disabled")
            self.entry_fails.configure(state="disabled")
            is_scan = bool(getattr(self, "var_scan_mode", None) and self.var_scan_mode.get())
            self._update_status_chip("scanning" if is_scan else "running")
            self.btn_hotkey.configure(state="disabled")
            if hasattr(self, "btn_companion_hotkey"):
                self.btn_companion_hotkey.configure(state="disabled")

        self._update_start_stop_button_state()

    def update_strategy_description(self):
        style = getattr(self, "play_style", "default")
        if self.active_mode == "balanced" and style == "aggressive":
            desc_key = "desc_aggressive_balanced"
        elif self.active_mode == "balanced" and style == "conservative":
            desc_key = "desc_balanced_conservative"
        else:
            desc_key = f"desc_{self.active_mode}"
        desc_text = localization.tr(desc_key, self.current_lang)
        self.canvas.itemconfig(self.strategy_desc_id, text=desc_text)

    def start_simulation(self):
        if self.is_running or self.is_simulating:
            return
        idx = self.combo_strategy.current()
        key = STRATEGY_KEYS[idx] if (isinstance(idx, int) and 0 <= idx < len(STRATEGY_KEYS)) else "balanced"
        labels = localization.get_strategy_labels(self.current_lang)
        strat_name = labels[idx] if (0 <= idx < len(labels)) else key
        try:
            days = max(10, min(10000, int(self.spin_sim_days.get().strip())))
        except (ValueError, AttributeError):
            days = 100

        params = {
            "key": key,
            "strat_name": strat_name,
            "days": days,
            "target_limit": int(self.target_limit),
            "current_lang": self.current_lang,
            "play_style": getattr(self, "play_style", "default"),
            "opp_a2": bool(self.var_opp_a2.get()),
            "opp_3k": bool(self.var_opp_3k.get()),
            "opp_4q": bool(self.var_opp_4q.get()),
            "opp_5j": bool(self.var_opp_5j.get()),
            "opp_610": bool(self.var_opp_610.get()),
            "opp_79": bool(self.var_opp_79.get()),
            "opp_8": bool(self.var_opp_8.get()),
            "mod_fast_build": bool(self.var_mod_fast_build.get()),
            "mod_drop_78": bool(self.var_mod_drop_78.get()),
            "mod_drop_6789": bool(self.var_mod_drop_6789.get()),
            "mod_drop_8": bool(self.var_mod_drop_8.get()),
            "mod_free_roll": bool(self.var_mod_free_roll.get()),
            "mod_sprint_floor": bool(self.var_mod_sprint_floor.get()),
            "mod_mega_sprint": bool(self.var_mod_mega_sprint.get()),
            "mod_force_19900": bool(self.var_mod_force_19900.get()),
            "mod_hunt_14k": bool(self.var_mod_hunt_14k.get()),
            "hunt_14k_attempts": int(getattr(self, "hunt_14k_attempts", 0)),
            "cushion_target": int(self.param_cushion_target),
            "param_min_win_rate": int(self.param_min_win_rate),
            "param_sprint_target": int(self.param_sprint_target),
            "param_max_doubles": int(self.param_max_doubles),
            "param_drop_seven_eight": bool(self.param_drop_seven_eight),
        }
        self.is_simulating = True
        self._set_sim_buttons_state("disabled")
        threading.Thread(target=self._simulation_worker, args=(params,), daemon=True).start()

    def _simulation_worker(self, params: dict):
        try:
            import simulation
            from strategies import strategy_kwargs_from_config

            key = params["key"]
            strat_name = params["strat_name"]
            days = params["days"]
            target_limit = params["target_limit"]
            current_lang = params["current_lang"]

            print(localization.tr("sim_running", current_lang, name=strat_name))
            sim = simulation.HighLowSimulator(
                num_decks=1,
                tie_loses=False,
                opp_a2=params["opp_a2"],
                opp_3k=params["opp_3k"],
                opp_4q=params["opp_4q"],
                opp_5j=params["opp_5j"],
                opp_610=params["opp_610"],
                opp_79=params["opp_79"],
                opp_8=params["opp_8"],
                mod_fast_build=params["mod_fast_build"],
                mod_drop_78=params["mod_drop_78"],
                mod_drop_6789=params["mod_drop_6789"],
                mod_drop_8=params["mod_drop_8"],
                mod_free_roll=params["mod_free_roll"],
                mod_sprint_floor=params["mod_sprint_floor"],
                mod_mega_sprint=params["mod_mega_sprint"],
                mod_force_19900=params["mod_force_19900"],
                mod_hunt_14k=params["mod_hunt_14k"],
                hunt_14k_attempts=params["hunt_14k_attempts"],
                cushion_target=params["cushion_target"],
            )
            strat = STRATEGY_REGISTRY[key]
            strat_kwargs = (
                strategy_kwargs_from_config(
                    key,
                    {
                        "play_style": params.get("play_style", "default"),
                        "param_min_win_rate": params["param_min_win_rate"],
                        "param_cushion_target": params["cushion_target"],
                        "param_sprint_target": params["param_sprint_target"],
                        "param_max_doubles": params["param_max_doubles"],
                        "param_drop_seven_eight": params["param_drop_seven_eight"],
                        "hunt_14k_attempts": params["hunt_14k_attempts"],
                    },
                )
                or None
            )
            res = sim.run_monte_carlo(
                strat,
                strategy_kwargs=strat_kwargs,
                days=days,
                target_limit=target_limit,
            )

            bench_results = [
                {
                    "Strategy": res.strategy_name,
                    "Days": res.days,
                    "MeanCoins": res.mean_coins,
                    "StdCoins": res.std_coins,
                    "MeanFails": res.mean_fails,
                    "HitCapPct": res.pct_hit_cap,
                    "Overflow30kPct": res.pct_overflow_30k,
                    "Overflow40kPct": res.pct_overflow_40k,
                    "MaxCoins": res.max_coins,
                }
            ]
            self.ui_queue.put(
                (
                    "callback",
                    lambda: setattr(self, "last_benchmark_results", bench_results),
                )
            )

            print(localization.tr("sim_header", current_lang, name=strat_name))
            print(
                localization.tr(
                    "sim_metric_coins",
                    current_lang,
                    mean=res.mean_coins,
                    std=res.std_coins,
                    max=res.max_coins,
                )
            )
            print(localization.tr("sim_metric_fails", current_lang, fails=res.mean_fails))
            print(localization.tr("sim_metric_cap", current_lang, cap=res.pct_hit_cap))
            print(
                localization.tr(
                    "sim_metric_overflow",
                    current_lang,
                    over30=res.pct_overflow_30k,
                    over40=res.pct_overflow_40k,
                )
            )
            print(localization.tr("sim_footer", current_lang))
        except Exception as e:  # noqa: BLE001
            print(f"[Simulation Error] {e}")
        finally:
            self.is_simulating = False
            self.ui_queue.put(
                (
                    "callback",
                    lambda: self._set_sim_buttons_state("normal" if not self.is_running else "disabled"),
                )
            )

    def change_language(self, event=None):
        idx = self.combo_lang.current()
        self.current_lang = self.lang_keys[idx]
        localization.set_lang(self.current_lang)
        self.refresh_texts()
        self.save_settings()

    def toggle_bot(self):
        if self.is_running:
            if not getattr(auto_bot, "bot_running", False):
                return
            self.stop_bot()
        else:
            if hasattr(self, "var_scan_mode"):
                self.var_scan_mode.set(False)
            self.start_bot()

    def toggle_companion_bot(self):
        if self.is_running:
            if not getattr(auto_bot, "bot_running", False):
                return
            new_mode = auto_bot.toggle_scan_mode()
            self._on_scan_mode_changed(new_mode)
            self.save_settings()
        else:
            if hasattr(self, "var_scan_mode"):
                self.var_scan_mode.set(True)
            self.start_bot()

    def _make_pill_points(self, x1, y1, x2, y2, radius: float = 12):
        r = min(radius, (y2 - y1) / 2, (x2 - x1) / 2)
        return [
            x1 + r,
            y1,
            x2 - r,
            y1,
            x2,
            y1,
            x2,
            y1 + r,
            x2,
            y2 - r,
            x2,
            y2,
            x2 - r,
            y2,
            x1 + r,
            y2,
            x1,
            y2,
            x1,
            y2 - r,
            x1,
            y1 + r,
            x1,
            y1,
        ]

    def _update_status_chip(self, state: str | None = None):
        if not hasattr(self, "status_pill_id"):
            return
        if state is not None:
            self._status_state = state
        cur_state = getattr(self, "_status_state", "idle")
        palette = self.theme_palette

        if cur_state == "running":
            txt_key = "status_running"
            bg = palette.get("badge_running_bg", "#064E3B")
            border = palette.get("badge_running_border", "#059669")
            dot = palette.get("badge_running_dot", "#22C55E")
            fg = palette.get("badge_running_fg", "#4ADE80")
        elif cur_state == "scanning":
            txt_key = "status_scanning"
            bg = palette.get("badge_scanning_bg", "#083344")
            border = palette.get("badge_scanning_border", "#0891B2")
            dot = palette.get("badge_scanning_dot", "#06B6D4")
            fg = palette.get("badge_scanning_fg", "#67E8F9")
        elif cur_state == "stopping":
            txt_key = "status_stopping"
            bg = palette.get("badge_stopping_bg", "#451A03")
            border = palette.get("badge_stopping_border", "#B45309")
            dot = palette.get("badge_stopping_dot", "#F59E0B")
            fg = palette.get("badge_stopping_fg", "#FBBF24")
        elif cur_state == "crashed":
            txt_key = "status_crashed"
            bg = palette.get("badge_crashed_bg", "#450A0A")
            border = palette.get("badge_crashed_border", "#DC2626")
            dot = palette.get("badge_crashed_dot", "#EF4444")
            fg = palette.get("badge_crashed_fg", "#F87171")
        else:
            txt_key = "status_idle"
            bg = palette.get("badge_idle_bg", "#1E293B")
            border = palette.get("badge_idle_border", "#334155")
            dot = palette.get("badge_idle_dot", "#94A3B8")
            fg = palette.get("badge_idle_fg", "#CBD5E1")

        raw_txt = localization.tr(txt_key, self.current_lang)
        display_txt = raw_txt.replace("Status: ", "").replace("状態: ", "").strip()

        scale = getattr(self, "font_scale", 100) / 100.0
        chip_font_size = max(7, round(9 * scale))
        self.canvas.itemconfig(
            self.status_id,
            text=display_txt,
            fill=fg,
            font=(self.font_family, chip_font_size, "bold"),
        )
        self.canvas.itemconfig(self.status_dot_id, fill=dot, outline=dot)

        sx, sy = getattr(self, "_status_coords", (0, 0))
        if sx > 0 and sy > 0:
            bbox = self.canvas.bbox(self.status_id)
            txt_w = (bbox[2] - bbox[0]) if bbox else 50
            pill_h = max(26, round(26 * scale))
            pill_w = max(80, txt_w + 34)
            pill_pts = self._make_pill_points(sx, sy - pill_h / 2, sx + pill_w, sy + pill_h / 2, radius=pill_h / 2)
            self.canvas.coords(self.status_pill_id, *pill_pts)
            self.canvas.itemconfig(self.status_pill_id, fill=bg, outline=border, width=1)
            dot_cx = sx + 13
            self.canvas.coords(self.status_dot_id, dot_cx - 3.5, sy - 3.5, dot_cx + 3.5, sy + 3.5)
            self.canvas.coords(self.status_id, sx + 23, sy)

    def _update_start_stop_button_state(self):
        if not hasattr(self, "btn_start"):
            return
        start_txt = localization.tr("btn_start", self.current_lang)
        comp_txt = localization.tr("btn_start_companion", self.current_lang)
        auto_txt = localization.tr("btn_auto_mode", self.current_lang, default="Auto Mode")
        stop_txt = localization.tr("btn_stop", self.current_lang)

        if not self.is_running:
            self.btn_start.configure(
                text=f"▶   {start_txt.upper()}",
                bg="#16A34A",
                fg="#FFFFFF",
                activebackground="#15803D",
                activeforeground="#FFFFFF",
                cursor="hand2",
                state="normal",
            )
            if hasattr(self, "btn_companion"):
                self.btn_companion.configure(
                    text=f"👁   {comp_txt.upper()}",
                    bg="#0891B2",
                    fg="#FFFFFF",
                    activebackground="#0E7490",
                    activeforeground="#FFFFFF",
                    cursor="hand2",
                    state="normal",
                )
        else:
            is_comp = bool(getattr(self, "var_scan_mode", None) and self.var_scan_mode.get())
            if not getattr(auto_bot, "bot_running", False):
                stopping_txt = localization.tr("btn_stopping", self.current_lang, default="Stopping...")
                self.btn_start.configure(
                    text=f"⏳   {stopping_txt.upper()}",
                    bg="#991B1B",
                    fg="#FFFFFF",
                    activebackground="#991B1B",
                    activeforeground="#FFFFFF",
                    cursor="wait",
                    state="normal",
                )
                if hasattr(self, "btn_companion"):
                    mode_txt = auto_txt if is_comp else comp_txt
                    icon = "🤖" if is_comp else "👁"
                    self.btn_companion.configure(
                        text=f"{icon}   {mode_txt.upper()}",
                        bg="#475569",
                        fg="#CBD5E1",
                        activebackground="#475569",
                        activeforeground="#CBD5E1",
                        cursor="arrow",
                        state="disabled",
                    )
            else:
                self.btn_start.configure(
                    text=f"⏹   {stop_txt.upper()}",
                    bg="#DC2626",
                    fg="#FFFFFF",
                    activebackground="#B91C1C",
                    activeforeground="#FFFFFF",
                    cursor="hand2",
                    state="normal",
                )
                if hasattr(self, "btn_companion"):
                    if is_comp:
                        self.btn_companion.configure(
                            text=f"🤖   {auto_txt.upper()}",
                            bg="#16A34A",
                            fg="#FFFFFF",
                            activebackground="#15803D",
                            activeforeground="#FFFFFF",
                            cursor="hand2",
                            state="normal",
                        )
                    else:
                        self.btn_companion.configure(
                            text=f"👁   {comp_txt.upper()}",
                            bg="#0891B2",
                            fg="#FFFFFF",
                            activebackground="#0E7490",
                            activeforeground="#FFFFFF",
                            cursor="hand2",
                            state="normal",
                        )

        if hasattr(self, "btn_intercept"):
            intercepted = bool(getattr(auto_bot, "force_adaptive_sprint", False))
            if not self.is_running:
                lbl = localization.tr("btn_intercept_adaptive", self.current_lang)
                self.btn_intercept.configure(
                    text=lbl,
                    bg="#475569",
                    fg="#CBD5E1",
                    activebackground="#475569",
                    activeforeground="#CBD5E1",
                    cursor="arrow",
                    state="disabled",
                )
            elif intercepted:
                lbl = localization.tr("btn_intercept_active", self.current_lang)
                self.btn_intercept.configure(
                    text=lbl,
                    bg="#0284C7",
                    fg="#FFFFFF",
                    activebackground="#0284C7",
                    activeforeground="#FFFFFF",
                    cursor="arrow",
                    state="disabled",
                )
            else:
                lbl = localization.tr("btn_intercept_adaptive", self.current_lang)
                self.btn_intercept.configure(
                    text=lbl,
                    bg="#D97706",
                    fg="#FFFFFF",
                    activebackground="#B45309",
                    activeforeground="#FFFFFF",
                    cursor="hand2",
                    state="normal",
                )

    def trigger_adaptive_intercept(self):
        if not self.is_running:
            return
        auto_bot.force_adaptive_sprint = True
        self._update_start_stop_button_state()
        print(localization.tr("intercept_activated_msg", self.current_lang))

    def start_bot(self):
        if self.is_running or self.is_simulating:
            return
        is_companion = bool(getattr(self, "var_scan_mode", None) and self.var_scan_mode.get())
        if not is_companion and self.current_coins >= self.target_limit:
            proceed = messagebox.askyesno(
                localization.tr("cap_override_prompt_title", self.current_lang),
                localization.tr(
                    "cap_override_prompt_msg",
                    self.current_lang,
                    coins=f"{self.current_coins:,}",
                    target=f"{self.target_limit:,}",
                ),
                parent=self,
            )
            if not proceed:
                return

        idx = self.combo_strategy.current()
        self.active_mode = (
            STRATEGY_KEYS[idx] if (isinstance(idx, int) and 0 <= idx < len(STRATEGY_KEYS)) else "balanced"
        )
        self.save_settings()
        auto_bot.force_adaptive_sprint = False
        auto_bot.bot_running = True
        self.is_running = True
        self._set_sim_buttons_state("disabled")
        self.refresh_texts()
        self._update_status_chip("scanning" if is_companion else "running")
        self._update_start_stop_button_state()

        self.sys_redirector.clear()
        with contextlib.suppress(Exception):
            log_file = auto_bot.APP_DIR / "log.txt"
            with open(log_file, "a", encoding="utf-8", errors="replace") as f:
                f.write(
                    f"\n--- {localization.tr('bot_started_status', self.current_lang, time=time.strftime('%Y-%m-%d %H:%M:%S'))} ---\n"
                )

        self.bot_thread = threading.Thread(target=self.run_bot, daemon=True)
        self.bot_thread.start()

    def stop_bot(self):
        if not self.is_running:
            return

        print(localization.tr("system_stopping", self.current_lang))
        auto_bot.bot_running = False
        self._update_status_chip("stopping")
        self._update_start_stop_button_state()

    def _on_bot_crashed(self, err_msg):
        self.is_running = False
        auto_bot.force_adaptive_sprint = False
        self._set_sim_buttons_state("normal")
        self._update_status_chip("crashed")
        self._update_start_stop_button_state()
        self.refresh_texts()

    def _on_bot_finished(self):
        self.is_running = False
        auto_bot.force_adaptive_sprint = False
        self._set_sim_buttons_state("normal")
        self._update_status_chip("idle")
        self._update_start_stop_button_state()
        self.refresh_texts()

    def prompt_settlement_dialog(self, expected, observed):
        if not auto_bot.bot_running or getattr(self, "_is_destroyed", False):
            return None
        res_queue = queue.Queue()
        try:
            self.after(0, self._show_settlement_modal, expected, observed, res_queue)
        except Exception:  # noqa: BLE001
            return None

        while auto_bot.bot_running and not getattr(self, "_is_destroyed", False):
            try:
                return res_queue.get(timeout=0.2)
            except queue.Empty:
                continue
        return None

    def _show_settlement_modal(self, expected, observed, res_queue):
        try:
            ui_show_settlement_modal(self, expected, observed, res_queue)
        except Exception:  # noqa: BLE001
            res_queue.put(None)

    def run_bot(self):
        crashed = False
        try:
            is_scan = bool(getattr(self, "var_scan_mode", None) and self.var_scan_mode.get())
            auto_bot.auto_play_loop(
                self.active_mode,
                on_stats_update=lambda c, f, p: self.ui_queue.put(("stats", (c, f, p))),
                lang=self.current_lang,
                on_prompt_settlement=self.prompt_settlement_dialog,
                scan_mode_init=is_scan,
                on_mode_change=lambda active_scan: self.ui_queue.put(
                    ("callback", lambda s=active_scan: self._on_scan_mode_changed(s))
                ),
            )
        except auto_bot.SafeStop as e:
            err_msg = str(e)
            print(f"[{localization.tr('status_stopped', self.current_lang)}] {err_msg}")
        except Exception as e:  # noqa: BLE001
            crashed = True
            err_msg = localization.format_error(e, self.current_lang)
            print(localization.tr("system_crash", self.current_lang, error=err_msg))
            self.ui_queue.put(("callback", lambda msg=err_msg: self._on_bot_crashed(msg)))
        finally:
            auto_bot.bot_running = False
            if not crashed:
                self.ui_queue.put(("callback", self._on_bot_finished))
            print(localization.tr("system_stopped", self.current_lang))

    def destroy(self):
        self._is_destroyed = True
        if hasattr(self, "_queue_timer_id") and self._queue_timer_id:
            with contextlib.suppress(Exception):
                self.after_cancel(self._queue_timer_id)
            self._queue_timer_id = None
        if hasattr(self, "_feedback_timer_id") and self._feedback_timer_id:
            with contextlib.suppress(Exception):
                self.after_cancel(self._feedback_timer_id)
            self._feedback_timer_id = None
        if hasattr(self, "resize_after_id") and self.resize_after_id:
            with contextlib.suppress(Exception):
                self.after_cancel(self.resize_after_id)
            self.resize_after_id = None
        with contextlib.suppress(Exception):
            self.save_settings()
        with contextlib.suppress(Exception):
            log_file = auto_bot.APP_DIR / "log.txt"
            with open(log_file, "a", encoding="utf-8", errors="replace") as f:
                f.write(f"\n=== UI Session Closed: {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        self.is_listening = False
        self.is_listening_companion = False
        self.is_running = False
        self.is_simulating = False
        auto_bot.bot_running = False
        sys.stdout = self.original_stdout
        with contextlib.suppress(Exception):
            keyboard.unhook_all()
        super().destroy()


if __name__ == "__main__":
    app = HololiveBotUI()
    app.mainloop()
