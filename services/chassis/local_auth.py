"""桌面与本机服务共享的安装凭证；永不回退到公开开发令牌。"""

import fcntl
import os
import secrets
import tempfile
from pathlib import Path


def installation_token(home: Path) -> str:
    home.mkdir(parents=True, exist_ok=True)
    path = home / "token"
    with (home / ".token.lock").open("a") as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if path.is_symlink():
            raise RuntimeError("MOSS token 不得为符号链接")
        existing = path.read_text(encoding="utf-8").strip() if path.exists() else ""
        if existing and existing != "moss-desktop-dev":
            os.chmod(path, 0o600)
            return existing
        token = secrets.token_hex(32)
        fd, temporary = tempfile.mkstemp(prefix=".token-", dir=home)
        try:
            with os.fdopen(fd, "w") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(token + "\n")
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return token
