"""Выполнение сценария отладки без графического интерфейса."""

import json
import sys
from pathlib import Path

from .session import LaunchOptions, Session


def load_scenario(filename):
    """Прочитать JSON и проверить настройки запуска и список команд."""
    path = Path(filename).expanduser().resolve()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Сценарий должен содержать объект JSON")
    script, module = data.get("script"), data.get("module")
    target = script if module is None else module
    if (script is None) == (module is None) or not isinstance(target, str) or not target.strip():
        raise ValueError("В сценарии укажите одно строковое поле: script или module")
    directory = data.get("cwd")
    if directory is not None and not isinstance(directory, str):
        raise ValueError("Поле cwd должно содержать путь к папке")
    args = data.get("args", [])
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError("Поле args должно содержать список строк")
    if directory or module:
        directory = path.parent / Path(directory or "").expanduser()
    if script is not None:
        target = str(path.parent / Path(script).expanduser())
    options = LaunchOptions.create(target, args, directory, as_module=module is not None)

    breakpoints = data.get("breakpoints", [])
    if not isinstance(breakpoints, list):
        raise ValueError("Поле breakpoints должно содержать список точек останова")
    points = []
    for point in breakpoints:
        if (not isinstance(point, dict) or not isinstance(point.get("file"), str)
                or type(point.get("line")) is not int):
            raise ValueError("Для каждой точки укажите путь file и целый номер строки line")
        condition = point.get("condition", "")
        if not isinstance(condition, str):
            raise ValueError("Условие точки condition должно быть строкой")
        points.append((str(path.parent / Path(point["file"]).expanduser()), point["line"], condition))

    actions = data.get("actions", [])
    if not isinstance(actions, list) or any(action not in ("continue", "step_into", "step_over") for action in actions):
        raise ValueError("Поле actions принимает список команд continue, step_into, step_over")
    return options, points, actions


def run_batch(filename, debug=False):
    """Печатать события в JSON и применять по одной команде на остановку."""
    options, points, actions = load_scenario(filename)
    session = Session(options, points, debug=debug)
    commands = iter(actions)
    try:
        while True:
            event = session.receive(timeout=0.1)
            if event is None:
                continue
            print(json.dumps(event, ensure_ascii=False), flush=True)
            if event["type"] == "paused":
                session.send(next(commands, "continue"))
            elif event["type"] == "finished":
                return event["code"]
    except KeyboardInterrupt:
        print("Пакетный запуск прерван", file=sys.stderr)
        return 130
    finally:
        session.close()
