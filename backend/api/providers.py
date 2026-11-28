"""Check individual OpenAI-compatible providers without saving candidate credentials."""

from time import perf_counter

from fastapi import APIRouter, Request
from httpx import Client, HTTPStatusError, RequestError
from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError, OpenAI
from pydantic import BaseModel

from ..core.errors import ApiError
from ..core.model_routing import provider_sdk_key
from ..core.storage import read_provider_config
from ..core.system_tools import _provider_url, resolve_provider_token
from ..core.vlm_client import create_provider_completion


router = APIRouter(prefix="/api/settings/providers", tags=["Providers"])


class ProviderProbe(BaseModel):
    provider_id: str | None = None
    base_url: str
    api_key: str = ""
    model: str = ""
    requires_api_key: bool = True


class ProviderProbeResult(BaseModel):
    ok: bool
    latency_ms: int
    message: str


class ProviderModelsResult(BaseModel):
    models: list[str]


def _connection(request: Request, candidate: ProviderProbe) -> tuple[str, str]:
    address = str(_provider_url(candidate.base_url)).rstrip("/")
    token = resolve_provider_token(request.app.state.config_path, candidate.provider_id, address, candidate.api_key)
    if candidate.requires_api_key and not token:
        raise ApiError(422, "PROVIDER_KEY_REQUIRED", "请先填写该提供商的 API Key。")
    return address, token


def _status_message(status: int) -> str:
    if status in {401, 403}:
        return f"提供商拒绝认证（HTTP {status}），请检查 API Key 和模型权限。"
    if status == 404:
        return "提供商未找到指定接口或模型（HTTP 404），请核对 Base URL 和模型名。"
    if status == 429:
        return "当前请求受限（HTTP 429），请检查账户额度或稍后重试。"
    return f"提供商拒绝本次测试（HTTP {status}），请核对服务和模型配置。"


@router.post("/test", response_model=ProviderProbeResult)
def test_provider(candidate: ProviderProbe, request: Request) -> ProviderProbeResult:
    started = perf_counter()
    ok = False
    try:
        model = candidate.model.strip()
        if not model:
            raise ApiError(422, "PROVIDER_MODEL_REQUIRED", "请先选择或填写用于测试的模型。")
        address, token = _connection(request, candidate)
        with Client(timeout=8.0, follow_redirects=False) as transport:
            with OpenAI(base_url=address, timeout=8.0, max_retries=0, http_client=transport,
                        api_key=provider_sdk_key(token)) as provider:
                completion = create_provider_completion(
                    provider, model=model, messages=[{"role": "user", "content": "ping"}], max_tokens=16,
                    omit_auth=not token,
                )
        if not getattr(completion, "choices", None):
            raise ApiError(502, "PROVIDER_TEST_EMPTY", "提供商未返回兼容的模型响应。")
        ok = True
        message = "连通正常"
    except ApiError as error:
        message = error.message
    except APITimeoutError:
        message = "提供商连接超时，请检查网络后重试。"
    except APIStatusError as error:
        message = _status_message(error.status_code)
    except (APIConnectionError, RequestError):
        message = "无法连接该提供商，请核对 Base URL 与网络。"
    except (APIError, ValueError):
        message = "提供商未返回可识别的响应，请核对接口与模型。"
    return ProviderProbeResult(ok=ok, latency_ms=round((perf_counter() - started) * 1000), message=message)


def _configured_models(request: Request, candidate: ProviderProbe) -> list[str]:
    config = read_provider_config(request.app.state.config_path)
    provider = next((item for item in config.providers if item.id == candidate.provider_id), None)
    if provider is None and candidate.base_url.strip():
        address = candidate.base_url.strip().rstrip("/")
        provider = next((item for item in config.providers if item.base_url.strip().rstrip("/") == address), None)
    return provider.models if provider else []


@router.post("/models", response_model=ProviderModelsResult)
def provider_models(candidate: ProviderProbe, request: Request) -> ProviderModelsResult:
    fallback = _configured_models(request, candidate)
    try:
        address, token = _connection(request, candidate)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        with Client(timeout=8.0, follow_redirects=False) as client:
            response = client.get(f"{address}/models", headers=headers)
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return ProviderModelsResult(models=fallback)
        models = dict.fromkeys(
            row["id"].strip() for row in payload["data"]
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()
        )
        return ProviderModelsResult(models=list(models) or fallback)
    except (ApiError, HTTPStatusError, RequestError, ValueError):
        return ProviderModelsResult(models=fallback)
