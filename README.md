# Pippy

A small desktop app for managing `pip` packages. Keep a list of the packages you care about, sort them
into environments (e.g. Data Analysis, Networking), then install, uninstall or export a whole environment
in one click.

An environment here is a named set of packages, not a virtualenv. Installs always go into the Python you
launch the app with (see [Usage](#usage)).

No third-party dependencies: just the Python standard library.

![The package list, with two packages that have newer versions](images/classic.png)

| Environments | Retro Terminal theme |
|---|---|
| ![The environments page](images/environments.png) | ![The package list in the Retro Terminal theme](images/terminal.png) |

## Features

Press **F5** on any page to refresh package statuses. The shortcut is inactive while **Refresh Statuses** is disabled.

- **Pips on the Fly**: see the status and version of every package in your list; install, upgrade or uninstall the selected one.
- **Check for Updates**: asks PyPI for newer versions and shows them in the Latest column. **Upgrade all** then upgrades every one of them; if one fails, the rest still go through.
- **Install Environments**: install or uninstall every package in an environment, export it as a requirements file (with exact versions, or names only), or rename or delete it.
- **Temp Session**: installs an environment for now, and offers to uninstall it when you quit. Packages you already had are never touched.
- **Manage Pip List**: add packages by name or load the ones already installed, create environments and assign packages to them.
- **Themes**: switch between Classic and Retro Terminal under Settings > Theme.

## Requirements

- Python 3.8+ with Tkinter (included in the official Windows and macOS installers; on Debian/Ubuntu: `sudo apt install python3-tk`)
- `pip` available as `python -m pip`

## Usage

Download or clone this repository, then:

```bash
python pippy.py
```

Use `python pippy.py --help` for the command list or `python pippy.py --version` to check the version.

Pippy manages the Python you launch it with. To manage a virtual environment, use that environment's Python:

```bash
path/to/venv/bin/python pippy.py          # macOS, Linux
path\to\venv\Scripts\python.exe pippy.py  # Windows
```

Installing into a system-wide Python may need administrator or root rights. Some Linux distributions block
it completely; use a virtual environment there.

## Your data

Your list and settings are saved as `pip_manager_config.json` in:

| OS | Folder |
|---|---|
| Windows | `%LOCALAPPDATA%\PipManagerGUI\` |
| macOS | `~/Library/Application Support/PipManagerGUI/` |
| Linux | `~/.config/PipManagerGUI/` |

If the file can't be read, Pippy tells you and keeps it with a `.bad` ending instead of overwriting it.

## Good to know

- Use plain package names. Version specifiers such as `pkg==1.2` are not supported in your list. Exported files pin the installed versions unless you untick **Pin versions when exporting**; packages that aren't installed are written without a version.
- Uninstalling a package leaves its dependencies in place, including after a temp session. Before you confirm, Pippy names the installed packages that need what you are removing.
- Pippy won't uninstall pip itself.
- Developed and tested on Windows. macOS and Linux should work but are untested.

## Tests

```bash
python pippy.py selftest
```

The tests use a temporary folder and a fake pip, so they never change your packages or your list.

## License

[MIT](LICENSE)
