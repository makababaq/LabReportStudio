import json
import os
import platform
import re
import shutil
import stat
import subprocess
from collections.abc import Iterable
from pathlib import Path
from threading import Lock

from httpx import Client, HTTPStatusError, InvalidURL, RequestError, TimeoutException, URL

from .errors import ApiError
from .export_locations import external_export_target
from .paths import AppPaths, OUTPUTS_DIR
from .schemas import AppConfig, AppSettings, EnvCheckResponse, EnvToolStatus, ProviderConfig, SystemOpenRequest, default_provider_presets
from .storage import (
    atomic_write_bytes, complete_provider_presets, has_explicit_model_routing, legacy_provider_config,
    load_settings, read_provider_config, read_settings, read_settings_document, read_stored_settings, settings_overrides,
)


API_KEY_MASK = "••••••••"
_KEY_MASKS = {API_KEY_MASK, "***"}
_SETTINGS_LOCK = Lock()
_REPORT_EXTENSIONS = {".doc", ".docx", ".pdf", ".tex"}


def _masked(settings: AppSettings) -> AppSettings:
    return settings.model_copy(update={"api_key": API_KEY_MASK if settings.api_key else ""})


def public_settings(config_path: Path) -> AppSettings:
    return _masked(load_settings(config_path))


def _masked_provider_config(config: AppConfig) -> AppConfig:
    providers = [
        item.model_copy(update={"api_key": API_KEY_MASK if item.api_key else ""})
        for item in config.providers
    ]
    return config.model_copy(update={
        "api_key": API_KEY_MASK if config.api_key else "",
        "providers": providers,
    })


def public_provider_config(config_path: Path) -> AppConfig:
    return _masked_provider_config(read_provider_config(config_path).model_copy(update=settings_overrides()))


def _provider_url(base_url: str) -> URL:
    try:
        url = URL(base_url.strip())
    except InvalidURL:
        raise ApiError(422, "INVALID_API_BASE_URL", "请输入有效的 HTTP 或 HTTPS API 地址。") from None
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
        raise ApiError(422, "INVALID_API_BASE_URL", "请输入有效的 HTTP 或 HTTPS API 地址，且不含凭据、查询参数或片段。")
    return url


def _origin(base_url: str) -> tuple[str, str, int | None]:
    url = _provider_url(base_url)
    return url.scheme, url.host, url.port


def _require_key_for_origin(key: str, before: str, after: str) -> None:
    if key and before != after and _origin(before) != _origin(after):
        raise ApiError(422, "SETTINGS_KEY_REENTRY_REQUIRED", "API 服务地址已变更，请重新输入该服务的 API Key。")


def _validate_candidate(settings: AppSettings, current: AppSettings, overrides: dict[str, str]) -> None:
    _provider_url(settings.base_url)
    if settings.api_key == API_KEY_MASK:
        _require_key_for_origin(current.api_key, current.base_url, settings.base_url)
    env_key = overrides.get("api_key")
    if env_key and settings.api_key != env_key:
        _require_key_for_origin(env_key, current.base_url, overrides.get("base_url", settings.base_url))


def _write_settings(config_path: Path, document: dict) -> None:
    try:
        atomic_write_bytes(config_path, json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8"))
    except OSError:
        raise ApiError(500, "SETTINGS_WRITE_FAILED", "无法保存本地设置，请检查配置文件权限。") from None


def save_settings(config_path: Path, settings: AppSettings, *, paths: AppPaths | None = None) -> AppSettings:
    supplied_output_dir = "custom_output_dir" in settings.model_fields_set
    settings = settings.model_copy(update={"base_url": settings.base_url.strip(), "api_key": settings.api_key.strip()})
    if settings.api_key in _KEY_MASKS:
        settings.api_key = API_KEY_MASK
    with _SETTINGS_LOCK:
        stored = read_stored_settings(config_path)
        overrides = settings_overrides()
        _validate_candidate(settings, stored.model_copy(update=overrides), overrides)
        # A form round trip should preserve the on-disk fallback for each overridden field.
        preserved = {
            field: getattr(stored, field) for field, value in overrides.items()
            if field != "api_key" and getattr(settings, field) == value
        }
        if settings.api_key == API_KEY_MASK:
            _require_key_for_origin(stored.api_key, stored.base_url, preserved.get("base_url", settings.base_url))
            preserved["api_key"] = stored.api_key
        elif settings.api_key:
            # A newly entered key belongs to the displayed API address.
            preserved.pop("base_url", None)
        if supplied_output_dir:
            config_paths = paths or AppPaths.resolve(config_path=config_path)
            preserved["custom_output_dir"] = config_paths.validate_output_dir(settings.custom_output_dir)
        else:
            preserved["custom_output_dir"] = stored.custom_output_dir
        updated = settings.model_copy(update=preserved)
        document = {**read_settings_document(config_path), **updated.model_dump(mode="json")}
        if document.get("legacy_routing") or not {"providers", "routing"}.intersection(document):
            projection = legacy_provider_config(document).model_dump(mode="json", include={"providers", "routing"})
            document.update(projection, legacy_routing=True)
        _write_settings(config_path, document)
        return _masked(updated.model_copy(update=overrides))


def _preserved_provider_token(entry: ProviderConfig | None, base_url: str) -> str:
    if entry is None or not entry.api_key or entry.api_key in _KEY_MASKS:
        raise ApiError(422, "PROVIDER_KEY_REENTRY_REQUIRED", "找不到可保留的密钥，请为该提供商重新输入 API Key。")
    if not entry.base_url or not base_url or _origin(entry.base_url) != _origin(base_url):
        raise ApiError(422, "PROVIDER_KEY_REENTRY_REQUIRED", f"「{entry.name}」的服务地址已变更，请重新输入 API Key。")
    return entry.api_key


def resolve_provider_token(
    config_path: Path, provider_id: str | None, base_url: str, submitted_key: str,
) -> str:
    key = submitted_key.strip()
    if key not in _KEY_MASKS:
        return key
    providers = read_provider_config(config_path).providers
    if provider_id:
        entry = next((item for item in providers if item.id == provider_id), None)
    else:
        origin = _origin(base_url)
        candidates = [
            item for item in providers if item.api_key and item.base_url and _origin(item.base_url) == origin
        ]
        entry = candidates[0] if len(candidates) == 1 else None
    return _preserved_provider_token(entry, base_url)


def _updated_providers(config: AppConfig, current: AppConfig) -> list[ProviderConfig]:
    if "providers" not in config.model_fields_set:
        return current.providers
    saved = {item.id: item for item in current.providers}
    providers = []
    submitted_ids = {item.id for item in config.providers}
    for item in config.providers:
        base_url = item.base_url.strip()
        if base_url:
            _provider_url(base_url)
        token = item.api_key.strip()
        previous = saved.get(item.id)
        if token in _KEY_MASKS or ("api_key" not in item.model_fields_set and previous and previous.api_key):
            token = _preserved_provider_token(previous, base_url)
        providers.append(item.model_copy(update={"base_url": base_url, "api_key": token}))
    for preset in default_provider_presets():
        if preset.id not in submitted_ids and preset.id in saved:
            providers.append(saved[preset.id])
    return complete_provider_presets(providers)


def save_provider_config(config_path: Path, settings: AppConfig, *, paths: AppPaths) -> AppConfig:
    if not settings.model_fields_set.intersection({"providers", "routing"}):
        legacy = AppSettings.model_validate(settings.model_dump(exclude_unset=True))
        save_settings(config_path, legacy, paths=paths)
        return public_provider_config(config_path)

    with _SETTINGS_LOCK:
        current = read_provider_config(config_path)
        providers = _updated_providers(settings, current)
        routing = current.routing
        if "routing" in settings.model_fields_set:
            routing = routing.model_copy(update={
                role: getattr(settings.routing, role) for role in settings.routing.model_fields_set
            })
        provider_ids = {item.id for item in providers}
        for target in (routing.vision, routing.text, routing.code):
            if target is None or not (target.provider_id.strip() or target.model.strip()):
                continue
            if target.provider_id not in provider_ids or not target.model.strip():
                raise ApiError(422, "INVALID_MODEL_ROUTE", "请为已分配的任务同时选择提供商和模型。")

        document = read_settings_document(config_path)
        if "custom_output_dir" in settings.model_fields_set:
            document["custom_output_dir"] = paths.validate_output_dir(settings.custom_output_dir)
        if "default_cover_meta" in settings.model_fields_set:
            document["default_cover_meta"] = settings.default_cover_meta.model_dump(mode="json")
        keep_legacy = (not has_explicit_model_routing(document)
                       and providers == current.providers and routing == current.routing)
        document.update(providers=[item.model_dump(mode="json") for item in providers],
                        routing=routing.model_dump(mode="json"), legacy_routing=keep_legacy)
        _write_settings(config_path, document)
    return public_provider_config(config_path)


def test_provider_connection(config_path: Path, settings: AppSettings) -> EnvToolStatus:
    settings = settings.model_copy(update={"api_key": settings.api_key.strip()})
    stored = read_settings(config_path)
    overrides = settings_overrides()
    current = stored.model_copy(update=overrides)
    _validate_candidate(settings, current, overrides)
    effective = settings.model_copy(update=overrides)
    key = current.api_key if settings.api_key == API_KEY_MASK else effective.api_key
    if not key:
        raise ApiError(422, "API_KEY_REQUIRED", "请先填写 API Key。")
    base_url = str(_provider_url(effective.base_url))
    try:
        with Client(timeout=8.0, follow_redirects=False) as client:
            response = client.get(f"{base_url.rstrip('/')}/models", headers={"Authorization": f"Bearer {key}"})
            response.raise_for_status()
            payload = response.json()
    except TimeoutException:
        raise ApiError(504, "SETTINGS_TEST_TIMEOUT", "API 连接测试超时。") from None
    except HTTPStatusError as error:
        raise ApiError(502, "SETTINGS_TEST_REJECTED", "API 服务拒绝了模型列表请求，请检查地址和权限。", {
            "status": error.response.status_code,
        }) from None
    except (RequestError, ValueError):
        raise ApiError(502, "SETTINGS_TEST_FAILED", "无法读取 API 模型列表，请检查地址、API Key 和网络。") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ApiError(502, "SETTINGS_TEST_INVALID_RESPONSE", "API 服务没有返回兼容的模型列表。")
    return EnvToolStatus(ok=True, detail="已连接 API 服务并读取模型列表。")


def _find_executable(names: tuple[str, ...], fallback: Iterable[Path]) -> str | None:
    for name in names:
        if command := shutil.which(name):
            return command
    if os.name == "nt" and (user_path := _windows_user_path()):
        for name in names:
            if command := shutil.which(name, path=user_path):
                return command
    return next((str(path) for path in fallback if path.is_file() and os.access(path, os.X_OK)), None)


def _windows_user_path() -> str | None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, "Path")
    except OSError:
        return None
    return os.path.expandvars(value) if isinstance(value, str) else None


def _windows_app_paths(exe: str) -> Iterable[Path]:
    import winreg

    key_path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, key_path, access=winreg.KEY_READ | view) as key:
                    value, _ = winreg.QueryValueEx(key, "")
                if isinstance(value, str):
                    yield Path(os.path.expandvars(value.strip('"')))
            except OSError:
                continue


def _windows_wps_class_paths() -> Iterable[Path]:
    import winreg

    for name in ("WPS.Docx.6", "WPS.Document", "KWPS.Document", "WPS.Wps.6"):
        try:
            command = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"{name}\shell\open\command")
        except OSError:
            continue
        match = re.match(r'\s*"([^\"]+)"|\s*(.*?\.exe)\b', command, flags=re.IGNORECASE)
        if match:
            executable = Path(os.path.expandvars(match[1] or match[2]))
            if executable.is_absolute() and executable.name.lower() == "wps.exe":
                yield executable


def _windows_install_dirs() -> Iterable[Path]:
    roots = ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)")
    directories = [Path(os.environ[name]) for name in roots if os.environ.get(name)]
    if local := os.environ.get("LOCALAPPDATA"):
        directories.extend((Path(local) / "Programs", Path(local)))
    profile_local = Path.home() / "AppData" / "Local"
    directories.extend((profile_local / "Programs", profile_local))
    yield from dict.fromkeys(directories)


def _mac_app_dirs() -> tuple[Path, Path]:
    return Path("/Applications"), Path.home() / "Applications"


def find_office_editors() -> tuple[str | None, str | None]:
    system = platform.system()
    if system == "Windows":
        word_paths = list(_windows_app_paths("WINWORD.EXE"))
        wps_paths = [*_windows_app_paths("wps.exe"), *_windows_wps_class_paths()]
        for root in _windows_install_dirs():
            office = root / "Microsoft Office"
            word_paths.extend(office.glob("root/Office*/WINWORD.EXE"))
            word_paths.extend(office.glob("Office*/WINWORD.EXE"))
            wps_paths.extend((root / "Kingsoft").glob("WPS Office*/**/office6/wps.exe"))
        return _find_executable(("winword",), word_paths), _find_executable(("wps",), wps_paths)
    if system == "Darwin":
        word_paths = [root / "Microsoft Word.app/Contents/MacOS/Microsoft Word" for root in _mac_app_dirs()]
        wps_paths = [root / bundle / "Contents/MacOS" / exe for root in _mac_app_dirs()
                     for bundle in ("wpsoffice.app", "WPS Office.app") for exe in ("wpsoffice", "WPS Office", "wps")]
        return _find_executable(("winword",), word_paths), _find_executable(("wps", "wpsoffice"), wps_paths)
    return None, _find_executable(("wps",), (Path("/opt/kingsoft/wps-office/office6/wps"),))


def find_soffice() -> str | None:
    system = platform.system()
    if system == "Windows":
        paths = [root / "LibreOffice/program" / exe for root in _windows_install_dirs()
                 for exe in ("soffice.com", "soffice.exe")]
        return _find_executable(("soffice.com", "soffice.exe"), paths)
    if system == "Darwin":
        paths = [root / "LibreOffice.app/Contents/MacOS/soffice" for root in _mac_app_dirs()]
    else:
        paths = sorted(Path("/opt").glob("libreoffice*/program/soffice"), reverse=True)
    return _find_executable(("soffice", "libreoffice"), paths)


def find_xelatex() -> str | None:
    if platform.system() == "Windows":
        paths = [root / path for root in _windows_install_dirs() for path in (
            "MiKTeX/miktex/bin/x64/xelatex.exe", "MiKTeX/miktex/bin/xelatex.exe",
            "MiKTeX 2.9/miktex/bin/x64/xelatex.exe", "MiKTeX 2.9/miktex/bin/xelatex.exe",
        )]
        texlive = Path(os.environ.get("SystemDrive", "C:") + "/") / "texlive"
        paths.extend(sorted(texlive.glob("*/bin/*/xelatex.exe"), reverse=True))
    else:
        paths = [Path("/Library/TeX/texbin/xelatex"), Path("/usr/bin/xelatex"), Path("/usr/local/bin/xelatex")]
        paths.extend(sorted(Path("/usr/local/texlive").glob("*/bin/*/xelatex"), reverse=True))
    return _find_executable(("xelatex",), paths)


def find_pandoc() -> str | None:
    if platform.system() == "Windows":
        paths = [root / "Pandoc/pandoc.exe" for root in _windows_install_dirs()]
    else:
        paths = [Path.home() / ".local/bin/pandoc", Path("/opt/homebrew/bin/pandoc"),
                 Path("/usr/local/bin/pandoc"), Path("/usr/bin/pandoc")]
    return _find_executable(("pandoc",), paths)


def _cli_status(name: str, executable: str | None, install_hint: str) -> EnvToolStatus:
    if executable:
        try:
            result = subprocess.run(
                [executable, "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", errors="replace", timeout=5, check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return EnvToolStatus(ok=False, detail=f"已检测到 {name}，但版本命令未成功运行。", install_hint=install_hint)
        output = (result.stdout or result.stderr).strip()
        return EnvToolStatus(ok=True, detail=output.splitlines()[0] if output else f"已检测到 {name}。")
    return EnvToolStatus(ok=False, detail=f"未检测到 {name}。", install_hint=install_hint)


def check_environment() -> EnvCheckResponse:
    from .doc_com_engine import doc_native_status
    from .doc_converter import doc_converter_status

    word, wps = find_office_editors()
    libreoffice = find_soffice()
    detected = "；".join(f"{name} {'已检测到' if path else '未检测到'}" for name, path in (
        ("Microsoft Word", word), ("WPS", wps), ("LibreOffice", libreoffice),
    ))
    pdf_provider = "LibreOffice" if libreoffice else "Microsoft Word" if word and os.name == "nt" else ""
    return EnvCheckResponse(
        word=EnvToolStatus(
            ok=bool(word or wps or libreoffice),
            detail=f"{detected}。" + (f"DOCX → PDF 可尝试使用 {pdf_provider}。" if pdf_provider
                                         else "未检测到支持 DOCX → PDF 的本地转换器。"),
            install_hint="" if pdf_provider else "安装 LibreOffice，或在 Windows 上安装 Microsoft Word。",
        ),
        xelatex=_cli_status("XeLaTeX", find_xelatex(), "安装 MiKTeX、TeX Live 或 MacTeX，并将 xelatex 加入 PATH。"),
        pandoc=_cli_status("Pandoc", find_pandoc(), "安装 Pandoc 并将 pandoc 加入 PATH。"),
        doc_converter=doc_converter_status(),
        doc_native_com=doc_native_status(),
        libreoffice_fallback=EnvToolStatus(
            ok=bool(libreoffice),
            detail="已检测到 LibreOffice，可用于明确提示后的转换降级。" if libreoffice else "未检测到 LibreOffice。",
            install_hint="" if libreoffice else "可安装 LibreOffice，用于原生 COM 不可用时的转换模式。",
        ),
    )


def launch_output(target: Path, action: str) -> None:
    system = platform.system()
    streams = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if system == "Windows":
        if action == "open_file":
            os.startfile(str(target))
            return
        explorer = Path(os.environ.get("SystemRoot", "C:/Windows")) / "explorer.exe"
        args = [str(explorer), str(target)] if target.is_dir() else [str(explorer), "/select,", str(target)]
        subprocess.Popen(args, **streams)
    elif system == "Darwin":
        args = ["/usr/bin/open"]
        if action == "reveal_in_folder" and target.is_file():
            args.append("-R")
        elif target.is_dir():
            args.extend(("-b", "com.apple.finder"))
        subprocess.run([*args, str(target)], timeout=8, check=True, **streams)
    else:
        location = target.parent if action == "reveal_in_folder" and target.is_file() else target
        args = ["xdg-open", str(location)]
        process = subprocess.Popen(args, **streams)
        try:
            status = process.wait(timeout=0.4)
        except subprocess.TimeoutExpired:
            return
        if status:
            raise subprocess.CalledProcessError(status, args)


def open_export(data_dir: Path, request: SystemOpenRequest) -> None:
    if not request.path.strip():
        raise ApiError(422, "INVALID_OUTPUT_PATH", "请选择要打开的导出文件或目录。")
    outputs = data_dir.resolve() / OUTPUTS_DIR
    requested = Path(request.path)
    path = requested if requested.is_absolute() else outputs / requested
    try:
        path = Path(os.path.abspath(path))
        if path.is_relative_to(outputs):
            target = path.resolve()
            relative = target.relative_to(outputs)
            if outputs.resolve() != outputs or any(part.startswith(".") for part in relative.parts):
                raise ValueError
            if os.name == "nt" and any(":" in part for part in relative.parts):
                raise ValueError
        else:
            target = external_export_target(outputs, path)
            if target is None:
                raise ValueError
    except (OSError, RuntimeError, ValueError):
        raise ApiError(403, "INVALID_OUTPUT_PATH", "只允许打开本应用导出的文件和目录。") from None
    try:
        mode = target.stat().st_mode
    except FileNotFoundError:
        raise ApiError(404, "OUTPUT_NOT_FOUND", "找不到对应的导出文件或目录。") from None
    except OSError:
        raise ApiError(403, "INVALID_OUTPUT_PATH", "无法读取指定的导出文件或目录。") from None
    regular_report = stat.S_ISREG(mode) and target.suffix.lower() in _REPORT_EXTENSIONS
    if os.name != "nt" and mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
        regular_report = False
    ordinary_directory = stat.S_ISDIR(mode) and target.suffix.lower() not in {".app", ".bundle", ".pkg"}
    if not (regular_report or ordinary_directory):
        raise ApiError(403, "INVALID_OUTPUT_PATH", "只允许打开导出的 DOC、DOCX、PDF、TEX 文件和普通目录。")
    try:
        launch_output(target, request.action)
    except (OSError, subprocess.SubprocessError):
        raise ApiError(503, "SYSTEM_OPEN_FAILED", "无法启动本机应用打开该文件或目录。") from None
