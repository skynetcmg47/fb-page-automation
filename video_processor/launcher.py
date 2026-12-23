import argparse
import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Start MP4 Cleaner UI.")
    parser.add_argument("--check", action="store_true", help="Validate startup without opening a window.")
    options = parser.parse_args()
    try:
        if sys.version_info < (3, 11):
            raise RuntimeError("Python 3.11 or newer is required.")
        import tkinter
        from . import gui

        tkinter.Tcl().eval("info patchlevel")
        windowed = Path(sys.executable).with_name("pythonw.exe") if os.name == 'nt' else Path(sys.executable)
        if not windowed.is_file():
            raise RuntimeError(f"Matching Windows windowed interpreter not found: {windowed}")
        arguments = [str(windowed), "-m", gui.__name__]
        print(f"Python: {sys.executable}")
        if options.check:
            print(f"Startup check passed. GUI interpreter: {windowed}")
        else:
            subprocess.Popen(arguments, cwd=Path(__file__).resolve().parent.parent,
                             **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}))
        return 0
    except Exception as error:
        print(f"Cannot start MP4 Cleaner: {error}", file=sys.stderr)
        print("Install Python 3.11+ with Tcl/Tk support. From repo root, run:", file=sys.stderr)
        print('  python -m pip install -e ".[sei]"', file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
