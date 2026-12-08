"""汇总已完成的步骤与验证结果。"""
from __future__ import annotations

import logging
from typing import Any, Dict

from app.agent.state import AgentState, append_message

logger = logging.getLogger("agent.nodes.finalizer")


async def finalizer_node(state: AgentState) -> Dict[str, Any]:
    """汇总最终结果。返回 {status, run_result, messages}。"""
    generated = state.get("generated_files") or {}
    run_result = state.get("run_result") or {}
    project_id = state.get("project_id", "")
    status = state.get("status", "")

    final_status = status or "unknown"
    if final_status == "done":
        headline = "✅ 项目文件已生成，构建检查通过。"
    elif final_status == "partial":
        headline = "⚠ 项目文件已生成，部分组件通过构建检查。"
    elif final_status in ("failed", "write_failed"):
        headline = "❌ 项目生成结束，文件写入或构建失败。"
    else:
        headline = "⚠ 项目文件已生成，构建尚未验证。"

    summary = (
        "%s\n"
        "项目 ID：%s\n"
        "生成文件：%d 个\n"
        "项目类型：%s"
    ) % (
        headline,
        project_id or "(未创建)",
        len(generated),
        run_result.get("project_type", "unknown"),
    )

    return {
        "status": final_status,
        "run_result": run_result,
        "messages": append_message(
            state,
            summary,
            {
                "node": "finalizer",
                "project_id": project_id,
                "file_count": len(generated),
                "files": list(generated.keys()),
                "status": final_status,
            },
        ),
    }
