# src/parts_api.py
import json
import os
import re
import threading
from datetime import datetime

import requests

from src.config import BASE_DIR

CACHE_FILE = os.path.join(BASE_DIR, "parts_cache.json")

DEFAULT_COLOR = "#B51A34"
COLORS_BY_STATUS = {
    "ежедневно": "#B51A34",
    "необходимо": "#FF9800",
    "в наличии": "#00FF7B",
    "дефицит": "#FF4444",
    "план": "#D4DE15",
}


def _settings():
    """Актуальные app_settings (config.APP_SETTINGS обновляется при сохранении настроек)"""
    import src.config as cfg
    return cfg.APP_SETTINGS


def parts_settings():
    s = _settings()
    try:
        interval = int(s.get("parts_refresh_minutes", 10))
    except (TypeError, ValueError):
        interval = 10
    return {
        "enabled": bool(s.get("parts_enabled", False)),
        "url": (s.get("parts_url") or "").strip(),
        "key": (s.get("api_key") or "").strip(),
        "interval_min": max(1, min(interval, 1440)),
    }


def parts_url():
    """URL списка производства: parts_url, иначе api_url + /parts"""
    s = parts_settings()
    if s["url"]:
        return s["url"]
    api = (_settings().get("api_url") or "").strip()
    if not api:
        return ""
    api = api.rstrip("/")
    if api.endswith("/api/checkin"):
        return api + "/parts"
    return api


def normalize_color(raw, default=DEFAULT_COLOR):
    c = str(raw or "").strip().upper()
    if c and not c.startswith("#"):
        c = "#" + c
    if len(c) == 4:
        c = "#" + c[1] + c[1] + c[2] + c[2] + c[3] + c[3]
    return c if re.fullmatch(r"#[0-9A-F]{6}", c) else default


def normalize_parts(raw):
    """Список [{name, stock, status, color}] — безопасный вид для терминала"""
    out = []
    if not isinstance(raw, list):
        return out
    for p in raw:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name", "")).strip()
        if not name:
            continue
        try:
            stock = int(float(p.get("stock", 0)))
        except (TypeError, ValueError):
            stock = 0
        status = str(p.get("status", "")).strip()
        color = normalize_color(
            p.get("color"),
            COLORS_BY_STATUS.get(status.lower(), DEFAULT_COLOR),
        )
        out.append({
            "name": name[:150],
            "stock": max(0, stock),
            "status": status[:60],
            "color": color,
        })
    return out


def settings_parts():
    """Список из settings.json (fallback, когда система недоступна)"""
    import src.config as cfg
    return normalize_parts(cfg.PARTS)


def load_cache():
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_cache(parts, source="api"):
    try:
        data = {
            "parts": parts,
            "source": source,
            "synced_at": datetime.now().isoformat(),
        }
        tmp = CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CACHE_FILE)
    except Exception as e:
        print(f"⚠️ parts_api: не удалось сохранить кэш: {e}")


def fetch_parts():
    """GET списка производства из системы. Возвращает (ok, parts, message)"""
    s = parts_settings()
    if not s["enabled"]:
        return False, None, "Обновление из системы выключено"
    url = parts_url()
    if not url:
        return False, None, "Не задан URL списка (parts_url или api_url)"
    if not s["key"]:
        return False, None, "Не задан API-ключ (настройки → API)"
    try:
        resp = requests.get(url, headers={"X-API-Key": s["key"]}, timeout=15)
        if resp.status_code != 200:
            return False, None, f"HTTP {resp.status_code}: {resp.text[:120]}"
        data = resp.json()
        if not data.get("ok"):
            return False, None, str(data.get("error", "Сервер вернул ok=false"))
        parts = normalize_parts(data.get("parts"))
        save_cache(parts, "api")
        return True, parts, f"Принято из системы: {len(parts)} записей"
    except Exception as e:
        return False, None, str(e)


def refresh_parts():
    """Обновить список: API → кэш → settings.json. Возвращает (parts, source, message)"""
    ok, parts, msg = fetch_parts()
    if ok:
        return parts, "api", msg
    cached = load_cache()
    if cached.get("parts"):
        return normalize_parts(cached.get("parts")), "cache", msg
    return settings_parts(), "settings", msg


def get_parts():
    """Что показывать на терминале сейчас. Возвращает (parts, source, synced_at)"""
    s = parts_settings()
    if s["enabled"]:
        cached = load_cache()
        if cached.get("parts"):
            return normalize_parts(cached.get("parts")), cached.get("source", "cache"), cached.get("synced_at")
    return settings_parts(), "settings", None


def synced_at():
    """Время последней успешной синхронизации с системой (из кэса)"""
    return load_cache().get("synced_at")


def refresh_async(callback):
    """Не блокировать GUI: запрос в отдельном потоке, callback(parts, source, message)"""
    def _worker():
        try:
            parts, source, msg = refresh_parts()
        except Exception as e:
            parts, source, msg = None, None, str(e)
        callback(parts, source, msg)

    threading.Thread(target=_worker, daemon=True).start()
