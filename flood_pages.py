# -*- coding: utf-8 -*-
"""
flood_pages.py — страницы PDF «Сводка о паводковой обстановке».

Принимает результат flood_digest.build_digest и набор помощников из pdf_report.build_pdf (H).
Возвращает список flowables, которые вставляются в начало отчёта.
"""
from __future__ import annotations

from datetime import datetime

from flood_digest import (METRICS, SEVERE_KEYS, STATUS_LABEL, STATUS_SHORT, STATUS_SEV, fmt_date, fmt_metric)

ALERT_COLOR = {3: "#d93b2b", 2: "#eb6834", 1: "#eda100", 0: "#8a8984"}
STATUS_COLOR = {"OY": "#d93b2b", "FLOODPLAIN": "#eb6834", "NY": "#eda100", "LOW_DANGER": "#2a78d6",
                "LOW": "#5b9be0"}
KPI_ORDER = ("houses", "plots", "evacuated", "in_zone", "settlements", "subjects", "dead", "hospitalized",
             "rescuers", "machinery", "payments", "damage")
SHORT_KPI = {"houses": "жилых домов подтоплено", "plots": "участков подтоплено", "evacuated": "эвакуировано",
             "in_zone": "в зоне подтопления", "settlements": "населённых пунктов", "subjects": "субъектов РФ",
             "dead": "погибло", "hospitalized": "госпитализировано", "rescuers": "спасателей задействовано",
             "machinery": "единиц техники", "payments": "выплаты", "damage": "ущерб"}
KPI_COLOR = {"dead": "#d93b2b", "hospitalized": "#d93b2b", "evacuated": "#eb6834", "payments": "#1baf7a",
             "rescuers": "#1baf7a", "machinery": "#1baf7a", "damage": "#eda100"}
TREND = {"up": ("▲ рост", "#d93b2b"), "down": ("▼ спад", "#1baf7a")}


def build(d: dict, H, hydro: dict | None = None, cdir=None) -> list:
    """H — SimpleNamespace с помощниками и стилями из build_pdf."""
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import CondPageBreak, KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

    C, W, esc = colors.HexColor, H.W, H.esc
    base, small, cell, head, head_c, cell_c = H.base, H.small, H.cell, H.head, H.head_c, H.cell_c
    h1, h2, h3, bullet, note = H.h1, H.h2, H.h3, H.bullet, H.note
    story: list = []
    al = d["alert"]
    acol = ALERT_COLOR[al["level"]]
    period = d["period"]
    per = (fmt_date(period[0]) + (" — " + fmt_date(period[1]) if period[1] != period[0] else "")) if period else "—"

    import re as _re

    def metric_text(key, m):
        return fmt_metric(key, m["value"], m["qual"])

    def compact(t):
        """«более 2 100» → «> 2 100» (неразрывно), чтобы число не рвалось на строки."""
        t = _re.sub(r"(?:более|свыше)\s+", "> ", t)
        t = _re.sub(r"около\s+", "~ ", t)
        t = _re.sub(r"не менее\s+", "≥ ", t)
        return _re.sub(r"(?<=\d) (?=\d)", "\u00a0", t).replace("> ", ">\u00a0").replace("~ ", "~\u00a0")

    # ============================ ОБЛОЖКА =====================================
    badge = Paragraph(f'<font name="RU-B" size="9" color="white" backColor="{acol}">  '
                      f'ОБСТАНОВКА: {esc(al["label"])}  </font>',
                      ParagraphStyle("bd", parent=base, leading=16))
    cover = Table([[[
        Paragraph("ПАВОДКОВАЯ ОБСТАНОВКА · СВОДКА НОВОСТЕЙ",
                  ParagraphStyle("f0", parent=base, fontName="RU-B", fontSize=8.5, textColor=C("#9fb3d1"),
                                 leading=12, spaceAfter=6)),
        Paragraph("Сводка о паводковой обстановке по открытым источникам",
                  ParagraphStyle("f1", parent=base, fontName="RU-B", fontSize=21, leading=26,
                                 textColor=colors.white, spaceAfter=10)),
        Paragraph(f"Материалы за период: {per} · сформировано {datetime.now():%d.%m.%Y %H:%M}",
                  ParagraphStyle("f2", parent=base, fontSize=9, textColor=C("#c9d4e6"), spaceAfter=10)),
        badge,
    ]]], colWidths=[W])
    cover.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), C(H.NAVY)),
                               ("LEFTPADDING", (0, 0), (-1, -1), 18), ("RIGHTPADDING", (0, 0), (-1, -1), 18),
                               ("TOPPADDING", (0, 0), (-1, -1), 20), ("BOTTOMPADDING", (0, 0), (-1, -1), 18)]))
    story += [cover, Spacer(1, 10)]

    # --- ключевые показатели (максимум по источникам, не сумма) ---
    items = [(str(d["n_sources"]), "сайтов просканировано", H.BLUE),
             (str(d["n_flood"]), "материалов о паводках", H.AQUA),
             (str(d["n_regions_hit"]), "регионов в сводке", H.ORANGE)]
    for k in KPI_ORDER:
        if k in d["kpi"] and len(items) < 8:
            m = d["kpi"][k]
            items.append((compact(metric_text(k, m)), SHORT_KPI[k], KPI_COLOR.get(k, H.BLUE)))
    story.append(H.kpi(items))
    story.append(Spacer(1, 3))
    story.append(Paragraph("Значения — наибольшие из заявленных источниками по каждому показателю, "
                           "а не сумма: разные сайты нередко пересказывают одни и те же данные.", note))

    story.append(Paragraph("Главное", h2))
    for t in d["headlines"]:
        story.append(Paragraph(esc(t), bullet, bulletText="•"))
    if al["reasons"]:
        story.append(Paragraph(f'Основания оценки «{esc(al["label"].lower())}»: ' + "; ".join(esc(r) for r in al["reasons"]) + ".",
                               ParagraphStyle("rs", parent=note, spaceBefore=4)))

    # --- состав материалов ---
    story.append(Paragraph("Состав материалов", h2))
    comp = [[Paragraph("Тип материала", head), Paragraph("Число", head_c)]]
    for lab, n in (("Оперативные новости о паводках", d["n_news"]), ("Гидрологические бюллетени", d["n_bulletin"]),
                   ("Обзоры и ретроспективы (в текущие данные не входят)", d["n_retro"]),
                   ("Материалы вне темы / не загружены", d["n_off"])):
        comp.append([H.P(lab), Paragraph(str(n), cell_c)])
    story.append(H.grid(comp, [150, 30]))

    # ============================ ГИДРОДАННЫЕ ================================
    if hydro:
        import hydro_pages
        story += hydro_pages.build(hydro, H, cdir)

    # ============================ РЕГИОНЫ =====================================
    regs = d["regions"]
    if regs:
        story += [CondPageBreak(95 * mm), Paragraph("Обстановка по регионам", h1)]
        mx = max([r["metrics"].get("houses", {}).get("value", 0) for r in regs] + [1])
        rows = [[Paragraph("Регион", head), Paragraph("Статус", head_c), Paragraph("Дома", head_c),
                 Paragraph("Участки", head_c), Paragraph("Эвакуир.", head_c), Paragraph("Погибло", head_c),
                 Paragraph("Тренд", head_c), Paragraph("Ист.", head_c)]]
        for r in regs:
            m = r["metrics"]
            lv = r["alert"]
            trend = TREND.get(r["trend"])

            def g(k):
                return Paragraph(esc(compact(metric_text(k, m[k]))) if k in m else "—", H.cell_r)
            rows.append([Paragraph(f"<b>{esc(r['name'])}</b>" + ("<br/><font size='6.5' color='#d93b2b'>режим ЧС</font>"
                                                              if r["emergency"] else ""), cell),
                         Paragraph(f'<font color="{ALERT_COLOR[lv]}">●</font> {esc({3: "опасная", 2: "напряжённая", 1: "наблюдение", 0: "—"}[lv])}', cell_c),
                         g("houses"), g("plots"), g("evacuated"), g("dead"),
                         Paragraph(f'<font color="{trend[1]}">{trend[0]}</font>' if trend else "—", cell_c),
                         Paragraph(", ".join(f"№{i}" for i in r["sources"]), cell_c)])
        story.append(H.grid(rows, [44, 24, 22, 22, 20, 17, 18, 13]))
        story.append(Paragraph("Строка «Россия (в целом)» — данные по стране, не относящиеся к одному региону.", note))

        # столбчатая диаграмма: подтоплено домов
        data = [(r["name"], r["metrics"]["houses"]["value"]) for r in regs if "houses" in r["metrics"]
                and r["name"] != "Россия (в целом)"]
        if data:
            story.append(Paragraph("Подтоплено жилых домов по регионам", h3))
            br = [[Paragraph(esc(n), cell), H.bar(v / max(x for _, x in data), 90, H.BLUE),
                   Paragraph(fmt_metric("houses", v), H.cell_r)] for n, v in data]
            t = Table(br, colWidths=[55 * mm, 95 * mm, 30 * mm])
            t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
            story.append(t)

        # подробности по регионам
        story.append(Paragraph("Что известно по каждому региону", h2))
        for r in regs:
            if r["name"] == "Россия (в целом)":
                continue
            bits = [f"{METRICS[k][0].lower()} — {metric_text(k, m)}" for k, m in r["metrics"].items()
                    if k in SEVERE_KEYS or k in ("settlements", "rescuers", "machinery", "payments", "damage")]
            text = "; ".join(bits) or "числовых данных нет"
            em = f' Режим ЧС {esc(r["emergency"][0]["level"] or "")} характера.' if r["emergency"] else ""
            story.append(KeepTogether([Paragraph(f"<b>{esc(r['name'])}.</b> {esc(text)}.{em}", bullet, bulletText="•")]))

    # ============================ ГИДРОЛОГИЯ ==================================
    if d["bulletin"] or d["levels"]:
        story += [CondPageBreak(80 * mm), Paragraph("Гидрологическая обстановка", h1)]
        if d["bulletin"]:
            story.append(Paragraph("Бюллетень: посты с превышением отметок", h2))
            cnt = d["bulletin_counts"]
            story.append(Paragraph("  ".join(
                f'<font backColor="{STATUS_COLOR.get(k, "#8a8984")}" color="white"> {esc(STATUS_SHORT[k])} {v} </font>'
                for k, v in sorted(cnt.items(), key=lambda kv: -STATUS_SEV.get(kv[0], 0))),
                ParagraphStyle("bc", parent=base, fontSize=9, leading=18)))
            rows = [[Paragraph(x, head) for x in ("Регион", "Река, пост", "Сейчас", "Прогноз")]]
            for b in sorted(d["bulletin"], key=lambda b: -STATUS_SEV.get(b["fact_status"], 0)):
                rows.append([H.P(b["region"] or b["district"] or "—"), H.P(f"{b['river']}, {b['point']}"),
                             Paragraph(f'<font color="{STATUS_COLOR.get(b["fact_status"], "#8a8984")}">●</font> '
                                       f'{esc(STATUS_SHORT.get(b["fact_status"], ""))}', cell),
                             Paragraph(f'<font color="{STATUS_COLOR.get(b["fcst_status"], "#8a8984")}">●</font> '
                                       f'{esc(STATUS_SHORT.get(b["fcst_status"], "—"))}', cell)])
            story.append(H.grid(rows, [50, 62, 34, 34]))
            story.append(Paragraph("ОЯ — опасное явление; НЯ — неблагоприятное явление; пойма — выход воды на пойму.", note))
        if d["levels"]:
            story.append(Paragraph("Уровни воды из новостей", h2))
            rows = [[Paragraph(x, head) for x in ("Река", "Регион", "Уровень, см", "Критич., см", "Превышение")]]
            for lv in sorted(d["levels"], key=lambda x: -x["risk"]):
                col = {3: "#d93b2b", 2: "#eb6834"}.get(lv["risk"], "#1baf7a")
                ex = lv.get("exceed_cm")
                rows.append([H.P(lv["river"] if lv["river"] and lv["river"] != "None" else "—"), H.P(lv["region"] or "—"),
                             Paragraph(f'<font color="{col}">●</font> {lv["level_cm"]:.0f}' if lv["level_cm"] else "—", cell),
                             H.P(f"{lv['crit_cm']:.0f}" if lv["crit_cm"] else "—"),
                             H.P(f"{ex:+.0f} см" if ex is not None else "—")])
            story.append(H.grid(rows, [44, 46, 30, 28, 32]))

    # ============================ ЛЕНТА НОВОСТЕЙ ==============================
    news = sorted([a for a in d["articles"] if a["type"] == "news"],
                  key=lambda a: (a["date"] or "", a["relevance"]), reverse=True)
    if news:
        story += [CondPageBreak(70 * mm), Paragraph("Лента новостей о паводках", h1)]
        for a in news:
            head_row = Paragraph(f'<a href="#site_{a["id"]}" color="{H.BLUE}"><b>{esc(a["title"])}</b></a>',
                                 ParagraphStyle("nt", parent=base, fontSize=10, leading=13))
            meta = (f'{esc(fmt_date(a["date"]))} · {esc(a["domain"])} · релевантность {a["relevance"]}% · '
                    f'{esc(", ".join(a["regions"]) or "регион не определён")}')
            chips = [(f"{METRICS[k][1]}: {metric_text(k, a['metrics'][k])}", 1)
                     for k in KPI_ORDER if k in a["metrics"]][:6]
            parts = [head_row, Paragraph(meta, small)]
            if chips:
                parts.append(H.chips(chips, "#e6f0fb"))
            for hl in a["highlights"][:3]:
                parts.append(Paragraph(esc(hl), ParagraphStyle("hl", parent=base, fontSize=8.5, leading=11.5,
                                                               leftIndent=8, textColor=C(H.INK2))))
            card = Table([[parts]], colWidths=[W])
            card.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), C(H.SURF)),
                                      ("LINEBEFORE", (0, 0), (0, -1), 2.6, C(ALERT_COLOR[a["alert"]])),
                                      ("LEFTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 6),
                                      ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
            story += [KeepTogether([card]), Spacer(1, 5)]

    # ============================ ПРОГНОЗЫ, МЕРЫ ==============================
    def feed(title, rows_):
        if rows_:
            story.append(Paragraph(title, h2))
            for r in rows_[:10]:
                story.append(Paragraph(f'{esc(r["text"])} <font color="{H.MUTED}">[№{r["source"]}'
                                       f'{", " + fmt_date(r["date"]) if r.get("date") else ""}]</font>',
                                       bullet, bulletText="•"))

    if d["forecasts"] or d["measures"] or d["emergency"]:
        story += [CondPageBreak(70 * mm), Paragraph("Прогнозы, меры и режимы ЧС", h1)]
        if d["emergency"]:
            story.append(Paragraph("Режимы чрезвычайной ситуации", h2))
            for e in d["emergency"]:
                story.append(Paragraph(f"<b>{esc(e['region'] or 'регион не определён')}</b>"
                                       + (f" — {esc(e['level'])} характера" if e["level"] else "")
                                       + f' <font color="{H.MUTED}">[№{e["source"]}]</font>', bullet, bulletText="•"))
        feed("Прогнозы и ожидаемая динамика", d["forecasts"])
        feed("Принятые меры и помощь", d["measures"])

    # ============================ ХРОНИКА =====================================
    if d["chronicle"]:
        story += [Paragraph("Хроника прошлых паводков", h1 if not (d["forecasts"] or d["measures"]) else h2),
                  Paragraph("Из обзоров и ретроспектив; в показатели текущей обстановки не входят.", note)]
        rows = [[Paragraph(x, head) for x in ("Год", "Регион", "Последствия")]]
        for c in sorted(d["chronicle"], key=lambda c: -c["year"]):
            bits = "; ".join(f"{METRICS[k][1].lower()}: {metric_text(k, m)}" for k, m in c["metrics"].items())
            rows.append([H.P(str(c["year"])), H.P(c["region"]), H.P(bits or c["text"])])
        story.append(H.grid(rows, [16, 44, 120]))

    story += [PageBreak()]
    return story
