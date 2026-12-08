"""将生成文件写入工作区，并记录代码风格检查结果。"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from app.agent.state import AgentState, append_message
from app.agent.style import (
    CodeStyleProfile,
    auto_rewrite,
    check_consistency,
    get_language_default,
)
from app.agent.workspace import get_workspace

logger = logging.getLogger("agent.nodes.writer")


async def writer_node(state: AgentState) -> Dict[str, Any]:
    """写入工作区，附风格检查 + 重写。返回 {project_id, status, generated_files, messages}。"""
    project_id = state.get("project_id", "")
    generated = dict(state.get("generated_files") or {})
    code_style_dict = dict(state.get("code_style") or {})
    primary_language = state.get("primary_language", "") or "python"

    ws = get_workspace()
    if not project_id:
        project_id = ws.create_project(
            state.get("user_id", ""),
            state.get("project_name", "") or "generated_project",
        )
    profile = (
        CodeStyleProfile.from_dict(code_style_dict) if code_style_dict else get_language_default(primary_language)
    )

    rewritten: List[Dict[str, Any]] = []
    violations_total = 0
    written: Dict[str, str] = {}
    failed: List[Dict[str, Any]] = []

    for rel_path, content in generated.items():
        if _is_code_file(rel_path):
            try:
                violations = check_consistency(content, profile, primary_language, rel_path)
                violations_total += len(violations)
            except Exception as e:
                logger.warning("风格检查失败 %s: %s", rel_path, e)
                violations = []

            try:
                rewrite_result = auto_rewrite(content, profile, primary_language)
                if rewrite_result.applied:
                    rewritten.append({
                        "file": rel_path,
                        "applied": rewrite_result.applied,
                        "violations_before": len(violations),
                    })
                    content = rewrite_result.content
            except Exception as e:
                logger.warning("风格重写失败 %s: %s", rel_path, e)

        # 写入（重写后）
        try:
            ws.write_file(project_id, rel_path, content)
            written[rel_path] = content
        except Exception as e:
            logger.warning("写入文件失败 %s: %s", rel_path, e)
            failed.append({"path": rel_path, "error": str(e)})

    msg = "💾 写入完成：%d 个文件；风格检查 %d 项不一致，自动重写 %d 个文件。" % (
        len(written), violations_total, len(rewritten),
    )
    error = None
    if failed:
        error = "有 %d 个文件写入失败" % len(failed)
        msg += " " + error
    return {
        "project_id": project_id,
        "generated_files": written,
        "status": "write_failed" if failed else "building",
        "error": error,
        "messages": append_message(
            state,
            msg,
            {
                "node": "writer",
                "written": list(written),
                "failed": failed,
                "violations": violations_total,
                "rewritten": rewritten,
                "code_style_source": code_style_dict.get("source", "language_default"),
            },
        ),
    }


def _is_code_file(path: str) -> bool:
    """是否为代码文件（值得做风格检查/重写）。"""
    return path.lower().endswith((
        ".py", ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".hh", ".hxx",
        ".ts", ".tsx", ".js", ".jsx",
        ".go", ".rs", ".java", ".kt",
    ))
