import logging
import re
from pathlib import Path

import yaml
from pydantic import TypeAdapter

from .paths import BUILTIN_SKILLS_DIR, BUILTIN_TEMPLATES_DIR, CUSTOM_SKILLS_DIR, CUSTOM_TEMPLATES_DIR, TEMPLATES_DIR
from .schemas import SkillItem, TemplateItem, TemplateSlotSpec
from .storage import lock_asset_directory
from .template_cache import with_template_preview


logger = logging.getLogger(__name__)
HEADINGS = {
    "核心原则": "principles",
    "占位符协议": "principles",
    "排版与书写细则": "principles",
    "正文与图注细则": "principles",
    "原则": "principles",
    "principles": "principles",
    "禁止行为": "prohibitions",
    "禁忌清单": "prohibitions",
    "禁止事项": "prohibitions",
    "prohibitions": "prohibitions",
    "反例": "example_bad",
    "example_bad": "example_bad",
    "正例": "example_good",
    "example_good": "example_good",
}
LIST_MARKER = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)")
_SLOT_SCHEMA = TypeAdapter(list[TemplateSlotSpec])


def _markdown_fields(body: str) -> dict[str, list[str] | str]:
    sections: dict[str, list[str]] = {}
    field = None
    for line in body.splitlines():
        if heading := re.match(r"^#{1,6}\s+(.+?)\s*$", line):
            field = HEADINGS.get(heading[1].casefold())
        elif field is not None:
            sections.setdefault(field, []).append(line)

    return {
        field: "\n".join(lines).strip()
        if field.startswith("example_")
        else [LIST_MARKER.sub("", line).strip() for line in lines if LIST_MARKER.match(line)]
        for field, lines in sections.items()
    }


def split_skill_markdown(markdown: str) -> tuple[dict, str]:
    lines = markdown.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValueError("缺少 YAML 头部")
    end = next((index for index, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), None)
    if end is None:
        raise ValueError("YAML 头部未关闭")

    metadata = yaml.safe_load("".join(lines[1:end]))
    if not isinstance(metadata, dict):
        raise ValueError("YAML 头部必须为字段映射")
    return metadata, "".join(lines[end + 1:])


def parse_skill(markdown: str, *, readonly: bool) -> SkillItem:
    metadata, body = split_skill_markdown(markdown)
    return SkillItem.model_validate({
        **_markdown_fields(body),
        **metadata,
        "readonly": readonly,
        "raw_markdown": body,
    })


def skill_files_by_id(data_dir: Path) -> dict[str, tuple[Path, SkillItem]]:
    """Resolve catalog IDs to their files while the caller holds the custom directory lock."""
    skills: dict[str, tuple[Path, SkillItem]] = {}
    for folder in ("builtin", "custom"):
        for path in sorted((data_dir / (BUILTIN_SKILLS_DIR if folder == "builtin" else CUSTOM_SKILLS_DIR)).glob("*.md")):
            if path.is_symlink():
                continue
            try:
                skill = parse_skill(path.read_bytes().decode("utf-8-sig"), readonly=(folder == "builtin"))
            except (OSError, ValueError, yaml.YAMLError) as error:
                logger.warning("跳过无法读取的 Skill %s (%s)", path.name, type(error).__name__)
                continue
            skills.setdefault(skill.id, (path, skill))
    return skills


def list_skills(data_dir: Path) -> list[SkillItem]:
    with lock_asset_directory(data_dir / CUSTOM_SKILLS_DIR):
        skills = [skill for _, skill in skill_files_by_id(data_dir).values()]
    return sorted(skills, key=lambda skill: (skill.priority, skill.id))


def template_file(data_dir: Path, template: TemplateItem) -> Path:
    if template.engine == "doc_native":
        return data_dir / CUSTOM_TEMPLATES_DIR / template.id / "source.doc"
    suffix = ".docx" if template.engine == "docx" else ".tex.j2"
    base = data_dir / TEMPLATES_DIR
    if template.readonly:
        return base / "builtin" / f"{template.id}{suffix}"
    return base / "custom" / template.id / f"template{suffix}"


def native_template_file(data_dir: Path, template: TemplateItem) -> Path:
    path = template_file(data_dir, template)
    if template.engine == "doc_native":
        return path
    return path.with_name("source.docx" if template.engine == "docx" else "source.tex")


def template_source_file(data_dir: Path, template: TemplateItem) -> Path:
    if template.mode == "template_slots":
        return native_template_file(data_dir, template)
    return template_file(data_dir, template)


def list_templates(data_dir: Path) -> list[TemplateItem]:
    builtin_dir = data_dir / BUILTIN_TEMPLATES_DIR
    slots = [
        "title", "cover_meta", "objective", "principle", "equipment", "steps",
        "data_analysis", "conclusion_and_error",
    ]
    templates = (
        (
            "builtin_docx_table", "表格式实验报告", "docx", "table", ".docx",
            "含封面信息与表格化章节的 Word 实验报告。",
        ),
        (
            "builtin_latex_paper", "论文式实验报告", "latex", "paper", ".tex.j2",
            "支持中文排版、公式与三线表的 LaTeX 实验报告。",
        ),
    )
    items = [
        with_template_preview(data_dir, TemplateItem(
            id=template_id,
            name=name,
            engine=engine,
            layout_type=layout,
            readonly=True,
            desc=description,
            thumbnail_url=f"/static/templates/builtin/{template_id}.png",
            slots=slots,
        ))
        for template_id, name, engine, layout, extension, description in templates
        if (builtin_dir / f"{template_id}{extension}").is_file()
    ]
    custom_dir = data_dir / CUSTOM_TEMPLATES_DIR
    for folder in sorted(custom_dir.iterdir()) if custom_dir.is_dir() else ():
        if (not re.fullmatch(r"custom_[0-9a-f]{32}", folder.name) or folder.is_symlink() or not folder.is_dir()
                or folder.resolve().parent != custom_dir.resolve()):
            continue
        try:
            metadata = TemplateItem.model_validate_json((folder / "template.json").read_bytes())
            path = template_file(data_dir, metadata)
            if metadata.id != folder.name or metadata.readonly or not path.is_file() or path.is_symlink():
                continue
            if metadata.mode == "template_slots":
                original = native_template_file(data_dir, metadata)
                schema = folder / "slots_schema.json"
                if not original.is_file() or original.is_symlink() or schema.is_symlink():
                    continue
                slots = _SLOT_SCHEMA.validate_json(schema.read_bytes())
                if len(slots) != len({slot.slot_id for slot in slots}):
                    continue
                metadata.slots_schema = slots
            items.append(with_template_preview(data_dir, metadata))
        except (OSError, ValueError) as error:
            logger.warning("跳过无法读取的模版 %s (%s)", folder.name, type(error).__name__)
    return items
