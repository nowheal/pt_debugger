"""Ядро bdb: точки останова, шаги и снимок стека при остановке."""

import bdb
import os
import reprlib
from itertools import islice

from .source import canonical_path, validate_breakpoint


class ValuePreview(reprlib.Repr):
    """Ограничить размер вывода и не вызывать repr пользовательских объектов."""

    def repr1(self, value, level):
        value_type = type(value)
        if value_type in (type(None), bool, int, float, complex, str, bytes, list, tuple, dict):
            try:
                return super().repr1(value, level)
            except ValueError:
                pass
        return f"<{value_type.__name__}>"

    def repr_dict(self, value, level):
        if not value:
            return "{}"
        if level <= 0:
            return "{...}"
        items = [f"{self.repr1(key, level - 1)}: {self.repr1(item, level - 1)}"
                 for key, item in islice(value.items(), self.maxdict)]
        if len(value) > self.maxdict:
            items.append("...")
        return "{" + ", ".join(items) + "}"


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

    def canonic(self, filename):
        """Одинаково разрешать пути при трассировке и постановке точек."""
        if filename.startswith("<"):
            return filename
        if filename not in self.paths:
            self.paths[filename] = canonical_path(filename)
        return self.paths[filename]

    def add_breakpoint(self, filename, line):
        """Проверить и зарегистрировать точку в bdb."""
        filename = validate_breakpoint(filename, line)
        if not self.get_break(filename, line):
            error = self.set_break(filename, line)
            if error:
                raise ValueError(error)
        return filename

    def apply_command(self, command, frame=None):
        """Изменить точку или возобновить выполнение с текущей остановки."""
        action = command["action"]
        if action in ("add", "remove"):
            filename, line = command["file"], command["line"]
            try:
                if action == "add":
                    self.add_breakpoint(filename, line)
                elif self.get_break(filename, line):
                    self.clear_break(filename, line)
            except ValueError as error:
                self.send("breakpoint", action=action, file=filename, line=line, error=str(error))
            else:
                self.send("breakpoint", action=action, file=filename, line=line, error=None)
        elif frame is not None:
            self.mode = action
            self.over_frame = frame if action == "step_over" else None
            return True
        return False

    def program_file(self, filename):
        return filename.startswith(self.roots) or filename in self.breaks

    def should_step(self, frame):
        """При шаге через вызов дождаться текущего кадра или его возврата."""
        if self.mode != "step_over":
            return self.mode == "step_into"
        caller = frame.f_back
        while caller is not None:
            if caller is self.over_frame:
                return False
            caller = caller.f_back
        return True

    def snapshot(self, frame):
        """Вернуть стек от текущего кадра к вызывающим вместе с локальными именами."""
        stack, _ = self.get_stack(frame, None)
        frames = []
        for item, line in reversed(stack):
            filename = self.canonic(item.f_code.co_filename)
            if item is frame or self.program_file(filename):
                frames.append({
                    "file": filename, "line": line, "function": item.f_code.co_name,
                    "locals": [(name, type(value).__name__, self.preview.repr(value))
                               for name, value in item.f_locals.items()],
                })
        return frames

    def user_line(self, frame):
        """Принять новые точки перед проверкой остановки на очередной строке."""
        # bdb остаётся в режиме трассировки всех строк даже при «Продолжить».
        command = self.receive(False)
        while command is not None:
            self.apply_command(command)
            command = self.receive(False)

        filename = self.canonic(frame.f_code.co_filename)
        if not self.program_file(filename):
            return
        if self.break_here(frame):
            reason = "breakpoint"
        elif self.should_step(frame):
            reason = "step"
        else:
            return

        self.send("paused", reason=reason, frames=self.snapshot(frame))
        while not self.apply_command(self.receive(True), frame):
            pass
