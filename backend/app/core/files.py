"""写入完成后替换原文件，读者始终看到一个完整版本。"""
import shutil
import tempfile
from pathlib import Path


def atomic_write_text(path: Path, content: str, *, preserve_mode: bool = True) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent, prefix=".write-",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        if preserve_mode and path.exists():
            shutil.copymode(path, temporary)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
