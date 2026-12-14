"""Проверки ядра, обмена с процессом и пакетного запуска."""

import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from pt_debugger.__main__ import main
from pt_debugger.batch import load_scenario
from pt_debugger.engine import Debugger, ValuePreview
from pt_debugger.session import LaunchOptions, Session
from pt_debugger.source import read_source, validate_breakpoint


class ProjectTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()

    def write(self, name, source):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        return str(path)

    def scenario(self, **data):
        return self.write("scenario.json", json.dumps(data))

    def session(self, script, points=(), debug=False):
        session = Session(LaunchOptions.create(script, []), points, debug=debug)
        self.addCleanup(session.close)
        return session

    def event(self, session, kind):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            event = session.receive(timeout=0.1)
            if event and event["type"] == kind:
                return event
            if event and event["type"] == "finished":
                self.fail(f"Программа завершилась вместо события {kind}: {event}")
        self.fail(f"Не получено событие {kind}")


class EngineTests(ProjectTest):
    def test_validate_breakpoint_and_source(self):
        script = self.write("app.py", "# comment\ndef task():\n    return 'текст'\n")
        self.assertIn("текст", read_source(script))
        self.assertEqual(validate_breakpoint(script, 3), script)
        for line in (1, 10, True):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, "исполняемого кода"):
                validate_breakpoint(script, line)
        broken = self.write("broken.py", "def nope(\n")
        with self.assertRaisesRegex(ValueError, "Синтаксическая ошибка"):
            validate_breakpoint(broken, 1)
        with self.assertRaisesRegex(ValueError, "Не удалось прочитать"):
            read_source(self.folder / "missing.py")
        encoded = self.folder / "encoded.py"
        encoded.write_bytes("# coding: cp1251\nname = 'Привет'\n".encode("cp1251"))
        self.assertIn("Привет", read_source(encoded))

    def test_value_preview(self):
        class Custom:
            def __repr__(self):
                raise AssertionError("Should not call user code")

        preview = ValuePreview()
        self.assertEqual(preview.repr({"nested": [5, Custom()]}), "{'nested': [5, <Custom>]}")
        self.assertEqual(preview.repr({}), "{}")
        self.assertIn("...", preview.repr(dict.fromkeys(range(20))))
        self.assertIn("...", preview.repr("x" * 100))
        recursive = {}
        recursive["self"] = recursive
        self.assertIn("...", preview.repr(recursive))

    def test_step_over_policy(self):
        debugger = Debugger([self.folder], None, None)
        caller = SimpleNamespace(f_back=None)
        current = SimpleNamespace(f_back=caller)
        nested = SimpleNamespace(f_back=current)
        self.assertTrue(debugger.should_step(current))
        self.assertTrue(debugger.apply_command({"action": "step_over"}, current))
        self.assertFalse(debugger.should_step(nested))
        self.assertTrue(debugger.should_step(current))
        self.assertTrue(debugger.should_step(caller))
        debugger.apply_command({"action": "continue"}, current)
        self.assertFalse(debugger.should_step(current))

    def test_trace_callback_applies_commands_before_deciding_to_stop(self):
        script = self.write("app.py", "value = 1\nprint(value)\n")
        point = {"file": script, "line": 2}
        commands = iter((
            {"action": "add", "file": script, "line": 20},
            {"action": "add", **point},
            None,
            {"action": "remove", **point},
            {"action": "continue"},
        ))
        events = []

        def record(kind, **data):
            events.append((kind, data))

        debugger = Debugger([self.folder], lambda wait: next(commands, None), record)
        debugger.reset()
        self.addCleanup(debugger.clear_all_breaks)
        debugger.mode = "continue"
        module = SimpleNamespace(co_filename=script, co_name="<module>", co_firstlineno=1)
        frame = SimpleNamespace(f_code=module, f_back=None, f_lineno=2, f_locals={"value": 1})

        debugger.user_line(frame)
        self.assertEqual([kind for kind, _ in events], ["breakpoint", "breakpoint", "paused", "breakpoint"])
        self.assertIn("исполняемого кода", events[0][1]["error"])
        self.assertEqual(events[2][1]["reason"], "breakpoint")
        self.assertEqual(events[2][1]["frames"][0]["locals"], [("value", "int", "1")])
        self.assertFalse(debugger.get_break(script, 2))

        debugger.user_line(frame)
        self.assertEqual(len(events), 4)

    def test_trace_callback_steps_only_in_project_files(self):
        script = self.write("app.py", "pass\n")
        events = []
        debugger = Debugger([self.folder], lambda wait: {"action": "continue"} if wait else None,
                            lambda kind, **data: events.append(data))
        debugger.reset()
        module = SimpleNamespace(co_filename="<stdlib>", co_name="<module>", co_firstlineno=1)
        frame = SimpleNamespace(f_code=module, f_back=None, f_lineno=1, f_locals={})

        debugger.user_line(frame)
        self.assertFalse(events)
        module.co_filename = script
        debugger.user_line(frame)
        self.assertEqual(events[0]["reason"], "step")


class ProcessTests(ProjectTest):
    def test_step_into_across_modules_stack_and_locals(self):
        helper = self.write("helper.py", "def work(value):\n    result = value * 2\n    return result\n")
        script = self.write("app.py", "from helper import work\nanswer = work(21)\nprint(answer)\n")
        session = self.session(script, [(script, 2)])
        self.assertEqual(self.event(session, "paused")["frames"][0]["line"], 1)
        session.send("continue")
        self.assertEqual(self.event(session, "paused")["reason"], "breakpoint")
        session.send("step_into")
        frames = self.event(session, "paused")["frames"]
        self.assertEqual([(frame["file"], frame["line"]) for frame in frames], [(helper, 2), (script, 2)])
        self.assertIn(("value", "int", "21"), frames[0]["locals"])
        session.send("step_over")
        self.assertIn(("result", "int", "42"), self.event(session, "paused")["frames"][0]["locals"])
        session.send("step_over")
        self.assertEqual(self.event(session, "paused")["frames"][0]["line"], 3)
        session.send("continue")
        self.assertEqual(self.event(session, "output")["text"], "42")
        self.assertEqual(self.event(session, "finished")["code"], 0)

    def test_breakpoint_stops_step_over_inside_called_function(self):
        helper = self.write("helper.py", "executed = True\ndef work():\n    return 42\n")
        script = self.write("app.py", "from helper import work\nwork()\nwork()\nprint('done')\n")
        session = self.session(script, [(helper, 1), (script, 2), (helper, 3)])
        self.event(session, "paused")
        session.send("continue")
        frame = self.event(session, "paused")["frames"][0]
        self.assertEqual((frame["file"], frame["line"]), (helper, 1))
        session.send("continue")
        self.assertEqual(self.event(session, "paused")["frames"][0]["line"], 2)
        session.send("step_over")
        event = self.event(session, "paused")
        self.assertEqual(event["reason"], "breakpoint")
        self.assertEqual(event["frames"][0]["file"], helper)
        session.send("remove", file=helper, line=3)
        self.assertIsNone(self.event(session, "breakpoint")["error"])
        session.send("continue")
        self.assertEqual(self.event(session, "finished")["code"], 0)

    def test_step_over_skips_call_without_breakpoint(self):
        script = self.write("app.py", "def work():\n    return 21\nvalue = work()\nprint(value)\n")
        session = self.session(script, [(script, 3)])
        self.event(session, "paused")
        session.send("continue")
        self.event(session, "paused")
        session.send("step_over")
        frame = self.event(session, "paused")["frames"][0]
        self.assertEqual(frame["line"], 4)
        self.assertIn(("value", "int", "21"), frame["locals"])

    def test_add_and_remove_while_running_without_existing_points(self):
        script = self.write("app.py", "import os\nprint('running')\nwhile not os.path.exists('go'):\n    pass\nvalue = 1\nvalue = 2\n")
        session = self.session(script)
        self.event(session, "paused")
        session.send("continue")
        self.assertEqual(self.event(session, "output")["text"], "running")
        for action, line in (("add", 5), ("add", 6), ("remove", 5)):
            session.send(action, file=script, line=line)
            self.assertIsNone(self.event(session, "breakpoint")["error"])
        session.send("add", file=script, line=99)
        self.assertIn("исполняемого кода", self.event(session, "breakpoint")["error"])
        self.write("go", "")
        self.assertEqual(self.event(session, "paused")["frames"][0]["line"], 6)
        session.send("continue")
        self.assertEqual(self.event(session, "finished")["code"], 0)

    def test_runtime_error_with_and_without_traceback(self):
        script = self.write("app.py", "raise RuntimeError('Test failure')\n")
        for debug in (False, True):
            with self.subTest(debug=debug):
                session = self.session(script, debug=debug)
                self.event(session, "paused")
                session.send("continue")
                event = self.event(session, "finished")
                self.assertEqual(event["code"], 1)
                self.assertIn("RuntimeError: Test failure", event["error"])
                if debug:
                    self.assertIn("Traceback", event["traceback"])
                else:
                    self.assertIsNone(event["traceback"])

    def test_abrupt_exit_is_reported(self):
        script = self.write("app.py", "import os\nos._exit(5)\n")
        session = self.session(script)
        self.event(session, "paused")
        session.send("continue")
        self.assertIn("неожиданно завершился", self.event(session, "finished")["error"])


class BatchTests(ProjectTest):
    def call_main(self, args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_script_launch_with_arguments_and_working_directory(self):
        self.write("work/input.txt", "hello")
        self.write("app.py", "import sys\nfrom pathlib import Path\nprint(sys.argv[1:], Path('input.txt').read_text())\n")
        scenario = self.scenario(script="app.py", args=["--name", "две части", ""], cwd="work",
                                 breakpoints=[{"file": "app.py", "line": 3}], actions=["step_into", "continue"])
        code, stdout, stderr = self.call_main(["--batch", scenario])
        self.assertEqual((code, stderr), (0, ""))
        events = [json.loads(line) for line in stdout.splitlines()]
        self.assertIn("['--name', 'две части', '']", "".join(e["text"] for e in events if e["type"] == "output"))
        self.assertIn('"text": "hello"', stdout)
        self.assertEqual([e["frames"][0]["line"] for e in events if e["type"] == "paused"], [1, 2, 3])

    def test_module_launch_with_relative_import(self):
        self.write("pkg/__init__.py", "")
        self.write("pkg/utils.py", "label = 'imported'\n")
        self.write("pkg/app.py", "import sys\nfrom .utils import label\nprint(__package__, label, sys.argv[1])\n")
        scenario = self.scenario(module="pkg.app", args=["argument"],
                                 breakpoints=[{"file": "pkg/utils.py", "line": 1}])
        code, stdout, stderr = self.call_main(["--batch", scenario])
        self.assertEqual((code, stderr), (0, ""))
        for text in ("utils.py", '"text": "pkg"', '"text": "imported"', '"text": "argument"'):
            self.assertIn(text, stdout)

    def test_help_and_input_errors(self):
        for flag in ("--help", "-h"):
            with self.subTest(flag=flag), contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as result:
                    main([flag])
                self.assertEqual(result.exception.code, 0)
                self.assertIn("--batch", output.getvalue())
        self.write("present.py", "pass\n")
        for extra, message in (({"cwd": 2}, "cwd"), ({"args": [3]}, "args"),
                               ({"breakpoints": 2}, "breakpoints"), ({"breakpoints": [{}]}, "file"),
                               ({"actions": ["bad"]}, "actions"), ({"module": "both"}, "script")):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, message):
                load_scenario(self.scenario(script="present.py", **extra))
        code, _, stderr = self.call_main(["--batch", str(self.folder / "missing.json")])
        self.assertEqual(code, 1)
        self.assertIn("Ошибка", stderr)
        self.assertNotIn("Traceback", stderr)
        _, _, stderr = self.call_main(["--batch", str(self.folder / "missing.json"), "--debug"])
        self.assertIn("Traceback", stderr)

    def test_launch_validation(self):
        script = self.write("app.py", "pass\n")
        for target, directory, as_module, message in (
            ("", None, False, "Укажите файл"), ("bad-name", None, True, "Неверное имя"),
            ("missing.py", None, False, "Файл Python не найден"),
            (script, str(self.folder / "missing"), False, "Рабочая папка не найдена"),
        ):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, message):
                LaunchOptions.create(target, [], directory, as_module=as_module)

    def test_syntax_error_and_exit_code(self):
        for source, expected, message in (("def invalid(\n", 1, "Синтаксическая ошибка"),
                                          ("raise SystemExit(4)\n", 4, '"code": 4'),
                                          ("raise SystemExit('message')\n", 1, "message")):
            self.write("app.py", source)
            code, stdout, stderr = self.call_main(["--batch", self.scenario(script="app.py")])
            self.assertEqual((code, stderr), (expected, ""))
            self.assertIn(message, stdout)
            self.assertNotIn("Traceback", stdout)
