"""审计日志的规范化哈希计算。"""
import hashlib
import json


def compute_entry_hash(entry: dict, hash_prev: str) -> str:
    content = {k: v for k, v in entry.items() if k not in ("hash_prev", "hash_curr")}
    canonical = json.dumps(content, sort_keys=True, ensure_ascii=False)
    content_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return hashlib.sha256((hash_prev + content_hash).encode("utf-8")).hexdigest()
