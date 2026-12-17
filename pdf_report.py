# -*- coding: utf-8 -*-
"""
pdf_report.py — формирование PDF-отчёта по результатам web_analyzer.

Структура отчёта:
  1. Обложка: сколько сайтов просканировано, ключевые показатели, главное, оглавление.
  2. Общая статистика: графики по тематикам, фактам, ключевым словам, местам.
  3. Сводная таблица по источникам + самые упоминаемые места, организации, персоны.
  4. Отдельный раздел по каждому сайту (метаданные, показатели, тематика, краткое
     содержание, числовые факты, сущности, ключевые слова, таблицы, ссылки).

"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

# --- палитра (проверенная категориальная палитра + нейтральные «чернила») -----
INK, INK2, MUTED, LINE, SURF = "#0b0b0b", "#52514e", "#8a8984", "#dcdad4", "#f6f5f2"
BLUE, ORANGE, AQUA, YELLOW = "#2a78d6", "#eb6834", "#1baf7a", "#eda100"
NAVY = "#16233b"
TINT = {"blue": "#e6f0fb", "orange": "#fdece5", "aqua": "#e1f5ed", "yellow": "#fdf2d6", "gray": "#ecebe7"}
KIND_COLOR = {"count": BLUE, "measure": ORANGE, "percent": AQUA, "money": YELLOW}
KIND_LABEL = {"count": "Счётные (объекты, люди)", "measure": "Измерения (см, га, °C…)",
              "percent": "Проценты", "money": "Деньги"}
LANGS = {"ru": "русский", "en": "английский", "uk": "украинский", "be": "белорусский", "de": "немецкий"}


# ============================================================================
# Шрифты
# ============================================================================
def find_fonts() -> tuple[Path, Path]:
    dirs: list[Path] = []
    try:
        import matplotlib
        dirs.append(Path(matplotlib.get_data_path()) / "fonts" / "ttf")     # DejaVu идёт с matplotlib
    except ImportError:
        pass
    dirs += [Path(p) for p in ("/usr/share/fonts/truetype/dejavu", "/Library/Fonts",
                               "/System/Library/Fonts/Supplemental", "C:/Windows/Fonts")]
    for d in dirs:
        for reg, bold in (("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"), ("arial.ttf", "arialbd.ttf"),
                          ("Arial.ttf", "Arial Bold.ttf")):
            if (d / reg).is_file() and (d / bold).is_file():
                return d / reg, d / bold
    raise FileNotFoundError("не найден шрифт с кириллицей (DejaVu Sans или Arial)")


# ============================================================================
# Форматирование
# ============================================================================
def esc(x) -> str:
    return escape(str(x))


def fmt_num(v: Optional[float]) -> str:
    if v is None:
        return "—"
    if abs(v - round(v)) < 1e-9:
        return f"{int(round(v)):,}".replace(",", "\u00a0")
    s = f"{v:,.2f}".replace(",", "\u00a0").replace(".", ",")
    return s.rstrip("0").rstrip(",")


def fmt_int(n) -> str:
    return f"{int(n):,}".replace(",", "\u00a0")


def fmt_size(b: int) -> str:
    return f"{b / 1024:.0f} КБ" if b < 1024 * 1024 else f"{b / 1024 / 1024:.1f} МБ"


def clip(s: str, n: int) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def site_label(s: dict, n: int = 32) -> str:
    return clip(f"{s['id']} · {s['domain']}", n)


# ============================================================================
# Сборка PDF
# ============================================================================
def build_pdf(out: Path, sites: list[dict], agg: dict, digest: Optional[dict] = None, hydro: Optional[dict] = None) -> Path:
    from reportlab.graphics.shapes import Drawing, Rect
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (CondPageBreak, Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)

    regular, bold = find_fonts()
    pdfmetrics.registerFont(TTFont("RU", str(regular)))
    pdfmetrics.registerFont(TTFont("RU-B", str(bold)))
    pdfmetrics.registerFontFamily("RU", normal="RU", bold="RU-B", italic="RU", boldItalic="RU-B")

    C = colors.HexColor
    W = 180 * mm
    margin = 15 * mm

    base = ParagraphStyle("base", fontName="RU", fontSize=9, leading=12.5, textColor=C(INK))
    small = ParagraphStyle("small", parent=base, fontSize=7.5, leading=10, textColor=C(INK2))
    cell = ParagraphStyle("cell", parent=base, fontSize=7.8, leading=10)
    cell_r = ParagraphStyle("cell_r", parent=cell, alignment=2)
    cell_c = ParagraphStyle("cell_c", parent=cell, alignment=1)
    head = ParagraphStyle("head", parent=cell, fontName="RU-B", textColor=colors.white)
    head_c = ParagraphStyle("head_c", parent=head, alignment=1)
    h1 = ParagraphStyle("h1", parent=base, fontName="RU-B", fontSize=16, leading=20, spaceBefore=4,
                        spaceAfter=8, keepWithNext=1)
    h2 = ParagraphStyle("h2", parent=base, fontName="RU-B", fontSize=11, leading=14, spaceBefore=10,
                        spaceAfter=4)
    h3 = ParagraphStyle("h3", parent=base, fontName="RU-B", fontSize=8.5, leading=11, textColor=C(INK2),
                        spaceBefore=8, spaceAfter=3)
    bullet = ParagraphStyle("bullet", parent=base, leftIndent=11, bulletIndent=1, spaceAfter=2.5)
    note = ParagraphStyle("note", parent=small, textColor=C(MUTED))

    def P(t, st=cell):
        return Paragraph(esc(t), st)

    def chips(items: list[tuple[str, int]], tint: str) -> Paragraph:
        parts = []
        for name, n in items:
            label = esc(name).replace(" ", "\u00a0") + (f"\u00a0×{n}" if n > 1 else "")
            parts.append(f'<font backColor="{tint}">\u00a0{label}\u00a0</font>')
        return Paragraph("  ".join(parts), ParagraphStyle("chips", parent=base, fontSize=8.3, leading=17))

    def kpi(items: list[tuple[str, str, str]], per_row: int = 4) -> Table:
        rows, styles = [], []
        for i in range(0, len(items), per_row):
            chunk = items[i:i + per_row]
            row = []
            for j, (val, label, color) in enumerate(chunk):
                row.append([Paragraph(f'<font size="19" name="RU-B">{esc(val)}</font>',
                                      ParagraphStyle("kv", parent=base, leading=24)),
                            Paragraph(esc(label), small)])
                styles.append(("LINEABOVE", (j, i // per_row), (j, i // per_row), 2.6, C(color)))
            row += [""] * (per_row - len(chunk))
            rows.append(row)
        t = Table(rows, colWidths=[W / per_row] * per_row)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), C(SURF)),
                               ("INNERGRID", (0, 0), (-1, -1), 5, colors.white),
                               ("BOX", (0, 0), (-1, -1), 0, colors.white),
                               ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                               ("LEFTPADDING", (0, 0), (-1, -1), 9)] + styles))
        return t

    def grid(rows, widths_mm, header=True, zebra=True, extra=None) -> Table:
        t = Table(rows, colWidths=[w * mm for w in widths_mm], repeatRows=1 if header else 0)
        st = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
              ("LINEBELOW", (0, 0), (-1, -1), 0.4, C(LINE)),
              ("TOPPADDING", (0, 0), (-1, -1), 3.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.2),
              ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]
        if header:
            st.append(("BACKGROUND", (0, 0), (-1, 0), C(NAVY)))
        if zebra:
            st.append(("ROWBACKGROUNDS", (0, 1 if header else 0), (-1, -1), [colors.white, C("#fafaf8")]))
        t.setStyle(TableStyle(st + (extra or [])))
        return t

    def bar(frac: float, width_mm: float = 48, color: str = BLUE) -> Drawing:
        w = width_mm * mm
        d = Drawing(w, 9)
        d.add(Rect(0, 1.5, w, 6, fillColor=C("#ebeae6"), strokeColor=None))
        d.add(Rect(0, 1.5, max(w * frac, 1.5), 6, fillColor=C(color), strokeColor=None))
        return d

    def image(path: Path, max_h_mm: float = 150, width=None) -> Image:
        iw, ih = ImageReader(str(path)).getSize()
        w = width or W
        h = w * ih / iw
        if h > max_h_mm * mm:
            w, h = w * max_h_mm * mm / h, max_h_mm * mm
        return Image(str(path), width=w, height=h)

    ok = [s for s in sites if s["ok"]]
    story: list = []
    now = datetime.now()
    has_digest = bool(digest and digest.get("n_flood"))
    from flood_digest import fmt_date
    # ============================ СВОДКА ======================================
    import flood_pages
    from types import SimpleNamespace
    H = SimpleNamespace(W=W, esc=esc, base=base, small=small, cell=cell, cell_r=cell_r, cell_c=cell_c,
                        head=head, head_c=head_c, h1=h1, h2=h2, h3=h3, bullet=bullet, note=note, P=P,
                        chips=chips, kpi=kpi, grid=grid, bar=bar, image=image, NAVY=NAVY, BLUE=BLUE, AQUA=AQUA,
                        ORANGE=ORANGE, INK2=INK2, MUTED=MUTED, SURF=SURF)
    if has_digest:
        story += flood_pages.build(digest, H, hydro, out / "charts")
    else:
        story += [Paragraph("Паводковая обстановка: данные не найдены", h1),
                  Paragraph("Среди просканированных страниц нет материалов о паводках, поэтому гидрологических данных "
                            "(уровни и расходы воды, подъём, осадки, затапливаемые районы и населённые пункты) нет. "
                            "Проверьте адреса источников.", base), Spacer(1, 6)]

    # ============================ ИСТОЧНИКИ ===================================
    story += [Paragraph("Просканированные источники", h1)]
    ok_n = sum(1 for x in sites if x["ok"])
    story.append(Paragraph(f"Просканировано сайтов: <b>{len(sites)}</b>, обработано успешно: <b>{ok_n}</b>"
                           + (f", не удалось загрузить: <b>{len(sites) - ok_n}</b>." if ok_n != len(sites) else "."), base))
    if agg.get("search"):
        story.append(Paragraph("Автоматический поиск: " + esc(agg["search"]), note))
    art = {a["id"]: a for a in (digest or {}).get("articles", [])}
    per = (hydro or {}).get("per_site", {})
    TYPE = {"news": "новость", "bulletin": "бюллетень", "retro": "обзор / ретроспектива", "off": "вне темы"}
    rows = [[Paragraph("№", head_c), Paragraph("Источник", head), Paragraph("Тип", head), Paragraph("Дата", head)] +
            [Paragraph(x, head_c) for x in ("Реки", "Расход", "Осадки", "Нас. пункты")]]
    for x in sites:
        a = art.get(x["id"]) or {}
        c = per.get(x["id"], {})
        obs = c.get("obs", 0)
        rows.append([Paragraph(str(x["id"]), cell_c),
                     Paragraph(f'<a name="site_{x["id"]}"/><font color="{AQUA if x["ok"] else ORANGE}">●</font> <b>{esc(x["domain"])}</b><br/>'
                               f'<font size="7" color="{INK2}">{esc(clip(x["meta"].get("title", "") or x["url"], 80))}</font>'
                               if x["ok"] else f'<a name="site_{x["id"]}"/><font color="{ORANGE}">●</font> <b>{esc(x["domain"])}</b><br/>'
                               f'<font size="7" color="{ORANGE}">ошибка загрузки: {esc(clip(x.get("error") or "", 60))}</font>', cell),
                     P(TYPE.get(a.get("type"), "—")), P(fmt_date(a.get("date") or x["meta"].get("published") or "") or "—"),
                     Paragraph(str(obs or "—"), cell_c), Paragraph(str(c.get("q", 0) or "—"), cell_c),
                     Paragraph(str(c.get("precip", 0) or "—"), cell_c), Paragraph(str(c.get("places", 0) or "—"), cell_c)])
    story.append(grid(rows, [8, 60, 24, 22, 14, 16, 16, 18]))
    story.append(Paragraph("«Реки» — число наблюдений по рекам и пунктам; «Расход» — значений расхода воды (реки и ГЭС); "
                           "«Осадки» — значений осадков и снежного покрова; «Нас. пункты» — населённых пунктов в сводке.", note))

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("RU", 7.5)
        canvas.setFillColor(C(MUTED))
        canvas.drawString(margin, 8 * mm, "Отчёт по анализу веб-источников")
        canvas.drawRightString(A4[0] - margin, 8 * mm, f"стр. {doc.page}")
        canvas.setStrokeColor(C(LINE))
        canvas.line(margin, 12 * mm, A4[0] - margin, 12 * mm)
        canvas.restoreState()

    # перед заголовками секций — перенос страницы только если внизу мало места
    final: list = []
    for fl in story:
        if isinstance(fl, Paragraph) and fl.style.name in ("h2", "h3"):
            final.append(CondPageBreak((30 if fl.style.name == "h2" else 22) * mm))
        final.append(fl)
    story = final

    path = out / "report.pdf"
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=margin,
                            bottomMargin=17 * mm, title="Отчёт по анализу веб-источников",
                            author="web_analyzer", subject="Автоматизированный сбор и анализ данных")
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return path
