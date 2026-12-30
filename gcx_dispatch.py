"""GCX-only entry points for the installed cx bridge and oil-delegate runner.

Both skills run in their usual separate processes. Scope optional CLI arguments
to this dispatch, including resume, without editing either shared installation.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys

if __name__=="__main__":
    # The embedded interpreter ignores PYTHONIOENCODING. Both cx and its
    # delegate child exchange UTF-8, including on a Windows GBK installation.
    sys.dont_write_bytecode = True
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(encoding="utf-8")

from gcx.adapters import CX, DELEGATE
from gcx.execution import options

KEY = "GCX_TASK_EXECUTION"


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem,path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def configure(delegate, model, effort):
    """Add only typed model flags. The runner retains its own sandbox and stdin."""
    options(dict(model=model or "auto",effort=effort or "auto"))
    original = delegate.build_invocation

    def build(runner,binary,workspace,prompt,session_id,mode,dsh_capabilities):
        if runner!="codex" or mode not in ("read","workspace-write"):
            raise ValueError("Unexpected GCX runner or access mode.")
        cmd,stdin,env = original(runner,binary,workspace,prompt,session_id,mode,dsh_capabilities)
        prefix = [binary,"exec"]+(["resume"] if session_id else [])
        if cmd[:len(prefix)]!=prefix or cmd[-1]!="-" or stdin!=prompt:
            raise ValueError("Unsupported oil-delegate command layout.")
        flags = ["--model",model] if model else []
        if effort:
            flags += ["-c",f'model_reasoning_effort="{effort}"']
        return prefix+flags+cmd[len(prefix):],stdin,env

    delegate.build_invocation = build


def main():
    if sys.argv[1]=="dispatch":
        # This is the isolated bridge child. Its runner inherits these values
        # and removes them before starting Codex.
        model,effort = sys.argv[2:4]
        del sys.argv[2:4]
        os.environ[KEY] = json.dumps([model,effort])
        bridge = load(CX)
        if Path(bridge.DELEGATE_SCRIPT)!=DELEGATE:
            raise ValueError("Unexpected cx runner location.")
        bridge.DELEGATE_SCRIPT = Path(__file__).resolve()
        return bridge.main()
    if sys.argv[1]=="run":
        model,effort = json.loads(os.environ.pop(KEY))
        delegate = load(DELEGATE)
        configure(delegate,model,effort)
        return delegate.main()
    raise ValueError("Unsupported GCX action.")


if __name__=="__main__":
    sys.exit(main())
