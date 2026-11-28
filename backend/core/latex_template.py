import re
from dataclasses import dataclass
from io import StringIO
from pathlib import Path

from .code_layout import mask_latex_code
from .errors import ApiError
from .render_context import SECTION_KEYS
from .rich_text import _MATH_COMMANDS, _MATH_ENVIRONMENTS
from .schemas import DetectedTemplateSlot, TemplateSlotSpec

_TOKEN = re.compile(r"\\(?P<command>[A-Za-z]+|[^\r\n])|(?P<symbol>[{}&])")
_COMMENT_TOKEN = re.compile(r"\\(?:[A-Za-z]+|[^\r\n])|%[^\r\n]*")
_SPACE = " \t\r\n"
_WHITESPACE = re.compile(r"[ \t\r\n]*")
_CTEX_CLASSES = {"ctexart", "ctexrep", "ctexbook"}
_CLASS_NAMES = {"article", "report", "book"} | _CTEX_CLASSES
_CLASS_OPTIONS = {
    "10pt", "11pt", "12pt", "a4paper", "a5paper", "letterpaper", "legalpaper", "b5paper",
    "onecolumn", "twocolumn", "oneside", "twoside", "titlepage", "notitlepage",
    "landscape", "draft", "final", "fleqn", "leqno", "openany", "openright",
}
_CTEX_OPTIONS = {
    "UTF8", "UTF-8", "scheme=plain", "scheme=chinese", "heading=true", "heading=false",
    "zihao=5", "zihao=-4", "zihao=4", "zihao=false",
    "fontset=none", "fontset=fandol", "fontset=windows", "fontset=mac", "fontset=ubuntu",
}
_PACKAGES = {
    "amsmath", "amssymb", "mathtools", "bm", "graphicx", "booktabs", "tabularx", "array",
    "float", "caption", "subcaption", "geometry", "xcolor", "color", "ctex", "inputenc",
    "fancyhdr", "longtable", "multirow", "textcomp", "lmodern", "fvextra",
}
_ENVIRONMENTS = _MATH_ENVIRONMENTS | set("""
    document titlepage center flushleft flushright quote quotation abstract minipage
    itemize enumerate description figure figure* table table* tabular tabular* tabularx
    longtable equation equation* align align* alignat alignat* gather gather*
    multline multline*
    """.split())
_COMMANDS = _MATH_COMMANDS | set("""
    title author date maketitle today
    chapter section subsection subsubsection paragraph subparagraph appendix frontmatter mainmatter backmatter
    centering raggedright raggedleft normalfont mdseries normalcolor
    tiny scriptsize footnotesize small normalsize large Large LARGE huge Huge
    bfseries itshape slshape scshape upshape sffamily ttfamily rmfamily
    emph textsc texttt textsf textsl textup textmd mbox fbox makebox parbox
    protect relax leavevmode null strut ensuremath
    heiti songti fangsong kaishu zihao
    textasciitilde textasciicircum textbackslash textemdash textendash
    textdegree textmu textsubscript textsuperscript
    par newline linebreak nobreak nopagebreak newpage clearpage cleardoublepage pagebreak
    noindent indent hfill hfil vfill vfil hspace vspace smallskip medskip bigskip rule hrulefill dotfill
    item caption textcolor
    toprule midrule bottomrule cmidrule specialrule addlinespace
    hline cline multicolumn multirow tabularnewline arraybackslash
    textwidth linewidth columnwidth textheight baselineskip
    parindent parskip headheight headsep footskip tabcolsep arraystretch
    nonumber notag tag
    fancyhf fancyhead fancyfoot lhead rhead chead lfoot rfoot cfoot thepage
    footnote footnotemark footnotetext
    """.split())
_CONTROL_SYMBOLS = set(" \t\\[](){},;:!%#&$_|~^/=-.\"'") | {chr(96)}
_SETTING_LENGTHS = {r"\parindent", r"\parskip", r"\headheight", r"\headsep", r"\footskip", r"\tabcolsep"}
_COUNTERS = {"page", "section", "subsection", "secnumdepth", "tocdepth", "figure", "table", "equation"}
_PAGE_STYLES = {"plain", "empty", "headings", "myheadings", "fancy"}
_PAGE_NUMBERS = {"arabic", "roman", "Roman", "alph", "Alph"}
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.-]*")
_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
_DIMENSION = re.compile(
    rf"{_NUMBER}[ \t]*(?:pt|bp|mm|cm|in|em|ex|pc|sp|\\(?:textwidth|linewidth|columnwidth|textheight|baselineskip))"
    r"|\\(?:textwidth|linewidth|columnwidth|textheight|baselineskip)"
)
_FIGURE = re.compile(r"figures/img_[1-9][0-9]*\.jpg")
_GEOMETRY_DIMENSIONS = {
    "margin", "left", "right", "top", "bottom", "inner", "outer", "hmargin", "vmargin",
    "headheight", "headsep", "footskip", "bindingoffset", "textwidth", "textheight",
}
_GEOMETRY_OPTIONS = {
    "a4paper", "a5paper", "letterpaper", "legalpaper", "b5paper", "landscape", "portrait",
    "includehead", "includefoot", "includeheadfoot", "nohead", "nofoot", "heightrounded", "centering",
}
_CAPTION_OPTIONS = {
    "labelformat": {"default", "empty", "simple", "parens"},
    "labelsep": {"none", "colon", "period", "space", "quad", "newline", "endash"},
    "position": {"top", "bottom", "auto"},
    "font": {"scriptsize", "footnotesize", "small", "normalsize", "large", "bf", "it", "normalfont"},
    "labelfont": {"bf", "it", "normalfont"},
    "justification": {"justified", "centering", "raggedright", "raggedleft"},
    "singlelinecheck": {"true", "false"},
}
_GRAPHICS_DIMENSIONS = {"width", "height", "totalheight"}
_GRAPHICS_OPTIONS = {"keepaspectratio", "clip", "draft", "keepaspectratio=true", "keepaspectratio=false"}
_SIMPLE_PACKAGE_OPTIONS = {
    "amsmath": {"fleqn", "leqno", "reqno", "intlimits", "nointlimits", "sumlimits", "nosumlimits"},
    "xcolor": {"dvipsnames", "svgnames", "x11names", "table", "monochrome"},
    "inputenc": {"utf8"},
    "ctex": _CTEX_OPTIONS,
}
_JINJA_TAG = re.compile(r"\\(?:VAR|BLOCK|#)\{")


def _unsupported(reason: str, *, line: int | None = None) -> ApiError:
    detail = {"reason": reason}
    if line is not None:
        detail["line"] = line
    return ApiError(422, "UNSUPPORTED_LATEX_SOURCE", "LaTeX 源文件含有当前不支持的语法或资源", detail)


def _mask_comments(text: str) -> str:
    output = StringIO()
    offset = 0
    for token in _COMMENT_TOKEN.finditer(text):
        if text[token.start()] == "%":
            output.write(text[offset:token.start()])
            output.write(" " * (token.end() - token.start()))
            offset = token.end()
    if offset == 0:
        return text
    output.write(text[offset:])
    return output.getvalue()


def _group(text: str, offset: int, opener: str = "{") -> tuple[int, int] | None:
    start = _WHITESPACE.match(text, offset).end()
    if text[start:start + 1] != opener:
        return None
    closer = "}" if opener == "{" else "]"
    depth = 0
    i = start + 1
    while i < len(text):
        character = text[i]
        if character == "\\":
            token = _TOKEN.match(text, i)
            if token:
                i = token.end()
                continue
        if character == closer and depth == 0:
            return start + 1, i
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
        i += 1
    return None


def _normalize_option(value: str) -> str:
    return re.sub(r"[ \t\r\n]*=[ \t\r\n]*", "=", value.strip(_SPACE))


def _options(text: str, offset: int) -> tuple[list[str], int]:
    group = _group(text, offset, "[")
    if group is None:
        return [], offset
    start, end = group
    return [_normalize_option(value) for value in text[start:end].split(",") if value.strip(_SPACE)], end + 1


def _argument(text: str, offset: int) -> tuple[str, int]:
    group = _group(text, offset)
    if group is None:
        return "", offset
    start, end = group
    return text[start:end].strip(_SPACE), end + 1


def _key_value(option: str, keys: set[str], grammar: re.Pattern) -> bool:
    key, sep, value = option.partition("=")
    return bool(sep and key in keys and grammar.fullmatch(value))


def _package_option(package: str, option: str) -> bool:
    if package == "geometry":
        return option in _GEOMETRY_OPTIONS or _key_value(option, _GEOMETRY_DIMENSIONS, _DIMENSION)
    if package in {"caption", "subcaption"}:
        key, sep, value = option.partition("=")
        return bool(sep and value in _CAPTION_OPTIONS.get(key, ()))
    return option in _SIMPLE_PACKAGE_OPTIONS.get(package, ())


def _graphics_option(option: str) -> bool:
    return (
        option in _GRAPHICS_OPTIONS
        or _key_value(option, _GRAPHICS_DIMENSIONS, _DIMENSION)
        or _key_value(option, {"angle", "scale"}, re.compile(_NUMBER))
    )


def _skip_star(text: str, offset: int) -> int:
    start = _WHITESPACE.match(text, offset).end()
    return start + 1 if text[start:start + 1] == "*" else offset


def _check_characters(text: str) -> None:
    if "^^" in text or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x85\u2028\u2029]", text):
        raise _unsupported("不支持 TeX 字符编码转义或控制字符")


def _validate(text: str) -> set[str]:
    packages = set()
    for token in _TOKEN.finditer(text):
        command = token["command"]
        if command is None:
            continue
        end = token.end()
        if command in {"documentclass", "usepackage"}:
            options, pos = _options(text, end)
            name, _ = _argument(text, pos)
            if command == "documentclass":
                allowed = _CLASS_OPTIONS | (_CTEX_OPTIONS if name in _CTEX_CLASSES else set())
                valid = name in _CLASS_NAMES and all(option in allowed for option in options)
                if name in _CTEX_CLASSES:
                    packages.add("ctex")
            else:
                declared = {entry.strip(_SPACE) for entry in name.split(",")}
                valid = declared <= _PACKAGES and all(
                    _package_option(package, option) for package in declared for option in options
                )
                packages.update(declared)
        elif command in {"begin", "end"}:
            environment, _ = _argument(text, end)
            valid = environment in _ENVIRONMENTS
        elif command == "includegraphics":
            options, pos = _options(text, _skip_star(text, end))
            filename, _ = _argument(text, pos)
            valid = bool(_FIGURE.fullmatch(filename)) and all(map(_graphics_option, options))
        elif command in {"captionsetup", "geometry"}:
            value, _ = _argument(text, end)
            package = "caption" if command == "captionsetup" else command
            valid = bool(value) and all(_package_option(package, _normalize_option(option)) for option in value.split(","))
        elif command in {"pagestyle", "thispagestyle", "pagenumbering", "label", "ref", "pageref", "eqref"}:
            value, _ = _argument(text, end)
            if command == "pagenumbering":
                valid = value in _PAGE_NUMBERS
            elif command in {"pagestyle", "thispagestyle"}:
                valid = value in _PAGE_STYLES
            else:
                valid = bool(_LABEL.fullmatch(value))
        elif command in {"setlength", "addtolength", "setcounter", "addtocounter"}:
            name, pos = _argument(text, end)
            value, _ = _argument(text, pos)
            if command.endswith("length"):
                valid = name in _SETTING_LENGTHS and bool(_DIMENSION.fullmatch(value))
            else:
                valid = name in _COUNTERS and bool(re.fullmatch(r"[+-]?[0-9]+", value))
        else:
            valid = command in _COMMANDS or command in _CONTROL_SYMBOLS
        if not valid:
            raise _unsupported(f"不支持命令 \\{command} 或其参数", line=text.count("\n", 0, token.start()) + 1)
    return packages


def validate_latex_source(text: str) -> None:
    """Check executable TeX before compiling untrusted content."""
    text = mask_latex_code(text)
    _check_characters(text)
    if _JINJA_TAG.search(text):
        raise _unsupported("源文件中存在未处理的模板指令")
    _validate(_mask_comments(text))


_COVER_LABELS = {
    "title": ("实验名称", "实验题目", "实验标题", "题目", "Experiment title", "Title"),
    "cover_meta.student_name": ("学生姓名", "实验者", "实验人", "姓名", "Student name", "Name"),
    "cover_meta.student_id": ("学生学号", "学号", "Student ID"),
    "cover_meta.course_name": ("实验课程", "课程名称", "课程", "Course name", "Course"),
    "cover_meta.class_name": ("学生班级", "教学班", "专业班级", "班级", "Class"),
    "cover_meta.major": ("专业", "学生专业", "Major"),
    "cover_meta.instructor": ("指导教师", "任课教师", "指导老师", "教师", "Instructor"),
    "cover_meta.experiment_date": ("实验日期", "实验时间", "日期", "Experiment date", "Date"),
}
_HEADING_LABELS = {
    "objective": ("实验目的", "目的", "实验目标", "实验目的与要求", "实验目的和要求", "objective",
                  "objectives", "experiment objective", "experimental objective", "experimental objectives",
                  "aim", "aims", "purpose"),
    "principle": ("实验原理", "原理", "基本原理", "理论基础", "实验原理及方法", "principle", "principles",
                  "experimental principle", "experimental principles", "theory", "theoretical background"),
    "equipment": ("实验器材", "实验仪器", "主要仪器", "实验设备", "仪器设备", "器材", "实验材料",
                  "实验仪器及器材", "equipment", "experimental equipment", "apparatus", "materials",
                  "materials and equipment"),
    "steps": ("实验步骤", "操作步骤", "实验过程", "实验内容", "实验方法", "实验内容与步骤",
              "实验内容及步骤", "步骤", "procedure", "procedures", "experiment procedure",
              "experimental procedure", "experimental procedures", "methods", "steps"),
    "data_analysis": ("数据分析", "实验数据", "数据处理", "实验结果", "结果与分析", "结果及分析",
                      "实验结果与分析", "实验结果及分析", "实验数据及处理", "实验数据与处理",
                      "data analysis", "experimental data", "results", "results and analysis",
                      "results and discussion", "data and analysis"),
    "conclusion_and_error": ("结论与误差", "结论与误差分析", "实验结论与误差分析", "实验结论", "结论",
                             "误差分析", "结论及误差分析", "结论与讨论", "conclusion", "conclusions",
                             "conclusion and errors", "conclusion and error analysis", "error analysis"),
}
_COVER_FIELDS = {label.casefold(): field for field, labels in _COVER_LABELS.items() for label in labels}
_HEADING_FIELDS = {label.casefold(): field for field, labels in _HEADING_LABELS.items() for label in labels}
_FIELDS = set(_COVER_LABELS) | set(_HEADING_LABELS)
_LEGACY_FIELDS = {field: field for field in _FIELDS} | {f"{field}.content": field for field in SECTION_KEYS}
_MARKER_FIELD = "|".join(map(re.escape, sorted(_LEGACY_FIELDS, key=lambda field: (-len(field), field))))
_MARKER = re.compile(
    r"\{\{[ \t]*(?P<plain>" + _MARKER_FIELD + r")[ \t]*\}\}"
    r"|\\VAR\{[ \t]*(?P<latex>" + _MARKER_FIELD + r")[ \t]*(?:\|[ \t]*tex(?:_rich)?[ \t]*)?\}"
)
_COVER_NAME = "|".join(map(re.escape, sorted(_COVER_FIELDS, key=lambda label: (-len(label), label))))
_COVER_LABEL = re.compile(
    r"(?:^|(?<!\\)&|\\\\|\\(?:q?quad|hfill)[ \t]+)[ \t]*"
    r"(?:\\(?:textbf|emph|textit)\{(?P<styled>" + _COVER_NAME + r")[ \t]*(?P<colon>[:：])?\}"
    r"|(?P<plain>" + _COVER_NAME + r"))[ \t]*",
    re.IGNORECASE | re.MULTILINE,
)
_COVER_SEPARATOR = re.compile(r"[:：][ \t]*(?:&[ \t]*)?|&[ \t]*")
_INLINE_BREAK = {"\\", "par", "quad", "qquad", "hfill", "newline", "end"}
_INLINE_WRAP = re.compile(r"\\(?:underline|textbf|emph|textit|texttt|textsc|mbox)\b")
_HEADING_NUMBER = re.compile(r"^(?:第?[零一二三四五六七八九十百\d]+[章节、.．:： \t]+)")
_SECTION_LAYOUT = re.compile(r"\\(?:newpage|clearpage|cleardoublepage|pagebreak)(?:[ \t]*\[[0-4]\])?")
_STANDARD_COVER = {"title": "title", "author": "cover_meta.student_name", "date": "cover_meta.experiment_date"}
_REQUIRED_PACKAGES = ("amsmath", "amssymb", "graphicx", "booktabs", "tabularx", "array", "float")
_BLOCK_IMPORT = r'\BLOCK{import "report_blocks.tex.j2" as blocks}' + "\n"


@dataclass(frozen=True)
class _Slot:
    start: int
    end: int
    field: str
    label: str
    inline: bool
    placeholder: bool = False


def _overlaps(slots: list[_Slot], start: int, end: int) -> bool:
    return any(slot.start < end and slot.end > start for slot in slots)


def _inline_span(text: str, start: int, end: int) -> tuple[int, int]:
    end = start + len(text[start:end].rstrip(_SPACE))
    wrapper = _INLINE_WRAP.match(text, start)
    if wrapper:
        group = _group(text, wrapper.end())
        if group and group[1] + 1 == end:
            return group
    return start, end


def _cover_spans(text: str, start: int, end: int, existing: list[_Slot]) -> list[_Slot]:
    slots = []
    cover = text[start:end]
    for label in _COVER_LABEL.finditer(cover):
        separator = _COVER_SEPARATOR.match(cover, label.end())
        if separator is None and not label["colon"]:
            continue
        value = separator.end() if separator else label.end()
        line_end = cover.find("\n", value)
        line_end = len(cover) if line_end < 0 else line_end
        depth = 0
        value_end = line_end
        for token in _TOKEN.finditer(cover, value, line_end):
            command, symbol = token.groups()
            if symbol == "{":
                depth += 1
            elif symbol == "}":
                depth -= 1
            if depth < 0 or depth == 0 and (symbol == "&" or command in _INLINE_BREAK):
                value_end = token.start()
                break
        first, last = _inline_span(cover, value, value_end)
        if not _overlaps(existing + slots, start + first, start + last):
            name = label["plain"] or label["styled"]
            slots.append(_Slot(start + first, start + last, _COVER_FIELDS[name.casefold()], name, True))
    return slots


def _top_level_sections(text: str, start: int, end: int, *, include_subsections: bool = False) -> list[tuple[int, int, str]]:
    sections = []
    commands = {"chapter", "section"}
    if include_subsections:
        commands.update({"subsection", "subsubsection"})
    depth = 0
    environments = []
    for token in _TOKEN.finditer(text, start, end):
        command, symbol = token.groups()
        if symbol in {"{", "}"}:
            depth += 1 if symbol == "{" else -1
        elif depth == 0 and command in {"begin", "end"}:
            name, _ = _argument(text, token.end())
            if command == "begin":
                environments.append(name)
            elif environments and name == environments[-1]:
                environments.pop()
        elif command in commands and depth == 0 and not environments:
            _, position = _options(text, _skip_star(text, token.end()))
            heading = _group(text, position)
            if heading:
                sections.append((token.start(), heading[1] + 1, text[heading[0]:heading[1]].strip(_SPACE)))
    return sections


def _section_slot(text: str, start: int, end: int, title: str, existing: list[_Slot]) -> _Slot | None:
    label = _HEADING_NUMBER.sub("", _TOKEN.sub("", title)).strip(_SPACE + ":：")
    field = _HEADING_FIELDS.get(" ".join(label.casefold().split()))
    if field is None or _overlaps(existing, start, end):
        return None
    start += len(text[start:end]) - len(text[start:end].lstrip(_SPACE))
    leading_label = re.match(r"\\label[ \t]*\{[A-Za-z0-9:_.-]+\}", text[start:end])
    if leading_label:
        start += leading_label.end()
    tail = text[start:end].rstrip(_SPACE)
    for command in reversed(list(_SECTION_LAYOUT.finditer(tail))):
        if tail[command.end():].strip(_SPACE):
            break
        tail = tail[:command.start()].rstrip(_SPACE)
    return _Slot(start, start + len(tail), field, title, False)


def _read_source(source: Path) -> tuple[str, list[_Slot], set[str], int]:
    try:
        original = source.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise _unsupported("请上传 UTF-8 编码的 LaTeX 源文件") from error

    executable = mask_latex_code(original)
    _check_characters(executable)
    visible = _mask_comments(executable)
    matches = list(_MARKER.finditer(visible))
    approved_tags = {match.start() for match in matches if match["latex"]}
    if any(match.start() not in approved_tags for match in _JINJA_TAG.finditer(executable)):
        raise _unsupported("仅支持固定报告字段作为 LaTeX 占位符")
    packages = _validate(_MARKER.sub(lambda match: " " * len(match[0]), visible))

    document = []
    has_class = False
    for token in _TOKEN.finditer(visible):
        command = token["command"]
        if command == "documentclass" and not document:
            has_class = True
        elif command in {"begin", "end"}:
            name, arg_end = _argument(visible, token.end())
            if name == "document":
                document.append((command, token.start(), arg_end))
                if len(document) > 2:
                    break
    if [command for command, _, _ in document] != ["begin", "end"]:
        raise _unsupported("请提供含有 begin 和 end document 的完整 LaTeX 文档")
    if not has_class:
        raise _unsupported("请提供使用标准 LaTeX 或 CTeX 文档类的完整文档")
    (_, document_start, body_start), (_, body_end, _) = document

    slots = []
    for match in matches:
        name = match["plain"] or match["latex"]
        line_start = visible.rfind("\n", 0, match.start()) + 1
        line_end = visible.find("\n", match.end())
        line_end = len(visible) if line_end < 0 else line_end
        inline = (
            match.start() < body_start or bool(visible[line_start:match.start()].strip())
            or bool(visible[match.end():line_end].strip())
        )
        slots.append(_Slot(match.start(), match.end(), _LEGACY_FIELDS[name], name, inline, True))

    sections = _top_level_sections(visible, body_start, body_end)
    cover_end = sections[0][0] if sections else body_end
    slots.extend(_cover_spans(visible, body_start, cover_end, slots))
    for token in _TOKEN.finditer(visible, 0, cover_end):
        command = token["command"]
        if command in _STANDARD_COVER:
            argument = _group(visible, token.end())
            if argument and not _overlaps(slots, *argument):
                labeled = _cover_spans(visible, *argument, slots)
                slots.extend(labeled or [_Slot(*argument, _STANDARD_COVER[command], rf"\{command}", True)])
    for index, (_, heading_end, title) in enumerate(sections):
        next_section = sections[index + 1][0] if index + 1 < len(sections) else body_end
        slot = _section_slot(visible, heading_end, next_section, title, slots)
        if slot:
            slots.append(slot)
    return original, sorted(slots, key=lambda slot: slot.start), packages, document_start


def detect_latex_slots(source: Path) -> tuple[list[DetectedTemplateSlot], list[str]]:
    original, slots, _, _ = _read_source(source)
    if not slots:
        raise ApiError(422, "LATEX_TEMPLATE_NO_SLOTS", "未找到可校准的 LaTeX 封面字段、常用章节或占位符")
    detected = []
    for index, slot in enumerate(slots, start=1):
        line = original.count("\n", 0, slot.start) + 1
        detected.append(DetectedTemplateSlot(
            slot_key=f"tex_{index:03d}", location_desc=f"第 {line} 行 · {slot.label}",
            sample_text=" ".join(original[slot.start:slot.end].split())[:160], mapped_field=slot.field,
        ))
    return detected, []


_NAMED_ANCHOR = re.compile(r"(?m)^[ \t]*%[ \t]*labreport-slot[ \t]*:[ \t]*(?P<label>[^\r\n]+)")
_LEADING_BODY_LABEL = re.compile(r"\s*\\label[ \t]*\{[A-Za-z0-9:_.-]+\}")


def detect_latex_blank_slots(source: Path) -> list[TemplateSlotSpec]:
    original, legacy, packages, document_start = _read_source(source)
    visible = _mask_comments(mask_latex_code(original))
    document = []
    for token in _TOKEN.finditer(visible, document_start):
        if token["command"] in {"begin", "end"}:
            name, end = _argument(visible, token.end())
            if name == "document":
                document.append((token.start(), end))
    body_start, body_end = document[0][1], document[1][0]
    if any(slot.placeholder and slot.start < body_start for slot in legacy):
        return []  # Existing Jinja cover fields still use the V1 preamble renderer.

    spans = [(slot.start, slot.end, slot.label, slot.inline, slot.inline)
             for slot in legacy if slot.placeholder and body_start <= slot.start < body_end]
    anchors = list(_NAMED_ANCHOR.finditer(original, body_start, body_end))
    spans.extend((anchor.end(), anchor.end(), anchor["label"].strip(), False, False)
                 for anchor in anchors if anchor["label"].strip())
    headings = _top_level_sections(visible, body_start, body_end, include_subsections=True)
    for index, (_, start, title) in enumerate(headings):
        end = headings[index + 1][0] if index + 1 < len(headings) else body_end
        if any(start <= offset < end for offset, *_ in spans):
            continue
        label = _LEADING_BODY_LABEL.match(visible, start, end)
        if label:
            start = label.end()
        if not _SECTION_LAYOUT.sub("", visible[start:end]).strip() and title:
            spans.append((start, start, title, False, False))
    return [TemplateSlotSpec(
        slot_id=f"tex_slot_{index:03d}", label=label, slot_type="latex_anchor",
        locator=f"{start}:{end}", accepts_images=not inline and "graphicx" in packages,
        sample_style={"inline": inline}, required_fill=required,
    ) for index, (start, end, label, inline, required) in enumerate(sorted(spans), start=1)]


def _replacement(field: str, inline: bool) -> str:
    if field in SECTION_KEYS:
        expression = f"{field}.content"
        if not inline:
            return ("\n" + rf"\VAR{{{expression} | tex_rich}}" + "\n" + rf"\VAR{{blocks.codes({field}.code_blocks)}}" + "\n"
                    + rf"\VAR{{blocks.tables({field}.tables)}}" + "\n")
    elif field == "equipment":
        expression = "equipment | join('、')"
        if not inline:
            return "\n" + r"\VAR{blocks.equipment_list(equipment)}" + "\n"
    elif field == "steps":
        expression = "steps | map(attribute='description') | join('；')"
        if not inline:
            return "\n" + r"\VAR{blocks.report_steps(steps)}" + "\n"
    else:
        expression = field
    if inline:
        expression += r" | replace('\r', ' ') | replace('\n', ' ')"
    output = rf"\VAR{{{expression} | tex}}"
    return output if inline else f"\n{output}\n"


def calibrate_latex(source: Path, destination: Path, mappings: dict[str, str]) -> None:
    original, slots, packages, document_start = _read_source(source)
    edits = []
    known = {f"tex_{index:03d}": slot for index, slot in enumerate(slots, start=1)}
    if mappings.keys() - known.keys() or any(field not in _FIELDS | {"ignore"} for field in mappings.values()):
        raise ApiError(422, "INVALID_SLOT_MAPPING", "LaTeX 模版槽位或映射字段无效")
    for key, slot in known.items():
        field = mappings.get(key, slot.field)
        if field == "ignore" and not slot.placeholder:
            continue
        edits.append((slot.start, slot.end, "" if field == "ignore" else _replacement(field, slot.inline)))

    preamble = "" if "ctex" in packages else "\\usepackage[UTF8,scheme=plain]{ctex}\n"
    missing = [package for package in _REQUIRED_PACKAGES if package not in packages]
    if missing:
        preamble += rf"\usepackage{{{','.join(missing)}}}" + "\n"
    if preamble:
        edits.append((document_start, document_start, preamble))
    source_parts = [_BLOCK_IMPORT]
    offset = 0
    for start, end, value in sorted(edits):
        source_parts.extend((original[offset:start], value))
        offset = end
    source_parts.append(original[offset:])
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("".join(source_parts), encoding="utf-8")
