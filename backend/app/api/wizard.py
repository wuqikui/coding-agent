"""首次运行向导 API 路由。

路由前缀 /api/wizard：
- GET  /state        查询当前向导状态（公开，首次运行时管理员账号尚未创建）
- POST /run          执行步骤（全跑或单步；首次运行无管理员时允许）
- POST /reset        重置向导（需 admin，避免误操作）
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import ROLE_ADMIN, User
from app.core.exceptions import AppError, AuthError, ForbiddenError
from app.deps import get_current_user_optional, require_role
from app.init_wizard import STEP_ORDER, get_wizard
from app.models.db import get_session

logger = logging.getLogger("api.wizard")

router = APIRouter(prefix="/api/wizard", tags=["wizard"])


class RunRequest(BaseModel):
    step: Optional[str] = Field(
        None, description="单步执行；为空则跑全部未完成步骤"
    )
    resume_from: Optional[str] = Field(
        None, description="从指定步骤继续（清掉该步及之后的完成标记）"
    )


@router.get("/state")
async def state(user: Optional[User] = Depends(get_current_user_optional)):
    """向未认证用户只公开进度，管理员可查看详细记录。"""
    wizard = get_wizard()
    s = wizard.get_state()
    if user is None or user.role != ROLE_ADMIN:
        s = {key: s[key] for key in ("current_step", "completed_steps", "progress", "ready")}
    s["steps"] = STEP_ORDER
    return s


@router.post("/run")
async def run(
    body: RunRequest,
    user: Optional[User] = Depends(get_current_user_optional),
    session: AsyncSession = Depends(get_session),
):
    """首次运行允许初始化，已有管理员后仅管理员可执行。"""
    if user is None:
        admin_exists = await session.scalar(select(User.id).where(User.role == ROLE_ADMIN).limit(1))
        if admin_exists is not None:
            raise AuthError("初始化后需管理员登录")
    elif user.role != ROLE_ADMIN:
        raise ForbiddenError("仅管理员可执行向导")
    if body.step and body.resume_from:
        raise AppError("step 和 resume_from 只能提供一个")
    selected_step = body.step or body.resume_from
    if selected_step and selected_step not in STEP_ORDER:
        raise AppError("未知的向导步骤")
    wizard = get_wizard()
    if body.resume_from:
        result = await wizard.resume_from(body.resume_from)
        return {"stopped_at": result.get("stopped_at"), "state": wizard.get_state()}
    if body.step:
        result = await wizard.run_step(body.step)
        return {
            "step": result.step,
            "status": result.status,
            "message": result.message,
            "data": result.data,
            "duration_ms": result.duration_ms,
            "state": wizard.get_state(),
        }
    # 默认 run_all
    result = await wizard.run_all()
    return {
        "stopped_at": result.get("stopped_at"),
        "state": wizard.get_state(),
    }


@router.post("/reset", dependencies=[Depends(require_role("admin"))])
async def reset():
    """重置向导（仅 admin）。"""
    wizard = get_wizard()
    wizard.reset()
    return {"ok": True, "state": wizard.get_state()}
