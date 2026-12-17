"""Просмотр значений и изменение локальных переменных остановленного кадра."""

import ast
import inspect
import reprlib
import sys
import types
from itertools import islice


def type_name(value):
    """Получить имя типа, не вызывая методы пользовательского метакласса."""
    return type.__dict__["__name__"].__get__(type(value))


class ValuePreview(reprlib.Repr):
    """Показывать ограниченное число элементов без пользовательского repr."""

    def repr(self, value):
        """Одно недоступное значение не должно мешать просмотру остальных."""
        try:
            return super().repr(value)
        except Exception:
            return f"<{type_name(value)}>"

    def repr1(self, value, level):
        cls = type(value)
        if any(cls is builtin for builtin in (type(None), bool, int, float, complex, str, bytes,
                                               bytearray, range, list, tuple, dict)):
            try:
                return super().repr1(value, level)
            except ValueError:
                return f"<{cls.__name__}>"
        if cls is set or cls is frozenset:
            if not value:
                return cls.__name__ + "()"
            parts = self.parts((self.repr1(v, level - 1) for v in value), level)
            display = "{" + ", ".join(parts) + "}"
            return display if cls is set else f"frozenset({display})"
        name = type_name(value)
        if type.__dict__["__module__"].__get__(cls) == "builtins" or issubclass(cls, (type, types.ModuleType)):
            return f"<{name}>"
        if level <= 0:
            return f"{name}(...)"
        fields = self.fields(value, cls)
        parts = self.parts((f"{key}={self.repr1(item, level - 1)}" for key, item in fields), level)
        return f"{name}({', '.join(parts)})" if parts else f"<{name}>"

    def parts(self, items, level):
        """Ограничить глубину и число элементов, в том числе у циклических объектов."""
        if level <= 0:
            return ["..."]
        result = list(islice(items, self.maxdict))
        if next(items, None) is not None:
            result.append("...")
        return result

    @staticmethod
    def fields(value, cls):
        """Читать только сохранённые поля, обходя свойства и __getattribute__."""
        if issubclass(cls, tuple):
            names = inspect.getattr_static(cls, "_fields", ())
            if type(names) is tuple:
                yield from zip((n for n in names if type(n) is str), tuple.__iter__(value))
        for base in type.__dict__["__mro__"].__get__(cls):
            namespace = type.__dict__["__dict__"].__get__(base)
            storage = namespace.get("__dict__")
            if type(storage) is types.GetSetDescriptorType and storage.__objclass__ is base:
                attributes = storage.__get__(value, cls)
                if type(attributes) is dict:
                    yield from ((k, v) for k, v in attributes.items() if type(k) is str)
            for key, slot in namespace.items():
                if type(slot) is types.MemberDescriptorType and slot.__objclass__ is base:
                    try:
                        yield key, slot.__get__(value, cls)
                    except AttributeError:
                        pass

    def repr_dict(self, value, level):
        if not value:
            return "{}"
        pairs = (f"{self.repr1(k, level - 1)}: {self.repr1(v, level - 1)}" for k, v in value.items())
        return "{" + ", ".join(self.parts(pairs, level)) + "}"


def change_local(frame, name, text):
    """Записать литерал в существующую переменную, включая локальные ячейки CPython."""
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError, RecursionError) as error:
        raise ValueError("Введите литерал Python, например 7, 'текст' или [1, 2]") from error
    variables = frame.f_locals
    if name not in variables:
        raise ValueError("Переменная отсутствует в выбранном кадре")
    if sys.version_info < (3, 13) and frame.f_code.co_flags & inspect.CO_OPTIMIZED:
        if sys.implementation.name != "cpython":
            raise ValueError("Изменение локальных переменных функций требует CPython или Python 3.13+")
        import ctypes
        variables[name] = value
        ctypes.pythonapi.PyFrame_LocalsToFast(ctypes.py_object(frame), ctypes.c_int(0))
    else:
        variables[name] = value
