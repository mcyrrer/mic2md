"""An export as a Word file. Imported only when one is asked for, since python-docx is heavy.

Built from the Markdown parser's tokens, not from HTML, so the only things that can point out of the
document are the links added in ``_Writer._link``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from io import BytesIO
from urllib.parse import urlsplit

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from markdown_it.token import Token

from mic2md.server import markdown
from mic2md.server.export import Document, TextLine, clock

_CODE_FONT = "Courier New"
_ALIGN = {"ta-center": WD_ALIGN_PARAGRAPH.CENTER, "ta-right": WD_ALIGN_PARAGRAPH.RIGHT}
_MAX_LEVEL = 8  # Word has nine list levels
# Characters that XML can't hold.
_NOT_XML = re.compile("[^\t\n\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_URI = re.compile(r"\A(?:[!#$&-;=?-Z\[\]_a-z~]|%[0-9A-Fa-f]{2})+\Z")
_HOST = re.compile(r"\A(?:[a-z0-9._~-]+|[0-9a-f:.]+)\Z")  # the second is IPv6, checked by urlsplit
_MAX_PARAGRAPHS = 20_000  # days of speech; Word, too, is slow with more. The rest is run together
_MAX_URL = 2000  # Word refuses to open a file with longer ones


def _xml_text(text: str) -> str:
    return _NOT_XML.sub("", text)


def safe_url(url: str) -> str | None:
    """The address if it may be a link in the document: http(s) and mailto, and well formed, since
    one odd address makes Word call the whole file damaged."""
    if len(url) > _MAX_URL or not _URI.match(url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme in ("http", "https"):
            ok = bool(parts.hostname and _HOST.match(parts.hostname))
        else:
            ok = parts.scheme == "mailto"
        _ = parts.port  # raises ValueError if it isn't a number
    except ValueError:
        return None
    return url if ok else None


def _element(tag: str, **attributes: object) -> OxmlElement:
    element = OxmlElement(f"w:{tag}")
    for name, value in attributes.items():
        element.set(qn(f"w:{name}"), str(value))
    return element


class _Lists:
    """List numbering. Word's own list styles go on counting from one list to the next."""

    def __init__(self, document: docx.document.Document) -> None:
        self._root = document.part.numbering_part.element
        self._bullets = self._define("bullet")
        self._numbers = self._define("decimal")
        used = [int(e.get(qn("w:numId"))) for e in self._root.findall(qn("w:num"))]
        self._last = max(used, default=0)

    def _define(self, kind: str) -> int:
        used = [int(e.get(qn("w:abstractNumId"))) for e in self._root.findall(qn("w:abstractNum"))]
        number = max(used, default=-1) + 1
        definition = _element("abstractNum", abstractNumId=number)
        definition.append(_element("multiLevelType", val="hybridMultilevel"))
        for level in range(_MAX_LEVEL + 1):
            shape = _element("lvl", ilvl=level)
            shape.append(_element("start", val=1))
            shape.append(_element("numFmt", val=kind))
            text = "•◦▪"[level % 3] if kind == "bullet" else f"%{level + 1}."
            shape.append(_element("lvlText", val=text))
            shape.append(_element("lvlJc", val="left"))
            properties = _element("pPr")
            properties.append(_element("ind", left=_indent(level + 1), hanging=360))
            shape.append(properties)
            definition.append(shape)
        # The schema wants every definition before the first list.
        first = self._root.find(qn("w:num"))
        if first is None:
            self._root.append(definition)
        else:
            first.addprevious(definition)
        return number

    def new(self, ordered: bool, level: int, start: int) -> int:
        """A list that starts counting at ``start``."""
        self._last += 1
        item = _element("num", numId=self._last)
        item.append(_element("abstractNumId", val=self._numbers if ordered else self._bullets))
        if ordered:
            override = _element("lvlOverride", ilvl=level)
            override.append(_element("startOverride", val=start))
            item.append(override)
        self._root.append(item)
        return self._last


def _indent(steps: int) -> int:
    return 425 * steps  # twentieths of a point; 0.75 cm


class _Writer:
    def __init__(self, language: str) -> None:
        self.document = docx.Document()
        self.lists = _Lists(self.document)
        self._links: dict[str, str] = {}
        self._notice = markdown.TOO_COMPLEX.get(language, markdown.TOO_COMPLEX["en"])
        self._style_ids: dict[str, str] = {}
        self._end = self.document.element.body.sectPr  # the page settings, always last
        tag = {"sv": "sv-SE"}.get(language, "en-GB")
        for lang in self.document.styles.element.iter(qn("w:lang")):
            lang.set(qn("w:val"), tag)

    def paragraph(self, style: str | None = None) -> Paragraph:
        """A new one at the end. ``Document.add_paragraph`` looks through all the others first."""
        element = OxmlElement("w:p")
        self._end.addprevious(element)
        if style:
            if style not in self._style_ids:
                self._style_ids[style] = self.document.styles[style].style_id
            element.style = self._style_ids[style]
        return Paragraph(element, self.document._body)

    # --- inline ---

    def _run(self, parent: Paragraph, text: str, *, bold=False, italic=False, code=False) -> Run:
        run = parent.add_run(_xml_text(text))
        run.bold, run.italic = bold or None, italic or None
        if code:
            run.font.name = _CODE_FONT
        return run

    def _link(self, paragraph: Paragraph, url: str, runs: list[Run]) -> None:
        """Move ``runs`` into a link. The only place that adds an external relationship."""
        if url not in self._links:
            # part.relate_to looks through all the others first.
            self._links[url] = f"link{len(self._links) + 1}"
            self.document.part.load_rel(
                RELATIONSHIP_TYPE.HYPERLINK, url, self._links[url], is_external=True
            )
        link = OxmlElement("w:hyperlink")
        link.set(qn("r:id"), self._links[url])
        for run in runs:
            run.font.underline = True
            run.font.color.rgb = RGBColor(0x0B, 0x57, 0xA4)
            link.append(run._r)
        paragraph._p.append(link)

    def inline(self, paragraph: Paragraph, tokens: list[Token], bold: bool = False) -> None:
        strong = emphasis = 0
        url: str | None = None
        linked: list[Run] = []
        for token in tokens:
            match token.type:
                case "strong_open" | "strong_close":
                    strong += token.nesting
                case "em_open" | "em_close":
                    emphasis += token.nesting
                case "link_open":
                    url, linked = safe_url(str(token.attrs.get("href", ""))), []
                case "link_close":
                    if url and linked:
                        self._link(paragraph, url, linked)
                    url = None
                case _:
                    text = {"softbreak": " ", "hardbreak": "\n"}.get(token.type, token.content)
                    if not text:
                        continue
                    run = self._run(
                        paragraph,
                        text,
                        bold=bold or strong > 0,
                        italic=emphasis > 0,
                        code=token.type == "code_inline",
                    )
                    if url:
                        linked.append(run)

    # --- blocks ---

    def markdown(self, text: str) -> None:
        try:
            tokens = markdown.parse(text)
        except markdown.TooComplex:
            self._run(self.paragraph(), self._notice, bold=True)
            self.lines([TextLine(None, line) for line in text.split("\n") if line.strip()])
            return
        # One entry per open list: [its number, whether the item's marker is still to be placed].
        lists: list[list] = []
        quotes = 0
        heading = 0
        position = 0
        while position < len(tokens):
            token = tokens[position]
            position += 1
            match token.type:
                case "bullet_list_open" | "ordered_list_open":
                    ordered = token.type == "ordered_list_open"
                    level = min(len(lists), _MAX_LEVEL)
                    start = int(token.attrs.get("start", 1))
                    lists.append([self.lists.new(ordered, level, start), False])
                case "bullet_list_close" | "ordered_list_close":
                    lists.pop()
                case "list_item_open":
                    lists[-1][1] = True
                case "blockquote_open" | "blockquote_close":
                    quotes += token.nesting
                case "heading_open":
                    heading = int(token.tag[1])
                case "heading_close":
                    heading = 0
                case "inline":
                    paragraph = self._paragraph(lists, quotes, heading)
                    self.inline(paragraph, token.children or [])
                case "fence" | "code_block":
                    paragraph = self._paragraph(lists, quotes, 0)
                    self._run(paragraph, token.content.rstrip("\n"), code=True).font.size = Pt(9.5)
                case "hr":
                    self._rule(self._paragraph([], 0, 0))
                case "table_open":
                    end = position
                    while tokens[end].type != "table_close":
                        end += 1
                    self._table(tokens[position:end])
                    position = end + 1

    def _paragraph(self, lists: list[list], quotes: int, heading: int) -> Paragraph:
        if heading and not lists and not quotes:
            return self.paragraph(f"Heading {heading}")
        paragraph = self.paragraph("Quote" if quotes else None)
        level = min(len(lists), _MAX_LEVEL + 1)
        if lists and lists[-1][1]:
            lists[-1][1] = False
            properties = paragraph._p.get_or_add_pPr()
            numbering = properties.get_or_add_numPr()
            numbering.get_or_add_ilvl().val = level - 1
            numbering.get_or_add_numId().val = lists[-1][0]
            paragraph.paragraph_format.space_after = Pt(3)
        elif level + quotes:
            paragraph.paragraph_format.left_indent = Cm(0.75 * (level + min(quotes, 5)))
        return paragraph

    @staticmethod
    def _rule(paragraph: Paragraph) -> None:
        borders = _element("pBdr")
        borders.append(_element("bottom", val="single", sz=6, space=1, color="999999"))
        paragraph._p.get_or_add_pPr().insert_element_before(
            borders, "w:shd", "w:tabs", "w:spacing", "w:ind", "w:jc", "w:rPr"
        )

    def _table(self, tokens: list[Token]) -> None:
        rows: list[list[tuple[Token, list[Token]]]] = []
        cell = None
        for token in tokens:
            if token.type == "tr_open":
                rows.append([])
            elif token.type in ("th_open", "td_open"):
                cell = token
            elif token.type == "inline":
                rows[-1].append((cell, token.children or []))
        table = self.document.add_table(len(rows), len(rows[0]), style="Table Grid")
        for row, cells in zip(table.rows, rows, strict=True):
            for target, (opening, content) in zip(row.cells, cells, strict=True):
                paragraph = target.paragraphs[0]
                paragraph.paragraph_format.space_after = Pt(2)
                paragraph.alignment = _ALIGN.get(opening.attrs.get("class"))
                self.inline(paragraph, content, bold=opening.type == "th_open")
        repeated = table.rows[0]._tr.get_or_add_trPr()
        repeated.append(_element("tblHeader"))
        self.paragraph().paragraph_format.space_after = Pt(0)

    def lines(self, lines: list[TextLine]) -> None:
        for line in lines[:_MAX_PARAGRAPHS]:
            paragraph = self.paragraph()
            paragraph.paragraph_format.space_after = Pt(4)
            if line.at is not None:
                self._run(paragraph, clock(line.at) + "  ", bold=True)
            self._run(paragraph, line.box + line.text)
        rest = [t.box + (t.text if t.at is None else f"{clock(t.at)}  {t.text}") for t in lines]
        for n in range(_MAX_PARAGRAPHS, len(rest), _MAX_PARAGRAPHS):
            self._run(self.paragraph(), " ¶ ".join(rest[n : n + _MAX_PARAGRAPHS]))


def to_docx(doc: Document) -> bytes:
    writer = _Writer(doc.language)
    document = writer.document
    properties = document.core_properties
    properties.title = _xml_text(doc.outer_title)[:255]
    properties.author = properties.last_modified_by = properties.comments = ""
    properties.created = properties.modified = datetime.now(UTC).replace(tzinfo=None)
    writer._run(writer.paragraph("Title"), doc.title)
    for name, value in doc.facts:
        paragraph = writer.paragraph()
        paragraph.paragraph_format.space_after = Pt(2)
        writer._run(paragraph, f"{name}: ", bold=True)
        writer._run(paragraph, value)
    for section in doc.sections:
        writer._run(writer.paragraph("Heading 1"), section.heading)
        if section.markdown:
            writer.markdown(section.markdown)
        writer.lines(section.lines)
    out = BytesIO()
    document.save(out)
    return out.getvalue()
