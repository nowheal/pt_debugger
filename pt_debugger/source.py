"""Чтение исходников и проверка места для точки останова."""

import linecache
import os
import tokenize
from pathlib import Path
from types import CodeType


def canonical_path(filename):
    """Вернуть общий ключ для пути из GUI и пути из кадра Python."""
    return os.path.normcase(str(Path(filename).resolve()))


def read_source(filename):
    """Прочитать файл с учётом объявления кодировки Python."""
    try:
        with tokenize.open(filename) as source:
            return source.read()
    except (OSError, UnicodeError, SyntaxError) as error:
        raise ValueError(f"Не удалось прочитать {filename}: {error}") from error


def executable_lines(code):
    """Собрать номера исполняемых строк, включая тела вложенных функций."""
    lines = {line for start, end, line in code.co_lines() if start < end and line}
    for value in code.co_consts:
        if isinstance(value, CodeType):
            lines.update(executable_lines(value))
    return lines


def validate_breakpoint(filename, line):
    """Вернуть канонический путь или объяснить, почему точку поставить нельзя."""
    filename = canonical_path(filename)
    source = read_source(filename)
    try:
        code = compile(source, filename, "exec")
    except SyntaxError as error:
        raise ValueError(f"Синтаксическая ошибка в {filename}, строка {error.lineno}: {error.msg}") from error
    if type(line) is not int or line not in executable_lines(code):
        raise ValueError(f"В файле {filename} на строке {line} нет исполняемого кода")
    linecache.checkcache(filename)
    return filename
