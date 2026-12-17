# -*- coding: utf-8 -*-
"""
news_search.py — автоматический поиск публикаций о паводке по ключевым словам, региону и периоду.

Источники адресов (можно комбинировать):
  • yandex    — Яндекс (Yandex Cloud Search API, нужны YANDEX_API_KEY и YANDEX_FOLDER_ID): запрос + регион (lr),
                сортировка по времени; период проверяется по дате документа
  • google    — Google News RSS (без ключа): запрос + регион + период (when:/after:/before:)
  • bing      — Bing News RSS (без ключа): настоящий адрес статьи берётся из параметра url
  • feeds     — ваши RSS/Atom-ленты (МЧС, Росгидромет, региональные СМИ, локальные файлы): запись берётся,
                если в заголовке/описании есть ключевые слова, упомянут регион и дата попадает в период
  • cse       — Google Programmable Search JSON API (нужны переменные GOOGLE_API_KEY и GOOGLE_CSE_ID)
  • newsapi   — NewsAPI.org (нужна переменная NEWSAPI_KEY)

Результат — список находок (адрес, заголовок, источник, дата, поисковик, запрос), который web_analyzer
передаёт дальше на разбор. Даты публикаций из лент используются как запасные, если на странице даты нет.
"""
from __future__ import annotations

import base64
import csv
import json
import html
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import parse_qs, quote_plus, urlparse

import requests

log = logging.getLogger("news_search")

DEFAULT_KEYWORDS = ["паводок", "половодье", "подтопление", "уровень воды", "расход воды"]
USER_AGENT = "Mozilla/5.0 (compatible; web_analyzer/2.0; +research)"
FLOOD_RE = re.compile(r"павод|половод|наводнен|подтоп|затоп|разлив|уров(?:ень|н\w+)\s+воды|расход\w*\s+воды|"
                      r"паводк|ледоход|ледов\w+\s+затор|попуск|сброс\s+воды|гидролог|вскрыти\w+\s+рек", re.I)
SKIP_HOSTS = ("news.google.com", "google.com", "bing.com", "msn.com", "yandex.ru/news", "dzen.ru")


# ----------------------------------------------------------------------------
# данные
# ----------------------------------------------------------------------------
@dataclass
class Hit:
    url: str
    title: str = ""
    published: str = ""          # YYYY-MM-DD или пусто
    source: str = ""             # издание
    engine: str = ""
    query: str = ""
    snippet: str = ""
    resolved: bool = True        # настоящий ли это адрес статьи

    @property
    def domain(self) -> str:
        return urlparse(self.url).netloc.lower().removeprefix("www.")


@dataclass
class SearchConfig:
    keywords: list[str] = field(default_factory=lambda: list(DEFAULT_KEYWORDS))
    region: str = ""
    since: Optional[date] = None
    until: Optional[date] = None
    engines: list[str] = field(default_factory=lambda: ["google", "bing"])
    feeds: list[str] = field(default_factory=list)
    max_results: int = 30
    per_domain: int = 5
    per_query: int = 40
    delay: float = 1.0
    timeout: float = 20
    yandex_key: str = ""
    yandex_folder: str = ""
    yandex_lr: str = ""              # код региона Яндекса; пусто — определяется по названию региона
    default_feeds: bool = False      # встроенный список лент федеральных СМИ (feeds.default.txt)
    lang: str = "ru"
    country: str = "RU"
    keep_unresolved: bool = False
    strict_dates: bool = False       # отбрасывать находки без даты, если задан период


# ----------------------------------------------------------------------------
# даты и регион
# ----------------------------------------------------------------------------
def parse_date_arg(s: str) -> date:
    s = s.strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"не удалось разобрать дату «{s}» (ожидается ГГГГ-ММ-ДД или ДД.ММ.ГГГГ)")


def resolve_period(days: Optional[int], since: Optional[str], until: Optional[str]) -> tuple[Optional[date], Optional[date]]:
    s = parse_date_arg(since) if since else None
    u = parse_date_arg(until) if until else None
    if days and not s:
        s = date.today() - timedelta(days=days)
    if s and u and s > u:
        raise ValueError("начало периода позже его конца")
    return s, u


def parse_pub_date(text: str) -> str:
    """RFC 822 (RSS) или ISO 8601 (Atom) → YYYY-MM-DD (по UTC)."""
    text = (text or "").strip()
    if not text:
        return ""
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo:
            dt = dt.astimezone(timezone.utc)
        return dt.date().isoformat()
    except (TypeError, ValueError):
        pass
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return m.group(0)
    m = re.match(r"(\d{2})\.(\d{2})\.(\d{4})", text)
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else ""


def in_period(pub: str, since: Optional[date], until: Optional[date], strict: bool) -> bool:
    if not (since or until):
        return True
    if not pub:
        return not strict
    d = date.fromisoformat(pub)
    return (not since or d >= since) and (not until or d <= until)


def region_stems(region: str) -> list[str]:
    """«Волгоградская область» → ['волгоградск', 'волгоград']: корни для поиска в тексте."""
    out = []
    for w in re.findall(r"[А-Яа-яЁё\-]+", region.lower().replace("ё", "е")):
        if w in ("область", "край", "республика", "автономный", "округ", "район", "города", "город", "г"):
            continue
        out.append(w[:-2] if len(w) > 7 else w[:-1] if len(w) > 5 else w)
        if len(w) > 9:
            out.append(w[:-4])
    return list(dict.fromkeys(x for x in out if len(x) >= 4))


def text_matches(text: str, keywords: list[str], region: str) -> bool:
    t = text.lower().replace("ё", "е")
    kw_ok = any(k.lower().replace("ё", "е")[: max(4, len(k) - 2)] in t for k in keywords) or bool(FLOOD_RE.search(t))
    if not kw_ok:
        return False
    stems = region_stems(region) if region else []
    return not stems or any(s in t for s in stems)


# ----------------------------------------------------------------------------
# разбор RSS / Atom
# ----------------------------------------------------------------------------
def _txt(el: Optional[ET.Element]) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", el.text or "")).strip() if el is not None and el.text else ""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(xml_text: str) -> list[dict]:
    """Универсальный разбор RSS 2.0 и Atom: [{title, link, published, summary, source, source_url}]."""
    xml_text = xml_text.lstrip("﻿").strip()
    try:
        root = ET.fromstring(xml_text.encode("utf-8"))
    except ET.ParseError:
        xml_text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", xml_text)
        root = ET.fromstring(xml_text.encode("utf-8"))
    items = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        rec = {"title": "", "link": "", "published": "", "summary": "", "source": "", "source_url": ""}
        for ch in el:
            name = _local(ch.tag)
            if name == "title":
                rec["title"] = _txt(ch)
            elif name == "link":
                rec["link"] = (ch.get("href") or _txt(ch) or rec["link"]).strip() if (ch.get("rel") in (None, "alternate") or ch.text) else rec["link"]
            elif name in ("pubDate", "published", "updated", "date") and not rec["published"]:
                rec["published"] = parse_pub_date(_txt(ch))
            elif name in ("description", "summary", "content", "encoded") and not rec["summary"]:
                rec["summary"] = _txt(ch)
            elif name == "source":
                rec["source"] = _txt(ch)
                rec["source_url"] = ch.get("url") or ""
            elif name == "guid" and not rec["link"] and (ch.text or "").startswith("http"):
                rec["link"] = ch.text.strip()
        if rec["link"]:
            items.append(rec)
    return items


def parse_yandex(raw_b64: str) -> list[tuple[str, str, str, str, str]]:
    """XML ответа Яндекса (в base64) → [(url, title, дата, домен, фрагмент)]."""
    if not raw_b64:
        return []
    xml = base64.b64decode(raw_b64).decode("utf-8", "replace") if not raw_b64.lstrip().startswith("<") else raw_b64
    root = ET.fromstring(xml.encode("utf-8"))
    err = root.find(".//error")
    if err is not None:
        raise RuntimeError(f"Яндекс: {''.join(err.itertext()).strip() or err.get('code', 'ошибка')}")
    out = []
    for doc in root.iter("doc"):
        url = (doc.findtext("url") or "").strip()
        if not url:
            continue
        title = re.sub(r"\s+", " ", "".join(doc.find("title").itertext())).strip() if doc.find("title") is not None else ""
        snip = " ".join("".join(p.itertext()).strip() for p in doc.iter("passage")) or "".join(
            doc.find("headline").itertext() if doc.find("headline") is not None else [])
        mt = (doc.findtext("modtime") or "")[:8]
        pub = f"{mt[:4]}-{mt[4:6]}-{mt[6:8]}" if len(mt) == 8 and mt.isdigit() else ""
        out.append((url, title, pub, (doc.findtext("domain") or "").strip(), re.sub(r"\s+", " ", snip).strip()))
    return out


# ----------------------------------------------------------------------------
# настоящие адреса из ссылок поисковиков
# ----------------------------------------------------------------------------
def real_url_bing(link: str) -> str:
    q = parse_qs(urlparse(link).query)
    return q["url"][0] if "url" in q else link


def decode_google_news(link: str) -> str:
    """Старый формат ссылок Google News содержит адрес статьи внутри base64; новый — нет (см. resolve_google)."""
    m = re.search(r"/articles/([A-Za-z0-9_\-]+)", link)
    if not m:
        return ""
    token = m.group(1)
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except Exception:
        return ""
    m2 = re.search(rb"https?://[\x21-\x7e]+", raw)
    return m2.group(0).decode("ascii", "ignore") if m2 else ""


def decode_google_new(link: str, session: requests.Session, timeout: float) -> str:
    """Новый формат ссылок Google News: адрес выдаёт служебный запрос batchexecute (экспериментально)."""
    m = re.search(r"/(?:rss/)?articles/([A-Za-z0-9_\-]+)", link)
    if not m:
        return ""
    gid = m.group(1)
    page = session.get(f"https://news.google.com/rss/articles/{gid}", timeout=timeout,
                       headers={"User-Agent": USER_AGENT, "Cookie": "CONSENT=YES+cb"})
    sg = re.search(r'data-n-a-sg="([^"]+)"', page.text)
    ts = re.search(r'data-n-a-ts="([^"]+)"', page.text)
    if not (sg and ts):
        return ""
    inner = ('["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
             '"X","X",1,[1,1,1],1,1,null,0,0,null,0],"%s",%s,"%s"]' % (gid, ts.group(1), sg.group(1)))
    payload = "f.req=" + quote_plus(json.dumps([[["Fbv4je", inner, None, "generic"]]]))
    r = session.post("https://news.google.com/_/DotsSplashUi/data/batchexecute", data=payload, timeout=timeout,
                     headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8", "User-Agent": USER_AGENT})
    body = r.text.split("\n\n", 1)[-1]
    data = json.loads(body)
    return json.loads(data[0][2])[1]


def resolve_google(link: str, session: requests.Session, timeout: float) -> str:
    url = decode_google_news(link)
    if url:
        return url
    try:
        url = decode_google_new(link, session, timeout)
        if url.startswith("http"):
            return url
    except Exception as exc:
        log.debug("новый формат ссылки Google не раскрыт: %s", exc)
    try:                                           # запасной путь: перейти по редиректам
        r = session.get(link, timeout=timeout, allow_redirects=True)
        host = urlparse(r.url).netloc
        if host and "google" not in host:
            return r.url
        m = re.search(r'data-n-au="([^"]+)"', r.text)          # встречается на промежуточной странице
        if m:
            return html.unescape(m.group(1))
    except requests.RequestException:
        pass
    return ""


# ----------------------------------------------------------------------------
# регионы Яндекса (параметр lr). Список неполный — для остальных используйте --yandex-lr
# (коды: https://yandex.ru/yaca/geo.c2n) или укажите регион прямо в запросе (он и так добавляется).
# ----------------------------------------------------------------------------
YANDEX_LR = {
    "москва": "213", "московск": "1", "санкт-петербург": "2", "ленинградск": "10174", "волгоград": "38",
    "ростов": "39", "краснодар": "35", "свердловск": "11162", "екатеринбург": "54", "новосибирск": "65",
    "татарстан": "11119", "казань": "43", "самарск": "51", "самара": "51", "воронеж": "193", "саратов": "194",
    "иркутск": "63", "оренбург": "48", "челябинск": "56", "омск": "66", "красноярск": "62", "приморск": "75",
    "тульск": "15", "калужск": "6", "тверск": "14", "рязанск": "11", "нижегородск": "11079", "кировск": "11070",
    "курганск": "11158", "тюменск": "11176", "хабаровск": "76", "якутия": "11443", "саха": "11443",
}


def yandex_lr_for(region: str, override: str = "") -> str:
    if override:
        return override
    r = region.lower().replace("ё", "е")
    for stem, code in YANDEX_LR.items():
        if stem in r:
            return code
    return ""


# ----------------------------------------------------------------------------
# запросы
# ----------------------------------------------------------------------------
def build_queries(cfg: SearchConfig) -> list[str]:
    """Один запрос на ключевое слово: «<слово> "<регион>"»."""
    reg = f' "{cfg.region}"' if cfg.region else ""
    return [f'"{k}"{reg}' if " " in k else f"{k}{reg}" for k in cfg.keywords]


def google_period_suffix(cfg: SearchConfig) -> str:
    if cfg.since and cfg.until:
        return f" after:{cfg.since.isoformat()} before:{(cfg.until + timedelta(days=1)).isoformat()}"
    if cfg.since:
        days = max(1, (date.today() - cfg.since).days + 1)
        return f" after:{cfg.since.isoformat()}" if days > 30 else f" when:{days}d"
    if cfg.until:
        return f" before:{(cfg.until + timedelta(days=1)).isoformat()}"
    return ""


class Searcher:
    def __init__(self, cfg: SearchConfig, session: Optional[requests.Session] = None):
        self.cfg = cfg
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", USER_AGENT)
        self.stats: dict[str, dict[str, int]] = {}
        self._last = 0.0

    # -- сеть --
    def _get(self, url: str, **kw) -> requests.Response:
        wait = self.cfg.delay - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        try:
            return self.session.get(url, timeout=self.cfg.timeout, **kw)
        finally:
            self._last = time.monotonic()

    def _post(self, url: str, **kw) -> requests.Response:
        wait = self.cfg.delay - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        try:
            return self.session.post(url, timeout=self.cfg.timeout, **kw)
        finally:
            self._last = time.monotonic()

    def _count(self, engine: str, key: str, n: int = 1):
        self.stats.setdefault(engine, {}).setdefault(key, 0)
        self.stats[engine][key] += n

    # -- движки --
    def google_news(self, query: str) -> list[Hit]:
        c = self.cfg
        url = (f"https://news.google.com/rss/search?q={quote_plus(query + google_period_suffix(c))}"
               f"&hl={c.lang}&gl={c.country}&ceid={c.country}:{c.lang}")
        r = self._get(url)
        r.raise_for_status()
        hits = []
        for it in parse_feed(r.text)[: c.per_query]:
            link, resolved = it["link"], True
            if "news.google.com" in link:
                real = resolve_google(link, self.session, c.timeout)
                link, resolved = (real, True) if real else (link, False)
            title = re.sub(r"\s+-\s+" + re.escape(it["source"]) + r"$", "", it["title"]) if it["source"] else it["title"]
            hits.append(Hit(link, title, it["published"], it["source"], "google", query, it["summary"], resolved))
        return hits

    def bing_news(self, query: str) -> list[Hit]:
        c = self.cfg
        url = f"https://www.bing.com/news/search?q={quote_plus(query)}&format=RSS&setlang={c.lang}&cc={c.country}"
        r = self._get(url)
        r.raise_for_status()
        return [Hit(real_url_bing(it["link"]), it["title"], it["published"], it["source"], "bing", query, it["summary"])
                for it in parse_feed(r.text)[: c.per_query]]

    def yandex(self, query: str) -> list[Hit]:
        """Yandex Cloud Search API (v2, ответ в XML). Нужны YANDEX_API_KEY и YANDEX_FOLDER_ID."""
        c = self.cfg
        key = c.yandex_key or os.environ.get("YANDEX_API_KEY", "")
        folder = c.yandex_folder or os.environ.get("YANDEX_FOLDER_ID", "")
        if not (key and folder):
            raise RuntimeError("для yandex нужны YANDEX_API_KEY и YANDEX_FOLDER_ID")
        lr = yandex_lr_for(c.region, c.yandex_lr)
        hits: list[Hit] = []
        for page in range(max(1, min((c.per_query + 9) // 10, 5))):
            body = {"query": {"searchType": "SEARCH_TYPE_RU", "queryText": query, "familyMode": "FAMILY_MODE_NONE",
                              "page": str(page), "fixTypoMode": "FIX_TYPO_MODE_OFF"},
                    "sortSpec": {"sortMode": "SORT_MODE_BY_TIME", "sortOrder": "SORT_ORDER_DESC"},
                    "groupSpec": {"groupMode": "GROUP_MODE_FLAT", "groupsOnPage": "10", "docsInGroup": "1"},
                    "maxPassages": "2", "l10n": "LOCALIZATION_RU", "folderId": folder, "responseFormat": "FORMAT_XML"}
            if lr:
                body["region"] = lr
            r = self._post("https://searchapi.api.cloud.yandex.net/v2/web/search", json=body,
                           headers={"Authorization": f"Api-Key {key}", "Content-Type": "application/json"})
            if r.status_code >= 400:
                raise RuntimeError(f"Яндекс вернул HTTP {r.status_code}: {r.text[:200]}")
            got = parse_yandex(r.json().get("rawData", ""))
            hits += [Hit(u, t, pub, dom, "yandex", query, snip) for u, t, pub, dom, snip in got]
            if len(got) < 10:
                break
        return hits

    def google_cse(self, query: str) -> list[Hit]:
        key, cx = os.environ.get("GOOGLE_API_KEY"), os.environ.get("GOOGLE_CSE_ID")
        if not (key and cx):
            raise RuntimeError("для cse нужны переменные окружения GOOGLE_API_KEY и GOOGLE_CSE_ID")
        c = self.cfg
        hits: list[Hit] = []
        for start in range(1, min(c.per_query, 30) + 1, 10):
            params = {"key": key, "cx": cx, "q": query, "num": 10, "start": start, "gl": c.country.lower(),
                      "lr": f"lang_{c.lang}", "hl": c.lang}
            if c.since:
                params["sort"] = f"date:r:{c.since:%Y%m%d}:{(c.until or date.today()):%Y%m%d}"
            r = self._get("https://www.googleapis.com/customsearch/v1", params=params)
            r.raise_for_status()
            for it in r.json().get("items", []):
                meta = (it.get("pagemap", {}).get("metatags") or [{}])[0]
                pub = parse_pub_date(meta.get("article:published_time") or meta.get("og:updated_time") or "")
                hits.append(Hit(it["link"], it.get("title", ""), pub, it.get("displayLink", ""), "cse", query, it.get("snippet", "")))
        return hits

    def newsapi(self, query: str) -> list[Hit]:
        key = os.environ.get("NEWSAPI_KEY")
        if not key:
            raise RuntimeError("для newsapi нужна переменная окружения NEWSAPI_KEY")
        c = self.cfg
        params = {"q": query, "language": c.lang, "sortBy": "publishedAt", "pageSize": min(c.per_query, 100), "apiKey": key}
        if c.since:
            params["from"] = c.since.isoformat()
        if c.until:
            params["to"] = c.until.isoformat()
        r = self._get("https://newsapi.org/v2/everything", params=params)
        r.raise_for_status()
        return [Hit(a["url"], a.get("title") or "", parse_pub_date(a.get("publishedAt") or ""),
                    (a.get("source") or {}).get("name", ""), "newsapi", query, a.get("description") or "")
                for a in r.json().get("articles", [])]

    def feeds(self) -> list[Hit]:
        """Ваши RSS/Atom-ленты: сервер или локальный файл. Берём записи по ключевым словам и региону."""
        c = self.cfg
        hits: list[Hit] = []
        for feed in c.feeds:
            try:
                if re.match(r"^https?://", feed, re.I):
                    r = self._get(feed)
                    r.raise_for_status()
                    r.encoding = r.encoding if r.encoding and r.encoding.lower() != "iso-8859-1" else "utf-8"
                    text = r.text
                else:
                    text = Path(feed).read_text(encoding="utf-8-sig")
                items = parse_feed(text)
            except Exception as exc:
                log.warning("лента %s: %s", feed, str(exc)[:160])
                self._count("feeds", "ошибки")
                continue
            self._count("feeds", "записей в лентах", len(items))
            for it in items:
                if text_matches(it["title"] + " " + it["summary"], c.keywords, c.region):
                    hits.append(Hit(it["link"], it["title"], it["published"], it["source"] or urlparse(feed).netloc,
                                    "feeds", feed, it["summary"]))
        return hits

    # -- общий запуск --
    def run(self) -> list[Hit]:
        c = self.cfg
        raw: list[Hit] = []
        funcs: dict[str, Callable[[str], list[Hit]]] = {"yandex": self.yandex, "google": self.google_news,
                                                         "bing": self.bing_news, "cse": self.google_cse,
                                                         "newsapi": self.newsapi}
        need = {"yandex": (c.yandex_key or os.environ.get("YANDEX_API_KEY")) and (c.yandex_folder or os.environ.get("YANDEX_FOLDER_ID")),
                "cse": os.environ.get("GOOGLE_API_KEY") and os.environ.get("GOOGLE_CSE_ID"),
                "newsapi": os.environ.get("NEWSAPI_KEY")}
        queries = build_queries(c)
        for eng in c.engines:
            if eng == "feeds":
                continue
            fn = funcs.get(eng)
            if eng in need and not need[eng]:
                log.warning("поисковик «%s» пропущен: не заданы ключи доступа (см. README, раздел «Яндекс»)", eng)
                self._count(eng, "нет ключей")
                continue
            if fn is None:
                log.warning("неизвестный поисковик «%s» (доступны: yandex, google, bing, cse, newsapi, feeds)", eng)
                continue
            for q in queries:
                try:
                    got = fn(q)
                    self._count(eng, "найдено", len(got))
                    log.info("поиск [%s] %s → %d", eng, q, len(got))
                    raw += got
                except Exception as exc:
                    self._count(eng, "ошибки")
                    log.warning("поиск [%s] «%s»: %s", eng, q, str(exc)[:160])
        feeds_list = list(c.feeds)
        if c.default_feeds:
            feeds_list += default_feeds()
        if feeds_list:
            saved, c.feeds = c.feeds, list(dict.fromkeys(feeds_list))
            raw += self.feeds()
            c.feeds = saved
        out = self.finalize(raw)
        if not out and not c.default_feeds and not c.feeds:        # ничего не нашлось — пробуем ленты федеральных СМИ
            log.info("поисковики ничего не дали — пробую встроенные ленты федеральных СМИ")
            saved, c.feeds = c.feeds, default_feeds()
            more = self.feeds()
            c.feeds = saved
            out = self.finalize(more)
        return out

    def finalize(self, raw: list[Hit]) -> list[Hit]:
        """Фильтры: период, регион, нерешённые ссылки, дубли, не более N на домен, общий лимит."""
        from web_analyzer import clean_url
        c = self.cfg
        seen_url, seen_title, per_dom = set(), set(), {}
        out: list[Hit] = []
        # свежие — вперёд
        for h in sorted(raw, key=lambda x: x.published or "", reverse=True):
            h.url = clean_url(h.url)
            if not h.resolved and not c.keep_unresolved:
                self._count(h.engine, "ссылка не раскрыта")
                continue
            if any(sk in h.url for sk in SKIP_HOSTS) and h.resolved:
                self._count(h.engine, "служебная ссылка")
                continue
            if not in_period(h.published, c.since, c.until, c.strict_dates):
                self._count(h.engine, "вне периода")
                continue
            if h.engine != "feeds" and not FLOOD_RE.search(h.title + " " + h.snippet):
                self._count(h.engine, "не про паводок")
                continue
            key_u = h.url.rstrip("/").lower()
            key_t = (h.domain, re.sub(r"\W+", " ", h.title.lower()).strip())
            if key_u in seen_url or (h.title and key_t in seen_title):
                self._count(h.engine, "дубли")
                continue
            if per_dom.get(h.domain, 0) >= c.per_domain:
                self._count(h.engine, "лимит на домен")
                continue
            seen_url.add(key_u)
            seen_title.add(key_t)
            per_dom[h.domain] = per_dom.get(h.domain, 0) + 1
            out.append(h)
            if len(out) >= c.max_results:
                break
        return out


# ----------------------------------------------------------------------------
# сохранение и сводка
# ----------------------------------------------------------------------------
def page_mentions_region(site: dict, region: str) -> bool:
    """Проверка после загрузки: упоминается ли регион в тексте найденной страницы."""
    stems = region_stems(region)
    if not stems:
        return True
    text = (site["meta"].get("title", "") + " " + " ".join(site.get("sentences", []))).lower().replace("ё", "е")
    return any(s in text for s in stems)


def save_hits(path: Path, hits: list[Hit]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["№", "адрес", "заголовок", "издание", "дата", "поисковик", "запрос / лента", "адрес раскрыт"])
        for i, h in enumerate(hits, 1):
            w.writerow([i, h.url, h.title, h.source or h.domain, h.published, h.engine, h.query, "да" if h.resolved else "нет"])
    return path


def default_feeds() -> list[str]:
    """Ленты из feeds.default.txt рядом с программой (адреса могут устареть — файл можно править)."""
    path = Path(__file__).resolve().parent / "feeds.default.txt"
    if not path.exists():
        return []
    return [u.strip() for u in path.read_text(encoding="utf-8-sig").splitlines() if u.strip() and not u.strip().startswith("#")]


def describe(cfg: SearchConfig) -> str:
    per = ""
    if cfg.since or cfg.until:
        per = f", период {cfg.since.isoformat() if cfg.since else '…'} — {cfg.until.isoformat() if cfg.until else 'сегодня'}"
    return (f"ключевые слова: {', '.join(cfg.keywords)}; регион: {cfg.region or 'любой'}{per}; "
            f"источники: {', '.join(cfg.engines + (['feeds'] if cfg.feeds and 'feeds' not in cfg.engines else []))}")


def discover(cfg: SearchConfig, session: Optional[requests.Session] = None) -> tuple[list[Hit], dict]:
    s = Searcher(cfg, session)
    hits = s.run()
    return hits, s.stats
