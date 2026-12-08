"""模型网关路由 - 统一入口。

封装限流 / 路由 / 重试 / 审计日志。
通过 settings.INFERENCE_BACKEND 切换底层适配器，对上层暴露统一接口。
"""
import asyncio
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import AsyncIterator, Optional, Union
from urllib.parse import urlsplit

from app.config import get_settings
from app.core.exceptions import AppError
from app.deps import get_audit_logger
from .adapters.base import BaseAdapter
from .adapters.mock import MockAdapter
from .adapters.openai_compatible import OpenAICompatibleAdapter
from .adapters.vllm import VllmAdapter
from .adapters.llama_cpp import LlamaCppAdapter
from .limiter import ConcurrencyLimiter
from .connection import ModelConnection, load_connection, validate_connection
from . import vram

logger = logging.getLogger("agent.gateway.router")

# 失败重试：最多 3 次重试（不含首次调用），指数退避 1s / 2s / 4s
MAX_RETRIES = 3
RETRY_DELAYS = (1, 2, 4)


def _estimate_tokens(text: str) -> int:
    """粗略估算 token 数（中英混合，约 1 token ≈ 2 字符）。"""
    if not text:
        return 0
    return max(1, len(text) // 2)


class GatewayRouter:
    """模型网关路由器。

    通过 settings.INFERENCE_BACKEND 创建对应适配器：
    - mock: 直接使用本地 MockAdapter（零网络依赖，断网降级）
    - vllm: 指向推理服务（由推理服务反向代理到 vLLM）
    - llama_cpp: 指向推理服务（由推理服务反向代理到 llama-server）
    """

    def __init__(self):
        settings = get_settings()
        self._backend = settings.INFERENCE_BACKEND
        self._model = settings.MODEL_NAME
        self._mode = "mock" if self._backend == "mock" else "cloud" if self._backend == "cloud" else "lan"
        self._configuration_error = ""
        self._adapter: BaseAdapter
        try:
            profile = load_connection(settings)
            if profile is None and self._backend == "cloud":
                profile = ModelConnection(
                    mode="cloud", base_url=settings.CLOUD_MODEL_BASE_URL,
                    model_name=settings.MODEL_NAME, api_key=settings.CLOUD_MODEL_API_KEY,
                )
            if profile is not None:
                self._mode = profile.mode
                profile = validate_connection(profile, settings)
        except AppError as exc:
            self._configuration_error = exc.message
            self._backend = "unavailable"
            profile = None

        if self._configuration_error:
            self._base_url = None
        elif profile is not None:
            self._backend = profile.mode
            self._model = profile.model_name
            self._base_url = profile.base_url or None
            self._adapter = MockAdapter() if profile.mode == "mock" else OpenAICompatibleAdapter(profile)
        elif self._backend == "mock":
            # Mock 直接本地，零网络依赖
            self._adapter = MockAdapter()
            self._base_url = None
        elif self._backend in ("vllm", "llama_cpp"):
            self._base_url = settings.INFERENCE_BASE_URL or f"http://localhost:{settings.INFERENCE_PORT}"
            adapter_type = VllmAdapter if self._backend == "vllm" else LlamaCppAdapter
            self._adapter = adapter_type(self._base_url, self._model)
        else:
            # 未知后端降级为 mock，保证可用
            logger.warning("未知 INFERENCE_BACKEND=%s，降级为 mock", self._backend)
            self._backend = "mock"
            self._mode = "mock"
            self._adapter = MockAdapter()
            self._base_url = None

        # 并发限流（0 = 不限）
        self._limiter = ConcurrencyLimiter(settings.MAX_CONCURRENT_REQUESTS)
        # 审计日志器
        self._audit = get_audit_logger()

    @property
    def model_name(self) -> str:
        return self._model

    def connection_status(self) -> dict:
        return {
            "mode": self._mode,
            "backend": self._backend,
            "model_name": self._model,
            "host": urlsplit(self._base_url).hostname if self._mode == "cloud" and self._base_url else None,
            "configured": not self._configuration_error,
            "error": self._configuration_error or None,
        }

    def require_configured(self) -> None:
        if self._configuration_error:
            raise AppError(self._configuration_error, status_code=503)

    async def chat(
        self,
        user_id: str,
        role: str,
        messages: list[dict],
        model: Optional[str] = None,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        stream: bool = False,
    ) -> Union[str, AsyncIterator[str]]:
        """调用 LLM：限流 → 适配器 → 重试 → 审计日志。

        stream=True 时返回异步生成器（逐块产出文本）。
        """
        self.require_configured()
        use_model = model or self._model

        if stream:
            return self._audited_stream(
                user_id, role, use_model, messages, temperature, max_tokens
            )

        # 非流式：完整重试，结束后写审计
        start = time.perf_counter()
        result = await self._call_with_retry(
            messages, use_model, temperature, max_tokens
        )
        duration_ms = int((time.perf_counter() - start) * 1000)
        self._write_audit(
            user_id=user_id,
            role=role,
            model=use_model,
            messages=messages,
            output=result or "",
            duration_ms=duration_ms,
        )
        return result

    async def _call_with_retry(
        self,
        messages: list[dict],
        model: str,
        temperature: float,
        max_tokens: int,
    ) -> str:
        """带重试的适配器调用（指数退避 1/2/4s，最多 3 次重试）。"""
        last_exc: Optional[Exception] = None
        # 首次 + 最多 MAX_RETRIES 次重试
        for attempt in range(MAX_RETRIES + 1):
            try:
                async with self._limiter:
                    return await self._adapter.chat(
                        messages, model, temperature, max_tokens, stream=False
                    )
            except Exception as e:
                if isinstance(e, AppError) and e.status_code < 500:
                    raise
                last_exc = e
                if attempt >= MAX_RETRIES:
                    break
                delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
                logger.warning(
                    "LLM 调用失败 (attempt=%d/%d, backend=%s): %s，%ss 后重试",
                    attempt + 1, MAX_RETRIES + 1, self._backend, e, delay,
                )
                await asyncio.sleep(delay)
        # 全部重试耗尽
        raise last_exc  # type: ignore[misc]

    async def _audited_stream(
        self,
        user_id: str,
        role: str,
        model: str,
        messages: list[dict],
        temperature: float,
        max_tokens: int,
    ) -> AsyncIterator[str]:
        """包装流式生成器，在流结束时写审计日志。"""
        characters = 0
        start = time.perf_counter()
        try:
            async with self._limiter:
                gen = await self._adapter.chat(messages, model, temperature, max_tokens, True)
                async for chunk in gen:
                    characters += len(chunk)
                    yield chunk
        finally:
            duration_ms = int((time.perf_counter() - start) * 1000)
            tokens_out = max(1, characters // 2) if characters else 0
            self._write_audit(
                user_id=user_id,
                role=role,
                model=model,
                messages=messages,
                output="",
                duration_ms=duration_ms,
                tokens_out=tokens_out,
            )

    def _write_audit(
        self,
        *,
        user_id: str,
        role: str,
        model: str,
        messages: list[dict],
        output: str,
        duration_ms: int,
        tokens_out: Optional[int] = None,
    ) -> None:
        """写一条 llm_call 审计记录（失败不阻断主流程）。"""
        prompt = ""
        tokens_in = 0
        try:
            for m in messages:
                c = m.get("content", "")
                if isinstance(c, str):
                    prompt += c + "\n"
                    tokens_in += _estimate_tokens(c)
        except Exception:
            pass
        if tokens_out is None:
            tokens_out = _estimate_tokens(output)
        try:
            self._audit.log(
                user_id=user_id,
                role=role,
                action="llm_call",
                prompt=prompt[:2000],
                model=model,
                duration_ms=duration_ms,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                extra={"connection_mode": self._mode},
            )
        except Exception as e:
            # 审计失败不应阻断推理结果返回
            logger.error("写审计日志失败: %s", e)

    async def list_models(self) -> list[dict]:
        """代理适配器列出可用模型。"""
        self.require_configured()
        try:
            return await self._adapter.list_models()
        except Exception as e:
            logger.warning("列出模型失败: %s", e)
            return []

    async def health(self) -> dict:
        """网关健康状态: {backend, healthy, model}。"""
        if self._configuration_error:
            return {"backend": self._backend, "healthy": False, "model": self._model}
        try:
            healthy = await self._adapter.health()
        except Exception as e:
            logger.warning("健康检查异常: %s", e)
            healthy = False
        return {
            "backend": self._backend,
            "healthy": bool(healthy),
            "model": self._model,
        }

    async def recommend(self, gpu_count: int, vram_per_gpu: float) -> dict:
        """显存自适应推荐，委托 vram.recommend_model。"""
        return vram.recommend_model(gpu_count, vram_per_gpu)


# 模块级单例工厂（仿 get_settings / get_audit_logger 模式）
_router_instance: Optional[GatewayRouter] = None
_pinned_gateway: ContextVar[Optional[GatewayRouter]] = ContextVar("pinned_gateway", default=None)


@contextmanager
def use_gateway(gateway: GatewayRouter):
    token = _pinned_gateway.set(gateway)
    try:
        yield
    finally:
        _pinned_gateway.reset(token)


def get_gateway_router() -> GatewayRouter:
    """获取 GatewayRouter 单例。"""
    global _router_instance
    pinned = _pinned_gateway.get()
    if pinned is not None:
        return pinned
    if _router_instance is None:
        _router_instance = GatewayRouter()
    return _router_instance


def reset_gateway_router() -> None:
    """重置网关单例（管理员切换模型配置后调用，下次调用 get_gateway_router 重建）。

    注意：get_settings 是 lru_cache 单例，本函数配合「直接改 settings 字段」
    实现热生效——重建的 GatewayRouter 从同一 settings 对象读取新值。
    """
    global _router_instance
    _router_instance = None
