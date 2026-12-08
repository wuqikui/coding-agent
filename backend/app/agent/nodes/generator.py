"""Generator 节点 - 按 file_tree 调用 GatewayRouter 生成代码。

策略：
1. 一次 LLM 调用生成全部文件（要求 JSON {path: content}）。
2. 解析优先级：JSON > 骨架解析(mock 模板) > 默认骨架(按语言)。
3. 真实 LLM 失败/mock 兜底均能产出非空 generated_files。
4. 修复重入：state.status=="failed" 时 fix_rounds +1。
"""
from __future__ import annotations

import logging
from typing import Any, Dict

from app.agent.state import AgentState, append_message
from app.deps import get_audit_logger
from app.gateway.router import get_gateway_router
from . import _common

logger = logging.getLogger("agent.nodes.generator")

_SYSTEM = (
    "你是资深工程师。按文件树生成完整可运行的项目代码。\n"
    "输出【严格 JSON】：{\"<相对路径>\": \"<文件完整内容>\", ...}\n"
    "要求：覆盖文件树中的所有文件；内容为纯代码，不要 markdown 围栏；不要解释。\n"
    "必须同时产出测试文件验证核心逻辑的行为正确（python 项目生成 tests/test_*.py，"
    "从项目根导入被测模块，覆盖主要函数的正常与边界用例）——"
    "测试会真实执行，断言失败将触发修复循环。\n"
    "若收到修复指令，请针对 build_log 中的错误最小化修复。"
)

# 修复轮专用：最小化改动，只输出受影响文件（未提及的文件保持不变）
_SYSTEM_FIX = (
    "你是资深工程师。上一轮构建/测试失败，请做【最小化修复】。\n"
    "输出【严格 JSON】：只包含需要修改的文件的完整新内容 {\"<相对路径>\": \"<内容>\"}\n"
    "规则：未提及的文件将保持不变，因此不要输出未受影响的文件；"
    "只针对构建日志中的错误改动，不要顺手重构；若日志是测试断言失败，"
    "优先修复被测代码而非测试本身（除非测试明显有误）；"
    "内容为纯代码，不要 markdown 围栏；不要解释。"
)


async def generator_node(state: AgentState) -> Dict[str, Any]:
    """按 file_tree 生成代码。返回 {generated_files, file_tree, fix_rounds, status, messages}。"""
    user_query = state.get("user_query", "")
    user_id = state.get("user_id", "")
    role = state.get("role", "")
    primary_language = state.get("primary_language", "")
    project_name = state.get("project_name", "")
    file_tree = list(state.get("file_tree") or [])
    build_log = state.get("build_log", "")
    prev_status = state.get("status", "")

    # 修复重入计数；修复轮温度固定 0.0（修 bug 不要创意），正常生成 0.2
    is_fix = prev_status == "failed"
    fix_rounds = int(state.get("fix_rounds", 0)) + (1 if is_fix else 0)
    gen_temperature = 0.0 if is_fix else 0.2

    router = get_gateway_router()
    exploration = state.get("exploration", {}) or {}
    exp_summary = str(exploration.get("summary") or "").strip()
    exp_part = ""
    if exp_summary:
        exp_part = "已有代码探索发现（复用其约定与符号）：%s\n" % exp_summary[:500]
    user_prompt = (
        "用户需求：%s\n语言：%s\n项目名：%s\n"
        "文件树：\n%s\n"
        "代码风格：%s\n"
        "%s"
        % (
            user_query,
            primary_language or "python",
            project_name or "generated_project",
            "\n".join("- " + p for p in file_tree) or "- (无，请自行规划)",
            str(state.get("code_style", {})),
            exp_part,
        )
    )
    if is_fix and build_log:
        run_result = state.get("run_result") or {}
        errors = run_result.get("errors") or []
        user_prompt += "\n上一轮构建日志末尾：\n%s\n" % build_log[-4000:]
        files = state.get("generated_files") or {}
        error_paths = dict.fromkeys(error.get("file") for error in errors if error.get("file"))
        budget = 8000
        for path in error_paths:
            if path in files and budget > 0:
                snippet = files[path][:min(3000, budget)]
                user_prompt += "\n文件 %s 的当前内容：\n%s\n" % (path, snippet)
                budget -= len(snippet)

    raw = await _common.call_llm(
        router, user_id, role,
        _SYSTEM_FIX if is_fix else _SYSTEM,
        user_prompt, max_tokens=4096, temperature=gen_temperature,
    )

    generated, llm_fallback = _build_generated(
        raw, file_tree, primary_language or "python", project_name or "generated_project",
        allow_raw_single=not is_fix,
    )

    # 修复轮保护：
    # 1) 响应解析失败（走了兜底）→ 视为"无变更"，绝不用兜底内容覆盖既有项目
    # 2) 过滤掉 prev_files/file_tree 之外的新路径（防幻觉新文件扩大改动面）
    if is_fix:
        prev_files = dict(state.get("generated_files") or {})
        if llm_fallback:
            logger.warning("修复轮 LLM 响应解析失败，本次视为无变更")
            generated = {}
        allowed = set(prev_files.keys()) | set(file_tree)
        filtered = {k: v for k, v in generated.items() if k in allowed}
        dropped = set(generated.keys()) - set(filtered.keys())
        if dropped:
            logger.info("修复轮过滤幻觉新文件: %s", sorted(dropped))
        generated = filtered

    # 合并既有生成结果（修复时保留未变文件）
    if is_fix:
        prev_files = dict(state.get("generated_files") or {})
        prev_files.update(generated)
        generated = prev_files

    # 审计
    try:
        audit = get_audit_logger()
        audit.log(
            user_id=user_id,
            role=role,
            action="agent_generate",
            model=getattr(router, "_model", ""),
            prompt=user_prompt[:2000],
            extra={
                "files": list(generated.keys()),
                "file_count": len(generated),
                "fix_rounds": fix_rounds,
                "is_fix": is_fix,
            },
        )
    except Exception as e:
        logger.warning("agent_generate 审计失败: %s", e)

    # 同步 file_tree（以实际生成文件为准，保证后续 writer 一致）
    final_tree = sorted(generated.keys()) if generated else file_tree

    msg = "✍ 代码生成完成：%d 个文件%s。" % (
        len(generated),
        "（修复第 %d 轮）" % fix_rounds if is_fix else "",
    )
    return {
        "generated_files": generated,
        "file_tree": final_tree,
        "fix_rounds": fix_rounds,
        "status": "generating",
        "messages": append_message(
            state, msg, {"node": "generator", "files": list(generated.keys()), "fix_rounds": fix_rounds}
        ),
    }


def _build_generated(
    raw: str,
    file_tree: list,
    language: str,
    project_name: str,
    allow_raw_single: bool = True,
) -> tuple:
    """从 LLM 响应中构造 {path: content}。

    Args:
        allow_raw_single: 单文件场景是否允许"整段响应当作文件内容"的回退。
            修复轮传 False——修复协议要求 JSON，纯文本响应视为解析失败。

    Returns:
        (files, fallback)：fallback=True 表示走了兜底路径（响应解析失败），
        修复轮应视为"无变更"而不是用兜底内容覆盖项目。
    """
    # 1. JSON
    parsed = _common.parse_json_safely(raw)
    if isinstance(parsed, dict) and parsed:
        out = {}
        for k, v in parsed.items():
            if isinstance(k, str) and isinstance(v, str):
                out[k.strip()] = v
        if out:
            return out, False

    # 2. 骨架解析（mock 模板）
    skeleton = _common.parse_skeleton(raw)
    if skeleton:
        return skeleton, False

    # 3. file_tree 单文件 → 整段响应作为该文件内容
    if allow_raw_single and len(file_tree) == 1 and raw.strip():
        return {file_tree[0]: raw.strip() + "\n"}, False

    # 4. 默认骨架（兜底）
    default = _common.default_skeleton(language, project_name)
    if default:
        return default, True

    # 5. 终极兜底
    return {"README.md": "# 生成失败\n\nLLM 未返回有效内容。\n\n```\n%s\n```" % raw[:2000]}, True
