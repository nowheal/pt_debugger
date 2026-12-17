"""Запуск программы и обмен командами с дочерним процессом."""

import json
import multiprocessing
from dataclasses import dataclass
from pathlib import Path

from .worker import run_program


@dataclass
class LaunchOptions:
    """Точка входа, аргументы программы и её рабочая папка."""

    script: str | None
    module: str | None
    args: list[str]
    cwd: str

    @classmethod
    def create(cls, target, args, directory=None, *, as_module=False):
        """Проверить настройки до запуска, пока ошибку можно исправить в форме."""
        if not target:
            raise ValueError("Укажите файл Python или имя модуля")
        if as_module:
            if not all(part.isidentifier() for part in target.split(".")):
                raise ValueError(f"Неверное имя модуля: {target}")
            script, module = None, target
        else:
            path = Path(target).expanduser().resolve()
            if not path.is_file() or path.suffix.lower() != ".py":
                raise ValueError(f"Файл Python не найден: {path}")
            script, module = str(path), None
        default_directory = Path(script).parent if script else Path.cwd()
        cwd = Path(directory).expanduser().resolve() if directory else default_directory
        if not cwd.is_dir():
            raise ValueError(f"Рабочая папка не найдена: {cwd}")
        return cls(script, module, args, str(cwd))


class Session:
    """Предоставить GUI и пакетному режиму одинаковый интерфейс отладки."""

    def __init__(self, options, breakpoints=(), *, debug=False, guards=(), stop_on_exception=False):
        context = multiprocessing.get_context("spawn")
        self.connection, child = context.Pipe()
        self.process = context.Process(
            target=run_program, args=(child, options, list(breakpoints), debug, list(guards), stop_on_exception)
        )
        self.finished = False
        try:
            self.process.start()
        except (OSError, RuntimeError):
            self.connection.close()
            raise
        finally:
            child.close()

    def send(self, action, **data):
        """Отправить команду или сообщить, что программа уже закончилась."""
        try:
            self.connection.send({"action": action, **data})
        except OSError as error:
            raise ValueError("Программа уже завершилась") from error

    def receive(self, timeout=0):
        """Получить следующее событие, при необходимости подождав до timeout."""
        if self.finished:
            return None
        try:
            if not self.connection.poll(timeout):
                return None
            event = json.loads(self.connection.recv_bytes())
            if not isinstance(event, dict) or "type" not in event:
                raise ValueError("Некорректное событие")
            for frame in event.get("frames", []):
                frame["locals"] = [tuple(row) for row in frame["locals"]]
        except (ValueError, KeyError, TypeError):
            event = {"type": "finished", "code": 1, "error": "Некорректные данные от процесса программы"}
        except (EOFError, OSError):
            event = {"type": "finished", "code": 1, "error": "Процесс программы неожиданно завершился"}
        self.finished = event["type"] == "finished"
        return event

    def close(self):
        """Завершить запущенный процесс и освободить канал связи."""
        if not self.process.is_alive():
            self.process.join()
        else:
            if self.finished:
                self.process.join(timeout=1)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(timeout=1)
            if self.process.is_alive():
                self.process.kill()
                self.process.join()
        self.connection.close()
