"""修复经验记忆 - 把"哪类错误用哪种修复、是否成功"沉淀为跨项目资产。

表结构（SQLite，data/fix_memory.db）：
    fix_history(sig TEXT PRIMARY KEY, fix_desc TEXT,
                applied_count INT, success_count INT, updated_at TEXT)

sig（错误签名）= "source|code|message前80字符"——不含文件路径，
同一种错误模式跨项目共享经验。

使用方式（BuildLoop 集成）：
- 修复轮：AutoFixer 查询 known_bad（历史上失败 >=3 次的经验）→ 跳过该规则修复，
  直接留给 LLM 轮，避免空转浪费轮次
- 循环结束：按最终错误集回填 success/failure 统计
- 价值：系统越用越准——常见错误第二次直接命中；确认无效的修复不再浪费轮次
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from app.config import get_settings

logger = logging.getLogger("agent.fix_memory")


def error_sig(err: Any) -> str:
    """从 CompileError 提取错误签名（不含文件路径，跨项目共享）。"""
    source = getattr(err, "source", "") or "unknown"
    code = getattr(err, "code", "") or ""
    msg = (getattr(err, "message", "") or "")[:80]
    return "%s|%s|%s" % (source, code, msg)


class FixMemory:
    """修复经验记忆（SQLite 持久化，线程安全）。"""

    # 失败次数达到该阈值且从未成功 → known_bad（跳过规则修复）
    KNOWN_BAD_MIN_FAILURES = 3

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._db_path = db_path or get_settings().FIX_MEMORY_PATH
        parent = Path(self._db_path).parent
        parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=WAL;")
        except Exception:
            pass
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fix_history (
                    sig           TEXT PRIMARY KEY,
                    fix_desc      TEXT DEFAULT '',
                    applied_count INTEGER DEFAULT 0,
                    success_count INTEGER DEFAULT 0,
                    updated_at    TEXT
                )
                """
            )
            self._conn.commit()

    # ---- 写入 ----

    def record_attempt(self, sig: str, fix_desc: str) -> None:
        """记录一次修复尝试（applied_count +1）。"""
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO fix_history (sig, fix_desc, applied_count, success_count, updated_at)
                VALUES (?, ?, 1, 0, ?)
                ON CONFLICT(sig) DO UPDATE SET
                    applied_count = applied_count + 1,
                    fix_desc = excluded.fix_desc,
                    updated_at = excluded.updated_at
                """,
                (sig, fix_desc or "", datetime.now().isoformat(timespec="seconds")),
            )
            self._conn.commit()

    def record_outcome(self, sig: str, success: bool) -> None:
        """回填修复结果（success_count +1 或保持）。"""
        if not success:
            return  # success_count 默认 0；失败不需要写
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO fix_history (sig, fix_desc, applied_count, success_count, updated_at)
                VALUES (?, '', 1, 1, ?)
                ON CONFLICT(sig) DO UPDATE SET
                    success_count = success_count + 1,
                    updated_at = excluded.updated_at
                """,
                (sig, datetime.now().isoformat(timespec="seconds")),
            )
            self._conn.commit()

    # ---- 查询 ----

    def lookup(self, sig: str) -> Optional[Dict[str, Any]]:
        """查询经验记录。返回 {applied_count, success_count, known_bad} 或 None。

        known_bad 语义（重要）：仅当「失败 >= KNOWN_BAD_MIN_FAILURES 次 且 从未成功过」
        才判定。不能用 applied-success>=N：泛化 message（如 SyntaxError: invalid syntax）
        会把可修复与不可修复的近亲错误混入同一签名统计，历史失败不应否决历史上
        证明有效的修复。
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT applied_count, success_count, fix_desc FROM fix_history WHERE sig = ?",
                (sig,),
            ).fetchone()
        if row is None:
            return None
        applied = int(row["applied_count"] or 0)
        success = int(row["success_count"] or 0)
        known_bad = applied >= self.KNOWN_BAD_MIN_FAILURES and success == 0
        return {
            "fix_desc": row["fix_desc"] or "",
            "applied_count": applied,
            "success_count": success,
            "known_bad": known_bad,
        }

    def known_bad_sigs(self, sigs: list) -> Dict[str, Dict[str, Any]]:
        """批量过滤出 known_bad 的签名（供 AutoFixer 跳过）。"""
        out: Dict[str, Dict[str, Any]] = {}
        for sig in sigs:
            rec = self.lookup(sig)
            if rec and rec["known_bad"]:
                out[sig] = rec
        return out

    def stats(self) -> Dict[str, Any]:
        """全局统计（管理页/调试用）。"""
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) AS n FROM fix_history").fetchone()["n"]
            rows = self._conn.execute(
                """
                SELECT sig, fix_desc, applied_count, success_count FROM fix_history
                ORDER BY applied_count DESC LIMIT 50
                """
            ).fetchall()
        entries = []
        for r in rows:
            applied, success = int(r["applied_count"] or 0), int(r["success_count"] or 0)
            entries.append({
                "sig": r["sig"],
                "fix_desc": r["fix_desc"],
                "applied_count": applied,
                "success_count": success,
                "known_bad": applied >= self.KNOWN_BAD_MIN_FAILURES and success == 0,
            })
        return {"total": int(total or 0), "entries": entries}

    def close(self) -> None:
        with self._lock:
            self._conn.close()


# ---- 单例 ----

_memory: Optional[FixMemory] = None
_memory_lock = threading.Lock()


def get_fix_memory() -> Optional[FixMemory]:
    """获取全局 FixMemory 单例；初始化失败返回 None（记忆功能降级关闭）。"""
    global _memory
    if _memory is not None:
        return _memory
    with _memory_lock:
        if _memory is None:
            try:
                _memory = FixMemory()
            except Exception as e:
                logger.warning("FixMemory 初始化失败（经验记忆降级关闭）: %s", e)
                return None
    return _memory


def reset_fix_memory_for_test(db_path: Optional[str] = None) -> Optional[FixMemory]:
    """测试用：重置单例（可指定临时库路径）。"""
    global _memory
    with _memory_lock:
        if _memory is not None:
            try:
                _memory.close()
            except Exception:
                pass
        _memory = FixMemory(db_path) if db_path else None
        return _memory
