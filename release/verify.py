"""Offline package checks and online SQLite snapshot. Never start a conversation."""
import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parent


def verify():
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
    host = subprocess.run([shell.build_shell(), "--runtime-check"], timeout=20,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if host.returncode:
        raise RuntimeError("无法加载 Microsoft Edge WebView2 Runtime，请修复后重试。")


def snapshot(home):
    db_file = home / "projects.sqlite3"
    if not db_file.is_file():
        return
    folder = home / "backups"
    folder.mkdir(exist_ok=True)
    if folder.is_junction() or folder.is_symlink():
        raise RuntimeError("用户备份目录不能是链接。")
    suffix = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
    pending = folder / (".pending-" + suffix)
    pending.mkdir()
    try:
        with contextlib.closing(sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True)) as source, \
                contextlib.closing(sqlite3.connect(pending / db_file.name)) as target:
            deadline = time.monotonic() + 60

            def guard(status, remaining, total):
                if time.monotonic() > deadline:
                    raise TimeoutError("数据库正在使用，请稍后重试。")

            source.backup(target, pages=256, progress=guard)
            if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("历史数据库备份校验失败。")
        if (home / "recent.txt").is_file():
            shutil.copyfile(home / "recent.txt", pending / "recent.txt")
        drafts = home / "drafts"
        if drafts.is_dir() and not drafts.is_junction() and not drafts.is_symlink():
            (pending / "drafts").mkdir()
            for item in drafts.iterdir():
                if item.is_file() and not item.is_symlink():
                    shutil.copyfile(item, pending / "drafts" / item.name)
        pending.rename(folder / suffix)
    except Exception:
        shutil.rmtree(pending, ignore_errors=True)
        raise
    print("backup=" + suffix)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", action="store_true")
    args = parser.parse_args()
    verify()
    if args.backup:
        from gcx.adapters import DATA
        snapshot(DATA.resolve())
    print("OK")
