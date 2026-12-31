"""Self-test for Pippy. Run: python pippy.py selftest

Uses a temporary config folder and a fake pip, so it never touches your package list or packages.
"""
import gc
import json
import os
import subprocess
import tempfile
import time
import tkinter as tk
import unittest
from tkinter import ttk
from unittest import mock

import pippy


class FakePip:
    """Stands in for the subprocess module calls that Pippy makes."""

    def __init__(self, installed, outdated=()):
        self.installed = dict(installed)
        self.outdated = list(outdated)
        self.fail = False
        self.broken = set()  # names whose install fails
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
        for raw in (b"{broken", b'{"packages": {"caf\xe9": {}}}', b"[]", b'{"packages": {"a": 1}}'):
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

    def pick_group(self, name="Tools"):
        self.app._populate_group_listbox(select=name)
        self.app._on_group_select()

    def quit(self):
        self.closed = True
        self.app._quit_app()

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
