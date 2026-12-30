import sys

if __name__ == "__main__":
    try:
        from gcx.gui import run
        code = sys.argv[3] if len(sys.argv)==4 and sys.argv[2]=="--verify-test" else None
        task = sys.argv[3] if len(sys.argv)==4 and sys.argv[2]=="--show-task" else None
        run(sys.argv[1] if len(sys.argv) > 1 else None, verify_test=code,
            resume_chat=sys.argv[2:] == ["--resume-chat"], show_task=task)
    except Exception as exc:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(exc), "GCX · Could not open window", 16)
