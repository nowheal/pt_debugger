"""Окно Tkinter для настройки запуска и просмотра состояния программы."""

import shlex
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, ttk

from .session import LaunchOptions, Session
from .source import canonical_path, read_source, validate_breakpoint


class DebuggerWindow:
    """Обрабатывать действия пользователя и отображать события сеанса."""

    def __init__(self, root, debug=False):
        self.root = root
        self.debug = debug
        self.session = None
        self.source_file = None
        self.frames = []
        self.points = set()
        self.pending = set()
        self.target = tk.StringVar(root)
        self.as_module = tk.BooleanVar(root)
        self.args = tk.StringVar(root)
        self.directory = tk.StringVar(root)
        self.status = tk.StringVar(root, "Выберите файл или укажите модуль для запуска")
        self.build_window()
        self.set_controls()
        root.report_callback_exception = self.report_error
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll_id = root.after(30, self.poll_events)

    def build_window(self):
        """Создать поля запуска, редактор только для чтения и панели отладки."""
        self.root.title("Отладчик Python")
        self.root.geometry("1020x690")
        settings = ttk.Frame(self.root, padding=8)
        settings.pack(fill="x")
        settings.columnconfigure(1, weight=1)
        for row, (label, variable) in enumerate((
            ("Файл / модуль", self.target), ("Аргументы", self.args), ("Рабочая папка", self.directory),
        )):
            ttk.Label(settings, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8))
            ttk.Entry(settings, textvariable=variable).grid(row=row, column=1, sticky="ew")
        ttk.Button(settings, text="Выбрать файл…", command=lambda: self.choose_file(entry=True)).grid(row=0, column=2)
        ttk.Checkbutton(settings, text="Запуск модуля", variable=self.as_module).grid(row=1, column=2, sticky="w")

        toolbar = ttk.Frame(self.root, padding=(8, 0, 8, 8))
        toolbar.pack(fill="x")
        ttk.Button(toolbar, text="Открыть исходник…", command=self.choose_file).pack(side="left")
        self.start_button = ttk.Button(toolbar, text="Запустить", command=self.start)
        self.start_button.pack(side="left", padx=(8, 0))
        self.step_buttons = []
        for label, action in (("Продолжить", "continue"), ("Шаг внутрь", "step_into"), ("Шаг через", "step_over")):
            button = ttk.Button(toolbar, text=label, command=lambda action=action: self.resume(action))
            button.pack(side="left")
            self.step_buttons.append(button)
        self.stop_button = ttk.Button(toolbar, text="Завершить", command=self.stop)
        self.stop_button.pack(side="left")

        body = ttk.Panedwindow(self.root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=8)
        editor = ttk.Frame(body)
        body.add(editor, weight=3)
        self.file_label = ttk.Label(editor)
        self.file_label.pack(fill="x")
        self.source = self.text_panel(editor)
        self.source.tag_configure("current", background="#ffe19a", foreground="#222222")
        self.source.tag_configure("breakpoint", background="#c83939", foreground="white")
        self.source.tag_configure("pending", background="#777777", foreground="white")
        self.source.bind("<Button-1>", self.source_click)

        panels = ttk.Panedwindow(body, orient="vertical")
        body.add(panels, weight=2)
        self.stack = self.table(panels, "Стек вызовов", ("Функция", "Файл и строка"))
        self.locals = self.table(panels, "Локальные переменные", ("Имя", "Тип", "Значение"))
        self.breakpoints = self.table(panels, "Точки останова", ("Файл", "Строка"))
        self.stack.bind("<<TreeviewSelect>>", self.select_frame)
        self.breakpoints.bind("<Double-1>", self.open_breakpoint)
        ttk.Button(self.breakpoints.master, text="Снять выбранную точку", command=self.remove_breakpoint).pack(anchor="w")

        console = ttk.LabelFrame(self.root, text="Вывод программы", padding=4)
        console.pack(fill="x", padx=8, pady=(8, 0))
        self.output = self.text_panel(console, height=5)
        ttk.Label(self.root, textvariable=self.status, padding=8).pack(fill="x")

    @staticmethod
    def text_panel(parent, height=None):
        panel = ttk.Frame(parent)
        panel.pack(fill="both", expand=True)
        text = tk.Text(panel, font="TkFixedFont", wrap="none", state="disabled")
        if height is not None:
            text.configure(height=height)
        vertical = ttk.Scrollbar(panel, command=text.yview)
        horizontal = ttk.Scrollbar(panel, orient="horizontal", command=text.xview)
        text.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        text.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(0, weight=1)
        return text

    @staticmethod
    def table(parent, title, columns):
        panel = ttk.LabelFrame(parent, text=title)
        parent.add(panel, weight=1)
        table = ttk.Treeview(panel, columns=columns, show="headings", selectmode="browse", height=4)
        for column in columns:
            table.heading(column, text=column)
            width = 280 if column in ("Файл", "Значение") else 100
            table.column(column, width=width, minwidth=width)
        horizontal = ttk.Scrollbar(panel, orient="horizontal", command=table.xview)
        scroll = ttk.Scrollbar(panel, command=table.yview)
        table.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        horizontal.pack(side="bottom", fill="x")
        scroll.pack(side="right", fill="y")
        table.pack(fill="both", expand=True)
        return table

    @staticmethod
    def replace_text(widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    def append_output(self, text):
        self.output.configure(state="normal")
        self.output.insert("end", text)
        self.output.configure(state="disabled")
        self.output.see("end")

    def choose_file(self, entry=False):
        filename = filedialog.askopenfilename(parent=self.root, filetypes=[("Python", "*.py"), ("Все файлы", "*")])
        if filename:
            if entry:
                self.target.set(filename)
                self.as_module.set(False)
            self.open_source(filename)

    def open_source(self, filename, line=None):
        """Показать исходный файл и при необходимости прокрутить к строке."""
        try:
            filename = canonical_path(filename)
            if filename != self.source_file:
                lines = read_source(filename).rstrip("\n").split("\n")
                self.replace_text(self.source, "\n".join(f"{number:5}  {text}" for number, text in enumerate(lines, 1)))
                self.source_file = filename
                self.file_label.configure(text=filename)
        except (ValueError, OSError) as error:
            self.status.set(str(error))
            return False
        self.mark_source()
        if line:
            self.source.see(f"{line}.0")
        return True

    def mark_source(self):
        for tag in ("current", "breakpoint", "pending"):
            self.source.tag_remove(tag, "1.0", "end")
        if self.frames and self.frames[0]["file"] == self.source_file:
            line = self.frames[0]["line"]
            self.source.tag_add("current", f"{line}.0", f"{line}.end")
        for filename, line in self.points | self.pending:
            if filename == self.source_file:
                tag = "pending" if (filename, line) in self.pending else "breakpoint"
                self.source.tag_add(tag, f"{line}.0", f"{line}.5")

    def source_click(self, event):
        line, column = map(int, self.source.index(f"@{event.x},{event.y}").split("."))
        if self.source_file and column < 5:
            self.toggle_breakpoint(self.source_file, line)

    def toggle_breakpoint(self, filename, line):
        point = (filename, line)
        if point in self.pending:
            return
        action = "remove" if point in self.points else "add"
        try:
            if self.session:
                self.session.send(action, file=filename, line=line)
                self.pending.add(point)
            elif action == "add":
                self.points.add((validate_breakpoint(filename, line), line))
            else:
                self.points.remove(point)
        except (ValueError, OSError) as error:
            self.status.set(str(error))
        self.refresh_breakpoints()

    def refresh_breakpoints(self):
        self.breakpoints.delete(*self.breakpoints.get_children())
        for filename, line in sorted(self.points | self.pending):
            label = f"{line} …" if (filename, line) in self.pending else str(line)
            self.breakpoints.insert("", "end", values=(filename, label))
        self.mark_source()

    def selected_breakpoint(self):
        selection = self.breakpoints.selection()
        if selection:
            filename, label = self.breakpoints.item(selection[0], "values")
            return filename, int(str(label).split()[0])
        return None

    def open_breakpoint(self, event=None):
        point = self.selected_breakpoint()
        if point:
            self.open_source(*point)

    def remove_breakpoint(self):
        point = self.selected_breakpoint()
        if point and point in self.points:
            self.toggle_breakpoint(*point)

    def select_frame(self, event=None):
        selection = self.stack.selection()
        self.locals.delete(*self.locals.get_children())
        if selection:
            frame = self.frames[int(selection[0])]
            for variable in frame["locals"]:
                self.locals.insert("", "end", values=variable)
            self.open_source(frame["file"], frame["line"])

    def show_frames(self, frames):
        self.frames = frames
        self.stack.delete(*self.stack.get_children())
        for index, frame in enumerate(frames):
            location = f'{Path(frame["file"]).name}:{frame["line"]}'
            self.stack.insert("", "end", iid=str(index), values=(frame["function"], location))
        if frames:
            self.stack.selection_set("0")
        self.select_frame()
        self.mark_source()
        self.set_controls()

    def set_controls(self):
        self.start_button.configure(state="disabled" if self.session else "normal")
        self.stop_button.configure(state="normal" if self.session else "disabled")
        for button in self.step_buttons:
            button.configure(state="normal" if self.frames else "disabled")

    def start(self):
        """Проверить поля запуска, затем открыть новый сеанс."""
        try:
            try:
                args = shlex.split(self.args.get())
            except ValueError as error:
                raise ValueError("Проверьте кавычки и обратные косые черты в аргументах") from error
            options = LaunchOptions.create(self.target.get().strip(), args, self.directory.get().strip(),
                                           as_module=self.as_module.get())
            self.session = Session(options, sorted(self.points), debug=self.debug)
        except (ValueError, OSError, RuntimeError) as error:
            self.status.set(str(error))
            return
        self.replace_text(self.output, "")
        self.status.set("Выполняется")
        self.set_controls()

    def resume(self, action):
        if self.session:
            try:
                self.session.send(action)
            except ValueError as error:
                self.status.set(str(error))
                return
            self.show_frames([])
            self.status.set("Выполняется")

    def handle_event(self, event):
        kind = event["type"]
        if kind == "output":
            self.append_output(event["text"])
        elif kind == "paused":
            self.status.set("Точка останова" if event["reason"] == "breakpoint" else "Остановлено на строке")
            self.show_frames(event["frames"])
        elif kind == "breakpoint":
            point = (event["file"], event["line"])
            self.pending.discard(point)
            if event["error"]:
                self.status.set(event["error"])
            elif event["action"] == "add":
                self.points.add(point)
            else:
                self.points.discard(point)
            self.refresh_breakpoints()
        elif kind == "finished":
            self.stop(event.get("error") or f'Программа завершилась с кодом {event["code"]}')
            if event.get("error"):
                self.append_output(event.get("traceback") or event["error"] + "\n")

    def poll_events(self):
        """Применять события в потоке Tkinter, не задерживая обработку кнопок."""
        for _ in range(100):
            event = self.session.receive() if self.session else None
            if event is None:
                break
            self.handle_event(event)
        self.poll_id = self.root.after(30, self.poll_events)

    def stop(self, message="Выполнение завершено пользователем"):
        if self.session:
            self.session.close()
            self.session = None
        self.status.set(message)
        self.pending.clear()
        self.show_frames([])
        self.refresh_breakpoints()

    def report_error(self, error_type, error, tb):
        self.status.set(f"Ошибка отладчика: {error}")
        if self.debug:
            self.append_output("".join(traceback.format_exception(error_type, error, tb)))

    def close(self):
        self.root.after_cancel(self.poll_id)
        self.stop()
        self.root.destroy()


def run_gui(debug=False):
    """Открыть главное окно и передать управление Tkinter."""
    root = tk.Tk()
    DebuggerWindow(root, debug)
    root.mainloop()
    return 0
