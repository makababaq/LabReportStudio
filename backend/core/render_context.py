from pathlib import Path

from .errors import ApiError
from .rich_text import SUBHEADING
from .schemas import LabReportDraft

SECTION_KEYS = ("objective", "principle", "data_analysis", "conclusion_and_error")


def report_context(draft: LabReportDraft, images: dict[str, Path]) -> dict:
    context = draft.model_dump()
    table_groups = [context[key]["tables"] for key in SECTION_KEYS]
    if not draft.generation_options.allow_subheadings:
        for key in SECTION_KEYS:
            content = context[key]["content"].replace("\r\n", "\n").replace("\r", "\n")
            context[key]["content"] = SUBHEADING.sub(r"\1", content)

    for index, step in enumerate(context["steps"], start=1):
        step["index"] = index
        if not draft.generation_options.allow_subheadings:
            description = step["description"].replace("\r\n", "\n").replace("\r", "\n")
            step["description"] = SUBHEADING.sub(r"\1", description)
        table_groups.append(step["tables"])
        for figure in step["figures"]:
            img_id = figure["img_id"]
            if img_id not in images or not images[img_id].is_file():
                raise ApiError(422, "IMAGE_NOT_FOUND", "找不到报告引用的实验图片", {"img_id": img_id})
            figure["source"] = images[img_id]

    for tables in table_groups:
        for table in tables:
            headers = table["headers"]
            rows = table["rows"]
            columns = max(1, len(headers), max(map(len, rows), default=0))
            table["headers"] = headers + [""] * (columns - len(headers))
            table["rows"] = [row + [""] * (columns - len(row)) for row in rows]

    return context
