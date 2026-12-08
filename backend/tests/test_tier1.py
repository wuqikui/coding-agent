"""第一档增强测试：符号联动 / 修复经验记忆 / 运行时验证 / 增量修复。

- TR-A1: explorer 联动符号图谱（digest 注入 + symbols 工具）
- TR-A2: FixMemory 经验记忆（记录/回填/known_bad 跳过/统计）
- TR-A3: 运行时验证（行为错误的代码即使编译通过也被 pytest 拦截）
- TR-A4: 增量修复（修复轮最小化提示 + 只改受影响文件 + 幻觉新文件过滤）
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.agent.nodes import _common
from app.sandbox.runner import SandboxRunner
from app.agent.build_loop import AutoFixer, BuildLoop, CompileError, reset_build_loop_for_test
from app.agent.explorer import ExploreCorpus, _execute_tool, run_exploration
from app.agent.fix_memory import FixMemory, error_sig, reset_fix_memory_for_test


def _run(coro):
    return asyncio.run(coro)


class _FakeRouter:
    pass


# ============================================================================
# TR-A2: FixMemory
# ============================================================================


def test_fix_memory_record_and_known_bad():
    with tempfile.TemporaryDirectory() as td:
        mem = FixMemory(os.path.join(td, "fix.db"))
        try:
            sig = "python|ModuleNotFoundError|No module named 'x'"
            for _ in range(3):
                mem.record_attempt(sig, "追加依赖")
            # 失败 3 次且从未成功 → known_bad
            rec = mem.lookup(sig)
            assert rec is not None and rec["applied_count"] == 3
            assert rec["known_bad"] is True

            # 成功过一次后不再算 known_bad
            mem.record_outcome(sig, success=True)
            rec2 = mem.lookup(sig)
            assert rec2["known_bad"] is False
            assert rec2["success_count"] == 1
        finally:
            mem.close()
    print("[PASS] FixMemory: 记录/回填/known_bad 阈值判定")


def test_fix_memory_error_sig_excludes_file():
    """签名不含文件路径：同一错误模式跨文件/跨项目共享经验。"""
    e1 = CompileError(file="a.py", line=1, message="No module named 'x'", code="ModuleNotFoundError", source="python")
    e2 = CompileError(file="b.py", line=9, message="No module named 'x'", code="ModuleNotFoundError", source="python")
    assert error_sig(e1) == error_sig(e2)
    print("[PASS] error_sig 不含文件路径（跨项目共享经验）")


def test_autofixer_skips_known_bad():
    """known_bad 的错误：AutoFixer 跳过规则修复并给出说明。"""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "main.py").write_text("import fakepkg\n", encoding="utf-8")
        mem = FixMemory(os.path.join(td, "fix.db"))
        try:
            err = CompileError(file="", message="No module named 'fakepkg'",
                               code="ModuleNotFoundError", source="python")
            sig = error_sig(err)
            for _ in range(3):
                mem.record_attempt(sig, "追加依赖")
            fixer = AutoFixer(root, memory=mem)
            actions = fixer.fix_errors([err])
            # 已知无效的修复被跳过（不重复写 requirements.txt）
            assert not any(a.applied for a in actions)
            assert any("经验记忆" in a.description for a in actions)
            assert len(fixer.last_skipped_sigs) == 1
            req_path = root / "requirements.txt"
            assert not req_path.exists() or "fakepkg" not in req_path.read_text(encoding="utf-8")
        finally:
            mem.close()
    print("[PASS] AutoFixer known_bad 跳过：不再浪费修复轮次")


def test_build_loop_memory_backfill_on_success():
    """e2e：修复成功后经验记忆回填 success。"""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "main.py").write_text(
            "def add(a, b)\n    return a + b\n", encoding="utf-8"  # 漏冒号，规则可修
        )
        mem = FixMemory(os.path.join(td, "fix.db"))
        try:
            reset_build_loop_for_test()
            loop = BuildLoop(sandbox=SandboxRunner(mode="process"), memory=mem)
            result = _run(loop.run(root, ["main.py"]))
            assert result.status == "passed"
            # 找到补冒号修复对应的经验记录
            hits = [s for s in mem.stats()["entries"] if "SyntaxError" in s["sig"]]
            assert hits and hits[0]["success_count"] >= 1, hits
        finally:
            mem.close()
    print("[PASS] BuildLoop 成功回填：错误签名 success_count>=1")


# ============================================================================
# TR-A3: 运行时验证（编译通过 ≠ 行为正确）
# ============================================================================


def test_runtime_verification_catches_wrong_behavior():
    """e2e：add(a,b) 写成 a-b，编译通过但 pytest 断言失败 → 工程循环报 failed。"""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "main.py").write_text(
            "def add(a, b):\n    return a - b\n", encoding="utf-8"  # 行为错误
        )
        tdir = root / "tests"
        tdir.mkdir()
        (tdir / "test_main.py").write_text(
            "from main import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
            encoding="utf-8",
        )
        mem = FixMemory(os.path.join(td, "fix.db"))
        try:
            reset_build_loop_for_test()
            loop = BuildLoop(sandbox=SandboxRunner(mode="process"), memory=mem)
            result = _run(loop.run(root, ["main.py", "tests/test_main.py"]))
            print("  status=%s rounds=%d errors=%s" % (
                result.status, result.rounds, [e.code for e in result.errors]))
            assert result.status == "failed", "行为错误必须被运行时验证拦截"
            assert any(e.code == "AssertionError" for e in result.errors), \
                "应解析出 AssertionError（交 LLM 修复轮）"
            # 无规则修改发生，不得记成一次失败的修复尝试。
            hits = [s for s in mem.stats()["entries"] if "AssertionError" in s["sig"]]
            assert not hits
        finally:
            mem.close()
    print("[PASS] 运行时验证：pytest 断言失败进修复循环（编译通过 ≠ 正确）")


# ============================================================================
# TR-A1: 符号图谱联动
# ============================================================================


def test_symbols_tool_execution():
    corpus = ExploreCorpus({"calc.py": "def add(a, b):\n    return a + b\n"})
    lookup = lambda p: [  # noqa: E731
        {"kind": "function", "signature": "def add(a, b)", "file_path": "calc.py", "line_start": 1}
    ]
    obs, ok = _execute_tool(corpus, "symbols", {"pattern": "add"}, lookup)
    assert ok and "calc.py:1" in obs and "def add" in obs
    # 无 lookup 时优雅降级
    obs2, ok2 = _execute_tool(corpus, "symbols", {"pattern": "add"}, None)
    assert not ok2 and "不可用" in obs2
    # 查询异常不抛出
    def bad_lookup(p):
        raise RuntimeError("db locked")
    obs3, ok3 = _execute_tool(corpus, "symbols", {"pattern": "x"}, bad_lookup)
    assert not ok3 and "失败" in obs3
    print("[PASS] symbols 工具：命中/不可用/异常 三态安全")


def test_symbol_digest_injected_into_prompt():
    """首轮提示词包含符号速览（从盲搜变导航搜）。"""
    captured = []

    async def fake_call_llm(router, user_id, role, system, user, max_tokens=2048, **kw):
        captured.append(user)
        return '{"tool": "finish", "args": {"summary": "ok"}}'

    original = _common.call_llm
    _common.call_llm = fake_call_llm
    try:
        result = _run(run_exploration(
            _FakeRouter(), "u1", "dev", "写计算器", ExploreCorpus({"calc.py": "x = 1\n"}),
            symbol_digest=["function def add(a, b) @ calc.py:1"],
        ))
    finally:
        _common.call_llm = original
    assert result["status"] == "ok"
    assert "符号速览" in captured[0] and "calc.py:1" in captured[0]
    print("[PASS] 符号速览注入首轮提示词")


# ============================================================================
# TR-A4: 增量修复
# ============================================================================


def test_generator_fix_round_minimal_patch():
    """修复轮：使用 _SYSTEM_FIX、只合并受影响文件、过滤幻觉新文件。"""
    from app.agent.nodes import generator as gen_mod
    from app.agent.state import initial_state

    captured = {}

    async def fake_call_llm(router, user_id, role, system, user, max_tokens=2048, **kw):
        captured["system"] = system
        captured["temperature"] = kw.get("temperature")
        # 只修 main.py + 附带一个幻觉新文件
        return '{"main.py": "fixed content", "hacky_new.py": "should be dropped"}'

    original = _common.call_llm
    _common.call_llm = fake_call_llm
    try:
        state = initial_state(user_query="q", user_id="u1", role="dev")
        state.update({
            "status": "failed",                      # 修复重入
            "build_log": "AssertionError: assert -1 == 3",
            "primary_language": "python",
            "project_name": "demo",
            "file_tree": ["main.py", "utils.py"],
            "generated_files": {"main.py": "old", "utils.py": "keep me"},
            "fix_rounds": 1,
        })
        out = _run(gen_mod.generator_node(state))
    finally:
        _common.call_llm = original

    # 使用修复专用系统提示词 + 修复轮温度 0.0
    assert "最小化修复" in captured["system"]
    assert captured["temperature"] == 0.0
    generated = out["generated_files"]
    # 只改受影响文件，未提及的保持不变
    assert generated["main.py"] == "fixed content"
    assert generated["utils.py"] == "keep me"
    # 幻觉新文件被过滤
    assert "hacky_new.py" not in generated
    print("[PASS] 增量修复：最小化提示词 + 子集合并 + 幻觉新文件过滤")


def test_generator_fix_round_skeleton_fallback_protected():
    """修复轮解析失败回退默认骨架时，视为无变更（不用骨架覆盖项目）。"""
    from app.agent.nodes import generator as gen_mod
    from app.agent.state import initial_state

    async def fake_call_llm(router, user_id, role, system, user, max_tokens=2048, **kw):
        return "这不是 JSON（mock 模板）"  # 解析失败 → 兜底骨架

    original = _common.call_llm
    _common.call_llm = fake_call_llm
    try:
        state = initial_state(user_query="q", user_id="u1", role="dev")
        state.update({
            "status": "failed",
            "build_log": "err",
            "primary_language": "python",
            "project_name": "demo",
            "file_tree": ["main.py"],
            "generated_files": {"main.py": "real code", "utils.py": "keep"},
        })
        out = _run(gen_mod.generator_node(state))
    finally:
        _common.call_llm = original
    # 项目未被骨架覆盖，保留既有内容
    assert out["generated_files"]["main.py"] == "real code"
    assert out["generated_files"]["utils.py"] == "keep"
    print("[PASS] 修复轮骨架回退保护：解析失败 = 无变更")


def test_mock_skeleton_contains_tests():
    """mock 默认骨架带测试文件（运行时验证闭环在 mock 模式可演示）。"""
    skeleton = _common.default_skeleton("python", "demo")
    assert "tests/test_main.py" in skeleton
    assert "def test_add_normal" in skeleton["tests/test_main.py"]
    assert "tests/test_main.py" in _common.default_file_tree("python", "demo")
    print("[PASS] mock 骨架含测试文件")


if __name__ == "__main__":
    test_fix_memory_record_and_known_bad()
    test_fix_memory_error_sig_excludes_file()
    test_autofixer_skips_known_bad()
    test_build_loop_memory_backfill_on_success()
    test_runtime_verification_catches_wrong_behavior()
    test_symbols_tool_execution()
    test_symbol_digest_injected_into_prompt()
    test_generator_fix_round_minimal_patch()
    test_generator_fix_round_skeleton_fallback_protected()
    test_mock_skeleton_contains_tests()
    print("\n=== 第一档增强测试全部通过 ===")
