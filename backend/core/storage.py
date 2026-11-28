import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import TypeVar

from dotenv import dotenv_values
from pydantic import ValidationError

from .errors import ApiError
from .paths import DATA_ROOT, WRITABLE_ROOT, default_config_file, resolve_data_root
from .schemas import AppConfig, AppSettings, ModelRoutingConfig, ModelRouteTarget, ProviderConfig, default_provider_presets

# Keep the legacy import names available to local launchers and clients.
PROJECT_DIR = WRITABLE_ROOT
DEFAULT_CONFIG = default_config_file(DATA_ROOT, allow_legacy_override=True)
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
WINDOWS_DEVICE_NAMES = {"AUX", "CON", "NUL", "PRN"} | {
    f"{device}{number}" for device in ("COM", "LPT") for number in range(1, 10)
}
ASSET_THREAD_LOCK = Lock()


class StoredSettings(AppSettings):
    """Extra on-disk chat model names, separate from the public settings form."""

    light_model: str | None = None
    vlm_model: str | None = None
    code_model: str | None = None


_SettingsType = TypeVar("_SettingsType", bound=AppSettings)


def default_data_dir() -> Path:
    return resolve_data_root()


def atomic_write_bytes(destination: Path, content: bytes) -> None:
    with NamedTemporaryFile(dir=destination.parent, delete=False) as output:
        temporary_path = Path(output.name)
    try:
        temporary_path.write_bytes(content)
        temporary_path.replace(destination)
    finally:
        temporary_path.unlink(missing_ok=True)


@contextmanager
def lock_asset_directory(directory: Path) -> Iterator[None]:
    """Serialize asset transactions across threads and local backend processes."""
    directory.mkdir(parents=True, exist_ok=True)
    with ASSET_THREAD_LOCK, (directory / ".assets.lock").open("a+b") as lock:
        if os.name == "nt":
            from msvcrt import LK_LOCK, LK_UNLCK, locking

            lock.seek(0)
            locking(lock.fileno(), LK_LOCK, 1)
            try:
                yield
            finally:
                locking(lock.fileno(), LK_UNLCK, 1)
        else:
            from fcntl import LOCK_EX, flock

            flock(lock, LOCK_EX)
            yield


def validate_id(identifier: str, field: str) -> None:
    if not SAFE_ID.fullmatch(identifier) or identifier.upper() in WINDOWS_DEVICE_NAMES:
        raise ApiError(400, "INVALID_ID", "标识符格式无效。", {"field": field})


def _read_settings(config_path: Path, model: type[_SettingsType]) -> _SettingsType:
    try:
        return model.model_validate(_legacy_model_aliases(read_settings_document(config_path)))
    except ValidationError as error:
        raise ApiError(500, "INVALID_SETTINGS", "无法读取模型配置，请检查本地配置文件。", {
            "config_file": str(config_path),
        }) from error


def read_settings(config_path: Path) -> AppSettings:
    return _read_settings(config_path, AppSettings)


def read_stored_settings(config_path: Path) -> StoredSettings:
    return _read_settings(config_path, StoredSettings)


def read_settings_document(config_path: Path) -> dict:
    try:
        document = json.loads(config_path.read_bytes())
        if not isinstance(document, dict):
            raise ValueError("Settings must be an object")
        return document
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ApiError(500, "INVALID_SETTINGS", "无法读取模型配置，请检查本地配置文件。", {
            "config_file": str(config_path),
        }) from error


def _legacy_model_aliases(document: dict) -> dict:
    updates = {
        modern: document[legacy]
        for modern, legacy in (("vision_model", "vlm_model"), ("refine_model", "light_model"))
        if modern not in document and isinstance(document.get(legacy), str)
    }
    return {**document, **updates}


def complete_provider_presets(providers: list[ProviderConfig]) -> list[ProviderConfig]:
    """Keep preset order and allow every preset to be customized."""
    presets = {provider.id: provider for provider in default_provider_presets()}
    by_id = {provider.id: provider for provider in providers}
    deepseek = by_id.get("deepseek")
    official = presets["deepseek"]
    legacy_url = f"{official.base_url}/v1"
    retired = {"deepseek-chat", "deepseek-reasoner"}
    if (deepseek and deepseek.preset and deepseek.base_url.rstrip("/") in {official.base_url, legacy_url}
            and (deepseek.base_url.rstrip("/") == legacy_url or retired.intersection(deepseek.models))):
        by_id["deepseek"] = deepseek.model_copy(update={
            "base_url": official.base_url,
            "models": list(dict.fromkeys([*official.models, *(name for name in deepseek.models if name not in retired)])),
            "supports_vision_models": list(dict.fromkeys([*official.supports_vision_models, *deepseek.supports_vision_models])),
        })
    result = [by_id.pop(preset.id, preset) for preset in presets.values()]
    return result + list(by_id.values())


def legacy_provider_config(document: dict) -> AppConfig:
    stored = StoredSettings.model_validate(_legacy_model_aliases(document))
    providers = default_provider_presets()
    base_url = stored.base_url.strip()
    provider = next(
        (item for item in providers if item.base_url.rstrip("/") == base_url.rstrip("/")
         or item.id == "deepseek" and base_url.rstrip("/") == f"{item.base_url}/v1"), providers[-1],
    )
    main = stored.vision_model if stored.vlm_model is None else stored.vlm_model
    main_id = main.strip()
    known_text_only = any(name in main_id.casefold() for name in (
        "deepseek-chat", "deepseek-reasoner", "deepseek-r1", "deepseek-v3", "deepseek-v4-pro",
    ))
    if main_id and main_id not in provider.models and provider.id != "deepseek" and not known_text_only:
        provider.supports_vision_models.append(main_id)
    models = [stored.vision_model, stored.refine_model, stored.vlm_model, stored.light_model, stored.code_model]
    model_ids = list(dict.fromkeys([*provider.models, *(model.strip() for model in models if model and model.strip())]))
    provider.base_url = base_url
    provider.api_key = stored.api_key
    provider.models = model_ids

    def target(model: str | None) -> ModelRouteTarget:
        return ModelRouteTarget(provider_id=provider.id, model=model.strip()) if model and model.strip() else ModelRouteTarget()

    text_model = stored.refine_model if stored.light_model is None else stored.light_model
    routing = ModelRoutingConfig(vision=target(main), text=target(text_model),
                                 code=target(stored.code_model) if stored.code_model and stored.code_model.strip() else None)
    return AppConfig(**stored.model_dump(include=set(AppSettings.model_fields)),
                     providers=complete_provider_presets(providers), routing=routing)


def has_explicit_model_routing(document: dict) -> bool:
    return "routing" in document and not document.get("legacy_routing", False)


def migrate_provider_settings(config_path: Path) -> None:
    """Persist provider projections while a legacy installation continues using its current settings."""
    document = read_settings_document(config_path)
    if "providers" in document or "routing" in document:
        return
    config = _provider_config_from_document(document, config_path)
    projected = config.model_dump(mode="json", include={"providers", "routing"})
    updated = {**document, **projected, "legacy_routing": True}
    atomic_write_bytes(config_path, json.dumps(updated, ensure_ascii=False, indent=2).encode("utf-8"))


def _provider_config_from_document(document: dict, config_path: Path) -> AppConfig:
    try:
        if document.get("legacy_routing") or not {"providers", "routing"}.intersection(document):
            return legacy_provider_config(document)
        config = AppConfig.model_validate(_legacy_model_aliases(document))
        return config.model_copy(update={"providers": complete_provider_presets(config.providers)})
    except ValidationError as error:
        raise ApiError(500, "INVALID_SETTINGS", "无法读取模型提供商配置，请检查本地配置文件。", {
            "config_file": str(config_path),
        }) from error


def read_provider_config(config_path: Path) -> AppConfig:
    return _provider_config_from_document(read_settings_document(config_path), config_path)


def load_provider_config(config_path: Path) -> AppConfig | None:
    document = read_settings_document(config_path)
    return _provider_config_from_document(document, config_path) if has_explicit_model_routing(document) else None


def settings_overrides() -> dict[str, str]:
    dotenv = dotenv_values(PROJECT_DIR / ".env")
    variables = {
        "api_key": "OPENAI_API_KEY",
        "base_url": "LABREPORT_API_BASE_URL",
        "vision_model": "LABREPORT_VISION_MODEL",
        "refine_model": "LABREPORT_REFINE_MODEL",
    }
    return {
        field: value for field, variable in variables.items()
        if (value := os.environ.get(variable, dotenv.get(variable)))
    }


def load_settings(config_path: Path) -> AppSettings:
    return read_settings(config_path).model_copy(update=settings_overrides())


def load_refine_chat_settings(config_path: Path, *, code_authoring: bool = False) -> tuple[AppSettings, str]:
    stored = read_stored_settings(config_path)
    overrides = settings_overrides()
    configured_light = stored.light_model or ""
    if stored.light_model is None and stored.vlm_model is None and "refine_model" in stored.model_fields_set:
        configured_light = stored.refine_model
    configured_main = stored.vlm_model if stored.vlm_model is not None else stored.vision_model
    light = overrides.get("refine_model", configured_light).strip()
    main = overrides.get("vision_model", configured_main).strip()
    settings = stored.model_copy(update=overrides)
    if code_authoring:
        return settings, (stored.code_model or "").strip() or main or light
    return settings, light or main
