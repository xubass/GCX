"""Build the local GCX installer from an explicit file list, without network access."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from gcx import adapters, shell

BUILD = ROOT / ".build"
DIST = ROOT / "dist"
VERSION = re.compile(r"(?:0|[1-9]\d{0,3})\.(?:0|[1-9]\d{0,3})\.(?:0|[1-9]\d{0,3})")
CSC = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def progress(stage, version):
    if os.environ.get("GCX_LOCAL_CURRENT"):
        print("GCX_STAGE", stage, version, flush=True)


def inputs():
    yield from (ROOT / name for name in ("console.pyw", "gcxctl.py", "gcx_dispatch.py"))
    # Only the reviewed runtime files, never a developer's skill or account directory.
    yield from (ROOT / "components" / name for name in ("bridge.py", "delegate.py", "oil-delegate.LICENSE"))
    for folder, suffixes in (("gcx", {".py", ".cjs"}), ("ui", {".js", ".html", ".css", ".svg", ".ico", ".txt"}),
                             ("skills/gcx", {".md", ".yaml"})):
        for item in (ROOT / folder).rglob("*"):
            if item.is_file() and item.suffix in suffixes and not item.name.startswith("."):
                yield item


def fingerprint():
    import PIL
    result = hashlib.sha256((sys.version + " PIL " + PIL.__version__).encode())
    files = [*inputs(), *HERE.glob("*.cs"), *HERE.glob("*.py"), *(ROOT / "desktop").glob("*.cs"),
             *(ROOT / "desktop/webview2").glob("*")]
    for file in sorted(files):
        if file.is_file():
            result.update(file.relative_to(ROOT).as_posix().encode() + b"\0")
            result.update(digest(file).encode())
    return result.hexdigest()


def numbers(version):
    if not VERSION.fullmatch(version):
        raise ValueError("版本号须为 1.0.0 格式。")
    return tuple(map(int, version.split(".")))


def select_version(base, source_hash, requested):
    if requested:
        numbers(requested)
        return requested
    floor = numbers((HERE / "VERSION").read_text("utf-8-sig").strip())
    latest = None
    for file in (base / "versions").glob("*/release.json"):
        info = json.loads(file.read_text("utf-8"))
        number = numbers(info["version"])
        if latest is None or number > latest[0]:
            latest = number, info["sourceHash"]
    if latest and latest[0] >= floor:
        (major, minor, patch), prior = latest
        floor = (major, minor, patch + int(prior != source_hash))
    version = ".".join(map(str, floor))
    numbers(version)
    return version


def runtime(dest):
    import PIL
    if sys.version_info[:2] != (3, 12) or sys.maxsize < 2**32:
        raise RuntimeError("本机发布需要 Python 3.12 x64。")
    prefix = Path(sys.base_prefix)
    dest.mkdir()
    for name in ("python.exe", "pythonw.exe", "python3.dll", "python312.dll", "vcruntime140.dll",
                 "vcruntime140_1.dll", "LICENSE.txt"):
        shutil.copyfile(prefix / name, dest / name)
    # The ._pth file isolates all GCX children from global packages and PYTHONPATH.
    (dest / "python312._pth").write_text("python312.zip\n.\nDLLs\nLib/site-packages\n..\n", "ascii")
    excluded = {"__pycache__", "site-packages", "ensurepip", "test", "tests", "idlelib", "tkinter",
                "turtledemo", "venv", "lib2to3", "__phello__"}
    with zipfile.ZipFile(dest / "python312.zip", "w", zipfile.ZIP_DEFLATED) as library:
        for directory, dirs, files in os.walk(prefix / "Lib"):
            dirs[:] = sorted(d for d in dirs if d not in excluded)
            for name in sorted(files):
                if name.endswith(".py") and name not in ("sitecustomize.py", "usercustomize.py"):
                    file = Path(directory) / name
                    library.write(file, file.relative_to(prefix / "Lib").as_posix())
    (dest / "DLLs").mkdir()
    for file in (prefix / "DLLs").iterdir():
        if file.suffix.lower() in (".dll", ".pyd") and not file.name.startswith(("_test", "_ctypes_test", "_tkinter", "tcl", "tk8")):
            shutil.copyfile(file, dest / "DLLs" / file.name)
    pillow = Path(PIL.__file__).resolve().parent
    output = dest / "Lib/site-packages/PIL"
    output.mkdir(parents=True)
    for file in pillow.iterdir():
        if file.suffix in (".py", ".pyd", ".dll"):
            shutil.copyfile(file, output / file.name)
    license_file = pillow.parent / f"pillow-{PIL.__version__}.dist-info/licenses/LICENSE"
    shutil.copyfile(license_file, dest / "Pillow-LICENSE.txt")


def compile_exe(path, version, identity, trial, archive=None):
    config = path.parent / "BuildInfo.cs"
    config.write_text(
        'using System.Reflection;\n[assembly:AssemblyProduct("GCX")]\n'
        f'[assembly:AssemblyTitle("GCX")]\n[assembly:AssemblyFileVersion("{version}.0")]\n'
        f'[assembly:AssemblyInformationalVersion("{version}")]\n'
        'static class Package {\n'
        f' public const string Version = "{version}";\n'
        f' public const string Id = "{identity}";\n'
        f' public const string Hash = "{digest(archive) if archive else ""}";\n'
        '}\n', "utf-8")
    options = [CSC, "/nologo", "/target:winexe", "/optimize+", "/platform:x64", "/codepage:65001",
               "/r:System.Web.Extensions.dll", "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
               "/r:System.IO.Compression.dll", "/r:System.IO.Compression.FileSystem.dll",
               f"/win32icon:{ROOT / 'ui/gcx.ico'}", f"/out:{path}", HERE / "Windows.cs", HERE / "Links.cs", config]
    if trial:
        options.append("/define:TRIAL")
    if archive:
        options.extend(["/define:SETUP", f"/resource:{archive},gcx.zip"])
    subprocess.run(options, check=True, cwd=path.parent)
    config.unlink()


def build_app(directory, version, source_hash, trial):
    bundle = directory / "app"
    bundle.mkdir()
    identity = version + "-" + source_hash[:16]
    node = shutil.which("node.exe")
    for file in inputs():
        if file.suffix in (".py", ".pyw"):
            compile(file.read_bytes(), file.name, "exec")
        if node and file.suffix in (".js", ".cjs"):
            subprocess.run([node, "--check", file], check=True)
        dest = bundle / file.relative_to(ROOT)
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(file, dest)
    shutil.copyfile(HERE / "verify.py", bundle / "verify.py")
    meta = dict(version=version, sourceHash=source_hash, schema=1)
    if trial:
        meta["trial"] = True
    (bundle / "release.json").write_text(json.dumps(meta), "utf-8")
    runtime(bundle / "runtime")
    native = bundle / "native"
    native.mkdir()
    shutil.copyfile(adapters.build(directory=directory), native / "GeminiWindow.exe")
    host = shell.build_shell(directory=directory, trial=trial)
    # Gemini's foreground detector expects a sibling directory beginning with gcx-.
    shutil.copytree(host.parent, native / "gcx-host")
    for file in ("LICENSE.txt", "NOTICE.txt"):
        shutil.copyfile(ROOT / "desktop/webview2" / file, native / "gcx-host" / file)
    compile_exe(bundle / "GCX.exe", version, identity, trial)
    manifest = {f.relative_to(bundle).as_posix(): digest(f) for f in sorted(bundle.rglob("*")) if f.is_file()}
    (bundle / "files.json").write_text(json.dumps(manifest, sort_keys=True), "utf-8")
    progress("verify", version)
    subprocess.run([bundle / "runtime/python.exe", "-B", "-X", "utf8", bundle / "verify.py"], cwd=bundle, check=True)
    archive = directory / "gcx.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
        for name in [*manifest, "files.json"]:
            package.write(bundle / name, name)
    setup = directory / f"GCX-Setup-{version}.exe"
    compile_exe(setup, version, identity, trial, archive)
    return setup


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--install", action="store_true", help="Install for the current Windows account")
    parser.add_argument("--quiet", action="store_true", help="Print results without showing an installation dialog")
    parser.add_argument("--version", help="Set an explicit new version, e.g. 1.1.0")
    parser.add_argument("--trial", action="store_true", help="Build for an isolated test directory, without OS registration")
    args = parser.parse_args()
    BUILD.mkdir(exist_ok=True)
    if args.trial:
        base = Path(os.environ["GCX_TRIAL"]).resolve()
        if not base.is_relative_to(BUILD.resolve()) or base == BUILD.resolve():
            raise RuntimeError("Invalid trial directory.")
        out = base / "artifacts"
        base = base / "Programs/GCX"
    else:
        base = Path(os.environ["LOCALAPPDATA"]) / "Programs/GCX"
        out = DIST
    out.mkdir(exist_ok=True, parents=True)
    source_hash = fingerprint()
    version = select_version(base, source_hash, args.version)
    progress("pack", version)
    print(f"正在打包 GCX {version} …", flush=True)
    with tempfile.TemporaryDirectory(prefix="publish-", dir=BUILD) as directory:
        exe = build_app(Path(directory), version, source_hash, args.trial)
        if fingerprint() != source_hash:
            raise RuntimeError("打包期间源码发生变化，请保存后重新发布。")
        setup = out / exe.name
        # A private Windows build directory can belong to a different identity.
        # Create a fresh file inheriting the publication directory's ACLs.
        pending = out / (".setup-" + uuid.uuid4().hex + ".tmp")
        with pending.open("xb") as target, exe.open("rb") as source:
            shutil.copyfileobj(source, target)
        try:
            if digest(pending) != digest(exe):
                raise RuntimeError("安装包写入失败，未替换原安装包。")
            pending.replace(setup)
        finally:
            pending.unlink(missing_ok=True)
    print(setup, flush=True)
    if args.install:
        progress("install", version)
        command = [setup, "--local", ROOT, Path(sys.executable).resolve()]
        if args.quiet:
            command.append("--quiet")
        result = subprocess.run(command, cwd=out, capture_output=True, encoding="utf-8", errors="replace")
        if result.returncode:
            raise SystemExit(result.stderr.strip() or "安装中止，原有版本和数据已保留。")
        print("GCX " + version + " 已就绪。请在“设置 → 版本与更新”中重启 GCX。旧版请从托盘退出后重新打开。")


if __name__ == "__main__":
    main()
