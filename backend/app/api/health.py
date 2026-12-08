"""健康检查与就绪探针。"""
import asyncio
import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text
from app.config import get_settings
from app.audit.verifier import AuditVerifier
from app.gateway.router import get_gateway_router
from app.models.db import engine

router = APIRouter(tags=["health"])
logger = logging.getLogger(__name__)


@router.get("/health")
async def health():
    """存活探针：服务进程是否在运行。"""
    return {"status": "ok"}


@router.get("/ready")
async def readiness():
    """就绪探针：依赖项是否就绪（DB 连接 + 审计链完整性）。"""
    settings = get_settings()
    checks: dict[str, str] = {}

    # 检查审计日志哈希链
    try:
        verifier = AuditVerifier(settings.AUDIT_LOG_PATH, settings.AUDIT_HASH_SEED)
        is_valid, _ = await asyncio.to_thread(verifier.verify)
        checks["audit_chain"] = "ok" if is_valid else "broken"
    except Exception:
        logger.exception("审计链检查失败")
        checks["audit_chain"] = "error"

    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        logger.exception("数据库检查失败")
        checks["database"] = "error"

    # 检查工作区目录
    try:
        from pathlib import Path
        Path(settings.WORKSPACE_ROOT).mkdir(parents=True, exist_ok=True)
        checks["workspace"] = "ok"
    except OSError:
        logger.exception("工作区检查失败")
        checks["workspace"] = "error"

    gateway = await get_gateway_router().health()
    checks["inference"] = "ok" if gateway["healthy"] else "unavailable"

    all_ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"ready": all_ok, "checks": checks}, status_code=200 if all_ok else 503)
