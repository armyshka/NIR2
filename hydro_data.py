# -*- coding: utf-8 -*-
"""
hydro_data.py — извлечение гидрологических данных о паводке.

Что достаётся со страницы (из текста и из таблиц):
  • наблюдения по рекам: река, пост/пункт, регион, дата, УРОВЕНЬ воды (см), ПОДЪЁМ/СПАД (см),
    РАСХОД воды (м³/с), критическая отметка, превышение;
  • малые реки: отдельный признак (река не из справочника крупных рек или фраза «малые реки»);
  • сброс/попуск/пропуск воды через ГЭС и гидроузлы (м³/с), норма, приток; графики по датам из таблиц;
  • осадки (мм, за период, % нормы), снежный покров и снегозапас;
  • затапливаемые районы и населённые пункты со статусом (подтоплен / затоплен / отрезан / эвакуация / угроза).

Значения из разных источников не складываются: при совпадении (река, пункт, дата) данные объединяются.
"""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Iterable, Optional

from flood_digest import ATTENTION_MARGIN_CM, LASTYEAR_RE, N, OFF_RE, fmt_date, pick_places
from web_analyzer import first_iso_date, norm_ws

# ----------------------------------------------------------------------------
# числа и единицы
# ----------------------------------------------------------------------------
NUM = r"\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
SNUM = r"[+\-−–]?\s?(?:" + NUM + ")"
Q_UNIT = (r"(?:м\s?[³3]\s?/\s?с\w*|м\^3\s?/\s?с|куб\w*\.?\s*м\w*\.?\s*(?:/|в\s+)\s*с\w*|"
          r"кубометр\w*\s+в\s+секунд\w*)")
RANGE = r"(?:\s*[-–—]\s*(?P<v2>" + NUM + "))?"
MONTHS = "январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр"


def tonum(s: str) -> float:
    s = re.sub(r"[\s  ]", "", s).replace(",", ".").replace("−", "-").replace("–", "-")
    return float(s)


def low(s: str) -> str:
    """Нижний регистр с ё→е, длина строки сохраняется (позиции совпадают с оригиналом)."""
    return s.lower().replace("ё", "е")


# ----------------------------------------------------------------------------
# справочник рек: крупные реки — отдельно; всё остальное считается «малыми и средними»
# ----------------------------------------------------------------------------
def _forms(nom: str, extra: Iterable[str] = ()) -> set[str]:
    n = low(nom)
    out = {n}
    if n.endswith("а"):
        st = n[:-1]
        out |= {st + e for e in ("ы", "е", "у", "ой", "ою", "и")}
    elif n.endswith("я"):
        st = n[:-1]
        out |= {st + e for e in ("и", "е", "ю", "ей", "ею")}
    elif n.endswith("ь"):
        st = n[:-1]
        out |= {st + e for e in ("и", "ью")}
    else:
        out |= {n + e for e in ("а", "у", "е", "ом", "ы")}
    out |= {low(x) for x in extra}
    return out


LARGE_RIVERS = {
    "Волга": (), "Дон": (), "Ока": (), "Лена": (), "Обь": (), "Иртыш": (), "Енисей": (), "Амур": (),
    "Кама": (), "Ангара": (), "Урал": (), "Тобол": (), "Ишим": (), "Вятка": (), "Белая": (),
    "Терек": (), "Кубань": (), "Нева": (), "Селенга": (), "Печора": (), "Колыма": (), "Витим": (),
    "Алдан": (), "Зея": (), "Бурея": (), "Уссури": (), "Томь": (), "Днепр": (), "Северная Двина": (),
    "Оредеж": (), "Ахтуба": (), "Сура": (), "Мокша": (), "Клязьма": (), "Ветлуга": (), "Чусовая": (),
}
OTHER_RIVERS = {   # известные средние и малые реки (для распознавания без слова «река»)
    "Хопёр": ("хопра", "хопру", "хопре", "хопром"), "Медведица": (), "Иловля": (), "Грязнуха": (),
    "Северский Донец": (), "Царица": (), "Арчеда": (), "Терса": (), "Бузулук": (), "Карповка": (),
    "Сухона": (), "Мста": (), "Тулунка": (), "Ия": (), "Ловать": (), "Цна": (), "Шексна": (),
    "Вологда": (), "Юг": (), "Лух": (), "Тверца": (), "Сейм": (), "Свияга": (), "Тура": (), "Исеть": (),
    "Миасс": (), "Тавда": (), "Тара": (), "Ашит": (), "Аксай": (), "Червленая": (), "Червлёная": (),
    "Ельшанка": (), "Сал": (), "Маныч": (), "Чир": (), "Кумылга": (), "Цимла": (), "Богучарка": (),
    "Ворона": (), "Битюг": (), "Сосна": (), "Проня": (), "Осётр": ("осетра", "осетру", "осетре"),
}
RIVER_FORM: dict[str, tuple[str, bool]] = {}    # словоформа -> (имя, крупная)
for _n, _x in LARGE_RIVERS.items():
    for _f in _forms(_n.split()[-1] if " " not in _n else _n, _x):
        RIVER_FORM[_f] = (_n, True)
for _n, _x in OTHER_RIVERS.items():
    for _f in _forms(_n, _x):
        RIVER_FORM.setdefault(_f, (_n, False))
# «Северская Двина» и т. п. из составных названий не раскрываем, только последнее слово
RIVER_FORM.update({"двина": ("Северная Двина", True), "двине": ("Северная Двина", True),
                   "двины": ("Северная Двина", True), "донец": ("Северский Донец", False),
                   "донца": ("Северский Донец", False)})
# слова, совпадающие с названиями рек, но чаще означающие другое
AMBIG = {"белая", "сура", "ия", "юг", "тура", "тара", "ворона", "сосна", "вологда", "сал", "урал", "кубань", "нева", "лена", "зея"}

CAP = r"[А-ЯЁ][а-яё]+"
ADJ_NAME = re.compile(r"(?:ск|цк)(?:ого|ой|ий|ая|ое|их|ом|ую|ие)$|(?:ной|ного|ных|ому)$")
NAME = CAP + r"(?:-[а-яё]+-" + CAP + r"|-" + CAP + r")?"
WATER_ANY = re.compile(r"(?<![А-Яа-яЁё])(?P<kw>рек[аиеуо]й?|реках|рек|р\.)\s*[«\"]?(?P<n>" + NAME +
                       r"(?:\s+(?:Северн\w+|Малая|Большая|Нижняя|Верхняя)\b)?)"
                       r"(?P<more>(?:\s*(?:,|и)\s*" + NAME + r")*)")
SMALL_CTX = re.compile(r"мал\w+\s+(?:и\s+средн\w+\s+)?(?:рек\w*|водоток\w*)|мелк\w+\s+рек\w*|средн\w+\s+и\s+мал\w+\s+рек\w*|"
                       r"реч\w+\s+(?:притоков|балк)|балк\w+|ручь\w+")


def _nom_river(raw: str) -> str:
    n = low(raw)
    if n in RIVER_FORM:
        return RIVER_FORM[n][0]
    return raw


def river_size(name: str) -> str:
    key = low(name)
    for f, (nm, big) in RIVER_FORM.items():
        if low(nm) == key:
            return "large" if big else "other"
    return "other"


def find_anchors(sent: str) -> list[dict]:
    """Упоминания рек: [{pos, end, river, explicit}] по возрастанию позиции."""
    out: list[dict] = []
    seen: set[int] = set()
    for m in WATER_ANY.finditer(sent):
        names = [m.group("n")] + re.findall(NAME, m.group("more") or "")
        names = [x for x in names if not ADJ_NAME.search(low(x))]
        if not names:
            continue
        p = m.start("n")
        for nm in names:
            if nm in ("Москва",):
                nm = "Москва"
            out.append({"pos": p, "end": p + len(nm), "river": _nom_river(nm), "explicit": True})
            seen.add(p)
            p = sent.find(nm, p) + len(nm)
    for m in re.finditer(r"(?<![А-Яа-яЁё\-])" + CAP + r"(?:-" + CAP + r")?(?![А-Яа-яЁё])", sent):
        w = low(m.group(0))
        if m.start() in seen or w not in RIVER_FORM or w in AMBIG:
            continue
        if any(a["pos"] <= m.start() < a["end"] for a in out):
            continue
        out.append({"pos": m.start(), "end": m.end(), "river": RIVER_FORM[w][0], "explicit": False})
    # «Урал», «Кубань», «Нева» и т. п. без слова «река» — только если рядом гидрологический контекст
    out = [a for a in out if a["explicit"] or low(a["river"]) not in AMBIG or
           re.search(r"уров|расход|вод[аыуе]|подн|выш|разлив", low(sent))]
    return sorted(out, key=lambda a: a["pos"])


# ----------------------------------------------------------------------------
# регулярные выражения измерений (работают по low-строке)
# ----------------------------------------------------------------------------
RISE_RE = re.compile(r"(?P<cue>подн\w+|повыс\w+|выр[оа]\w+|увелич\w+|рост\w*|подъ[её]м\w*|прибыл\w+|прибавил\w+)"
                     r"(?:\s+[\wа-я\-]+){0,5}?\s+на\s+(?P<v>" + NUM + ")" + RANGE + r"\s*(?P<u>см|м)\b"
                     r"(?:\s+за\s+(?P<per>сутки|ночь|день|неделю|трое\s+суток|\d+\s+сут\w+))?")
FALL_RE = re.compile(r"(?P<cue>снизил\w+|упал\w*|понизил\w+|уменьш\w+|спад\w*|убыл\w+|убыв\w+|сниж\w+)"
                     r"(?:\s+[\wа-я\-]+){0,5}?\s+на\s+(?P<v>" + NUM + ")" + RANGE + r"\s*(?P<u>см|м)\b"
                     r"(?:\s+за\s+(?P<per>сутки|ночь|день|неделю|\d+\s+сут\w+))?")
DAILY_RE = re.compile(r"(?:за\s+(?:прошедшие\s+|минувшие\s+)?(?:сутки|день|ночь)|изменени\w+\s+за\s+сутки)\s*"
                      r"(?:уровень\s*)?(?:воды\s*)?(?:изменился\s+на\s*|составило\s*|:\s*)?(?P<v>[+\-−–]\s?(?:" + NUM + r"))\s*см")
LEVEL_RE = re.compile(r"уров(?:ень|ня|ню|нем|не)\s+(?:воды\s+)?(?:[\wа-я\-]+\s+){0,5}?"
                      r"(?:составил\w*|составля\w+|составит|достиг\w*|достига\w+|равен|равн\w+|до|на\s+отметке|"
                      r"отметк\w+|—|-|:)\s*(?P<v>" + NUM + r")\s*(?P<u>см|м)(?![а-я/²³])")
LEVEL2_RE = re.compile(r"(?P<v>" + NUM + r")\s*(?P<u>см|м)\s+над\s+нул\w+\s+пост\w*")
CRIT_RE = re.compile(r"(?:критическ\w+|опасн\w+|неблагоприятн\w+)\s+(?:уров\w+|отметк\w+)(?:\s+[\wа-я\-]+){0,2}?\s*"
                     r"(?:составля\w+|равн\w+|—|-|:)?\s*(?P<v>" + NUM + r")\s*(?P<u>см|м)(?![а-я/²³])")
EXCEED_RE = re.compile(r"(?:превыш\w+|превысил\w+)\s+(?:(?:критическ|опасн)\w+\s+)?(?:отметк\w+\s+|уровн\w+\s+)?"
                       r"(?:[\wа-я\-]+\s+){0,2}?на\s+(?P<v>" + NUM + r")\s*(?P<u>см|м)(?![а-я/²³])")
QMEAS_RE = re.compile(r"(?P<q>около\s+|порядка\s+|более\s+|свыше\s+|до\s+|менее\s+|не\s+более\s+|не\s+менее\s+)?"
                      r"(?P<v>" + NUM + r")" + RANGE + r"\s*(?P<k>тыс\.?\s*)?" + Q_UNIT)
REL_CUES = (("norm", r"норм\w+"), ("inflow", r"приток\w*|поступлен\w+"),
            ("release", r"попуск\w*|сброс\w*|пропуск\w*|пропуска\w+|сбрасыва\w+|пропуск\w+"),
            ("discharge", r"расход\w*"))
PRECIP_RES = (
    re.compile(r"(?:осадк\w+|дожд\w+|снегопад\w*|ливн\w+)(?:\s+[\wа-я\-]+){0,5}?\s*(?:составил\w*|составля\w+|—|-|:|до|около)?\s*"
               r"(?P<v>" + NUM + ")" + RANGE + r"\s*мм"),
    re.compile(r"выпа\w+\s+(?:[\wа-я\-]+\s+){0,4}?(?P<v>" + NUM + ")" + RANGE + r"\s*мм"),
    re.compile(r"(?P<v>" + NUM + ")" + RANGE + r"\s*мм\s+(?:осадков|дождя|снега|воды\s+в\s+осадках)"),
)
SNOW_DEPTH_RE = re.compile(r"(?:высот\w+\s+снежн\w+\s+покров\w+|снежн\w+\s+покров\w*|снег\w*)(?:\s+[\wа-я\-]+){0,4}?\s*"
                           r"(?:составля\w+|достига\w+|—|-|:|до|около)?\s*(?P<v>" + NUM + ")" + RANGE + r"\s*см")
SNOW_WATER_RE = re.compile(r"(?:запас\w*\s+воды\s+в\s+снег\w+|снегозапас\w*|водозапас\w*)(?:\s+[\wа-я\-]+){0,4}?\s*"
                           r"(?:составля\w+|—|-|:|до|около)?\s*(?P<v>" + NUM + ")" + RANGE + r"\s*мм")
PCT_NORM_RE = re.compile(r"(?P<v>" + NUM + r")\s*%\s*(?:от\s+)?(?:\w+\s+){0,2}?нормы")
PERIOD_RE = re.compile(r"за\s+(?:прошедшие\s+|минувшие\s+|последние\s+)?(?:сутки|ночь|день|неделю|декаду|месяц|"
                       r"\d+\s+сут\w+|трое\s+суток)|с\s+начала\s+(?:месяца|года|апреля|марта|весны)|в\s+(?:марте|апреле|мае)")
HPP_OBJ = re.compile(r"(?P<adj>[А-ЯЁ][а-яё-]+(?:ск|цк|н)?(?:ая|ой|ую|ое|ого|ий|ом|ую|ому))\s+"
                     r"(?P<noun>ГЭС|гидроэлектростанци\w+|гидроузл\w*|водохранилищ\w*|плотин\w+|ГУ|гидроузел)")
HPP_OBJ2 = re.compile(r"\bГЭС\s+(?P<n>[А-ЯЁ][а-яё]+)")
DISTRICT_ADJ = (r"[А-ЯЁ][а-яё-]{3,}(?:ий|ый|ой|ого|его|ому|ему|ом|ем|им|ым|ие|ые|их|ых|ий)")
DISTRICT_RE = re.compile(r"(?P<list>(?:" + DISTRICT_ADJ + r"\s*(?:,\s*|\s+и\s+))*" + DISTRICT_ADJ + r")\s+"
                         r"(?:район\w*|муниципальн\w+\s+округ\w*|городск\w+\s+округ\w*)")
SETTL_TYPES = (("хутор", r"х(?:утор\w*)?\.?"), ("село", r"с(?:ел[оае]|\.)"), ("посёлок", r"п(?:ос[её]л\w+|ос\.|гт|\.)"),
               ("деревня", r"д(?:еревн\w+|\.)"), ("станица", r"ст(?:аниц\w+|-ц\w+|\.)"),
               ("город", r"г(?:ород\w*|\.)"), ("слобода", r"сл(?:обод\w+|\.)"))
SETTL_RE = re.compile(r"(?<![А-Яа-яЁё\w])(?P<t>х\.|хутор\w*|с\.|сел[оае]|п\.|пос\.|пгт|пос[её]л\w+|д\.|деревн\w+|"
                      r"ст\.|ст-ц\w+|станиц\w+|г\.|город\w*|сл\.|слобод\w+)\s*(?P<n>" + NAME + r"(?:\s+" + CAP + r")?)")
SETTL_LIST = re.compile(r"(?P<t>хутор\w*|села|сел[оае]|поселк\w+|пос[её]лк\w+|деревн\w+|станиц\w+|слобод\w+)\s+"
                        r"(?P<n>" + NAME + r"(?:(?:\s*,\s*|\s+и\s+)" + NAME + r")+)")
STATUS_PATTERNS = (
    ("затоплен", r"(?:под|за)топлен(?:[аоы]\b|н\w+)|(?:под|за)топил\w*|под\s+вод\w+|ушл\w+\s+под\s+вод|залит\w*|вод\w+\s+зашл\w+"),
    ("отрезан", r"отрезан\w*|нет\s+(?:транспортного\s+)?сообщени\w+|размыт\w*|разрушен\w+\s+(?:мост|дорог|переправ)|переправ\w+\s+закрыт|мост\w*\s+(?:затоплен|размыт)"),
    ("эвакуация", r"эвакуир\w+|эвакуац\w+|отселен\w+|вывезен\w+|размещен\w+\s+в\s+пвр|пвр"),
    ("угроза", r"угроз\w+|риск\w*|может\s+быть\s+подтоплен\w*|могут\s+быть\s+подтоплен\w*|вероятн\w+\s+подтоплен|"
               r"зона\s+риска|попадают?\s+в\s+зону|попад\w+\s+под\s+подтоплен|подлежат\s+подтоплен|будут\s+подтоплен|подтопит"),
)
KIND_RU = {"release": "пропуск/попуск", "norm": "норма", "inflow": "приток", "discharge": "расход", "расход": "расход"}
STATUS_RANK = {"упоминается": 0, "затоплен": 3, "отрезан": 3, "эвакуация": 2, "угроза": 1}
STATUS_LABEL = {"упоминается": "упоминается в сводке", "затоплен": "подтоплен/затоплен", "отрезан": "отрезан / разрушена инфраструктура",
                "эвакуация": "эвакуация", "угроза": "угроза подтопления"}
STOP_NAMES = {"Россия", "Область", "Района", "Район", "Республика", "Регион", "Волгоградская", "Города", "Село", "Дон",
              "Волга", "Река"}


# ----------------------------------------------------------------------------
# нормализация названий
# ----------------------------------------------------------------------------
def nom_adj(adj: str, gender: str) -> str:
    a = adj
    for suf in ("ого", "ему", "ому", "ым", "им", "ом", "ем", "ой", "ую", "ая", "ое", "ее", "ий", "ый", "ие", "ые", "их", "ых"):
        if a.endswith(suf) and len(a) - len(suf) >= 3:
            base = a[: -len(suf)]
            break
    else:
        return adj
    if gender == "f":
        return base + "ая"
    if gender == "n":
        return base + "ое"
    return base + ("ий" if re.search(r"[кгхжчшщ]$", base) else "ый")


def nom_district(adj: str) -> str:
    return nom_adj(adj, "m") + " район"


def hpp_name(m: re.Match) -> str:
    noun = m.group("noun")
    adj = m.group("adj")
    ln = low(noun)
    if ln.startswith("гэс") or ln.startswith("гидроэлектро"):
        return nom_adj(adj, "f") + " ГЭС"
    if ln.startswith("гидроузл") or ln.startswith("гидроузел") or ln == "гу":
        return nom_adj(adj, "m") + " гидроузел"
    if ln.startswith("водохран"):
        return nom_adj(adj, "n") + " водохранилище"
    return nom_adj(adj, "f") + " плотина"


def tidy_name(n: str) -> str:
    return norm_ws(n).strip(" ,.;:«»\"")


def split_clauses(sent: str) -> list[tuple[int, str]]:
    """Части предложения: по «;» и по «, на реке X» / «, на Дону…» — в каждой свои привязки."""
    cuts = [0]
    for m in re.finditer(r";|,\s+(?:а\s+|также\s+|тогда\s+как\s+)?(?:на|в|у)\s+(?:рек\w{1,2}\s+|р\.\s*)?(?=[А-ЯЁ])|\s[—–]\s+(?=на\s+реке|на\s+[А-ЯЁ])", sent):
        cuts.append(m.end() if m.group(0).strip() == ";" else m.start() + 1)
    cuts.append(len(sent))
    out = []
    for a, b in zip(cuts, cuts[1:]):
        if b > a:
            out.append((a, sent[a:b]))
    return out


def _unit_cm(v: float, u: str) -> float:
    return v * 100 if u == "м" else v


def _val(m: re.Match, key: str = "v") -> float:
    return tonum(m.group(key))


# ----------------------------------------------------------------------------
# разбор предложения
# ----------------------------------------------------------------------------
class Ctx:
    """Контекст, переходящий между предложениями (последняя река/пункт/ГЭС, регион, район)."""

    def __init__(self, date: str):
        self.river: Optional[dict] = None
        self.river_ttl = 0
        self.hpp: Optional[str] = None
        self.hpp_ttl = 0
        self.region: Optional[str] = None
        self.district: Optional[str] = None
        self.date = date
        self.point: Optional[str] = None


def find_point(sent: str, after: int, before: int) -> Optional[str]:
    seg = sent[after:before]
    m = re.search(r"(?:\bу\b|\bвозле\b|\bвблизи\b|в\s+районе|в\s+створе|гидропост\w*|\bпост\w*|в\s+пункте|\bг/п\b)\s+"
                  r"(?:(?:г|с|х|п|д|ст|пос|нп)\.\s*|(?:города|город|села|село|хутора|хутор|посёлка|поселка|станицы|станица|деревни|деревня)\s+)?"
                  r"(?P<n>" + NAME + r"(?:\s+" + CAP + r")?)", seg)
    if not m:
        return None
    n = tidy_name(m.group("n"))
    tail = seg[m.end("n"):m.end("n") + 12]
    if re.match(r"\s*(?:район|област|округ|края)", low(tail)):
        return None
    if n in STOP_NAMES or low(n) in RIVER_FORM or re.match(r"(?:Област|Район|Росси|Республик|Волгоградск)", n):
        return None
    if re.match(r"(?:Област|Район|Росси|Республик|Росгидромет|МЧС)", n):
        return None
    return n


def release_kind(L: str, pos: int) -> str:
    seg = L[max(0, pos - 70):pos]
    best, bd = "discharge", 999
    for kind, rx in REL_CUES:
        for m in re.finditer(rx, seg):
            d = len(seg) - m.end()
            if d < bd:
                best, bd = kind, d
    return best


def parse_sentence(sent: str, ctx: Ctx, src: dict, date: str) -> dict:
    """Возвращает {'obs': [...], 'hpp': [...], 'precip': [...], 'places': [...], 'districts': [...]}."""
    L = low(sent)
    res = {"obs": [], "hpp": [], "precip": [], "places": [], "districts": [], "district_regions": {}}
    d_iso = first_iso_date(sent) or date or ctx.date
    # --- регион, район ---
    # «на границе с Саратовской областью» — не место события
    sent_pl = re.sub(r"(?:границ\w*|граничит\w*|граничащ\w+)\s+с\s+[А-ЯЁа-яё\- ]{3,40}?\s+(?:област|кра|республик)\w+", "", sent)
    pl = [r for r, _ in pick_places(sent_pl) if not re.search(r"район|округ", r)]
    if pl:
        ctx.region = pl[-1]
    region = pl[0] if pl else ctx.region
    for m in DISTRICT_RE.finditer(sent):
        for a in re.findall(DISTRICT_ADJ, m.group("list")):
            res["districts"].append(nom_district(a))
            res["district_regions"][nom_district(a)] = region
    districts = list(dict.fromkeys(res["districts"]))
    if districts:
        ctx.district = districts[-1]
    district = districts[0] if districts else None

    anchors = find_anchors(sent)
    small_ctx = bool(SMALL_CTX.search(L))
    if anchors:
        ctx.river, ctx.river_ttl = anchors[-1], 2
    elif ctx.river_ttl > 0:
        ctx.river_ttl -= 1
    hmatches = [(m.start(), hpp_name(m)) for m in HPP_OBJ.finditer(sent)]
    hmatches += [(m.start(), "ГЭС " + m.group("n")) for m in HPP_OBJ2.finditer(sent)]
    if hmatches:
        ctx.hpp, ctx.hpp_ttl = hmatches[-1][1], 2
    elif ctx.hpp_ttl > 0:
        ctx.hpp_ttl -= 1

    consumed: list[tuple[int, int]] = []

    def free(m: re.Match, key: str = "v") -> bool:
        a, b = m.span(key)
        return not any(x <= a < y or x < b <= y for x, y in consumed)

    def use(m: re.Match, key: str = "v"):
        consumed.append(m.span(key))

    for off, clause in split_clauses(sent):
        Lc = L[off: off + len(clause)]
        canchors = [a for a in anchors if off <= a["pos"] < off + len(clause)]
        meas: dict[str, tuple[float, int]] = {}      # поле -> (значение, позиция)
        extra: dict = {}

        def put(field: str, val: float, pos: int):
            meas.setdefault(field, (val, pos + off))

        for m in FALL_RE.finditer(Lc):
            if free(m):
                v = _val(m)
                v = v if m.group("v2") is None else max(v, tonum(m.group("v2")))
                put("rise_cm", -_unit_cm(v, m.group("u")), m.start("v"))
                extra["rise_period"] = m.group("per") or ""
                use(m)
        for m in RISE_RE.finditer(Lc):
            if free(m):
                v = _val(m)
                v = v if m.group("v2") is None else max(v, tonum(m.group("v2")))
                put("rise_cm", _unit_cm(v, m.group("u")), m.start("v"))
                extra["rise_period"] = m.group("per") or ""
                use(m)
        for m in DAILY_RE.finditer(Lc):
            if free(m):
                put("rise_cm", tonum(m.group("v")), m.start("v"))
                extra["rise_period"] = "сутки"
                use(m)
        for m in CRIT_RE.finditer(Lc):
            if free(m):
                put("crit_cm", _unit_cm(_val(m), m.group("u")), m.start("v"))
                use(m)
        for m in EXCEED_RE.finditer(Lc):
            if free(m):
                put("exceed_cm", _unit_cm(_val(m), m.group("u")), m.start("v"))
                use(m)
        for rx in (LEVEL_RE, LEVEL2_RE):
            for m in rx.finditer(Lc):
                if free(m):
                    v = _unit_cm(_val(m), m.group("u"))
                    if m.group("u") == "м" and v > 3000:
                        continue
                    if re.search(r"водохранилищ|нпу|над\s+уровнем\s+мор", Lc):
                        continue
                    put("level_cm", v, m.start("v"))
                    use(m)
        # --- расходы ---
        for m in QMEAS_RE.finditer(Lc):
            v = _val(m)
            if m.group("v2"):
                v = max(v, tonum(m.group("v2")))
            if m.group("k"):
                v *= 1000
            kind = release_kind(Lc, m.start())
            q = (m.group("q") or "").strip()
            hpp_here = [n for p, n in hmatches if off <= p < off + len(clause)] or (
                [ctx.hpp] if ctx.hpp and ctx.hpp_ttl > 0 else [])
            is_hpp = kind in ("release", "norm", "inflow") and bool(hpp_here or not canchors)
            if kind == "discharge" and hpp_here and not canchors and re.search(r"гэс|гидроузел|водохранилищ", Lc):
                is_hpp = True
            if is_hpp:
                res["hpp"].append({"object": hpp_here[0] if hpp_here else "не указан", "kind": kind if kind != "discharge" else "расход",
                                   "value": v, "qual": q, "date": d_iso, "region": region})
            else:
                put("discharge", v, m.start("v"))
                extra["discharge_qual"] = q
        # --- привязка к реке ---
        if meas and any(k in meas for k in ("level_cm", "rise_cm", "discharge", "crit_cm", "exceed_cm")):
            # у каждого измерения — ближайшая река слева в этой части, затем справа, затем контекст
            groups: dict[int, dict] = {}
            for fld, (val, pos) in meas.items():
                cand = [a for a in canchors if a["pos"] < pos] or [a for a in canchors if a["pos"] >= pos]
                if cand:
                    a = max([x for x in cand if x["pos"] < pos], key=lambda x: x["pos"]) if any(
                        x["pos"] < pos for x in cand) else min(cand, key=lambda x: x["pos"])
                    key, inferred = a["pos"], False
                elif ctx.river and ctx.river_ttl > 0 and not small_ctx:
                    a, key, inferred = ctx.river, -1, True
                elif small_ctx:
                    a, key, inferred = {"river": "малые реки" + (f" ({region})" if region else ""), "pos": -2,
                                        "end": -2, "explicit": False, "group": True}, -2, False
                else:
                    a, key, inferred = None, -3, True
                g = groups.setdefault(key, {"anchor": a, "inferred": inferred, "m": {}})
                g["m"][fld] = val
            for key, g in groups.items():
                a = g["anchor"]
                m_ = g["m"]
                if a is None and "rise_cm" not in m_ and "level_cm" not in m_:
                    continue
                river = a["river"] if a else "не указана"
                nxt = min([x["pos"] for x in canchors if a and x["pos"] > a.get("pos", -1)] + [len(clause)]) if a and a.get("pos", -1) >= 0 else len(clause)
                point = find_point(sent, (off + a["end"] - off) if a and a.get("end", -1) >= 0 else 0,
                                   (off + nxt) if a and a.get("pos", -1) >= 0 else len(sent)) if a and a.get("end", -1) >= 0 else None
                if a and a.get("end", -1) < 0:
                    point = None
                obs = {"river": river, "point": point or (ctx.point if g["inferred"] and False else None), "region": region,
                       "district": district, "date": d_iso, "level_cm": m_.get("level_cm"), "rise_cm": m_.get("rise_cm"),
                       "rise_period": extra.get("rise_period", ""), "discharge": m_.get("discharge"),
                       "discharge_qual": extra.get("discharge_qual", ""), "crit_cm": m_.get("crit_cm"),
                       "exceed_cm": m_.get("exceed_cm"), "inferred": g["inferred"],
                       "small": bool(small_ctx or (a and not a.get("group") and river_size(river) != "large")),
                       "src": "text", "text": clause.strip()[:220]}
                res["obs"].append(obs)

    # --- осадки и снег ---
    seen_pr = set()
    per = PERIOD_RE.search(L)
    pct = PCT_NORM_RE.search(L)
    for rx in PRECIP_RES:
        for m in rx.finditer(L):
            if m.start("v") in seen_pr:
                continue
            seen_pr.add(m.start("v"))
            v = _val(m)
            v2 = tonum(m.group("v2")) if m.group("v2") else None
            if re.search(r"снег|запас", L[max(0, m.start() - 30):m.start("v")]) and "осадк" not in L[max(0, m.start() - 30):m.start("v")]:
                pass
            res["precip"].append({"kind": "осадки", "value": max(v, v2 or v), "min": v if v2 else None,
                                  "period": per.group(0) if per else "", "pct_norm": tonum(pct.group("v")) if pct and "осадк" in L else None,
                                  "region": region, "district": district, "date": d_iso, "text": sent[:200]})
    for m in SNOW_WATER_RE.finditer(L):
        res["precip"].append({"kind": "снегозапас, мм", "value": _val(m), "min": None, "period": "", "region": region,
                              "district": district, "date": d_iso, "pct_norm": tonum(pct.group("v")) if pct else None,
                              "text": sent[:200]})
    for m in SNOW_DEPTH_RE.finditer(L):
        res["precip"].append({"kind": "высота снега, см", "value": max(_val(m), tonum(m.group("v2")) if m.group("v2") else 0),
                              "min": None, "period": "", "region": region, "district": district, "date": d_iso,
                              "pct_norm": None, "text": sent[:200]})
    if pct and not res["precip"] and re.search(r"снег|осадк", L):
        res["precip"].append({"kind": "снегозапас, % нормы" if "снег" in L else "осадки, % нормы", "value": tonum(pct.group("v")),
                              "min": None, "period": per.group(0) if per else "", "region": region, "district": district,
                              "date": d_iso, "pct_norm": tonum(pct.group("v")), "text": sent[:200]})

    # --- населённые пункты со статусом ---
    cues = sorted((cm.start(), st) for st, rx in STATUS_PATTERNS for cm in re.finditer(rx, L))
    if cues:
        seen_n = set()
        for m in list(SETTL_RE.finditer(sent)) + list(SETTL_LIST.finditer(sent)):
            pos = m.start()
            left = [c for c in cues if c[0] <= pos]
            status = (left[-1] if left else cues[0])[1]
            # статус действует до ближайшей точки с запятой/конца предложения
            names = re.findall(NAME + r"(?:\s+" + CAP + r")?", m.group("n"))
            if len(names) == 1 and " " in names[0]:
                a, b = names[0].split(" ", 1)
                if ADJ_NAME.search(low(b)) or re.match(r"[А-ЯЁ][а-яё]+(?:ого|ого|ой|ом)$", b):
                    names = [a]
            for n in names:
                n = tidy_name(n)
                if n in STOP_NAMES or low(n) in RIVER_FORM or re.match(r"(?:Област|Район|Росси|Республик)", n) or n in seen_n:
                    continue
                seen_n.add(n)
                t = low(m.group("t"))
                typ = next((tn for tn, rx in SETTL_TYPES if re.fullmatch(rx, t)), "населённый пункт")
                res["places"].append({"name": n, "type": typ, "status": status, "region": region, "district": district or ctx.district,
                                      "date": d_iso, "text": sent[:200]})
    return res


# ----------------------------------------------------------------------------
# таблицы
# ----------------------------------------------------------------------------
COLS = (
    ("region", r"субъект|регион|област|край|республик"),
    ("river", r"рек[аи]|водоток|водн\w+\s+объект|водотоки"),
    ("point", r"пост|пункт|створ|станци|наблюден|населенн"),
    ("date", r"дат[аы]|число|срок"),
    ("crit", r"критич|опасн|неблагоприят|отметк\w+\s+(?:выхода|оя|ня|пойм)|выход\w*\s+на\s+пойм"),
    ("rise", r"измен|подъем|подъ[её]м|колебан|прирост|динамик|за\s+сутки|за\s+ночь|\+/?-"),
    ("discharge", r"расход|попуск|сброс|пропуск|\bq\b|м\s?[³3]\s?/\s?с"),
    ("level", r"уровен|уровн|отметк|h\b|над\s+нул"),
    ("precip", r"осадк|дожд"),
    ("snow", r"снег|снежн"),
)


def classify_col(h: str) -> Optional[str]:
    t = low(h)
    for key, rx in COLS:
        if re.search(rx, t):
            # «Расход ... м3/с» важнее «изменение»; «Критический уровень» важнее «уровень»
            return key
    return None


def cell_num(c: str) -> Optional[float]:
    c = norm_ws(c)
    if not c or re.fullmatch(r"[—–\-−/\s]*|н/д|нет\s+данных|б/д|…", low(c)):
        return None
    m = re.search(r"[+\-−–]?\s?(?:" + NUM + ")", c)
    if not m:
        return None
    try:
        return tonum(m.group(0))
    except ValueError:
        return None


def parse_tables(site: dict, ctx: Ctx, date: str) -> dict:
    res = {"obs": [], "hpp": [], "precip": [], "places": [], "districts": []}
    for t in site.get("tables", []):
        rows = [[norm_ws(c) for c in r] for r in t.get("rows", [])]
        if len(rows) < 2:
            continue
        head = rows[0][:]
        start = 1
        if len(rows) > 2 and not any(re.search(r"\d", c) for c in rows[1]) and any(c for c in rows[1]):
            head = [f"{a} {b}".strip() for a, b in zip(rows[0], rows[1])]
            start = 2
        kinds = [classify_col(h) for h in head]
        # критический уровень: колонка с «критич/опасн» и «уровень» → crit, а не level
        have = set(k for k in kinds if k)
        two_col_series = "date" in have and "discharge" in have
        if not (have & {"level", "discharge", "rise", "precip", "snow"}) or not (
                have & {"river", "point", "region"} or len(rows[0]) >= 3 or two_col_series):
            continue
        ttl = low((t.get("title") or "") + " " + " ".join(head))
        table_hpp = bool(re.search(r"гэс|гидроузел|водохранилищ|сброс|попуск", ttl))
        hobj = None
        mo = HPP_OBJ.search(t.get("title") or "")
        if mo:
            hobj = hpp_name(mo)
        last = {"region": "", "river": "", "point": ""}
        for r in rows[start:]:
            if len([c for c in r if c]) <= 1:      # строка-заголовок группы (округ/регион)
                txt = next((c for c in r if c), "")
                if txt and not re.search(r"\d", txt):
                    last["region"] = txt
                continue
            vals: dict[str, str] = {}
            for k, c, h in zip(kinds, r, head):
                if k and k not in vals and c:
                    vals[k] = c
                elif k in ("level", "rise", "discharge") and c and k in vals:   # вторая колонка того же типа
                    vals[k + "2"] = c
            # уточнение: «критический уровень» среди level
            lvl = crit = None
            for k, c, h in zip(kinds, r, head):
                n = cell_num(c)
                if n is None:
                    continue
                hl = low(h)
                unit_m = bool(re.search(r"(?<![см])\bм\b|,\s*м\b|\(м\)", hl)) and "см" not in hl and "мм" not in hl and "м3" not in hl and "м³" not in hl
                nn = n * 100 if unit_m else n
                if k == "crit" or (k == "level" and re.search(r"критич|опасн", hl)):
                    crit = nn
                elif k == "level" and lvl is None:
                    lvl = nn
            for key in ("region", "river", "point"):
                if vals.get(key):
                    last[key] = vals[key]
            region = last["region"] or ctx.region
            river, point = last["river"], last["point"]
            if river and not point and re.search(r"\s[—–-]\s", river):      # «Ока – Калуга»
                river, point = [p.strip() for p in re.split(r"\s[—–-]\s", river, 1)]
            if river:
                an = find_anchors("река " + river) if not re.match(r"(?i)рек|р\.", river) else find_anchors(river)
                if an:
                    river = an[0]["river"]
                river = re.sub(r"^(?:р\.|река)\s*", "", river).strip()
            rise = cell_num(vals.get("rise", ""))
            q = cell_num(vals.get("discharge", ""))
            if q is not None and re.search(r"тыс", low(" ".join(head))) and not re.search(r"м\s?[³3]", ""):
                pass
            rowdate = first_iso_date(vals.get("date", "")) or date
            if "region" in vals and not re.search(r"\d", vals["region"]):
                reg_list = [rg for rg, _ in pick_places(vals["region"])]
                region = reg_list[0] if reg_list else vals["region"]
            if table_hpp and q is not None:
                res["hpp"].append({"object": hobj or (river or point or "не указан"), "kind": "сброс" if re.search(r"сброс", ttl) else "попуск"
                                   if re.search(r"попуск", ttl) else "расход", "value": q, "qual": "", "date": rowdate, "region": region})
                continue
            if any(v is not None for v in (lvl, rise, q, crit)) and (river or point):
                res["obs"].append({"river": river or "не указана", "point": point or None, "region": region, "district": None,
                                   "date": rowdate, "level_cm": lvl, "rise_cm": rise, "rise_period": "сутки" if rise is not None else "",
                                   "discharge": q, "discharge_qual": "", "crit_cm": crit,
                                   "exceed_cm": (lvl - crit) if (lvl is not None and crit is not None and lvl > crit) else None,
                                   "inferred": False,
                                   "small": river_size(river or "") != "large", "src": "table",
                                   "text": " | ".join(c for c in r if c)[:200]})
            pr = cell_num(vals.get("precip", ""))
            if pr is not None:
                res["precip"].append({"kind": "осадки", "value": pr, "min": None, "period": "", "region": region, "district": None,
                                      "date": rowdate, "pct_norm": None, "text": " | ".join(c for c in r if c)[:200]})
            sn = cell_num(vals.get("snow", ""))
            if sn is not None:
                res["precip"].append({"kind": "высота снега, см", "value": sn, "min": None, "period": "", "region": region,
                                      "district": None, "date": rowdate, "pct_norm": None, "text": " | ".join(c for c in r if c)[:200]})
    return res


# ----------------------------------------------------------------------------
# публичные функции
# ----------------------------------------------------------------------------
def risk_of(o: dict) -> int:
    lv, cr, ex, rs = o.get("level_cm"), o.get("crit_cm"), o.get("exceed_cm"), o.get("rise_cm")
    r = 0
    if lv is not None and cr is not None:
        diff = lv - cr
        r = 3 if diff >= 0 else 2 if diff >= -ATTENTION_MARGIN_CM else 1
    elif ex is not None:
        r = 3 if ex > 0 else 1
    if rs is not None and rs >= 30:           # быстрый подъём
        r = max(r, 2 if rs < 100 else 3 if (o.get("rise_period") or "сутки") in ("", "сутки", "день", "ночь") else 2)
    return r


def extract_site(site: dict) -> dict:
    """Все гидроданные одной страницы."""
    out = {"obs": [], "hpp": [], "precip": [], "places": [], "districts": [], "district_regions": {}}
    if not site.get("ok"):
        return out
    meta = site.get("meta", {})
    date = site.get("page_date") or meta.get("published") or ""
    ctx = Ctx(date)
    tb = parse_tables(site, ctx, date)
    for k in ("obs", "hpp", "precip", "places", "districts"):
        out[k] += tb[k]
    if site.get("flood_sents") is None:        # страница не признана паводковой
        return out
    page_year = (date or "")[:4]
    for s in site.get("sentences", []):
        if OFF_RE.search(s) or LASTYEAR_RE.search(low(s)):
            continue
        years = {y for y in re.findall(r"(?<!\d)((?:19|20)\d\d)(?!\d)", s)}
        if years and page_year and not years & {page_year}:
            continue
        r = parse_sentence(s, ctx, site, date)
        for k in ("obs", "hpp", "precip", "places", "districts"):
            out[k] += r[k]
        out["district_regions"].update({k_: v for k_, v in r["district_regions"].items() if v})
    for k in ("obs", "hpp", "precip", "places"):
        for rec in out[k]:
            rec["source"] = site["id"]
            rec["domain"] = site["domain"]
    for o in out["obs"]:
        o["risk"] = risk_of(o)
    # убрать пустые «не указана» без уровня/подъёма и дубликаты внутри страницы
    seen, uniq = set(), []
    for o in out["obs"]:
        k = (low(o["river"]), low(o["point"] or ""), o["date"], o["level_cm"], o["rise_cm"], o["discharge"], o["crit_cm"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(o)
    out["obs"] = uniq
    return out


def merge_obs(items: list[dict]) -> list[dict]:
    """Объединение наблюдений из разных источников по (река, пункт, дата)."""
    groups: dict[tuple, dict] = {}
    for o in items:
        k = (low(o["river"]), low(o["point"] or ""), o["date"] or "")
        g = groups.get(k)
        if g is None:
            g = dict(o)
            g["sources"] = [o["source"]]
            groups[k] = g
            continue
        for f in ("level_cm", "rise_cm", "discharge", "crit_cm", "exceed_cm", "region", "district", "rise_period", "discharge_qual"):
            if g.get(f) in (None, "") and o.get(f) not in (None, ""):
                g[f] = o[f]
        g["inferred"] = g["inferred"] and o["inferred"]
        g["small"] = g["small"] and o["small"]
        if o["source"] not in g["sources"]:
            g["sources"].append(o["source"])
    # наблюдение без пункта поглощаем единственным наблюдением той же реки с пунктом (та же дата)
    for k in [k for k in groups if not k[1]]:
        same = [kk for kk in groups if kk[0] == k[0] and kk[2] == k[2] and kk[1]]
        if len(same) == 1:
            g, t = groups[same[0]], groups.pop(k)
            for f in ("level_cm", "rise_cm", "discharge", "crit_cm", "exceed_cm", "rise_period", "discharge_qual"):
                if g.get(f) in (None, "") and t.get(f) not in (None, ""):
                    g[f] = t[f]
            g["sources"] += [x for x in t["sources"] if x not in g["sources"]]
    res = list(groups.values())
    for g in res:
        g["risk"] = risk_of(g)
    return res


def build_hydro(sites: list[dict]) -> dict:
    per_site = {s["id"]: extract_site(s) for s in sites}
    obs_all = [o for r in per_site.values() for o in r["obs"]]
    obs_all = [o for o in obs_all if not (o["river"] == "не указана" and o["level_cm"] is None and o["rise_cm"] is None)]
    obs = merge_obs(obs_all)
    obs.sort(key=lambda o: (-o["risk"], -(o["rise_cm"] or 0), low(o["river"])))
    hpp = [h for r in per_site.values() for h in r["hpp"]]
    for h in hpp:
        h["kind"] = KIND_RU.get(h["kind"], h["kind"])
    hseen, hu = set(), []
    dated = {(low(h["object"])[:6], h["value"]) for h in hpp if h["date"]}
    for h in hpp:
        k = (low(h["object"])[:6], h["kind"] if h["kind"] in ("норма", "приток") else "", h["value"], h["date"])
        if k in hseen or (not h["date"] and (low(h["object"])[:6], h["value"]) in dated):
            continue
        hseen.add(k)
        hu.append(h)
    hpp = sorted(hu, key=lambda h: (h["object"], h["date"] or "", h["kind"]))
    precip = [p for r in per_site.values() for p in r["precip"]]
    pseen, pu = set(), []
    for p in precip:
        k = (p["kind"], p["value"], p["region"], p["date"], p["period"])
        if k not in pseen:
            pseen.add(k)
            pu.append(p)
    precip = sorted(pu, key=lambda p: -p["value"])
    # --- населённые пункты: объединение по имени и региону, статус — наиболее тяжёлый ---
    places: dict[tuple, dict] = {}
    for r in per_site.values():
        for p in r["places"]:
            key = (low(p["name"])[:max(4, len(p["name"]) - 2)], low(p["region"] or ""))
            g = places.get(key)
            if g is None:
                places[key] = {**p, "sources": [p["source"]]}
            else:
                if STATUS_RANK[p["status"]] > STATUS_RANK[g["status"]]:
                    g["status"] = p["status"]
                g["district"] = g.get("district") or p.get("district")
                if p["source"] not in g["sources"]:
                    g["sources"].append(p["source"])
    places_l = sorted(places.values(), key=lambda p: (-STATUS_RANK[p["status"]], p["region"] or "", p["name"]))
    # --- районы ---
    districts: dict[tuple, dict] = {}
    for r in per_site.values():
        for p in r["places"]:
            if p.get("district"):
                d = districts.setdefault((p["district"], p["region"] or ""), {"district": p["district"], "region": p["region"] or "",
                                                                              "places": set(), "status": p["status"], "sources": set()})
                d["places"].add(p["name"])
                d["sources"].add(p["source"])
                if STATUS_RANK[p["status"]] > STATUS_RANK[d["status"]]:
                    d["status"] = p["status"]
    for s in sites:
        r = per_site[s["id"]]
        for name in dict.fromkeys(r["districts"]):
            reg = r["district_regions"].get(name) or next((k[1] for k in districts if k[0] == name), "")
            k = (name, reg or "")
            if k not in districts:
                k2 = next((kk for kk in districts if kk[0] == name and (not kk[1] or not reg)), None)
                k = k2 or k
            d = districts.setdefault(k, {"district": name, "region": reg or "", "places": set(), "status": "упоминается", "sources": set()})
            d["sources"].add(s["id"])
    dist_l = sorted(({**d, "places": sorted(d["places"]), "sources": sorted(d["sources"])} for d in districts.values()),
                    key=lambda d: (-STATUS_RANK[d["status"]], d["region"], d["district"]))
    # --- реки ---
    rivers: dict[str, dict] = {}
    for o in obs:
        if o["river"] == "не указана":
            continue
        g = rivers.setdefault(low(o["river"]), {"river": o["river"], "size": river_size(o["river"]) if not o["river"].startswith("малые") else "group",
                                                "regions": [], "points": [], "max_level": None, "max_rise": None,
                                                "max_discharge": None, "risk": 0, "n": 0, "sources": set(), "has_q": False})
        g["n"] += 1
        g["risk"] = max(g["risk"], o["risk"])
        g["sources"].update(o["sources"])
        if o.get("region") and o["region"] not in g["regions"]:
            g["regions"].append(o["region"])
        if o.get("point") and o["point"] not in g["points"]:
            g["points"].append(o["point"])
        for f, key in (("level_cm", "max_level"), ("rise_cm", "max_rise"), ("discharge", "max_discharge")):
            if o.get(f) is not None and (g[key] is None or o[f] > g[key]):
                g[key] = o[f]
        if o.get("discharge") is not None:
            g["has_q"] = True
    river_l = sorted(({**g, "sources": sorted(g["sources"])} for g in rivers.values()),
                     key=lambda g: (-g["risk"], -(g["max_rise"] or 0), g["river"]))
    small = [g for g in river_l if g["size"] != "large"]
    kpi = {
        "n_rivers": len(river_l), "n_obs": len(obs),
        "n_level": sum(o["level_cm"] is not None for o in obs), "n_rise": sum(o["rise_cm"] is not None for o in obs),
        "n_discharge": sum(o["discharge"] is not None for o in obs),
        "n_small": len(small), "n_small_q": sum(g["has_q"] for g in small),
        "max_rise": max([o["rise_cm"] for o in obs if o["rise_cm"] is not None], default=None),
        "max_level": max([o["level_cm"] for o in obs if o["level_cm"] is not None], default=None),
        "max_discharge": max([o["discharge"] for o in obs if o["discharge"] is not None], default=None),
        "n_hpp": len({h["object"] for h in hpp}), "n_hpp_values": len(hpp),
        "max_precip": max([p["value"] for p in precip if p["kind"] == "осадки"], default=None),
        "n_places": len(places_l), "n_places_flooded": sum(p["status"] in ("затоплен", "отрезан") for p in places_l),
        "n_districts": len(dist_l),
        "n_risk3": sum(o["risk"] >= 3 for o in obs),
    }
    return {"observations": obs, "rivers": river_l, "small_rivers": small, "hpp": hpp, "precip": precip, "places": places_l,
            "districts": dist_l, "kpi": kpi, "per_site": {k: {"obs": len(v["obs"]), "q": sum(o["discharge"] is not None for o in v["obs"]) + len(v["hpp"]),
                             "precip": len(v["precip"]), "places": len(v["places"])} for k, v in per_site.items()}}


# ----------------------------------------------------------------------------
# экспорт
# ----------------------------------------------------------------------------
def _csv(path: Path, header: list[str], rows: list[list]) -> Path:
    import csv
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(header)
        w.writerows(rows)
    return path


def _n(v) -> str:
    return "" if v is None else (str(int(v)) if float(v).is_integer() else str(v).replace(".", ","))


def export_hydro(out: Path, h: dict) -> list[Path]:
    import json
    out.mkdir(parents=True, exist_ok=True)
    files = [
        _csv(out / "hydro_observations.csv",
             ["река", "пункт", "регион", "район", "дата", "уровень_см", "подъём_см", "период_подъёма", "расход_м3с", "крит_отметка_см",
              "превышение_см", "риск_0_3", "малая_река", "реку_определил_по_контексту", "источники", "фрагмент"],
             [[o["river"], o["point"] or "", o["region"] or "", o["district"] or "", o["date"] or "", _n(o["level_cm"]), _n(o["rise_cm"]),
               o["rise_period"], _n(o["discharge"]), _n(o["crit_cm"]), _n(o["exceed_cm"]), o["risk"],
               "да" if o["small"] else "нет", "да" if o["inferred"] else "нет", ",".join(map(str, o["sources"])), o["text"]]
              for o in h["observations"]]),
        _csv(out / "hydro_rivers.csv",
             ["река", "класс", "регионы", "пункты", "наблюдений", "макс_уровень_см", "макс_подъём_см", "макс_расход_м3с", "риск_0_3"],
             [[g["river"], {"large": "крупная", "other": "малая/средняя", "group": "малые реки (группой)"}[g["size"]], "; ".join(g["regions"]),
               "; ".join(g["points"]), g["n"], _n(g["max_level"]), _n(g["max_rise"]), _n(g["max_discharge"]), g["risk"]] for g in h["rivers"]]),
        _csv(out / "hydro_hpp.csv", ["объект", "показатель", "значение_м3с", "уточнение", "дата", "регион"],
             [[x["object"], x["kind"], _n(x["value"]), x["qual"], x["date"] or "", x["region"] or ""] for x in h["hpp"]]),
        _csv(out / "hydro_precip.csv", ["показатель", "значение", "период", "%_нормы", "регион", "район", "дата", "фрагмент"],
             [[p["kind"], _n(p["value"]), p["period"], _n(p["pct_norm"]), p["region"] or "", p["district"] or "", p["date"] or "", p["text"]]
              for p in h["precip"]]),
        _csv(out / "hydro_places.csv", ["населённый_пункт", "тип", "статус", "район", "регион", "источники"],
             [[p["name"], p["type"], STATUS_LABEL[p["status"]], p["district"] or "", p["region"] or "", ",".join(map(str, p["sources"]))]
              for p in h["places"]]),
        _csv(out / "hydro_districts.csv", ["район", "регион", "статус", "населённые_пункты", "источники"],
             [[d["district"], d["region"], STATUS_LABEL[d["status"]], "; ".join(d["places"]), ",".join(map(str, d["sources"]))]
              for d in h["districts"]]),
    ]
    p = out / "hydro.json"
    p.write_text(json.dumps(h, ensure_ascii=False, indent=1, default=lambda o: sorted(o) if isinstance(o, set) else str(o)),
                 encoding="utf-8")
    return files + [p]
