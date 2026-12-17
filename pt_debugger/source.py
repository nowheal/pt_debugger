"""Чтение исходников и проверка места для точки останова."""

import inspect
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


def compile_source(filename):
    """Проверить синтаксис файла, не выполняя программу."""
    source = read_source(filename)
    try:
        return compile(source, filename, "exec")
    except SyntaxError as error:
        raise ValueError(f"Синтаксическая ошибка в {filename}, строка {error.lineno}: {error.msg}") from error


def code_blocks(code):
    """Перебрать код модуля, классов, методов и вложенных функций."""
    yield code
    for value in code.co_consts:
        if isinstance(value, CodeType):
            yield from code_blocks(value)


def validate_guard(filename, function):
    """Проверить полное имя функции, по которому ядро отслеживает вызовы."""
    for block in code_blocks(compile_source(filename)):
        if block.co_flags & inspect.CO_NEWLOCALS and block.co_qualname == function:
            return
    raise ValueError(f"Функция «{function}» не найдена. Для метода укажите Класс.метод")


def executable_lines(code):
    """Собрать номера исполняемых строк, включая тела вложенных функций."""
    return {line for block in code_blocks(code) for start, end, line in block.co_lines() if start < end and line}


def validate_breakpoint(filename, line):
    """Вернуть канонический путь или объяснить, почему точку поставить нельзя."""
    filename = canonical_path(filename)
    code = compile_source(filename)
    if type(line) is not int or line not in executable_lines(code):
        raise ValueError(f"В файле {filename} на строке {line} нет исполняемого кода")
    linecache.checkcache(filename)
    return filename
