"""LangGraph 编排 - 完整项目生成管线。

优先使用 langgraph（如已安装）；未安装时降级到内置的顺序运行器
（FallbackGraph），保证管线在任何环境都能跑通。

图结构：
    planner → retriever → explorer → architect → generator → writer → runner
        └ explorer: agentic grep/glob/read 迭代探索（降级安全，绝不阻断）
        └ runner 失败且 fix_rounds<1 → 回 generator（LLM 修复重试 1 轮）
        └ 否则 → finalizer → END

修复轮次上限（Task 8）：
- 规则修复：BuildLoop 内部最多 N=settings.MAX_FIX_ROUNDS（≥5）轮，
  对编译错误做规则化自动修复（include/std::/分号/CMake 可见性等）。
- LLM 修复：graph 条件边控制，最多 1 轮（fix_rounds<1），由 generator 节点
  根据 build_log 错误重新生成代码，再回 runner 再跑 N 轮规则修复。
- 总上限：N 规则 + 1 LLM + N 规则 = 2N+1 轮（N≥5 时 ≥11 轮）。
"""
from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Dict, Optional

from app.agent.nodes import NODES, NODE_ORDER
from app.agent.state import AgentState, initial_state

logger = logging.getLogger("agent.graph")

try:  # langgraph 可选依赖
    from langgraph.graph import END, StateGraph  # type: ignore

    _HAS_LANGGRAPH = True
except Exception:  # pragma: no cover - 环境差异
    _HAS_LANGGRAPH = False
    StateGraph = None  # type: ignore
    END = "END"  # type: ignore


def _runner_route(state: Dict[str, Any]) -> str:
    """runner 条件边：失败且 LLM 修复轮次<1 → 回 generator；否则 → finalizer。

    注：BuildLoop 内部已跑最多 N=settings.MAX_FIX_ROUNDS（≥5）轮规则修复；
    此处只控制 LLM 修复重试上限（保守 1 轮，避免循环放大成本）。
    """
    if state.get("status") == "failed" and int(state.get("fix_rounds", 0) or 0) < 1:
        return "generator"
    return "finalizer"


# ---- langgraph 实现 ----


def _build_langgraph():
    """用 langgraph 构建编译图。"""
    g = StateGraph(AgentState)
    for name in NODE_ORDER:
        g.add_node(name, NODES[name])
    # finalizer 由 runner 的条件边进入。
    linear_order = NODE_ORDER[:-1]
    g.set_entry_point(linear_order[0])
    for current, following in zip(linear_order, linear_order[1:]):
        g.add_edge(current, following)
    g.add_conditional_edges("runner", _runner_route)
    g.add_edge("finalizer", END)
    return g.compile()


# ---- 降级运行器 ----


class FallbackGraph:
    """langgraph 未安装时的顺序运行器，提供与编译图一致的 ainvoke / astream。

    支持 runner→generator 的单次修复重试（与条件边语义一致）。
    """

    name = "FallbackGraph"

    @staticmethod
    async def _run_nodes(state: Dict[str, Any]) -> AsyncIterator[str]:
        build_start = NODE_ORDER.index("generator")
        for name in NODE_ORDER[:build_start]:
            state.update(await NODES[name](state))
            yield name

        for _ in range(2):
            for name in NODE_ORDER[build_start:-1]:
                state.update(await NODES[name](state))
                yield name
            if _runner_route(state) != "generator":
                break
        state.update(await NODES["finalizer"](state))
        yield "finalizer"

    async def ainvoke(self, input_state: Dict[str, Any], config: Optional[Dict] = None) -> Dict[str, Any]:
        """顺序执行全部节点，返回最终 state。"""
        state = dict(input_state)
        async for _ in self._run_nodes(state):
            pass
        return state

    async def astream(self, input_state: Dict[str, Any], config: Optional[Dict] = None) -> AsyncIterator[Dict[str, Any]]:
        """每个节点完成后发送新追加的消息。"""
        state = dict(input_state)
        prev_msg_count = len(state.get("messages") or [])
        async for name in self._run_nodes(state):
            messages = state.get("messages") or []
            for message in messages[prev_msg_count:]:
                yield {"node": name, **message}
            prev_msg_count = len(messages)


# ---- 统一构建入口 ----


def build_agent_graph():
    """构建 Agent 图：langgraph 可用则用之，否则返回 FallbackGraph。"""
    if _HAS_LANGGRAPH:
        try:
            return _build_langgraph()
        except Exception as e:
            logger.warning("langgraph 构建失败，降级到 FallbackGraph: %s", e)
    return FallbackGraph()


# ---- 便捷运行函数（供 API 直接调用，避免关心图类型）----


async def run_pipeline(
    user_query: str,
    user_id: str = "",
    role: str = "",
    project_id: str = "",
    project_name: str = "",
) -> Dict[str, Any]:
    """非流式跑完整管线，返回最终 state。"""
    graph = build_agent_graph()
    state = initial_state(
        user_query=user_query,
        user_id=user_id,
        role=role,
        project_id=project_id,
        project_name=project_name,
    )
    if hasattr(graph, "ainvoke"):
        return await graph.ainvoke(state)
    # 兜底
    return await FallbackGraph().ainvoke(state)


async def stream_pipeline(
    user_query: str,
    user_id: str = "",
    role: str = "",
    project_id: str = "",
    project_name: str = "",
) -> AsyncIterator[Dict[str, Any]]:
    """流式跑管线，逐节点 yield 消息 chunk。"""
    graph = build_agent_graph()
    state = initial_state(
        user_query=user_query,
        user_id=user_id,
        role=role,
        project_id=project_id,
        project_name=project_name,
    )
    if isinstance(graph, FallbackGraph):
        async for chunk in graph.astream(state):
            yield chunk
        return
    message_count = len(state["messages"])
    async for update in graph.astream(state, stream_mode="updates"):
        for node, values in update.items():
            messages = (values or {}).get("messages") or []
            for message in messages[message_count:]:
                yield {"node": node, **message}
            message_count = max(message_count, len(messages))
