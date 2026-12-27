"""Composition A4 du dossier de crédit à partir des données accessibles au lecteur."""
from __future__ import annotations

import io
import re
from xml.sax.saxutils import escape

from reportlab.lib.colors import Color, HexColor, white
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import (
    BaseDocTemplate, CondPageBreak, Frame, KeepTogether, PageBreak, PageTemplate, Paragraph,
    Spacer, Table, TableStyle,
)
from reportlab.platypus.tableofcontents import TableOfContents


MARGIN = 17 * mm
WIDTH = A4[0] - 2 * MARGIN
INK = HexColor("#17232D")
MUTED = HexColor("#485866")
RULE = HexColor("#D7DFE3")
NUMBER = re.compile(r"^[+−-]?\d[\d\s.,]*(?:[%×x]|[A-Z]{3}|jours?|mois)?$")


def _mix(first, second, weight):
    return Color(*(a * (1 - weight) + b * weight for a, b in zip(first.rgb(), second.rgb())))


def _luminance(color):
    rgb = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in color.rgb()]
    return sum(a * b for a, b in zip(rgb, (0.2126, 0.7152, 0.0722)))


def _clean(value):
    return "" if value is None else str(value).strip()


def _markup(value):
    return escape(_clean(value) or "—").replace("\r\n", "\n").replace("\n", "<br/>")


def _present(value):
    return _clean(value) not in ("", "—")


def _short(value, limit):
    text = " ".join(_clean(value).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _fit_line(value, font, size, available):
    text = _clean(value).replace("\n", " ")
    if stringWidth(text, font, size) <= available:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if stringWidth(text[:mid] + "…", font, size) <= available:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + "…"


class DossierDocument(BaseDocTemplate):
    def afterFlowable(self, flowable):
        mark = getattr(flowable, "dossier_bookmark", None)
        if mark:
            key, title, level = mark
            self.canv.bookmarkHorizontalAbsolute(key, self.frame._y + flowable.height)
            self.canv.addOutlineEntry(title, key, level=level)
            if level == 0:
                self.current_chapter = title
                if key != "synthese":
                    self.notify("TOCEntry", (0, escape(title), self.page, key))


class DossierLayout:
    def __init__(self, data, brand, regular, bold):
        self.data = data
        self.regular, self.bold = regular, bold
        self.primary = HexColor(brand["primary"])
        self.secondary = HexColor(brand["secondary"])
        self.accent = HexColor(brand["accent"])
        self.wash = _mix(white, self.primary, 0.075)
        self.dark = _mix(self.secondary, INK, 0.58)
        self.hero_text = white if _luminance(self.primary) < 0.18 else HexColor("#080D11")
        self.logo = ImageReader(io.BytesIO(data["logo"])) if data.get("logo") else None
        self.story = []
        self.styles = {}
        for name, face, size, leading, color in (
            ("title", bold, 26, 30, self.hero_text), ("hero", regular, 14, 18, self.hero_text),
            ("overline", bold, 8, 11, self.hero_text), ("chapter", bold, 19, 23, INK),
            ("section", bold, 11.5, 15, self.dark), ("body", regular, 10, 14, INK),
            ("label", bold, 8.5, 11.5, self.dark), ("key", bold, 13, 16, INK),
            ("caption", regular, 8.5, 12, MUTED), ("cell", regular, 8.6, 11.5, INK),
            ("header", bold, 8.2, 10.6, white), ("control", bold, 8.4, 11.5, INK),
        ):
            self.styles[name] = ParagraphStyle(name, fontName=face, fontSize=size, leading=leading,
                                               textColor=color, splitLongWords=True, allowWidows=0)
        self.styles["section"].spaceBefore = 9
        self.styles["section"].spaceAfter = 4
        self.styles["chapter"].spaceAfter = 7
        self.styles["chapter"].keepWithNext = 1
        self.styles["number"] = ParagraphStyle("number", parent=self.styles["cell"], alignment=TA_RIGHT)
        self.styles["numeric_header"] = ParagraphStyle("numeric_header", parent=self.styles["header"], alignment=TA_RIGHT)

    def p(self, value, style="body"):
        return Paragraph(_markup(value), self.styles[style])

    def chapter(self, anchor, title):
        self.story.append(CondPageBreak(48 * mm))
        heading = self.p(title, "chapter")
        heading.dossier_bookmark = (anchor, title, 0)
        self.story.append(heading)

    def section(self, title):
        self.story.append(CondPageBreak(28 * mm))
        self.story.append(self.p(title, "section"))

    def note(self, text):
        if _present(text):
            self.story.append(self.p(text, "caption"))

    def table(self, rows, widths, commands, repeat=0, after=4):
        total = sum(widths)
        t = Table(rows, colWidths=[WIDTH * n / total for n in widths],
                  repeatRows=repeat, splitByRow=1, splitInRow=1, hAlign="LEFT", spaceAfter=after)
        t.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4), *commands,
        ]))
        self.story.append(t)

    def pairs(self, rows, title=None):
        rows = [(k, v) for k, v in rows if _present(v)]
        if not rows:
            return
        cells = [[self.p(k, "label"), self.p(v, "number" if NUMBER.fullmatch(_clean(v)) else "cell")]
                 for k, v in rows]
        first = int(bool(title))
        rules = [("BACKGROUND", (0, first), (0, -1), self.wash),
                 ("LINEBELOW", (0, first), (-1, -1), 0.35, RULE)]
        if title:
            cells.insert(0, [self.p(title, "section"), ""])
            rules += [("SPAN", (0, 0), (-1, 0)), ("LEFTPADDING", (0, 0), (-1, 0), 0),
                      ("TOPPADDING", (0, 0), (-1, 0), 8)]
        self.table(cells, [37, 63], rules, repeat=first)

    def grid(self, title, headers, rows, widths):
        if not rows:
            return
        if title:
            self.section(title)
        numeric = set()
        for col in range(len(headers)):
            values = [_clean(row[col]) for row in rows if _present(row[col])]
            if values and all(NUMBER.fullmatch(v) for v in values):
                numeric.add(col)
        cells = [[self.p(h, "numeric_header" if i in numeric else "header") for i, h in enumerate(headers)]]
        attention = []
        for pos, row in enumerate(rows, start=1):
            rendered = [self.p(v, "number" if i in numeric else "cell") for i, v in enumerate(row)]
            if headers[-1] == "Contrôle" and row[-1] == "Alerte":
                rendered[-1] = self.p(row[-1], "control")
                attention.append(("BACKGROUND", (-1, pos), (-1, pos), _mix(white, self.accent, 0.26)))
            cells.append(rendered)
        self.table(cells, widths, [
            ("BACKGROUND", (0, 0), (-1, 0), self.dark),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [white, self.wash]),
            ("LINEBELOW", (0, 1), (-1, -1), 0.3, RULE),
            ("LEFTPADDING", (0, 0), (-1, -1), 4.5), ("RIGHTPADDING", (0, 0), (-1, -1), 4.5), *attention,
        ], repeat=1)

    def indicators(self, items):
        if not items:
            return
        for start in range(0, len(items), 3):
            group = items[start:start + 3]
            cells = [[self.p(label, "label"), Spacer(1, 3), self.p(value, "key")] for label, value in group]
            self.table([cells], [1] * len(group), [
                ("BACKGROUND", (0, 0), (-1, 0), self.wash),
                ("LINEABOVE", (0, 0), (-1, 0), 1.2, self.secondary),
                ("INNERGRID", (0, 0), (-1, 0), 1, white),
                ("TOPPADDING", (0, 0), (-1, 0), 8), ("BOTTOMPADDING", (0, 0), (-1, 0), 9),
            ])

    def summary(self):
        d = self.data
        milestones, terms = dict(d["milestones"]), dict(d["terms"])
        hero = [self.p(d["reference"], "overline"), Spacer(1, 5), self.p("Dossier de crédit", "title"),
                Spacer(1, 4), self.p(d["client_name"], "hero")]
        self.table([[hero]], [1], [
            ("BACKGROUND", (0, 0), (-1, -1), self.primary),
            ("LINEBEFORE", (0, 0), (0, -1), 4, self.accent),
            ("LEFTPADDING", (0, 0), (-1, -1), 16), ("TOPPADDING", (0, 0), (-1, -1), 13),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 15),
        ], after=12)
        self.chapter("synthese", "Synthèse du dossier")
        amounts = ("Montant demandé", "Montant proposé", "Montant accordé")
        self.indicators([(key, terms.get(key, "Non renseigné")) for key in amounts])
        self.pairs([("Statut du dossier", d["status"]), ("Produit", d["product_label"]),
                    ("Agence", d["agency_label"]), ("Durée et périodicité", " · ".join(
                        terms[k] for k in ("Durée", "Périodicité") if _present(terms.get(k)))),
                    ("Objet du financement", _short(terms.get("Détails de la demande"), 220)
                     or terms.get("Objet du financement")), ("Date de décision", milestones.get("Décision"))])
        if d.get("financial_visible", True):
            self.section("Avis financier de référence")
            ref = next((a for a in d["analyses"] if a.get("is_reference")), None)
            if ref:
                self.pairs([("Parcours", ref.get("profile")), ("Analyse du", ref.get("date")),
                            ("Recommandation de l’analyste", ref.get("recommendation") or "Non renseignée"),
                            *(ref.get("highlights") or [])[:2]])
            else:
                self.note("Aucune analyse financière finalisée." if d["analyses"] else "Aucune analyse financière enregistrée.")
        self.section("Sommaire")
        toc_style = ParagraphStyle("sommaire", parent=self.styles["body"], fontSize=10, leading=14,
                                   textColor=self.dark)
        self.story.append(TableOfContents(levelStyles=[toc_style], dotsMinLevel=0, tableStyle=TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ])))
        self.story.append(Spacer(1, 7))
        self.note(f"Édité le {d['generated_at']}")

    def financial(self):
        d = self.data
        if not d["analyses"]:
            self.note("Aucune analyse financière enregistrée pour ce dossier.")
        for index, a in enumerate(d["analyses"]):
            state = "Analyse de référence" if a["is_reference"] else ("Brouillon" if a["is_draft"] else "Autre analyse finalisée")
            title = f"{state} · {a['date']}"
            heading = self.p(title, "section")
            heading.dossier_bookmark = (f"analyse-{index + 1}", title, 1)
            self.story.append(CondPageBreak(35 * mm))
            self.story.append(heading)
            self.pairs([("Parcours", a["profile"]), ("Analyste", a["author"]),
                        ("Recommandation de l’analyste", a["recommendation"])])
            self.indicators(a.get("highlights") or [])
            for block in a["sections"]:
                if any(_present(v) for _, v in block.get("rows", [])):
                    self.pairs(block["rows"], block["title"])
                elif block.get("tables"):
                    self.section(block["title"])
                for t in block.get("tables", []):
                    self.grid(t["title"], t["headers"], t["rows"], t["widths"])
            for t in a["tables"]:
                self.grid(t["title"], t["headers"], t["rows"], t["widths"])

    def borrower(self):
        d, blocks = self.data, self.data["profile_blocks"]
        self.pairs(d["client_rows"], "Identification du client")
        self.pairs(blocks["applicant"], "Profil du demandeur")
        self.pairs(blocks["compliance"], "Conformité et bénéficiaire effectif")
        self.pairs(blocks["activity"], "Activité exercée")
        self.pairs([("Occupation des locaux", blocks["premises"])])
        self.pairs(d["terms"], "Conditions du crédit")
        self.pairs(blocks["financing"], "Plan de financement")
        self.pairs(d["fees"], "Frais complémentaires")
        self.pairs(blocks["special"], "Conditions particulières")
        self.pairs(blocks["banking"], "Comptes hors institution")
        self.pairs(d["loan_rows"], "Mise en place du prêt")
        self.pairs(d["cbs_rows"], "Références CBS")
        self.grid("Visites terrain", ["Date", "Auteur", "Lieu", "Personne", "Conclusion", "Compte rendu"],
                  d["visits"], [14, 15, 15, 13, 15, 28])

    def collateral(self):
        d = self.data
        self.grid("Garanties du dossier", ["Référence", "Type", "Statut", "Valeur", "Propriétaire", "Description"],
                  d["guarantees"], [15, 17, 13, 16, 16, 23])
        self.grid("Valeur retenue des garanties", ["Référence", "Valeur estimée", "Décote", "Créances prioritaires",
                  "Frais de réalisation", "Valeur retenue", "Observation"], d["valuations"], [14, 14, 9, 15, 15, 14, 19])
        self.grid("Cautions", ["Caution", "Montant engagé", "Statut", "Engagements actifs cumulés", "Plafond disponible"],
                  d["sureties"], [24, 19, 15, 23, 19])
        if d.get("collateral_visible", True) and not (d["guarantees"] or d["sureties"]):
            self.note("Aucune garantie ou caution à présenter dans cet export.")
        e = d["exposure"]
        if e is not None:
            from .dossier_pdf import _money

            self.section("Engagements consolidés")
            self.pairs([("Total client", _money(e.get("client_total"), e.get("currency"))),
                        ("Total du groupe lié", _money(e.get("group_total"), e.get("currency")))])
            self.grid(None, ["Membre", "Externe", "En circuit", "Total", "Observations"], e["rows"], [24, 17, 17, 17, 25])
            for failure in e.get("failures", []):
                self.note(failure)
            self.note(e.get("note"))

    def decisions(self):
        d, documents = self.data, self.data["documents"]
        self.pairs(d["milestones"], "Jalons du dossier")
        if d.get("workflow_visible", True):
            if not d["decisions"]:
                self.note("Aucune étape d’approbation enregistrée.")
            self.grid("Circuit d’approbation", ["Étape", "Statut", "Avis", "Acteur", "Date", "Commentaire"],
                      d["decisions"], [18, 13, 14, 17, 14, 24])
        self.grid("Réserves et conditions", ["Statut et stade", "Réserve et justificatifs", "Suivi"],
                  d["conditions"], [23, 48, 29])
        if documents["has_checklist"]:
            if documents["missing"]:
                self.grid("Pièces à réunir", ["Pièce attendue", "État"], documents["missing"], [68, 32])
            else:
                self.note("Toutes les pièces de la liste de contrôle sont jointes.")
        self.grid("Pièces jointes", ["Libellé", "Nature", "Nom du fichier"], documents["files"], [40, 18, 42])
        self.grid("Contrats", ["Contrat", "Statut", "Généré le", "Par", "Signé le"],
                  d["contracts"], [29, 18, 17, 19, 17])
        self.grid("Historique du dossier", ["Date", "Événement", "Acteur", "Détail"], d["history"], [19, 24, 21, 36])

    def schedule(self):
        schedule = self.data["schedule"]
        self.note(schedule["note"])
        self.grid(None, ["N°", "Échéance", "Capital", "Intérêts", "Épargne", "Total", schedule["last"]],
                  schedule["rows"], [5, 14, 17, 14, 15, 18, 17])

    def paint(self, canvas, doc):
        w, h = A4
        d = self.data
        canvas.saveState()
        x = MARGIN
        if self.logo:
            iw, ih = self.logo.getSize()
            scale = min(30 * mm / iw, 11 * mm / ih)
            canvas.drawImage(self.logo, x, h - 13 * mm - ih * scale / 2,
                             width=iw * scale, height=ih * scale, mask="auto")
            x += iw * scale + 4 * mm
        canvas.setFont(self.bold, 10)
        canvas.setFillColor(self.dark)
        canvas.drawString(x, h - 12 * mm, _fit_line(d["filiale"], self.bold, 10, w - MARGIN - x - 51 * mm))
        canvas.setFont(self.regular, 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(x, h - 16 * mm, _fit_line(d.get("filiale_meta") or "Crédit",
                          self.regular, 8, w - MARGIN - x - 48 * mm))
        canvas.drawRightString(w - MARGIN, h - 12 * mm, _fit_line(d["reference"], self.regular, 8, 48 * mm))
        canvas.setStrokeColor(RULE)
        canvas.line(MARGIN, h - 21 * mm, w - MARGIN, h - 21 * mm)
        canvas.setStrokeColor(self.accent)
        canvas.setLineWidth(2)
        canvas.line(MARGIN, h - 21 * mm, MARGIN + 18 * mm, h - 21 * mm)
        canvas.setStrokeColor(RULE)
        canvas.setLineWidth(0.55)
        canvas.line(MARGIN, 14 * mm, w - MARGIN, 14 * mm)
        canvas.setFont(self.regular, 7.6)
        canvas.drawString(MARGIN, 9 * mm, "Confidentiel  ·  Usage interne")
        canvas.drawRightString(w - MARGIN, 9 * mm, f"Page {doc.page}")
        canvas.restoreState()

    def footer_chapter(self, canvas, doc):
        if doc.page > 1:
            canvas.saveState()
            canvas.setFont(self.regular, 7.6)
            canvas.setFillColor(MUTED)
            canvas.drawCentredString(A4[0] / 2, 9 * mm, getattr(doc, "current_chapter", ""))
            canvas.restoreState()

    def build(self):
        d = self.data
        chapters = []
        if d.get("financial_visible", True):
            chapters.append(("analyse", "Analyse financière", self.financial))
        chapters.append(("emprunteur", "Emprunteur et financement", self.borrower))
        if d.get("collateral_visible", True) or d["exposure"] is not None:
            chapters.append(("garanties", "Garanties et engagements", self.collateral))
        chapters.append(("decisions", "Décisions et pièces", self.decisions))
        if d["schedule"]["rows"] or d["schedule"]["note"]:
            chapters.append(("echeancier", d["schedule"]["title"], self.schedule))
        self.summary()
        self.story.append(PageBreak())
        for key, title, add_content in chapters:
            start = len(self.story)
            self.chapter(key, title)
            add_content()
            # Un échéancier court se lit sur une seule page. Les échéanciers plus
            # longs restent fractionnables avec leurs en-têtes répétés.
            if key == "echeancier" and len(d["schedule"]["rows"]) <= 15:
                self.story[start:] = [KeepTogether(self.story[start + 1:])]
            self.story.append(Spacer(1, 10))
        stream = io.BytesIO()
        doc = DossierDocument(stream, pagesize=A4, title=f"Dossier de crédit · {d['reference']}",
                              author=d["filiale"], subject=d["client_name"])
        bottom, top = 19 * mm, A4[1] - 27 * mm
        frame = Frame(MARGIN, bottom, WIDTH, top - bottom, leftPadding=0, rightPadding=0,
                      bottomPadding=0, topPadding=0)
        doc.addPageTemplates([PageTemplate("dossier", [frame], onPage=self.paint, onPageEnd=self.footer_chapter)])
        doc.multiBuild(self.story)
        return stream.getvalue()


def render_dossier(data, brand, regular, bold):
    return DossierLayout(data, brand, regular, bold).build()
