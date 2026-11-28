"""Report private data in a working tree, its Git staging area, or release assets."""

import argparse
import json
import os
import re
import stat
import subprocess
from collections.abc import Iterator
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
_EXCLUDED_DIRS = {
    ".git", ".venv", ".pytest_cache", "__pycache__", "node_modules", "build", "dist",
    ".mypy_cache", ".ruff_cache",
}
_PRIVATE_DATA = {
    ("contexts",), ("drafts",), ("guides",), ("logs",), ("outputs",), ("presets",),
    ("skills", "custom"), ("templates", "custom"), ("templates", "imports"), ("templates", "temp"),
}
_BINARY_SUFFIXES = {
    ".bmp", ".dll", ".doc", ".docx", ".exe", ".gif", ".ico", ".jpeg", ".jpg", ".pdf", ".png",
    ".ppt", ".pptx", ".pyc", ".pyd", ".svgz", ".ttf", ".webp", ".woff", ".woff2", ".xls", ".xlsx", ".zip",
}
_API_TOKEN = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
_BEARER = re.compile(r"\bBearer\s+([A-Za-z0-9._~+/-]{6,}={0,2})\b", re.IGNORECASE)
_KEY_ASSIGNMENT = re.compile(
    r"""(?<![\w\\])["']?(?P<key>(?:[A-Z0-9]+_)*api_key)["']?\s*[:=]\s*(?P<quote>["'])(?P<value>.*?)(?P=quote)""",
    re.IGNORECASE,
)
_ENV_KEY_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?(?:[A-Z0-9]+_)*API_KEY\s*=\s*([^\s#\"']+)", re.MULTILINE)
_ABSOLUTE_PATH = re.compile(r"(?i)(?:\b[A-Z]:[/\\]+(?:users|documents and settings)[/\\]+|(?<![\w:/])/(?:users|home|root)/)")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_PERSON_FIELD = re.compile(
    r"""(?<![\w.])["']?(?:student_name|instructor|teacher|supervisor|school(?:_name)?|university|姓名|指导教师|学校|院校)["']?\s*[:：=]\s*(?P<quote>["'])(?P<value>[^\W\d_][^"'\r\n]*)(?P=quote)""",
    re.IGNORECASE,
)
_STUDENT_ID = re.compile(r"""(?:\bstudent_id\b|学号)["']?\s*[:：=]\s*["']?([0-9]{6,20})(?![0-9])""", re.IGNORECASE)
_NEUTRAL_VALUE = re.compile(r"^(?:示例|样例|测试|某|通用|sample\b|example\b|test\b|demo\b)", re.IGNORECASE)
_NEUTRAL_EMAIL_DOMAINS = {"example.com", "example.org", "example.net"}


def nonempty_key_locations(value: object, path: str = "$") -> Iterator[str]:
    if isinstance(value, dict):
        for name, field in value.items():
            location = f"{path}.{name}"
            if name.casefold() == "api_key" and field is not None and field != "":
                yield location
            else:
                yield from nonempty_key_locations(field, location)
    elif isinstance(value, list):
        for index, field in enumerate(value):
            yield from nonempty_key_locations(field, f"{path}[{index}]")


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _git(directory: Path, *arguments: str) -> bytes:
    try:
        return subprocess.run(
            ["git", "-C", str(directory), *arguments], check=True, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=dict(os.environ),
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise OSError("无法读取 Git 数据，暂存区未完成审计") from error


def _in_source_checkout(directory: Path) -> bool:
    marker = directory / ".git"
    if not (marker.exists() or marker.is_symlink()):
        return False
    root = _git(directory, "rev-parse", "--show-toplevel")
    if Path(os.fsdecode(root.rstrip(b"\r\n"))).resolve() != directory:
        raise OSError("无法确认 Git 工作区，暂存区未完成审计")
    return True


def _private_file(path: Path) -> bool:
    parts = tuple(part.lower() for part in path.parts)
    if not parts or parts[-1] == ".gitkeep":
        return False
    if parts[-1].startswith(".env") or parts[-2:] in {("backend", "config.json"), ("data", "config.json")}:
        return True
    for index, part in enumerate(parts):
        tail = parts[index + 1:]
        if part == "data" and any(len(tail) > len(folder) and tail[:len(folder)] == folder for folder in _PRIVATE_DATA):
            return True
    return False


def _walk(directory: Path) -> Iterator[Path]:
    def propagate_error(error: OSError) -> None:
        raise error

    for folder, dirs, names in os.walk(directory, onerror=propagate_error):
        base = Path(folder)
        dirs[:] = sorted(name for name in dirs if name.lower() not in _EXCLUDED_DIRS and not _is_link((base / name).lstat()))
        yield from (base / name for name in sorted(names))


def _git_paths(data: bytes) -> Iterator[str]:
    for name in sorted(set(os.fsdecode(data).split("\0"))):
        if name and not any(part.lower() in _EXCLUDED_DIRS for part in Path(name).parts[:-1]):
            yield name


def _working_files(root: Path, checkout: bool, source_only: bool) -> Iterator[Path]:
    if checkout and source_only:
        tracked = _git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
        yield from (root / name for name in _git_paths(tracked))
    else:
        yield from _walk(root)


def _text_content(data: bytes) -> str | None:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    if b"\0" in data:
        return None
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _neutral_key(value: str, is_test: bool) -> bool:
    if not value.strip() or value in {"••••••••", "***"} or re.fullmatch(r"[A-Z][A-Z0-9_]*_KEY", value):
        return True
    return is_test and bool(re.fullmatch(r"(?:fixture-[a-z0-9_-]+|[a-z0-9_-]+-fixture)", value))


def _text_findings(path: Path, text: str) -> Iterator[tuple[int, str]]:
    is_test = path.name.startswith("test_") or any(part.lower() == "tests" for part in path.parts[:-1])
    matches = []
    matches.extend((match.start(), "疑似 API Key") for match in _API_TOKEN.finditer(text))
    for pattern in (_BEARER, _ENV_KEY_ASSIGNMENT):
        for match in pattern.finditer(text):
            if not _neutral_key(match[1], is_test):
                matches.append((match.start(), "疑似密钥或 Bearer 令牌"))

    keys = [match for match in _KEY_ASSIGNMENT.finditer(text) if not _neutral_key(match["value"], is_test)]
    if path.suffix.lower() == ".json":
        try:
            locations = list(nonempty_key_locations(json.loads(text)))
        except ValueError:
            matches.append((0, "JSON 无法解析"))
        else:
            if len(locations) == len(keys):
                matches.extend((match.start(), f"{location} 含非空 API Key") for match, location in zip(keys, locations))
                keys.clear()
            elif len(locations) > len(keys):
                matches.append((0, "JSON 含非空或格式异常的 API Key"))
    matches.extend((match.start(), "含非空 API Key") for match in keys)

    matches.extend((match.start(), "本机用户目录绝对路径") for match in _ABSOLUTE_PATH.finditer(text))
    for match in _EMAIL.finditer(text):
        domain = match[1].casefold()
        if domain not in _NEUTRAL_EMAIL_DOMAINS and not domain.endswith((".example", ".invalid", ".test", ".localhost")):
            matches.append((match.start(), "疑似个人邮箱"))
    for match in _STUDENT_ID.finditer(text):
        if match[1] != "20260000":
            matches.append((match.start(), "疑似真实学号"))
    for match in _PERSON_FIELD.finditer(text):
        value = match["value"].strip()
        if value and value not in {"学生姓名", "教师姓名", "指导教师"} and not _NEUTRAL_VALUE.match(value):
            matches.append((match.start(), "非中性的姓名或院校样例"))
    for position, reason in sorted(matches):
        yield text.count("\n", 0, position) + 1, reason


def _scan(path: Path, data: bytes | None, *, staged: bool = False) -> Iterator[str]:
    label = f"{path.as_posix()}（暂存区）" if staged else path.as_posix()
    if _private_file(path):
        yield f"{label}:1 私有配置或运行数据"
    if data is not None and path.suffix.lower() not in _BINARY_SUFFIXES:
        text = _text_content(data)
        if text is not None:
            for line, reason in _text_findings(path, text):
                yield f"{label}:{line} {reason}"


def audit(target: Path, *, source_only: bool = False) -> list[str]:
    target = target.absolute()
    if _is_link(target.lstat()):
        raise OSError("无法审计作为入口的符号链接或目录联接")
    if target.is_file():
        return list(_scan(Path(target.name), target.read_bytes()))

    issues = []
    checkout = _in_source_checkout(target)
    for path in _working_files(target, checkout, source_only):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        relative = path.relative_to(target)
        if _is_link(info) or not path.resolve().is_relative_to(target.resolve()):
            if checkout and source_only:
                issues.append(f"{relative.as_posix()}:1 发布范围含符号链接或目录联接")
            continue
        if stat.S_ISREG(info.st_mode):
            data = None if path.suffix.lower() in _BINARY_SUFFIXES else path.read_bytes()
            issues.extend(_scan(relative, data))

    if checkout:
        staged = _git(target, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
        for name in _git_paths(staged):
            path = Path(name)
            data = None if path.suffix.lower() in _BINARY_SUFFIXES else _git(target, "show", f":{name}")
            issues.extend(_scan(path, data, staged=True))
    return list(dict.fromkeys(issues))


def main() -> int:
    parser = argparse.ArgumentParser(description="检查工作区、Git 暂存区或发行资产中的私有数据")
    parser.add_argument("target", nargs="?", type=Path, default=PROJECT_ROOT)
    parser.add_argument("--source-only", action="store_true", help="Git 工作区仅检查待发布源码和暂存区")
    arguments = parser.parse_args()
    try:
        issues = audit(arguments.target, source_only=arguments.source_only)
    except (OSError, UnicodeError):
        print("FAIL: 无法完整审计指定路径或 Git 暂存区")
        return 1
    if issues:
        for issue in issues:
            print(f"FAIL: {issue}")
        return 1
    print("PASS: 可安全打包与上传")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
