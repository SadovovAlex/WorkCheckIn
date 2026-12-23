# ui_parts.py
import tkinter as tk
from datetime import datetime

from src.parts_api import normalize_parts

SOURCE_LABEL = {
    "api": "список из системы Русмаш",
    "cache": "список из кэса системы",
    "settings": "список из settings.json",
}


class PartsList:
    """Список деталей раздела «📦 ПРОИЗВОДСТВО»: прокрутка + обновление из API"""

    def __init__(self, parent, width, height, parts=None, source=None, synced_at=None):
        self.parent = parent
        self.width = width
        self.height = height
        self.parts = normalize_parts(parts)
        self.source = source
        self.synced_at = synced_at
        self.container = None
        self.canvas = None
        self.scroll_frame = None
        self.subtitle = None

    def create(self):
        """Создание виджета со списком деталей"""
        self.container = tk.Frame(self.parent, bg='#0a0a1a', width=self.width)
        self.container.pack(side='right', fill='y', padx=(0, 10), pady=10)
        self.container.pack_propagate(False)

        title = tk.Label(
            self.container,
            text="📦 ПРОИЗВОДСТВО",
            font=("Arial", 20, "bold"),
            bg='#0a0a1a',
            fg='#e94560'
        )
        title.pack()

        self.subtitle = tk.Label(
            self.container,
            text=self._subtitle_text(),
            font=("Arial", 10),
            bg='#0a0a1a',
            fg='#8888aa'
        )
        self.subtitle.pack(pady=(0, 8))

        # Canvas для прокрутки
        canvas_frame = tk.Frame(self.container, bg='#0a0a1a')
        canvas_frame.pack(expand=True, fill='both')

        self.canvas = tk.Canvas(
            canvas_frame,
            bg='#0a0a1a',
            highlightthickness=0,
            width=self.width - 20
        )
        self.canvas.pack(side='left', fill='both', expand=True)

        scrollbar = tk.Scrollbar(
            canvas_frame,
            orient='vertical',
            command=self.canvas.yview,
            bg='#1a1a3e',
            troughcolor='#0a0a1a'
        )
        scrollbar.pack(side='right', fill='y')
        self.canvas.config(yscrollcommand=scrollbar.set)

        self.scroll_frame = tk.Frame(self.canvas, bg='#0a0a1a')
        self.canvas.create_window((0, 0), window=self.scroll_frame, anchor='nw')

        self._render_items()

        def on_mousewheel(event):
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        self.canvas.bind('<MouseWheel>', on_mousewheel)

        return self.container

    def set_parts(self, parts, source=None, synced_at=None):
        """Обновить список (новый список из API/кэса/settings)"""
        new_parts = normalize_parts(parts)
        changed = new_parts != self.parts
        self.parts = new_parts
        self.source = source
        self.synced_at = synced_at

        if not self.container or not self.container.winfo_exists():
            return
        if self.subtitle and self.subtitle.winfo_exists():
            self.subtitle.config(text=self._subtitle_text())
        if changed:
            self._render_items()

    def _subtitle_text(self):
        label = SOURCE_LABEL.get(self.source, "источник: —")
        ts = ""
        if self.synced_at:
            try:
                ts = " · " + datetime.fromisoformat(str(self.synced_at)).strftime("%H:%M")
            except Exception:
                ts = ""
        if not self.parts:
            return label + ts + " · пусто"
        return label + ts

    def _render_items(self):
        """Перерисовать строки списка"""
        if not self.scroll_frame:
            return
        for child in self.scroll_frame.winfo_children():
            child.destroy()

        if not self.parts:
            empty = tk.Label(
                self.scroll_frame,
                text="Нет записей. Добавьте их в меню Check-in (раздел «Список на терминале»).",
                font=("Arial", 11),
                bg='#1a1a3e',
                fg='#8888aa',
                wraplength=self.width - 40,
                justify='left'
            )
            empty.pack(fill='x', padx=5, pady=6)
        else:
            for part in self.parts:
                self.create_part_item(self.scroll_frame, part)

        self.scroll_frame.update_idletasks()
        self.canvas.config(scrollregion=self.canvas.bbox('all'))

    def create_part_item(self, parent, part):
        """Создание элемента списка деталей"""
        item = tk.Frame(
            parent,
            bg='#1a1a3e',
            relief='flat',
            bd=1
        )
        item.pack(fill='x', padx=5, pady=3)

        # Статус (цветной индикатор)
        status_indicator = tk.Frame(
            item,
            bg=part["color"],
            width=5
        )
        status_indicator.pack(side='left', fill='y', padx=(0, 10))

        # Информация
        info_frame = tk.Frame(item, bg='#1a1a3e')
        info_frame.pack(side='left', fill='x', expand=True, padx=5, pady=5)

        # Название
        name_label = tk.Label(
            info_frame,
            text=part["name"],
            font=("Arial", 13, "bold"),
            bg='#1a1a3e',
            fg='white',
            anchor='w'
        )
        name_label.pack(fill='x')

        # Количество и статус
        bottom_frame = tk.Frame(info_frame, bg='#1a1a3e')
        bottom_frame.pack(fill='x')

        stock_label = tk.Label(
            bottom_frame,
            text=f"{part['stock']} шт.",
            font=("Arial", 12),
            bg='#1a1a3e',
            fg=part["color"]
        )
        stock_label.pack(side='left')

        status_label = tk.Label(
            bottom_frame,
            text=part["status"],
            font=("Arial", 11),
            bg='#1a1a3e',
            fg=part["color"]
        )
        status_label.pack(side='right')
