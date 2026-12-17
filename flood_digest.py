# -*- coding: utf-8 -*-
"""
flood_digest.py — паводковая аналитика поверх web_analyzer.

Из результатов анализа страниц строит СВОДКУ О ПАВОДКОВОЙ ОБСТАНОВКЕ:

* оценивает, насколько материал относится к паводкам, и отсеивает посторонние
  блоки («читайте также», боковые ленты новостей);
* различает типы источников: оперативная новость, гидрологический бюллетень
  (таблица постов), обзор/ретроспектива;
* извлекает показатели: подтоплено домов и участков, эвакуировано, люди в зоне
  подтопления, погибшие, госпитализированные, населённые пункты, мосты и дороги,
  силы и средства, выплаты, ущерб;
* разбирает гидрологию: уровень воды / критическая отметка / превышение и
  бюллетени Росгидромета со статусами ОЯ (опасное явление) и НЯ;
* группирует данные по регионам, собирает режимы ЧС, принятые меры, прогнозы,
  динамику (ухудшается / снижается) и оценивает общий уровень обстановки;
* из обзорных материалов собирает хронику прошлых паводков по годам.

Показатели из разных источников НЕ суммируются (источники повторяют одни и те же
данные): для каждого региона и показателя берётся наибольшее заявленное значение.
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Optional

from web_analyzer import (WATER_RE, WATER_TYPE, extract_places, extract_quantities,
                          first_iso_date, norm_ws, yo)

NATIONAL = "Россия (в целом)"
MACRO = {"Сибирь", "Урал", "Поволжье", "Кавказ", "Европа", "Азия", "Африка"}
ATTENTION_MARGIN_CM = 30.0

CITY_REGION = {
    "Оренбург": "Оренбургская область", "Орск": "Оренбургская область",
    "Курган": "Курганская область", "Тюмень": "Тюменская область", "Тобольск": "Тюменская область",
    "Челябинск": "Челябинская область", "Магнитогорск": "Челябинская область",
    "Екатеринбург": "Свердловская область", "Свердловск": "Свердловская область",
    "Чита": "Забайкальский край", "Забайкалье": "Забайкальский край", "Улан-Удэ": "Бурятия",
    "Якутск": "Якутия", "Иркутск": "Иркутская область", "Красноярск": "Красноярский край",
    "Абакан": "Хакасия", "Барнаул": "Алтайский край", "Новосибирск": "Новосибирская область",
    "Омск": "Омская область", "Томск": "Томская область", "Кемерово": "Кемеровская область",
    "Хабаровск": "Хабаровский край", "Благовещенск": "Амурская область", "Владивосток": "Приморский край",
    "Приморье": "Приморский край", "Южно-Сахалинск": "Сахалинская область", "Сахалин": "Сахалинская область",
    "Петропавловск": "Камчатский край", "Камчатка": "Камчатский край", "Краснодар": "Краснодарский край", "Кубань": "Краснодарский край",
    "Сочи": "Краснодарский край", "Новороссийск": "Краснодарский край", "Ставрополь": "Ставропольский край",
    "Астрахань": "Астраханская область", "Волгоград": "Волгоградская область", "Ростов": "Ростовская область",
    "Воронеж": "Воронежская область", "Самара": "Самарская область", "Тольятти": "Самарская область",
    "Саратов": "Саратовская область", "Пенза": "Пензенская область", "Ульяновск": "Ульяновская область",
    "Казань": "Татарстан", "Уфа": "Башкирия", "Башкортостан": "Башкирия", "Пермь": "Пермский край",
    "Киров": "Кировская область", "Вологда": "Вологодская область", "Череповец": "Вологодская область",
    "Архангельск": "Архангельская область", "Мурманск": "Мурманская область", "Тверь": "Тверская область",
    "Калуга": "Калужская область", "Боровичи": "Новгородская область", "Серпухов": "Московская область",
    "Звенигород": "Московская область", "Устюг": "Вологодская область", "Тулун": "Иркутская область",
    "Бодайбо": "Иркутская область", "Тула": "Тульская область", "Рязань": "Рязанская область",
    "Брянск": "Брянская область", "Курск": "Курская область", "Белгород": "Белгородская область",
    "Липецк": "Липецкая область", "Тамбов": "Тамбовская область", "Смоленск": "Смоленская область",
    "Кострома": "Костромская область", "Ярославль": "Ярославская область", "Псков": "Псковская область",
    "Новгород": "Новгородская область", "Калининград": "Калининградская область", "Ижевск": "Удмуртия",
    "Йошкар-Ола": "Марий Эл", "Чебоксары": "Чувашия", "Саранск": "Мордовия", "Сыктывкар": "Коми",
    "Петрозаводск": "Карелия", "Махачкала": "Дагестан", "Грозный": "Чечня", "Нальчик": "Кабардино-Балкария",
    "Владикавказ": "Северная Осетия", "Майкоп": "Адыгея", "Элиста": "Калмыкия",
    "Ханты-Мансийск": "Ханты-Мансийский АО", "Сургут": "Ханты-Мансийский АО",
    "Нижневартовск": "Ханты-Мансийский АО", "Югра": "Ханты-Мансийский АО", "Симферополь": "Крым",
    "Ялта": "Крым", "Севастополь": "Севастополь", "Кызыл": "Тыва", "Магадан": "Магаданская область",
}

# --- показатели -------------------------------------------------------------
# ключ: (полное название, краткое название, единица)
METRICS = {
    "houses": ("Подтоплено жилых домов", "Дома", "ед."),
    "plots": ("Подтоплено приусадебных участков", "Участки", "ед."),
    "in_zone": ("Людей в зоне подтопления", "В зоне", "чел."),
    "evacuated": ("Эвакуировано", "Эвакуировано", "чел."),
    "evacuated_children": ("Из них детей", "Детей", "чел."),
    "hospitalized": ("Госпитализировано", "Госпитал.", "чел."),
    "dead": ("Погибло", "Погибло", "чел."),
    "settlements": ("Населённых пунктов затронуто", "Нас. пункты", "ед."),
    "subjects": ("Субъектов РФ затронуто", "Субъекты", "ед."),
    "bridges": ("Мостов подтоплено", "Мосты", "ед."),
    "roads": ("Участков автодорог", "Дороги", "ед."),
    "rescuers": ("Задействовано спасателей", "Спасатели", "чел."),
    "machinery": ("Единиц техники", "Техника", "ед."),
    "payments": ("Выплаты и компенсации", "Выплаты", "руб."),
    "damage": ("Ущерб", "Ущерб", "руб."),
}
SEVERE_KEYS = ("houses", "plots", "in_zone", "evacuated", "dead", "hospitalized")

STATUS_LABEL = {"OY": "ОЯ — опасное явление", "NY": "НЯ — неблагоприятное явление",
                "FLOODPLAIN": "выход воды на пойму", "LOW_DANGER": "опасно низкий уровень",
                "LOW": "неблагоприятно низкий уровень", "OK": "ниже отметок", "OTHER": "—"}
STATUS_SHORT = {"OY": "ОЯ", "NY": "НЯ", "FLOODPLAIN": "пойма", "LOW_DANGER": "маловодье (ОЯ)",
                "LOW": "маловодье", "OK": "норма", "OTHER": "—"}
STATUS_SEV = {"OY": 3, "NY": 2, "FLOODPLAIN": 2, "LOW_DANGER": 0, "LOW": 0, "OK": 0, "OTHER": 0}

TYPE_LABEL = {"news": "Оперативная новость", "bulletin": "Гидрологический бюллетень",
              "retro": "Обзор / ретроспектива", "off": "Вне темы"}
ALERT_LABEL = {3: "ОПАСНАЯ", 2: "НАПРЯЖЁННАЯ", 1: "НАБЛЮДЕНИЕ", 0: "НЕТ ДАННЫХ"}


# ============================================================================
# Регулярные выражения (применяются к тексту в нижнем регистре, «ё» -> «е»)
# ============================================================================
def N(s: str) -> str:
    return yo(s.lower())


CORE_RE = re.compile(
    r"павод(?:о?к)|половод|наводнен|подтоп|затоп|разлив\w*\s+рек|вышл\w+\s+из\s+берегов|выход\w*\s+воды|"
    r"\bпойм[аыуе]\b|уров(?:ень|н\w+)\s+воды|уров(?:ень|н\w+)\s+(?:в\s+)?рек|расход\w*\s+воды|критическ\w+\s+отметк|опасн\w+\s+отметк|"
    r"отметк\w+\s+(?:опасного|неблагоприятного)|гидролог|гидропост|ледоход|ледов\w+\s+затор|зажор|"
    r"прорыв\w*\s+(?:дамб|плотин)|размыв\w*\s+дамб|сброс\w*\s+воды|подъем\w*\s+воды|вода\s+прибывает|"
    r"снеготаян|превышена\s+отметка")
AUX_RE = re.compile(
    r"эвакуир|эвакуац|отселен|пункт\w*\s+временного\s+размещения|\bпвр\b|пострадав|погиб|жертв|госпитализ|"
    r"жил\w*\s+дом|приусадебн|населенн\w+\s+пункт|низководн|\bмост|автодорог|ущерб|выплат|компенсац|"
    r"осадк|режим\w*\s+чс|чрезвычайн\w+\s+ситуац|спасател|мчс|в\s+зоне\s+(?:подтоплен|затоплен)|"
    r"ситуаци\w+\s+(?:ухудш|стабилиз|осложн|нормализ|улучш)")
# предложения, которые сами про паводок не говорят: военные/гуманитарные сюжеты и итоги «за прошлый год»
OFF_RE = re.compile(r"донецк|луганск|запорож|херсон|днр|лнр|\bсво\b|спецопераци|беспилотник|\bпво\b|обстрел|"
                    r"военн|мобилиз|гуманитарн\w+\s+(?:груз|помощ|конвой)|колонн|боевик|ВСУ|"
                    r"поставк\w+\s+(?:оружи|техник)|санкци|курс\s+(?:доллар|евро)|\bбиржев|\bакци[ийя]\b")
LASTYEAR_RE = re.compile(r"в\s+(?:прошл|минувш)\w+\s+году|за\s+(?:прошл|минувш)\w+\s+год|"
                         r"в\s+(?:19|20)\d\d\s+году")
YEAR_RE = re.compile(r"(?<![\d.,])(19[5-9]\d|20[0-3]\d)(?![\d,])")
BULLETIN_TITLE = re.compile(r"опасн\w+\s+и\s+неблагоприятн\w+\s+явлен|гидрологическ\w+\s+(?:обстановк|бюллетен|прогноз)|"
                            r"бюллетен")
RETRO_TITLE = re.compile(r"крупнейш\w+\s+(?:наводнен|паводк)|за\s+последние|последних\s+(?:лет|десятилет)|"
                         r"хроник|ретроспектив|лет\s+назад|истори\w+\s+(?:наводнен|паводк)")
STATUS_RE = re.compile(r"превышена\s+отметка|уровень\s+воды\s+ниже|выход\w*\s+воды\s+на\s+пойм|"
                       r"опасн\w+\s+явлен|неблагоприятн\w+\s+явлен")
NATIONAL_RE = re.compile(r"в\s+(?:\d+\s+)?субъект|по\s+(?:всей\s+)?(?:стране|росси)|в\s+стране|"
                         r"по\s+всей\s+стране|всего\s+по\s+стране")
ORG_RUSSIA_RE = re.compile(r"(?:МЧС|Правительств\w*|Гидрометцентр\w*|Росгидромет\w*|Минстро\w*|Банк\w*|"
                           r"Президент\w*|Министерств\w*|Служб\w*|Генпрокуратур\w*)\s+России")
EMERG_RE = re.compile(r"режим\w*\s+(?:чс|чрезвычайн\w+\s+ситуаци)|чрезвычайн\w+\s+ситуаци|"
                      r"режим\w*\s+повышенн\w+\s+готовност")
EMERG_LEVEL = (("федеральн", "федерального"), ("межмуниципальн", "межмуниципального"),
               ("муниципальн", "муниципального"), ("региональн", "регионального"),
               ("территориальн", "территориального"), ("локальн", "локального"))
PEOPLE_CUES = {
    "dead": r"погиб|жертв|умер|скончал|гибел",
    "hospitalized": r"госпитал|обратил\w*\s+за\s+(?:медицин|помощ)",
    "evacuated": r"эвакуир|эвакуац|отселен|вывезен|размещен|\bпвр\b",
    "in_zone": r"пострадал|пострадавш|оказал\w+\s+в\s+зон|в\s+зон\w+\s+(?:подтоплен|затоплен)|проживающ|"
               r"с\s+населением|где\s+живут|проживает|живут",
}


def lc(s: str) -> str:
    return s[:1].lower() + s[1:]


def scope(region: str) -> str:
    return "по стране в целом" if region == NATIONAL else region


def people_category(left: str, label: str, tail: str) -> Optional[str]:
    """Ближайшая к числу подсказка («погибли», «эвакуированы»...) определяет категорию."""
    best: Optional[tuple[int, str]] = None
    for cat, rx in PEOPLE_CUES.items():
        d: Optional[int] = None
        for m in re.finditer(rx, left):
            d = len(left) - m.end()
        for m in re.finditer(rx, tail):
            d = m.start() if d is None else min(d, m.start())
        if re.search(rx, label):
            d = 0
        if d is not None and (best is None or d < best[0]):
            best = (d, cat)
    return best[1] if best else None
UP_RE = re.compile(r"ситуаци\w+\s+(?:ухудш|осложн|обостр)|ухудша|уровень\s+(?:воды\s+)?(?:продолжает\s+)?"
                   r"(?:растет|поднимается|повышается|вырос|поднялся|повысился)|рост\w*\s+уровн|прибыва|"
                   r"подъем\w*\s+уровн|число\s+подтопленных\s+(?:растет|увелич)")
DOWN_RE = re.compile(r"ситуаци\w+\s+(?:стабилиз|нормализ|улучш)|стабилизир|уровень\s+(?:воды\s+)?"
                     r"(?:снижается|падает|снизился|спадает|уменьшается)|идет\s+на\s+спад|спад\w*\s+(?:воды|паводка)|"
                     r"освободил\w+")
FORECAST_RE = re.compile(r"ожида\w+|прогноз\w*|пик\s+паводка|может\s+(?:подняться|превысить|достичь)|"
                         r"предположительно|вероятн\w+|продолжит(?:ся)?|в\s+ближайш\w+\s+(?:дни|сутки|недел)|"
                         r"сохранится|до\s+конца\s+(?:недели|месяца)")
MEASURE_RE = re.compile(r"эвакуир|эвакуац|пункт\w*\s+временного\s+размещения|\bпвр\b|выплат|компенсац|"
                        r"единовременн|укреплен|наращива|откачк|задейств\w+|привлеч\w+|направил\w*|развернут|"
                        r"дежур|усилен\w+\s+(?:дежурств|контрол)|режим\w*\s+чс")
RELEASED_RE = re.compile(r"освободил|осушен|откачан|вернул|отключен\w*\s+от\s+воды")
NUMW = {"один": 1, "одного": 1, "одна": 1, "двое": 2, "два": 2, "двух": 2, "трое": 3, "три": 3, "трех": 3,
        "четверо": 4, "четыре": 4, "четырех": 4, "пять": 5, "пятеро": 5, "пяти": 5, "шесть": 6, "шестеро": 6,
        "шести": 6, "семь": 7, "семеро": 7, "семи": 7, "восемь": 8, "восьми": 8, "девять": 9, "девяти": 9,
        "десять": 10, "десяти": 10}
DEAD_W = re.compile(r"(?:погиб\w*|жертв\w*|умер\w*|скончал\w*)\s+(?:(?:еще|уже)\s+)?(" + "|".join(NUMW) + r")\s+человек")


# ============================================================================
# Форматирование (используется и в PDF)
# ============================================================================
def fmt_int(v) -> str:
    return f"{int(round(v)):,}".replace(",", " ")


def fmt_money(v: float) -> str:
    for div, suf in ((1e12, "трлн"), (1e9, "млрд"), (1e6, "млн")):
        if v >= div:
            x = v / div
            s = f"{x:.1f}".rstrip("0").rstrip(".").replace(".", ",") if x < 100 else f"{x:.0f}"
            return f"{s} {suf} руб."
    return f"{fmt_int(v)} руб."


def fmt_metric(key: str, value: float, qual: str = "") -> str:
    txt = fmt_money(value) if key in ("damage", "payments") else fmt_int(value)
    return (qual + " " if qual else "") + txt


def fmt_date(d: str) -> str:
    return f"{d[8:10]}.{d[5:7]}.{d[:4]}" if len(d) >= 10 and d[4] == "-" else (d or "—")


# ============================================================================
# Классификация
# ============================================================================
def to_region(name: str) -> str:
    if name == "Россия":
        return NATIONAL
    return CITY_REGION.get(name, name)


def classify_status(text: str) -> str:
    s = N(text)
    if re.search(r"превышена\s+отметка\s+(?:опасн|оя\b)", s):
        return "OY"
    if re.search(r"превышена\s+отметка\s+(?:неблагоприятн|ня\b)", s):
        return "NY"
    if re.search(r"превышена\s+отметка\s+выхода|выход\w*\s+воды\s+на\s+пойм", s):
        return "FLOODPLAIN"
    if re.search(r"ниже\s+опасно\s+низк", s):
        return "LOW_DANGER"
    if re.search(r"ниже\s+неблагоприятно\s+низк", s):
        return "LOW"
    return "OK" if "ниже" in s else "OTHER"


def categorize(q: dict, sent: str) -> Optional[str]:
    """К какому показателю относится число. None — не паводковый показатель."""
    idx = sent.find(q["raw"])
    idx = 0 if idx < 0 else idx
    left = N(sent[max(0, idx - 80):idx])
    tail = N(sent[idx + len(q["raw"]): idx + len(q["raw"]) + 45])
    S = N(sent)
    L = N(q["label"])
    kind = q["kind"]
    if kind == "money":
        if re.search(r"ущерб|убытк|потер", S):
            return "damage"
        if re.search(r"выплат|компенсац|помощ|сертификат|субси", S):
            return "payments"
        return None
    if kind != "count":
        return None
    if RELEASED_RE.search(left + " " + tail):              # «освободилось 200 домов» — это спад
        return None
    if re.search(r"спасател|сотрудник|военнослужащ|специалист|добровол", L):
        return "rescuers"
    if re.search(r"субъект", L):
        return "subjects"
    if re.search(r"населенн\w*\s*пункт|^населенн|посел|^сел$|^сел\b|деревн", L):
        return "settlements"
    if re.search(r"дом|жиль|строен|квартир|здани", L):
        return "houses"
    if "участк" in L:
        return "roads" if re.match(r"\s*(?:авто)?дорог", tail) else "plots"
    if "мост" in L:
        return "bridges"
    if re.search(r"дорог", L):
        return "roads"
    if re.search(r"техник", L + " " + tail):
        return "machinery"
    if re.search(r"человек|^чел|жител|люд|граждан|семей|дет|ребен|взросл", L):
        children = bool(re.search(r"^дет|ребен", L))
        cat = people_category(left, L, tail[:30])
        if children:
            return "evacuated_children" if cat == "evacuated" else None
        return cat
    return None


# ============================================================================
# Один материал
# ============================================================================
def relevance(title: str, headings: list[str], sents: list[str]) -> tuple[int, list[int]]:
    core_idx = [i for i, s in enumerate(sents) if CORE_RE.search(N(s))]
    share = len(core_idx) / max(len(sents), 1)
    t = N(title)
    title_part = 1.0 if CORE_RE.search(t) else (0.5 if any(CORE_RE.search(N(h)) for h in headings) else 0.0)
    score = 0.45 * min(1.0, share * 3) + 0.35 * title_part + 0.20 * min(1.0, len(core_idx) / 6)
    return round(score * 100), core_idx


def rel_label(score: int) -> str:
    return "высокая" if score >= 60 else "средняя" if score >= 30 else "низкая" if score >= 10 else "вне темы"


def parse_bulletin(site: dict) -> list[dict]:
    """Строки гидрологического бюллетеня: субъект, водный объект, пункт, факт, прогноз."""
    out: list[dict] = []
    for t in site.get("tables", []):
        district, last_region = "", ""
        for row in t.get("rows", []):
            cells = [norm_ws(c) for c in row]
            filled = [c for c in cells if c]
            if len(filled) == 1 and re.search(r"округ", filled[0], re.I):
                district = filled[0]
                continue
            idx = next((i for i, c in enumerate(cells) if STATUS_RE.search(N(c))), None)
            if idx is None or idx < 2:
                continue
            fact = cells[idx]
            fcst = cells[idx + 1] if idx + 1 < len(cells) else ""
            before = [c for c in cells[:idx] if c]
            if len(before) >= 3:
                last_region, river, point = before[-3], before[-2], before[-1]
            elif len(before) == 2:
                river, point = before
            else:
                continue
            out.append({"district": district, "region": last_region, "river": river, "point": point,
                        "fact": fact, "forecast": fcst, "fact_status": classify_status(fact),
                        "fcst_status": classify_status(fcst) if fcst else ""})
    return out


def pick_places(sent: str) -> list[tuple[str, int]]:
    """[(регион, позиция)] без макрорегионов; «МЧС России» не считается местом."""
    masked = ORG_RUSSIA_RE.sub(lambda m: " " * len(m.group(0)), sent)
    out = []
    for _, disp, pos in extract_places(masked):
        if disp in MACRO:
            continue
        out.append((to_region(disp), pos))
    return out


def sentence_record(sent: str, cur_place: Optional[str]) -> dict:
    """Всё, что можно вытащить из одного предложения."""
    S = N(sent)
    places = pick_places(sent)
    nat = bool(NATIONAL_RE.search(S))
    real = [(r, p) for r, p in places if r != NATIONAL]

    def region_for(pos: int) -> Optional[str]:
        left = [r for r, p in real if p < pos]
        if left:
            return left[-1]
        if nat:
            return NATIONAL
        if real:
            return real[0][0]
        if any(r == NATIONAL for r, _ in places):
            return NATIONAL
        return cur_place

    metrics: list[tuple[str, float, str, Optional[str]]] = []
    hydro_q: list[dict] = []
    for q in extract_quantities(sent):
        pos = max(sent.find(q["raw"]), 0)
        region = region_for(pos)
        cat = categorize(q, sent)
        if cat:
            metrics.append((cat, q["value"], q["qualifier"], region))
        elif q["kind"] == "measure" and q["unit"] in ("см", "м"):
            left = N(sent[max(0, pos - 12):pos])
            if re.search(r"\bна\s*$", left):               # «поднялся на 15 см» — приращение
                continue
            hydro_q.append({**q, "region": region})
    for m in DEAD_W.finditer(S):
        metrics.append(("dead", float(NUMW[m.group(1)]), "", region_for(m.start())))

    rec = {"text": sent, "regions": [r for r, _ in places], "metrics": metrics, "hydro": None,
           "emerg": None, "trend": None, "forecast": False, "measure": False}
    if hydro_q and not FORECAST_RE.search(S):
        rec["hydro"] = hydro_from(sent, hydro_q)
    if EMERG_RE.search(S):
        lvl = next((lab for pref, lab in EMERG_LEVEL if pref in S), "")
        rec["emerg"] = {"region": (real[0][0] if real else cur_place) or "—", "level": lvl}
    rec["trend"] = "up" if UP_RE.search(S) else "down" if DOWN_RE.search(S) else None
    rec["forecast"] = bool(FORECAST_RE.search(S))
    rec["measure"] = bool(MEASURE_RE.search(S))
    rec["last_place"] = (real[-1][0] if real else (NATIONAL if nat else cur_place))
    return rec


def hydro_from(sent: str, qs: list[dict]) -> Optional[dict]:
    S = N(sent)
    level = crit = exceed = None
    for q in qs:
        v = q["value"] * (100 if q["unit"] == "м" else 1)
        lab = q["label"]
        if lab.startswith("критическая отметка"):
            crit = v
        elif lab.startswith("уровень") or lab == "уровень воды":
            level = v if level is None else max(level, v)
        elif lab == "отметка":                              # «опасной отметки 978 см»
            crit = v
        elif lab.startswith("превышение"):
            exceed = v
    if crit is not None and level is None and re.search(
            r"(?:подня\w+|достиг\w+|выросл\w+|вырос)\s+до\s+(?:опасн|критическ)\w+\s+отметк", S):
        level = crit                                       # «поднялся до опасной отметки 978 см»
    if level is None and crit is None and exceed is None:
        return None
    river = None
    for m in WATER_RE.finditer(sent):
        typ = next(t for p, t in WATER_TYPE if m.group(1).lower().startswith(p))
        river = f"{typ} {m.group(2)}"
        break
    risk = 0
    if level is not None and crit is not None:
        diff = level - crit
        risk = 3 if diff >= 0 else 2 if diff >= -ATTENTION_MARGIN_CM else 1
    elif exceed is not None:
        risk = 3 if exceed > 0 else 1
    region = next((q["region"] for q in qs if q.get("region")), None)
    return {"river": river, "region": region, "level_cm": level, "crit_cm": crit, "exceed_cm": exceed,
            "risk": risk}


def is_flood_text(site: dict, text: str) -> bool:
    """Относится ли предложение к паводковой теме (для страниц, признанных паводковыми)."""
    fs = site.get("flood_sents")
    if fs is None:
        return True
    t = N(text.strip("… "))
    return any(t in N(f) or N(f) in t for f in fs)


def analyze_article(site: dict) -> dict:
    meta = site.get("meta", {})
    title = meta.get("title", "") or site.get("url", "")
    sents: list[str] = site.get("sentences", [])
    headings = site.get("headings", [])
    art = {"id": site["id"], "domain": site["domain"], "url": site["url"], "title": title, "ok": site["ok"],
           "date": "", "type": "off", "type_label": TYPE_LABEL["off"], "relevance": 0, "rel_label": "вне темы",
           "regions": [], "metrics": {}, "highlights": [], "hydro": [], "bulletin": [], "emergency": [],
           "forecasts": [], "measures": [], "trends": {}, "chronicle": [], "alert": 0, "records": 0,
           "sentences_total": len(sents)}
    if not site["ok"]:
        return art

    rel, core_idx = relevance(title, headings, sents)
    art["relevance"], art["rel_label"] = rel, rel_label(rel)
    art["date"] = meta.get("published") or first_iso_date(title + " " + " ".join(sents[:4])) or ""
    site["page_date"] = art["date"]
    cur_year = int(art["date"][:4]) if art["date"] else date.today().year

    bulletin = parse_bulletin(site)
    years = {int(y) for s in sents for y in YEAR_RE.findall(s)}
    past_years = {y for y in years if y < cur_year}
    share_past = sum(1 for s in sents if any(int(y) < cur_year for y in YEAR_RE.findall(s))) / max(len(sents), 1)

    if len(bulletin) >= 2 or (BULLETIN_TITLE.search(N(title)) and rel >= 10):
        stype = "bulletin"
    elif rel < 10:
        stype = "off"
    elif RETRO_TITLE.search(N(title)) or (len(past_years) >= 4 and share_past >= 0.2):
        stype = "retro"
    else:
        stype = "news"
    art["type"], art["type_label"] = stype, TYPE_LABEL[stype]
    art["bulletin"] = bulletin
    if stype == "off" or (rel < 25 and stype != "bulletin"):
        return art

    # --- предложения, относящиеся к паводку (само предложение или ±2 от паводкового) ---
    core_set = set(core_idx)
    qual = set(core_idx)
    for i, s in enumerate(sents):
        # сопутствующие предложения (эвакуация, выплаты, МЧС…) — рядом с паводковыми (±2),
        # но без «итоги прошлого года» и посторонние сюжеты из боковых блоков
        if (i not in qual and AUX_RE.search(N(s)) and any(abs(i - j) <= 2 for j in core_idx)
                and not OFF_RE.search(s) and not LASTYEAR_RE.search(N(s))):
            qual.add(i)
    flood_sents = [sents[i] for i in sorted(qual)]
    site["flood_sents"] = flood_sents
    flood_norm = [N(x) for x in flood_sents]
    for q in site.get("quantities", []):
        ctx = N(q["context"].strip("… ").strip())
        q["flood"] = any(ctx in f for f in flood_norm)

    recs: list[dict] = []
    cur_place: Optional[str] = None
    ctx_year: Optional[int] = None
    ttl = 0
    for i, s in enumerate(sents):
        ys = [int(y) for y in YEAR_RE.findall(s)]
        past = [y for y in ys if y < cur_year]
        if any(y == cur_year for y in ys):
            ctx_year, ttl = cur_year, 2
        elif past:
            ctx_year, ttl = past[0], 2
        elif ttl > 0:
            ttl -= 1
        else:
            ctx_year = None
        rec = None
        if i in qual:
            rec = sentence_record(s, cur_place)
            rec.update(i=i, year=ctx_year, core=i in core_set)
            recs.append(rec)
        # место-контекст обновляется по всем предложениям
        places = [r for r, _ in pick_places(s) if r != NATIONAL] or (
            [NATIONAL] if NATIONAL_RE.search(N(s)) else [])
        if places:
            cur_place = places[-1]
        elif rec and rec.get("last_place"):
            cur_place = rec["last_place"]

    def is_current(r: dict) -> bool:
        if stype == "retro":
            return r["year"] == cur_year
        return r["year"] is None or r["year"] == cur_year

    current = [r for r in recs if is_current(r)] if stype != "bulletin" else []
    art["records"] = len(current)

    # --- показатели по регионам внутри материала ---
    per_region: dict[str, dict] = defaultdict(dict)
    for r in current:
        for key, val, qual_, region in r["metrics"]:
            reg = region or "—"
            old = per_region[reg].get(key)
            if old is None or val > old["value"]:
                per_region[reg][key] = {"value": val, "qual": qual_}
    art["per_region"] = {k: v for k, v in per_region.items() if k != "—" or v}
    for reg, ms in per_region.items():
        for key, d in ms.items():
            old = art["metrics"].get(key)
            if old is None or d["value"] > old["value"]:
                art["metrics"][key] = {"value": d["value"], "qual": d["qual"], "region": reg}

    mention = Counter(reg for r in current for reg in r["regions"] if reg != NATIONAL)
    art["regions"] = [k for k, _ in mention.most_common(8)]
    art["mentions"] = dict(mention)

    # --- гидрология, ЧС, прогнозы, меры, динамика ---
    for r in current:
        if r["hydro"]:
            h = dict(r["hydro"])
            h["region"] = h["region"] or (r["regions"][0] if r["regions"] else None)
            h["text"] = r["text"]
            art["hydro"].append(h)
        if r["emerg"]:
            art["emergency"].append({**r["emerg"], "text": r["text"]})
        if r["forecast"]:
            art["forecasts"].append(r["text"])
        if r["measure"]:
            art["measures"].append(r["text"])
        if r["trend"]:
            reg = (r["regions"] or [None])[0]
            if reg:
                art["trends"].setdefault(reg, r["trend"])

    # --- хроника прошлых паводков из обзоров ---
    if stype == "retro":
        ev: dict[int, dict] = {}
        for r in recs:
            y = r["year"]
            if y is None or y >= cur_year:
                continue
            e = ev.setdefault(y, {"year": y, "regions": Counter(), "metrics": {}, "text": ""})
            for reg in r["regions"]:
                if reg != NATIONAL:
                    e["regions"][reg] += 1
            for key, val, qual_, _ in r["metrics"]:
                if key in ("damage", "dead", "houses", "evacuated", "in_zone", "settlements", "payments", "plots"):
                    old = e["metrics"].get(key)
                    if old is None or val > old["value"]:
                        e["metrics"][key] = {"value": val, "qual": qual_}
            if not e["text"] or (r["metrics"] and len(e["text"]) < 40):
                e["text"] = r["text"]
        for y, e in sorted(ev.items(), reverse=True):
            if e["metrics"] or e["regions"]:
                art["chronicle"].append({"year": y, "region": (e["regions"].most_common(1) or [("—", 0)])[0][0],
                                         "metrics": e["metrics"], "text": e["text"], "source": art["id"]})

    # --- главное из материала ---
    def score(r: dict, rank: int) -> float:
        sc = 0.0
        if r["metrics"]:
            sc += 3 + min(len(r["metrics"]), 3)
        if r["emerg"]:
            sc += 2
        if r["hydro"]:
            sc += 2
        sc += 1 if r["core"] else 0
        return sc + 2.0 / (1 + rank)
    ranked = sorted(((score(r, k), k, r) for k, r in enumerate(current)), key=lambda x: -x[0])[:3]
    art["highlights"] = [r["text"] for _, _, r in sorted(ranked, key=lambda x: x[2]["i"]) if len(r["text"]) >= 30]

    art["alert"] = article_alert(art)
    return art


def article_alert(a: dict) -> int:
    lvl = 0
    m = a["metrics"]
    if any(k in m and m[k]["value"] > 0 for k in SEVERE_KEYS) or a["emergency"]:
        lvl = 3
    if any(h["risk"] >= 3 for h in a["hydro"]):
        lvl = 3
    if lvl < 3 and (any(h["risk"] == 2 for h in a["hydro"]) or "up" in a["trends"].values()):
        lvl = 2
    for b in a["bulletin"]:
        lvl = max(lvl, STATUS_SEV.get(b["fact_status"], 0))
    if lvl == 0 and a["type"] in ("news", "bulletin") and a["relevance"] >= 30:
        lvl = 1
    return lvl


# ============================================================================
# Сводка по всем материалам
# ============================================================================
def build_digest(sites: list[dict]) -> dict:
    arts = [analyze_article(s) for s in sites]
    flood = [a for a in arts if a["ok"] and a["type"] != "off"]
    ok = [a for a in arts if a["ok"]]
    dig: dict = {
        "n_sources": len(arts), "n_ok": len(ok), "n_flood": len(flood),
        "n_news": sum(a["type"] == "news" for a in flood), "n_bulletin": sum(a["type"] == "bulletin" for a in flood),
        "n_retro": sum(a["type"] == "retro" for a in flood), "n_off": sum(a["type"] == "off" for a in ok),
        "articles": sorted(arts, key=lambda a: (a["date"] or "", a["relevance"]), reverse=True),
    }
    dates = sorted(a["date"] for a in flood if a["date"])
    dig["period"] = (dates[0], dates[-1]) if dates else ("", "")

    # --- регионы: максимум по каждому показателю среди материалов ---
    regions: dict[str, dict] = {}

    def reg_of(name: str) -> dict:
        return regions.setdefault(name, {"name": name, "metrics": {}, "sources": set(), "mentions": 0,
                                         "emergency": [], "trend": None, "hydro_risk": 0, "alert": 0})
    for a in flood:
        if a["type"] == "bulletin":
            for b in a["bulletin"]:
                if b["region"] and STATUS_SEV.get(b["fact_status"], 0) > 0:
                    r = reg_of(to_region(b["region"]))
                    r["sources"].add(a["id"])
                    r["hydro_risk"] = max(r["hydro_risk"], STATUS_SEV.get(b["fact_status"], 0))
            continue
        for reg, ms in a.get("per_region", {}).items():
            if reg == "—":
                continue
            r = reg_of(reg)
            r["sources"].add(a["id"])
            for key, d in ms.items():
                old = r["metrics"].get(key)
                if old is None or d["value"] > old["value"]:
                    r["metrics"][key] = {**d, "source": a["id"]}
        for reg, n in a.get("mentions", {}).items():
            r = reg_of(reg)
            r["mentions"] += n
            r["sources"].add(a["id"])
        for e in a["emergency"]:
            if e["region"] and e["region"] != "—":
                r = reg_of(e["region"])
                if e["text"] not in [x["text"] for x in r["emergency"]]:
                    r["emergency"].append({"level": e["level"], "text": e["text"], "source": a["id"]})
        for reg, t in a["trends"].items():
            r = reg_of(reg)
            r["trend"] = r["trend"] or t
        for h in a["hydro"]:
            if h["region"]:
                r = reg_of(h["region"])
                r["hydro_risk"] = max(r["hydro_risk"], h["risk"])
    for r in regions.values():
        m = r["metrics"]
        if r["name"] == NATIONAL:
            r["alert"] = 0
        elif any(k in m and m[k]["value"] > 0 for k in SEVERE_KEYS) or r["emergency"] or r["hydro_risk"] >= 3:
            r["alert"] = 3
        elif r["hydro_risk"] == 2 or r["trend"] == "up":
            r["alert"] = 2
        elif r["mentions"] or m:
            r["alert"] = 1
        r["sources"] = sorted(r["sources"])
    reg_list = sorted(regions.values(), key=lambda r: (
        r["name"] == NATIONAL, -r["alert"],
        -(r["metrics"].get("houses", {}).get("value", 0)), -(r["metrics"].get("evacuated", {}).get("value", 0)),
        -r["mentions"]))
    dig["regions"] = reg_list
    dig["national"] = regions.get(NATIONAL)
    dig["n_regions_hit"] = sum(1 for r in reg_list if r["name"] != NATIONAL and r["alert"] >= 2)

    # --- ключевые показатели: наибольшее значение по всем материалам ---
    kpi: dict[str, dict] = {}
    for r in reg_list:
        for key, d in r["metrics"].items():
            if key not in kpi or d["value"] > kpi[key]["value"]:
                kpi[key] = {"value": d["value"], "qual": d["qual"], "region": r["name"], "source": d["source"]}
    dig["kpi"] = kpi

    # --- гидрология ---
    bull = [dict(b, source=a["id"], date=a["date"]) for a in flood if a["type"] == "bulletin" for b in a["bulletin"]]
    bull.sort(key=lambda b: (-STATUS_SEV.get(b["fact_status"], 0), b["region"], b["river"]))
    dig["bulletin"] = bull
    dig["bulletin_counts"] = dict(Counter(b["fact_status"] for b in bull))
    levels = [dict(h, source=a["id"], date=a["date"]) for a in flood for h in a["hydro"]]
    levels.sort(key=lambda h: -h["risk"])
    dig["levels"] = levels

    # --- ЧС, меры, прогнозы ---
    def uniq(items: list[tuple[str, int, str]], limit: int):
        seen, out = set(), []
        for text, src, date_ in items:
            key = text[:80]
            if key in seen:
                continue
            seen.add(key)
            out.append({"text": text, "source": src, "date": date_})
            if len(out) >= limit:
                break
        return out
    dig["emergency"] = [e for r in reg_list for e in ({"region": r["name"], **x} for x in r["emergency"])]
    dig["measures"] = uniq([(t, a["id"], a["date"]) for a in flood for t in a["measures"]], 8)
    dig["forecasts"] = uniq([(t, a["id"], a["date"]) for a in flood for t in a["forecasts"]], 6)

    # --- хронология и хроника ---
    dig["timeline"] = [{"date": a["date"], "id": a["id"], "type": a["type"], "title": a["title"],
                        "domain": a["domain"], "regions": a["regions"][:3], "alert": a["alert"]}
                       for a in sorted(flood, key=lambda a: a["date"] or "")]
    chron = [c for a in flood for c in a["chronicle"]]
    seen_c, out_c = set(), []
    for c in sorted(chron, key=lambda c: (-c["year"], -len(c["metrics"]))):
        key = (c["year"], c["region"])
        if key not in seen_c:
            seen_c.add(key)
            out_c.append(c)
    dig["chronicle"] = out_c[:14]

    # --- общая оценка обстановки ---
    reasons: list[str] = []
    alert = 0
    cur = [a for a in flood if a["type"] != "retro" or a["records"]]
    if cur:
        alert = 1
    for key in ("houses", "evacuated", "dead", "in_zone"):
        d = kpi.get(key)
        if d and d["value"] > 0:
            alert = 3
            reasons.append(f"{lc(METRICS[key][0])}: {fmt_metric(key, d['value'], d['qual'])} ({scope(d['region'])})")
    for r in reg_list:
        for e in r["emergency"][:1]:
            alert = 3
            reasons.append(f"режим ЧС{' ' + e['level'] + ' характера' if e['level'] else ''} — {r['name']}")
    hot = [h for h in levels if h["risk"] >= 3]
    for h in hot[:2]:
        alert = 3
        ex = f" (превышение {h['exceed_cm']:.0f} см)" if h.get("exceed_cm") else ""
        reasons.append(f"критическая отметка превышена: {h['river'] or h['region'] or 'пост'}{ex}")
    oy = dig["bulletin_counts"].get("OY", 0)
    ny = dig["bulletin_counts"].get("NY", 0) + dig["bulletin_counts"].get("FLOODPLAIN", 0)
    if oy:
        alert = 3
        reasons.append(f"бюллетень Росгидромета: опасных явлений (ОЯ) — {oy}")
    if ny:
        alert = max(alert, 2)
        reasons.append(f"бюллетень Росгидромета: неблагоприятных явлений (НЯ) и выходов на пойму — {ny}")
    if alert < 3 and any(r["trend"] == "up" for r in reg_list):
        alert = max(alert, 2)
        reasons.append("в ряде регионов обстановка ухудшается")
    low = dig["bulletin_counts"].get("LOW_DANGER", 0) + dig["bulletin_counts"].get("LOW", 0)
    if low and alert <= 1:
        reasons.append(f"бюллетень Росгидромета: маловодье на постах — {low}, превышений отметок нет")
    if not reasons and cur:
        reasons.append("тревожных сообщений (подтопления, эвакуация, режим ЧС) не найдено")
    if not flood:
        reasons.append("сообщений о паводках в отсканированных материалах не найдено")
    dig["alert"] = {"level": alert, "label": ALERT_LABEL[alert], "reasons": reasons[:5]}
    dig["headlines"] = headline_bullets(dig)
    return dig


def headline_bullets(d: dict) -> list[str]:
    out: list[str] = []
    p0, p1 = d["period"]
    per = "" if not p0 else (f" за {fmt_date(p0)}" if p0 == p1 else f" за период {fmt_date(p0)} — {fmt_date(p1)}")
    parts = [f"{d['n_news']} новостей" if d["n_news"] else "", f"{d['n_bulletin']} бюллетеней" if d["n_bulletin"] else "",
             f"{d['n_retro']} обзоров" if d["n_retro"] else ""]
    out.append(f"Проанализировано материалов: {d['n_sources']}; о паводках — {d['n_flood']}"
               f"{' (' + ', '.join(x for x in parts if x) + ')' if d['n_flood'] else ''}{per}.")
    for r in d["regions"]:
        if r["name"] == NATIONAL or r["alert"] < 2 or len(out) >= 5:
            continue
        m = r["metrics"]
        bits = []
        for key in ("houses", "plots", "evacuated", "in_zone", "dead"):
            if key in m:
                bits.append(f"{lc(METRICS[key][0])} — {fmt_metric(key, m[key]['value'], m[key]['qual'])}")
        if r["emergency"]:
            bits.append("режим ЧС")
        if r["trend"]:
            bits.append("ситуация ухудшается" if r["trend"] == "up" else "ситуация улучшается")
        if bits:
            out.append(f"{r['name']}: " + "; ".join(bits) + ".")
    nat = d.get("national")
    if nat and nat["metrics"]:
        bits = [f"{lc(METRICS[k][0])} — {fmt_metric(k, v['value'], v['qual'])}" for k, v in nat["metrics"].items()
                if k in ("subjects", "houses", "plots", "evacuated")]
        if bits:
            out.append("По стране в целом: " + "; ".join(bits) + ".")
    bc = d["bulletin_counts"]
    if bc:
        out.append("Бюллетень Росгидромета: " + ", ".join(
            f"{STATUS_SHORT[k]} — {v}" for k, v in sorted(bc.items(), key=lambda kv: -STATUS_SEV.get(kv[0], 0))) + " (постов).")
    if d["forecasts"] and len(out) < 6:
        out.append("Прогноз: " + d["forecasts"][0]["text"])
    return out[:6]


# ============================================================================
# Экспорт
# ============================================================================
def export_digest(out: Path, dig: dict) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    def w_csv(name, header, rows):
        p = out / name
        with p.open("w", newline="", encoding="utf-8-sig") as f:
            cw = csv.writer(f, delimiter=";")
            cw.writerow(header)
            cw.writerows(rows)
        written.append(p)

    keys = list(METRICS)
    w_csv("flood_regions.csv", ["region", "alert", "trend", "emergency", "sources"] + [METRICS[k][0] for k in keys],
          [[r["name"], r["alert"], r["trend"] or "", "; ".join(e["level"] or "да" for e in r["emergency"]),
            ",".join(map(str, r["sources"]))] + [r["metrics"].get(k, {}).get("value", "") for k in keys]
           for r in dig["regions"]])
    w_csv("flood_news.csv", ["id", "date", "type", "relevance", "alert", "domain", "title", "regions", "url"],
          [[a["id"], a["date"], a["type_label"], a["relevance"], a["alert"], a["domain"], a["title"],
            "; ".join(a["regions"]), a["url"]] for a in dig["articles"]])
    w_csv("flood_hydro.csv", ["source", "date", "region", "river", "point", "fact", "forecast", "status"],
          [[b["source"], b["date"], b["region"], b["river"], b["point"], b["fact"], b["forecast"],
            STATUS_SHORT[b["fact_status"]]] for b in dig["bulletin"]] +
          [[h["source"], h["date"], h["region"] or "", h["river"] or "",
            "", f"уровень {h['level_cm'] or ''} см; отметка {h['crit_cm'] or ''} см", "", f"риск {h['risk']}"]
           for h in dig["levels"]])
    w_csv("flood_chronicle.csv", ["year", "region", "metric", "value", "source"],
          [[c["year"], c["region"], METRICS[k][0], v["value"], c["source"]] for c in dig["chronicle"]
           for k, v in c["metrics"].items()])
    p = out / "flood_digest.json"

    def default(o):
        return sorted(o) if isinstance(o, set) else str(o)
    slim = {k: v for k, v in dig.items() if k != "articles"}
    slim["articles"] = [{k: v for k, v in a.items() if k not in ("bulletin",)} for a in dig["articles"]]
    p.write_text(json.dumps(slim, ensure_ascii=False, indent=2, default=default), encoding="utf-8")
    written.append(p)
    return written
