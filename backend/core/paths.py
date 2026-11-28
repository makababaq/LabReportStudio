"""Application paths shared by the source installation and portable builds."""

import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from .errors import ApiError


SOURCE_ROOT = Path(__file__).resolve().parents[2]
BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", SOURCE_ROOT)).resolve() if getattr(sys, "frozen", False) else SOURCE_ROOT
WRITABLE_ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else SOURCE_ROOT
FRONTEND_DIST_DIR = BUNDLE_ROOT / "frontend" / "dist"

SKILLS_DIR = Path("skills")
BUILTIN_SKILLS_DIR = SKILLS_DIR / "builtin"
CUSTOM_SKILLS_DIR = SKILLS_DIR / "custom"
TEMPLATES_DIR = Path("templates")
BUILTIN_TEMPLATES_DIR = TEMPLATES_DIR / "builtin"
CUSTOM_TEMPLATES_DIR = TEMPLATES_DIR / "custom"
TEMPLATE_IMPORTS_DIR = TEMPLATES_DIR / "imports"
PRESETS_DIR = Path("presets")
CONTEXTS_DIR = Path("contexts")
GUIDES_DIR = Path("guides")
DRAFTS_DIR = Path("drafts")
DRAFT_UPLOADS_DIR = DRAFTS_DIR / "uploads"
DRAFT_CODES_DIR = DRAFTS_DIR / "codes"
DRAFT_TEMP_DIR = DRAFTS_DIR / "temp"
OUTPUTS_DIR = Path("outputs")
LOGS_DIR = Path("logs")
DATA_DIRECTORIES = (
    BUILTIN_SKILLS_DIR, CUSTOM_SKILLS_DIR, BUILTIN_TEMPLATES_DIR, CUSTOM_TEMPLATES_DIR, TEMPLATE_IMPORTS_DIR,
    PRESETS_DIR, CONTEXTS_DIR, GUIDES_DIR, DRAFT_UPLOADS_DIR, DRAFT_CODES_DIR, DRAFT_TEMP_DIR, OUTPUTS_DIR, LOGS_DIR,
)
_WINDOWS_DEVICE = re.compile(r"(?:AUX|CON|NUL|PRN|COM[1-9¹²³]|LPT[1-9¹²³])(?:[.]|$)", re.IGNORECASE)


def resolve_data_root() -> Path:
    override = os.environ.get("LABREPORT_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return (Path(sys.executable).resolve().parent / "data").resolve()
    return (SOURCE_ROOT / "data").resolve()


DATA_ROOT = resolve_data_root()


def default_config_file(data_root: Path, *, allow_legacy_override: bool = False) -> Path:
    preferred = data_root / "config.json"
    if getattr(sys, "frozen", False):
        return preferred
    legacy = SOURCE_ROOT / "backend" / "config.json"
    if data_root == (SOURCE_ROOT / "data").resolve():
        return legacy if legacy.is_file() or not preferred.is_file() else preferred
    if allow_legacy_override and not preferred.is_file() and legacy.is_file():
        return legacy
    return preferred


def is_reparse_point(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


@dataclass(frozen=True)
class AppPaths:
    data_root: Path
    config_file: Path
    bundle_root: Path = BUNDLE_ROOT

    @classmethod
    def resolve(cls, data_dir: Path | None = None, config_path: Path | None = None) -> "AppPaths":
        root = data_dir.resolve() if data_dir is not None else resolve_data_root()
        config = config_path.resolve() if config_path is not None else default_config_file(
            root, allow_legacy_override=data_dir is None,
        )
        return cls(root, config)

    @property
    def builtin_assets(self) -> Path:
        legacy = self.bundle_root / "backend" / "builtin"
        return legacy if legacy.is_dir() else self.bundle_root / "data"

    @property
    def bundled_templates(self) -> Path:
        return self._bundled_directory("templates")

    @property
    def bundled_skills(self) -> Path:
        return self._bundled_directory("skills")

    @property
    def bundled_previews(self) -> Path:
        legacy = self.bundle_root / "backend" / "builtin" / "previews"
        return legacy if legacy.is_dir() else self.bundled_templates

    def _bundled_directory(self, kind: str) -> Path:
        legacy = self.bundle_root / "backend" / "builtin" / kind
        return legacy if legacy.is_dir() else self.bundle_root / "data" / kind / "builtin"

    @property
    def frontend_dist(self) -> Path:
        if self.bundle_root == BUNDLE_ROOT:
            return FRONTEND_DIST_DIR
        return self.bundle_root / "frontend" / "dist"

    @property
    def outputs(self) -> Path:
        return self.data_root / OUTPUTS_DIR

    @property
    def logs(self) -> Path:
        return self.data_root / LOGS_DIR

    @property
    def drafts(self) -> Path:
        return self.data_root / DRAFTS_DIR

    @property
    def drafts_temp(self) -> Path:
        return self.data_root / DRAFT_TEMP_DIR

    @property
    def guides(self) -> Path:
        return self.data_root / GUIDES_DIR

    @property
    def contexts(self) -> Path:
        return self.data_root / CONTEXTS_DIR

    @property
    def presets(self) -> Path:
        return self.data_root / PRESETS_DIR

    @property
    def custom_templates(self) -> Path:
        return self.data_root / CUSTOM_TEMPLATES_DIR

    @property
    def custom_skills(self) -> Path:
        return self.data_root / CUSTOM_SKILLS_DIR

    def ensure_directories(self) -> None:
        for relative in DATA_DIRECTORIES:
            (self.data_root / relative).mkdir(parents=True, exist_ok=True)
        self.config_file.parent.mkdir(parents=True, exist_ok=True)

    def effective_output_dir(self, custom_output_dir: str = "") -> Path:
        value = custom_output_dir.strip()
        if not value:
            return self.outputs
        if any(ord(character) < 32 for character in value):
            raise ApiError(422, "INVALID_OUTPUT_DIR", "导出目录包含无效控制字符。")
        try:
            supplied = Path(value).expanduser()
            if not supplied.is_absolute():
                raise ApiError(422, "INVALID_OUTPUT_DIR", "请输入导出目录的本地绝对路径。")
            if os.name == "nt":
                if not re.fullmatch(r"[A-Za-z]:", supplied.drive):
                    raise ApiError(422, "INVALID_OUTPUT_DIR", "导出目录须位于本地驱动器。")
                if any(part not in {".", ".."} and (
                    re.search(r'[<>:"|?*]', part) or part.endswith((".", " ")) or _WINDOWS_DEVICE.match(part)
                ) for part in supplied.parts[1:]):
                    raise ApiError(422, "INVALID_OUTPUT_DIR", "导出目录包含 Windows 不支持的路径名称。")
            candidate = Path(os.path.abspath(supplied))
            self._reject_protected_output(candidate)
            for component in (*reversed(candidate.parents), candidate):
                try:
                    info = component.lstat()
                except FileNotFoundError:
                    continue
                if is_reparse_point(info):
                    raise ApiError(422, "INVALID_OUTPUT_DIR", "导出目录及其上级目录须使用实际位置。")
                if not stat.S_ISDIR(info.st_mode):
                    raise ApiError(422, "INVALID_OUTPUT_DIR", "指定的导出路径不是目录。")
            return candidate
        except (OSError, RuntimeError, ValueError) as error:
            raise ApiError(422, "INVALID_OUTPUT_DIR", "无法访问指定的本地导出目录。") from error

    def _reject_protected_output(self, candidate: Path) -> None:
        protected = [
            self.config_file,
            self.data_root / TEMPLATES_DIR,
            self.data_root / SKILLS_DIR,
            self.drafts,
            self.guides,
            self.contexts,
            self.presets,
            self.logs,
            self.builtin_assets,
            self.frontend_dist,
        ]
        if os.name == "nt":
            protected.extend(Path(value) for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)")
                             if (value := os.environ.get(name)))
        else:
            protected.extend((Path("/etc"), Path("/usr"), Path("/System")))
        if candidate.parent == candidate or candidate == self.data_root or any(
            candidate.is_relative_to(root) for root in protected
        ):
            raise ApiError(422, "PROTECTED_OUTPUT_DIR", "请选择与系统、配置和应用缓存分开的导出目录。")

    def validate_output_dir(self, custom_output_dir: str) -> str:
        if not custom_output_dir.strip():
            return ""
        directory = self.effective_output_dir(custom_output_dir)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            checked = self.effective_output_dir(str(directory))
            with NamedTemporaryFile(dir=checked, prefix=".labreport-output-probe-") as probe:
                probe.write(b"\0")
                probe.flush()
        except OSError as error:
            raise ApiError(422, "OUTPUT_DIR_NOT_WRITABLE", "无法创建或写入指定的导出目录。") from error
        return str(directory)


_DEFAULT_PATHS = AppPaths(DATA_ROOT, default_config_file(DATA_ROOT, allow_legacy_override=True))
BUNDLED_TEMPLATES = _DEFAULT_PATHS.bundled_templates
BUNDLED_SKILLS = _DEFAULT_PATHS.bundled_skills
BUNDLED_PREVIEWS = _DEFAULT_PATHS.bundled_previews


def ensure_directories(paths: AppPaths | None = None) -> None:
    (paths or AppPaths.resolve()).ensure_directories()
