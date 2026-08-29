"""
Minimal .docx writer — Word documents with no third-party dependency.

A .docx is a ZIP of XML parts, so writing one needs `zipfile` and careful
escaping rather than a library. That matters here: reports and ingested
links are produced by *background* jobs on a user's machine, and adding a
runtime dependency to a feature that runs unattended is a poor trade when
the format is this tractable.

Supports what a report actually needs: a title, headings, paragraphs,
bullets, and hyperlinks. Not a general-purpose Word library — if this ever
needs tables or images, use python-docx and accept the dependency.
"""

import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""

_ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/>
<w:pPr><w:spacing w:after="240"/></w:pPr>
<w:rPr><w:b/><w:sz w:val="52"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>
<w:pPr><w:spacing w:before="320" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr>
<w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>
<w:pPr><w:spacing w:before="240" w:after="100"/><w:outlineLvl w:val="1"/></w:pPr>
<w:rPr><w:b/><w:sz w:val="26"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>
<w:pPr><w:ind w:left="720"/><w:spacing w:after="60"/></w:pPr></w:style>
<w:style w:type="character" w:styleId="Hyperlink"><w:name w:val="Hyperlink"/>
<w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Quiet"><w:name w:val="Quiet"/>
<w:rPr><w:i/><w:color w:val="666666"/><w:sz w:val="18"/></w:rPr></w:style>
</w:styles>"""

_NUMBERING_HINT = ""      # bullets are rendered with a literal •, see _bullet


def _clean(text) -> str:
    """Escape for XML and strip control characters Word refuses to open."""
    s = "" if text is None else str(text)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s)
    return escape(s)


class DocxBuilder:
    """
    Accumulates content, then `save(path)` writes the file.

        doc = DocxBuilder("Weekly briefing")
        doc.heading("Technology")
        doc.paragraph("Something happened.")
        doc.bullet("A point", link="https://example.com")
        doc.save("briefing.docx")
    """

    def __init__(self, title: str = ""):
        self._body = []
        self._links = []          # (rel_id, url)
        if title:
            self.title(title)

    # ---- content ----------------------------------------------------- #

    def title(self, text):
        self._body.append(
            f'<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr>'
            f'<w:r><w:t xml:space="preserve">{_clean(text)}</w:t></w:r></w:p>')
        return self

    def heading(self, text, level: int = 1):
        style = "Heading1" if level <= 1 else "Heading2"
        self._body.append(
            f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>'
            f'<w:r><w:t xml:space="preserve">{_clean(text)}</w:t></w:r></w:p>')
        return self

    def paragraph(self, text="", quiet: bool = False):
        style = '<w:pPr><w:pStyle w:val="Quiet"/></w:pPr>' if quiet else ""
        self._body.append(
            f'<w:p>{style}<w:r><w:t xml:space="preserve">{_clean(text)}</w:t></w:r></w:p>')
        return self

    def bullet(self, text, link: str = ""):
        runs = f'<w:r><w:t xml:space="preserve">• {_clean(text)}</w:t></w:r>'
        if link:
            runs += self._hyperlink_run("  " + link, link)
        self._body.append(
            f'<w:p><w:pPr><w:pStyle w:val="ListParagraph"/></w:pPr>{runs}</w:p>')
        return self

    def link(self, text, url):
        self._body.append(
            f'<w:p><w:pPr><w:pStyle w:val="ListParagraph"/></w:pPr>'
            f'{self._hyperlink_run(text, url)}</w:p>')
        return self

    def _hyperlink_run(self, text, url) -> str:
        rel_id = f"rIdL{len(self._links) + 1}"
        self._links.append((rel_id, str(url)))
        return (f'<w:hyperlink r:id="{rel_id}">'
                f'<w:r><w:rPr><w:rStyle w:val="Hyperlink"/></w:rPr>'
                f'<w:t xml:space="preserve">{_clean(text)}</w:t></w:r></w:hyperlink>')

    def page_break(self):
        self._body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
        return self

    def markdown(self, text):
        """
        Render simple markdown — the shape summarisers actually produce.
        Headings, bullets and paragraphs; anything else becomes a paragraph.
        """
        for raw in str(text or "").splitlines():
            line = raw.rstrip()
            if not line.strip():
                continue
            if line.startswith("### "):
                self.heading(line[4:], level=2)
            elif line.startswith("## "):
                self.heading(line[3:], level=2)
            elif line.startswith("# "):
                self.heading(line[2:], level=1)
            elif line.lstrip().startswith(("- ", "* ", "• ")):
                self.bullet(line.lstrip()[2:])
            else:
                self.paragraph(line)
        return self

    # ---- output ------------------------------------------------------ #

    def _document_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document '
            'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<w:body>{"".join(self._body)}'
            '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134"/>'
            '</w:sectPr></w:body></w:document>')

    def _document_rels(self) -> str:
        rels = "".join(
            f'<Relationship Id="{rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
            f'Target="{escape(url, {chr(34): "&quot;"})}" TargetMode="External"/>'
            for rid, url in self._links)
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rIdStyles" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
                'Target="styles.xml"/>'
                f'{rels}</Relationships>')

    def save(self, path) -> str:
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(str(target), "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", _CONTENT_TYPES)
            z.writestr("_rels/.rels", _ROOT_RELS)
            z.writestr("word/document.xml", self._document_xml())
            z.writestr("word/styles.xml", _STYLES)
            z.writestr("word/_rels/document.xml.rels", self._document_rels())
        return str(target)


def write_document(path, title, sections) -> str:
    """
    Convenience: build a document from a list of sections.

    Each section is a dict: {"heading": str, "body": str, "bullets": [...],
    "links": [(text, url), ...]}
    """
    doc = DocxBuilder(title)
    for section in sections or []:
        if section.get("heading"):
            doc.heading(section["heading"])
        if section.get("body"):
            doc.markdown(section["body"])
        for bullet in section.get("bullets") or []:
            doc.bullet(bullet)
        for text, url in section.get("links") or []:
            doc.link(text, url)
    return doc.save(path)
