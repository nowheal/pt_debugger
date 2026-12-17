"""Ядро bdb: точки останова, шаги и снимок стека при остановке."""

import bdb
import os
import threading
import time

from .source import canonical_path, validate_breakpoint
from .values import ValuePreview, change_local, type_name


DEBUGGER_DIRECTORY = canonical_path(os.path.dirname(__file__)) + os.sep


def compile_condition(condition):
    """Проверить выражение до замены уже работающей точки."""
    try:
        condition = condition.strip()
        return compile(condition, "<условие точки>", "eval") if condition else None
    except SyntaxError as error:
        raise ValueError(f"Ошибка в условии точки: {error.msg}") from error


class Debugger(bdb.Bdb):
    """Получать события строк от bdb и решать, когда остановить программу."""

    def __init__(self, roots, receive, send):
        super().__init__(skip=["pt_debugger.*"])
        self.roots = tuple(canonical_path(root).rstrip(os.sep) + os.sep for root in roots)
        self.receive = receive
        self.send = send
        self.paths = {}
        self.mode = "step_into"
        self.over_frame = None
        self.preview = ValuePreview()
        self.gate = threading.Lock()
        self.step_thread = threading.get_ident()
        self.conditions = {}
        self.pause_requested = False
        self.stop_on_exception = False
        self.guards = {}
        self.calls = threading.local()
        self.paused_time = 0.0
        self.closed = False

    def canonic(self, filename):
        """Одинаково разрешать пути при трассировке и постановке точек."""
        if filename.startswith("<"):
            return filename
        if filename not in self.paths:
            self.paths[filename] = canonical_path(filename)
        return self.paths[filename]

    def add_breakpoint(self, filename, line, condition=""):
        """Проверить и зарегистрировать точку в bdb."""
        filename = validate_breakpoint(filename, line)
        expression = compile_condition(condition)
        if not self.get_break(filename, line):
            error = self.set_break(filename, line)
            if error:
                raise ValueError(error)
        self.conditions[filename, line] = expression
        return filename

    def apply_command(self, command, frame=None):
        """Изменить точку или возобновить выполнение с текущей остановки."""
        action = command["action"]
        if action in ("add", "remove"):
            filename, line = command["file"], command["line"]
            try:
                if action == "add":
                    self.add_breakpoint(filename, line, command.get("condition", ""))
                elif self.get_break(filename, line):
                    self.clear_break(filename, line)
                    self.conditions.pop((self.canonic(filename), line), None)
            except ValueError as error:
                self.send("breakpoint", action=action, file=filename, line=line, error=str(error))
            else:
                self.send("breakpoint", action=action, file=filename, line=line, condition=command.get("condition", ""), error=None)
        elif action == "pause":
            self.pause_requested = frame is None
        elif action == "exceptions":
            self.stop_on_exception = command["enabled"]
        elif action == "guard":
            filename = self.canonic(command["file"])
            function = command["function"]
            if command["milliseconds"]:
                self.guards.setdefault(filename, {})[function] = command["milliseconds"] / 1000
            elif filename in self.guards:
                self.guards[filename].pop(function, None)
                if not self.guards[filename]:
                    del self.guards[filename]
        elif action == "edit" and frame is not None:
            frames = self.project_stack(frame)
            try:
                target, _ = frames[command["index"]]
                change_local(target, command["name"], command["value"])
            except (ValueError, IndexError) as error:
                self.send("edit", error=str(error))
            else:
                self.send("edit", frames=self.snapshot(frame), index=command["index"])
        elif frame is not None and action in ("continue", "step_into", "step_over"):
            self.step_thread = threading.get_ident()
            self.mode = action
            self.over_frame = frame if action == "step_over" else None
            return True
        return False

    def program_file(self, filename):
        """Учитывать явно выбранные файлы даже за пределами рабочей папки."""
        if filename in self.breaks or filename in self.guards:
            return True
        return filename.startswith(self.roots) and not filename.startswith(DEBUGGER_DIRECTORY)

    def should_step(self, frame):
        """При шаге через вызов дождаться текущего кадра или его возврата."""
        if self.step_thread != threading.get_ident():
            return False
        if self.mode != "step_over":
            return self.mode == "step_into"
        caller = frame.f_back
        while caller is not None:
            if caller is self.over_frame:
                return False
            caller = caller.f_back
        return True

    def project_stack(self, frame):
        """Перечислить кадры проекта в порядке строк таблицы стека."""
        stack, _ = self.get_stack(frame, None)
        return [(item, line) for item, line in reversed(stack)
                if item is frame or self.program_file(self.canonic(item.f_code.co_filename))]

    def snapshot(self, frame):
        """Снять стек и значения в дочернем процессе."""
        return [{"file": self.canonic(item.f_code.co_filename), "line": line,
                 "function": item.f_code.co_name,
                 "locals": [(name, type_name(value), self.preview.repr(value))
                            for name, value in list(item.f_locals.items()) if type(name) is str]}
                for item, line in self.project_stack(frame)]

    def trace_dispatch(self, frame, event, arg):
        """Трассировать кадры проекта и последовательно обрабатывать события потоков."""
        filename = self.canonic(frame.f_code.co_filename)
        if self.closed or not self.program_file(filename):
            return None
        with self.gate:
            if self.closed:
                return None
            if event == "call":
                function = frame.f_code.co_qualname
                if function in self.guards.get(filename, {}):
                    if not hasattr(self.calls, "active"):
                        self.calls.active = {}
                    self.calls.active[frame] = (filename, function, time.monotonic() - self.paused_time)
            elif event in ("line", "return", "exception"):
                timed_out = self.check_time(frame)
                if event == "line":
                    if not timed_out and frame.f_lineno > 0:
                        self.user_line(frame)
                elif event == "return":
                    if hasattr(self.calls, "active"):
                        self.calls.active.pop(frame, None)
                    if frame is self.over_frame:
                        self.step_to_caller(frame)
                elif self.stop_on_exception and arg[2] is not None:
                    # При раскрутке стека один и тот же exception приходит и в вызывающие кадры.
                    origin = arg[2].tb_next
                    if origin is None or not self.program_file(self.canonic(origin.tb_frame.f_code.co_filename)):
                        self.pause(frame, "exception", detail=type_name(arg[1]))
        return self.trace_dispatch

    def step_to_caller(self, frame):
        """Пропустить остальные вызовы в том же выражении после возврата."""
        caller = frame.f_back
        while caller and not self.program_file(self.canonic(caller.f_code.co_filename)):
            caller = caller.f_back
        self.over_frame = caller
        if caller is None:
            self.mode = "continue"

    def check_time(self, frame):
        """Проверить отдельные вызовы этого потока, включая внешние при рекурсии."""
        active = getattr(self.calls, "active", None)
        if not active:
            return
        now = time.monotonic() - self.paused_time
        for caller, (filename, function, start) in reversed(active.items()):
            limit = self.guards.get(filename, {}).get(function)
            if limit is not None and now - start >= limit:
                del active[caller]
                self.pause(frame, "time", detail=f"{function} ≥ {limit * 1000:g} мс")
                return True
        return False

    def user_line(self, frame):
        """Применить команды перед проверкой паузы и точек на текущей строке."""
        command = self.receive(False)
        while command is not None:
            self.apply_command(command)
            command = self.receive(False)
        filename = self.canonic(frame.f_code.co_filename)
        if not self.program_file(filename):
            return
        if self.pause_requested:
            self.pause(frame, "pause")
            return
        if self.break_here(frame):
            line = bdb.Breakpoint.bpbynumber[self.currentbp].line
            expression = self.conditions.get((filename, line))
            try:
                matches = expression is None or self.condition_matches(expression, frame)
            except BaseException as error:
                # Даже SystemExit из условия не должен завершать программу.
                try:
                    detail = f"{type_name(error)}: {error}"
                except BaseException:
                    detail = type_name(error)
                self.pause(frame, "condition_error", detail=detail)
                return
            if matches:
                self.pause(frame, "breakpoint")
                return
        if self.should_step(frame):
            self.pause(frame, "step")

    @staticmethod
    def condition_matches(expression, frame):
        """Дать генераторам и lambda в условии доступ к локальным переменным."""
        variables = frame.f_locals
        namespace = frame.f_globals
        if variables is not namespace:
            namespace = {**namespace, **variables}
        return bool(eval(expression, namespace, variables))

    def pause(self, frame, reason, **data):
        """Оставить канал управления за одним потоком до продолжения."""
        start = time.monotonic()
        self.pause_requested = False
        self.send("paused", reason=reason, frames=self.snapshot(frame),
                  thread=threading.current_thread().name, **data)
        while not self.apply_command(self.receive(True), frame):
            pass
        self.paused_time += time.monotonic() - start
