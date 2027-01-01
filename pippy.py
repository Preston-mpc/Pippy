"""Pippy: a small Tkinter GUI for managing pip packages in named environments."""
import argparse
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
import subprocess
import json
import threading
import queue
import sys
import os
import platform
import re
import time
from datetime import datetime

__version__ = "1.0.0"

# --- Configuration ---
def get_config_dir():
    """Gets the appropriate user-specific config directory."""
    home = os.path.expanduser("~")
    if platform.system() == "Windows":
        config_dir = os.path.join(home, 'AppData', 'Local', 'PipManagerGUI')
    elif platform.system() == "Darwin":
        config_dir = os.path.join(home, 'Library', 'Application Support', 'PipManagerGUI')
    else:
        config_dir = os.path.join(home, '.config', 'PipManagerGUI')

    return config_dir

CONFIG_DIR = get_config_dir()
CONFIG_FILE = os.path.join(CONFIG_DIR, 'pip_manager_config.json')
DEFAULT_GROUPS = ["Data Analysis", "Automation", "Networking", "Web Development", "Utilities"]

# Retro Terminal palette
TERM_BG = "#0a100d"  # Very dark, almost black CRT background
TERM_FG = "#39ff14"  # Phosphor neon green
TERM_DIM = "#2f7a22"  # Disabled controls

# --- Themes ---
# 'classic' is the plain ttk 'clam' look; 'terminal' is a custom ttk theme (built in
# PippyApp._build_terminal_theme) layered on top of clam. Tree tags colour the status rows.
DEFAULT_THEME = "classic"
THEMES = {
    "classic": {
        "label": "Classic (default)",
        "ttk_theme": "clam",
        "title_font": "-weight bold",
        "tk": None,
        "tree_tags": {
            'Installed':    {'background': '#d9ead3', 'foreground': ''},                   # Light green
            'NotInstalled': {'background': '#f4cccc', 'foreground': ''},                   # Light red
            'Pending':      {'background': '#fff2cc', 'foreground': ''},                   # Light yellow
            'Error':        {'background': '#ea9999', 'foreground': 'black'},              # Darker red
            'Unknown':      {'background': '#d9d9d9', 'foreground': ''},                   # Grey
            'Outdated':     {'background': '#cfe2f3', 'foreground': ''},                   # Light blue
        },
    },
    "terminal": {
        "label": "Retro Terminal",
        "ttk_theme": "terminal",
        "title_font": ("Courier", 12, "bold"),
        # Classic uses the stock Tk colours (captured at start-up); Retro Terminal overrides the plain-Tk
        # widgets (Listbox, Menu, root) and the option database used by pop-up dialogs.
        "tk": {
            "root_bg": TERM_BG,
            "listbox": {"background": TERM_BG, "foreground": TERM_FG, "selectbackground": TERM_FG,
                        "selectforeground": TERM_BG, "highlightbackground": TERM_BG, "highlightcolor": TERM_FG},
            "menu": {"background": TERM_BG, "foreground": TERM_FG,
                     "activebackground": TERM_FG, "activeforeground": TERM_BG},
            "options": {"*background": TERM_BG, "*foreground": TERM_FG,
                        "*activeBackground": TERM_FG, "*activeForeground": TERM_BG,
                        "*selectColor": TERM_BG, "*highlightBackground": TERM_BG,
                        "*highlightColor": TERM_FG, "*insertBackground": TERM_FG},
        },
        "tree_tags": {
            'Installed':    {'background': '#003300', 'foreground': TERM_FG},
            'NotInstalled': {'background': TERM_BG,    'foreground': '#2bab10'},
            'Pending':      {'background': TERM_FG,    'foreground': TERM_BG},
            'Error':        {'background': '#ff3333', 'foreground': TERM_BG},
            'Unknown':      {'background': TERM_BG,    'foreground': TERM_FG},
            'Outdated':     {'background': '#3d3000', 'foreground': '#ffd23f'},
        },
    },
}
MIN_SIZE = (800, 550)
DEFAULT_SETTINGS = {"theme": DEFAULT_THEME}
NEEDED_BY_TIMEOUT = 120  # seconds; pip needs about 3 for 60 packages
RENAMED_THEMES = {"pipboy": "terminal"}  # theme keys used by earlier versions

# Never uninstalled from the app: it needs pip to do anything at all.
PROTECTED_PACKAGES = {"pip"}

# Distribution names per PEP 508. Anything else (e.g. "--index-url=...") is rejected
# so a typed name can never be interpreted by pip as an option.
_VALID_NAME = re.compile(r'^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$')


def is_valid_package_name(name):
    return bool(_VALID_NAME.fullmatch(name))


def normalize_name(name):
    """PEP 503 normalization, so 'Scikit_Learn' and 'scikit-learn' compare equal."""
    return re.sub(r'[-_.]+', '-', name).lower()


def is_protected(name):
    return normalize_name(name) in PROTECTED_PACKAGES


def package_count(count, adjective=""):
    prefix = f"{adjective} " if adjective else ""
    return f"{count} {prefix}package{'s' if count != 1 else ''}"


def name_list(names, limit=40):
    """Joins names for a message box, cut short so the box always fits on the screen."""
    extra = len(names) - limit
    return ", ".join(names[:limit]) + (f" and {extra} more" if extra > 0 else "")


def export_filename(group_name):
    """Build a safe default requirements filename preserving Unicode word characters."""
    slug = re.sub(r"[^\w]+", "_", group_name.lower()).strip("_")
    return f"requirements_{slug}.txt"


def pip_error_line(stderr):
    """The line of pip's error output that says what went wrong (pip can print notices after it)."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    errors = [line for line in lines if line.startswith("ERROR:")]
    return (errors or lines or ["pip gave no reason."])[-1][:200]


def parse_needed_by(output, names):
    """Reads the 'pip show' output for these names into {normalized name: installed packages that need it}."""
    asked = {normalize_name(name) for name in names}
    needed_by, current = {}, None
    lines = output.splitlines()
    for line, following in zip(lines, lines[1:] + [""]):
        if line.startswith("Name: ") and following.startswith("Version: "):
            name = normalize_name(line[6:].strip())
            if name in asked:  # anything else is a line of a license text
                current = name
        elif line.startswith("Required-by:") and current:
            needed_by[current] = [name.strip() for name in line[12:].split(",") if name.strip()]
    return needed_by


def needed_by_note(names, needed_by, error_msg=None):
    """The text a confirm box adds when other packages need some of these, or when that could not be checked."""
    if error_msg:
        return f"\n\nCould not check whether other packages need this. You can still uninstall.\n\nDetails: {error_msg}"
    needed = [(name, needed_by[normalize_name(name)]) for name in names if needed_by.get(normalize_name(name))]
    if not needed:
        return ""
    if len(names) == 1:
        others = needed[0][1]
        return f"\n\n{name_list(others)} need{'s' if len(others) == 1 else ''} this package and may stop working without it."
    lines = [f"{name}: needed by {name_list(others, 10)}" for name, others in needed[:10]]
    if len(needed) > 10:
        lines.append(f"and {len(needed) - 10} more")
    return "\n\nOther packages need some of these and may stop working:\n" + "\n".join(lines)


# --- Data Management ---
class PippyData:
    """Handles loading, saving, and managing package data and groups."""
    def __init__(self, on_error=None):
        self.packages = {}
        self.groups = set(DEFAULT_GROUPS)
        self.settings = dict(DEFAULT_SETTINGS)
        self.load_warning = None  # shown once the window exists
        self.save_blocked = False  # True when an existing config could not be read or backed up
        self.on_error = on_error  # callable(title, message) used to surface save failures in the UI
        self.load_config()

    def load_config(self):
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                config_data = json.load(f)
            self.packages = {
                name: {
                    "groups": self._load_groups(data.get("groups", [])),
                    "status": data.get("status", "Unknown"),
                    "version": data.get("version", None)
                }
                for name, data in config_data.get('packages', {}).items()
                if is_valid_package_name(name)
            }
            self.groups = self._load_groups(config_data.get('groups', DEFAULT_GROUPS))
            # Configs saved before settings existed have no 'settings' key -> defaults (classic theme).
            theme = config_data.get('settings', {}).get('theme')
            theme = RENAMED_THEMES.get(theme, theme)
            if theme in THEMES:
                self.settings['theme'] = theme
            print(f"Loaded config from {CONFIG_FILE}")
        except FileNotFoundError:
            print(f"Config file '{CONFIG_FILE}' not found. Starting with defaults.")
        except OSError as e:
            # The file may be fine (locked, no permission), so leave it alone and never save over it.
            self._use_defaults()
            self.save_blocked = True
            self.load_warning = (f"Could not open your package list:\n{CONFIG_FILE}\n\n{e}\n\n"
                                 "Changes will not be saved this session. Close anything using the file, then restart Pippy.")
        except (ValueError, AttributeError, TypeError) as e:  # bad JSON, bad encoding or wrong structure
            self._use_defaults()
            backup = self._free_backup_path()
            try:
                os.replace(CONFIG_FILE, backup)
                self.load_warning = (f"Your package list could not be read, so Pippy started with an empty one.\n\n"
                                     f"The old file was kept as:\n{backup}\n\nDetails: {e}")
            except OSError as backup_error:
                self.save_blocked = True
                self.load_warning = (f"Your package list could not be read or backed up:\n{CONFIG_FILE}\n\n{backup_error}\n\n"
                                     "Changes will not be saved this session. Move or fix the file, then restart Pippy.")
        if self.load_warning:
            print(self.load_warning)

    @staticmethod
    def _load_groups(groups):
        if not isinstance(groups, list) or not all(isinstance(group, str) for group in groups):
            raise ValueError("groups must be a list of names")
        return set(groups)

    def _use_defaults(self):
        self.packages = {}
        self.groups = set(DEFAULT_GROUPS)
        self.settings = dict(DEFAULT_SETTINGS)

    @staticmethod
    def _free_backup_path():
        """First unused name, so an earlier backup is never overwritten."""
        path, n = CONFIG_FILE + ".bad", 2
        while os.path.exists(path):
            path, n = f"{CONFIG_FILE}.{n}.bad", n + 1
        return path

    def _report_error(self, title, message):
        print(f"{title}: {message}")
        if self.on_error:
            self.on_error(title, message)

    def save_config(self):
        if self.save_blocked:
            return
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            serializable_packages = {
                name: {
                    "groups": sorted(list(data.get("groups", set()))),
                    "status": data.get("status", "Unknown"),
                    "version": data.get("version", None)
                }
                for name, data in self.packages.items()
            }
            config_data = {
                'packages': serializable_packages,
                'groups': sorted(list(self.groups)),
                'settings': self.settings
            }
            temp_file_path = CONFIG_FILE + ".tmp"
            with open(temp_file_path, 'w', encoding='utf-8') as f:
                json.dump(config_data, f, indent=4)
            os.replace(temp_file_path, CONFIG_FILE)
        except PermissionError:
            self._report_error("Save Error", f"Could not save configuration.\nPermission denied writing to:\n{CONFIG_FILE}")
        except Exception as e:
            self._report_error("Save Error", f"Could not save configuration to:\n{CONFIG_FILE}\n\nError: {e}")

    def add_package(self, name):
        if name and is_valid_package_name(name) and name not in self.packages:
            self.packages[name] = {"groups": set(), "status": "Unknown", "version": None}
            print(f"Added package to manage: {name}")
            return True
        return False

    def remove_package(self, name):
        if name in self.packages:
            del self.packages[name]
            print(f"Removed package from management: {name}")
            return True
        return False

    def assign_group(self, package_name, group_name):
        if package_name in self.packages and group_name in self.groups:
            self.packages[package_name]["groups"].add(group_name)

    def unassign_group(self, package_name, group_name):
        if package_name in self.packages:
            self.packages[package_name]["groups"].discard(group_name)

    def rename_group(self, old_name, new_name):
        self.groups.discard(old_name)
        self.groups.add(new_name)
        for data in self.packages.values():
            if old_name in data["groups"]:
                data["groups"].discard(old_name)
                data["groups"].add(new_name)

    def delete_group(self, group_name):
        self.groups.discard(group_name)
        for data in self.packages.values():
            data["groups"].discard(group_name)

    def get_packages_in_group(self, group_name):
        return sorted([
            name for name, data in self.packages.items()
            if group_name in data.get("groups", set())
        ], key=str.lower)

    def update_package_status(self, package_name, status, version=None):
        if package_name in self.packages:
            self.packages[package_name]['status'] = status
            self.packages[package_name]['version'] = version

# --- GUI Application ---
class PippyApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Pippy")
        self.minsize(*MIN_SIZE)
        self.geometry("850x650")

        self.style = ttk.Style(self)
        self._classic_tk = self._probe_tk_defaults()  # must run before any theming

        self.data = PippyData(on_error=lambda title, msg: messagebox.showerror(title, msg, parent=self))
        self.pip_queue = queue.Queue()
        self._poll_id = None
        self.active_tasks = set()
        self.temp_session_packages = set()  # installed by a temp session, offered for removal on quit
        self.pip_lock = threading.Lock()  # pip changes run one at a time
        self.outdated = {}  # normalized name -> (installed version, latest version)
        self.checking_updates = False
        self.upgrading_all = False
        self.exporting = False  # a pinned export is reading the installed versions
        self.checking_needs = False  # an uninstall is waiting for the needed-by check or its confirm box
        self.quitting = False
        self.uninstall_dropped = False  # an uninstall was not asked about, because the app was quitting

        if not self._check_pip_availability():
             messagebox.showerror("Fatal Error", "pip command not found or not executable via 'python -m pip'.\nPlease ensure Python and pip are correctly installed and in your system's PATH.")
             self.destroy()
             return

        self._create_widgets()
        self._apply_theme()
        self.update_package_statuses()
        self._process_pip_queue()

        self.protocol("WM_DELETE_WINDOW", self._quit_app)
        if self.data.load_warning:
            self.after(200, lambda: messagebox.showwarning("Package List Not Loaded", self.data.load_warning, parent=self))

    def _probe_tk_defaults(self):
        """Reads the stock Tk colours so Classic can be restored after the terminal theme."""
        listbox, menu = tk.Listbox(self), tk.Menu(self)
        try:
            return {
                "root_bg": self.cget("bg"),
                "listbox": {k: listbox.cget(k) for k in ("background", "foreground", "selectbackground",
                                                         "selectforeground", "highlightbackground", "highlightcolor")},
                "menu": {k: menu.cget(k) for k in ("background", "foreground", "activebackground", "activeforeground")},
                "options": {},
            }
        finally:
            listbox.destroy()
            menu.destroy()

    def _build_terminal_theme(self):
        """Registers the 'terminal' ttk theme (a clam variant) once."""
        if "terminal" in self.style.theme_names():
            return
        self.style.theme_create("terminal", parent="clam", settings={
            ".": {
                "configure": {"background": TERM_BG, "foreground": TERM_FG, "fieldbackground": TERM_BG,
                              "font": ("Courier", 10, "bold"), "bordercolor": TERM_FG,
                              "lightcolor": TERM_BG, "darkcolor": TERM_BG},
                "map": {"background": [("disabled", TERM_BG), ("selected", TERM_FG), ("active", TERM_FG)],
                        "foreground": [("disabled", TERM_DIM), ("selected", TERM_BG), ("active", TERM_BG)]},
            },
            "TButton": {"configure": {"borderwidth": 1, "relief": "solid", "anchor": "center"},
                        "map": {"bordercolor": [("disabled", TERM_DIM)]}},
            "TLabelframe": {"configure": {"bordercolor": TERM_FG}},
            "Treeview": {"configure": {"rowheight": 25}},
        })

    def _apply_theme(self):
        """Applies the theme named in settings to every widget, so it can be switched live."""
        theme = THEMES[self.data.settings["theme"]]
        colors = theme["tk"] or self._classic_tk

        self._build_terminal_theme()
        self.style.theme_use(theme["ttk_theme"])

        # Plain-Tk widgets don't follow ttk themes: reset the option database (used by
        # dialogs created later), then recolour the widgets that already exist.
        self.option_clear()
        for pattern, value in colors.get("options", {}).items():
            self.option_add(pattern, value)
        self.configure(bg=colors["root_bg"])
        self._recolor_tk_widgets(self, colors)

        for tag, options in theme["tree_tags"].items():
            self.pips_tree.tag_configure(tag, **options)
        self.nav_title.configure(font=theme["title_font"])
        self.theme_var.set(self.data.settings["theme"])

    def _recolor_tk_widgets(self, parent, colors):
        for child in parent.winfo_children():
            if isinstance(child, tk.Listbox):
                child.configure(**colors["listbox"])
            elif isinstance(child, tk.Menu):
                child.configure(**colors["menu"])
            self._recolor_tk_widgets(child, colors)

    def _on_theme_selected(self):
        self.data.settings["theme"] = self.theme_var.get()
        self._apply_theme()
        self.data.save_config()
        self.status_var.set("Theme changed.")

    def _create_menu(self):
        menubar = tk.Menu(self, tearoff=0)
        settings_menu = tk.Menu(menubar, tearoff=0)
        theme_menu = tk.Menu(settings_menu, tearoff=0)

        self.theme_var = tk.StringVar(value=self.data.settings["theme"])
        for key, theme in THEMES.items():
            theme_menu.add_radiobutton(label=theme["label"], value=key, variable=self.theme_var,
                                       command=self._on_theme_selected)
        settings_menu.add_cascade(label="Theme", menu=theme_menu)
        menubar.add_cascade(label="Settings", menu=settings_menu)
        self.config(menu=menubar)

    def _check_pip_availability(self):
        try:
            subprocess.run([sys.executable, '-m', 'pip', '--version'],
                           check=True, capture_output=True, startupinfo=self._get_startup_info())
            print(f"Pip found using: {sys.executable} -m pip")
            return True
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            print(f"Error checking pip availability: {e}")
            return False
        except Exception as e:
            print(f"Unexpected error checking pip availability: {e}")
            return False

    def _get_startup_info(self):
        if os.name == 'nt':
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = subprocess.SW_HIDE
            return startupinfo
        return None

    def _create_widgets(self):
        self._create_menu()

        main_frame = ttk.Frame(self, padding="5")
        main_frame.pack(fill=tk.BOTH, expand=True)

        paned_window = ttk.PanedWindow(main_frame, orient=tk.HORIZONTAL)
        paned_window.pack(fill=tk.BOTH, expand=True)

        nav_pane = ttk.Frame(paned_window, width=215, relief=tk.RIDGE, borderwidth=2)
        nav_pane.pack_propagate(False)
        paned_window.add(nav_pane, weight=0)

        self.nav_title = ttk.Label(nav_pane, text="Navigation")
        self.nav_title.pack(pady=10)
        ttk.Separator(nav_pane, orient='horizontal').pack(fill=tk.X, padx=5, pady=5)

        ttk.Button(nav_pane, text="Pips on the Fly", command=lambda: self.notebook.select(self.page1)).pack(fill=tk.X, padx=10, pady=3)
        ttk.Button(nav_pane, text="Install Environments", command=lambda: self.notebook.select(self.page2)).pack(fill=tk.X, padx=10, pady=3)
        ttk.Button(nav_pane, text="Manage Pip List", command=lambda: self.notebook.select(self.page3)).pack(fill=tk.X, padx=10, pady=3)

        ttk.Separator(nav_pane, orient='horizontal').pack(fill=tk.X, padx=5, pady=15)

        self.refresh_button = ttk.Button(nav_pane, text="Refresh Statuses", command=self.update_package_statuses)
        self.bind("<F5>", lambda event: self.refresh_button.invoke())
        self.refresh_button.pack(fill=tk.X, padx=10, pady=3)
        self.updates_button = ttk.Button(nav_pane, text="Check for Updates", command=self._check_for_updates)
        self.updates_button.pack(fill=tk.X, padx=10, pady=3)
        ttk.Button(nav_pane, text="Quit", command=self._quit_app).pack(fill=tk.X, padx=10, pady=20)

        content_pane = ttk.Frame(paned_window)
        paned_window.add(content_pane, weight=1)

        self.notebook = ttk.Notebook(content_pane)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self.page1 = self._create_page1(self.notebook)
        self.page2 = self._create_page2(self.notebook)
        self.page3 = self._create_page3(self.notebook)

        self.notebook.add(self.page1, text=' Pips on the Fly ')
        self.notebook.add(self.page2, text=' Install Environments ')
        self.notebook.add(self.page3, text=' Manage Pip List ')

        self.status_var = tk.StringVar(value="Ready")
        self.status_bar = ttk.Label(self, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W, padding=(5, 2))
        self.status_bar.pack(side=tk.BOTTOM, fill=tk.X)

    @staticmethod
    def _share_columns(frame, count):
        """Gives a button grid equal columns, so buttons shrink with the window instead of being cut off."""
        for column in range(count):
            frame.columnconfigure(column, weight=1, uniform="buttons")

    def _create_page1(self, parent):
        page = ttk.Frame(parent, padding="10")

        tree_frame = ttk.Frame(page)
        tree_frame.pack(fill=tk.BOTH, expand=True)

        cols = ('Package', 'Status', 'Version', 'Latest')
        self.pips_tree = ttk.Treeview(tree_frame, columns=cols, show='headings', selectmode='browse')

        self.pips_tree.heading('Package', text='Package Name', anchor=tk.W)
        self.pips_tree.heading('Status', text='Status', anchor=tk.W)
        self.pips_tree.heading('Version', text='Version', anchor=tk.W)
        self.pips_tree.heading('Latest', text='Latest', anchor=tk.W)

        self.pips_tree.column('Package', width=170, stretch=tk.YES, anchor=tk.W)
        self.pips_tree.column('Status', width=130, stretch=tk.NO, anchor=tk.W)
        self.pips_tree.column('Version', width=100, stretch=tk.NO, anchor=tk.W)

        self.pips_tree.column('Latest', width=100, stretch=tk.NO, anchor=tk.W)

        scrollbar = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.pips_tree.yview)
        self.pips_tree.configure(yscrollcommand=scrollbar.set)

        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.pips_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        action_frame = ttk.Frame(page)
        action_frame.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0), before=tree_frame)
        self._share_columns(action_frame, 4)

        self.install_button = ttk.Button(action_frame, text="Install", command=self._install_selected_page1, state=tk.DISABLED)
        self.install_button.grid(row=0, column=0, sticky=tk.EW, padx=3, pady=3)

        self.uninstall_button = ttk.Button(action_frame, text="Uninstall", command=self._uninstall_selected_page1, state=tk.DISABLED)
        self.uninstall_button.grid(row=0, column=1, sticky=tk.EW, padx=3, pady=3)

        self.upgrade_button = ttk.Button(action_frame, text="Upgrade", command=self._upgrade_selected_page1, state=tk.DISABLED)
        self.upgrade_button.grid(row=0, column=2, sticky=tk.EW, padx=3, pady=3)

        self.upgrade_all_button = ttk.Button(action_frame, text="Upgrade all", command=self._upgrade_all, state=tk.DISABLED)
        self.upgrade_all_button.grid(row=0, column=3, sticky=tk.EW, padx=3, pady=3)

        self.pips_tree.bind('<<TreeviewSelect>>', self._on_pips_tree_select)

        self._populate_page1_tree()
        return page

    def _create_page2(self, parent):
        page = ttk.Frame(parent, padding="10")

        page_pane = ttk.PanedWindow(page, orient=tk.HORIZONTAL)
        page_pane.pack(fill=tk.BOTH, expand=True)

        group_frame = ttk.LabelFrame(page_pane, text="Available Environments", padding="10")
        page_pane.add(group_frame, weight=1)

        self.group_listbox = tk.Listbox(group_frame, exportselection=False, relief=tk.SUNKEN, borderwidth=1)
        self.group_listbox.pack(fill=tk.BOTH, expand=True, pady=5)
        self.group_listbox.bind('<<ListboxSelect>>', self._on_group_select)

        env_button_frame = ttk.Frame(group_frame)
        env_button_frame.pack(side=tk.BOTTOM, fill=tk.X, before=self.group_listbox)
        self._share_columns(env_button_frame, 2)
        # width=-7: at least 7 characters. The theme's 11 is too wide for this narrow pane with Linux fonts.
        self.rename_group_button = ttk.Button(env_button_frame, text="Rename…", width=-7, command=self._rename_selected_group, state=tk.DISABLED)
        self.rename_group_button.grid(row=0, column=0, sticky=tk.EW, padx=3, pady=3)
        self.delete_group_button = ttk.Button(env_button_frame, text="Delete…", width=-7, command=self._delete_selected_group, state=tk.DISABLED)
        self.delete_group_button.grid(row=0, column=1, sticky=tk.EW, padx=3, pady=3)

        self._populate_group_listbox()

        details_frame = ttk.Frame(page_pane, padding="10")
        page_pane.add(details_frame, weight=2)

        ttk.Label(details_frame, text="Packages in selected environment:").pack(anchor=tk.W)
        self.group_packages_listbox = tk.Listbox(details_frame, relief=tk.SUNKEN, borderwidth=1)
        self.group_packages_listbox.pack(fill=tk.BOTH, expand=True, pady=5)

        group_action_frame = ttk.Frame(details_frame)
        group_action_frame.pack(side=tk.BOTTOM, fill=tk.X, pady=(5, 0), before=self.group_packages_listbox)
        self._share_columns(group_action_frame, 2)

        self.install_group_button = ttk.Button(group_action_frame, text="Install", command=self._install_selected_group, state=tk.DISABLED)
        self.install_group_button.grid(row=0, column=0, sticky=tk.EW, padx=3, pady=3)

        self.install_temp_button = ttk.Button(group_action_frame, text="Temp Session", command=self._install_temp_group, state=tk.DISABLED)
        self.install_temp_button.grid(row=0, column=1, sticky=tk.EW, padx=3, pady=3)

        self.uninstall_group_button = ttk.Button(group_action_frame, text="Uninstall", command=self._uninstall_selected_group, state=tk.DISABLED)
        self.uninstall_group_button.grid(row=1, column=0, sticky=tk.EW, padx=3, pady=3)

        self.export_group_button = ttk.Button(group_action_frame, text="Export…", command=self._export_selected_group, state=tk.DISABLED)
        self.export_group_button.grid(row=1, column=1, sticky=tk.EW, padx=3, pady=3)

        self.pin_versions = tk.BooleanVar(value=True)
        ttk.Checkbutton(group_action_frame, text="Pin versions when exporting", variable=self.pin_versions).grid(
            row=2, column=0, columnspan=2, sticky=tk.W, padx=3, pady=3)

        return page

    def _create_page3(self, parent):
        page = ttk.Frame(parent, padding="10")

        page_pane = ttk.PanedWindow(page, orient=tk.HORIZONTAL)
        page_pane.pack(fill=tk.BOTH, expand=True)

        pkg_manage_frame = ttk.LabelFrame(page_pane, text="Manage Packages", padding="10")
        page_pane.add(pkg_manage_frame, weight=1)

        pkg_button_frame = ttk.Frame(pkg_manage_frame)
        pkg_button_frame.pack(fill=tk.X, pady=(0, 10))
        self.load_installed_button = ttk.Button(pkg_button_frame, text="Load from Installed", command=self._load_from_installed)
        self._share_columns(pkg_button_frame, 2)
        self.load_installed_button.grid(row=0, column=0, columnspan=2, sticky=tk.EW, padx=3, pady=3)
        ttk.Button(pkg_button_frame, text="Add…", command=self._add_package_dialog).grid(row=1, column=0, sticky=tk.EW, padx=3, pady=3)
        self.remove_pkg_button = ttk.Button(pkg_button_frame, text="Remove", command=self._remove_selected_packages, state=tk.DISABLED)
        self.remove_pkg_button.grid(row=1, column=1, sticky=tk.EW, padx=3, pady=3)

        self.manage_pkg_listbox = tk.Listbox(pkg_manage_frame, exportselection=False, relief=tk.SUNKEN, borderwidth=1, selectmode=tk.BROWSE)
        self.manage_pkg_listbox.pack(fill=tk.BOTH, expand=True, pady=5)
        self.manage_pkg_listbox.bind('<<ListboxSelect>>', self._on_manage_package_select)

        group_assign_outer_frame = ttk.Frame(page_pane, padding="10")
        page_pane.add(group_assign_outer_frame, weight=1)

        group_assign_frame = ttk.LabelFrame(group_assign_outer_frame, text="Assign Environments")
        group_assign_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        self.selected_pkg_label = ttk.Label(group_assign_frame, text="Select a package from the left list")
        self.selected_pkg_label.pack(pady=10, padx=10, anchor=tk.W)

        self.group_checkbox_frame = ttk.Frame(group_assign_frame)
        self.group_checkbox_frame.pack(fill=tk.BOTH, expand=True, padx=10)
        self.group_checkboxes = {}
        self._update_group_checkboxes()

        manage_groups_frame = ttk.LabelFrame(group_assign_outer_frame, text="New Environment", padding="10")
        manage_groups_frame.pack(side=tk.BOTTOM, fill=tk.X, before=group_assign_frame)

        self.new_group_entry = ttk.Entry(manage_groups_frame, width=12)
        self.new_group_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        self.new_group_entry.bind("<Return>", self._add_group)
        ttk.Button(manage_groups_frame, text="Add", width=6, command=self._add_group).pack(side=tk.RIGHT, before=self.new_group_entry)

        self._populate_page3_list()
        return page

    def _populate_page1_tree(self):
        selected_iid = self.pips_tree.focus()

        self.pips_tree.delete(*self.pips_tree.get_children())
        for name in sorted(self.data.packages.keys(), key=str.lower):
            data = self.data.packages[name]
            status = data.get('status', 'Unknown')
            version = data.get('version', 'N/A') if status == 'Installed' else ''

            latest = self._latest_version(name)
            tag = 'Unknown'
            if name in self.active_tasks:
                tag = 'Pending'
                status = 'Working...'
            elif status == "Installed":
                tag = 'Outdated' if latest else 'Installed'
            elif status == "Not Installed":
                tag = 'NotInstalled'
            elif status == "Error":
                tag = 'Error'

            self.pips_tree.insert('', tk.END, values=(name, status, version, latest), tags=(tag,), iid=name)

        if selected_iid and self.pips_tree.exists(selected_iid):
            self.pips_tree.focus(selected_iid)
            self.pips_tree.selection_set(selected_iid)

        self._on_pips_tree_select()

    def _update_ui_status(self, package_name, temp_status, temp_version=""):
        if self.pips_tree.exists(package_name):
            try:
                item = self.pips_tree.item(package_name)
                values = list(item['values'])
                tags = list(item['tags'])

                values[1] = temp_status
                values[2] = temp_version if temp_version else values[2]

                new_tag = 'Pending'
                if temp_status == "Installed": new_tag = 'Installed'
                elif temp_status == "Not Installed": new_tag = 'NotInstalled'
                elif temp_status == "Error": new_tag = 'Error'
                elif temp_status == "Unknown": new_tag = 'Unknown'

                status_tags = ['Installed', 'NotInstalled', 'Pending', 'Error', 'Unknown', 'Outdated']
                tags = [t for t in tags if t not in status_tags]
                tags.append(new_tag)

                self.pips_tree.item(package_name, values=tuple(values), tags=tuple(tags))
            except tk.TclError:
                print(f"Warning: Could not update UI status for '{package_name}' (item might not exist).")

    def _populate_page3_list(self):
        current_selection_index = self.manage_pkg_listbox.curselection()
        selected_package_name = None
        if current_selection_index:
            try:
                selected_package_name = self.manage_pkg_listbox.get(current_selection_index[0])
            except tk.TclError:
                 pass

        self.manage_pkg_listbox.delete(0, tk.END)
        restored_index = -1
        sorted_packages = sorted(self.data.packages.keys(), key=str.lower)

        for i, pkg_name in enumerate(sorted_packages):
            self.manage_pkg_listbox.insert(tk.END, pkg_name)
            if pkg_name == selected_package_name:
                restored_index = i

        if restored_index != -1:
            self.manage_pkg_listbox.selection_set(restored_index)
            self.manage_pkg_listbox.see(restored_index)

        self._on_manage_package_select()

    def _update_group_checkboxes(self):
        for widget in self.group_checkbox_frame.winfo_children():
            widget.destroy()
        self.group_checkboxes.clear()

        for group in sorted(self.data.groups, key=str.lower):
            var = tk.BooleanVar()
            cb = ttk.Checkbutton(self.group_checkbox_frame, text=group, variable=var,
                                 command=lambda g=group, v=var: self._toggle_group_assignment(g, v),
                                 state=tk.DISABLED)
            cb.pack(anchor=tk.W, padx=5, pady=2)
            self.group_checkboxes[group] = (var, cb)

        self._on_manage_package_select()

    def _on_pips_tree_select(self, event=None):
        self.upgrade_all_button.config(state=tk.NORMAL if self._upgradable_packages() else tk.DISABLED)

        selected_item = self.pips_tree.focus()
        if not selected_item or not self.pips_tree.exists(selected_item):
            self.install_button.config(state=tk.DISABLED)
            self.uninstall_button.config(state=tk.DISABLED)
            self.upgrade_button.config(state=tk.DISABLED)
            return

        package_name = selected_item
        if package_name in self.active_tasks:
            self.install_button.config(state=tk.DISABLED)
            self.uninstall_button.config(state=tk.DISABLED)
            self.upgrade_button.config(state=tk.DISABLED)
            return

        try:
            item_values = self.pips_tree.item(selected_item, 'values')
            if not item_values or len(item_values) < 2:
                 status = 'Unknown'
            else:
                 status = item_values[1]
        except tk.TclError:
            status = 'Unknown'

        if status == "Installed":
            self.install_button.config(state=tk.DISABLED)
            self.uninstall_button.config(state=tk.DISABLED if is_protected(package_name) or self.checking_needs else tk.NORMAL)
            self.upgrade_button.config(state=tk.NORMAL)
        elif status == "Not Installed":
            self.install_button.config(state=tk.NORMAL)
            self.uninstall_button.config(state=tk.DISABLED)
            self.upgrade_button.config(state=tk.DISABLED)
        else:
            self.install_button.config(state=tk.DISABLED)
            self.uninstall_button.config(state=tk.DISABLED)
            self.upgrade_button.config(state=tk.DISABLED)

    def _latest_version(self, name):
        """The newer version found by the last update check, or '' if none is known."""
        installed, latest = self.outdated.get(normalize_name(name), (None, ''))
        return latest if installed and installed == self.data.packages[name].get('version') else ''

    def _populate_group_listbox(self, select=None):
        groups = sorted(self.data.groups, key=str.lower)
        self.group_listbox.delete(0, tk.END)
        self.group_listbox.insert(tk.END, *groups)
        if select in groups:
            index = groups.index(select)
            self.group_listbox.selection_set(index)
            self.group_listbox.activate(index)
            self.group_listbox.see(index)

    def _on_group_select(self, event=None):
        selection = self.group_listbox.curselection()
        env_state = tk.NORMAL if selection else tk.DISABLED
        self.rename_group_button.config(state=env_state)
        self.delete_group_button.config(state=env_state)
        self.group_packages_listbox.delete(0, tk.END)

        if not selection:
            self.install_group_button.config(state=tk.DISABLED)
            self.install_temp_button.config(state=tk.DISABLED)
            self.uninstall_group_button.config(state=tk.DISABLED)
            self.export_group_button.config(state=tk.DISABLED)
            return

        group_name = self.group_listbox.get(selection[0])
        packages = self.data.get_packages_in_group(group_name)

        if packages:
            for pkg in packages:
                 self.group_packages_listbox.insert(tk.END, pkg)
            self.install_group_button.config(state=tk.NORMAL)
            self.install_temp_button.config(state=tk.NORMAL)
            self.uninstall_group_button.config(state=tk.DISABLED if self.checking_needs else tk.NORMAL)
            self.export_group_button.config(state=tk.DISABLED if self.exporting else tk.NORMAL)
        else:
            self.group_packages_listbox.insert(tk.END, "(No packages in this environment)")
            self.install_group_button.config(state=tk.DISABLED)
            self.install_temp_button.config(state=tk.DISABLED)
            self.uninstall_group_button.config(state=tk.DISABLED)
            self.export_group_button.config(state=tk.DISABLED)

    def _on_manage_package_select(self, event=None):
        selection_indices = self.manage_pkg_listbox.curselection()
        num_selected = len(selection_indices)

        if num_selected == 0:
            self.selected_pkg_label.config(text="Select package(s) from the list")
            self.remove_pkg_button.config(state=tk.DISABLED)
            for group, (var, checkbox) in self.group_checkboxes.items():
                var.set(False)
                checkbox.config(state=tk.DISABLED)
            return

        self.remove_pkg_button.config(state=tk.NORMAL)

        if num_selected == 1:
            package_name = self.manage_pkg_listbox.get(selection_indices[0])
            self.selected_pkg_label.config(text=f"Assign environments for: {package_name}")

            pkg_data = self.data.packages.get(package_name, {})
            assigned_groups = pkg_data.get('groups', set())

            for group, (var, checkbox) in self.group_checkboxes.items():
                checkbox.config(state=tk.NORMAL)
                is_assigned = group in assigned_groups
                var.set(is_assigned)
        else:
            self.selected_pkg_label.config(text=f"Select a package from the list")
            for group, (var, checkbox) in self.group_checkboxes.items():
                var.set(False)
                checkbox.config(state=tk.DISABLED)

    def _get_selected_package_page1(self):
        selected_item = self.pips_tree.focus()
        if not selected_item:
            messagebox.showwarning("No Selection", "Please select a package from the list first.", parent=self.page1)
            return None
        if not self.pips_tree.exists(selected_item):
             messagebox.showwarning("Selection Lost", "The selected package is no longer visible. Please select again.", parent=self.page1)
             return None
        return selected_item

    def _install_selected_page1(self):
        package_name = self._get_selected_package_page1()
        if package_name and package_name not in self.active_tasks:
            self._run_pip_action('install', [package_name])

    def _uninstall_selected_page1(self):
        package_name = self._get_selected_package_page1()
        if package_name and package_name not in self.active_tasks:
            self.pips_tree.focus_set()  # the button is about to be disabled
            self._confirm_uninstall([package_name], "Confirm Uninstall", f"Are you sure you want to uninstall '{package_name}'?", self.page1)

    def _confirm_uninstall(self, names, title, question, parent, group_context=None):
        """Checks in the background which other packages need these, then asks and uninstalls."""
        if self.checking_needs: return
        self.checking_needs = True
        self.active_tasks.update(names)
        self._populate_page1_tree()
        self._on_group_select()
        self.status_var.set("Checking whether other packages need this…")

        def ask(needed_by, error_msg):
            note = needed_by_note(names, needed_by, error_msg)
            confirmed = not self.quitting and messagebox.askyesno(
                title, question + note, icon=messagebox.WARNING if note else messagebox.QUESTION,
                default=messagebox.NO if note else messagebox.YES, parent=parent)
            self.checking_needs = False
            self.active_tasks.difference_update(names)
            self._populate_page1_tree()
            self._on_group_select()
            self._enable_idle_buttons()
            if confirmed:
                self._run_pip_action('uninstall', names, group_context=group_context)
            elif self.quitting:
                self.uninstall_dropped = True
            else:
                self.status_var.set("Ready")

        threading.Thread(target=self._needed_by_thread, args=(names, ask, True), daemon=True).start()

    def _needed_by_thread(self, names, callback, wait):
        """Passes the UI thread {normalized name: other installed packages that need it} and an error message or None."""
        needed_by, error_msg = {}, None
        if wait:  # for a running pip change, which could give half-changed answers
            self.pip_lock.acquire()
        try:
            result = subprocess.run([sys.executable, '-m', 'pip', 'show', *names],
                                    capture_output=True, text=True, encoding='utf-8', errors='replace',
                                    timeout=NEEDED_BY_TIMEOUT, startupinfo=self._get_startup_info())
            if result.returncode == 0:
                removing = {normalize_name(name) for name in names}
                needed_by = {name: [other for other in others if normalize_name(other) not in removing]
                             for name, others in parse_needed_by(result.stdout, names).items()}
            elif "not found:" not in result.stderr:  # none of them installed: nothing can need them
                error_msg = pip_error_line(result.stderr)
        except subprocess.TimeoutExpired:
            error_msg = "pip took too long to answer."
        except Exception as e:
            error_msg = str(e) or type(e).__name__
        finally:
            if wait:
                self.pip_lock.release()
        self.pip_queue.put(('needed_by', callback, needed_by, error_msg))

    def _upgrade_selected_page1(self):
        package_name = self._get_selected_package_page1()
        if package_name and package_name not in self.active_tasks:
            self._run_pip_action('upgrade', [package_name])

    def _upgradable_packages(self):
        """Packages 'Upgrade all' can start on now: a newer version is known and nothing is processing them."""
        if self.upgrading_all: return []
        return [name for name in sorted(self.data.packages, key=str.lower)
                if self._latest_version(name) and name not in self.active_tasks]

    def _upgrade_all(self):
        names = self._upgradable_packages()
        if not names: return
        count = package_count(len(names))
        if not messagebox.askyesno("Confirm Upgrade All", f"Upgrade {count} to the latest version?\n\n{name_list(names)}", parent=self.page1):
            return

        self.upgrading_all = True
        self.pips_tree.focus_set()  # the button is about to be disabled
        if not self.pips_tree.focus():  # the arrow keys only work once a row has the focus
            self.pips_tree.focus(names[0])
            self.pips_tree.selection_set(names[0])
        self.active_tasks.update(names)
        self._populate_page1_tree()
        self.status_var.set(f"Upgrading {count}…")
        threading.Thread(target=self._upgrade_all_thread, args=(names,), daemon=True).start()

    def _upgrade_all_thread(self, names):
        """Runs pip once per package, so one that fails does not stop the rest."""
        failed = {}
        for number, name in enumerate(names, 1):
            with self.pip_lock:
                self.pip_queue.put(('upgrade_all_progress', f"Upgrading {number} / {len(names)}: {name}…"))
                try:
                    result = subprocess.run([sys.executable, '-m', 'pip', 'install', '--upgrade', name],
                                            capture_output=True, text=True, encoding='utf-8', errors='replace',
                                            startupinfo=self._get_startup_info())
                    if result.returncode != 0:
                        print(f"Error during upgrade of {name} (code {result.returncode}).\n{result.stderr}")
                        failed[name] = pip_error_line(result.stderr)
                except Exception as e:
                    print(f"Unexpected error during upgrade of {name}: {e}")
                    failed[name] = str(e)
        self.pip_queue.put(('upgrade_all_done', names, failed))

    def _finish_upgrade_all(self, names, failed):
        self.upgrading_all = False
        self.active_tasks.difference_update(names)
        for name in names:
            if name not in failed:
                self.outdated.pop(normalize_name(name), None)
        self._populate_page1_tree()
        self._on_group_select()
        self.update_package_statuses()  # all of them: an upgrade can change other packages too
        if failed:
            shown = list(failed)[:10]
            message = f"{len(failed)} of {len(names)} package(s) could not be upgraded.\n\n"
            message += "\n\n".join(f"{name}: {failed[name]}" for name in shown)
            if len(failed) > len(shown):
                message += f"\n\nAlso failed: {name_list(list(failed)[len(shown):])}"
            message += "\n\nTo try again and see pip's full message, select the package and click Upgrade."
            messagebox.showerror("Upgrade Failed", message, parent=self)

    def _get_selected_group_page2(self):
        selection = self.group_listbox.curselection()
        if not selection:
            messagebox.showwarning("No Selection", "Please select an environment from the list first.", parent=self.page2)
            return None
        return self.group_listbox.get(selection[0])

    def _install_selected_group(self, temporary=False):
        group_name = self._get_selected_group_page2()
        if not group_name: return

        packages_to_install = self.data.get_packages_in_group(group_name)
        if not packages_to_install:
             messagebox.showinfo("Empty Environment", f"Environment '{group_name}' has no packages assigned.", parent=self.page2)
             return

        packages_to_process = []
        skipped_processing = 0
        skipped_installed = 0
        for pkg in packages_to_install:
             if pkg in self.active_tasks:
                 skipped_processing += 1
                 continue
             data = self.data.packages.get(pkg)
             if data and data.get('status') == 'Installed':
                  skipped_installed += 1
                  continue
             packages_to_process.append(pkg)

        if not packages_to_process:
             message = f"No packages need installing in environment '{group_name}'."
             details = []
             if skipped_processing > 0: details.append(f"{skipped_processing} already processing")
             if skipped_installed > 0: details.append(f"{skipped_installed} already installed")
             if details: message += f"\n({', '.join(details)})"
             messagebox.showinfo("No Action Needed", message, parent=self.page2)
             return

        confirm_msg = f"Install {package_count(len(packages_to_process))} for environment '{group_name}'?"
        skip_details = []
        if skipped_processing > 0: skip_details.append(f"{skipped_processing} skipped (processing)")
        if skipped_installed > 0: skip_details.append(f"{skipped_installed} skipped (installed)")
        if skip_details: confirm_msg += f"\n({', '.join(skip_details)})."

        if temporary:
            confirm_msg += "\n\nPackages that were not already installed will be offered for uninstall when you quit."

        if messagebox.askyesno("Confirm Install Environment", confirm_msg, parent=self.page2):
            self._run_pip_action('install', packages_to_process, group_context=group_name, temporary=temporary)

    def _install_temp_group(self):
        """Installs the group's missing packages and marks them for cleanup on exit."""
        self._install_selected_group(temporary=True)

    def _rename_selected_group(self):
        old_name = self._get_selected_group_page2()
        if not old_name: return
        new_name = simpledialog.askstring("Rename Environment", f"New name for '{old_name}':",
                                          initialvalue=old_name, parent=self.page2)
        new_name = (new_name or "").strip()
        if new_name and new_name != old_name:
            if new_name.lower() in {g.lower() for g in self.data.groups if g != old_name}:
                messagebox.showwarning("Environment Exists", f"Environment '{new_name}' (or similar casing) already exists.", parent=self.page2)
            else:
                self.data.rename_group(old_name, new_name)
                self._groups_changed(select=new_name)
                self.status_var.set(f"Renamed environment '{old_name}' to '{new_name}'.")
        self.group_listbox.focus_set()

    def _delete_selected_group(self):
        group_name = self._get_selected_group_page2()
        if not group_name: return
        count = len(self.data.get_packages_in_group(group_name))
        if messagebox.askyesno("Confirm Delete Environment",
                               f"Delete environment '{group_name}' ({count} package(s) assigned)? This cannot be undone.\n\n"
                               "The packages stay installed and stay in your list.", icon='warning', default='no', parent=self.page2):
            self.data.delete_group(group_name)
            self._groups_changed()
            self.status_var.set(f"Deleted environment '{group_name}'.")
        self.group_listbox.focus_set()

    def _groups_changed(self, select=None):
        self.data.save_config()
        self._populate_group_listbox(select)
        self._on_group_select()
        self._update_group_checkboxes()

    def _uninstall_selected_group(self):
        group_name = self._get_selected_group_page2()
        if not group_name: return

        packages_in_group = self.data.get_packages_in_group(group_name)
        if not packages_in_group:
             messagebox.showinfo("Empty Environment", f"Environment '{group_name}' has no packages assigned.", parent=self.page2)
             return

        packages_to_uninstall = []
        skipped_count = 0
        for pkg in packages_in_group:
             if is_protected(pkg):
                 continue
             if pkg in self.active_tasks:
                 skipped_count += 1
                 continue
             data = self.data.packages.get(pkg)
             if data and data.get('status') == 'Installed':
                 packages_to_uninstall.append(pkg)

        if not packages_to_uninstall:
             message = f"No packages in environment '{group_name}' can be uninstalled right now."
             if skipped_count > 0 : message += f"\n({skipped_count} skipped as they are being processed)."
             messagebox.showinfo("No Action Needed", message, parent=self.page2)
             return

        confirm_msg = f"Uninstall {package_count(len(packages_to_uninstall), 'installed')} from environment '{group_name}'?"
        if any(is_protected(pkg) for pkg in packages_in_group):
            confirm_msg += "\n(pip is kept, because Pippy needs it.)"
        if skipped_count > 0:
            confirm_msg += f"\n({skipped_count} package(s) skipped as they are already being processed)."

        self.group_listbox.focus_set()  # the button is about to be disabled
        self._confirm_uninstall(packages_to_uninstall, "Confirm Uninstall Environment", confirm_msg, self.page2, group_context=group_name)

    def _export_selected_group(self):
        group_name = self._get_selected_group_page2()
        if not group_name: return

        packages_to_export = self.data.get_packages_in_group(group_name)
        if not packages_to_export:
             messagebox.showinfo("Empty Environment", f"Environment '{group_name}' has no packages assigned to export.", parent=self.page2)
             return

        default_filename = export_filename(group_name)

        filepath = filedialog.asksaveasfilename(
            parent=self.page2,
            title=f"Export Environment '{group_name}'",
            initialfile=default_filename,
            defaultextension=".txt",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")]
        )

        if not filepath:
            return

        if not self.pin_versions.get():
            self._write_export(group_name, packages_to_export, filepath)
            return

        self.exporting = True
        self.group_listbox.focus_set()  # the button is about to be disabled
        self.export_group_button.config(state=tk.DISABLED)
        self.status_var.set("Reading installed versions…")
        threading.Thread(target=self._read_versions_thread, args=(group_name, packages_to_export, filepath), daemon=True).start()

    def _read_versions_thread(self, group_name, packages, filepath):
        """Asks pip for the versions to pin: the saved ones can be out of date."""
        versions, error_msg = None, None
        try:
            while self.upgrading_all:  # it frees the lock between packages, so the lock alone is not enough
                time.sleep(0.1)
            with self.pip_lock:  # a running install or upgrade would give half-changed versions
                versions = {normalize_name(p['name']): p['version'] for p in self._pip_list()}
        except subprocess.CalledProcessError as e:
            error_msg = pip_error_line(e.stderr)
        except Exception as e:
            error_msg = str(e) or type(e).__name__  # never empty: that would mean success
        self.pip_queue.put(('export_versions', group_name, packages, filepath, versions, error_msg))

    def _finish_pinned_export(self, group_name, packages, filepath, versions, error_msg):
        self.exporting = False
        self._on_group_select()
        if error_msg:
            self.status_var.set(f"Error exporting environment '{group_name}'.")
            messagebox.showerror("Export Error", f"Could not read the installed versions, so nothing was exported.\n\nTry again, or untick \"Pin versions when exporting\" to export the names only.\n\nDetails: {error_msg}", parent=self.page2)
            return
        self._write_export(group_name, packages, filepath, versions)

    def _write_export(self, group_name, packages, filepath, versions=None):
        """Writes the requirements file. With versions (normalized name -> version), installed packages are pinned."""
        pinned = versions or {}
        try:
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(f"# Pippy Exported Environment: {group_name}\n")
                f.write(f"# Exported on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                f.write("# To install these packages, run: pip install -r <this_file_name>\n\n")
                for pkg in packages:
                    version = pinned.get(normalize_name(pkg))
                    f.write(f"{pkg}=={version}\n" if version else f"{pkg}\n")
            message = f"Successfully exported {package_count(len(packages))} for environment '{group_name}' to:\n{filepath}"
            not_pinned = [pkg for pkg in packages if normalize_name(pkg) not in pinned]
            if versions is not None and not_pinned:
                message += f"\n\n{len(not_pinned)} of {len(packages)} package(s) not pinned, because they are not installed: {name_list(not_pinned)}"
            messagebox.showinfo("Export Successful", message, parent=self.page2)
            self.status_var.set(f"Environment '{group_name}' exported.")
        except Exception as e:
            messagebox.showerror("Export Error", f"Failed to export environment '{group_name}'.\n\nError: {e}", parent=self.page2)
            self.status_var.set(f"Error exporting environment '{group_name}'.")

    def _load_from_installed(self):
        self.status_var.set("Loading installed packages...")
        self.refresh_button.config(state=tk.DISABLED)
        self.load_installed_button.config(state=tk.DISABLED)

        thread = threading.Thread(target=self._load_from_installed_thread, daemon=True)
        thread.start()

    def _load_from_installed_thread(self):
        added_count = 0
        error_msg = None
        try:
            installed_pips = self._pip_list('--not-required')
            packages_to_add = []
            current_managed = {normalize_name(name) for name in self.data.packages}
            for pip_info in installed_pips:
                name = pip_info['name']
                if normalize_name(name) not in current_managed:
                    packages_to_add.append(name)

            if packages_to_add:
                self.pip_queue.put(('add_packages_from_load', packages_to_add))
                added_count = len(packages_to_add)

        except subprocess.CalledProcessError as e:
            error_msg = f"Failed to get installed packages:\n{pip_error_line(e.stderr)}"
        except (FileNotFoundError, json.JSONDecodeError) as e:
            error_msg = f"Failed to get installed packages:\n{e}"
        except Exception as e:
             error_msg = f"An unexpected error occurred while loading packages:\n{e}"

        self.pip_queue.put(('load_complete', added_count, error_msg))

    def _add_package_dialog(self):
        package_name = simpledialog.askstring("Add Package", "Enter the exact pip package name:", parent=self.page3)
        if package_name and package_name.strip():
            package_name = package_name.strip()
            if not is_valid_package_name(package_name):
                messagebox.showwarning("Invalid Name", f"'{package_name}' is not a valid package name.\nUse only letters, digits, '.', '-' and '_' (no version specifiers).", parent=self.page3)
            elif normalize_name(package_name) in {normalize_name(name) for name in self.data.packages}:
                messagebox.showwarning("Already Managed", f"Package '{package_name}' (or similar casing) is already in the managed list.", parent=self.page3)
            else:
                if self.data.add_package(package_name):
                    self.data.save_config()
                    self._populate_page3_list()
                    self._populate_page1_tree()
                    try:
                        idx = sorted(self.data.packages.keys(), key=str.lower).index(package_name)
                        self.manage_pkg_listbox.selection_clear(0, tk.END)
                        self.manage_pkg_listbox.selection_set(idx)
                        self.manage_pkg_listbox.see(idx)
                        self._on_manage_package_select()
                    except ValueError:
                        pass
                    self.update_package_statuses([package_name])

    def _remove_selected_packages(self):
        selection_indices = self.manage_pkg_listbox.curselection()
        if not selection_indices:
            messagebox.showwarning("No Selection", "Please select package(s) to remove from the management list.", parent=self.page3)
            return

        if len(selection_indices) != 1:
             print("Warning: Multiple indices selected in BROWSE mode?")
             messagebox.showerror("Internal Error", "Unexpected selection state. Please try again.", parent=self.page3)
             return

        package_name = self.manage_pkg_listbox.get(selection_indices[0])
        confirm_msg = f"Stop managing '{package_name}'?\n\n(This will NOT uninstall the package from your environment)."

        if messagebox.askyesno("Confirm Remove", confirm_msg, parent=self.page3):
            if self.data.remove_package(package_name):
                self.data.save_config()
                self._populate_page3_list()
                self._populate_page1_tree()
                self.status_var.set(f"Removed '{package_name}' from management.")
            else:
                 self.status_var.set(f"Failed to remove '{package_name}'.")

    def _toggle_group_assignment(self, group_name, var):
        selection = self.manage_pkg_listbox.curselection()
        if not selection or len(selection) != 1: return

        package_name = self.manage_pkg_listbox.get(selection[0])
        is_checked = var.get()

        if is_checked:
            self.data.assign_group(package_name, group_name)
            print(f"Assigned '{package_name}' to environment '{group_name}'")
        else:
            self.data.unassign_group(package_name, group_name)
            print(f"Unassigned '{package_name}' from environment '{group_name}'")

        self.data.save_config()
        current_group_selection = self.group_listbox.curselection()
        if current_group_selection and self.group_listbox.get(current_group_selection[0]) == group_name:
             self._on_group_select()

    def _add_group(self, event=None):
        new_group = self.new_group_entry.get().strip()
        if not new_group:
            messagebox.showwarning("Input Error", "Please enter an environment name.", parent=self.page3)
            return
        if new_group.lower() in {g.lower() for g in self.data.groups}:
            messagebox.showwarning("Environment Exists", f"Environment '{new_group}' (or similar casing) already exists.", parent=self.page3)
            return

        self.data.groups.add(new_group)
        self._groups_changed(select=new_group)
        self.new_group_entry.delete(0, tk.END)
        self.status_var.set(f"Added environment '{new_group}'.")

    def _pip_list(self, *options):
        """Runs 'pip list' and returns its entries. Raises on failure; call from a worker thread."""
        result = subprocess.run([sys.executable, '-m', 'pip', 'list', '--format=json', *options],
                                check=True, capture_output=True, text=True, encoding='utf-8', errors='replace',
                                startupinfo=self._get_startup_info())
        return json.loads(result.stdout)

    def _check_for_updates(self):
        if self.checking_updates: return
        self.checking_updates = True
        self.updates_button.config(state=tk.DISABLED)
        self.status_var.set("Checking PyPI for newer versions… this can take a minute.")
        threading.Thread(target=self._check_for_updates_thread, daemon=True).start()

    def _check_for_updates_thread(self):
        try:
            found = {normalize_name(p['name']): (p['version'], p['latest_version']) for p in self._pip_list('--outdated')}
            self.pip_queue.put(('updates_checked', found, None))
        except subprocess.CalledProcessError as e:
            self.pip_queue.put(('updates_checked', None, e.stderr.strip() or str(e)))
        except Exception as e:
            self.pip_queue.put(('updates_checked', None, str(e)))

    def update_package_statuses(self, packages_to_check=None):
        target_packages = packages_to_check if packages_to_check else list(self.data.packages.keys())
        if not target_packages:
            self.status_var.set("No packages to check.")
            return

        packages_for_thread = [pkg for pkg in target_packages if pkg not in self.active_tasks]
        if not packages_for_thread:
             print("Status check skipped: All target packages are currently being processed.")
             if not self.active_tasks and not any('status_update' in m for m in list(self.pip_queue.queue)):
                 self.refresh_button.config(state=tk.NORMAL)
             return

        self.status_var.set(f"Checking status for {len(packages_for_thread)} package(s)...")
        self.refresh_button.config(state=tk.DISABLED)

        thread = threading.Thread(target=self._check_statuses_thread, args=(packages_for_thread,), daemon=True)
        thread.start()

    def _check_statuses_thread(self, target_packages):
        results = {}
        error_msg = None
        try:
            installed_pips = {normalize_name(pkg['name']): pkg['version'] for pkg in self._pip_list()}

            for pkg_name in target_packages:
                norm_pkg_name = normalize_name(pkg_name)
                if norm_pkg_name in installed_pips:
                    results[pkg_name] = ('Installed', installed_pips[norm_pkg_name])
                else:
                    results[pkg_name] = ('Not Installed', None)

        except subprocess.CalledProcessError as e:
            reason = pip_error_line(e.stderr)
            print(f"Error checking statuses with 'pip list': {reason}")
            error_msg = f"Error checking package statuses: {reason}"
            results = {pkg_name: ('Error', None) for pkg_name in target_packages}
        except (FileNotFoundError, json.JSONDecodeError) as e:
            print(f"Error checking statuses with 'pip list': {e}")
            error_msg = f"Error checking package statuses: {e}"
            results = {pkg_name: ('Error', None) for pkg_name in target_packages}
        except Exception as e:
             print(f"Unexpected error during status check: {e}")
             error_msg = f"Unexpected error checking statuses: {e}"
             results = {pkg_name: ('Error', None) for pkg_name in target_packages}

        self.pip_queue.put(('status_update', results, error_msg))

    def _run_pip_action(self, action, package_names, group_context=None, temporary=False):
        packages_to_process = []
        for name in package_names:
            if name in self.active_tasks:
                 print(f"Skipping {action} for '{name}': Task already in progress.")
                 continue
            packages_to_process.append(name)
            self.active_tasks.add(name)
            self._update_ui_status(name, "Working...")

        if not packages_to_process:
             print("No packages to process for this action.")
             self._on_pips_tree_select()
             if group_context:
                 self._on_group_select()
             return

        self.status_var.set(f"Running {action} for {len(packages_to_process)} package(s)...")
        self._on_pips_tree_select()
        if group_context:
             self.install_group_button.config(state=tk.DISABLED)
             self.install_temp_button.config(state=tk.DISABLED)
             self.uninstall_group_button.config(state=tk.DISABLED)
             self.export_group_button.config(state=tk.DISABLED)

        command_base = [sys.executable, '-m', 'pip']
        if action == 'install':
            command = command_base + ['install'] + packages_to_process
        elif action == 'uninstall':
            command = command_base + ['uninstall', '-y'] + packages_to_process
        elif action == 'upgrade':
            command = command_base + ['install', '--upgrade'] + packages_to_process
        else:
            print(f"Unknown action: {action}")
            for name in packages_to_process:
                 self.active_tasks.discard(name)
                 if self.data.packages.get(name):
                      self.update_package_statuses([name])
                 else:
                      self._update_ui_status(name, "Error")

            self.status_var.set(f"Unknown action '{action}'.")
            self._on_pips_tree_select()
            if group_context:
                 self._on_group_select()
            return

        context = {'action': action, 'packages': packages_to_process, 'group': group_context, 'temporary': temporary}
        thread = threading.Thread(target=self._execute_pip_command_thread, args=(command, context), daemon=True)
        thread.start()

    def _installed_names(self):
        return {normalize_name(p['name']) for p in self._pip_list()}

    def _execute_pip_command_thread(self, command, context):
        action = context['action']
        packages = context['packages']
        print(f"Executing command: {' '.join(command)}")
        self.pip_lock.acquire()
        try:
            # What the list shows can be out of date, so ask pip what is really installed: only
            # packages this action adds are temporary, and anything already there must survive.
            before = self._installed_names() if context['temporary'] else None
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, encoding='utf-8', errors='replace',
                                       startupinfo=self._get_startup_info())
            stdout, stderr = process.communicate()
            return_code = process.returncode
            if before is not None:
                added = self._installed_names() - before
                self.pip_queue.put(('temp_installed', [p for p in packages if normalize_name(p) in added]))

            if return_code == 0:
                print(f"Action '{action}' for packages {packages} completed successfully.")
                self.pip_queue.put(('action_done', context, True, stdout))
            else:
                error_message = f"Error during {action} of {', '.join(packages)} (code {return_code}).\n\nStderr:\n{stderr}\n\nStdout:\n{stdout}"
                print(error_message)
                self.pip_queue.put(('action_error', context, error_message))

        except FileNotFoundError:
            python_exec = command[0]
            error_message = f"Error: '{python_exec}' or 'pip' command not found.\nIs Python ({python_exec}) correctly configured and in your system's PATH?"
            print(error_message)
            self.pip_queue.put(('action_error', context, error_message))
        except Exception as e:
            error_message = f"An unexpected error occurred during {action} of {', '.join(packages)}:\n{e}"
            print(error_message)
            self.pip_queue.put(('action_error', context, error_message))
        finally:
            self.pip_lock.release()
            self.pip_queue.put(('request_status_check', packages))

    def _process_pip_queue(self):
        try:
            while True:
                message = self.pip_queue.get_nowait()
                msg_type = message[0]

                if msg_type == 'updates_checked':
                    found, error_msg = message[1:]
                    self.checking_updates = False
                    self.updates_button.config(state=tk.NORMAL)
                    if error_msg:
                        self.status_var.set("Update check failed.")
                        messagebox.showerror("Update Check Failed", f"Could not check for newer versions. Check your internet connection and try again.\n\nDetails: {error_msg}", parent=self)
                    else:
                        self.outdated = found
                        self._populate_page1_tree()
                        count = sum(1 for name in self.data.packages if self._latest_version(name))
                        self.status_var.set(f"{count} package(s) in your list can be upgraded." if count else "Every installed package in your list is up to date.")

                elif msg_type == 'upgrade_all_progress':
                    self.status_var.set(message[1])

                elif msg_type == 'upgrade_all_done':
                    self._finish_upgrade_all(*message[1:])

                elif msg_type == 'export_versions':
                    self._finish_pinned_export(*message[1:])

                elif msg_type == 'needed_by':
                    callback, needed_by, error_msg = message[1:]
                    # Not called from here: its box would hold up this queue, and quitting ends it.
                    self.after(0, callback, needed_by, error_msg)

                elif msg_type == 'temp_installed':
                    self.temp_session_packages.update(message[1])

                elif msg_type == 'status_update':
                    results, error_msg = message[1:]
                    changed = False
                    processed_packages = set()
                    for pkg_name, (status, version) in results.items():
                        processed_packages.add(pkg_name)
                        if pkg_name in self.data.packages:
                            current_status = self.data.packages[pkg_name].get('status')
                            current_version = self.data.packages[pkg_name].get('version')
                            if current_status != status or current_version != version or current_status in ('Working...', 'Error'):
                                self.data.update_package_status(pkg_name, status, version)
                                changed = True
                        else:
                             print(f"Warning: Received status update for unmanaged package '{pkg_name}'")

                    if changed:
                        self._populate_page1_tree()
                        self.data.save_config()

                    self._enable_idle_buttons()

                    final_status_msg = f"Status check complete for {len(processed_packages)} package(s)."
                    if error_msg:
                         final_status_msg = error_msg
                    elif not self.active_tasks:
                        final_status_msg = "Ready"

                    self.status_var.set(final_status_msg)

                elif msg_type == 'request_status_check':
                    packages_to_check = message[1]
                    for pkg in packages_to_check: self.active_tasks.discard(pkg)
                    self._on_group_select()
                    self._on_pips_tree_select()
                    self.update_package_statuses(packages_to_check)

                elif msg_type == 'action_done':
                    context, success, output = message[1:]
                    action = context['action']
                    packages = context['packages']
                    if action == 'uninstall':
                        self.temp_session_packages.difference_update(packages)
                    self.status_var.set(f"Action '{action}' completed for {len(packages)} package(s). Checking status...")

                elif msg_type == 'action_error':
                    context, error_message = message[1:]
                    packages = context['packages']
                    action = context['action']
                    for pkg in packages:
                         self._update_ui_status(pkg, "Error")
                    messagebox.showerror(f"Pip Action Error ({action})", error_message, parent=self)
                    self.status_var.set(f"Action '{action}' failed for {len(packages)} package(s). Checking status...")

                elif msg_type == 'add_packages_from_load':
                     packages_to_add = message[1]
                     added_successfully = []
                     for name in packages_to_add:
                          if self.data.add_package(name):
                               added_successfully.append(name)
                     if added_successfully:
                          self.data.save_config()
                          self._populate_page3_list()
                          self._populate_page1_tree()
                          self.update_package_statuses(added_successfully)
                     else:
                          self._enable_idle_buttons()

                elif msg_type == 'load_complete':
                     added_count, error_msg = message[1:]
                     if error_msg:
                          messagebox.showerror("Load Error", error_msg, parent=self.page3)
                          self.status_var.set("Error loading installed packages.")
                     else:
                          messagebox.showinfo("Load Complete", f"Added {package_count(added_count, 'new')} from your environment to the managed list.", parent=self.page3)
                          self.status_var.set(f"Load complete. Added {package_count(added_count)}.")

                     self._enable_idle_buttons()

        except queue.Empty:
            pass
        except Exception as e:
             print(f"Error processing queue: {e}")
             self.status_var.set(f"Error processing background task: {e}")
             if not self.active_tasks:
                 self._enable_idle_buttons()

        self._poll_id = self.after(100, self._process_pip_queue)

    def destroy(self):
        if self._poll_id:
            self.after_cancel(self._poll_id)
            self._poll_id = None
        super().destroy()

    def _enable_idle_buttons(self):
        """Re-enables the refresh/load buttons once no task or status check is outstanding."""
        is_status_check_pending = any(m[0] == 'status_update' for m in list(self.pip_queue.queue))
        if not self.active_tasks and not is_status_check_pending:
            self.refresh_button.config(state=tk.NORMAL)
            self.load_installed_button.config(state=tk.NORMAL)

    def _quit_app(self):
        if self.quitting: return
        self.quitting = True
        self.uninstall_dropped = False
        if self.temp_session_packages:
            self._check_temp_packages()
        else:
            self._finish_quit()

    def _check_temp_packages(self):
        names = sorted(self.temp_session_packages)
        self.status_var.set("Checking whether other packages need the temporary packages…")
        focused = self.focus_get()
        self.status_bar.focus_set()
        try:
            self.status_bar.grab_set()  # no other box may open: the quit boxes would end up on top of it
        except tk.TclError:
            pass  # not possible while the window is minimized

        def finish(needed_by, error_msg):
            self.status_bar.grab_release()
            if focused:
                focused.focus_set()
            if self.temp_session_packages and names != sorted(self.temp_session_packages):
                self._check_temp_packages()  # an install or uninstall finished meanwhile
            else:
                self._finish_quit(needed_by_note(names, needed_by, error_msg))

        # Does not wait for a running pip change: that could keep the window open for minutes.
        threading.Thread(target=self._needed_by_thread, args=(names, finish, False), daemon=True).start()

    def _finish_quit(self, note=""):
        if self.active_tasks:
             if not messagebox.askyesno("Confirm Quit", f"{len(self.active_tasks)} package(s) are still being processed. Quit anyway?\n\nA temp session still installing will not be cleaned up.", parent=self):
                  self._cancel_quit()
                  return
        elif self.exporting:
             if not messagebox.askyesno("Confirm Quit", "An export is still running. Quit anyway?\n\nThe file will not be written.", parent=self):
                  self._cancel_quit()
                  return

        if self.temp_session_packages:
             names = sorted(self.temp_session_packages)
             if messagebox.askyesno("Temp Session Cleanup", f"Uninstall {len(names)} temporary package(s) before closing?\n\n{', '.join(names)}{note}",
                                    icon=messagebox.WARNING if note else messagebox.QUESTION,
                                    default=messagebox.NO if note else messagebox.YES, parent=self):
                  self.status_var.set("Uninstalling temporary packages…")
                  self.update_idletasks()
                  try:
                       result = subprocess.run([sys.executable, '-m', 'pip', 'uninstall', '-y'] + names,
                                               capture_output=True, text=True, encoding='utf-8', errors='replace',
                                               startupinfo=self._get_startup_info())
                       error_msg = result.stderr if result.returncode != 0 else None
                  except OSError as e:
                       error_msg = str(e) or type(e).__name__
                  if error_msg is not None:
                       messagebox.showerror("Cleanup Failed", f"Some temporary packages may still be installed.\n\n{error_msg}", parent=self)

        print("Saving configuration and exiting...")
        self.data.save_config()
        self.destroy()

    def _cancel_quit(self):
        self.quitting = False
        if self.uninstall_dropped:
            self.status_var.set("Uninstall canceled. Click Uninstall to try again.")
        elif self.active_tasks:
            self.status_var.set(f"{len(self.active_tasks)} package(s) are still being processed.")
        else:
            self.status_var.set("Ready")

def main():
    is_admin = False
    try:
        if platform.system() == "Windows":
            import ctypes
            is_admin = ctypes.windll.shell32.IsUserAnAdmin() != 0
        else:
            is_admin = os.getuid() == 0
    except (ImportError, AttributeError, Exception) as e:
        print(f"Could not determine admin status: {e}")
        is_admin = False

    if not is_admin:
        print("INFO: Application not running as administrator/root.")
        print("INFO: Installing or uninstalling packages might fail due to permissions.")

    app = PippyApp()
    app.mainloop()


def cli(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--version", action="version", version=f"Pippy {__version__}")
    parser.add_argument("command", nargs="?", choices=["selftest"],
                        help="run the built-in tests instead of opening the app")
    args = parser.parse_args(argv)
    if args.command == "selftest":
        import test_pippy
        return test_pippy.run()
    main()
    return 0


if __name__ == "__main__":
    sys.exit(cli())
