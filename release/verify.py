"""Offline package checks and online SQLite snapshot. Never start a conversation."""
import argparse
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parent


def verify(interactive=False):
    if not sys.flags.isolated or not Path(sys.executable).is_relative_to(ROOT / "runtime"):
        raise RuntimeError("请使用安装包内的独立 Python 环境。")
    for name, expected in json.loads((ROOT / "files.json").read_text("utf-8")).items():
        file = ROOT / name
        if not file.resolve().is_relative_to(ROOT) or hashlib.sha256(file.read_bytes()).hexdigest() != expected:
            raise RuntimeError("安装文件校验失败 " + name)

    import gcx_dispatch
    import gcxctl
    from gcx import gui, shell, adapters
    from PIL import Image
    from PIL import _webp
    if not all(path.is_file() for path in (adapters.build(), shell.build_shell(), ROOT/"ui/index.html",
                                            ROOT/"runtime/pythonw.exe", ROOT/"console.pyw")):
        raise RuntimeError("缺少 GCX 运行组件。")
    for fmt in ("PNG", "JPEG", "WEBP"):
        packet = io.BytesIO()
        Image.new("RGB", (2, 2)).save(packet, format=fmt)
        packet.seek(0)
        with Image.open(packet) as image:
            image.load()
    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        db.execute("SELECT json_valid('{}')").fetchone()
    from gcx.setup_install import ensure_webview
    ensure_webview(shell.build_shell(), interactive)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", action="store_true")
    parser.add_argument("--interactive", action="store_true")
    args = parser.parse_args()
    verify(args.interactive)
    if args.backup:
        from gcx import storage
        from gcx.adapters import DATA
        with storage.access(DATA):
            backup = storage.snapshot(DATA)
            if backup:
                print("backup=" + backup.name)
    print("OK")
