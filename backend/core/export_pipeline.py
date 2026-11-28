"""Prepare export-only figure numbers and references in document order."""

import re
from collections import defaultdict

from .render_context import SECTION_KEYS
from .schemas import LabReportDraft
from .word_structure import slot_payloads


_FIGURE_REFERENCE = re.compile(r"(?P<label>图\s*)(?P<number>\d+)(?!\d|[.．\-－–—]\s*\d)")
_CAPTION_PREFIX = re.compile(r"^\s*" + _FIGURE_REFERENCE.pattern)


def _document_blocks(draft: LabReportDraft):
    if draft.mode == "template_slots":
        for slot in draft.slots:
            for block in slot_payloads(slot):
                yield slot.parent_heading or slot.slot_id, block, "content"
    elif draft.mode == "guide_planned":
        for block in draft.planned_sections:
            yield block.section_id, block, "content"
    else:
        yield "", draft.objective, "content"
        yield "", draft.principle, "content"
        for step in draft.steps:
            yield step.step_id, step, "description"
        for key in SECTION_KEYS[2:]:
            yield "", getattr(draft, key), "content"


def renumber_figures_in_order(draft: LabReportDraft) -> LabReportDraft:
    """Keep the saved draft intact while numbering the images that will render."""
    if not any(getattr(block, "figures", ()) for _, block, _ in _document_blocks(draft)):
        return draft
    output = draft.model_copy(deep=True)
    blocks = list(_document_blocks(output))
    global_numbers: dict[int, set[int]] = defaultdict(set)
    group_numbers: dict[str, dict[int, set[int]]] = defaultdict(lambda: defaultdict(set))
    next_number = 0
    for group, block, _ in blocks:
        for figure in getattr(block, "figures", ()):
            next_number += 1
            prefix = _CAPTION_PREFIX.match(figure.caption)
            old_number = int(prefix["number"]) if prefix else figure.fig_num
            if old_number is not None:
                global_numbers[old_number].add(next_number)
                group_numbers[group][old_number].add(next_number)
            figure.fig_num = next_number

    for group, block, content_field in blocks:
        local_numbers = group_numbers[group]

        def rewrite(text: str) -> str:
            def replace(match: re.Match[str]) -> str:
                old = int(match["number"])
                targets = global_numbers.get(old, ())
                if len(targets) > 1:
                    targets = local_numbers.get(old, ())
                if len(targets) == 1:
                    return f"{match['label']}{next(iter(targets))}"
                return match[0]

            # The callback reads only the original text. Swapped numbers are never rematched.
            return _FIGURE_REFERENCE.sub(replace, text)

        setattr(block, content_field, rewrite(getattr(block, content_field)))
        for field in ("title", "step_title"):
            if hasattr(block, field):
                setattr(block, field, rewrite(getattr(block, field)))
        for table in block.tables:
            table.caption = rewrite(table.caption)
            table.headers = [rewrite(header) for header in table.headers]
            table.rows = [[rewrite(cell) for cell in row] for row in table.rows]
        for figure in getattr(block, "figures", ()):
            prefix = _CAPTION_PREFIX.match(figure.caption)
            if prefix:
                figure.caption = (
                    figure.caption[:prefix.start("number")] + str(figure.fig_num) + rewrite(figure.caption[prefix.end():])
                )
            else:
                caption = rewrite(figure.caption)
                figure.caption = f"图 {figure.fig_num} {caption}".rstrip()
    return output
