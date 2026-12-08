"""vLLM 推理代理适配器。"""
import logging

from ._legacy import LegacyOpenAIAdapter


class VllmAdapter(LegacyOpenAIAdapter):
    logger = logging.getLogger("agent.gateway.vllm")
    service_name = "vLLM"
