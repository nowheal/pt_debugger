"""Дочерний процесс, в котором выполняется программа пользователя."""

import io
import json
import os
import runpy
import sys
import traceback
import threading
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Lock

from .engine import Debugger


class ProgramOutput(io.TextIOBase):
    """Отправлять текст программы отдельно от остальных событий отладчика."""

    encoding = "utf-8"

    def __init__(self, send, stream):
        super().__init__()
        self.send = send
        self.stream = stream

    def writable(self):
        return not self.closed

    def write(self, text):
        if self.closed:
            raise ValueError("Поток вывода закрыт")
        if not isinstance(text, str):
            raise TypeError("Для вывода ожидается строка")
        text = str.__str__(text)
        if text:
            self.send("output", stream=self.stream, text=text)
        return len(text)


def describe_error(error):
    """Сформировать короткое сообщение об исключении программы."""
    if isinstance(error, SyntaxError):
        return f"Синтаксическая ошибка: {error.filename}, строка {error.lineno}: {error.msg}"
    message = "".join(traceback.format_exception_only(type(error), error)).strip()
    stack = traceback.extract_tb(error.__traceback__)
    if stack:
        return f"{message} ({stack[-1].filename}, строка {stack[-1].lineno})"
    return message


def run_program(connection, options, breakpoints, debug, guards, stop_on_exception):
    """Настроить окружение и выполнить скрипт или модуль под управлением bdb."""
    send_lock = Lock()

    def send(kind, **data):
        # Родительскому процессу нужны только данные, без классов программы.
        payload = json.dumps({"type": kind, **data}).encode("utf-8")
        with send_lock:
            connection.send_bytes(payload)

    def receive(wait):
        # bdb может получить событие строки внутри записи в канал.
        # Сначала нужно дописать текущее сообщение, затем обрабатывать команды.
        if wait or (not send_lock.locked() and connection.poll()):
            return connection.recv()
        return None

    try:
        os.chdir(options.cwd)
        entry_directory = str(Path(options.script).parent) if options.script else options.cwd
        # При двух правках за секунду с тем же размером Python может принять
        # старый .pyc за актуальный. Не читаем и не перезаписываем обычный кеш.
        sys.pycache_prefix = os.path.join(options.cwd, "__pycache__", "pt_debugger")
        sys.dont_write_bytecode = True
        sys.path[0] = entry_directory
        sys.argv = [options.script or options.module, *options.args]
        debugger = Debugger((entry_directory, options.cwd), receive, send)
        for point in breakpoints:
            debugger.add_breakpoint(*point)
        debugger.stop_on_exception = stop_on_exception
        for filename, function, milliseconds in guards:
            debugger.apply_command(dict(action="guard", file=filename, function=function, milliseconds=milliseconds))

        with redirect_stdout(ProgramOutput(send, "stdout")), redirect_stderr(ProgramOutput(send, "stderr")):
            def thread_error(args):
                if not isinstance(args.exc_value, SystemExit):
                    text = ("".join(traceback.format_exception(args.exc_value)) if debug
                            else describe_error(args.exc_value))
                    send("output", stream="stderr", text=f"{args.thread.name}: {text}\n")

            threading.excepthook = thread_error
            threading.settrace(debugger.trace_dispatch)
            try:
                if options.script:
                    debugger.runcall(runpy.run_path, options.script, run_name="__main__")
                else:
                    debugger.runcall(runpy.run_module, options.module, run_name="__main__", alter_sys=True)
            finally:
                # Как при обычном запуске Python, дождаться и потоков без явного join в скрипте.
                while remaining := [t for t in threading.enumerate()
                                    if t is not threading.current_thread() and not t.daemon]:
                    for thread in remaining:
                        thread.join()
                with debugger.gate:
                    debugger.closed = True
                threading.settrace(None)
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
