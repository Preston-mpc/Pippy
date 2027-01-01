"""Self-test for Pippy. Run: python pippy.py selftest

Uses a temporary config folder and a fake pip, so it never touches your package list or packages.
"""
import gc
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import unittest
from tkinter import ttk
from unittest import mock

import pippy


class CommandLineTests(unittest.TestCase):
    def test_help_and_version_exit_before_starting_the_app(self):
        for flag, expected in [("--help", "selftest"), ("--version", pippy.__version__)]:
            with self.subTest(flag=flag), mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                with self.assertRaises(SystemExit) as exit_info:
                    pippy.cli([flag])
                self.assertEqual(exit_info.exception.code, 0)
                self.assertIn(expected, out.getvalue())

    def test_unknown_arguments_are_usage_errors(self):
        for arg in ["selftes", "--unknown", "--ver"]:
            with self.subTest(arg=arg), mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                with self.assertRaises(SystemExit) as exit_info:
                    pippy.cli([arg])
                self.assertEqual(exit_info.exception.code, 2)
                self.assertIn(arg, err.getvalue())

    def test_dispatch(self):
        with mock.patch.object(pippy, "main") as gui, mock.patch("test_pippy.run", return_value=1) as tests:
            self.assertEqual(pippy.cli([]), 0)
            gui.assert_called_once_with()
            tests.assert_not_called()
            self.assertEqual(pippy.cli(["selftest"]), 1)
            tests.assert_called_once_with()
            gui.assert_called_once_with()


class FakePip:
    """Stands in for the subprocess module calls that Pippy makes."""

    def __init__(self, installed, outdated=()):
        self.installed = dict(installed)
        self.outdated = list(outdated)
        self.fail = False
        self.broken = set()  # names whose install fails
        self.needs = {}  # package -> the packages it needs
        self.show_error = None  # what a failing 'pip show' prints, or an exception it raises
        self.commands = []

    def _call(self, command):
        args = command[3:]  # drop: python -m pip
        self.commands.append(args)
        if self.fail:
            return 1, "", "simulated failure"
        if args[0] == "list":
            if "--outdated" in args:
                return 0, json.dumps(self.outdated), ""
            return 0, json.dumps([{"name": n, "version": v} for n, v in self.installed.items()]), ""
        names = [a for a in args[1:] if not a.startswith("-")]
        if args[0] == "show":
            return self._show(names)
        if args[0] == "install":
            if self.broken.intersection(names):
                return 1, "", "ERROR: No matching distribution\n\n[notice] A new release of pip is available\n"
            for name in names:
                if "--upgrade" in args or name not in self.installed:
                    self.installed[name] = "2.0"
        elif args[0] == "uninstall":
            for name in names:
                self.installed.pop(name, None)
        return 0, "", ""

    def _show(self, names):
        self.show_thread = threading.current_thread()
        if isinstance(self.show_error, Exception):
            raise self.show_error
        if self.show_error:
            return 1, "", self.show_error
        installed = {pippy.normalize_name(n): n for n in self.installed}
        found = [installed[pippy.normalize_name(n)] for n in names if pippy.normalize_name(n) in installed]
        if not found:
            return 1, "", f"WARNING: Package(s) not found: {', '.join(names)}\n"
        blocks = []
        for name in found:
            users = [n for n in self.installed if name in self.needs.get(n, ())]
            blocks.append(f"Name: {name}\nVersion: {self.installed[name]}\nLicense: Text\n---\nName: fake\nVersion: 1\n"
                          f"Requires: {', '.join(self.needs.get(name, ()))}\nRequired-by: {', '.join(users)}\n")
        return 0, "---\n".join(blocks), ""

    def run(self, command, check=False, **_):
        code, out, err = self._call(command)
        if check and code:
            raise subprocess.CalledProcessError(code, command, out, err)
        return subprocess.CompletedProcess(command, code, out, err)

    def popen(self, command, **_):
        code, out, err = self._call(command)
        return mock.Mock(returncode=code, communicate=lambda: (out, err))


class PippyTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = os.path.join(folder.name, "pip_manager_config.json")
        self.patch(pippy, "CONFIG_DIR", folder.name)
        self.patch(pippy, "CONFIG_FILE", self.config)
        self.patch(pippy, "print", lambda *a, **k: None, create=True)

    def patch(self, target, name, value, **kwargs):
        patcher = mock.patch.object(target, name, value, **kwargs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_config(self, packages, groups=("Tools",), **extra):
        data = {"packages": {n: {"groups": list(g), "status": s, "version": v} for n, (g, s, v) in packages.items()},
                "groups": list(groups), **extra}
        with open(self.config, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def read_config(self):
        with open(self.config, encoding="utf-8") as f:
            return json.load(f)


class DataTests(PippyTestCase):
    def assert_backed_up(self, raw):
        with open(self.config, "wb") as f:
            f.write(raw)
        data = pippy.PippyData()
        self.assertTrue(data.load_warning)
        data.save_config()
        with open(self.config + ".bad", "rb") as f:
            self.assertEqual(f.read(), raw)

    def test_unreadable_configs_are_backed_up(self):
        for raw in (b"{broken", b'{"packages": {"caf\xe9": {}}}', b"[]", b'{"packages": {"a": 1}}',
                    b'{"groups": "Tools"}', b'{"groups": ["Tools", null]}',
                    b'{"packages": {"rich": {"groups": "Tools"}}}',
                    b'{"packages": {"rich": {"groups": ["Tools", 1]}}}'):
            with self.subTest(raw=raw):
                self.assert_backed_up(raw)
                os.remove(self.config + ".bad")

    def test_second_backup_keeps_the_first(self):
        self.assert_backed_up(b"{first")
        with open(self.config, "wb") as f:
            f.write(b"{second")
        pippy.PippyData()
        with open(self.config + ".bad", "rb") as f:
            self.assertEqual(f.read(), b"{first")
        self.assertTrue(os.path.exists(self.config + ".2.bad"))

    def test_locked_config_is_never_overwritten(self):
        self.write_config({"rich": (["Tools"], "Installed", "1.0")})
        original = self.read_config()
        with mock.patch("builtins.open", side_effect=PermissionError("locked")):
            data = pippy.PippyData()
        self.assertTrue(data.load_warning)
        data.save_config()
        self.assertEqual(self.read_config(), original)

    def test_old_theme_name_still_works(self):
        self.write_config({}, settings={"theme": "pipboy"})
        self.assertEqual(pippy.PippyData().settings["theme"], "terminal")

    def test_package_count(self):
        self.assertEqual(pippy.package_count(0), "0 packages")
        self.assertEqual(pippy.package_count(1, "installed"), "1 installed package")
        self.assertEqual(pippy.package_count(2, "new"), "2 new packages")

    def test_export_file_name_keeps_letters_of_any_language(self):
        for group, expected in (("Data Analysis", "data_analysis"), ("データ分析", "データ分析"),
                                ("Données", "données"), ('a/b:c\\d*e?"<>|f', "a_b_c_d_e_f")):
            with self.subTest(group=group):
                self.assertEqual(pippy.export_filename(group), f"requirements_{expected}.txt")

    def test_package_names(self):
        for good in ("requests", "scikit-learn", "zope.interface", "A1"):
            self.assertTrue(pippy.is_valid_package_name(good), good)
        for bad in ("", "--index-url=x", "a==1", "a b", "../x", "-r", "a\n"):
            self.assertFalse(pippy.is_valid_package_name(bad), bad)
        self.assertEqual(pippy.normalize_name("Scikit_Learn"), "scikit-learn")


class AppTests(PippyTestCase):
    def start(self, packages, installed, outdated=(), groups=("Tools",)):
        self.write_config(packages, groups)
        self.pip = FakePip(installed, outdated)
        self.patch(pippy.subprocess, "run", self.pip.run)
        self.patch(pippy.subprocess, "Popen", self.pip.popen)
        self.boxes = []
        for name in ("showerror", "showwarning", "showinfo"):
            self.patch(pippy.messagebox, name, lambda *a, _n=name, **k: self.boxes.append((_n, *a)))
        self.patch(pippy.messagebox, "askyesno", mock.Mock(return_value=True))
        try:
            self.app = pippy.PippyApp()
        except tk.TclError as e:
            self.skipTest(f"no display: {e}")
        self.closed = False
        self.addCleanup(self.close)

    def close(self):
        """Frees the window here: if a later test's worker thread collects it instead, Tcl aborts the whole run."""
        if not self.closed:
            self.app.destroy()
        self.app = None
        gc.collect()

    def settle(self, seconds=0.5):
        """Lets worker threads finish and the 100 ms queue poll pick up their results."""
        end = time.time() + seconds
        while time.time() < end or self.app.active_tasks:
            self.app.update()
            time.sleep(0.01)
            self.assertLess(time.time(), end + 10, "background work never finished")

    def test_f5_uses_the_refresh_button_on_every_page(self):
        self.start({"rich": (["Tools"], "Not Installed", None)}, {})
        self.settle()
        refresh = mock.Mock(return_value=None)
        self.app.refresh_button.config(command=refresh)
        for page in (self.app.page1, self.app.page2, self.app.page3):
            self.app.notebook.select(page)
            self.app.update()
            page.focus_force()
            self.app.update()
            page.event_generate("<F5>")
            refresh.assert_called_once_with()
            self.app.refresh_button.config(state=tk.DISABLED)
            page.event_generate("<F5>")
            refresh.assert_called_once_with()
            self.app.refresh_button.config(state=tk.NORMAL)
            refresh.reset_mock()

    def pick_group(self, name="Tools"):
        self.app._populate_group_listbox(select=name)
        self.app._on_group_select()

    def quit(self):
        """Quits and waits until the window is gone: with temp packages, pip is asked about them first."""
        self.closed = True
        self.app._quit_app()
        end = time.time() + 10
        try:
            while time.time() < end:
                self.app.update()
                self.app.winfo_exists()  # raises once the window is gone; update() does not
                time.sleep(0.01)
        except tk.TclError:
            return
        self.fail("the app never closed")

    def test_temp_session_keeps_packages_that_were_already_there(self):
        self.start({"rich": (["Tools"], "Not Installed", None), "flask": (["Tools"], "Not Installed", None)}, {"rich": "1.0"})
        self.pick_group()
        self.app._install_temp_group()  # before the start-up status check has corrected 'rich'
        self.settle()
        self.assertEqual(self.app.temp_session_packages, {"flask"})
        self.quit()
        self.assertEqual(self.pip.installed, {"rich": "1.0"})

    def test_temp_session_does_nothing_if_pip_list_fails(self):
        self.start({"rich": (["Tools"], "Not Installed", None)}, {"rich": "1.0"})
        self.settle()
        self.app.data.packages["rich"]["status"] = "Not Installed"
        self.pip.fail = True
        self.pick_group()
        self.app._install_temp_group()
        self.settle()
        self.assertEqual(self.app.temp_session_packages, set())
        self.assertFalse([c for c in self.pip.commands if c[0] == "install"])

    def test_pip_is_never_uninstalled(self):
        self.start({"pip": (["Tools"], "Installed", "26.0"), "rich": (["Tools"], "Installed", "1.0")}, {"pip": "26.0", "rich": "1.0"})
        self.settle()
        self.app.pips_tree.focus("pip")
        self.app._on_pips_tree_select()
        self.assertEqual(str(self.app.uninstall_button["state"]), "disabled")
        self.pick_group()
        self.app._uninstall_selected_group()
        self.settle()
        self.assertEqual(self.pip.installed, {"pip": "26.0"})

    def start_needed(self, needs=None, **versions):
        """Everything is installed and in 'Tools', except names starting with 'other'. By default pandas needs numpy."""
        versions = versions or {"numpy": "2.0", "pandas": "2.3"}
        self.start({n: ([] if n.startswith("other") else ["Tools"], "Installed", v) for n, v in versions.items()}, versions)
        self.pip.needs = needs or {"pandas": ["numpy"]}
        self.settle()

    def uninstall(self, name):
        """Clicks Uninstall for one package and returns the confirm box's text."""
        self.app.pips_tree.focus(name)
        self.app._on_pips_tree_select()
        self.app.uninstall_button.invoke()
        self.assertEqual(str(self.app.uninstall_button["state"]), "disabled")
        self.settle()
        return pippy.messagebox.askyesno.call_args[0][1]

    def uninstall_commands(self):
        return [c for c in self.pip.commands if c[0] == "uninstall"]

    def test_uninstall_names_the_packages_that_need_it(self):
        self.start_needed()
        pippy.messagebox.askyesno.return_value = False
        self.assertEqual(self.uninstall("numpy"), "Are you sure you want to uninstall 'numpy'?\n\n"
                                                  "pandas needs this package and may stop working without it.")
        self.assertEqual(pippy.messagebox.askyesno.call_args[1]["icon"], "warning")
        self.assertEqual(pippy.messagebox.askyesno.call_args[1]["default"], "no")
        self.assertIsNot(self.pip.show_thread, threading.main_thread())
        self.assertEqual(self.uninstall_commands(), [])
        self.assertEqual(self.app.pips_tree.set("numpy", "Status"), "Installed")
        self.assertEqual(str(self.app.uninstall_button["state"]), "normal")
        self.assertEqual(self.uninstall("pandas"), "Are you sure you want to uninstall 'pandas'?")
        pippy.messagebox.askyesno.return_value = True
        self.uninstall("numpy")
        self.assertEqual(self.pip.installed, {"pandas": "2.3"})

    def test_uninstalling_both_together_gives_no_warning(self):
        self.start_needed()
        self.pick_group()
        self.app.uninstall_group_button.invoke()
        self.settle()
        self.assertEqual(pippy.messagebox.askyesno.call_args[0][1], "Uninstall 2 installed packages from environment 'Tools'?")
        self.assertEqual(self.pip.installed, {})

    def test_environment_uninstall_names_only_packages_outside_it(self):
        self.start_needed({"pandas": ["Num_Py"], "other-lib": ["Num_Py", "pandas"]},
                          **{"Num_Py": "2.0", "pandas": "2.3", "other-lib": "1.0"})
        self.pick_group()
        self.app.uninstall_group_button.invoke()
        self.assertEqual(str(self.app.uninstall_group_button["state"]), "disabled")
        self.settle()
        question = pippy.messagebox.askyesno.call_args[0][1]
        self.assertIn("may stop working:\nNum_Py: needed by other-lib\npandas: needed by other-lib", question)
        self.assertEqual(self.pip.installed, {"other-lib": "1.0"})

    def test_failed_needed_by_check_still_lets_you_decide(self):
        self.start_needed()
        pippy.messagebox.askyesno.return_value = False
        for error, reason in (("ERROR: broken pip\n", "ERROR: broken pip"), (OSError(), "OSError"),
                              (subprocess.TimeoutExpired("pip", 1), "pip took too long to answer.")):
            with self.subTest(reason=reason):
                self.pip.show_error = error
                question = self.uninstall("numpy")
                self.assertIn("Could not check whether other packages need this. You can still uninstall.", question)
                self.assertTrue(question.endswith(f"Details: {reason}"), question)
        pippy.messagebox.askyesno.return_value = True
        self.uninstall("numpy")
        self.assertEqual(self.pip.installed, {"pandas": "2.3"})

    def test_package_that_is_already_gone_is_not_a_failed_check(self):
        self.start_needed()
        self.pip.installed.pop("numpy")
        self.assertEqual(self.uninstall("numpy"), "Are you sure you want to uninstall 'numpy'?")

    def test_one_uninstall_check_at_a_time(self):
        self.start_needed()
        self.app.pips_tree.focus("numpy")
        self.app._uninstall_selected_page1()
        self.app.pips_tree.focus("pandas")
        self.app._on_pips_tree_select()
        self.assertEqual(str(self.app.uninstall_button["state"]), "disabled")
        self.app._uninstall_selected_page1()
        self.settle()
        self.assertEqual(pippy.messagebox.askyesno.call_count, 1)
        self.assertEqual(self.pip.installed, {"pandas": "2.3"})

    def start_temp(self):
        """A temp session has installed numpy; pandas was already there and needs it."""
        self.start_needed()
        self.app.temp_session_packages = {"numpy"}

    def test_temp_cleanup_names_the_packages_that_need_it(self):
        self.start_temp()
        self.quit()
        self.assertIn("numpy\n\npandas needs this package", pippy.messagebox.askyesno.call_args[0][1])
        self.assertIsNot(self.pip.show_thread, threading.main_thread())
        self.assertEqual(self.pip.installed, {"pandas": "2.3"})

    def test_temp_cleanup_checks_again_when_the_packages_change(self):
        self.start_temp()
        self.app._quit_app()
        self.app._quit_app()  # a second click on close
        self.app.temp_session_packages.add("pandas")
        self.quit()
        self.assertEqual([c for c in self.pip.commands if c[0] == "show"], [["show", "numpy"], ["show", "numpy", "pandas"]])
        self.assertNotIn("need", pippy.messagebox.askyesno.call_args[0][1])
        self.assertEqual(self.pip.installed, {})

    def test_quitting_drops_an_uninstall_that_was_not_confirmed(self):
        self.start_temp()
        pippy.messagebox.askyesno.return_value = False
        self.app.pips_tree.focus("pandas")
        self.app._uninstall_selected_page1()
        self.app.quitting = True
        self.settle()
        pippy.messagebox.askyesno.assert_not_called()
        self.assertEqual(self.uninstall_commands(), [])
        self.app.quitting = False
        self.app.active_tasks.add("numpy")
        self.app._finish_quit()  # answered No: the app stays usable
        self.app.active_tasks.clear()
        self.assertFalse(self.app.quitting)
        self.assertIn("Uninstall canceled", self.app.status_var.get())

    def test_window_is_blocked_during_the_temp_check(self):
        self.start_temp()
        self.app.pips_tree.focus_force()
        self.app._quit_app()
        self.assertEqual(self.app.grab_current(), self.app.status_bar)
        self.app.exporting = True  # so quitting asks, and No keeps the app open
        pippy.messagebox.askyesno.return_value = False
        self.settle()
        self.assertIsNone(self.app.grab_current())
        self.assertFalse(self.app.quitting)

    def test_cleanup_that_cannot_start_still_closes(self):
        self.start_temp()
        run = self.pip.run

        def broken(command, **options):
            if "uninstall" in command:
                raise OSError("no python")
            return run(command, **options)

        self.patch(pippy.subprocess, "run", broken)
        self.quit()
        self.assertEqual([box[:2] for box in self.boxes], [("showerror", "Cleanup Failed")])

    def test_needed_by_note_stays_short(self):
        names = [f"package-{n:03}" for n in range(60)]
        note = pippy.needed_by_note(names, {name: names for name in names})
        self.assertEqual(len(note.splitlines()), 14)
        self.assertTrue(note.endswith("package-009 and 50 more\nand 50 more"))
        self.assertIn("package-039 and 20 more need this package", pippy.needed_by_note(["a"], {"a": names}))

    def test_outdated_packages_are_shown_until_upgraded(self):
        self.start({"rich": ([], "Installed", "1.0"), "flask": ([], "Installed", "3.0")}, {"rich": "1.0", "flask": "3.0"},
                   outdated=[{"name": "Rich", "version": "1.0", "latest_version": "2.0"}])
        self.settle()
        self.app._check_for_updates()
        self.settle()
        self.assertEqual(self.app.pips_tree.set("rich", "Latest"), "2.0")
        self.assertEqual(self.app.pips_tree.set("flask", "Latest"), "")
        self.app.pips_tree.focus("rich")
        self.app._upgrade_selected_page1()
        self.settle()
        self.assertEqual(self.app.pips_tree.set("rich", "Version"), "2.0")
        self.assertEqual(self.app.pips_tree.set("rich", "Latest"), "")

    def start_outdated(self, *names):
        """Starts with these packages at 1.0 plus an up-to-date 'six', and checks for updates (latest: 2.0)."""
        versions = {**{name: "1.0" for name in names}, "six": "2.0"}
        self.start({n: ([], "Installed", v) for n, v in versions.items()}, versions,
                   outdated=[{"name": n, "version": "1.0", "latest_version": "2.0"} for n in names])
        self.settle()
        self.app._check_for_updates()
        self.settle()

    def upgrade_commands(self):
        return [c for c in self.pip.commands if c[0] == "install"]

    def test_upgrade_all_upgrades_every_outdated_package(self):
        self.start_outdated("rich", "flask")
        self.app.upgrade_all_button.invoke()
        self.assertEqual(str(self.app.upgrade_all_button["state"]), "disabled")
        self.settle()
        question = pippy.messagebox.askyesno.call_args[0][1]
        self.assertIn("2 packages", question)
        self.assertIn("flask, rich", question)
        self.assertEqual(self.upgrade_commands(), [["install", "--upgrade", "flask"], ["install", "--upgrade", "rich"]])
        for name in ("rich", "flask"):
            self.assertEqual(self.app.pips_tree.set(name, "Version"), "2.0")
            self.assertEqual(self.app.pips_tree.set(name, "Latest"), "")
        self.assertEqual(str(self.app.upgrade_all_button["state"]), "disabled")
        self.assertEqual(self.boxes, [])

    def test_upgrade_all_continues_after_a_failure(self):
        self.start_outdated("rich", "flask")
        self.pip.broken = {"flask"}
        self.app.upgrade_all_button.invoke()
        self.settle()
        self.assertEqual(self.pip.installed, {"rich": "2.0", "flask": "1.0", "six": "2.0"})
        self.assertEqual([box[:2] for box in self.boxes], [("showerror", "Upgrade Failed")])
        self.assertIn("flask: ERROR: No matching distribution", self.boxes[0][2])
        self.assertNotIn("rich", self.boxes[0][2])
        self.assertEqual(self.app.pips_tree.item("flask", "values"), ("flask", "Installed", "1.0", "2.0"))
        self.assertEqual(self.app.pips_tree.set("rich", "Latest"), "")
        self.assertEqual(str(self.app.upgrade_all_button["state"]), "normal")

    def test_upgrade_all_needs_outdated_packages_and_a_yes(self):
        self.start_outdated()
        self.assertEqual(str(self.app.upgrade_all_button["state"]), "disabled")
        self.app.outdated = {"six": ("2.0", "3.0")}
        self.app._populate_page1_tree()
        self.assertEqual(str(self.app.upgrade_all_button["state"]), "normal")
        pippy.messagebox.askyesno.return_value = False
        self.app.upgrade_all_button.invoke()
        self.settle()
        self.assertEqual(self.upgrade_commands(), [])
        self.assertEqual(self.app.active_tasks, set())

    def test_upgrade_all_runs_once_at_a_time(self):
        self.start_outdated("rich", "flask")
        self.assertEqual(self.app.pips_tree.focus(), "")
        self.app.upgrade_all_button.invoke()
        self.assertEqual(self.app.pips_tree.selection(), ("flask",))
        self.app.outdated["six"] = ("2.0", "3.0")  # an update check that finishes during the run
        self.app._populate_page1_tree()
        self.assertEqual(str(self.app.upgrade_all_button["state"]), "disabled")
        self.settle()
        self.assertEqual(str(self.app.upgrade_all_button["state"]), "normal")

    def test_upgrade_all_messages_stay_short(self):
        names = [f"package-{n:03}" for n in range(60)]
        self.assertTrue(pippy.name_list(names).endswith("package-039 and 20 more"))
        self.assertEqual(pippy.name_list(names[:40]), ", ".join(names[:40]))
        self.assertEqual(pippy.pip_error_line(""), "pip gave no reason.")
        self.assertEqual(len(pippy.pip_error_line("ERROR: " + "x" * 999)), 200)

    def test_failed_update_check_reports_and_can_be_retried(self):
        self.start({"rich": ([], "Installed", "1.0")}, {"rich": "1.0"})
        self.settle()
        self.pip.fail = True
        self.app._check_for_updates()
        self.settle()
        self.assertEqual(self.boxes[-1][:2], ("showerror", "Update Check Failed"))
        self.assertEqual(str(self.app.updates_button["state"]), "normal")

    def test_rename_and_delete_environment(self):
        self.start({"rich": (["Tools"], "Installed", "1.0")}, {"rich": "1.0"}, groups=("Tools", "Web"))
        self.settle()
        self.pick_group()
        with mock.patch.object(pippy.simpledialog, "askstring", return_value="web"):
            self.app._rename_selected_group()  # clashes with 'Web'
        self.assertEqual(self.app.data.groups, {"Tools", "Web"})
        with mock.patch.object(pippy.simpledialog, "askstring", return_value=" Terminal "):
            self.app._rename_selected_group()
        self.assertEqual(self.read_config()["groups"], ["Terminal", "Web"])
        self.assertEqual(self.read_config()["packages"]["rich"]["groups"], ["Terminal"])
        self.app._delete_selected_group()
        self.assertEqual(self.read_config()["groups"], ["Web"])
        self.assertEqual(self.read_config()["packages"]["rich"]["groups"], [])
        self.assertEqual(set(self.app.group_checkboxes), {"Web"})
        self.assertEqual(self.pip.installed, {"rich": "1.0"})

    def export(self, pin, existing=None):
        """Exports 'Tools' and returns the lines that are not comments, or None if no file was written."""
        path = os.path.join(pippy.CONFIG_DIR, "out.txt")
        if existing is not None:
            with open(path, "w", encoding="utf-8") as f:
                f.write(existing)
        self.pick_group()
        self.app.pin_versions.set(pin)
        self.pip.commands.clear()
        with mock.patch.object(pippy.filedialog, "asksaveasfilename", return_value=path):
            self.app.export_group_button.invoke()
        if pin:
            self.assertEqual(str(self.app.export_group_button["state"]), "disabled")
            self.pick_group("Web")  # another environment must not allow a second export meanwhile
            self.assertEqual(str(self.app.export_group_button["state"]), "disabled")
        self.settle()
        self.assertEqual(str(self.app.export_group_button["state"]), "normal")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return [line for line in f.read().splitlines() if line and not line.startswith("#")]

    def test_package_lists_ignore_capitals(self):
        names = ["requests", "PyYAML", "attrs", "Jinja2"]
        self.start({name: (["Tools"], "Installed", "1.0") for name in names}, dict.fromkeys(names, "1.0"))
        self.settle()
        self.app.outdated = {pippy.normalize_name(name): ("1.0", "2.0") for name in names}
        expected = ["attrs", "Jinja2", "PyYAML", "requests"]
        self.assertEqual(list(self.app.pips_tree.get_children()), expected)
        self.assertEqual(list(self.app.manage_pkg_listbox.get(0, tk.END)), expected)
        self.assertEqual(self.app.data.get_packages_in_group("Tools"), expected)
        self.assertEqual(self.app._upgradable_packages(), expected)

    def test_added_package_is_selected(self):
        self.start({"attrs": ([], "Installed", "1.0"), "PyYAML": ([], "Installed", "1.0")}, {"attrs": "1.0", "PyYAML": "1.0"})
        self.settle()
        self.patch(pippy.simpledialog, "askstring", lambda *a, **k: "Babel")
        self.app._add_package_dialog()
        self.settle()
        listbox = self.app.manage_pkg_listbox
        self.assertEqual([listbox.get(i) for i in listbox.curselection()], ["Babel"])

    def test_failed_pip_list_shows_the_reason(self):
        self.start({"rich": (["Tools"], "Installed", "1.0")}, {"rich": "1.0"})
        self.settle()
        self.pip.fail = True
        self.app.update_package_statuses()
        self.settle()
        self.assertIn("simulated failure", self.app.status_var.get())
        self.app._load_from_installed()
        self.settle()
        self.assertEqual(self.boxes[-1][:2], ("showerror", "Load Error"))
        self.assertIn("simulated failure", self.boxes[-1][2])

    def start_export(self):
        """Three packages in 'Tools': one saved with an old version, one spelled differently by pip, one not installed."""
        self.start({"rich": (["Tools", "Web"], "Installed", "0.9"), "Scikit_Learn": (["Tools"], "Installed", "1.5"),
                    "flask": (["Tools"], "Not Installed", None)},
                   {"rich": "1.0", "scikit-learn": "1.5"}, groups=("Tools", "Web"))
        self.settle()
        self.app.data.packages["rich"]["version"] = "0.9"  # the start-up check corrected it; make it stale again

    def test_export_pins_installed_versions(self):
        self.start_export()
        self.assertTrue(self.app.pin_versions.get())
        self.assertEqual(sorted(self.export(pin=True)), ["Scikit_Learn==1.5", "flask", "rich==1.0"])
        self.assertEqual([box[:2] for box in self.boxes], [("showinfo", "Export Successful")])
        self.assertIn("1 of 3 package(s) not pinned, because they are not installed: flask", self.boxes[0][2])

    def test_export_says_nothing_about_pins_when_all_are_pinned(self):
        self.start_export()
        self.pip.installed["flask"] = "3.0"
        self.assertEqual(sorted(self.export(pin=True)), ["Scikit_Learn==1.5", "flask==3.0", "rich==1.0"])
        self.assertNotIn("not pinned", self.boxes[0][2])

    def test_export_with_nothing_installed_reports_every_package(self):
        self.start_export()
        self.pip.installed.clear()
        self.assertEqual(sorted(self.export(pin=True)), ["Scikit_Learn", "flask", "rich"])
        self.assertIn("3 of 3 package(s) not pinned", self.boxes[0][2])

    def test_single_package_export_uses_singular(self):
        self.start({"rich": (["Tools"], "Installed", "1.0")}, {"rich": "1.0"}, groups=("Tools",))
        self.settle()
        self.export(pin=False)
        self.assertIn("exported 1 package for", self.boxes[0][2])

    def test_plain_export_writes_names_only(self):
        self.start_export()
        self.assertEqual(sorted(self.export(pin=False)), ["Scikit_Learn", "flask", "rich"])
        self.assertEqual(self.pip.commands, [])
        self.assertNotIn("not pinned", self.boxes[0][2])

    def test_failed_pinned_export_keeps_the_existing_file(self):
        self.start_export()
        self.pip.fail = True
        self.assertEqual(self.export(pin=True, existing="keep me\n"), ["keep me"])
        self.assertEqual([box[:2] for box in self.boxes], [("showerror", "Export Error")])
        self.assertIn("simulated failure", self.boxes[0][2])

    def test_pinned_export_never_falls_back_to_plain_names(self):
        self.start_export()
        self.patch(self.app, "_pip_list", mock.Mock(side_effect=OSError()))  # an error without a message
        self.assertIsNone(self.export(pin=True))
        self.assertEqual([box[:2] for box in self.boxes], [("showerror", "Export Error")])

    def test_pinned_export_waits_for_upgrade_all(self):
        self.start_export()
        self.pick_group()
        self.pip.commands.clear()
        self.app.upgrading_all = True
        path = os.path.join(pippy.CONFIG_DIR, "out.txt")
        with mock.patch.object(pippy.filedialog, "asksaveasfilename", return_value=path):
            self.app.export_group_button.invoke()
        self.settle()
        self.assertEqual(self.pip.commands, [])
        self.pip.installed["rich"] = "2.0"
        self.app.upgrading_all = False
        self.settle()
        with open(path, encoding="utf-8") as f:
            self.assertIn("rich==2.0\n", f.read())

    def test_quit_asks_while_an_export_is_running(self):
        self.start_export()
        self.app.exporting = True
        pippy.messagebox.askyesno.return_value = False
        with mock.patch.object(self.app, "destroy") as destroy:
            self.app._quit_app()
        destroy.assert_not_called()
        self.assertIn("An export is still running", pippy.messagebox.askyesno.call_args[0][1])

    def test_no_button_is_cut_off(self):
        self.start({"rich": (["Tools"], "Installed", "1.0")}, {"rich": "1.0"}, groups=pippy.DEFAULT_GROUPS)

        def buttons(widget):
            for child in widget.winfo_children():
                if isinstance(child, (ttk.Button, ttk.Checkbutton)) and child.winfo_ismapped():
                    yield child
                yield from buttons(child)

        for theme in pippy.THEMES:
            self.app.data.settings["theme"] = theme
            self.app._apply_theme()
            for size in ("{}x{}".format(*pippy.MIN_SIZE), "850x650"):
                self.app.geometry(size)
                for page in (self.app.page1, self.app.page2, self.app.page3):
                    self.app.notebook.select(page)
                    self.settle(0.1)
                    right = page.winfo_rootx() + page.winfo_width()
                    bottom = page.winfo_rooty() + page.winfo_height()
                    for button in buttons(self.app):
                        with self.subTest(theme=theme, size=size, button=button["text"]):
                            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                            self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
                            self.assertLessEqual(button.winfo_rootx() + button.winfo_width(), right)
                            self.assertLessEqual(button.winfo_rooty() + button.winfo_height(), bottom)


def run():
    """Runs every test, prints 'SELFTEST passed/total' and returns the exit code."""
    suite = unittest.defaultTestLoader.loadTestsFromName(__name__)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    bad = len({str(getattr(t, "test_case", t)) for t, _ in result.failures + result.errors})
    print(f"SELFTEST {result.testsRun - bad - len(result.skipped)}/{result.testsRun}")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(run())
