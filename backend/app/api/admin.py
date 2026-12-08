"""管理员 API 路由 - 维护模式、离线导入、系统状态、审计与用户管理。

路由前缀 /api/admin，全部需要 admin 角色。
- POST   /maintenance     开启/关闭出网维护模式
- GET    /maintenance      查询当前维护模式状态
- POST   /import-model     触发离线模型/包导入
- GET    /stats            系统状态概览
- GET    /audit            审计记录列表（只读）
- GET    /users            列出所有用户
- POST   /users            创建用户（后台管理面板版本，与 /api/auth/users 并存）
"""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import List, Literal, Optional

from dotenv import set_key
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.local import hash_password
from app.auth.models import ALL_ROLES, User
from app.config import get_settings
from app.core.exceptions import AppError
from app.core.files import atomic_write_text
from app.deps import get_audit_logger, get_current_user, require_role
from app.gateway.adapters.openai_compatible import OpenAICompatibleAdapter
from app.gateway.connection import (
    PRESETS, ModelConnection, connection_path, load_connection, save_connection, validate_connection,
)
from app.gateway.router import get_gateway_router, reset_gateway_router
from app.models.db import get_session
from app.maintenance.guard import get_egress_guard
from app.maintenance.importer import get_model_importer

router = APIRouter(prefix="/api/admin", tags=["admin"])


# ---- 请求/响应模型 ----


class MaintenanceRequest(BaseModel):
    enable: bool = Field(..., description="true=开启出网维护模式，false=关闭")


class ImportModelRequest(BaseModel):
    url: str = Field(..., min_length=1, description="资源下载 URL")
    sha256: str = Field(..., min_length=1, description="期望的 sha256 hex")
    kind: Literal["model", "package"] = Field(
        ..., description="导入目标：model 或 package"
    )
    filename: Optional[str] = Field(
        None, description="可选目标文件名；未提供时从 URL 路径推导"
    )


class UserCreateAdminRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1)
    role: str = Field(..., description="admin | dev | readonly")


class ModelConfigRequest(BaseModel):
    """模型配置更新（全部可选，只更新提供的字段）。"""

    inference_backend: Optional[Literal["vllm", "llama_cpp", "mock"]] = None
    model_name: Optional[str] = Field(None, min_length=1, max_length=128, pattern=r"^[^\r\n]+$")
    model_path: Optional[str] = Field(None, min_length=1, max_length=512, pattern=r"^[^\r\n]+$")
    quantization: Optional[Literal["awq", "gptq", "fp8", "q4", "q5", "q8"]] = None
    tensor_parallel_size: Optional[int] = Field(None, ge=1, le=16)


class UserInfoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    role: str
    is_active: bool


# ---- 路由 ----


@router.post(
    "/maintenance",
    dependencies=[Depends(require_role("admin"))],
)
async def set_maintenance(
    body: MaintenanceRequest,
    user: User = Depends(get_current_user),
):
    """开启/关闭出网维护模式（仅 admin）。"""
    guard = get_egress_guard()
    if body.enable:
        guard.enable_maintenance(str(user.id), user.role)
    else:
        guard.disable_maintenance(str(user.id), user.role)
    return {"maintenance_mode": guard.is_maintenance_active()}


@router.get(
    "/maintenance",
    dependencies=[Depends(require_role("admin"))],
)
async def get_maintenance(
    user: User = Depends(get_current_user),  # noqa: ARG001 触发鉴权
):
    """查询当前出网维护模式状态（仅 admin）。"""
    guard = get_egress_guard()
    return {"maintenance_mode": guard.is_maintenance_active()}


@router.post(
    "/import-model",
    dependencies=[Depends(require_role("admin"))],
)
async def import_model(
    body: ImportModelRequest,
    user: User = Depends(get_current_user),
):
    """触发离线模型/包导入（仅 admin，必须先开启维护模式）。"""
    importer = get_model_importer()
    result = await importer.download_and_import(
        url=body.url,
        expected_sha256=body.sha256,
        dest_kind=body.kind,
        user_id=str(user.id),
        role=user.role,
        filename=body.filename,
    )
    return result


@router.get(
    "/stats",
    dependencies=[Depends(require_role("admin"))],
)
async def stats(
    user: User = Depends(get_current_user),  # noqa: ARG001
):
    """系统状态概览（仅 admin）。"""
    settings = get_settings()
    guard = get_egress_guard()
    return {
        "maintenance_mode": guard.is_maintenance_active(),
        "inference_backend": get_gateway_router().connection_status()["backend"],
        "model_name": get_gateway_router().model_name,
        "model_path": settings.MODEL_PATH,
        "quantization": settings.QUANTIZATION,
        "auth_mode": settings.AUTH_MODE,
    }


# ---- 模型配置（界面热切换） ----

def _current_connection() -> ModelConnection:
    settings = get_settings()
    profile = load_connection(settings)
    if profile is not None:
        return profile
    if settings.INFERENCE_BACKEND == "cloud":
        return ModelConnection(
            mode="cloud", model_name=settings.MODEL_NAME,
            base_url=settings.CLOUD_MODEL_BASE_URL, api_key=settings.CLOUD_MODEL_API_KEY,
        )
    if settings.INFERENCE_BACKEND in ("vllm", "llama_cpp"):
        return ModelConnection(
            mode="lan", model_name=settings.MODEL_NAME,
            base_url=settings.INFERENCE_BASE_URL or f"http://localhost:{settings.INFERENCE_PORT}",
        )
    return ModelConnection(mode="mock")


def _public_connection(profile: ModelConnection) -> dict:
    return {
        **profile.model_dump(exclude={"api_key"}),
        "api_key_configured": bool(profile.api_key and profile.api_key.get_secret_value()),
        "cloud_allowed": get_settings().ALLOW_CLOUD_INFERENCE,
        "presets": [{"label": label, "base_url": url} for label, url in PRESETS.items()],
    }


@router.get("/model-connection", dependencies=[Depends(require_role("admin"))])
async def get_model_connection():
    try:
        profile = _current_connection()
    except AppError:
        return {**_public_connection(ModelConnection(mode="mock")), "error": "已保存的配置无法读取，请重新配置。"}
    return _public_connection(profile)


def _prepare_connection(candidate: ModelConnection) -> ModelConnection:
    try:
        current = _current_connection()
    except AppError:
        current = None
    if (
        candidate.api_key is None and current and candidate.mode == current.mode
        and candidate.base_url.strip().rstrip("/") == current.base_url.strip().rstrip("/")
    ):
        candidate = candidate.model_copy(update={"api_key": current.api_key})
    return validate_connection(candidate, get_settings())


@router.post("/model-connection/test", dependencies=[Depends(require_role("admin"))])
async def test_model_connection(body: ModelConnection):
    candidate = _prepare_connection(body)
    if candidate.mode != "mock":
        await OpenAICompatibleAdapter(candidate).test_connection()
    return {"ok": True}


@router.put("/model-connection", dependencies=[Depends(require_role("admin"))])
async def update_model_connection(body: ModelConnection, user: User = Depends(get_current_user)):
    # 测试操作独立于保存。旧任务继续使用启动时的连接。
    candidate = _prepare_connection(body)
    save_connection(get_settings(), candidate)
    reset_gateway_router()
    get_audit_logger().log(
        user_id=str(user.id), role=user.role, action="model_connection_update", model=candidate.model_name,
        extra={"connection_mode": candidate.mode},
    )
    return _public_connection(candidate)

# 请求字段 → settings 属性 + .env KEY 的映射
_MODEL_ENV_KEYS = {
    "inference_backend": ("INFERENCE_BACKEND", "INFERENCE_BACKEND"),
    "model_name": ("MODEL_NAME", "MODEL_NAME"),
    "model_path": ("MODEL_PATH", "MODEL_PATH"),
    "quantization": ("QUANTIZATION", "QUANTIZATION"),
    "tensor_parallel_size": ("TENSOR_PARALLEL_SIZE", "TENSOR_PARALLEL_SIZE"),
}


def _persist_env(updates: dict) -> list:
    """原子更新当前服务读取的 .env。没有文件的部署保留进程内更新。"""
    env_path = Path(".env")
    if not env_path.is_file():
        return []
    env_path = env_path.resolve()
    try:
        with TemporaryDirectory() as directory:
            staged = Path(directory) / ".env"
            staged.write_bytes(env_path.read_bytes())
            for key, value in updates.items():
                set_key(staged, key, value)
            atomic_write_text(env_path, staged.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        raise AppError("无法保存模型配置，运行配置保持原值", status_code=500) from exc
    return [str(env_path)]

@router.put(
    "/model-config",
    dependencies=[Depends(require_role("admin"))],
)
async def update_model_config(
    body: ModelConfigRequest,
    user: User = Depends(get_current_user),
):
    """先保存配置，再更新网关使用的进程内设置。"""
    settings = get_settings()
    provided = body.model_dump(exclude_none=True)
    if not provided:
        raise AppError("未提供任何可更新的字段", status_code=400)
    if {"inference_backend", "model_name"} & provided.keys() and connection_path(settings).exists():
        raise AppError("此实例已使用模型连接配置，请在模型连接页面修改后端和模型名", status_code=409)

    applied = {_MODEL_ENV_KEYS[name][1]: str(value) for name, value in provided.items()}
    restart_fields = [
        name for name in ("inference_backend", "model_path", "quantization", "tensor_parallel_size")
        if name in provided and getattr(settings, _MODEL_ENV_KEYS[name][0]) != provided[name]
    ]
    env_files = _persist_env(applied)
    for name, value in provided.items():
        setattr(settings, _MODEL_ENV_KEYS[name][0], value)

    # 3. 重置网关单例（下次请求按新配置重建 adapter/model）
    reset_gateway_router()

    # 4. 审计
    get_audit_logger().log(
        user_id=str(user.id),
        role=user.role,
        action="model_config_update",
        extra={"applied": applied, "env_files": env_files},
    )

    return {
        "ok": True,
        "applied": applied,
        "env_persisted": bool(env_files),
        "env_files": env_files,
        "restart_required_fields": restart_fields,
        "note": ("已保存到 .env，网关配置已更新。" if env_files else "网关配置已更新，仅在当前进程生效。")
        + ("推理后端、模型路径、量化或并行参数的变更需在推理服务部署中应用，并重启推理服务。"
           if restart_fields else ""),
    }


@router.get(
    "/audit",
    dependencies=[Depends(require_role("admin"))],
)
async def audit_records(
    limit: int = Query(100, ge=1, le=10000, description="返回最近 N 条"),
    user: User = Depends(get_current_user),  # noqa: ARG001
):
    """审计记录列表（只读，按时间倒序返回最近 limit 条）。"""
    audit = get_audit_logger()
    records = audit.read_all()
    # 倒序取最近 limit 条
    sliced = list(reversed(records))[:limit]
    return {"records": sliced, "count": len(sliced), "total": len(records)}


@router.get(
    "/users",
    response_model=List[UserInfoResponse],
    dependencies=[Depends(require_role("admin"))],
)
async def list_users(
    user: User = Depends(get_current_user),  # noqa: ARG001
    session: AsyncSession = Depends(get_session),
):
    """列出所有用户（仅 admin）。"""
    result = await session.execute(select(User).order_by(User.id))
    users = result.scalars().all()
    return [UserInfoResponse.model_validate(u) for u in users]


@router.post(
    "/users",
    response_model=UserInfoResponse,
    dependencies=[Depends(require_role("admin"))],
)
async def create_user(
    body: UserCreateAdminRequest,
    actor: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """创建用户（仅 admin，后台管理面板版本）。"""
    if body.role not in ALL_ROLES:
        raise AppError(f"无效角色: {body.role}")
    existing = await session.execute(select(User).where(User.username == body.username))
    if existing.scalar_one_or_none() is not None:
        raise AppError("用户名已存在")
    user = User(
        username=body.username,
        role=body.role,
        password_hash=hash_password(body.password),
        is_active=True,
    )
    session.add(user)
    await session.flush()
    await session.commit()
    audit = get_audit_logger()
    audit.log(
        user_id=str(actor.id),
        role=actor.role,
        action="user_create",
        extra={
            "target_id": str(user.id),
            "target": user.username,
            "role": user.role,
            "via": "admin_api",
        },
    )
    return UserInfoResponse.model_validate(user)
