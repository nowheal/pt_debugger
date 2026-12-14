"""Дочерний процесс, в котором выполняется программа пользователя."""

import os
import runpy
import sys
import traceback
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Lock

from .engine import Debugger


class ProgramOutput:
    """Отправлять текст программы отдельно от остальных событий отладчика."""

    encoding = "utf-8"

    def __init__(self, send, stream):
        self.send = send
        self.stream = stream

    def write(self, text):
        if text:
            self.send("output", stream=self.stream, text=text)
        return len(text)

    def flush(self):
        """Запись сразу уходит в соединение, буфер сбрасывать не нужно."""


def describe_error(error):
    """Сформировать короткое сообщение об исключении программы."""
    if isinstance(error, SyntaxError):
        return f"Синтаксическая ошибка: {error.filename}, строка {error.lineno}: {error.msg}"
    message = "".join(traceback.format_exception_only(type(error), error)).strip()
    stack = traceback.extract_tb(error.__traceback__)
    if stack:
        return f"{message} ({stack[-1].filename}, строка {stack[-1].lineno})"
    return message


def run_program(connection, options, breakpoints, debug):
    """Настроить окружение и выполнить скрипт или модуль под управлением bdb."""
    send_lock = Lock()

    def send(kind, **data):
        with send_lock:
            connection.send({"type": kind, **data})

    def receive(wait):
        # bdb может получить событие строки внутри записи в канал.
        # Сначала нужно дописать текущее сообщение, затем обрабатывать команды.
        if wait or (not send_lock.locked() and connection.poll()):
            return connection.recv()
        return None

    try:
        os.chdir(options.cwd)
        entry_directory = str(Path(options.script).parent) if options.script else options.cwd
        sys.path[0] = entry_directory
        sys.argv = [options.script or options.module, *options.args]
        debugger = Debugger((entry_directory, options.cwd), receive, send)
        for filename, line in breakpoints:
            debugger.add_breakpoint(filename, line)

        with redirect_stdout(ProgramOutput(send, "stdout")), redirect_stderr(ProgramOutput(send, "stderr")):
            if options.script:
                debugger.runcall(runpy.run_path, options.script, run_name="__main__")
            else:
                debugger.runcall(runpy.run_module, options.module, run_name="__main__", alter_sys=True)
    except SystemExit as error:
        if error.code is None or isinstance(error.code, int):
            send("finished", code=int(error.code or 0))
        else:
            send("finished", code=1, error=str(error.code))
    except BaseException as error:
        send("finished", code=1, error=describe_error(error),
             traceback=traceback.format_exc() if debug else None)
    else:
        send("finished", code=0)
    finally:
        connection.close()
