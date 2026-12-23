# main.py
# ⚠️ ВАЖНО: правки в builtins.print должны идти ДО импортов src.*,
# иначе config.py при импорте напечатает "📂 Состояние..." без времени.
import builtins
from datetime import datetime as _dt

_original_print = builtins.print

def _timestamped_print(*args, **kwargs):
    """Печатает с префиксом [YYYY-MM-DD HH:MM:SS.mmm]."""
    ts = _dt.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    _original_print(f"[{ts}]", *args, **kwargs)

builtins.print = _timestamped_print

# --- теперь обычные импорты ---
import tkinter as tk
from datetime import datetime
import json
import os

from src.config import APP_SETTINGS, EMPLOYEES, CAMERA_SETTINGS, SETTINGS_FILE
from src.ui_main import MainUI
from src.ui_employee import EmployeeDialog
from src.utils import IdleMonitor, TimeManager, AnimationManager
from src.camera import CameraManager
from src.face_recognition_module import face_recognition


class TouchTerminalApp:
    """Главное приложение"""

    def __init__(self):
        self.root = tk.Tk()

        # Загружаем настройки
        self.load_settings()

        # Получаем размеры экрана
        self.screen_width = self.root.winfo_screenwidth()
        self.screen_height = self.root.winfo_screenheight()

        # Настройка окна
        self.root.geometry(f"{self.screen_width}x{self.screen_height}+0+0")
        self.root.overrideredirect(True)
        self.root.attributes('-topmost', True)
        self.root.tk.call('tk', 'scaling', self.settings.get('font_size_scale', 1.5))
        self.root.configure(bg='#0a0a1a')

        self.root.lift()
        self.root.focus_force()

        self.protect_from_minimize()

        self.main_ui = MainUI(self.root, self.screen_width, self.screen_height)
        self.main_ui.create()

        idle_timeout = self.settings.get('idle_timeout', 10)
        self.idle_monitor = IdleMonitor(
            timeout_callback=self.on_idle_timeout,
            reset_callback=self.on_idle_reset,
            timeout=idle_timeout
        )
        self.idle_monitor.start()

        self.update_time()
        self.update_employee_times()

        self.check_forgotten_shifts()
        self.schedule_shift_auto_close()

        # ✅ Периодическое обновление погоды перенес в def run(self):
        #self.update_weather()                        # первый вызов сразу
        #self.schedule_weather_update()               # ← повтор каждые 15 минут

        # ✅ Новости — обновляем каждые 30 минут
        self.schedule_news_update()

        if self.settings.get('animation_enabled', True):
            self.start_star_animation()

        self.autodetect_camera()
        self.init_camera()
        self.init_face_recognition()

        from src.scheduler import scheduler
        scheduler.start()

        from src.api_reporter import start_reporter
        start_reporter()

        self.root.bind('<Button-1>', self.on_touch)
        self.root.bind('<Escape>', lambda e: self.main_ui.on_exit_click())
        self.root.bind('<Key>', self.on_key_press)

    # ---------- НАСТРОЙКИ ----------
    def load_settings(self):
        """Загрузка настроек из settings.json (секция app_settings)."""
        if os.path.exists(SETTINGS_FILE):
            try:
                with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
                    loaded = json.load(f)
                app_section = loaded.get("app_settings", {})
                APP_SETTINGS.update(app_section)
            except Exception as e:
                print(f"⚠️ Не удалось загрузить settings.json: {e}")

        self.settings = APP_SETTINGS

    # ---------- КАМЕРА ----------
    def init_camera(self):
        from src.camera import camera_manager
        print(f"📷 Открываем камеру id={CAMERA_SETTINGS.get('camera_id', 0)}...")
        camera_manager.start()

        # ✅ Не блокируем __init__: ждём готовности в фоне через root.after
        def _check_ready(attempt=0):
            if camera_manager.is_ready():
                print("✅ Камера готова (main)")
                return
            if attempt >= 50:          # 5 сек
                print("⚠️ Камера не открылась за 5 секунд")
                return
            self.root.after(100, lambda: _check_ready(attempt + 1))

        self.root.after(100, _check_ready)

    def autodetect_camera(self):
        if self.settings.get("camera_id_lock", False):
            print(f"📷 camera_id зафиксирован: {CAMERA_SETTINGS['camera_id']}")
            return

        preferred = CAMERA_SETTINGS.get("camera_id", 0)

        # ✅ БЫСТРАЯ ПРОВЕРКА: открываем текущий camera_id напрямую.
        # Это ~200-500 мс вместо 8+ сек перебора.
        import cv2
        try:
            cap = cv2.VideoCapture(preferred, cv2.CAP_DSHOW)
            if cap.isOpened():
                cap.release()
                print(f"✅ camera_id={preferred} рабочий — сканирование пропущено")
                return
            cap.release()
        except Exception as e:
            print(f"⚠️ Быстрая проверка camera_id={preferred} не удалась: {e}")

        # Только если быстрая проверка провалилась — полный скан
        try:
            cams = CameraManager.scan_cameras(max_index=3)
        except Exception as e:
            print(f"⚠️ Ошибка сканирования камер: {e}")
            return

        if not cams:
            print("❌ Камеры не найдены — оставляем текущий camera_id")
            return

        if any(c["index"] == preferred for c in cams):
            print(f"✅ Используем настроенный camera_id={preferred}")
            return

        usb = [c for c in cams if c["index"] >= 1]
        if usb:
            best = max(usb, key=lambda c: c["width"] * c["height"])
            CAMERA_SETTINGS["camera_id"] = best["index"]
            print(f"🎯 Автовыбор USB-камеры: id={best['index']} "
                f"({best['width']}x{best['height']})")
            return

        CAMERA_SETTINGS["camera_id"] = cams[0]["index"]
        print(f"🎯 Автовыбор камеры: id={cams[0]['index']}")

    # ---------- РАСПОЗНАВАНИЕ ЛИЦ ----------
    def init_face_recognition(self):
        """
        ВАЖНО: callback и root ставим ВСЕГДА (это дёшево и нужно для
        on_face_recognized, если пользователь включит распознавание на лету).
        А вот тяжёлую загрузку классификатора/лиц выполняем ТОЛЬКО если
        face_recognition_enabled == True.
        """
        face_recognition.root = self.root
        face_recognition.set_callback(self.on_face_recognized)

        if self.settings.get('face_recognition_enabled', False):
            print("🔍 Распознавание лиц включено — загружаем классификатор...")
            face_recognition.set_enabled(True)
            print("🔍 Распознавание лиц готово")
        else:
            print("🔍 Распознавание лиц отключено в настройках — "
                  "классификатор НЕ загружается")

    def on_face_recognized(self, employee_name):
        print(f"🔍 РАСПОЗНАН: {employee_name}")
        employee = next((e for e in EMPLOYEES if e["name"] == employee_name), None)

        if employee:
            if hasattr(self, 'main_ui') and hasattr(self.main_ui, 'dialog_manager'):
                if self.main_ui.dialog_manager.show_dialog:
                    print(f"⏳ Диалог уже открыт, пропускаем {employee_name}")
                    return
            self.root.after(0, lambda: self.show_employee_dialog(employee))

    def show_employee_dialog(self, employee):
        print(f"📱 Открытие диалога для: {employee['name']}")
        try:
            dialog = EmployeeDialog(
                self.root,
                self.screen_width,
                self.screen_height,
                employee,
                self.main_ui.on_employee_action
            )
            dialog.show()
        except Exception as e:
            print(f"❌ Ошибка открытия диалога: {e}")

    # ---------- ПРОЧЕЕ ----------
    def check_forgotten_shifts(self):
        """Закрывает смены, где сотрудник забыл нажать 'УШЁЛ',
        и обновляет затронутые карточки в UI."""
        try:
            from src.config import auto_close_forgotten_shifts
            changed = auto_close_forgotten_shifts()
            if changed and hasattr(self, 'main_ui'):
                # auto_close_forgotten_shifts меняет только те emp_id,
                # что были в статусе "on" и превысили лимит.
                # Перерисуем все карточки — дёшево и надёжно.
                for frame in self.main_ui.employee_frames:
                    if hasattr(frame, 'emp_data'):
                        self.main_ui.update_employee_status(frame.emp_data["id"])
        except Exception as e:
            print(f"⚠️ Ошибка проверки забытых смен: {e}")


    def schedule_shift_auto_close(self):
        """Проверка каждые 5 минут."""
        INTERVAL_MS = 5 * 60 * 1000

        def _tick():
            try:
                self.check_forgotten_shifts()
            finally:
                try:
                    self.root.after(INTERVAL_MS, _tick)
                except Exception:
                    pass

        self.root.after(INTERVAL_MS, _tick)

    def update_weather(self):
        if not (hasattr(self, 'main_ui') and hasattr(self.main_ui, 'update_weather')):
            return
        # ✅ Погода грузится в фоне, UI не блокируется
        import threading
        def _worker():
            try:
                self.main_ui.update_weather()
            except Exception as e:
                print(f"Ошибка обновления погоды: {e}")
        threading.Thread(target=_worker, daemon=True).start()

    def schedule_weather_update(self):
        """Планирует обновление погоды каждые 15 минут (900 000 мс)."""
        WEATHER_UPDATE_INTERVAL_MS = 15 * 60 * 1000

        def _do_update():
            try:
                self.update_weather()
                import src.config as _cfg
                # ✅ Сбрасываем кеш, чтобы следующий вызов взял свежую погоду
                _cfg._WEATHER_CACHE = None
            except Exception as e:
                print(f"⚠️ Ошибка обновления погоды: {e}")
            finally:
                self.root.after(WEATHER_UPDATE_INTERVAL_MS, _do_update)

    # def _create_news_widget(self, parent):
    #     """Блок новостей на экране ожидания. Загрузка — в фоне."""
    #     import threading

    #     frame = tk.Frame(parent, bg='#0a0a1a')
    #     frame.pack(pady=15, fill='x', padx=40)

    #     title = tk.Label(
    #         frame,
    #         text="📰 НОВОСТИ ЭЛЕКТРОСТАЛИ",
    #         font=("Arial", 18, "bold"),
    #         bg='#0a0a1a',
    #         fg='#e94560'
    #     )
    #     title.pack(anchor='w', pady=(0, 8))

    #     loading = tk.Label(
    #         frame,
    #         text="Загрузка новостей...",
    #         font=("Arial", 12),
    #         bg='#0a0a1a',
    #         fg='#666688'
    #     )
    #     loading.pack(anchor='w')

    #     def _load():
    #         try:
    #             from src.news import get_news
    #             news = get_news()
    #         except Exception as e:
    #             print(f"⚠️ Не удалось получить новости: {e}")
    #             news = []
    #         try:
    #             parent.after(0, lambda: _render(news))
    #         except Exception:
    #             pass

    #     def _render(news):
    #         # Если idle-экран уже уничтожен — ничего не рисуем
    #         try:
    #             if not loading.winfo_exists():
    #                 return
    #             loading.destroy()
    #         except Exception:
    #             return
    #         if not news:
    #             return

    #         for item in news[:3]:
    #             row = tk.Frame(frame, bg='#1a1a3e', padx=10, pady=8)
    #             row.pack(fill='x', pady=3)

    #             local_img = item.get("local_image")
    #             if local_img and os.path.exists(local_img):
    #                 try:
    #                     from PIL import Image, ImageTk
    #                     img = Image.open(local_img)
    #                     img.thumbnail((80, 80))
    #                     photo = ImageTk.PhotoImage(img)
    #                     lbl = tk.Label(row, image=photo, bg='#1a1a3e')
    #                     lbl.image = photo
    #                     lbl.pack(side='left', padx=(0, 10))
    #                 except Exception:
    #                     pass

    #             text_frame = tk.Frame(row, bg='#1a1a3e')
    #             text_frame.pack(side='left', fill='x', expand=True)

    #             news_title = tk.Label(
    #                 text_frame,
    #                 text=item["title"][:120],
    #                 font=("Arial", 13, "bold"),
    #                 bg='#1a1a3e',
    #                 fg='white',
    #                 anchor='w',
    #                 justify='left',
    #                 wraplength=800
    #             )
    #             news_title.pack(anchor='w')

    #             src = tk.Label(
    #                 text_frame,
    #                 text="Источник: regions.ru",
    #                 font=("Arial", 9),
    #                 bg='#1a1a3e',
    #                 fg='#8888aa',
    #                 anchor='w'
    #             )
    #             src.pack(anchor='w')

    #     threading.Thread(target=_load, daemon=True).start()

    def _create_news_widget2(self, parent):
        """Блок новостей на экране ожидания. Загрузка — в фоне."""
        import threading

        frame = tk.Frame(parent, bg='#0a0a1a')
        frame.pack(pady=15, fill='x', padx=40)

        title = tk.Label(
            frame,
            text="📰 НОВОСТИ",
            font=("Arial", 18, "bold"),
            bg='#0a0a1a',
            fg='#e94560'
        )
        title.pack(anchor='w', pady=(0, 8))

        loading = tk.Label(
            frame,
            text="Загрузка новостей...",
            font=("Arial", 12),
            bg='#0a0a1a',
            fg='#666688'
        )
        loading.pack(anchor='w')

        def _load():
            try:
                from src.news2 import get_news
                news = get_news()
            except Exception as e:
                print(f"⚠️ Не удалось получить новости: {e}")
                news = []
            try:
                parent.after(0, lambda: _render(news))
            except Exception:
                pass

        def _render(news):
            # Если idle-экран уже уничтожен — ничего не рисуем
            try:
                if not loading.winfo_exists():
                    return
                loading.destroy()
            except Exception:
                return
            if not news:
                return

            for item in news[:5]:
                row = tk.Frame(frame, bg='#1a1a3e', padx=10, pady=8)
                row.pack(fill='x', pady=3)

                local_img = item.get("local_image")
                if local_img and os.path.exists(local_img):
                    try:
                        from PIL import Image, ImageTk
                        img = Image.open(local_img)
                        img.thumbnail((80, 80))
                        photo = ImageTk.PhotoImage(img)
                        lbl = tk.Label(row, image=photo, bg='#1a1a3e')
                        lbl.image = photo
                        lbl.pack(side='left', padx=(0, 10))
                    except Exception:
                        pass

                text_frame = tk.Frame(row, bg='#1a1a3e')
                text_frame.pack(side='left', fill='x', expand=True)

                news_title = tk.Label(
                    text_frame,
                    text=item["title"][:120],
                    font=("Arial", 13, "bold"),
                    bg='#1a1a3e',
                    fg='white',
                    anchor='w',
                    justify='left',
                    wraplength=800
                )
                news_title.pack(anchor='w')

                # Короткий текст новости
                summary_text = (item.get("summary") or "").strip()
                if summary_text:
                    news_summary = tk.Label(
                        text_frame,
                        text=summary_text[:200],
                        font=("Arial", 10),
                        bg='#1a1a3e',
                        fg='#ccccdd',
                        anchor='w',
                        justify='left',
                        wraplength=800
                    )
                    news_summary.pack(anchor='w', pady=(2, 0))

                src = tk.Label(
                    text_frame,
                    text="Источник: rbc.ru",
                    font=("Arial", 9),
                    bg='#1a1a3e',
                    fg='#8888aa',
                    anchor='w'
                )
                src.pack(anchor='w')

        threading.Thread(target=_load, daemon=True).start()


    def schedule_parts_update(self):
        """Список «ПРОИЗВОДСТВО»: загружаем из системы и обновляем по расписанию."""
        from src.parts_api import refresh_parts, parts_settings, synced_at as parts_synced

        def _apply(parts, source, msg):
            try:
                stamp = parts_synced() if source and source != "settings" else None
                self.main_ui.update_parts(parts, source, stamp)
            except Exception as e:
                print(f"⚠️ Не удалось обновить список производства: {e}")

        def _do():
            def _worker():
                try:
                    parts, source, msg = refresh_parts()
                    print(f"📦 Список производства: {source} — {msg}")
                    self.root.after(0, lambda: _apply(parts, source, msg))
                except Exception as e:
                    print(f"⚠️ Список производства: {e}")
            try:
                import threading
                threading.Thread(target=_worker, daemon=True).start()
            except Exception as e:
                print(f"⚠️ Список производства: {e}")
            minutes = parts_settings()["interval_min"]
            try:
                self.root.after(minutes * 60000, _do)
            except Exception:
                pass

        self.root.after(500, _do)

    def schedule_news_update(self):
        NEWS_UPDATE_INTERVAL_MS = 30 * 60 * 1000

        def _do_update():
            try:
                from src.news import get_news
                get_news(force_refresh=True)
            except Exception as e:
                print(f"⚠️ Ошибка обновления новостей: {e}")
            finally:
                self.root.after(NEWS_UPDATE_INTERVAL_MS, _do_update)

        self.root.after(NEWS_UPDATE_INTERVAL_MS, _do_update)

    def update_employee_times(self):
        from src.config import get_employee_status, get_work_time

        if hasattr(self, 'main_ui'):
            for frame in self.main_ui.employee_frames:
                if hasattr(frame, 'emp_data'):
                    emp_id = frame.emp_data["id"]
                    emp_status = get_employee_status(emp_id)
                    is_on = emp_status.get("status") == "on"

                    if is_on:
                        work_time = get_work_time(emp_id)
                        for child in frame.winfo_children():
                            if isinstance(child, tk.Label) and "⏱️" in child.cget("text"):
                                child.config(text=f"⏱️ {work_time}")
                                break

        try:
            self.root.after(10000, self.update_employee_times)
        except Exception:
            pass

    def protect_from_minimize(self):
        self.root.bind('<Alt-F4>', lambda e: "break")
        self.root.bind('<Alt-Tab>', lambda e: "break")
        self.root.bind('<Super_L>', lambda e: "break")
        self.root.bind('<Super_R>', lambda e: "break")

    def start_star_animation(self):
        def should_animate():
            return not self.idle_monitor.is_idle and self.settings.get('animation_enabled', True)

        anim = AnimationManager.create_stars(
            self.root,
            self.screen_width,
            self.screen_height,
            should_animate
        )
        anim()

    def on_idle_timeout(self):
        if hasattr(self, 'main_ui'):
            if hasattr(self.main_ui, 'dialog_manager') and self.main_ui.dialog_manager.show_dialog:
                return
        self.root.after(0, self.show_idle_screen)

    def on_idle_reset(self):
        self.root.after(0, self.hide_idle_screen)

    def show_idle_screen(self):
        self.main_ui.hide()

        self.idle_frame = tk.Frame(self.root, bg='#0a0a1a')
        self.idle_frame.pack(expand=True, fill='both')

        self.idle_time_label = tk.Label(
            self.idle_frame, font=("Arial", 120, "bold"),
            bg='#0a0a1a', fg='#e94560'
        )
        self.idle_time_label.pack(expand=True)

        self.idle_date_label = tk.Label(
            self.idle_frame, font=("Arial", 36),
            bg='#0a0a1a', fg='#8888aa'
        )
        self.idle_date_label.pack()

        # ✅ Погода: показываем заглушку, обновляем в фоне
        weather_label = tk.Label(
            self.idle_frame, text="🌡️ загрузка...",
            font=("Arial", 32), bg='#0a0a1a', fg='white'
        )
        weather_label.pack(pady=10)

        import threading
        def _load_weather():
            try:
                from src.config import _get_weather_cached
                w = _get_weather_cached()
                text = f"{w['icon']} {w['temp']} | {w['condition']}"
            except Exception as e:
                print(f"⚠️ Погода недоступна: {e}")
                text = "🌡️ --"
            try:
                self.root.after(0, lambda: _update_label(text))
            except Exception:
                pass

        def _update_label(text):
            if weather_label.winfo_exists():
                weather_label.config(text=text)

        threading.Thread(target=_load_weather, daemon=True).start()

        self._create_news_widget2(self.idle_frame)

        hint = tk.Label(
            self.idle_frame, text="👆 Нажмите на экран для продолжения",
            font=("Arial", 24), bg='#0a0a1a', fg='#666688'
        )
        hint.pack(pady=20)

        self.update_idle_time()


    def update_idle_time(self):
        if hasattr(self, 'idle_frame') and self.idle_frame.winfo_exists():
            current = TimeManager.get_current_time()
            date = TimeManager.get_current_date()
            try:
                self.idle_time_label.config(text=current)
                self.idle_date_label.config(text=date)
            except Exception:
                pass
            self.root.after(1000, self.update_idle_time)

    def hide_idle_screen(self):
        if hasattr(self, 'idle_frame'):
            self.idle_frame.destroy()
            delattr(self, 'idle_frame')
        self.main_ui.show()

    def update_time(self):
        self.main_ui.update_time()
        self.root.after(1000, self.update_time)

    def on_touch(self, event):
        self.idle_monitor.reset()

    def on_key_press(self, event):
        self.idle_monitor.reset()

    def run(self):
        self.root.after(100, self.update_weather)
        self.root.after(200, self.schedule_weather_update)
        self.root.after(300, self.schedule_news_update)
        self.root.after(400, self.schedule_parts_update)
        self.root.mainloop()


if __name__ == "__main__":
    app = TouchTerminalApp()
    app.run()