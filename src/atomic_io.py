"""原子文件写入（纯标准库）：先在目标同目录写入临时文件，再通过 Path.replace 原子替换。"""
from collections.abc import Callable
from contextlib import suppress
import json
import os
from pathlib import Path
import tempfile


def atomic_write_bytes(path: Path | str, data: bytes | bytearray | memoryview, *,
                       prefix: str | None = None, suffix: str = '.tmp', fsync: bool = False,
                       before_replace: Callable[[], object] | None = None) -> Path:
    """将字节数据原子写入 path；失败时清理临时文件且不覆盖原文件。"""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError('data must be bytes-like')
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_prefix = f'.{target.name[:40]}.' if prefix is None else prefix
    fd, tmp_name = tempfile.mkstemp(prefix=tmp_prefix, suffix=suffix, dir=os.fspath(target.parent))
    tmp_path = Path(tmp_name)
    try:
        try:
            stream = os.fdopen(fd, 'wb')
        except BaseException:
            with suppress(OSError):
                os.close(fd)
            raise
        with stream:
            stream.write(data)
            if fsync:
                stream.flush()
                os.fsync(stream.fileno())
        if before_replace is not None:
            before_replace()
        tmp_path.replace(target)
    except BaseException:
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    return target


def atomic_write_text(path: Path | str, text: str, *,
                      prefix: str | None = None, suffix: str = '.tmp', fsync: bool = False,
                      before_replace: Callable[[], object] | None = None) -> Path:
    """将文本以 UTF-8 和 LF 换行原子写入 path；编码失败时不触碰磁盘。"""
    if not isinstance(text, str):
        raise TypeError('text must be str')
    return atomic_write_bytes(path, text.encode('utf-8'), prefix=prefix, suffix=suffix,
                              fsync=fsync, before_replace=before_replace)


def atomic_write_json(path: Path | str, data, *, ensure_ascii: bool = False,
                      indent: int | str | None = None, separators: tuple[str, str] | None = None,
                      allow_nan: bool = True, trailing_newline: bool = False,
                      prefix: str | None = None, suffix: str = '.tmp', fsync: bool = False,
                      before_replace: Callable[[], object] | None = None) -> Path:
    """先在内存中完整序列化 JSON，再原子写入 path；序列化失败时不触碰磁盘。"""
    text = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent,
                      separators=separators, allow_nan=allow_nan)
    if trailing_newline:
        text += '\n'
    return atomic_write_text(path, text, prefix=prefix, suffix=suffix,
                             fsync=fsync, before_replace=before_replace)
