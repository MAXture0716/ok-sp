"""网页版的文件。启动服务时一次读进内存，请求只能点名其中一个，碰不到别的文件。"""
import hashlib
import os
from pathlib import Path

FOLDER = Path(__file__).parent / 'web'
TYPES = {'.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
         '.svg': 'image/svg+xml'}
HEADERS = [
    # 不运行外来的内容，也不能被别的网页嵌进去骗人点。
    (b'content-security-policy', b"default-src 'self'; img-src 'self' data: blob:; frame-ancestors 'none'; "
                                 b"base-uri 'none'; form-action 'self'"),
    (b'x-frame-options', b'DENY'), (b'referrer-policy', b'no-referrer'), (b'cache-control', b'no-cache')]


def load(folder=None):
    """{网址里的路径: (类型, 内容, 标记)}。开发时用 OK_SP_PHONE_WEB 指向另一份网页。"""
    folder, files = Path(folder or os.environ.get('OK_SP_PHONE_WEB') or FOLDER), {}
    for path in folder.rglob('*') if folder.is_dir() else ():
        if path.is_file() and path.suffix in TYPES:
            content = path.read_bytes()
            files['/' + path.relative_to(folder).as_posix()] = (
                TYPES[path.suffix], content, f'"{hashlib.sha256(content).hexdigest()[:20]}"')
    if '/index.html' in files:
        files['/'] = files['/index.html']
    return files
