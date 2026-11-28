"""Remove attribution inherited by exported artifacts while retaining their layout."""

from __future__ import annotations

import re
from bisect import bisect_right
from contextlib import suppress
from difflib import SequenceMatcher
from itertools import accumulate
from pathlib import Path
from tempfile import TemporaryDirectory

from docx.oxml.ns import qn
from lxml import etree

from .code_layout import is_docx_code_paragraph, is_native_code_range, is_rendered_latex_code
from .sanitizer import strip_ai_code, strip_ai_metadata, strip_ai_text


_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_PARAGRAPH_TEXT = {
    qn("w:p"): {qn("w:t"), qn("w:delText")},
    qn("a:p"): {qn("a:t")},
}
_VOCABULARY = frozenset({"format", "encryption"})
_TEX_CODE = re.compile(
    r"(?P<opening>\\begin\s*\{(?P<environment>Verbatim|BVerbatim|LVerbatim|verbatim\*?|lstlisting|minted)\}"
    r"(?P<options>[^\r\n]*)\r?\n)(?P<code>[\s\S]*?)(?P<closing>^[ \t]*\\end\s*\{(?P=environment)\})"
    r"|\\verb\*?(?P<delimiter>[^a-zA-Z\s])"
    r"(?:(?!(?P=delimiter))[^\r\n])*(?P=delimiter)"
    r"|^% labreport-code-literal\r?\n\\noindent\{\\ttfamily\\small [^\r\n]*\}\\par",
    re.MULTILINE,
)
_MINTED_LANGUAGE = re.compile(r"\{([a-zA-Z][a-zA-Z0-9#+-]*)\}\s*$")
_LISTINGS_LANGUAGE = re.compile(r"\blanguage\s*=\s*\{?([a-zA-Z][a-zA-Z0-9#+-]*)", re.IGNORECASE)
_TEX_METADATA = re.compile(
    r"(?P<prefix>\\(?:author|title|subject|keywords)\s*\{|"
    r"\b(?:pdfauthor|pdftitle|pdfsubject|pdfkeywords|pdfcreator|pdfproducer)\s*=\s*\{)"
    r"(?P<value>[^{}\\\r\n]*)(?=\})",
    re.IGNORECASE,
)
_TEX_STRUCTURE = re.compile(r"(\\[a-zA-Z@]+\*?|\\[^\r\n]|[{}%\r\n])")
_NATIVE_STORY_TERMINATORS = "\r\x07"


def _edits(source: str, cleaned: str):
    return [(start, end, cleaned[left:right])
            for kind, start, end, left, right in SequenceMatcher(None, source, cleaned, autojunk=False).get_opcodes()
            if kind != "equal"]


def _clear_word_text(nodes) -> bool:
    segments = [node.text or "" for node in nodes]
    original = "".join(segments)
    cleaned = strip_ai_text(original, layout=True)
    if original == cleaned:
        return False
    ends = list(accumulate(map(len, segments)))
    for start, end, replacement in reversed(_edits(original, cleaned)):
        start_node = min(bisect_right(ends, start), len(nodes) - 1)
        end_node = max(start_node, bisect_right(ends, end - 1))
        for index in range(start_node, end_node + 1):
            offset = ends[index - 1] if index else 0
            value = segments[index]
            left = max(0, start - offset)
            right = min(len(value), max(left, end - offset))
            segments[index] = value[:left] + (replacement if index == start_node else "") + value[right:]
    for node, text in zip(nodes, segments, strict=True):
        if text != (node.text or ""):
            node.text = text
            if text != text.strip():
                node.set(_XML_SPACE, "preserve")
    return True


def _clear_word_xml(root) -> bool:
    changed = False
    for paragraph in root.iter(*_PARAGRAPH_TEXT):
        if is_docx_code_paragraph(paragraph):
            continue  # The draft's source was processed using its declared language.
        nodes = [node for node in paragraph.iter(*_PARAGRAPH_TEXT[paragraph.tag])
                 if next(node.iterancestors(paragraph.tag), None) is paragraph]
        changed |= _clear_word_text(nodes)
    for node in root.iter():
        for name in (qn("w:author"), qn("w:initials")):
            if (original := node.get(name)) is not None and (cleaned := strip_ai_metadata(original)) != original:
                node.set(name, cleaned)
                changed = True
        if node.tag == qn("wp:docPr"):
            for name in ("name", "descr", "title"):
                if (original := node.get(name)) is not None and (cleaned := strip_ai_text(original, layout=True)) != original:
                    node.set(name, cleaned)
                    changed = True
    return changed


def _clear_properties_xml(root) -> bool:
    changed = False
    for node in root.iter():
        if node.text and (cleaned := strip_ai_metadata(node.text)) != node.text:
            node.text = cleaned
            changed = True
        for name, value in node.attrib.items():
            if (cleaned := strip_ai_metadata(value)) != value:
                node.set(name, cleaned)
                changed = True
    return changed


def sanitize_docx_document(document) -> None:
    """Clean story and property XML in the output package without flattening runs."""
    for part in document.part.package.parts:
        name = str(part.partname).lower()
        if not name.endswith(".xml"):
            continue
        if name.startswith("/docprops/"):
            clean = _clear_properties_xml
        elif name.startswith("/word/") and not name.startswith("/word/theme/"):
            clean = _clear_word_xml
        else:
            continue
        element = getattr(part, "element", None)
        if element is not None:
            clean(element)
            continue
        parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
        try:
            element = etree.fromstring(part.blob, parser=parser)
        except etree.XMLSyntaxError:
            continue
        if clean(element):
            part._blob = etree.tostring(element, encoding="UTF-8", xml_declaration=True, standalone=True)


def _word_position(text: str, index: int) -> int:
    return len(text[:index].encode("utf-16-le", errors="surrogatepass")) // 2


def _clear_native_story(story, errors) -> None:
    paragraphs = story.Paragraphs
    for index in range(paragraphs.Count, 0, -1):
        paragraph = paragraphs.Item(index).Range
        raw = (paragraph.Text or "").rstrip(_NATIVE_STORY_TERMINATORS)
        clean = strip_ai_text(raw, layout=True)
        if raw == clean:
            continue
        with suppress(*errors):
            source = paragraph.Duplicate
            source.End = paragraph.Start + _word_position(raw, len(raw))
            if is_native_code_range(source):
                continue
        start = paragraph.Start
        for left, right, replacement in reversed(_edits(raw, clean)):
            target = paragraph.Duplicate
            target.SetRange(start + _word_position(raw, left), start + _word_position(raw, right))
            target.Text = replacement


def sanitize_native_document(document, errors) -> None:
    """Clean Word stories and native document properties before the output is saved."""
    for name in ("BuiltInDocumentProperties", "CustomDocumentProperties", "Variables"):
        with suppress(*errors):
            for item in getattr(document, name):
                with suppress(*errors):
                    value = item.Value
                    if isinstance(value, str) and (clean := strip_ai_metadata(value)) != value:
                        item.Value = clean
    prevent_attribution_author_stamp(document, errors)
    for story in document.StoryRanges:
        while story is not None:
            _clear_native_story(story, errors)
            story = story.NextStoryRange


def prevent_attribution_author_stamp(document, errors) -> None:
    # Word can restamp Last Author on save. Preserve the installed user name when
    # it is a real name and ask the output document to discard provenance names otherwise.
    with suppress(*errors):
        user_name = document.Application.UserName
        if isinstance(user_name, str) and strip_ai_metadata(user_name) != user_name:
            document.RemovePersonalInformation = True


def sanitize_pdf_metadata(path: Path) -> None:
    """Clear attribution in Info and XMP without changing the PDF's visible page content."""
    import pymupdf

    try:
        document = pymupdf.open(path)
    except pymupdf.FileDataError:
        # Converter test doubles, which only model the byte-level PDF signature, have no metadata.
        return
    try:
        info = {key: value for key, value in document.metadata.items() if key not in _VOCABULARY}
        cleaned = {key: strip_ai_metadata(value) if isinstance(value, str) else value for key, value in info.items()}
        xmp = document.get_xml_metadata()
        xmp_changed = False
        if xmp:
            parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True, strip_cdata=False)
            try:
                element = etree.fromstring(xmp.encode("utf-8"), parser=parser)
            except etree.XMLSyntaxError:
                if strip_ai_metadata(xmp) != xmp:
                    document.del_xml_metadata()
                    xmp_changed = True
            else:
                if _clear_properties_xml(element):
                    document.set_xml_metadata(etree.tostring(element, encoding="unicode"))
                    xmp_changed = True
        if cleaned == info and not xmp_changed:
            return
        if cleaned != info:
            document.set_metadata(cleaned)
        with TemporaryDirectory(prefix=".clean-pdf-", dir=path.parent) as temporary:
            output = Path(temporary) / path.name
            document.save(output)
            document.close()
            output.replace(path)
    finally:
        if not document.is_closed:
            document.close()


def _tex_segment(text: str) -> str:
    text = _TEX_METADATA.sub(lambda match: match["prefix"] + strip_ai_metadata(match["value"]), text)
    return "".join(strip_ai_text(value, layout=True) if index % 2 == 0 else value
                   for index, value in enumerate(_TEX_STRUCTURE.split(text)))


def _tex_code_region(region: re.Match[str]) -> str:
    if region["code"] is None or is_rendered_latex_code(region[0]):
        return region[0]
    language = ""
    if region["environment"] in {"minted", "lstlisting"}:
        language_pattern = _MINTED_LANGUAGE if region["environment"] == "minted" else _LISTINGS_LANGUAGE
        if match := language_pattern.search(region["options"]):
            language = match[1]
    return region["opening"] + strip_ai_code(region["code"], language) + region["closing"]


def sanitize_tex_text(text: str) -> str:
    """Clean visible text and attribution comments while preserving TeX and code syntax."""
    parts = []
    position = 0
    for region in _TEX_CODE.finditer(text):
        parts.extend((_tex_segment(text[position:region.start()]), _tex_code_region(region)))
        position = region.end()
    parts.append(_tex_segment(text[position:]))
    return "".join(parts)


def sanitize_tex_file(path: Path) -> None:
    raw = path.read_bytes().decode("utf-8")
    clean = sanitize_tex_text(raw)
    if clean != raw:
        path.write_bytes(clean.encode("utf-8"))
