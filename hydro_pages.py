# -*- coding: utf-8 -*-
"""hydro_pages.py — страницы PDF «Гидрологические данные» (реки, расходы, ГЭС, осадки, затапливаемые территории)."""
from __future__ import annotations

from pathlib import Path

from flood_digest import fmt_date
from hydro_data import STATUS_LABEL

RISK_COLOR = {3: "#d93b2b", 2: "#eb6834", 1: "#eda100", 0: "#9aa5b1"}
RISK_TXT = {3: "опасно", 2: "внимание", 1: "норма", 0: "—"}
STATUS_COLOR = {"упоминается": "#9aa5b1", "затоплен": "#d93b2b", "отрезан": "#d93b2b", "эвакуация": "#eb6834", "угроза": "#eda100"}


def sr(r) -> str:
    """Короткая запись региона для таблиц: «Волгоградская обл.»."""
    return (r or "—").replace(" область", " обл.").replace("Республика ", "Респ. ").replace(" край", " кр.")


def fnum(v, digits: int = 0, sign: bool = False) -> str:
    if v is None:
        return "—"
    s = f"{v:+,.{digits}f}" if sign else f"{v:,.{digits}f}"
    return s.replace(",", " ").replace(".", ",")


def make_charts(cdir: Path, h: dict) -> dict[str, Path]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    cdir.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "axes.spines.top": False,
                         "axes.spines.right": False, "axes.edgecolor": "#d9d8d3"})
    out: dict[str, Path] = {}
    # --- подъём уровня по рекам ---
    best: dict[str, tuple] = {}
    for o in h["observations"]:
        if o["rise_cm"] is None or o["river"] == "не указана":
            continue
        lab = f"{o['river']}" + (f" — {o['point']}" if o["point"] else "")
        if lab not in best or abs(o["rise_cm"]) > abs(best[lab][1]):
            best[lab] = (lab, o["rise_cm"], o["risk"])
    rows = sorted(best.values(), key=lambda r: -abs(r[1]))[:14]
    if rows:
        rows = sorted(rows, key=lambda r: r[1])
        fig, ax = plt.subplots(figsize=(7.0, 0.3 * len(rows) + 1.0))
        ax.barh([r[0] for r in rows], [r[1] for r in rows],
                color=[("#1baf7a" if r[1] < 0 else RISK_COLOR[max(r[2], 1)] if r[2] > 1 else "#2a78d6") for r in rows], height=0.62)
        for i, r in enumerate(rows):
            ax.text(r[1] + (3 if r[1] >= 0 else -3), i, fnum(r[1], 0, True), va="center", ha="left" if r[1] >= 0 else "right", fontsize=8)
        ax.axvline(0, color="#8a8984", lw=0.8)
        ax.set_xlabel("изменение уровня воды, см (период — по источнику)", fontsize=8.5)
        ax.xaxis.grid(True, color="#ebeae6")
        ax.set_axisbelow(True)
        ax.tick_params(axis="y", length=0)
        fig.tight_layout()
        out["rise"] = cdir / "hydro_rise.png"
        fig.savefig(out["rise"], dpi=170)
        plt.close(fig)
    # --- расходы воды (малые и средние реки, ГЭС не входят) ---
    qd: dict[str, float] = {}
    for o in h["observations"]:
        if o["discharge"] is not None and o["river"] != "не указана":
            lab = f"{o['river']}" + (f" — {o['point']}" if o["point"] else "")
            qd[lab] = max(qd.get(lab, 0), o["discharge"])
    q = sorted(qd.items(), key=lambda r: -r[1])[:14]
    if q:
        q = sorted(q, key=lambda r: r[1])
        fig, ax = plt.subplots(figsize=(7.0, 0.3 * len(q) + 1.0))
        ax.barh([r[0] for r in q], [r[1] for r in q], color="#1baf7a", height=0.62)
        for i, r in enumerate(q):
            ax.text(r[1], i, " " + fnum(r[1], 1 if r[1] < 100 and not float(r[1]).is_integer() else 0), va="center", fontsize=8)
        if max(r[1] for r in q) / max(min(r[1] for r in q), 1) > 40:
            ax.set_xscale("log")
        ax.set_xlabel("расход воды, м³/с" + (" (логарифмическая шкала)" if ax.get_xscale() == "log" else ""), fontsize=8.5)
        ax.xaxis.grid(True, color="#ebeae6")
        ax.set_axisbelow(True)
        ax.tick_params(axis="y", length=0)
        fig.tight_layout()
        out["discharge"] = cdir / "hydro_discharge.png"
        fig.savefig(out["discharge"], dpi=170)
        plt.close(fig)
    # --- график сброса через ГЭС ---
    from datetime import datetime
    series: dict[str, list] = {}
    for x in h["hpp"]:
        if x["date"] and x["kind"] not in ("норма", "приток"):
            series.setdefault(x["object"], []).append((datetime.strptime(x["date"], "%Y-%m-%d"), x["value"]))
    series = {k: sorted(v) for k, v in series.items() if len({d for d, _ in v}) >= 2}
    if series:
        fig, ax = plt.subplots(figsize=(7.0, 2.9))
        for (name, pts), col in zip(series.items(), ("#2a78d6", "#eb6834", "#1baf7a", "#eda100")):
            ax.plot([d for d, _ in pts], [v for _, v in pts], marker="o", ms=4, lw=2, color=col, label=name)
            ax.annotate(fnum(pts[-1][1]), (pts[-1][0], pts[-1][1]), textcoords="offset points", xytext=(5, 4), fontsize=8, color=col)
        ax.set_ylabel("м³/с", fontsize=8.5)
        ax.yaxis.grid(True, color="#ebeae6")
        ax.set_axisbelow(True)
        ax.legend(frameon=False, fontsize=8, loc="best")
        fig.autofmt_xdate(rotation=0, ha="center")
        import matplotlib.dates as mdates
        ax.xaxis.set_major_locator(mdates.DayLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m"))
        fig.tight_layout()
        out["hpp"] = cdir / "hydro_hpp.png"
        fig.savefig(out["hpp"], dpi=170)
        plt.close(fig)
    return out


def build(h: dict, H, cdir: Path) -> list:
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import CondPageBreak, KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

    esc, cell, cell_c, cell_r, head, head_c = H.esc, H.cell, H.cell_c, H.cell_r, H.head, H.head_c
    h1, h2, h3, note, bullet = H.h1, H.h2, H.h3, H.note, H.bullet
    k = h["kpi"]
    story: list = []
    if not (k["n_obs"] or h["hpp"] or h["precip"] or h["places"]):
        return story
    charts = make_charts(cdir, h)

    story += [CondPageBreak(90 * mm), Paragraph("Гидрологические данные", h1)]
    # ---- показатели ----
    items = [(str(k["n_rivers"]), "рек и водотоков", H.BLUE),
             (f"{k['n_level']}", "значений уровня воды", H.BLUE),
             (fnum(k["max_rise"], 0, True) + " см" if k["max_rise"] is not None else "—", "наибольший подъём", H.ORANGE),
             (fnum(k["max_discharge"]) + " м³/с" if k["max_discharge"] is not None else "—", "наибольший расход воды", H.AQUA)]
    items += [(f"{k['n_small_q']} из {k['n_small']}", "малых/средних рек с расходом воды", H.AQUA),
              (str(k["n_hpp"]), "ГЭС и гидроузлов со сбросом", H.BLUE),
              (fnum(k["max_precip"]) + " мм" if k["max_precip"] is not None else "—", "наибольшие осадки", H.BLUE),
              (f"{k['n_places']}", "населённых пунктов в сводке", H.ORANGE)]
    story += [H.kpi(items), Spacer(1, 3),
              Paragraph("Значения из разных источников не суммируются: наблюдения по одной реке, пункту и дате объединяются.", note)]

    # ---- реки и пункты ----
    obs = h["observations"]
    if obs:
        story.append(Paragraph("Уровни, подъём и расходы воды по рекам", h2))
        rows = [[Paragraph(x, head) for x in ("Река", "Пункт", "Регион", "Дата")] +
                [Paragraph(x, head_c) for x in ("Уровень", "Подъём", "Расход", "Крит.", "Оценка")] +
                [Paragraph("№", head_c)]]
        for o in obs[:60]:
            r = o["risk"]
            nm = esc(o["river"].replace(" область", " обл."))
            rows.append([Paragraph(f"<b>{nm}</b>", cell), H.P(o["point"] or "—"), H.P(sr(o["region"])),
                         H.P(fmt_date(o["date"]) if o["date"] else "—"),
                         Paragraph(fnum(o["level_cm"]), cell_r),
                         Paragraph(fnum(o["rise_cm"], 0, True), cell_r),
                         Paragraph(fnum(o["discharge"], 1 if o["discharge"] is not None and o["discharge"] < 100 and not float(o["discharge"]).is_integer() else 0), cell_r),
                         Paragraph(fnum(o["crit_cm"]), cell_r),
                         Paragraph(f'<font color="{RISK_COLOR[r]}">●</font> {RISK_TXT[r]}', cell_c),
                         Paragraph(", ".join(f"№{i}" for i in o["sources"]), cell_c)])
        story.append(H.grid(rows, [24, 18, 25, 19, 15, 15, 15, 12, 19, 8]))
        story.append(Paragraph("Оценка: «опасно» — уровень достиг критической отметки, превышение или подъём 100 см и более за сутки; "
                               "«внимание» — до критической отметки менее 30 см либо подъём 30 см и более; «норма» — ниже отметок. Уровень, подъём и критическая отметка — в см, расход — в м³/с. "
                               "Пустое значение (—) означает, что источник его не приводит.", note))
    if "rise" in charts:
        story.append(KeepTogether([Paragraph("Подъём уровня воды", h3), H.image(charts["rise"], 105)]))

    # ---- малые реки ----
    small = [g for g in h["small_rivers"]]
    if small:
        story.append(CondPageBreak(60 * mm))
        story.append(Paragraph("Малые и средние реки", h2))
        story.append(Paragraph(f"Расход воды на малых реках найден по {k['n_small_q']} из {k['n_small']} рек и групп рек. "
                               "Там, где он не указан, в таблице стоит прочерк — такие данные чаще всего публикуются только в "
                               "официальных гидрологических бюллетенях или на постах.", note))
        rows = [[Paragraph(x, head) for x in ("Река / группа рек", "Регион", "Пункты")] +
                [Paragraph(x, head_c) for x in ("Уровень, см", "Подъём, см", "Расход, м³/с")]]
        for g in small[:40]:
            rows.append([Paragraph(f"<b>{esc(g['river'])}</b>", cell), H.P("; ".join(sr(x) for x in g["regions"][:2]) or "—"),
                         H.P("; ".join(g["points"][:3]) or "—"), Paragraph(fnum(g["max_level"]), cell_r),
                         Paragraph(fnum(g["max_rise"], 0, True), cell_r), Paragraph(fnum(g["max_discharge"], 1), cell_r)])
        story.append(H.grid(rows, [34, 34, 38, 22, 22, 24]))
    if "discharge" in charts:
        story.append(KeepTogether([Paragraph("Расход воды по постам и рекам", h3), H.image(charts["discharge"], 100)]))

    # ---- ГЭС ----
    if h["hpp"]:
        story.append(CondPageBreak(70 * mm))
        story.append(Paragraph("Сброс воды через ГЭС и гидроузлы", h2))
        if "hpp" in charts:
            story.append(H.image(charts["hpp"], 70))
        rows = [[Paragraph(x, head) for x in ("Объект", "Показатель", "Дата")] + [Paragraph(x, head_c) for x in ("Значение, м³/с", "Регион")]]
        for x in h["hpp"][:50]:
            rows.append([Paragraph(f"<b>{esc(x['object'])}</b>", cell), H.P(x["kind"]), H.P(fmt_date(x["date"]) if x["date"] else "—"),
                         Paragraph((x["qual"] + " " if x["qual"] else "") + fnum(x["value"]), cell_r), Paragraph(esc(sr(x["region"])), cell_c)])
        story.append(H.grid(rows, [52, 34, 24, 34, 28]))
        story.append(Paragraph("Графики сброса обычно публикуются Росводресурсами и операторами ГЭС; программа читает их из таблиц страницы "
                               "(колонки «Дата» и «Сброс/Попуск/Расход») и из текста новостей.", note))

    # ---- осадки ----
    if h["precip"]:
        story.append(CondPageBreak(55 * mm))
        story.append(Paragraph("Осадки и снежный покров", h2))
        rows = [[Paragraph(x, head) for x in ("Показатель", "Регион / район", "Период", "Дата")] + [Paragraph(x, head_c) for x in ("Значение", "% нормы")]]
        for p in h["precip"][:40]:
            unit = {"осадки": " мм", "снегозапас, мм": " мм", "высота снега, см": " см"}.get(p["kind"], "")
            val = fnum(p["value"], 1 if p["value"] < 20 and not float(p["value"]).is_integer() else 0)
            if p.get("min") is not None:
                val = f"{fnum(p['min'])}–{val}"
            rows.append([Paragraph(f"<b>{esc(p['kind'])}</b>", cell), H.P(", ".join(x for x in (sr(p["region"]) if p["region"] else "", p["district"]) if x) or "—"),
                         H.P(p["period"] or "—"), H.P(fmt_date(p["date"]) if p["date"] else "—"),
                         Paragraph(val + unit, cell_r), Paragraph(fnum(p["pct_norm"]), cell_r)])
        story.append(H.grid(rows, [34, 54, 36, 20, 22, 14]))

    # ---- территории ----
    if h["places"] or h["districts"]:
        story.append(CondPageBreak(70 * mm))
        story.append(Paragraph("Затапливаемые районы и населённые пункты", h2))
        if h["districts"]:
            rows = [[Paragraph(x, head) for x in ("Район", "Регион", "Статус", "Населённые пункты")]]
            for d in h["districts"][:40]:
                st = d["status"]
                rows.append([Paragraph(f"<b>{esc(d['district'])}</b>", cell), H.P(sr(d["region"])),
                             Paragraph(f'<font color="{STATUS_COLOR[st]}">●</font> {esc(STATUS_LABEL[st])}', cell),
                             H.P(", ".join(d["places"]) or "названия в тексте не указаны")])
            story.append(H.grid(rows, [34, 34, 38, 74]))
        if h["places"]:
            story.append(Paragraph("Населённые пункты", h3))
            rows = [[Paragraph(x, head) for x in ("Населённый пункт", "Тип", "Статус", "Район", "Регион", "№")]]
            for p in h["places"][:80]:
                st = p["status"]
                rows.append([Paragraph(f"<b>{esc(p['name'])}</b>", cell), H.P(p["type"]),
                             Paragraph(f'<font color="{STATUS_COLOR[st]}">●</font> {esc(STATUS_LABEL[st])}', cell),
                             H.P(p["district"] or "—"), H.P(sr(p["region"])), Paragraph(", ".join(f"№{i}" for i in p["sources"]), cell_c)])
            story.append(H.grid(rows, [34, 20, 44, 34, 34, 12]))
    story.append(PageBreak())
    return story
