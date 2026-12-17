#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
web_analyzer.py — универсальная программа для автоматизированного сбора,
извлечения и агрегации данных с веб-страниц из открытых источников.

Тема не ограничена: паводки, пожары, экономика, политика — программа извлекает
из любой страницы всё, что может, и собирает итоговый PDF-отчёт с общей
статистикой и статистикой по каждому сайту.

Что извлекается с каждой страницы
---------------------------------
* метаданные: заголовок, описание, автор, дата публикации, язык, раздел, ключевые слова;
* основной текст статьи (без меню, баннеров, подвалов) и структура заголовков;
* числовые факты: «более 12 тыс. домов», «1 531 человек», «640 см», «40 %» ... —
  значение, единица, что именно посчитано, контекст, место;
* сущности: места (регионы, города, страны), водные объекты, организации,
  персоны, названия в кавычках, даты, e-mail и телефоны;
* тематика текста (паводки, пожары, ЧС, погода, экономика, политика и др.);
* ключевые слова и словосочетания, краткое содержание (ключевые предложения);
* таблицы, ссылки (внутренние/внешние), изображения.

Результаты: report.pdf, hydro_*.csv, flood_*.csv, sources.csv, tables/*.csv

Запуск
------
    python web_analyzer.py URL [URL ...] [--out output]
    python web_analyzer.py --urls-file urls.txt
    python web_analyzer.py                      # интерактивный режим: адреса вводятся вручную
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser

try:
    import requests
    from bs4 import BeautifulSoup, Comment
except ModuleNotFoundError as _exc:
    _py = re.sub(r"pythonw(\.exe)?$", lambda m: "python" + (m.group(1) or ""), sys.executable, flags=re.I)  # pythonw — без консоли
    sys.exit(f"Не установлена библиотека «{_exc.name}» для ЭТОГО Python:\n    {sys.executable}\n\n"
             "У каждого Python свои пакеты. Установите их именно в него (скопируйте команду целиком):\n\n"
             f'    "{_py}" -m pip install requests beautifulsoup4 lxml matplotlib reportlab\n\n'
             "и запустите программу снова. Либо запускайте её тем Python, куда пакеты уже установлены.")

try:                                    # lxml быстрее и терпимее к «грязной» вёрстке
    import lxml  # noqa: F401
    PARSER = "lxml"
except ImportError:                     # без lxml работает встроенный парсер
    PARSER = "html.parser"

log = logging.getLogger("web_analyzer")
USER_AGENT = "WebAnalyzerResearchBot/1.0 (educational research project)"


# ============================================================================
# Загрузка страниц
# ============================================================================
TRACKING_PARAM = re.compile(r"^(utm_\w+|ysclid|yclid|gclid|fbclid|_openstat)$", re.I)


def clean_url(url: str) -> str:
    """Убирает метки отслеживания (utm_*, ysclid, ...) и якорь."""
    p = urlparse(url)
    if not p.scheme:
        return url
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
         if not TRACKING_PARAM.match(k)]
    return urlunparse(p._replace(query=urlencode(q), fragment=""))


class Fetched:
    def __init__(self, html: str, status: Optional[int], elapsed: float,
                 final_url: str, size: int):
        self.html, self.status, self.elapsed = html, status, elapsed
        self.final_url, self.size = final_url, size


class Fetcher:
    """HTTP-клиент: повторные попытки, пауза между запросами, robots.txt."""

    def __init__(self, timeout: float = 20, retries: int = 3, delay: float = 1.0,
                 respect_robots: bool = True):
        self.timeout, self.retries, self.delay = timeout, retries, delay
        self.respect_robots = respect_robots
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
            "Accept-Language": "ru,en;q=0.8",
        })
        self._robots: dict[str, RobotFileParser] = {}
        self._last = 0.0

    def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        p = urlparse(url)
        base = f"{p.scheme}://{p.netloc}"
        rp = self._robots.get(base)
        if rp is None:
            rp = RobotFileParser()
            try:
                r = self.session.get(base + "/robots.txt", timeout=self.timeout)
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                else:
                    rp.allow_all = True
            except requests.RequestException:
                rp.allow_all = True
            self._robots[base] = rp
        return rp.can_fetch(USER_AGENT, url)

    def get(self, url: str) -> Fetched:
        if not re.match(r"^https?://", url, re.I):            # локальный файл
            path = Path(re.sub(r"^file://", "", url))
            raw = path.read_bytes()
            return Fetched(raw.decode("utf-8", errors="replace"), None, 0.0,
                           path.resolve().as_uri(), len(raw))
        if not self.allowed(url):
            raise PermissionError("robots.txt запрещает автоматическую загрузку")

        last_exc: Exception = RuntimeError("не удалось загрузить страницу")
        for attempt in range(1, self.retries + 1):
            wait = self.delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            t0 = time.perf_counter()
            try:
                r = self.session.get(url, timeout=self.timeout)
                elapsed = time.perf_counter() - t0
                self._last = time.monotonic()
                if r.status_code in (429, 500, 502, 503, 504):
                    raise requests.HTTPError(f"HTTP {r.status_code}")
                r.raise_for_status()
                ctype = r.headers.get("Content-Type", "").lower()
                if ctype and not any(t in ctype for t in ("html", "xml", "text")):
                    raise ValueError(f"неподдерживаемый тип содержимого: {ctype}")
                if not r.encoding or r.encoding.lower() == "iso-8859-1":
                    r.encoding = r.apparent_encoding           # windows-1251 и т. п.
                return Fetched(r.text, r.status_code, elapsed, r.url, len(r.content))
            except requests.RequestException as exc:
                last_exc = exc
                log.warning("Попытка %d/%d для %s не удалась: %s", attempt, self.retries, url, exc)
                if attempt < self.retries:
                    time.sleep(2 ** attempt)
        raise last_exc


# ============================================================================
# Текстовые утилиты
# ============================================================================
def norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " ").replace(" ", " ")
                  .replace("​", "")).strip()


def yo(s: str) -> str:
    return s.replace("ё", "е").replace("Ё", "Е")


STOP_WORDS = set(yo("""
и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по только ее мне было вот от меня
еще нет о из ему теперь когда даже ну вдруг ли если уже или ни быть был него до вас нибудь опять уж вам ведь там
потом себя ничего ей может они тут где есть надо ней для мы тебя их чем была сам чтоб без будто чего раз тоже себе
под будет ж тогда кто этот того потому этого какой совсем ним здесь этом один почти мой тем чтобы нее сейчас были
куда зачем всех никогда можно при наконец два об другой хоть после над больше тот через эти нас про всего них
какая много разве три эту моя впрочем хорошо свою этой перед иногда лучше чуть том нельзя такой им более всегда
конечно всю между также которые который которая которое которых которого которому которой своих свои этих такие
менее очень является являются около свыше данным данные данных данной году года лет время сообщил сообщила сообщили
сообщается словам отметили отметил рассказал заявил говорится ряд числе число числа либо или однако поэтому
остаются остается стало стали станет будут может могут должен должны нужно необходимо сейчас вновь пока ещё
января февраля марта апреля мая июня июля августа сентября октября ноября декабря общая общий общее
которые которым которыми этого этому этими
the a an and or of to in on for with at by from is are was were be been this that it its as not
"""
).split())

ADJ_END = re.compile(r"(ый|ий|ой|ая|яя|ое|ее|ые|ие|ых|их|ого|его|ому|ему|ым|ую|юю|ыми|ими)$")
_CASE_END = re.compile(r"(ыми|ими|ого|его|ому|ему|ами|ями|ов|ев|ей|ом|ем|ах|ях|ых|их|ым|им|ую|юю|ая|яя|"
                       r"ое|ее|ые|ие|ый|ий|ой|ть|ся|ет|ют|ут|ит|ат|ят|а|я|ы|и|у|ю|е|о|ь|й)$")


def stem(word: str) -> str:
    w = yo(word.lower())
    if len(w) > 5 and re.search(r"[а-я]", w):
        w = _CASE_END.sub("", w, count=1)
    return w


def name_key(name: str) -> str:
    """Ключ группировки имён: «Оренбурге» и «Оренбурга» -> один ключ."""
    return " ".join(stem(w) for w in re.split(r"[\s-]+", name) if w)


WORD_RE = re.compile(r"[А-Яа-яЁёA-Za-z]+(?:-[А-Яа-яЁёA-Za-z]+)*")
# сокращения мест и имён защищаем всегда; единицы и «руб.» — только если дальше строчная буква или цифра
# (иначе «поднялся на 18 см. Расход воды…» склеивало бы два предложения)
_ABBR = re.compile(r"(?<![/\w])(им|ул|д|х|с|п|сл|нп|пгт|обл|р|пос|ст|гг?|др|пр|рис|стр|напр|тел)\.(?=\s)")
_ABBR_UNIT = re.compile(r"(?<![/\w])(тыс|млн|млрд|трлн|руб|коп|см|мм|км|кв|куб|чел|м)\.(?=\s+[а-яё0-9(])")


def split_sentences(par: str) -> list[str]:
    par = _ABBR.sub(lambda m: m.group(1) + "․", par)
    par = _ABBR_UNIT.sub(lambda m: m.group(1) + "․", par)
    parts = re.split(r"(?<=[.!?…])\s+(?=[«\"“(]?[А-ЯЁA-Z0-9])", par)
    return [p.replace("․", ".").strip() for p in parts if len(p.strip()) >= 15]


# ============================================================================
# Даты
# ============================================================================
MONTHS = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6, "июля": 7,
          "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12}
MONTH_ALT = "|".join(MONTHS)
D_RU = re.compile(rf"\b(\d{{1,2}})\s+({MONTH_ALT})(?:\s+(\d{{4}}))?", re.I)
D_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
D_NUM = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b")


def _safe_date(y: int, m: int, d: int) -> Optional[str]:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def find_dates(text: str) -> list[tuple[int, str, Optional[str]]]:
    """[(позиция, текст, ISO-дата или None)]"""
    found = []
    for m in D_ISO.finditer(text):
        found.append((m.start(), m.group(0), _safe_date(int(m[1]), int(m[2]), int(m[3]))))
    for m in D_NUM.finditer(text):
        found.append((m.start(), m.group(0), _safe_date(int(m[3]), int(m[2]), int(m[1]))))
    for m in D_RU.finditer(text):
        iso = _safe_date(int(m[3]), MONTHS[m[2].lower()], int(m[1])) if m[3] else None
        found.append((m.start(), m.group(0), iso))
    return sorted(found)


def first_iso_date(text: str) -> Optional[str]:
    return next((iso for _, _, iso in find_dates(text) if iso), None)


# ============================================================================
# Метаданные страницы
# ============================================================================
def jsonld_items(soup: BeautifulSoup) -> list[dict]:
    items: list[dict] = []
    for s in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        try:
            data = json.loads(s.string or s.get_text() or "")
        except Exception:
            continue
        stack = [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
            elif isinstance(d, dict):
                items.append(d)
                if "@graph" in d:
                    stack.append(d["@graph"])
    return items


def _person_names(v) -> list[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [v["name"]] if isinstance(v.get("name"), str) else []
    if isinstance(v, list):
        return [n for x in v for n in _person_names(x)]
    return []


def extract_metadata(soup: BeautifulSoup, url: str) -> dict:
    metas: dict[str, str] = {}
    for m in soup.find_all("meta"):
        k = (m.get("property") or m.get("name") or m.get("itemprop") or "").lower()
        v = norm_ws(m.get("content") or "")
        if k and v and k not in metas:
            metas[k] = v
    ld = jsonld_items(soup)
    ld_val = lambda key: next((d[key] for d in ld if d.get(key)), None)  # noqa: E731

    title = (metas.get("og:title") or (soup.title.get_text(strip=True) if soup.title else "")
             or (soup.h1.get_text(" ", strip=True) if soup.h1 else ""))
    authors = _person_names(ld_val("author")) if ld_val("author") else []
    for k in ("author", "article:author", "og:article:author", "byl", "dc.creator"):
        if metas.get(k) and not metas[k].startswith("http"):
            authors.append(metas[k])
    rel = soup.find(attrs={"rel": "author"}) or soup.find(attrs={"itemprop": "author"})
    if rel and rel.get_text(strip=True) and len(rel.get_text(strip=True)) < 60:
        authors.append(norm_ws(rel.get_text(" ", strip=True)))
    authors = list(dict.fromkeys(a for a in map(norm_ws, authors) if a))

    pub_raw = (metas.get("article:published_time") or metas.get("og:article:published_time")
               or ld_val("datePublished") or metas.get("datepublished") or metas.get("pubdate")
               or metas.get("publish-date") or metas.get("date") or metas.get("dc.date") or "")
    if not pub_raw:
        t = soup.find("time", attrs={"datetime": True})
        pub_raw = t["datetime"] if t else ""
    published = ""
    if pub_raw:
        mm = re.match(r"\d{4}-\d{2}-\d{2}", str(pub_raw))
        published = mm.group(0) if mm else (first_iso_date(str(pub_raw)) or "")

    kws = [k.strip() for k in re.split(r"[,;]", metas.get("keywords", "")) if k.strip()][:15]
    canonical = soup.find("link", rel="canonical")
    html_tag = soup.find("html")
    return {
        "title": norm_ws(title),
        "description": metas.get("og:description") or metas.get("description") or "",
        "authors": authors[:4],
        "published": published,
        "modified": str(metas.get("article:modified_time") or ld_val("dateModified") or "")[:10],
        "site_name": metas.get("og:site_name") or metas.get("application-name") or "",
        "lang": (html_tag.get("lang") if html_tag else "") or metas.get("og:locale", ""),
        "keywords": kws,
        "section": metas.get("article:section") or metas.get("section") or "",
        "og_type": metas.get("og:type", ""),
        "canonical": canonical.get("href", "") if canonical else "",
        "schema_types": sorted({str(d.get("@type")) for d in ld if d.get("@type")})[:6],
    }


# ============================================================================
# Основной текст страницы
# ============================================================================
DROP_TAGS = ["script", "style", "noscript", "iframe", "svg", "form", "nav", "footer",
             "aside", "button", "select", "template", "canvas"]
BOILER_RE = re.compile(r"(comment|share|sharing|social|menu|banner|advert|promo|related|subscrib|"
                       r"cookie|popup|breadcrumb|sidebar|newsletter|widget|recommend|toolbar|teaser)", re.I)
GOOD_RE = re.compile(r"(article|content|post|entry|body|text|story)", re.I)


def extract_content(soup: BeautifulSoup) -> tuple[list[str], list[tuple[int, str]]]:
    """Возвращает (абзацы основного текста, заголовки[(уровень, текст)]). Разрушает soup."""
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()
    for t in soup.find_all(DROP_TAGS):
        t.decompose()
    for t in soup.find_all(True):
        try:
            ident = " ".join(t.get("class") or []) + " " + (t.get("id") or "")
            if t.name in ("html", "body") or not ident.strip() or not BOILER_RE.search(ident):
                continue
            if len(t.find_all("p")) <= 5:          # не удаляем обёртки со всей статьёй
                t.decompose()
        except AttributeError:                      # уже удалён вместе с родителем
            continue

    scores: dict[int, float] = defaultdict(float)
    nodes: dict[int, object] = {}
    for p in soup.find_all("p"):
        n = len(p.get_text(" ", strip=True))
        if n < 40:
            continue
        for level, par in enumerate((p.parent, p.parent.parent if p.parent else None)):
            if par is None or par.name in ("[document]", "html"):
                continue
            scores[id(par)] += n / (1 + level)
            nodes[id(par)] = par
    best = None
    if scores:
        def weight(i: int) -> float:
            node = nodes[i]
            ident = " ".join(node.get("class") or []) + " " + (node.get("id") or "")
            bonus = 1.3 if (node.name == "article" or node.get("itemprop") == "articleBody"
                            or GOOD_RE.search(ident)) else 1.0
            return scores[i] * bonus
        best = nodes[max(scores, key=weight)]

    blocks, headings = [], []
    root = best if best is not None else soup
    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li"]):
        txt = norm_ws(el.get_text(" ", strip=True))
        if not txt:
            continue
        if el.name.startswith("h"):
            if len(txt) <= 200:
                headings.append((int(el.name[1]), txt))
                blocks.append(txt if re.search(r"[.!?]$", txt) else txt + ".")
        elif el.name == "p" and len(txt) >= 20:
            blocks.append(txt)
        elif el.name == "li" and len(txt) >= 25:
            blocks.append(txt)
    if sum(len(b) for b in blocks) < 300:           # запасной вариант: весь текст страницы
        lines = [norm_ws(x) for x in soup.get_text("\n").split("\n")]
        blocks = [x for x in lines if len(x) >= 30]
    seen, uniq = set(), []
    for b in blocks:
        if b not in seen:
            seen.add(b)
            uniq.append(b)
    return uniq, headings


# ============================================================================
# Числовые факты
# ============================================================================
NUM_RE = re.compile(r"(?<![\w.,:/-])(\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)")
MULT_RE = re.compile(r"\s*(тыс(?:яч\w*)?|млн|миллион\w*|млрд|миллиард\w*|трлн|триллион\w*)\.?", re.I)
PCT_RE = re.compile(r"\s*(%|процент\w*)", re.I)
UNIT_RE = re.compile(
    r"\s*(°\s?[CcСс]\b|градус\w*|м3/с|м³/с|км/ч|м/с|мм\b|см\b|км\b|кг\b|тонн\w*|га\b|гектар\w*|"
    r"метр\w*|м\b|литр\w*|баллов|балла|балл\b|руб\w*|₽|долл\w*|\$|евро|€)", re.I)
MONTH_AFTER = re.compile(rf"\s*({MONTH_ALT})\b", re.I)
YEAR_AFTER = re.compile(r"\s*(г\b|года\b|году\b|годе\b|год\b|гг\b)", re.I)
QUAL_RE = re.compile(r"(не\s+менее|не\s+более|более|менее|около|свыше|почти|порядка|примерно|до|от|всего)\s+$", re.I)
IMPLIED_RE = re.compile(r"\s*(?:(?:были|было|будут|уже|также)\s+)?(?:эвакуирован\w*|госпитализирован\w*|отселен\w*|"
                        r"погибш\w*|погиб\w*|пострадал\w*|спасен\w*|спасён\w*)", re.I)
OBJ_WORD = re.compile(r"\s*([А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z-]*)")
UNIT_CANON = (("°", "°C"), ("градус", "°"), ("м3/с", "м³/с"), ("м³/с", "м³/с"), ("км/ч", "км/ч"),
              ("м/с", "м/с"), ("мм", "мм"), ("см", "см"), ("км", "км"), ("кг", "кг"),
              ("тонн", "т"), ("га", "га"), ("гектар", "га"), ("метр", "м"), ("м", "м"),
              ("литр", "л"), ("балл", "балл"), ("руб", "руб."), ("₽", "руб."), ("долл", "долл."),
              ("$", "долл."), ("евро", "евро"), ("€", "евро"))
MONEY_UNITS = {"руб.", "долл.", "евро"}


def canon_unit(u: str) -> str:
    ul = u.strip().lower()
    for pref, canon in UNIT_CANON:
        if ul.startswith(pref):
            return canon
    return ul


VERB_END = re.compile(r"(ли|лись|лся|лась|ются|ется|ться|тся|ены|ена|ено|аны|ана|ано|ает|яет|ует|уют|ают|яют|ило|ились)$")
MEASURE_SUBJ = re.compile(
    r"(?<![а-яё])(уров(?:ень|н\w+)(?:\s+воды)?|температур\w+|площад\w+|расход\w*(?:\s+воды)?|осадк\w+|высот\w+|"
    r"глубин\w+|скорост\w+|ущерб\w*|сумм\w+|выплат\w+|стоимост\w+|ветр\w*|превышени\w+|"
    r"критическ\w+\s+отметк\w+|отметк\w+|магнитуд\w+|объ[её]м\w*|прирост\w*)", re.I)
SUBJ_CANON = (("критическ", "критическая отметка"), ("отметк", "отметка"), ("уров", "уровень"),
              ("температур", "температура"), ("площад", "площадь"), ("расход", "расход"),
              ("осадк", "осадки"), ("высот", "высота"), ("глубин", "глубина"),
              ("скорост", "скорость"), ("ущерб", "ущерб"), ("сумм", "сумма"), ("выплат", "выплаты"),
              ("стоимост", "стоимость"), ("ветр", "ветер"), ("превышени", "превышение"),
              ("магнитуд", "магнитуда"), ("объ", "объём"), ("прирост", "прирост"))


def measure_subject(before: str) -> str:
    """Что измерено: ближайшее слева «уровень воды», «температура», «площадь»..."""
    ms = list(MEASURE_SUBJ.finditer(yo(before[-90:].lower())))
    if not ms:
        return ""
    txt = ms[-1].group(1)
    canon = next((c for p, c in SUBJ_CANON if txt.startswith(p)), txt)
    return canon + (" воды" if "воды" in txt and canon in ("уровень", "расход") else "")


def take_obj(s: str, pos: int) -> tuple[str, int]:
    """Берёт слова, названные после числа: «жилых домов», «приусадебных участков»."""
    words, end = [], pos
    while len(words) < 3:
        m = OBJ_WORD.match(s, end)
        if not m:
            break
        w = m.group(1)
        lw = yo(w.lower())
        if lw in STOP_WORDS or len(lw) < 3 or (not words and VERB_END.search(lw)):
            break
        words.append(w)
        end = m.end()
        if not (ADJ_END.search(lw) and len(lw) >= 5):    # прилагательное ждёт существительное
            break
    return " ".join(words), end


def extract_quantities(sent: str) -> list[dict]:
    out = []
    for m in NUM_RE.finditer(sent):
        s, e = m.span()
        if re.match(r":\d\d", sent[e:]) or (s > 0 and sent[s - 1] in "№#"):
            continue                                       # время «10:28», номера
        try:
            num = float(re.sub(r"[   ]", "", m.group(1)).replace(",", "."))
        except ValueError:
            continue
        pos, mult = e, 1.0
        mm = MULT_RE.match(sent, pos)
        if mm:
            k = mm.group(1).lower()
            mult = 1e3 if k.startswith("тыс") else 1e6 if k.startswith(("млн", "миллион")) \
                else 1e9 if k.startswith(("млрд", "миллиард")) else 1e12
            pos = mm.end()
        if MONTH_AFTER.match(sent, pos):                   # «13 апреля» — это дата
            continue
        if 1900 <= num <= 2100 and YEAR_AFTER.match(sent, pos):
            continue
        kind, unit = "count", ""
        pm = PCT_RE.match(sent, pos)
        if pm:
            kind, unit, pos = "percent", "%", pm.end()
        else:
            um = UNIT_RE.match(sent, pos)
            if um:
                unit = canon_unit(um.group(1))
                kind = "money" if unit in MONEY_UNITS else "measure"
                pos = um.end()
        obj, pos2 = take_obj(sent, pos)
        if kind == "count":
            if obj:
                label, pos = obj, pos2
            elif IMPLIED_RE.match(sent, pos):              # «более 41 000 были эвакуированы»
                label = "человек"
            else:
                continue                                   # число без пояснения не информативно
        else:
            label = measure_subject(sent[:s])              # что именно измерено
        qm = QUAL_RE.search(sent[max(0, s - 16):s])
        qual = re.sub(r"\s+", " ", qm.group(1).lower()) if qm else ""
        start = s - (len(qm.group(0)) if qm else 0)
        ctx = sent if len(sent) <= 230 else "…" + sent[max(0, s - 110): pos + 110] + "…"
        out.append({"value": num * mult, "unit": unit, "kind": kind, "label": label,
                    "qualifier": qual, "raw": sent[start:pos].strip(), "context": ctx})
    return out


# ============================================================================
# Сущности: места, организации, персоны, водные объекты
# ============================================================================
PLACE_NAMES = """
Москва Санкт-Петербург Петербург Севастополь Адыгея Алтай Башкортостан Башкирия Бурятия Дагестан Ингушетия
Кабардино-Балкария Калмыкия Карачаево-Черкесия Карелия Крым Мордовия Якутия Татарстан Тыва Хакасия Чечня
Чувашия Камчатка Кубань Краснодар Красноярск Пермь Приморье Ставрополь Хабаровск Благовещенск Архангельск Астрахань
Белгород Брянск Волгоград Вологда Воронеж Иркутск Калининград Калуга Кемерово Киров Кострома Курган Курск
Липецк Магадан Мурманск Новгород Новосибирск Омск Оренбург Орск Пенза Псков Ростов Рязань Самара Саратов
Сахалин Свердловск Екатеринбург Смоленск Тамбов Тверь Томск Тула Тюмень Ульяновск Челябинск Магнитогорск
Ярославль Ханты-Мансийск Югра Ямал Чукотка Уфа Казань Нижневартовск Сургут Новороссийск Сочи Тольятти
Барнаул Абакан Чита Улан-Удэ Якутск Владивосток Южно-Сахалинск Петропавловск Тобольск Ялта Симферополь
Донецк Луганск Херсон Запорожье Мариуполь Кызыл Элиста Грозный Махачкала Нальчик Владикавказ Майкоп
Ижевск Йошкар-Ола Саранск Чебоксары Сыктывкар Петрозаводск Череповец Урал Сибирь Поволжье Кавказ Забайкалье
Россия Украина Беларусь Белоруссия Казахстан Китай США Германия Франция Италия Япония Индия Турция Иран
Израиль Великобритания Польша Узбекистан Таджикистан Монголия Грузия Армения Азербайджан Европа Азия
Боровичи Серпухов Звенигород Устюг Тулун Бодайбо Африка Австралия Канада Бразилия Мексика Испания Чехия Австрия Швейцария Финляндия Норвегия Швеция
""".split()


def _gaz_stem(n: str) -> str:
    return n[:-1] if len(n) >= 4 and n[-1] in "аяьйыиеоую" else n


GAZ = {_gaz_stem(n): n for n in PLACE_NAMES}
# после основы допускаются только падежные окончания («Тулун» больше не принимается за «Тулу»)
GAZ_END = r"(?:ами|ями|ах|ях|ой|ом|ем|ём|ою|ею|ей|ов|ам|ям|ья|ье|ью|й|а|у|ы|е|и|ю|я|ь|о)?"
GAZ_RE = re.compile(r"(?<![А-Яа-яЁё])(" + "|".join(re.escape(k) for k in sorted(GAZ, key=len, reverse=True)) +
                    r")" + GAZ_END + r"(?![А-Яа-яЁё])")
ADM_RE = re.compile(r"(?<![А-Яа-яЁё])([А-ЯЁ][а-яё-]*(?:ск|цк)\w{1,3})\s+"
                    r"(област\w{1,3}|кра(?:й|я|ю|е|ем)(?![а-яё])|округ(?:а|у|е|ом)?(?![а-яё])|"
                    r"район(?:а|у|е|ом|ы|ов)?(?![а-яё]))")
REP_RE = re.compile(r"(?<![А-Яа-яЁё])Республик\w{0,2}\s+([А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?)")
WATER_RE = re.compile(r"(?<![А-Яа-яЁё])(реки|река|реке|реку|рекой|озера|озеро|озере|водохранилища|водохранилище|"
                      r"водохранилище|море|моря|морю|р\.)\s*[«\"]?([А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?)")
WATER_TYPE = (("р", "река"), ("озер", "озеро"), ("водохр", "водохранилище"), ("мор", "море"))
RUSSIA_NEWS_RE = re.compile(r"Российск\w+\s+газет\w+")
ADM_NOUN = (("област", "область", True), ("кра", "край", False),
            ("округ", "округ", False), ("район", "район", False))

ORG_STOP = {"ЧС", "РФ", "ДТП", "НДС", "ВВП", "США", "СССР", "ИИ", "ЕГЭ", "ЖКХ", "СМИ", "ИНН",
            "ОГРН", "ФИО", "ТВ", "МКАД", "АЭС", "ГЭС", "ТЭЦ", "КПП", "ЗАО", "ООО", "ОАО", "ПАО", "ИП"}
ABBR_RE = re.compile(r"(?<![А-ЯЁA-Za-z])([А-ЯЁ]{2,8})(?![А-ЯЁа-яёA-Za-z])")
GOV_RE = re.compile(r"(?<![А-Яа-яЁё])(Министерств\w+|Правительств\w+|Администраци\w+|Служб\w+|"
                    r"Агентств\w+|Комитет\w*|Департамент\w*|Управлени\w+|Центр\w*|Университет\w*|"
                    r"Институт\w*)((?:\s+[А-ЯЁ][а-яё]+){1,3})")
LEGAL_RE = re.compile(r"\b(?:ООО|АО|ПАО|ОАО|ЗАО)\s+[«\"]?([А-ЯЁA-Z][\w-]+)")
QUOTE_RE = re.compile(r"«([А-ЯЁA-Z0-9][^«»]{2,45})»")

PERSON_INIT = re.compile(r"(?<![А-Яа-яЁё])([А-ЯЁ]\.\s?[А-ЯЁ]\.\s?[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?|"
                         r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?\s[А-ЯЁ]\.\s?[А-ЯЁ]\.)")
PERSON_PATR = re.compile(r"(?<![А-Яа-яЁё])((?:[А-ЯЁ][а-яё]+\s+)?[А-ЯЁ][а-яё]+\s+"
                         r"[А-ЯЁ][а-яё]+(?:ович|евич|ьич|овна|евна|ична|ьевна)\w*)")
PERSON_ROLE = re.compile(r"(?<![А-Яа-яЁё])(?:[Мм]инистр\w*|[Гг]убернатор\w*|[Пп]резидент\w*|[Мм]эр\w*|"
                         r"[Дд]иректор\w*|[Пп]редседател\w+|[Рр]уководител\w+|[Зз]амминистра|"
                         r"[Пп]редставител\w+|[Сс]иноптик\w*|[Сс]пикер\w*|[Пп]ресс-секретар\w+|"
                         r"[Дд]епутат\w*|[Пп]рофессор\w*|[Аа]кадемик\w*|[Гг]лав[аыеу])\s+"
                         r"(?:(?:[а-яё]+|[А-ЯЁ]{2,8}|[А-ЯЁ][а-яё]+(?:ск|цк)\w+)\s+){0,3}"
                         r"([А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+)(?![а-яё])")
PERSON_BAD = {"Российская", "Российской", "Российской Федерации", "Государственной", "Нижний"}
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"(?:\+7|8)[\s(-]*\d{3,5}[\s)-]*\d{2,3}[\s-]*\d{2}[\s-]*\d{2}")


class Bag:
    """Счётчик сущностей: ключ -> число упоминаний и варианты написания."""

    def __init__(self):
        self.d: dict[str, dict] = {}

    def add(self, key: str, display: str, n: int = 1):
        e = self.d.setdefault(key, {"forms": Counter(), "count": 0})
        e["forms"][display] += n
        e["count"] += n

    def top(self, limit: int = 40) -> list[dict]:
        rows = [{"key": k, "name": e["forms"].most_common(1)[0][0], "count": e["count"]}
                for k, e in self.d.items()]
        rows.sort(key=lambda r: (-r["count"], r["name"]))
        return rows[:limit]


def adm_nominative(head: str, noun_stem: str) -> str:
    noun = next(((n, fem) for pref, n, fem in ADM_NOUN if noun_stem.startswith(pref)), (noun_stem, False))
    adj = re.sub(r"(ск|цк)\w{1,3}$", lambda m: m.group(1) + ("ая" if noun[1] else "ий"), head)
    return f"{adj} {noun[0]}"


def extract_places(sent: str) -> list[tuple[str, str, int]]:
    """[(ключ, отображаемое имя, позиция)] в порядке следования в предложении."""
    sent = RUSSIA_NEWS_RE.sub(lambda m: " " * len(m.group(0)), sent)    # «Российская газета» — не место
    found: list[tuple[int, str, str]] = []
    masked: list[tuple[int, int]] = [m.span() for m in WATER_RE.finditer(sent)]   # «река Урал» — не регион

    def gaz_key(word: str) -> Optional[str]:
        return next((g for g in GAZ if word.startswith(g) and len(word) - len(g) <= 4), None)

    for m in ADM_RE.finditer(sent):
        head, noun = m.group(1), m.group(2)
        disp = adm_nominative(head, noun)
        key = gaz_key(head) or "adm:" + name_key(head)
        found.append((m.start(), key, disp))
        masked.append(m.span())
    for m in REP_RE.finditer(sent):
        name = m.group(1)
        key = gaz_key(name) or "adm:" + name_key(name)
        found.append((m.start(), key, "Республика " + GAZ.get(key, name)))
        masked.append(m.span())
    for m in GAZ_RE.finditer(sent):
        if any(a <= m.start() < b for a, b in masked):
            continue
        found.append((m.start(), m.group(1), GAZ[m.group(1)]))
    found.sort()
    return [(k, d, pos) for pos, k, d in found]


def caps_ratio(s: str) -> float:
    letters = [c for c in s if c.isalpha()]
    return sum(c.isupper() for c in letters) / len(letters) if letters else 0.0


def extract_entities(sentences: list[str]) -> dict[str, list[dict]]:
    places, water, orgs, persons, quoted = Bag(), Bag(), Bag(), Bag(), Bag()
    for sent in sentences:
        for key, disp, _ in extract_places(sent):
            places.add(key, disp)
        for m in WATER_RE.finditer(sent):
            typ = next(t for p, t in WATER_TYPE if m.group(1).lower().startswith(p))
            water.add(typ + ":" + name_key(m.group(2)), f"{typ} {m.group(2)}")
        if caps_ratio(sent) < 0.45:
            for m in ABBR_RE.finditer(sent):
                if m.group(1) not in ORG_STOP:
                    orgs.add(m.group(1), m.group(1))
        for m in GOV_RE.finditer(sent):
            phrase = norm_ws(m.group(0))
            orgs.add("gov:" + name_key(phrase), phrase)
        for m in LEGAL_RE.finditer(sent):
            orgs.add("legal:" + name_key(m.group(1)), m.group(0).strip())
        for m in QUOTE_RE.finditer(sent):
            q = m.group(1).strip()
            if len(q.split()) <= 6 and not re.search(r"[.!?]$", q):
                quoted.add(name_key(q), q)
        for rx in (PERSON_INIT, PERSON_PATR, PERSON_ROLE):
            for m in rx.finditer(sent):
                name = norm_ws(m.group(1))
                words = name.split()
                if name in PERSON_BAD or any(w in PERSON_BAD for w in words) or extract_places(name):
                    continue
                persons.add(name_key(name), name)
    return {"places": places.top(), "water": water.top(), "orgs": orgs.top(),
            "persons": persons.top(), "quoted": quoted.top(25)}


# ============================================================================
# Тематика, ключевые слова, краткое содержание
# ============================================================================
TOPIC_PATTERNS = {
    "Паводки и наводнения": r"павод(?:о?к)|половод|наводнен|подтоплен|затоплен|разлив|уров(?:ень|н\w*) воды|гидропост|дамб|"
                            r"водохранилищ|ледоход|прорыв плотин",
    "Пожары": r"пожар|возгоран|огнем|горел|горят|тушени|выгорел|лесн\w* пожар|пожарн|очаг\w* горени",
    "Землетрясения и геология": r"землетряс|сейсм|магнитуд|афтершок|извержен|вулкан|подземн\w* толчк",
    "Погода и климат": r"погод|осадк|ливн|снегопад|метел|гроз[аыу]|ураган|шторм|ветер|температур|заморозк|"
                       r"похолодан|циклон|тайфун|климат|синоптик",
    "ЧС и спасательные работы": r"мчс|чрезвычайн|эвакуир|эвакуац|спасател|пострадавш|погибш|погиб|режим\w* чс|"
                                r"временного размещения|жертв",
    "Транспорт и ДТП": r"дтп|авари[яиюе]|автомобил|водител|дорог\w*|железнодорожн|самол[её]т|авиа|аэропорт|"
                       r"поезд|рейс",
    "Экономика и финансы": r"рубл|инфляц|ввп|бюджет|налог|банк|кредит|биржа|акци[ийя]|экономик|рынок|"
                           r"тариф|инвестиц|курс\b|прибыл|выручк",
    "Политика и власть": r"президент|правительств|губернатор|депутат|госдум|выбор[ыов]|закон|санкци|министр|"
                         r"парти[яий]|мэр\b|указ\b",
    "Здравоохранение": r"больниц|врач|пациент|заболеван|вакцин|лечени|медицин|эпидеми|вирус|поликлиник",
    "Наука и технологии": r"учен[ыо]|исследовани|технологи|искусственн\w* интеллект|нейросет|программн|"
                          r"разработк|робот|космос|спутник",
    "Спорт": r"матч|турнир|чемпионат|сборн|тренер|олимпи|спортсмен|\bлиг[аиу]\b|футбол|хоккей",
    "Криминал и право": r"\bсуд\b|приговор|задержан|полици|уголовн|следстви|подозреваем|мошенник|арестован",
}
TOPIC_RE = {k: re.compile(v) for k, v in TOPIC_PATTERNS.items()}


def classify_topics(text: str) -> list[dict]:
    t = yo(text.lower())
    hits = {k: len(rx.findall(t)) for k, rx in TOPIC_RE.items()}
    total = sum(hits.values())
    rows = [{"name": k, "hits": h, "share": h / total} for k, h in hits.items() if h > 0]
    rows.sort(key=lambda r: -r["hits"])
    return rows


def extract_keywords(sentences: list[str], n_words: int = 25) -> tuple[list[dict], list[dict]]:
    uni: Counter = Counter()
    forms: dict[str, Counter] = defaultdict(Counter)
    bi: Counter = Counter()
    bforms: dict[tuple, Counter] = defaultdict(Counter)
    for sent in sentences:
        prev = None
        for w in WORD_RE.findall(sent):
            lw = yo(w.lower())
            if len(lw) < 4 or lw in STOP_WORDS or w.isupper():
                prev = None
                continue
            st = stem(lw)
            uni[st] += 1
            forms[st][lw] += 1
            if prev:
                bi[(prev[0], st)] += 1
                bforms[(prev[0], st)][prev[1] + " " + lw] += 1
            prev = (st, lw)
    kws = [{"word": forms[s].most_common(1)[0][0], "count": c} for s, c in uni.most_common(n_words)]
    phrases = [{"word": bforms[k].most_common(1)[0][0], "count": c}
               for k, c in bi.most_common(12) if c >= 2]
    return kws, phrases


def key_sentences(sentences: list[str], keywords: list[dict], n: int = 4) -> list[str]:
    if len(sentences) <= n:
        return sentences
    weights = {stem(k["word"]): k["count"] for k in keywords}
    scored = []
    for i, s in enumerate(sentences):
        words = [stem(w) for w in WORD_RE.findall(s)]
        if not 6 <= len(words) <= 60:
            continue
        score = sum(weights.get(w, 0) for w in words) / math.sqrt(len(words))
        score += 2.5 * min(len(NUM_RE.findall(s)), 3)
        score += 3.0 / (1 + i)                              # начало текста важнее
        scored.append((score, i))
    top = sorted(sorted(scored, reverse=True)[:n], key=lambda x: x[1])
    return [sentences[i] for _, i in top]


# ============================================================================
# Таблицы, ссылки
# ============================================================================
def parse_tables(soup: BeautifulSoup) -> list[dict]:
    out = []
    for t in soup.find_all("table"):
        if t.find_parent("table"):
            continue
        rows = []
        for tr in t.find_all("tr"):
            cells = [norm_ws(c.get_text(" ", strip=True)) for c in tr.find_all(["th", "td"])]
            if any(cells):
                rows.append(cells)
        if len(rows) < 2 or max(len(r) for r in rows) < 2:
            continue
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows][:500]
        cap = t.find("caption")
        prev = t.find_previous(["h1", "h2", "h3", "h4"])
        title = norm_ws(cap.get_text(" ", strip=True)) if cap else (
            norm_ws(prev.get_text(" ", strip=True))[:90] if prev else "")
        numeric = sum(1 for r in rows[1:] for c in r if re.fullmatch(r"[-+]?\d[\d\s.,]*%?", c))
        out.append({"title": title, "n_rows": len(rows) - 1, "n_cols": width,
                    "numeric_cells": numeric, "rows": rows})
    return out


def link_stats(soup: BeautifulSoup, base_url: str) -> dict:
    host = urlparse(base_url).netloc.lower().removeprefix("www.")
    internal = external = 0
    ext_domains: Counter = Counter()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        p = urlparse(urljoin(base_url, href))
        if p.scheme not in ("http", "https", "file"):
            continue
        h = p.netloc.lower().removeprefix("www.")
        if not h or h == host:
            internal += 1
        else:
            external += 1
            ext_domains[h] += 1
    return {"internal": internal, "external": external,
            "ext_domains": [{"name": k, "count": v} for k, v in ext_domains.most_common(8)],
            "images": len(soup.find_all("img"))}


# ============================================================================
# Анализ одной страницы
# ============================================================================
def blank_site(idx: int, url: str) -> dict:
    return {
        "id": idx, "input_url": url, "url": clean_url(url), "final_url": "",
        "domain": urlparse(clean_url(url)).netloc.removeprefix("www.") or Path(url).name,
        "ok": False, "error": "", "status": None, "elapsed": 0.0, "bytes": 0,
        "meta": {}, "lang": "", "main_topic": "—", "topics": [],
        "stats": {k: 0 for k in ("words", "sentences", "paragraphs", "reading_min", "quantities",
                                 "tables", "table_rows", "links_internal", "links_external",
                                 "images", "headings", "entities")},
        "keywords": [], "phrases": [], "quantities": [], "places": [], "water": [], "orgs": [],
        "persons": [], "quoted": [], "dates": [], "emails": [], "phones": [], "tables": [],
        "headings": [], "key_sentences": [], "ext_domains": [], "sentences": [],
    }


def analyze_html(idx: int, url: str, fetched: Fetched) -> dict:
    site = blank_site(idx, url)
    site.update(final_url=fetched.final_url, status=fetched.status,
                elapsed=round(fetched.elapsed, 2), bytes=fetched.size)

    soup_full = BeautifulSoup(fetched.html, PARSER)
    meta = extract_metadata(soup_full, fetched.final_url)
    tables = parse_tables(soup_full)
    links = link_stats(soup_full, fetched.final_url)

    paragraphs, headings = extract_content(BeautifulSoup(fetched.html, PARSER))
    title = meta["title"]
    if title and not any(title[:40] in p for p in paragraphs[:3]):
        paragraphs.insert(0, title if re.search(r"[.!?]$", title) else title + ".")

    sentences: list[str] = []
    for par in paragraphs:
        sentences.extend(split_sentences(par))
    full_text = " ".join(paragraphs)
    words = WORD_RE.findall(full_text)

    # --- числа: уникальные факты, привязка к месту -----------------------------
    quantities, seen = [], set()
    last_place = ""
    for sent in sentences:
        places_here = extract_places(sent)
        for q in extract_quantities(sent):
            key = (stem(q["label"].split()[-1]) if q["label"] else q["unit"], round(q["value"], 3))
            if key in seen:
                continue
            seen.add(key)
            # место: ближайшее слева от числа в этом предложении, иначе — из предыдущего
            pos = sent.find(q["raw"])
            left = [d for _, d, p in places_here if p < pos]
            q["place"] = left[-1] if left else (places_here[0][1] if places_here else last_place)
            quantities.append(q)
        if places_here:
            last_place = places_here[-1][1]

    ent = extract_entities(sentences)
    dates = []
    for _, raw, iso in find_dates(full_text):
        if raw not in [d["text"] for d in dates]:
            dates.append({"text": raw, "iso": iso or ""})
    keywords, phrases = extract_keywords(sentences)
    topics = classify_topics(full_text)
    lang = meta["lang"][:2].lower() if meta["lang"] else (
        "ru" if len(re.findall(r"[А-Яа-яЁё]", full_text)) > len(re.findall(r"[A-Za-z]", full_text)) else "en")

    site.update({
        "ok": True, "meta": meta, "lang": lang,
        "main_topic": topics[0]["name"] if topics and topics[0]["hits"] >= 2 else "Не определена",
        "topics": topics[:6], "keywords": keywords, "phrases": phrases,
        "quantities": quantities, "dates": dates[:30],
        "emails": sorted(set(EMAIL_RE.findall(full_text)))[:10],
        "phones": sorted(set(norm_ws(p) for p in PHONE_RE.findall(full_text)))[:10],
        "tables": tables, "headings": [t for _, t in headings if t != title][:12],
        "key_sentences": key_sentences(sentences, keywords),
        "ext_domains": links["ext_domains"], "sentences": sentences[:800], **ent,
    })
    site["stats"].update({
        "words": len(words), "sentences": len(sentences), "paragraphs": len(paragraphs),
        "reading_min": max(1, round(len(words) / 200)), "quantities": len(quantities),
        "tables": len(tables), "table_rows": sum(t["n_rows"] for t in tables),
        "links_internal": links["internal"], "links_external": links["external"],
        "images": links["images"], "headings": len(headings),
        "entities": sum(len(site[k]) for k in ("places", "water", "orgs", "persons", "quoted")),
    })
    return site


# ============================================================================
# Агрегация по всем сайтам
# ============================================================================
def aggregate(sites: list[dict]) -> dict:
    ok = [s for s in sites if s["ok"]]
    agg: dict = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "n_sites": len(sites), "n_ok": len(ok), "n_failed": len(sites) - len(ok),
    }
    for k in ("words", "sentences", "quantities", "tables", "table_rows", "images",
              "links_internal", "links_external", "entities"):
        agg["total_" + k] = sum(s["stats"][k] for s in ok)
    agg["total_bytes"] = sum(s["bytes"] for s in ok)
    times = [s["elapsed"] for s in ok if s["status"]]
    agg["avg_load"] = round(sum(times) / len(times), 2) if times else 0.0
    agg["topic_main"] = Counter(s["main_topic"] for s in ok)
    topic_hits: Counter = Counter()
    for s in ok:
        for t in s["topics"]:
            topic_hits[t["name"]] += t["hits"]
    agg["topic_hits"] = topic_hits
    agg["languages"] = Counter(s["lang"] or "?" for s in ok)
    agg["kinds"] = Counter(q["kind"] for s in ok for q in s["quantities"])

    kw: Counter = Counter()
    for s in ok:
        for k in s["keywords"]:
            kw[k["word"]] += k["count"]
    agg["keywords"] = kw.most_common(30)

    for field in ("places", "water", "orgs", "persons", "quoted"):
        merged: dict[str, dict] = {}
        for s in ok:
            for e in s[field]:
                m = merged.setdefault(e["key"], {"name": e["name"], "count": 0, "sites": set(), "best": 0})
                m["count"] += e["count"]
                m["sites"].add(s["id"])
                if e["count"] > m["best"]:
                    m["name"], m["best"] = e["name"], e["count"]
        rows = [{"name": m["name"], "count": m["count"], "sites": len(m["sites"])} for m in merged.values()]
        rows.sort(key=lambda r: (-r["count"], r["name"]))
        agg[field] = rows[:30]
    pubs = sorted(s["meta"]["published"] for s in ok if s["meta"].get("published"))
    agg["pub_first"], agg["pub_last"] = (pubs[0], pubs[-1]) if pubs else ("", "")
    return agg


# ============================================================================
# Экспорт
# ============================================================================
def export_all(out: Path, sites: list[dict], agg: dict) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    def csv_writer(name: str, header: list[str], rows: list[list]):
        p = out / name
        with p.open("w", newline="", encoding="utf-8-sig") as f:      # BOM: Excel открывает кириллицу
            w = csv.writer(f, delimiter=";")
            w.writerow(header)
            w.writerows(rows)
        written.append(p)

    csv_writer("sources.csv", ["id", "url", "domain", "status", "title", "date", "found_by", "error"],
               [[s["id"], s["url"], s["domain"], s["status"] or "", s["meta"].get("title", ""),
                 s.get("page_date") or s["meta"].get("published", ""), s.get("found_by", ""), s["error"]] for s in sites])

    tdir = out / "tables"
    for s in sites:
        for i, t in enumerate(s["tables"], 1):
            tdir.mkdir(exist_ok=True)
            p = tdir / f"site{s['id']}_table{i}.csv"
            with p.open("w", newline="", encoding="utf-8-sig") as f:
                csv.writer(f, delimiter=";").writerows(t["rows"])
            written.append(p)

    return written


def print_summary(sites: list[dict], agg: dict, hydro: dict | None = None) -> None:
    line = "=" * 64
    print(f"\n{line}\nИТОГИ СКАНИРОВАНИЯ\n{line}")
    print(f"Сайтов просканировано: {agg['n_sites']}  (успешно: {agg['n_ok']}, с ошибками: {agg['n_failed']})")
    per = (hydro or {}).get("per_site", {})
    for s in sites:
        print(f"\n[{s['id']}] {s['url']}")
        if not s["ok"]:
            print(f"    ОШИБКА: {s['error']}")
            continue
        print(f"    {s['meta'].get('title', '')[:90]}")
        c = per.get(s["id"])
        if c:
            print(f"    наблюдений по рекам: {c['obs']} | значений расхода: {c['q']} | осадки: {c['precip']} | "
                  f"населённых пунктов: {c['places']}")
    if hydro:
        k = hydro["kpi"]
        print(f"\nГИДРОДАННЫЕ: рек {k['n_rivers']}, наблюдений {k['n_obs']}, расход воды — {k['n_discharge']} знач. "
              f"(малые реки: {k['n_small_q']} из {k['n_small']}), ГЭС: {k['n_hpp']}, "
              f"населённых пунктов: {k['n_places']}, районов: {k['n_districts']}")


# ============================================================================
# CLI
# ============================================================================
def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Универсальный сбор и анализ данных с веб-страниц + PDF-отчёт.")
    ap.add_argument("urls", nargs="*", help="URL страниц (или пути к локальным HTML-файлам)")
    ap.add_argument("--urls-file", help="файл со списком URL (по одному в строке, # — комментарий)")
    g = ap.add_argument_group("автоматический поиск публикаций (news_search.py)")
    g.add_argument("--search", action="append", metavar="СЛОВО",
                   help="ключевое слово или фраза (можно повторять или через запятую); включает автопоиск")
    g.add_argument("--auto", action="store_true",
                   help="автопоиск по словам по умолчанию (паводок, половодье, подтопление, уровень/расход воды)")
    g.add_argument("--region", default="", help="регион, например «Волгоградская область»")
    g.add_argument("--days", type=int, help="за последние N дней")
    g.add_argument("--since", help="начало периода: ГГГГ-ММ-ДД или ДД.ММ.ГГГГ")
    g.add_argument("--until", help="конец периода")
    g.add_argument("--engines", default="yandex,google,bing",
                   help="поисковики через запятую: yandex, cse, newsapi (нужны ключи), google, bing (RSS без ключа). "
                        "Без ключей Яндекс пропускается. По умолчанию: yandex,google,bing")
    g.add_argument("--yandex-key", default="", help="API-ключ Yandex Cloud (или переменная YANDEX_API_KEY)")
    g.add_argument("--yandex-folder", default="", help="идентификатор каталога Yandex Cloud (или YANDEX_FOLDER_ID)")
    g.add_argument("--yandex-lr", default="", help="код региона Яндекса (по умолчанию определяется по названию региона)")
    g.add_argument("--default-feeds", action="store_true",
                   help="добавить ленты федеральных СМИ из feeds.default.txt (ключи не нужны)")
    g.add_argument("--feed", action="append", metavar="URL", help="RSS/Atom-лента (адрес или файл); можно повторять")
    g.add_argument("--feeds-file", help="файл со списком лент (по одной в строке, # — комментарий)")
    g.add_argument("--max-results", type=int, default=30, help="сколько найденных страниц анализировать (по умолчанию 30)")
    g.add_argument("--per-domain", type=int, default=5, help="не более N страниц с одного сайта (по умолчанию 5)")
    g.add_argument("--search-only", action="store_true", help="только найти публикации (found.csv), без анализа")
    g.add_argument("--keep-unresolved", action="store_true", help="оставлять ссылки, настоящий адрес которых не удалось получить")
    g.add_argument("--strict-dates", action="store_true", help="при заданном периоде отбрасывать публикации без даты")
    ap.add_argument("--out", default="output", help="папка результатов (по умолчанию: output)")
    ap.add_argument("--no-pdf", action="store_true", help="не формировать PDF-отчёт")
    ap.add_argument("--delay", type=float, default=1.0, help="пауза между запросами, с")
    ap.add_argument("--timeout", type=float, default=20, help="таймаут запроса, с")
    ap.add_argument("--retries", type=int, default=3, help="число попыток загрузки")
    ap.add_argument("--ignore-robots", action="store_true", help="не проверять robots.txt")
    ap.add_argument("--no-pause", action="store_true", help="не ждать Enter в конце")
    ap.add_argument("-v", "--verbose", action="store_true", help="подробный лог")
    return ap.parse_args(argv)


def ask_search() -> Optional[argparse.Namespace]:
    """Диалог автопоиска (когда URL не заданы). Пустой ответ — значения по умолчанию."""
    try:
        if input("URL не указаны. Найти публикации автоматически? [Д/н]: ").strip().lower() in ("н", "n", "no", "нет"):
            return None
        kw = input("Ключевые слова через запятую [паводок, половодье, подтопление]: ").strip()
        reg = input("Регион (например, Волгоградская область) [любой]: ").strip()
        days = input("За сколько последних дней [7]: ").strip()
    except EOFError:
        return None
    ns = argparse.Namespace()
    ns.search = [kw] if kw else None
    ns.region, ns.days = reg, int(days) if days.isdigit() else 7
    return ns


def ask_urls() -> list[str]:
    print("Введите адреса сайтов (URL), по одному в строке. Пустая строка — начать анализ.")
    urls = []
    while True:
        try:
            line = input("URL> ").strip().strip("<>")
        except EOFError:
            break
        if not line:
            break
        urls.append(line)
    return urls


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    urls = list(args.urls)
    if args.urls_file:
        lines = Path(args.urls_file).read_text(encoding="utf-8-sig").splitlines()
        urls += [u.strip() for u in lines if u.strip() and not u.strip().startswith("#")]
    search_asked = bool(args.search or args.auto or args.region or args.days or args.since or args.until
                        or args.feed or args.feeds_file or args.search_only or args.default_feeds)
    interactive = not args.urls and not args.urls_file and not search_asked
    if interactive:
        ns = ask_search()
        if ns:
            for k in ("search", "region", "days"):
                setattr(args, k, getattr(ns, k))
            search_asked = True
        else:
            urls = ask_urls()
    hits_by_url: dict[str, "Hit"] = {}
    search_note = ""
    if search_asked:
        try:
            from news_search import SearchConfig, describe, discover, resolve_period, save_hits
        except ImportError:
            log.error("Модуль news_search.py не найден — автопоиск недоступен")
            return 2
        try:
            kws = [x.strip() for item in (args.search or []) for x in item.split(",") if x.strip()]
            since, until = resolve_period(args.days, args.since, args.until)
            if not (since or until) and not args.feed and not args.feeds_file:
                since = datetime.now().date() - timedelta(days=7)          # по умолчанию — последняя неделя
            feeds = list(args.feed or [])
            if args.feeds_file:
                feeds += [u.strip() for u in Path(args.feeds_file).read_text(encoding="utf-8-sig").splitlines()
                          if u.strip() and not u.strip().startswith("#")]
            engines = [e.strip().lower() for e in args.engines.split(",") if e.strip()]
            cfg = SearchConfig(keywords=kws or list(SearchConfig().keywords), region=args.region.strip(), since=since,
                               until=until, engines=engines, feeds=feeds, max_results=args.max_results,
                               per_domain=args.per_domain, delay=min(args.delay, 2.0), timeout=args.timeout,
                               keep_unresolved=args.keep_unresolved, strict_dates=args.strict_dates,
                               yandex_key=args.yandex_key, yandex_folder=args.yandex_folder, yandex_lr=args.yandex_lr,
                               default_feeds=args.default_feeds)
        except ValueError as exc:
            log.error("%s", exc)
            return 2
        log.info("Автопоиск: %s", describe(cfg))
        hits, stats = discover(cfg)
        for eng, st in stats.items():
            log.info("    %s: %s", eng, ", ".join(f"{k} {v}" for k, v in st.items()))
        out_dir = Path(args.out)
        save_hits(out_dir / "found.csv", hits)
        log.info("Найдено публикаций: %d (список — %s)", len(hits), out_dir / "found.csv")
        for h in hits[:15]:
            log.info("    %s  %s  %s", h.published or "дата ?", h.domain, h.title[:70])
        if not hits and not urls:
            log.error("Ничего не найдено. Проверьте доступ в интернет, ключевые слова, регион и период "
                      "(или добавьте свои ленты через --feed).")
            return 1
        hits_by_url = {h.url: h for h in hits}
        search_note = f"{describe(cfg)}. Найдено публикаций: {len(hits)}."
        urls += [h.url for h in hits]
        if args.search_only:
            return 0
    urls = list(dict.fromkeys(urls))
    code = 0
    if not urls:
        log.error("Не указан ни один URL. См. --help")
        code = 2
    else:
        fetcher = Fetcher(args.timeout, args.retries, args.delay, not args.ignore_robots)
        sites = []
        for i, url in enumerate(urls, 1):
            log.info("[%d/%d] %s", i, len(urls), url)
            site = blank_site(i, url)
            try:
                fetched = fetcher.get(site["url"])
                site = analyze_html(i, url, fetched)
                hit = hits_by_url.get(url)
                if hit and args.region:
                    from news_search import page_mentions_region
                    if not page_mentions_region(site, args.region):
                        log.info("    пропущено: регион «%s» в тексте страницы не упоминается", args.region)
                        continue
                if hit:
                    site["found_by"] = hit.engine
                    if not site["meta"].get("published") and hit.published:
                        site["meta"]["published"] = hit.published
                log.info("    слов: %d, фактов: %d, сущностей: %d", site["stats"]["words"],
                         site["stats"]["quantities"], site["stats"]["entities"])
            except Exception as exc:        # один плохой сайт не должен останавливать весь запуск
                log.error("    ошибка: %s", exc)
                site["error"] = str(exc) or exc.__class__.__name__
            sites.append(site)

        agg = aggregate(sites)
        agg["search"] = search_note
        out = Path(args.out)
        digest = None
        try:
            from flood_digest import build_digest
            digest = build_digest(sites)
        except ImportError:
            log.warning("flood_digest.py не найден — сводка по паводкам пропущена")
        except Exception as exc:
            log.exception("Сводка по паводкам не построена: %s", exc)
        hydro = None
        if digest:
            try:
                from hydro_data import build_hydro, export_hydro
                hydro = build_hydro(sites)
            except ImportError:
                log.warning("hydro_data.py не найден — гидрологические данные пропущены")
            except Exception as exc:
                log.exception("Гидроданные не извлечены: %s", exc)
        files = export_all(out, sites, agg)
        if digest:
            from flood_digest import export_digest
            files += export_digest(out, digest)
        if hydro:
            files += export_hydro(out, hydro)
        if not args.no_pdf:
            try:
                from pdf_report import build_pdf
                files.append(build_pdf(out, sites, agg, digest, hydro))
            except ImportError as exc:
                log.error("Для PDF нужны пакеты reportlab и matplotlib (%s): pip install reportlab matplotlib", exc)
            except Exception as exc:
                log.exception("PDF не создан: %s", exc)
        print_summary(sites, agg, hydro)
        if digest and digest["n_flood"]:
            print(f"\nПАВОДКИ: материалов {digest['n_flood']} из {digest['n_sources']}, регионов {digest['n_regions_hit']}, "
                  f"обстановка: {digest['alert']['label']}")
            for h in digest["headlines"][1:]:
                print("  •", h)
        print("\nФайлы:", *(f"  {f}" for f in files if f.suffix != ".csv" or f.parent == out), sep="\n")
        code = 0 if agg["n_ok"] else 1
    if interactive and not args.no_pause and sys.stdin.isatty():
        input("\nГотово. Нажмите Enter для выхода...")
    return code


if __name__ == "__main__":
    sys.exit(main())
