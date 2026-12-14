"""Точка входа для графического и пакетного режимов."""

import argparse
import sys
import traceback


def main(argv=None):
    """Разобрать параметры и запустить выбранный режим."""
    parser = argparse.ArgumentParser(description="Графический отладчик программ на Python")
    parser.add_argument("--batch", metavar="ФАЙЛ", help="выполнить JSON-сценарий без открытия окна")
    parser.add_argument("--debug", action="store_true", help="показывать полный traceback при ошибках")
    args = parser.parse_args(argv)
    try:
        if args.batch is not None:
            from .batch import run_batch

            return run_batch(args.batch, args.debug)
        from .gui import run_gui

        return run_gui(args.debug)
    except Exception as error:
        if args.debug:
            traceback.print_exc()
        else:
            print(f"Ошибка: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
