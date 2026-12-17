"""Проверки окна Tkinter и действий пользователя."""

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    import tkinter as tk

    from pt_debugger.gui import DebuggerWindow
except ImportError:
    tk = None


@unittest.skipIf(tk is None, "Требуется Tkinter")
class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.app = tk.Tk()
        except tk.TclError as error:
            raise unittest.SkipTest(f"Дисплей недоступен: {error}") from error
        cls.app.withdraw()
        cls.addClassCleanup(cls.app.destroy)

    def setUp(self):
        self.root = tk.Toplevel(self.app)
        self.root.withdraw()
        self.window = DebuggerWindow(self.root)
        self.addCleanup(self.window.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.script = str(Path(folder.name, "app.py").resolve())
        Path(self.script).write_text("value = 42\nprint(value)\n", encoding="utf-8")

    def wait_for(self, condition):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            self.root.after_cancel(self.window.poll_id)
            self.window.poll_events()
            if condition():
                return
            time.sleep(0.01)
        self.fail(f"Ожидание окна истекло: {self.window.status.get()}")

    def test_debug_from_the_window(self):
        window = self.window
        with patch("pt_debugger.gui.filedialog.askopenfilename", return_value=self.script):
            window.choose_file(entry=True)
        self.assertIn("value = 42", window.source.get("1.0", "end"))
        with patch.object(window.source, "index", return_value="2.1"):
            window.source_click(SimpleNamespace(x=1, y=1))
        self.assertIn((self.script, 2), window.points)
        window.start_button.invoke()
        self.wait_for(lambda: window.frames and window.frames[0]["line"] == 1)
        self.assertTrue(window.start_button.instate(["disabled"]))
        self.assertTrue(window.step_buttons[0].instate(["!disabled"]))
        self.assertEqual(str(window.source.tag_ranges("current")[0]), "1.0")

        window.step_buttons[0].invoke()
        self.wait_for(lambda: window.frames and window.frames[0]["line"] == 2)
        self.assertEqual(window.status.get(), "Точка останова")
        self.assertIn(("value", "int", "42"), [window.locals.item(row, "values")
                                               for row in window.locals.get_children()])
        window.breakpoints.selection_set(window.breakpoints.get_children()[0])
        window.open_breakpoint()
        window.remove_breakpoint()
        self.wait_for(lambda: not window.points and not window.pending)
        window.step_buttons[0].invoke()
        self.wait_for(lambda: window.session is None)
        self.assertIn("42", window.output.get("1.0", "end"))
        self.assertTrue(window.step_buttons[0].instate(["disabled"]))

    def test_invalid_inputs_and_stop(self):
        window = self.window
        window.args.set('"')
        window.start()
        self.assertIn("кавычки", window.status.get())
        window.args.set("")
        window.start()
        self.assertIn("Укажите файл", window.status.get())
        self.assertFalse(window.open_source(self.script + ".bad"))
        window.open_source(self.script)
        window.toggle_breakpoint(self.script, 100)
        self.assertIn("исполняемого кода", window.status.get())
        window.toggle_breakpoint(self.script, 1)
        window.breakpoints.selection_set(window.breakpoints.get_children()[0])
        window.remove_breakpoint()
        self.assertFalse(window.points)
        window.target.set(self.script)
        window.start()
        self.wait_for(lambda: window.frames)
        window.stop_button.invoke()
        self.assertIsNone(window.session)
        self.assertFalse(window.frames)

    def test_program_error_in_output(self):
        Path(self.script).write_text("raise ValueError('example')\n", encoding="utf-8")
        window = self.window
        window.target.set(self.script)
        window.start()
        self.wait_for(lambda: window.frames)
        window.resume("continue")
        self.wait_for(lambda: window.session is None)
        output = window.output.get("1.0", "end")
        self.assertIn("ValueError: example", output)
        self.assertNotIn("Traceback", output)

    def test_reload_same_file_when_opened_and_launched(self):
        window = self.window
        path = Path(self.script)
        with patch("pt_debugger.gui.filedialog.askopenfilename", return_value=self.script):
            window.choose_file(entry=True)
            window.start()
            self.wait_for(lambda: window.frames)
            window.stop()
            path.write_text("# новая версия\nvalue = 7\n", encoding="utf-8")
            window.choose_file()
            self.assertIn("value = 7", window.source.get("2.0", "2.end"))
            path.write_text("# третья версия\n\nvalue = 8\n", encoding="utf-8")
            window.start()
            self.wait_for(lambda: window.frames)
        self.assertIn("value = 8", window.source.get("3.0", "3.end"))
        self.assertEqual(str(window.source.tag_ranges("current")[0]), "3.0")

    def test_condition_guard_and_edit_from_window(self):
        window = self.window
        Path(self.script).write_text("def work(x):\n    return x\nprint(work(3))\n", encoding="utf-8")
        window.target.set(self.script)
        window.open_source(self.script)
        window.toggle_breakpoint(self.script, 2)
        window.breakpoints.selection_set(window.breakpoints.get_children()[0])
        with patch("pt_debugger.gui.simpledialog.askstring", return_value="x == 3"):
            window.configure_condition()
        with patch("pt_debugger.gui.simpledialog.askstring", return_value="work"), \
                patch("pt_debugger.gui.simpledialog.askinteger", return_value=2000):
            window.configure_guard()
        self.assertEqual(window.guards[self.script, "work"], 2000)
        window.start()
        self.wait_for(lambda: window.frames)
        window.resume("continue")
        self.wait_for(lambda: window.frames and window.frames[0]["line"] == 2)
        window.stack.selection_set("1")
        window.select_frame()
        self.assertEqual(str(window.source.tag_ranges("current")[0]), "3.0")
        window.stack.selection_set("0")
        window.select_frame()
        self.assertEqual(str(window.source.tag_ranges("current")[0]), "2.0")
        window.locals.selection_set(window.locals.get_children()[0])
        with patch("pt_debugger.gui.simpledialog.askstring", return_value="9"):
            window.edit_local()
        self.wait_for(lambda: window.status.get() == "Значение изменено")
        window.resume("continue")
        self.wait_for(lambda: window.session is None)
        self.assertIn("9", window.output.get("1.0", "end"))

    def test_failed_reload_does_not_leave_stale_source(self):
        self.assertTrue(self.window.open_source(self.script))
        Path(self.script).write_bytes(b"# coding: unknown-encoding\n")
        self.assertFalse(self.window.open_source(self.script, reload=True))
        self.assertIsNone(self.window.source_file)
        self.assertNotIn("value = 42", self.window.source.get("1.0", "end"))
        self.assertIn("Не удалось прочитать", self.window.status.get())

    def test_guard_checks_method_name_without_executing_script(self):
        source = Path(self.script)
        source.write_text("raise RuntimeError()\nclass Task:\n    def run(self):\n        pass\n", encoding="utf-8")
        window = self.window
        window.open_source(self.script)
        with patch("pt_debugger.gui.simpledialog.askstring", side_effect=["run", "Task.run", "Task.run"]), \
                patch("pt_debugger.gui.simpledialog.askinteger", side_effect=[100, 0]):
            window.configure_guard()
            self.assertIn("не найдена", window.status.get())
            self.assertFalse(window.guards)
            window.configure_guard()
            self.assertEqual(window.guards[self.script, "Task.run"], 100)
            source.write_text("pass\n", encoding="utf-8")
            window.configure_guard()
            self.assertFalse(window.guards)
