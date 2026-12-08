"""OpenAI Chat Completions 兼容连接，供云端和内网配置共用。"""
import json

import httpx

from app.core.exceptions import AppError
from ..connection import ModelConnection
from .base import BaseAdapter


class OpenAICompatibleAdapter(BaseAdapter):
    def __init__(self, profile: ModelConnection):
        self.profile = profile

    def _client(self, timeout: float = 300) -> httpx.AsyncClient:
        key = self.profile.api_key
        headers = {"Authorization": "Bearer " + key.get_secret_value()} if key else {}
        return httpx.AsyncClient(
            base_url=self.profile.base_url + "/",
            headers=headers,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 8)),
            trust_env=False,
        )

    @staticmethod
    def _check_response(response: httpx.Response) -> None:
        status = response.status_code
        if response.is_success:
            return
        if status in (401, 403):
            raise AppError("模型服务拒绝鉴权，请检查 API Key 和访问权限", status_code=400)
        if status in (400, 404, 422):
            raise AppError("模型服务拒绝请求，请检查 Base URL、模型名和模型协议", status_code=400)
        if status == 429:
            raise AppError("模型服务限流或额度不足，请稍后重试或检查账户额度", status_code=429)
        raise AppError("模型服务暂不可用，请检查服务状态", status_code=502)

    async def chat(self, messages, model, temperature, max_tokens, stream):
        if stream:
            return self._stream(self._payload(messages, model, temperature, max_tokens, True))
        return await self._complete(self._payload(messages, model, temperature, max_tokens, False), timeout=300)

    def _payload(self, messages, model, temperature, max_tokens, stream):
        return {
            "model": model or self.profile.model_name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
        }

    async def _complete(self, payload: dict, timeout: float) -> str:
        try:
            async with self._client(timeout) as client:
                response = await client.post("chat/completions", json=payload)
                self._check_response(response)
                content = response.json()["choices"][0]["message"].get("content")
                if not isinstance(content, str) or not content.strip():
                    raise AppError("模型未返回文本，请选择支持 Chat Completions 文本输出的模型", status_code=502)
                return content
        except httpx.TimeoutException:
            raise AppError("模型服务响应超时", status_code=504) from None
        except httpx.RequestError:
            raise AppError("无法连接模型服务，请检查网络和 Base URL", status_code=502) from None
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            raise AppError("模型服务响应不符合 Chat Completions 格式", status_code=502) from None

    async def _stream(self, payload: dict):
        try:
            async with self._client() as client:
                async with client.stream("POST", "chat/completions", json=payload) as response:
                    self._check_response(response)
                    finished = False
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        value = line[5:].strip()
                        if value == "[DONE]":
                            return
                        event = json.loads(value)
                        if event.get("error"):
                            raise AppError("模型服务中断了流式响应", status_code=502)
                        for choice in event.get("choices") or []:
                            content = (choice.get("delta") or {}).get("content")
                            if isinstance(content, str) and content:
                                yield content
                            finished = finished or bool(choice.get("finish_reason"))
                    if not finished:
                        raise AppError("模型流式响应提前结束", status_code=502)
        except httpx.TimeoutException:
            raise AppError("模型服务响应超时", status_code=504) from None
        except httpx.RequestError:
            raise AppError("无法连接模型服务，请检查网络和 Base URL", status_code=502) from None
        except (TypeError, AttributeError, ValueError):
            raise AppError("模型服务响应不符合 Chat Completions 格式", status_code=502) from None

    async def test_connection(self) -> None:
        request = self._payload([{"role": "user", "content": "请回复 OK。"}], None, 0.2, 128, False)
        await self._complete(request, timeout=25)

    async def health(self) -> bool:
        # 自动探针只反映连接配置就绪。真实试调用由管理员触发。
        return True

    async def list_models(self) -> list[dict]:
        return [{"id": self.profile.model_name, "object": "model"}]
