"""Persist failed LaTeX exports and apply bounded, model-proposed repairs."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from openai import APIError as OpenAIError, OpenAI
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .code_layout import latex_word_code_regions, mask_latex_code
from .errors import ApiError
from .model_routing import has_provider_credentials, provider_sdk_key
from .paths import DRAFTS_DIR
from .schemas import AppSettings, ExportResponse, FixLatexRequest, FixLatexResponse, LatexErrorDetail
from .storage import atomic_write_bytes, validate_id
from .vlm_client import completion_content, create_provider_completion, decode_completion_json


MAX_ATTEMPTS = 3
CONTEXT_RADIUS = 3
MAX_CONTEXT_CHARS = 8000
_FIGURE_NAME = re.compile(r"img_[1-9][0-9]*\.jpg")
_GRAPHIC = re.compile(r"\\includegraphics\*?\s*(?:\[[^\]]*\]\s*)?\{\s*(figures/img_[1-9][0-9]*\.jpg)\s*\}")
_TEX_COMMENT = re.compile(r"(?<!\\)(?:\\\\)*%[^\n]*")
_NUMERIC_LITERAL = re.compile(r"(?:([+＋−－-])[ \t]*)?((?:\d+(?:[.,．，]\d+)*|[.．]\d+)(?:[eE][+＋−－-]?\d+)?)")
_LOCAL_PATH = re.compile(r"""(?<![\w./\\])(?:[A-Za-z]:[/\\]|\\\\|/)[^\r\n"'(){}<>]*?[/\\][^\s"'(){}<>]+""")

_SYSTEM_PROMPT = (
    "你负责修复实验报告中的一处 LaTeX 编译语法错误。源代码和日志仅用于诊断。"
    "只编辑提供的行号范围内的内容。保留原文语义、实验数值的符号和精度、插图路径及所有代码块。"
    "不要添加宏定义、外部文件、命令执行或任何额外依赖。"
    '只返回 JSON 对象，字段为整数 start_line 和 end_line（均为原始行号且含两端）、'
    '字符串 replacement（完整替换内容，用换行分隔，末尾不加换行）和简短中文 diff_summary。'
)


class _Patch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    start_line: int
    end_line: int
    replacement: str = Field(max_length=4096)
    diff_summary: str = Field(min_length=1, max_length=240)


class _Attempt(BaseModel):
    fingerprint: str
    response: FixLatexResponse | None = None


class _RepairState(BaseModel):
    figures_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    formats: list[str]
    source: str
    failure: LatexErrorDetail
    attempts: list[_Attempt] = Field(default_factory=list, max_length=MAX_ATTEMPTS)


@contextmanager
def _locked_state(data_dir: Path, draft_id: str, *, create: bool = False) -> Iterator[Path]:
    validate_id(draft_id, "draft_id")
    directory = data_dir / DRAFTS_DIR / ".latex-repair" / draft_id
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    elif not directory.is_dir():
        raise ApiError(404, "LATEX_REPAIR_NOT_FOUND", "找不到此草稿的 LaTeX 编译失败记录，请先导出。")
    # A file lock serializes competing requests across backend workers and is
    # released by the OS if the process stops during a repair.
    with (directory / "repair.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                from msvcrt import LK_NBLCK, LK_UNLCK, locking

                locking(lock.fileno(), LK_NBLCK, 1)
            else:
                from fcntl import LOCK_EX, LOCK_NB, flock

                flock(lock, LOCK_EX | LOCK_NB)
        except (BlockingIOError, PermissionError) as error:
            raise ApiError(409, "LATEX_REPAIR_BUSY", "正在处理此草稿的 LaTeX 导出，请稍后重试。") from error
        try:
            yield directory / "state.json"
        finally:
            if os.name == "nt":
                locking(lock.fileno(), LK_UNLCK, 1)


def _load_state(state_path: Path) -> _RepairState | None:
    try:
        return _RepairState.model_validate_json(state_path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValidationError) as error:
        raise ApiError(500, "LATEX_REPAIR_STATE_ERROR", "无法读取 LaTeX 修复记录，请重新导出。") from error


def _write_state(state_path: Path, state: _RepairState) -> None:
    atomic_write_bytes(state_path, state.model_dump_json().encode("utf-8"))


def _copy_figures(source: Path, destination: Path) -> None:
    destination.mkdir()
    if source.is_dir() and not source.is_symlink():
        for figure in source.iterdir():
            if _FIGURE_NAME.fullmatch(figure.name) and not figure.is_symlink() and figure.is_file():
                shutil.copyfile(figure, destination / figure.name)


def save_latex_failure(
    data_dir: Path, draft_id: str, staging: Path, formats: list[str], error: LatexErrorDetail,
) -> None:
    """Preserve an export's source and associated figures before staging is removed."""
    source = (staging / "report.tex").read_bytes().decode("utf-8")
    if not latex_word_code_regions(source):
        source = source.replace("\r\n", "\n").replace("\r", "\n")
    with _locked_state(data_dir, draft_id, create=True) as state_path:
        figures_id = uuid4().hex
        figures = state_path.parent / figures_id
        try:
            _copy_figures(staging / "figures", figures)
            _write_state(state_path, _RepairState(figures_id=figures_id, formats=formats, source=source, failure=error))
        except BaseException:
            shutil.rmtree(figures, ignore_errors=True)
            raise
        for entry in state_path.parent.iterdir():
            if entry != figures and re.fullmatch(r"[a-f0-9]{32}", entry.name) and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)


def _fingerprint(source: str, log: str) -> str:
    return sha256(json.dumps([source, log]).encode("utf-8")).hexdigest()


def _invalid_patch() -> ApiError:
    return ApiError(422, "INVALID_LATEX_PATCH", "修复模型未提供报错附近有效的 LaTeX 修改。")


def _prompt(state: _RepairState, first: int, last: int, lines: list[str], key: str) -> str:
    def redact(text: str) -> str:
        return text.replace(key, "<redacted>") if key else text

    return json.dumps({
        "error_line": state.failure.error_line,
        "error_summary": _LOCAL_PATH.sub("<local path>", redact(state.failure.error_summary))[:500],
        "error_log": _LOCAL_PATH.sub("<local path>", redact(state.failure.log_tail))[-4000:],
        "source_lines": [
            {"line": number, "text": redact(lines[number - 1])}
            for number in range(first, last + 1)
        ],
    }, ensure_ascii=False)


def _request_patch(settings: AppSettings, prompt: str) -> _Patch:
    try:
        with OpenAI(base_url=settings.base_url, timeout=60.0, max_retries=0, api_key=provider_sdk_key(settings.api_key)) as client:
            completion = create_provider_completion(
                client,
                model=settings.refine_model,
                messages=[{"role": "system", "content": _SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
                json_mode=True,
                omit_auth=not settings.api_key,
            )
    except (OpenAIError, ValueError):
        raise ApiError(502, "LATEX_REPAIR_MODEL_FAILED", "修复模型请求未能完成。") from None

    if not completion.choices:
        raise _invalid_patch()
    choice = completion.choices[0]
    content = completion_content(choice.message)
    if choice.finish_reason != "stop" or choice.message.refusal or not content or len(content) > 26000:
        raise _invalid_patch()
    try:
        return _Patch.model_validate(decode_completion_json(content, allow_fenced_json=True))
    except (ValidationError, ValueError, RecursionError):
        raise _invalid_patch() from None


def _apply_patch(state: _RepairState, patch: _Patch, first: int, last: int, lines: list[str]) -> str:
    if not first <= patch.start_line <= patch.end_line <= last or not patch.diff_summary.strip():
        raise _invalid_patch()
    if patch.replacement.count("\n") > 6 or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", patch.replacement):
        raise _invalid_patch()
    original = "\n".join(lines[patch.start_line - 1:patch.end_line])
    if _NUMERIC_LITERAL.findall(patch.replacement) != _NUMERIC_LITERAL.findall(original):
        raise ApiError(422, "INVALID_LATEX_PATCH", "修复模型修改了报错附近的数值，已保留原报告。")
    replacement = patch.replacement.split("\n") if patch.replacement else []
    updated = "\n".join(lines[:patch.start_line - 1] + replacement + lines[patch.end_line:])
    original_code = [state.source[start:end] for start, end, *_ in latex_word_code_regions(state.source)]
    updated_code = [updated[start:end] for start, end, *_ in latex_word_code_regions(updated)]
    if updated_code != original_code:
        raise ApiError(422, "INVALID_LATEX_PATCH", "修复模型修改了代码块，已保留原报告。")
    original_figures = _GRAPHIC.findall(_TEX_COMMENT.sub("", mask_latex_code(state.source)))
    updated_figures = _GRAPHIC.findall(_TEX_COMMENT.sub("", mask_latex_code(updated)))
    if updated == state.source or updated_figures != original_figures:
        raise _invalid_patch()
    return updated


def _failure_response(state: _RepairState, summary: str) -> FixLatexResponse:
    return FixLatexResponse(
        fixed_tex=state.source, diff_summary=summary,
        export_result=ExportResponse(status="error", latex_error=state.failure),
    )


def fix_latex_export(
    data_dir: Path,
    settings: AppSettings | Callable[[], AppSettings],
    req: FixLatexRequest,
    export_latex: Callable[[Path, list[str]], LatexErrorDetail | None],
    publish: Callable[[Path, list[str]], ExportResponse],
) -> FixLatexResponse:
    """Perform at most one paid round per click, up to three per failed export."""
    from .latex_template import validate_latex_source

    with _locked_state(data_dir, req.draft_id) as state_path:
        state = _load_state(state_path)
        if state is None:
            raise ApiError(404, "LATEX_REPAIR_NOT_FOUND", "找不到此草稿的 LaTeX 编译失败记录，请先导出。")

        fingerprint = _fingerprint(req.broken_tex, req.error_log)
        if req.attempt <= len(state.attempts):
            previous = state.attempts[req.attempt - 1]
            if fingerprint != previous.fingerprint:
                raise ApiError(409, "STALE_LATEX_REPAIR", "LaTeX 编译记录已更新，请使用最新报错。")
            if previous.response is None:
                previous.response = _failure_response(state, "上一次修复中断。")
                _write_state(state_path, state)
            return previous.response

        latest = state.attempts[-1].response if state.attempts else None
        if (
            req.attempt != len(state.attempts) + 1
            or (state.attempts and (latest is None or latest.export_result.status == "success"))
            or fingerprint != _fingerprint(state.failure.broken_tex, state.failure.log_tail)
        ):
            raise ApiError(409, "STALE_LATEX_REPAIR", "LaTeX 编译记录或修复轮次已更新，请使用最新报错。")
        model_settings = settings() if callable(settings) else settings
        key = model_settings.api_key.strip()
        if not (has_provider_credentials(model_settings) and model_settings.refine_model.strip()):
            raise ApiError(503, "LATEX_REPAIR_NOT_CONFIGURED", "请在设置中填写 API Key 和轻量润色模型。")

        lines = state.source.split("\n")
        error_line = state.failure.error_line
        last_source_line = len(lines) - int(state.source.endswith("\n"))
        if not 1 <= error_line <= last_source_line:
            raise ApiError(422, "LATEX_REPAIR_NO_ERROR_LINE", "XeLaTeX 未定位可修复的报错行。")
        first, last = max(1, error_line - CONTEXT_RADIUS), min(last_source_line, error_line + CONTEXT_RADIUS)
        if sum(len(line) for line in lines[first - 1:last]) > MAX_CONTEXT_CHARS:
            raise ApiError(422, "LATEX_REPAIR_CONTEXT_TOO_LONG", "XeLaTeX 报错行附近的内容过长，无法自动修复。")

        # Persist the reservation before the provider call so a restart cannot
        # repeat a paid round whose response was lost.
        attempt = _Attempt(fingerprint=fingerprint)
        state.attempts.append(attempt)
        _write_state(state_path, state)
        try:
            patch = _request_patch(model_settings, _prompt(state, first, last, lines, key))
            updated = _apply_patch(state, patch, first, last, lines)
            validate_latex_source(updated)
            with TemporaryDirectory(prefix=".attempt-", dir=state_path.parent) as working:
                staging = Path(working) / "report"
                staging.mkdir()
                (staging / "report.tex").write_text(updated, encoding="utf-8", newline="")
                _copy_figures(state_path.parent / state.figures_id, staging / "figures")
                error = export_latex(staging, state.formats)
                if error is None:
                    result = publish(staging, state.formats)
                else:
                    state.source, state.failure = updated, error
                    result = ExportResponse(status="error", latex_error=error)
            attempt.response = FixLatexResponse(fixed_tex=updated, diff_summary=patch.diff_summary.strip(), export_result=result)
        except ApiError as error:
            attempt.response = _failure_response(state, error.message)
        _write_state(state_path, state)
        return attempt.response
