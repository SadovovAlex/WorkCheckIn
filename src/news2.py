# src/news2.py
"""
Модуль получения новостей страны с Lenta.ru (RSS).
Интерфейс совместим с news.py: get_news(force_refresh=False)
"""

import os
import json
import time
from datetime import datetime
import re

import requests
import xml.etree.ElementTree as ET

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(BASE_DIR, "cache")
NEWS2_CACHE_FILE = os.path.join(CACHE_DIR, "news2_cache.json")

os.makedirs(CACHE_DIR, exist_ok=True)

DEBUG_MODE = True


class News2Service:
    """Новости страны с Lenta.ru RSS"""

    RSS_URL = "https://ria.ru/export/rss2/archive/index.xml"
    CACHE_TTL_SECONDS = 30 * 60   # 30 минут
    MAX_NEWS = 7                  # 5–7 новостей
    HTTP_TIMEOUT = 15

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/rss+xml,application/xml,text/xml,*/*",
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
    }

    def __init__(self):
        self.cache = []
        self.last_update = None
        self._load_cache()

    def _log(self, msg):
        if not DEBUG_MODE:
            return
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        print(f"[{ts}] [NEWS2] {msg}")

    def _load_cache(self):
        if not os.path.exists(NEWS2_CACHE_FILE):
            return
        try:
            with open(NEWS2_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.cache = data.get("news", [])
            saved = data.get("saved_at")
            if saved:
                self.last_update = datetime.fromisoformat(saved)
            self._log(f"Кеш загружен ({len(self.cache)} шт.)")
        except Exception as e:
            self._log(f"Ошибка чтения кеша: {e}")

    def _save_cache(self):
        try:
            data = {
                "news": self.cache,
                "saved_at": (self.last_update or datetime.now()).isoformat(),
            }
            tmp = NEWS2_CACHE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, NEWS2_CACHE_FILE)
        except Exception as e:
            self._log(f"Ошибка сохранения кеша: {e}")

    def _fetch_rss(self):
        self._log(f"GET {self.RSS_URL}")
        t = time.time()
        try:
            r = requests.get(self.RSS_URL, headers=self.HEADERS, timeout=self.HTTP_TIMEOUT)
        except Exception as e:
            self._log(f"HTTP ошибка: {e}")
            return None

        self._log(f"HTTP {r.status_code} за {time.time()-t:.2f}s, {len(r.text)} байт")
        if r.status_code != 200:
            return None
        return r.text

    def _parse_rss(self, xml_text):
        if not xml_text:
            return []

        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError as e:
            self._log(f"Ошибка парсинга XML: {e}")
            return []

        items = root.findall(".//item")
        self._log(f"Найдено item: {len(items)}")

        import re
        from email.utils import parsedate_to_datetime

        def _clean_html(text):
            if not text:
                return ""
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"\s+", " ", text)
            return text.strip()

        news = []
        for item in items:
            title_el = item.find("title")
            link_el = item.find("link")
            desc_el = item.find("description")
            pub_el = item.find("pubDate")

            title = (title_el.text or "").strip() if title_el is not None else ""
            link = (link_el.text or "").strip() if link_el is not None else ""
            summary = _clean_html(desc_el.text) if desc_el is not None else ""

            time_str = ""
            if pub_el is not None and pub_el.text:
                try:
                    dt = parsedate_to_datetime(pub_el.text)
                    time_str = dt.strftime("%H:%M")
                except Exception:
                    pass

            if not title or not link:
                continue

            news.append({
                "title": title,
                "url": link,
                "summary": summary[:300],
                "time": time_str,
            })

            if len(news) >= self.MAX_NEWS:
                break

        return news

    def get_news(self, force_refresh=False):
        if not force_refresh and self.last_update and self.cache:
            delta = datetime.now() - self.last_update
            if delta.total_seconds() < self.CACHE_TTL_SECONDS:
                self._log(f"Отдаём кеш ({len(self.cache)} шт.)")
                return self.cache

        self._log("Обновляем новости страны...")
        xml_text = self._fetch_rss()
        if not xml_text:
            self._log("Не удалось получить RSS")
            return self.cache

        parsed = self._parse_rss(xml_text)
        if parsed:
            from concurrent.futures import ThreadPoolExecutor

            def _fill(item):
                if not item.get("summary"):
                    item["summary"] = self._fetch_summary_from_page(item["url"])
                return item

            with ThreadPoolExecutor(max_workers=5) as ex:
                parsed = list(ex.map(_fill, parsed))

        if not parsed:
            self._log("Парсер вернул пустой список")
            return self.cache

        

        self.cache = parsed
        self.last_update = datetime.now()
        self._save_cache()
        self._log(f"Загружено {len(parsed)} новостей")
        return self.cache

    # src/news2.py — добавить метод в класс News2Service:

    def _fetch_summary_from_page(self, url):
        """
        Скачать страницу новости и вытащить краткий текст.
        Приоритет: <meta name="description"> → og:description → первый <p>.
        """
        if not url:
            return ""
        try:
            r = requests.get(url, headers=self.HEADERS, timeout=10)
            if r.status_code != 200:
                return ""
            r.encoding = "utf-8"

            from bs4 import BeautifulSoup
            soup = BeautifulSoup(r.text, "html.parser")

            # 1) meta description — самый надёжный и короткий
            meta = soup.find("meta", attrs={"name": "description"})
            if meta and meta.get("content"):
                text = meta["content"].strip()
                if len(text) > 30:
                    return text[:300]

            # 2) og:description
            og = soup.find("meta", attrs={"property": "og:description"})
            if og and og.get("content"):
                text = og["content"].strip()
                if len(text) > 30:
                    return text[:300]

            # 3) первый абзац в статье
            article = soup.find("article") or soup.find("div", class_=re.compile("article|content|text"))
            if article:
                for p in article.find_all("p"):
                    text = p.get_text(" ", strip=True)
                    if len(text) > 40:
                        return text[:300]

            return ""
        except Exception as e:
            self._log(f"Не удалось получить текст {url}: {e}")
            return ""


# Глобальный экземпляр
news2_service = News2Service()


def get_news(force_refresh=False):
    return news2_service.get_news(force_refresh=force_refresh)