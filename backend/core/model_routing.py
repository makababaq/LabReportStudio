"""Resolve task roles to independent OpenAI-compatible providers."""

import re
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Literal

from httpx import InvalidURL, URL

from .errors import ApiError
from .schemas import AppConfig, AppSettings, ProviderConfig
from .storage import load_provider_config, load_refine_chat_settings, load_settings


ModelRole = Literal["vision", "text", "code"]
_KNOWN_TEXT_MODEL = re.compile(
    r"(?i)(?:^|/)deepseek-(?:chat|reasoner|r1|v[23]|v4-pro)(?:$|[-:.])"
)
_API_KEY_MASKS = {"••••••••", "***"}


class RoutedSettings(AppSettings):
    requires_api_key: bool
    accepts_images: bool


def _has_api_key(value: str) -> bool:
    key = value.strip()
    return bool(key and key not in _API_KEY_MASKS)


def supports_vision_model(provider: ProviderConfig, model: str) -> bool:
    if _KNOWN_TEXT_MODEL.search(model):
        return False
    return any(
        fnmatchcase(model.casefold(), pattern.strip().casefold())
        for pattern in provider.supports_vision_models if pattern.strip()
    )


def resolve_route(config: AppConfig, role: ModelRole) -> tuple[ProviderConfig, str]:
    """Follow the configured role and its allowed fallbacks without mixing credentials."""
    providers = {provider.id: provider for provider in config.providers}
    routing = config.routing
    if role == "code" and routing.code and routing.code.provider_id.strip() and routing.code.model.strip():
        roles = ("code",)
    elif role in {"text", "code"}:
        roles = ("text", "vision")
    else:
        roles = ("vision",)

    for active in roles:
        target = getattr(routing, active)
        if target is None or not (target.provider_id.strip() and target.model.strip()):
            continue
        provider = providers.get(target.provider_id.strip())
        if provider is None or not provider.enabled:
            if active == "text":
                continue
            raise ApiError(422, "MODEL_PROVIDER_DISABLED", "当前角色绑定的提供商不存在或已停用，请在设置页重新选择。")
        if provider.requires_api_key and not _has_api_key(provider.api_key):
            if active == "text":
                continue
            raise ApiError(422, "MODEL_PROVIDER_KEY_REQUIRED", f"请先在设置页为「{provider.name}」填写 API Key。")
        base_url = provider.base_url.strip()
        try:
            url = URL(base_url)
        except InvalidURL:
            url = URL("")
        if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
            if active == "text":
                continue
            raise ApiError(422, "MODEL_PROVIDER_URL_REQUIRED", f"请先在设置页为「{provider.name}」填写有效的 Base URL。")
        return provider, target.model.strip()
    raise ApiError(422, "MODEL_ROUTE_REQUIRED", "请先在设置页为当前任务分配提供商和模型。")


def supports_image_input(settings: AppSettings, model: str) -> bool:
    return settings.accepts_images if isinstance(settings, RoutedSettings) else not _KNOWN_TEXT_MODEL.search(model)


def require_image_support(settings: AppSettings, model: str) -> None:
    if not supports_image_input(settings, model):
        raise ApiError(
            422, "VISION_MODEL_REQUIRED",
            f"本次请求包含图片，当前模型「{model}」未启用图片输入能力。请在设置页切换到多模态模型或提供商。",
        )


def has_provider_credentials(settings: AppSettings) -> bool:
    return _has_api_key(settings.api_key) or isinstance(settings, RoutedSettings) and not settings.requires_api_key


def provider_sdk_key(api_key: str) -> str:
    # The SDK requires a constructor key. No-key requests explicitly omit the generated header.
    return api_key or "local-no-key"


def load_routed_settings(
    config_path: Path, role: ModelRole, *, require_vision: bool = False, legacy_chat: bool = False,
    legacy_code_authoring: bool = False,
) -> tuple[AppSettings, str | None]:
    config = load_provider_config(config_path)
    if config is None:
        if role == "code" or legacy_chat:
            settings, model = load_refine_chat_settings(config_path, code_authoring=legacy_code_authoring)
            settings = settings.model_copy(update={"refine_model": model})
        else:
            settings = load_settings(config_path)
        if require_vision:
            require_image_support(settings, settings.vision_model)
        return settings, None
    provider, model = resolve_route(config, role)
    settings = RoutedSettings(
        base_url=provider.base_url.strip(), api_key=provider.api_key.strip() if _has_api_key(provider.api_key) else "",
        vision_model=model, refine_model=model, requires_api_key=provider.requires_api_key,
        accepts_images=supports_vision_model(provider, model),
    )
    if require_vision:
        require_image_support(settings, model)
    return settings, provider.name
