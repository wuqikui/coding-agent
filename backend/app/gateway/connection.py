"""管理员选择的模型连接与部署策略。"""
import ipaddress
import json
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr, ValidationError

from app.config import Settings
from app.core.exceptions import AppError
from app.core.files import atomic_write_text

Mode = Literal["mock", "lan", "cloud"]
PRESETS = {
    "DeepSeek": "https://api.deepseek.com",
    "阿里云百炼（北京按量付费）": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "火山方舟": "https://ark.cn-beijing.volces.com/api/v3",
}


class ModelConnection(BaseModel):
    mode: Mode
    base_url: str = Field("", max_length=512)
    model_name: str = Field("", max_length=256)
    api_key: Optional[SecretStr] = None


def connection_path(settings: Settings) -> Path:
    return Path(settings.AUDIT_LOG_PATH).parent / "model-connection.json"


def load_connection(settings: Settings) -> Optional[ModelConnection]:
    try:
        return ModelConnection.model_validate_json(connection_path(settings).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, ValidationError) as exc:
        raise AppError("无法读入已保存的模型连接", status_code=503) from exc


def save_connection(settings: Settings, profile: ModelConnection) -> None:
    path = connection_path(settings)
    record = profile.model_dump(exclude={"api_key"})
    if profile.api_key is not None:
        record["api_key"] = profile.api_key.get_secret_value()
    try:
        atomic_write_text(path, json.dumps(record, ensure_ascii=False) + "\n", preserve_mode=False)
    except OSError as exc:
        raise AppError("无法保存模型连接", status_code=500) from exc


def validate_connection(profile: ModelConnection, settings: Settings) -> ModelConnection:
    if profile.mode == "mock":
        return ModelConnection(mode="mock", model_name=profile.model_name.strip() or "mock")
    if profile.mode == "cloud" and not settings.ALLOW_CLOUD_INFERENCE:
        raise AppError("当前部署禁止使用云端模型", status_code=403)
    base_url = profile.base_url.strip().rstrip("/")
    try:
        url = urlsplit(base_url)
        host = url.hostname
        _ = url.port
    except ValueError:
        raise AppError("模型服务地址无效") from None
    if (
        url.scheme not in ("http", "https") or not host or url.username is not None or url.password is not None
        or url.query or url.fragment or any(char.isspace() or ord(char) < 32 or char == "\\" for char in profile.base_url)
        or url.path.endswith("/chat/completions")
    ):
        raise AppError("请填写模型服务的 Base URL，例如 https://模型服务/v1")
    if profile.mode == "cloud":
        cloud_hosts = {urlsplit(endpoint).hostname for endpoint in PRESETS.values()}
        cloud_hosts.update(hostname.strip().lower() for hostname in settings.CLOUD_MODEL_ALLOWED_HOSTS.split(","))
        if url.scheme != "https" or host not in cloud_hosts:
            raise AppError("云端模型须使用 HTTPS 并位于允许的供应商域名内")
        if profile.api_key is None or not profile.api_key.get_secret_value().strip():
            raise AppError("请输入云端模型 API Key")
    else:
        configured_host = urlsplit(settings.INFERENCE_BASE_URL).hostname
        trusted = host == "localhost" or host == configured_host
        try:
            address = ipaddress.ip_address(host)
            trusted = trusted or address.is_loopback or address.is_private
        except ValueError:
            pass
        if not trusted:
            raise AppError("内网连接请使用本机地址、内网 IP 或部署者配置的推理服务域名")
        if not url.path:
            base_url += "/v1"
    if not profile.model_name.strip():
        raise AppError("请输入模型名或推理接入点 ID")
    if profile.api_key is not None and any(char.isspace() for char in profile.api_key.get_secret_value()):
        raise AppError("API Key 不应包含空白字符")
    return profile.model_copy(update={"base_url": base_url, "model_name": profile.model_name.strip()})
