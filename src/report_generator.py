# src/report_generator.py
import os
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.image import MIMEImage
from datetime import datetime, timedelta
from src.config import EMPLOYEES, get_employee_status, get_work_time, APP_SETTINGS
import json
import glob

# Корень проекта — на уровень выше src (check-in/)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
PHOTOS_DIR = os.path.join(BASE_DIR, "photos")


# ---------------------------------------------------------------------------
# Утилиты
# ---------------------------------------------------------------------------

def _fix_mojibake(s: str) -> str:
    """Чиним 'РђРЅРґСЂРѕРЅРЅРёРєРѕРІ' -> 'Андронников' (UTF-8, прочитанный как CP1251)."""
    if not s:
        return s
    # Признак mojibake: строка начинается с 'Р' или 'С' и содержит типичные
    # для cp1251-как-utf8 пары. Пробуем обратное преобразование.
    try:
        if s.startswith(('Р', 'С')) and len(s) >= 3:
            fixed = s.encode('cp1251').decode('utf-8')
            # Если получилась осмысленная кириллица — берём
            if any('\u0400' <= ch <= '\u04FF' for ch in fixed):
                return fixed
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return s


def parse_photo_time(raw: str) -> str:
    """
    '225717' -> '22:57:17'
    '62553'  -> '06:25:53'   (zfill до 6)
    '084228' -> '08:42:28'
    """
    if not raw:
        return ""
    digits = ''.join(ch for ch in raw if ch.isdigit())
    if not digits:
        return raw
    digits = digits.zfill(6)
    if len(digits) >= 6:
        return f"{digits[0:2]}:{digits[2:4]}:{digits[4:6]}"
    return raw


def _parse_hhmmss(t: str):
    """'22:57:17' -> (h, m, s) или None."""
    if not t or ':' not in t:
        return None
    parts = t.split(':')
    try:
        h = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 0
        s = int(parts[2]) if len(parts) > 2 else 0
        if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60):
            return None
        return h, m, s
    except (ValueError, TypeError):
        return None


def calc_work_duration(checkin: str, checkout: str, ref_date: str):
    """
    Считает рабочее время между checkin и checkout.
    Поддерживает ночную смену (checkout < checkin => +1 сутки).
    Возвращает строку 'Xч Yм' или None.
    """
    ci = _parse_hhmmss(checkin) if checkin else None
    co = _parse_hhmmss(checkout) if checkout else None
    if not ci:
        return None

    try:
        base = datetime.strptime(ref_date, "%Y-%m-%d")
    except Exception:
        base = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    ci_dt = base.replace(hour=ci[0], minute=ci[1], second=ci[2])
    if co:
        co_dt = base.replace(hour=co[0], minute=co[1], second=co[2])
    else:
        # Ещё на работе — считаем до текущего момента
        co_dt = datetime.now()

    delta = co_dt - ci_dt
    # Ночная смена: уход "раньше" прихода => +1 сутки
    if delta.total_seconds() < 0:
        delta += timedelta(days=1)

    total_min = int(delta.total_seconds() // 60)
    if total_min < 0:
        return None
    h, m = divmod(total_min, 60)
    return f"{h}ч {m:02d}м"


# ---------------------------------------------------------------------------
# Генератор отчётов
# ---------------------------------------------------------------------------

class ReportGenerator:
    """Генератор отчетов с фотографиями"""

    def __init__(self):
        self.settings = APP_SETTINGS.copy()
        self.load_settings()

    def load_settings(self):
        """Загрузка настроек из settings.json (секция app_settings)."""
        if os.path.exists(SETTINGS_FILE):
            try:
                with open(SETTINGS_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                self.settings.update(data.get("app_settings", {}))
            except Exception as e:
                print(f"⚠️ ReportGenerator: не удалось загрузить settings.json: {e}")

    def get_employee_photos_for_date(self, date_str=None):
        """Получить фотографии сотрудников за указанную дату."""
        if date_str is None:
            date_str = datetime.now().strftime("%Y-%m-%d")

        photos_path = os.path.join(PHOTOS_DIR, date_str)
        photos = {}

        if os.path.exists(photos_path):
            for ext in ['jpg', 'jpeg', 'png']:
                pattern = os.path.join(photos_path, f"*.{ext}")
                for filepath in glob.glob(pattern):
                    filename = os.path.basename(filepath)
                    name_parts = filename.split('_')
                    if len(name_parts) < 2:
                        continue
                    employee_name = _fix_mojibake(name_parts[0])
                    raw_time = os.path.splitext(name_parts[1])[0]
                    display_time = parse_photo_time(raw_time)

                    if employee_name not in photos:
                        photos[employee_name] = []
                    photos[employee_name].append({
                        'path': filepath,
                        'filename': filename,
                        'time': raw_time,
                        'time_display': display_time,
                    })
        return photos

    def _build_combined(self, date_str):
        """
        Строит объединённый словарь emp_id -> {emp, checkin, checkout, forgot, on_work}
        для таблицы «Приход / Уход / Рабочее время».
        """
        combined = {}

        for emp in EMPLOYEES:
            emp_id = emp["id"]
            info = get_employee_status(emp_id)
            status = info.get("status", "off")
            checkin_time = info.get("time")
            checkout_time = info.get("checkout_time")
            checkin_date = info.get("date")
            checkout_date = info.get("checkout_date")         
            forgot = info.get("forgot_checkout", False)

            # Смена относится к этому дню, если приход ИЛИ уход пришёлся
            # на date_str, либо смена ещё открыта (сотрудник на работе).
            # Это ловит ночные смены (приход вчера, уход сегодня).
            relates_to_day = (
                checkin_date == date_str
                or checkout_date == date_str
                or status == "on"
            )
            if not relates_to_day:
                continue

            combined[emp_id] = {
                'emp': emp,
                'checkin': checkin_time,
                'checkin_date': checkin_date,
                'checkout': checkout_time,
                'forgot': forgot,
                'on_work': status == "on",
            }

        return combined

    def generate_report(self):
        """Генерация отчета для мастера цеха."""
        now = datetime.now()
        date_str = now.strftime("%Y-%m-%d")
        time_str = now.strftime("%H:%M:%S")

        arrived_employees = []
        left_employees = []
        current_employees = []
        forgot_employees = []

        for emp in EMPLOYEES:
            emp_id = emp["id"]
            info = get_employee_status(emp_id)
            status = info.get("status", "off")
            checkin_time = info.get("time")
            checkout_time = info.get("checkout_time")
            checkin_date = info.get("date")
            checkout_date = info.get("checkout_date")          # ← НОВОЕ
            forgot = info.get("forgot_checkout", False)

            record = {
                'emp': emp,
                'checkin_time': checkin_time,
                'checkin_date': checkin_date,                  # ← НОВОЕ
                'checkout_time': checkout_time,
            }

            # «Пришли сегодня» — приход сегодня, либо ночная смена,
            # начатая вчера и закрытая сегодня
            if checkin_time and (
                checkin_date == date_str
                or (checkout_date == date_str and checkin_date != date_str)
            ):
                arrived_employees.append(record)

            # «Ушли сегодня» — уход пришёлся на сегодня (в т.ч. ночная смена)
            if checkout_time and (
                checkin_date == date_str
                or checkout_date == date_str                  # ← ключевое
            ):
                if forgot:
                    forgot_employees.append(record)
                else:
                    left_employees.append(record)

            # «Сейчас на работе» — независимо от даты прихода
            if status == "on":
                current_employees.append(record)

        combined = self._build_combined(date_str)
        photos = self.get_employee_photos_for_date(date_str)

        html_content = self.generate_html_report(
            arrived_employees,
            left_employees,
            current_employees,
            forgot_employees,
            combined,
            photos,
            date_str,
            time_str,
        )

        return {
            'html': html_content,
            'date': date_str,
            'time': time_str,
            'photos': photos,
            'combined': combined,
            'arrived_count': len(arrived_employees),
            'left_count': len(left_employees),
            'current_count': len(current_employees),
            'forgot_count': len(forgot_employees),
            'total_photos': sum(len(v) for v in photos.values()),
        }

    def generate_html_report(self, arrived, left, current, forgot,
                             combined, photos, date_str, time_str):
        """Создание красивого HTML отчета."""
        # Если списки не переданы — восстановим из combined
        if not current:
            current = [
                {'emp': r['emp'],
                'checkin_time': r['checkin'],
                'checkout_time': r['checkout']}
                for r in combined.values() if r.get('on_work')
            ]
        if not forgot:
            forgot = [
                {'emp': r['emp'],
                'checkin_time': r['checkin'],
                'checkout_time': r['checkout']}
                for r in combined.values() if r.get('forgot')
            ]
        if not arrived:
            arrived = [
                {'emp': r['emp'],
                'checkin_time': r['checkin'],
                'checkout_time': r['checkout']}
                for r in combined.values() if r.get('checkin')
            ]
        if not left:
            left = [
                {'emp': r['emp'],
                'checkin_time': r['checkin'],
                'checkout_time': r['checkout']}
                for r in combined.values()
                if r.get('checkout') and not r.get('forgot') and not r.get('on_work')
            ]

        def fmt_time(t):
            """'22:57:17' -> '22:57'."""
            if not t:
                return "—"
            try:
                parts = t.split(':')
                if len(parts) >= 2:
                    return f"{parts[0]}:{parts[1]}"
                return t
            except Exception:
                return t

        total_photos = sum(len(v) for v in photos.values())

        # Сортировка: сначала «на работе», затем по фамилии
        combined_rows = sorted(
            combined.values(),
            key=lambda r: (not r['on_work'], r['emp']['name'].lower())
        )

        html = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="UTF-8">
            <style>
                body {{
                    font-family: 'Segoe UI', Arial, sans-serif;
                    background-color: #f5f5f5;
                    margin: 0;
                    padding: 20px;
                    color: #333;
                }}
                .container {{
                    max-width: 900px;
                    margin: 0 auto;
                    background-color: #ffffff;
                    border-radius: 12px;
                    box-shadow: 0 4px 20px rgba(0,0,0,0.1);
                    overflow: hidden;
                }}
                .header {{
                    background: linear-gradient(135deg, #1a1a3e 0%, #2a1a5e 100%);
                    color: white;
                    padding: 30px 40px;
                    border-bottom: 4px solid #e94560;
                }}
                .header h1 {{
                    margin: 0;
                    font-size: 28px;
                    font-weight: 600;
                }}
                .header .subtitle {{
                    margin-top: 8px;
                    font-size: 16px;
                    color: #aaaadd;
                }}
                .content {{
                    padding: 30px 40px;
                }}

                /* === Статистика: 5 в ряд на ПК === */
                .stats-grid {{
                    display: grid;
                    grid-template-columns: repeat(5, 1fr);
                    gap: 10px;
                    margin-bottom: 30px;
                }}
                .stat-card {{
                    background: #f8f9fa;
                    border-radius: 8px;
                    padding: 12px 10px;
                    border-left: 4px solid #e94560;
                    text-align: center;
                }}
                .stat-card .number {{
                    font-size: 26px;
                    font-weight: bold;
                    color: #1a1a3e;
                    line-height: 1.1;
                }}
                .stat-card .label {{
                    font-size: 12px;
                    color: #666;
                    margin-top: 4px;
                    line-height: 1.2;
                }}
                .stat-card.green {{ border-left-color: #4CAF50; }}
                .stat-card.orange {{ border-left-color: #FF9800; }}
                .stat-card.blue {{ border-left-color: #2196F3; }}
                .stat-card.warn {{ border-left-color: #FF5722; }}

                .section {{
                    margin-top: 30px;
                    border-top: 2px solid #eee;
                    padding-top: 25px;
                }}
                .section-title {{
                    font-size: 20px;
                    font-weight: 600;
                    color: #1a1a3e;
                    margin-bottom: 15px;
                    display: flex;
                    align-items: center;
                    gap: 10px;
                }}
                .employee-list {{
                    list-style: none;
                    padding: 0;
                    margin: 0;
                }}
                .employee-item {{
                    padding: 12px 16px;
                    background: #f8f9fa;
                    border-radius: 6px;
                    margin-bottom: 8px;
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                }}
                .employee-name {{
                    font-weight: 500;
                    font-size: 16px;
                }}
                .employee-time {{
                    color: #666;
                    font-size: 14px;
                    background: #e9ecef;
                    padding: 4px 12px;
                    border-radius: 12px;
                }}
                .employee-avatar {{ font-size: 24px; margin-right: 10px; }}

                /* === Таблица «Приход / Уход / Время» === */
                .report-table {{
                    width: 100%;
                    border-collapse: collapse;
                    margin-top: 10px;
                    font-size: 14px;
                }}
                .report-table th {{
                    background: #1a1a3e;
                    color: #fff;
                    padding: 10px 12px;
                    text-align: left;
                    font-weight: 600;
                }}
                .report-table td {{
                    padding: 10px 12px;
                    border-bottom: 1px solid #eee;
                }}
                .report-table tr:nth-child(even) td {{ background: #fafafa; }}
                .report-table tr.on-work td {{ background: #e8f4fd; }}
                .report-table .cell-time {{
                    font-family: 'Consolas', monospace;
                    white-space: nowrap;
                }}
                .report-table .cell-duration {{
                    font-weight: 600;
                    color: #1a1a3e;
                    white-space: nowrap;
                }}
                .report-table .cell-name {{ font-weight: 500; }}
                .report-table .cell-pos {{ color: #888; font-size: 12px; }}
                .muted {{ color: #999; }}

                .photos-section {{
                    margin-top: 30px;
                    border-top: 2px solid #eee;
                    padding-top: 25px;
                }}
                .photos-grid {{
                    display: grid;
                    grid-template-columns: repeat(auto-fill, minmax(120px, 1fr));
                    gap: 15px;
                    margin-top: 15px;
                }}
                .photo-item {{
                    background: #f8f9fa;
                    border-radius: 8px;
                    overflow: hidden;
                    box-shadow: 0 2px 8px rgba(0,0,0,0.1);
                    text-align: center;
                    padding: 10px;
                }}
                .photo-item img {{
                    width: 100%;
                    height: auto;
                    border-radius: 4px;
                    max-height: 150px;
                    object-fit: cover;
                }}
                .photo-item .photo-name {{
                    font-size: 12px;
                    color: #666;
                    margin-top: 6px;
                    font-weight: 500;
                }}
                .photo-item .photo-time {{
                    font-size: 11px;
                    color: #999;
                }}
                .footer {{
                    background: #f8f9fa;
                    padding: 20px 40px;
                    text-align: center;
                    color: #888;
                    font-size: 13px;
                    border-top: 1px solid #eee;
                }}
                .badge {{
                    display: inline-block;
                    padding: 3px 10px;
                    border-radius: 12px;
                    font-size: 12px;
                    font-weight: 600;
                }}
                .badge-green {{ background: #d4edda; color: #155724; }}
                .badge-red {{ background: #f8d7da; color: #721c24; }}
                .badge-orange {{ background: #fff3cd; color: #856404; }}
                .badge-blue {{ background: #d1ecf1; color: #0c5460; }}

                @media (max-width: 900px) {{
                    .stats-grid {{ grid-template-columns: repeat(2, 1fr); }}
                    .content {{ padding: 20px; }}
                }}
                @media (max-width: 480px) {{
                    .stats-grid {{ grid-template-columns: 1fr; }}
                    .header {{ padding: 20px; }}
                    .report-table {{ font-size: 12px; }}
                    .report-table th, .report-table td {{ padding: 6px 8px; }}
                }}
            </style>
        </head>
        <body>
            <div class="container">
                <div class="header">
                    <h1>🏭 Отчет по сотрудникам цеха</h1>
                    <div class="subtitle">📅 {date_str} | 🕐 {time_str}</div>
                </div>

                <div class="content">
                    <!-- Статистика в один ряд -->
                    <div class="stats-grid">
                        <div class="stat-card green">
                            <div class="number">{len(arrived)}</div>
                            <div class="label">✅ Пришли<br>сегодня</div>
                        </div>
                        <div class="stat-card orange">
                            <div class="number">{len(left)}</div>
                            <div class="label">❌ Ушли<br>сегодня</div>
                        </div>
                        <div class="stat-card blue">
                            <div class="number">{len(current)}</div>
                            <div class="label">👤 Сейчас<br>на работе</div>
                        </div>
                        <div class="stat-card warn">
                            <div class="number">{len(forgot)}</div>
                            <div class="label">⚠️ Забыли<br>«УШЁЛ»</div>
                        </div>
                        <div class="stat-card">
                            <div class="number">{total_photos}</div>
                            <div class="label">📸 Фото<br>за день</div>
                        </div>
                    </div>

                    <!-- Сейчас на работе (перемещено выше) -->
                    <div class="section">
                        <div class="section-title">
                            <span>👤 Сейчас на работе</span>
                            <span class="badge badge-blue">{len(current)}</span>
                        </div>
                        <ul class="employee-list">
        """

        if current:
            for item in current:
                emp = item['emp']
                work_time = get_work_time(emp["id"])
                html += f"""
                            <li class="employee-item">
                                <span>
                                    <span class="employee-avatar">{emp['avatar']}</span>
                                    <span class="employee-name">{emp['name']}</span>
                                    <span style="color:#888;font-size:14px;margin-left:10px;">{emp['position']}</span>
                                </span>
                                <span class="employee-time">⏱️ {work_time}</span>
                            </li>
                """
        else:
            html += """
                            <li class="employee-item" style="color:#999;justify-content:center;">
                                Нет сотрудников на работе
                            </li>
            """

        html += """
                        </ul>
                    </div>

                    <!-- Объединённая таблица: Приход / Уход / Время -->
                    <div class="section">
                        <div class="section-title">
                            <span>📋 Приход и уход сотрудников</span>
                            <span class="badge badge-green">{}</span>
                        </div>
                        <table class="report-table">
                            <thead>
                                <tr>
                                    <th>Сотрудник</th>
                                    <th>Приход</th>
                                    <th>Уход</th>
                                    <th>Рабочее время</th>
                                </tr>
                            </thead>
                            <tbody>
        """.format(len(combined_rows))

        if combined_rows:
            for row in combined_rows:
                emp = row['emp']
                checkin = fmt_time(row['checkin'])
                if row['checkout']:
                    checkout = fmt_time(row['checkout'])
                elif row['on_work']:
                    checkout = '<span class="muted">на работе</span>'
                else:
                    checkout = '<span class="muted">—</span>'

                duration = calc_work_duration(
                    row['checkin'],
                    row['checkout'],
                    row.get('checkin_date') or date_str,       # ← дата прихода
                )
                if not duration:
                    duration_html = '<span class="muted">—</span>'
                else:
                    duration_html = duration
                    if row['on_work']:
                        duration_html += ' <span class="badge badge-blue">идёт</span>'

                status_badges = ''
                if row['on_work']:
                    status_badges += ' <span class="badge badge-blue">на работе</span>'
                if row['forgot']:
                    status_badges += ' <span class="badge badge-orange">авто-закрыто</span>'

                row_class = ' class="on-work"' if row['on_work'] else ''
                html += f"""
                                <tr{row_class}>
                                    <td>
                                        <span class="cell-name">{emp['avatar']} {emp['name']}</span><br>
                                        <span class="cell-pos">{emp['position']}</span>
                                    </td>
                                    <td class="cell-time">{checkin}</td>
                                    <td class="cell-time">{checkout}</td>
                                    <td class="cell-duration">{duration_html}{status_badges}</td>
                                </tr>
                """
        else:
            html += """
                                <tr>
                                    <td colspan="4" style="text-align:center;color:#999;">
                                        Нет данных за сегодня
                                    </td>
                                </tr>
            """

        html += """
                            </tbody>
                        </table>
                    </div>

                    <!-- Забыли нажать УШЁЛ -->
                    <div class="section">
                        <div class="section-title">
                            <span>⚠️ Забыли нажать «УШЁЛ»</span>
                            <span class="badge badge-orange">{}</span>
                        </div>
                        <ul class="employee-list">
        """.format(len(forgot))

        if forgot:
            for item in forgot:
                emp = item['emp']
                checkin = fmt_time(item.get('checkin_time'))
                checkout = fmt_time(item.get('checkout_time'))
                html += f"""
                            <li class="employee-item" style="border-left:4px solid #FF9800;">
                                <span>
                                    <span class="employee-avatar">{emp['avatar']}</span>
                                    <span class="employee-name">{emp['name']}</span>
                                    <span style="color:#888;font-size:14px;margin-left:10px;">{emp['position']}</span>
                                </span>
                                <span>
                                    <span class="employee-time">🕐 {checkin} → {checkout}</span>
                                    <span class="badge badge-orange" style="margin-left:8px;">Авто-закрыто</span>
                                </span>
                            </li>
                """
        else:
            html += """
                            <li class="employee-item" style="color:#999;justify-content:center;">
                                Нет сотрудников, забывших нажать «УШЁЛ»
                            </li>
            """

        html += """
                        </ul>
                    </div>
        """

        # Фотографии
        if photos:
            html += """
                    <div class="photos-section">
                        <div class="section-title">📸 Фотографии сотрудников за день</div>
                        <div class="photos-grid">
            """
            for employee_name, photo_list in photos.items():
                for photo in photo_list[:3]:
                    cid = photo.get('cid') or photo['filename']
                    html += f"""
                            <div class="photo-item">
                                <img src="cid:{cid}" alt="{employee_name}">
                                <div class="photo-name">{employee_name}</div>
                                <div class="photo-time">🕐 {photo['time_display']}</div>
                            </div>
                    """
            html += """
                        </div>
                    </div>
            """

        html += f"""
                </div>

                <div class="footer">
                    <p>📧 Это автоматическое сообщение сгенерировано системой учета сотрудников</p>
                    <p style="font-size:11px;color:#aaa;">Не отвечайте на это письмо</p>
                </div>
            </div>
        </body>
        </html>
        """
        return html

    def send_report(self):
        """Отправка отчета по email (с подробным логированием)."""
        import traceback
        from datetime import datetime as _dt

        def log(msg):
            ts = _dt.now().strftime("%H:%M:%S")
            print(f"[{ts}] [REPORT] {msg}")

        log("=" * 60)
        log("🚀 Начало отправки отчета")

        try:
            self.load_settings()
            log("📂 Настройки загружены из settings.json")
        except Exception as e:
            log(f"❌ Не удалось загрузить настройки: {e}")
            return False

        smtp_server = self.settings.get("email_smtp_server", "")
        smtp_port   = self.settings.get("email_smtp_port", 587)
        sender      = self.settings.get("email_sender", "")
        password    = self.settings.get("email_password", "")
        receiver    = self.settings.get("email_receiver", "")

        log(f"   SMTP сервер : {smtp_server}")
        log(f"   SMTP порт   : {smtp_port}")
        log(f"   Отправитель : {sender}")
        log(f"   Получатель  : {receiver}")
        log(f"   Пароль      : {'*' * len(password) if password else '(пусто)'}")

        missing = []
        if not smtp_server: missing.append("email_smtp_server")
        if not smtp_port:   missing.append("email_smtp_port")
        if not sender:      missing.append("email_sender")
        if not password:    missing.append("email_password")
        if not receiver:    missing.append("email_receiver")

        if missing:
            log(f"❌ Не заполнены поля: {', '.join(missing)}")
            return False

        try:
            smtp_port = int(smtp_port)
        except (TypeError, ValueError):
            log(f"❌ Некорректный порт: {smtp_port}")
            return False

        # ---------- Генерация данных отчета ----------
        try:
            log("📝 Генерация данных отчета...")
            report_data = self.generate_report()
            log(f"   ✅ Данные готовы: "
                f"{report_data['arrived_count']} пришли, "
                f"{report_data['left_count']} ушли, "
                f"{report_data['current_count']} на работе, "
                f"{report_data['forgot_count']} забыли УШЁЛ, "
                f"{report_data['total_photos']} фото")
        except Exception as e:
            log(f"❌ Ошибка генерации отчета: {e}")
            traceback.print_exc()
            return False

        # ---------- Шаг 1: читаем фото в память, проставляем cid ----------
        # (прикреплять будем ПОСЛЕ HTML — так требует multipart/related)
        try:
            photos_to_attach = []   # список (cid, MIMEImage)
            attached_photos = 0
            failed_photos = 0

            for employee_name, photo_list in report_data['photos'].items():
                for photo in photo_list:
                    try:
                        with open(photo['path'], 'rb') as f:
                            img_data = f.read()

                        img = MIMEImage(img_data)
                        ext = os.path.splitext(photo['filename'])[1].lower()
                        if ext in ('.jpg', '.jpeg'):
                            img.add_header('Content-Type', 'image/jpeg')
                        elif ext == '.png':
                            img.add_header('Content-Type', 'image/png')

                        # ASCII Content-ID — без кириллицы
                        cid = f"photo_{attached_photos + 1}@report.local"
                        img.add_header('Content-ID', f'<{cid}>')
                        img.add_header('Content-Disposition', 'inline',
                                    filename=photo['filename'])

                        photo['cid'] = cid
                        photos_to_attach.append(img)
                        attached_photos += 1
                    except Exception as e:
                        failed_photos += 1
                        log(f"   ⚠️ Не удалось прикрепить {photo['filename']}: {e}")

            log(f"   ✅ Фото подготовлено: {attached_photos} "
                f"(ошибок: {failed_photos})")
        except Exception as e:
            log(f"❌ Ошибка подготовки фото: {e}")
            traceback.print_exc()
            return False

        # ---------- Шаг 2: генерируем HTML (cid уже проставлены) ----------
        try:
            html = self.generate_html_report(
                [], [], [], [],                       # восстановятся из combined
                report_data['combined'],
                report_data['photos'],
                report_data['date'],
                report_data['time'],
            )
            if not html or not html.strip():
                log("❌ HTML пустой — прерываем отправку")
                return False
            log(f"   ✅ HTML сгенерирован ({len(html)} символов)")
        except Exception as e:
            log(f"❌ Ошибка генерации HTML: {e}")
            traceback.print_exc()
            return False

        # ---------- Шаг 3: собираем письмо, HTML ПЕРВЫМ ----------
        try:
            log("✉️ Сборка MIME-сообщения...")

            # Корневой контейнер — mixed (на случай будущих вложений)
            msg = MIMEMultipart('related')
            msg['From'] = sender
            msg['To'] = receiver
            # Явное кодирование Subject — надёжнее для эмодзи
            from email.header import Header
            msg['Subject'] = Header(
                f"Отчет по сотрудникам цеха от {report_data['date']} {report_data['time']}",
                'utf-8'
            )

            # ⚠️ ВАЖНО: HTML-часть ПЕРВОЙ в multipart/related
            msg.attach(MIMEText(html, 'html', 'utf-8'))
            log("   ✅ HTML-часть прикреплена (первой)")

            # Теперь картинки — после HTML
            for img in photos_to_attach:
                msg.attach(img)
            log(f"   ✅ Картинки прикреплены ({len(photos_to_attach)})")

            total_size = len(msg.as_string())
            log(f"   📦 Размер письма: ~{total_size / 1024:.1f} КБ")
        except Exception as e:
            log(f"❌ Ошибка сборки письма: {e}")
            traceback.print_exc()
            return False

        # ---------- Шаг 4: SMTP ----------
        log(f"🔌 Подключение к {smtp_server}:{smtp_port} ...")
        try:
            server = smtplib.SMTP(smtp_server, smtp_port, timeout=30)
            log("   ✅ TCP-соединение установлено")
        except Exception as e:
            log(f"❌ Не удалось подключиться к SMTP: {e}")
            return False

        try:
            try:
                code, _ = server.ehlo()
                log(f"   EHLO → {code}")
            except Exception as e:
                log(f"   ⚠️ EHLO не удался: {e}")

            try:
                log("   🔒 STARTTLS ...")
                server.starttls()
                server.ehlo()
                log("   ✅ TLS-шифрование включено")
            except Exception as e:
                log(f"   ⚠️ STARTTLS не удался: {e} (продолжаем без шифрования)")

            log("   🔑 Авторизация ...")
            try:
                server.login(sender, password)
                log("   ✅ Авторизация успешна")
            except smtplib.SMTPAuthenticationError as e:
                log(f"❌ Ошибка авторизации: {e}")
                log("   Проверьте логин/пароль. Для Gmail нужен app-password.")
                server.quit()
                return False
            except Exception as e:
                log(f"❌ Ошибка авторизации: {e}")
                server.quit()
                return False

            log("   📤 Отправка письма ...")
            try:
                server.send_message(msg)
                log("   ✅ Письмо отправлено")
            except Exception as e:
                log(f"❌ Ошибка отправки: {e}")
                server.quit()
                return False

            try:
                server.quit()
                log("   👋 Соединение закрыто")
            except Exception:
                pass

            log(f"🎉 Отчет успешно отправлен на {receiver}")
            log("=" * 60)
            return True

        except Exception as e:
            log(f"❌ Непредвиденная ошибка SMTP: {e}")
            traceback.print_exc()
            try:
                server.quit()
            except Exception:
                pass
            return False


# Глобальный экземпляр
report_generator = ReportGenerator()