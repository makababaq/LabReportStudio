import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Iterator
from uuid import uuid4

from docx import Document
from docx.text.paragraph import Paragraph
from jinja2 import DictLoader, StrictUndefined, TemplateError, TemplateSyntaxError, nodes
from jinja2.sandbox import SandboxedEnvironment
from PIL import Image, ImageOps

from .code_layout import _docx_line, insert_docx_code, latex_code, latex_word_code_regions, mask_latex_code, split_docx_code_rows
from .errors import ApiError
from .paths import BUNDLED_TEMPLATES
from .export_cleaning import sanitize_docx_document, sanitize_pdf_metadata, sanitize_tex_text
from .render_context import SECTION_KEYS, report_context
from .rich_text import Math, SUBHEADING, math_parts, safe_formula
from .sanitizer import strip_ai_markers
from .schemas import CodeBlock, CodeSnippetLine, LabReportDraft, LatexErrorDetail, StructuredTable, TemplateSlotSpec
from .system_tools import find_pandoc, find_xelatex

_TEX_ESCAPE = str.maketrans({
    "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
    "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
    "\\": r"\textbackslash{}",
})
_CODE_UNESCAPES = {value: chr(key) for key, value in _TEX_ESCAPE.items()} | {r"\ ": " "}
_CODE_ESCAPE_TOKEN = re.compile("|".join(map(re.escape, sorted(_CODE_UNESCAPES, key=len, reverse=True))))
_LITERAL_ESCAPE = re.compile(r"\\([\\&%$#_{}~^])")
_FIGURE_FILENAME = re.compile(r"img_[1-9][0-9]*\.jpg")
_REPORT_BLOCKS = BUNDLED_TEMPLATES / "report_blocks.tex.j2"
_XELATEX_TIMEOUT = 90
_PANDOC_TIMEOUT = 60
_MAX_TEMPLATE_OUTPUT = 4 * 1024 * 1024
_DATA_ATTRIBUTES = {
    "student_name", "student_id", "course_name", "class_name", "major", "instructor", "experiment_date", "content",
    "step_title", "description", "index", "index0", "first", "last", "figures", "img_id", "caption", "path",
    "table_id", "tables", "headers", "rows", "code_blocks",
}
_LOOP_FIELDS = {"steps", "equipment", "figures", "tables", "headers", "rows"}
_TEMPLATE_MACROS = {"report_steps", "equipment_list", "tables", "codes"}
_REPORT_ARGUMENTS = set(LabReportDraft.model_fields) | {"blocks", "loop"}
_PLANNED_ANCHOR = re.compile(r"(?m)^[ \t]*%[ \t]*labreport-body(?P<edge>-start|-end)?[ \t]*\r?$")
_TEX_ENVIRONMENT = re.compile(r"\\(begin|end)\s*\{([A-Za-z]+\*?)\}")
_TEX_PACKAGE = re.compile(r"\\usepackage(?:\s*\[[^\]]*\])?\s*\{([^}]+)\}")
_CJK = re.compile(r"[\u3400-\u9fff\U00020000-\U000323af]")


def _attribute_path(node: nodes.Node) -> tuple[str, ...]:
    if isinstance(node, nodes.Name):
        return (node.name,)
    if isinstance(node, nodes.Getattr):
        base = _attribute_path(node.node)
        return (*base, node.attr) if base else ()
    return ()


def _constant_args(node: nodes.Filter):
    return tuple(arg.value for arg in node.args) if all(isinstance(arg, nodes.Const) for arg in node.args) else None


def _check_jinja_templates(tree: nodes.Template) -> None:
    def invalid(node: nodes.Node) -> None:
        raise ApiError(422, "UNSUPPORTED_LATEX_SOURCE", "LaTeX 模板使用了不支持的 Jinja2 操作。", {"line": node.lineno})

    pending = [(tree, ())]
    while pending:
        node, loops = pending.pop()
        if isinstance(node, nodes.Import):
            if (node.target != "blocks" or node.with_context or not isinstance(node.template, nodes.Const)
                    or node.template.value != _REPORT_BLOCKS.name):
                invalid(node)
        elif isinstance(node, nodes.For):
            path = _attribute_path(node.iter)
            if (len(loops) >= 3 or not isinstance(node.target, nodes.Name) or node.target.name.startswith("_")
                    or node.target.name in {"blocks", "loop"} or not path or path[-1] not in _LOOP_FIELDS
                    or (loops and (len(path) < 2 or path[0] != loops[-1])) or node.recursive or node.test is not None):
                invalid(node)
            loops += (node.target.name,)
        elif isinstance(node, nodes.Call):
            path = _attribute_path(node.node)
            if (len(path) != 2 or path[0] != "blocks" or path[1] not in _TEMPLATE_MACROS
                    or len(node.args) != 1 or not _attribute_path(node.args[0]) or node.kwargs
                    or node.dyn_args is not None or node.dyn_kwargs is not None):
                invalid(node)
            pending.extend((arg, loops) for arg in node.args)
            continue
        elif isinstance(node, nodes.Filter):
            args = _constant_args(node)
            keywords = [(item.key, item.value.value if isinstance(item.value, nodes.Const) else None) for item in node.kwargs]
            plain = node.name in {"tex", "tex_rich", "length", "code_tex"} and args == () and not keywords
            if node.name == "code_tex" and _attribute_path(node.node)[-1:] != ("code_blocks",):
                invalid(node)
            join = node.name == "join" and args in (("、",), ("；",)) and not keywords
            replace = node.name == "replace" and args in (("\r", " "), ("\n", " ")) and not keywords
            map_field = node.name == "map" and args == () and keywords == [("attribute", "description")]
            if not (plain or join or replace or map_field) or node.dyn_args is not None or node.dyn_kwargs is not None:
                invalid(node)
        elif isinstance(node, nodes.Getattr):
            if node.attr not in _DATA_ATTRIBUTES:
                invalid(node)
        elif isinstance(node, nodes.Name):
            if node.name not in _REPORT_ARGUMENTS and node.name not in loops:
                invalid(node)
        elif not isinstance(node, (nodes.Template, nodes.Output, nodes.If, nodes.Not, nodes.TemplateData, nodes.Const, nodes.Keyword)):
            invalid(node)
        pending.extend((child, loops) for child in node.iter_child_nodes())


def _literal(text: str) -> str:
    return _LITERAL_ESCAPE.sub(r"\1", text).translate(_TEX_ESCAPE)


def tex(text: str) -> str:
    output = []
    for part in math_parts(text):
        if isinstance(part, Math):
            output.append(part.source if safe_formula(part.formula) else _literal(part.source))
        else:
            output.append(_literal(part))
    return "".join(output)


def _rich_parts(text: str) -> Iterator[str]:
    end = 0
    for heading in SUBHEADING.finditer(text):
        yield tex(text[end:heading.start()])
        yield rf"\subsubsection{{{tex(heading[1].strip())}}}"
        end = heading.end()
    yield tex(text[end:])


def tex_rich(text: str) -> str:
    return "".join(_rich_parts(text.replace("\r\n", "\n").replace("\r", "\n")))


def _code_literal(text: str) -> str:
    return text.translate(_TEX_ESCAPE)


def _latex_codes(blocks: list[dict], owner_title: str = "") -> str:
    return "\n".join(latex_code(CodeBlock.model_validate(block), _code_literal, owner_title=owner_title) for block in blocks)


def _latex_code_preamble(text: str) -> str:
    from .latex_template import _mask_comments

    visible = _mask_comments(mask_latex_code(text))
    document = re.search(r"\\begin\s*\{document\}", visible)
    if document is None:
        raise ApiError(422, "LATEX_BODY_ANCHOR_REQUIRED", "LaTeX 模板需要完整的 document 正文。")
    preamble = visible[:document.start()]
    packages = {name.strip() for declaration in _TEX_PACKAGE.findall(preamble) for name in declaration.split(",")}
    missing = []
    if "fvextra" not in packages:
        missing.append(r"\usepackage{fvextra}")
    ctex_class = re.search(r"\\documentclass(?:\s*\[[^\]]*\])?\s*\{ctex(?:art|book|rep)\}", preamble)
    if "ctex" not in packages and not ctex_class and _CJK.search(text):
        missing.append(r"\usepackage[UTF8,scheme=plain]{ctex}")
    if not missing:
        return text
    return text[:document.start()] + "\n".join(missing) + "\n" + text[document.start():]


def _block_insertion(visible: str, position: int) -> int:
    """Move an inline code insertion past its enclosing table/box, retaining prose in place."""
    stack = []
    for token in _TEX_ENVIRONMENT.finditer(visible):
        direction, environment = token.groups()
        if token.start() >= position:
            enclosing = [name for name in stack if name != "document"]
            if not enclosing:
                line_end = visible.find("\n", position)
                if direction == "end" and environment == "document" and (line_end < 0 or token.start() < line_end):
                    return token.start()
                return len(visible) if line_end < 0 else line_end + 1
            if direction == "end" and environment == enclosing[0] and len(enclosing) == 1:
                return token.end()
        if direction == "begin":
            stack.append(environment)
        elif stack and stack[-1] == environment:
            stack.pop()
    return len(visible)


def _backfill_standard_code_markers(template: str, context: dict) -> str:
    pending = []
    for key in SECTION_KEYS:
        if not context[key]["code_blocks"] or re.search(rf"\b{key}\.code_blocks\b", template):
            continue
        pattern = rf"\\VAR\{{\s*{key}\.content\s*\|\s*tex_rich\s*\}}"
        marker = rf"\VAR{{{key}.code_blocks | code_tex}}"
        template, substituted = re.subn(pattern, lambda match: match[0] + "\n" + marker, template, count=1)
        if not substituted:
            pending.append(marker)
    if any(step["code_blocks"] for step in context["steps"]) and not re.search(r"\b(?:report_steps|step\.code_blocks)\b", template):
        pending.append(r"\BLOCK{for step in steps}\VAR{step.code_blocks | code_tex}\BLOCK{endfor}")
    if not pending:
        return template
    source = re.search(r"\\end\s*\{document\}", template)
    if source is None:
        return template
    return template[:source.start()] + "\n" + "\n".join(pending) + "\n" + template[source.start():]


def _save_figure(source: Path, destination: Path) -> None:
    with Image.open(source) as original:
        rgba = ImageOps.exif_transpose(original).convert("RGBA")
        image = Image.new("RGB", rgba.size, "white")
        image.paste(rgba, mask=rgba.getchannel("A"))
        image.save(destination, format="JPEG", quality=90)


def _figure_path(img_id: str, source: Path, directory: Path, paths: dict[str, str]) -> str:
    if img_id not in paths:
        relative = f"figures/img_{len(paths) + 1}.jpg"
        target = directory / relative
        target.parent.mkdir(exist_ok=True)
        try:
            _save_figure(source, target)
        except (OSError, Image.DecompressionBombError) as error:
            raise ApiError(422, "INVALID_IMAGE", "无法读取报告引用的实验图片", {"img_id": img_id}) from error
        paths[img_id] = relative
    return paths[img_id]


def _slot_table(table: StructuredTable, escape: Callable[[str], str]) -> str:
    columns = max(len(table.headers), max(map(len, table.rows), default=0))
    if not columns:
        return escape(table.caption)
    spec = rf"p{{{0.82 / columns:.4f}\linewidth}}" * columns
    rows = [table.headers, *table.rows] if table.headers else table.rows
    body = "\n".join(" & ".join(escape(cell) for cell in row + [""] * (columns - len(row))) + r" \\" for row in rows)
    caption = escape(table.caption) + "\\par\n" if table.caption else ""
    return f"\\begin{{center}}\n{caption}\\begin{{tabular}}{{{spec}}}\n{body}\n\\end{{tabular}}\n\\end{{center}}"


def _render_slot_latex(
    draft: LabReportDraft, template_path: Path, destination: Path, images: dict[str, Path],
    slots_schema: list[TemplateSlotSpec],
) -> None:
    from .latex_template import _mask_comments, detect_latex_blank_slots

    source = template_path.read_bytes().decode("utf-8-sig")
    original_slots = detect_latex_blank_slots(template_path)
    locations = {item.locator for item in original_slots}
    if any(not isinstance(item.locator, str) for item in slots_schema):
        raise ApiError(500, "INVALID_TEMPLATE_SLOTS", "LaTeX 模版槽位与原始源文件不一致。")
    active = {item.locator: item for item in slots_schema if item.enabled}
    if active.keys() - locations:
        raise ApiError(500, "INVALID_TEMPLATE_SLOTS", "LaTeX 模版槽位与原始源文件不一致。")
    slot_contents = {slot.slot_id: slot for slot in draft.slots}
    paths: dict[str, str] = {}
    escape = tex if draft.generation_options.include_formulas else _literal
    edits = []
    has_code = False
    for spec in original_slots:
        start, end = map(int, spec.locator.split(":"))
        configured = active.get(spec.locator)
        slot = slot_contents.get(configured.slot_id) if configured is not None else None
        ordered = (slot, *slot.sub_items) if slot else ()
        contains_code = any(block.code_blocks for block in ordered)
        if contains_code and not configured.allow_code:
            raise ApiError(422, "INVALID_TEMPLATE_SLOT", "LaTeX 槽位不允许放置代码块。", {"slot_id": slot.slot_id})
        has_code |= contains_code
        if spec.sample_style.get("inline"):
            if slot and slot.sub_items:
                raise ApiError(422, "INVALID_TEMPLATE_SLOT", "LaTeX 行内槽位不支持多段子题。", {"slot_id": slot.slot_id})
            value = escape(" ".join(slot.content.splitlines())) if slot else ""
            if contains_code:
                code = "\n".join(latex_code(block, _code_literal) for block in slot.code_blocks)
                offset = _block_insertion(_mask_comments(mask_latex_code(source)), end)
                edits.append((offset, offset, "\n\n" + code + "\n"))
        else:
            blocks = []
            for item in ordered:
                if item is not slot:
                    blocks.append(r"\noindent\textbf{" + _literal(item.title) + r"}\par")
                if item.content:
                    blocks.append(escape(item.content))
                blocks.extend(latex_code(block, _code_literal, owner_title=getattr(item, "title", "")) for block in item.code_blocks)
                blocks.extend(_slot_table(table, escape) for table in item.tables)
                for figure in item.figures if configured.accepts_images else []:
                    path = _figure_path(figure.img_id, images[figure.img_id], destination.parent, paths)
                    caption = "\n\\par " + escape(figure.caption) if figure.caption else ""
                    dimensions = r"width=0.85\linewidth"
                    if configured.max_image_width_mm is not None:
                        with Image.open(destination.parent / path) as image:
                            height = configured.max_image_width_mm * image.height / image.width
                        dimensions += f", height={max(0.001, height):.3f}mm"
                    blocks.append("\\begin{center}\n" + rf"\includegraphics[{dimensions}, keepaspectratio]{{{path}}}" + caption + "\n\\end{center}")
            value = "\n\n" + "\n\n".join(blocks) + "\n" if blocks else ""
        edits.append((start, end, value))
    output = []
    offset = 0
    for start, end, value in sorted(edits, key=lambda item: item[:2]):
        if offset > start or start > end or end > len(source):
            raise ApiError(500, "INVALID_TEMPLATE_SLOTS", "LaTeX 模版槽位与原始源文件不一致。")
        output.extend((source[offset:start], value))
        offset = end
    output.append(source[offset:])
    rendered = "".join(output)
    destination.write_text(sanitize_tex_text(_latex_code_preamble(rendered) if has_code else rendered), encoding="utf-8", newline="")


def _planned_table(table: StructuredTable, escape: Callable[[str], str], booktabs: bool) -> str:
    columns = max(len(table.headers), max(map(len, table.rows), default=0))
    if columns == 0:
        return escape(table.caption)
    top, middle, bottom = (r"\toprule", r"\midrule", r"\bottomrule") if booktabs else (r"\hline",) * 3
    spec = rf"p{{{0.82 / columns:.4f}\linewidth}}" * columns

    def row(values: list[str]) -> str:
        return " & ".join(escape(value) for value in values + [""] * (columns - len(values))) + r" \\"

    caption = escape(table.caption) + "\\par\n" if table.caption else ""
    body = "\n".join([top, row(table.headers), middle, *(row(values) for values in table.rows), bottom])
    return f"\\begin{{center}}\n{caption}\\begin{{tabular}}{{{spec}}}\n{body}\n\\end{{tabular}}\n\\end{{center}}"


def _planned_body_extent(source: str, visible: str) -> tuple[int, int, set[str]]:
    opened = re.search(r"\\begin\s*\{document\}", visible)
    closed = re.search(r"\\end\s*\{document\}", visible)
    if opened is None or closed is None or opened.end() > closed.start():
        raise ApiError(422, "LATEX_BODY_ANCHOR_REQUIRED", "LaTeX 模板需要完整的 document 正文。")
    matches = list(_PLANNED_ANCHOR.finditer(source, opened.end(), closed.start()))
    if not matches:
        start = end = closed.start()
    elif len(matches) == 1 and matches[0]["edge"] is None:
        start = end = matches[0].end()
    elif [mark["edge"] for mark in matches] == ["-start", "-end"]:
        start, end = matches[0].end(), matches[1].start()
    else:
        raise ApiError(422, "INVALID_LATEX_BODY_ANCHOR", "请在 LaTeX 正文中使用单个插入锚点或成对的正文起止锚点。")
    packages = {name.strip() for item in re.findall(r"\\usepackage(?:\s*\[[^\]]*\])?\s*\{([^}]+)\}",
                                                   visible[:opened.start()]) for name in item.split(",")}
    return start, end, packages


def _render_planned_latex(
    draft: LabReportDraft, template_path: Path, destination: Path, images: dict[str, Path],
    slots_schema: list[TemplateSlotSpec] | None,
) -> None:
    from .latex_template import _mask_comments

    cover = LabReportDraft(draft_id=draft.draft_id, title=draft.title, template_id=draft.template_id,
                           cover_meta=draft.cover_meta, generation_options=draft.generation_options,
                           mode="template_slots" if slots_schema is not None else "standard")
    render_latex(cover, template_path, destination, {}, slots_schema=slots_schema)
    base = destination.read_bytes().decode("utf-8")
    start, end, packages = _planned_body_extent(base, _mask_comments(mask_latex_code(base)))
    if any(section.figures for section in draft.planned_sections) and "graphicx" not in packages:
        raise ApiError(422, "LATEX_GRAPHICX_REQUIRED", "请在此 LaTeX 模板的导言区加载 graphicx 宏包以使用结果图。")
    escape = tex if draft.generation_options.include_formulas else _literal
    paths: dict[str, str] = {}
    body = []
    for section in draft.planned_sections:
        command = "section" if section.level == 1 else "subsection"
        title = _literal(" ".join(section.title.splitlines()))
        body.extend((rf"\{command}{{{title}}}", escape(section.content)))
        body.extend(latex_code(block, _code_literal, owner_title=section.title) for block in section.code_blocks)
        for figure in section.figures:
            image = images.get(figure.img_id)
            if image is None:
                raise ApiError(422, "IMAGE_NOT_FOUND", "找不到报告引用的实验结果图。", {"img_id": figure.img_id})
            path = _figure_path(figure.img_id, image, destination.parent, paths)
            caption = "\n\\par " + _literal(figure.caption) if figure.caption else ""
            body.append("\\begin{center}\n" + rf"\includegraphics[width=0.85\linewidth, keepaspectratio]{{{path}}}"
                        + caption + "\n\\end{center}")
        body.extend(_planned_table(table, escape, "booktabs" in packages) for table in section.tables)
    output = base[:start] + "\n\n" + "\n\n".join(body) + "\n\n" + base[end:]
    if any(section.code_blocks for section in draft.planned_sections):
        output = _latex_code_preamble(output)
    destination.write_text(sanitize_tex_text(output), encoding="utf-8", newline="")


def render_latex(
    draft: LabReportDraft, template_path: Path, destination: Path, images: dict[str, Path],
    *, slots_schema: list[TemplateSlotSpec] | None = None,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    draft = strip_ai_markers(draft)
    if draft.mode == "guide_planned":
        _render_planned_latex(draft, template_path, destination, images, slots_schema)
        return
    if draft.mode == "template_slots" and slots_schema is not None:
        _render_slot_latex(draft, template_path, destination, images, slots_schema)
        return
    context = report_context(draft, images)
    has_code = any(context[key]["code_blocks"] for key in SECTION_KEYS) or any(step["code_blocks"] for step in context["steps"])
    figure_paths = {}
    for step in context["steps"]:
        for figure in step["figures"]:
            figure["path"] = _figure_path(figure["img_id"], figure.pop("source"), destination.parent, figure_paths)

    environment = SandboxedEnvironment(
        block_start_string=r"\BLOCK{", block_end_string="}",
        variable_start_string=r"\VAR{", variable_end_string="}",
        comment_start_string=r"\#{", comment_end_string="}",
        undefined=StrictUndefined, keep_trailing_newline=True, trim_blocks=True, lstrip_blocks=True,
    )
    environment.filters.update(tex=tex, tex_rich=tex_rich, code_tex=_latex_codes)
    environment.globals.clear()
    try:
        environment.loader = DictLoader({_REPORT_BLOCKS.name: _REPORT_BLOCKS.read_text(encoding="utf-8")})
        template_source = template_path.read_text(encoding="utf-8-sig")
        if has_code:
            template_source = _backfill_standard_code_markers(template_source, context)
        template = environment.parse(template_source)
        _check_jinja_templates(template)
        stream = environment.from_string(template).generate(context)
        fragments = []
        size = 0
        for fragment in stream:
            size += len(fragment)
            if size > _MAX_TEMPLATE_OUTPUT:
                raise ApiError(422, "LATEX_OUTPUT_TOO_LARGE", "LaTeX 模板渲染结果过大。")
            fragments.append(fragment)
        output = "".join(fragments)
    except TemplateSyntaxError as error:
        raise ApiError(422, "LATEX_TEMPLATE_ERROR", "无法渲染 LaTeX 模板", {"line": error.lineno, "reason": error.message}) from error
    except (OSError, UnicodeError, TemplateError) as error:
        raise ApiError(422, "LATEX_TEMPLATE_ERROR", "无法渲染 LaTeX 模板", {"reason": str(error)}) from error
    if has_code:
        output = _latex_code_preamble(output)
    destination.write_text(sanitize_tex_text(output), encoding="utf-8", newline="" if has_code else None)


def _ascii_temporary_directory() -> tempfile.TemporaryDirectory:
    configured_root = os.environ.get("LABREPORT_TEX_TMPDIR")
    candidates = (Path(configured_root),) if configured_root else (Path(tempfile.gettempdir()), Path.cwd())
    for root in candidates:
        try:
            resolved = root.resolve()
            if str(resolved).isascii():
                return tempfile.TemporaryDirectory(dir=resolved, prefix="labreport-")
        except OSError:
            continue
    raise ApiError(503, "LATEX_TEMP_UNAVAILABLE", "无法创建 LaTeX 编译目录，请将 LABREPORT_TEX_TMPDIR 设为可写的纯 ASCII 路径")


def _latex_error(source: str, log: str, message: str) -> LatexErrorDetail:
    file_error = re.search(r"(?mi)^[^\r\n]*\breport\.tex:(\d+):[ \t]*(.+)$", log)
    line_error = re.search(r"(?m)^l\.(\d+)\b", log)
    engine_error = re.search(r"(?m)^![ \t]*(.+)$", log)
    lines = source.splitlines()
    error_line = min(int(file_error[1] if file_error else line_error[1] if line_error else 0), len(lines))
    snippet = [
        CodeSnippetLine(line=i, text=lines[i - 1], highlight=i == error_line)
        for i in range(max(1, error_line - 3), min(len(lines), error_line + 3) + 1)
    ] if error_line else []
    return LatexErrorDetail(
        error_line=error_line,
        error_summary=file_error[2].strip() if file_error else engine_error[1].strip() if engine_error else message,
        code_snippet=snippet,
        log_tail=log[-6000:],
        broken_tex=source,
    )


def compile_latex(source: Path, destination: Path) -> LatexErrorDetail | None:
    xelatex = find_xelatex()
    if xelatex is None:
        raise ApiError(503, "XELATEX_UNAVAILABLE", "未找到 XeLaTeX，请安装 TeX Live 或 MiKTeX 并添加到 PATH")

    content = source.read_text(encoding="utf-8")
    with _ascii_temporary_directory() as temporary_dir:
        workdir = Path(temporary_dir)
        shutil.copyfile(source, workdir / "report.tex")
        images = source.parent / "figures"
        if images.is_dir():
            local_images = workdir / "figures"
            local_images.mkdir()
            for image in images.iterdir():
                if _FIGURE_FILENAME.fullmatch(image.name) and image.is_file() and not image.is_symlink():
                    shutil.copyfile(image, local_images / image.name)
        env = os.environ | {
            "openin_any": "p",
            "openout_any": "p",
            "TEMP": temporary_dir,
            "TMP": temporary_dir,
            "TMPDIR": temporary_dir,
        }
        args = [xelatex, "-interaction=nonstopmode", "-halt-on-error", "-file-line-error", "-no-shell-escape", "report.tex"]
        for _ in range(2):
            try:
                result = subprocess.run(
                    args, cwd=workdir, env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    encoding="utf-8", errors="replace", timeout=_XELATEX_TIMEOUT,
                )
            except subprocess.TimeoutExpired as error:
                output = error.stdout or ""
                log = output.decode("utf-8", errors="replace") if isinstance(output, bytes) else output
                return _latex_error(content, log, "XeLaTeX 编译超时")
            except OSError as error:
                raise ApiError(503, "XELATEX_UNAVAILABLE", "无法运行 XeLaTeX", {"reason": str(error)}) from error
            if result.returncode != 0:
                return _latex_error(content, result.stdout, "XeLaTeX 编译失败")

        pdf = workdir / "report.pdf"
        if not pdf.is_file() or pdf.stat().st_size == 0:
            return _latex_error(content, result.stdout, "XeLaTeX 未生成 PDF")
        destination.parent.mkdir(parents=True, exist_ok=True)
        sanitize_pdf_metadata(pdf)
        shutil.copyfile(pdf, destination)
    return None


def latex_to_docx(source: Path, destination: Path) -> None:
    pandoc = find_pandoc()
    if pandoc is None:
        raise ApiError(503, "PANDOC_UNAVAILABLE", "未找到 Pandoc，请安装并添加到 PATH")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="labreport-pandoc-") as temporary_dir:
        output = Path(temporary_dir) / "report.docx"
        pending_code = _prepare_pandoc_source(source, output.with_suffix(".tex"))
        input_source = output.with_suffix(".tex") if pending_code else source
        try:
            result = subprocess.run(
                [pandoc, "--from=latex", "--to=docx", "--output", str(output), str(input_source.resolve())],
                cwd=source.parent, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                errors="replace", timeout=_PANDOC_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ApiError(503, "PANDOC_CONVERSION_FAILED", "Pandoc 转换 Word 文档失败", {"reason": str(error)}) from error
        if result.returncode != 0 or not output.is_file():
            raise ApiError(422, "PANDOC_CONVERSION_FAILED", "Pandoc 转换 Word 文档失败", {"reason": result.stderr[-2000:]})
        if pending_code:
            _restore_pandoc_code(output, pending_code)
        else:
            document = Document(output)
            sanitize_docx_document(document)
            document.save(output)
        shutil.copyfile(output, destination)


def _prepare_pandoc_source(source: Path, staged: Path) -> dict[str, tuple[str, str, int, bool]]:
    text = source.read_bytes().decode("utf-8")
    regions = latex_word_code_regions(text)
    markers = {}
    output = []
    offset = 0
    for start, end, kind, code, first, numbered in regions:
        marker = f"LABREPORTCODE{uuid4().hex.upper()}"
        markers[marker] = (kind, code, first, numbered)
        output.extend((text[offset:start], f"\n\n{marker}\n\n"))
        offset = end
    if markers:
        output.append(text[offset:])
        staged.write_text("".join(output), encoding="utf-8", newline="")
    return markers


def _restore_pandoc_code(destination: Path, markers: dict[str, tuple[str, str, int, bool]]) -> None:
    document = Document(destination)
    for node in document._element.xpath(".//w:p"):
        paragraph = Paragraph(node, document)
        fragment = markers.pop(paragraph.text.strip(), None)
        if fragment is None:
            continue
        kind, code, first, numbered = fragment
        if kind != "code":
            code = _CODE_ESCAPE_TOKEN.sub(lambda match: _CODE_UNESCAPES[match[0]], code)
        if kind == "heading":
            _docx_line(paragraph.clear(), code, heading=True)
        else:
            insert_docx_code(node, document, CodeBlock(code_id="tex_code", code=code, show_line_numbers=numbered), first_line=first)
            node.getparent().remove(node)
    if markers:
        raise ApiError(422, "PANDOC_CONVERSION_FAILED", "转换后的 Word 文档找不到代码块位置。")
    split_docx_code_rows(document._element)
    sanitize_docx_document(document)
    document.save(destination)
