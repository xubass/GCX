"""Per-user setup. All sources, destinations and arguments are fixed here."""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

from .adapters import CX, DELEGATE, NO_WINDOW, ROOT
from .usage import CODEX_TOOLS, codex_executable


GEMINI = Path(os.environ.get("LOCALAPPDATA", Path.home()/"AppData/Local"))/"Google/Gemini/Gemini.exe"
WINGET = Path(os.environ.get("LOCALAPPDATA", Path.home()/"AppData/Local"))/"Microsoft/WindowsApps/winget.exe"
COMPONENTS = ("gemini", "codex", "bridge")
DOWNLOADS = {
    "gemini": ("https://gemini.google/download/windows/", "dl.google.com", "Google LLC", "GeminiSetup.exe"),
    "webview": ("https://go.microsoft.com/fwlink/p/?LinkId=2124703", "microsoft.com",
                "Microsoft Corporation", "MicrosoftEdgeWebview2Setup.exe"),
}


class SetupError(RuntimeError):
    """Only these short reason codes cross the WebView boundary."""


def verify_publisher(path, publisher):
    # Keep paths out of PowerShell source, including paths with apostrophes.
    ps = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0"
    command = ('$ErrorActionPreference="Stop"; '
               '$sig=Get-AuthenticodeSignature -LiteralPath $env:GCX_INSTALLER; '
               'if ($sig.Status -ne "Valid" -or '
               '$sig.SignerCertificate.GetNameInfo("SimpleName",$false) -ne $env:GCX_PUBLISHER) {exit 1}')
    env = dict(os.environ, PSModulePath=str(ps/"Modules"), GCX_INSTALLER=str(path), GCX_PUBLISHER=publisher)
    check = subprocess.run([ps/"powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                           cwd=ps, env=env, capture_output=True, timeout=60, creationflags=NO_WINDOW)
    if check.returncode:
        raise SetupError("signature")


def install_signed(component):
    url, domain, publisher, name = DOWNLOADS[component]
    with tempfile.TemporaryDirectory(prefix="gcx-setup-", ignore_cleanup_errors=True) as tmp:
        path = Path(tmp)/name
        try:
            with urlopen(url, timeout=30) as response, path.open("xb") as dest:
                source = urlsplit(response.url)
                host = source.hostname or ""
                if (source.scheme != "https" or not (host == domain or host.endswith("."+domain))
                        or Path(source.path).name.lower() != name.lower()):
                    raise SetupError("source")
                deadline = time.monotonic()+120
                while block := response.read(256*1024):
                    if dest.tell()+len(block) > 64*1024*1024 or time.monotonic() > deadline:
                        raise SetupError("download")
                    dest.write(block)
        except OSError as exc:
            raise SetupError("download") from exc
        verify_publisher(path, publisher)
        flags = ["/silent", "/install"] if component == "webview" else []
        result = subprocess.run([path, *flags], cwd=tmp, timeout=600, creationflags=NO_WINDOW)
        if result.returncode:
            raise SetupError("install")


def ensure_webview(host, interactive):
    def available():
        return subprocess.run([host, "--runtime-check"], timeout=20, creationflags=NO_WINDOW).returncode == 0

    if available():
        return
    if interactive and ctypes.windll.user32.MessageBoxW(
            None, "GCX 需要 Microsoft Edge WebView2 才能显示界面。\n\n是否从 Microsoft 下载并安装运行时？",
            "GCX · 安装运行组件", 0x24) == 6:
        try:
            install_signed("webview")
        except (OSError, SetupError, subprocess.SubprocessError) as exc:
            raise RuntimeError("WebView2 安装失败。请检查网络或从 Microsoft 官网安装后重试。") from exc
        if available():
            return
    raise RuntimeError("无法加载 Microsoft Edge WebView2 Runtime，请安装或修复后重试。")


def install_bridge():
    # Install only executable adapters. Never replace an existing skill,
    # copy a profile, run onboarding commands, or modify runner permissions.
    for name, target in (("oil-delegate.LICENSE", DELEGATE.parent.parent/"oil-delegate.LICENSE"),
                         ("delegate.py", DELEGATE), ("bridge.py", CX)):
        if target.is_file():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, path = tempfile.mkstemp(dir=target.parent)
        staging = Path(path)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write((ROOT/"components"/name).read_bytes())
            # An exclusive link publishes only a complete file. A second
            # instance (or the user) may have installed it in the meantime.
            os.link(staging, target)
        except FileExistsError:
            if not target.is_file():
                raise
        finally:
            staging.unlink(missing_ok=True)


def unpack_codex(archive, folder):
    # Copy regular files from the single native vendor tree, never links,
    # archive-defined permissions, npm lifecycle scripts or Node wrappers.
    prefix = "package/vendor/x86_64-pc-windows-msvc/"
    remaining = 1024**3
    with tarfile.open(archive, "r|gz") as package:
        for file in package:
            if not file.name.startswith(prefix) or file.isdir():
                continue
            parts = file.name[len(prefix):].split("/")
            if (not file.isreg() or file.size < 0 or file.size > remaining or
                    any(not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.+-]*", part)
                        or part.endswith(".") or Path(part).is_reserved() for part in parts)):
                raise SetupError("source")
            remaining -= file.size
            target = folder.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with package.extractfile(file) as src, target.open("xb") as dest:
                shutil.copyfileobj(src, dest)
    if not all((folder/key).is_file() for key in ("bin/codex.exe", "codex-resources/codex-command-runner.exe",
                                                  "codex-resources/codex-windows-sandbox-setup.exe")):
        raise SetupError("incomplete")


def install_portable_codex():
    """Use the official npm distribution without requiring Node.js or WinGet."""
    def fetch(url):
        response = urlopen(url, timeout=45)
        if response.url != url:
            response.close()
            raise SetupError("source")
        return response

    def metadata(version):
        with fetch("https://registry.npmjs.org/@openai%2fcodex/"+version) as response:
            return json.loads(response.read(1024*1024))

    try:
        version = metadata("latest")["optionalDependencies"]["@openai/codex-win32-x64"]
        version = version.removeprefix("npm:@openai/codex@")
        if not re.fullmatch(r"\d+\.\d+\.\d+-win32-x64", version):
            raise SetupError("source")
        dist = metadata(version)["dist"]
        url = "https://registry.npmjs.org/@openai/codex/-/codex-"+version+".tgz"
        if dist["tarball"] != url:
            raise SetupError("source")
        CODEX_TOOLS.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=CODEX_TOOLS.parent) as tmp:
            archive = Path(tmp)/"codex.tgz"
            digest = hashlib.sha512()
            with fetch(url) as response, archive.open("xb") as out:
                deadline = time.monotonic()+600
                while block := response.read(512*1024):
                    if out.tell()+len(block)>512*1024*1024 or time.monotonic()>deadline:
                        raise SetupError("download")
                    digest.update(block)
                    out.write(block)
            if dist["integrity"] != "sha512-"+base64.b64encode(digest.digest()).decode("ascii"):
                raise SetupError("signature")
            folder = Path(tmp)/"native"
            unpack_codex(archive, folder)
            if not codex_executable():
                folder.rename(CODEX_TOOLS)
    except (OSError, ValueError, KeyError, tarfile.TarError) as exc:
        raise SetupError("download") from exc


def install_codex():
    if not WINGET.is_file():
        return install_portable_codex()
    command = [WINGET, "install", "--id", "OpenAI.Codex", "--exact", "--source", "winget",
               "--silent", "--disable-interactivity", "--accept-source-agreements", "--accept-package-agreements"]
    result = subprocess.run(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=600, creationflags=NO_WINDOW)
    if result.returncode and not codex_executable():
        raise SetupError("install")


def missing(component):
    if component == "gemini":
        return not GEMINI.is_file()
    if component == "codex":
        return codex_executable() is None
    if component == "bridge":
        return not (CX.is_file() and DELEGATE.is_file())
    raise ValueError("Unknown component.")


def install(component):
    if not missing(component):
        return
    if component == "bridge":
        install_bridge()
    elif component == "codex":
        install_codex()
    else:
        install_signed("gemini")
    if missing(component):
        raise SetupError("incomplete")
