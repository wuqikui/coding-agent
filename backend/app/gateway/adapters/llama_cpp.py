"""llama.cpp 推理代理适配器。"""
import logging

from ._legacy import LegacyOpenAIAdapter


class LlamaCppAdapter(LegacyOpenAIAdapter):
    logger = logging.getLogger("agent.gateway.llama_cpp")
    service_name = "llama.cpp"
