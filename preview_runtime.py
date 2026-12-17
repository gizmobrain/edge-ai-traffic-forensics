"""Select the Python environment for the local preview and its checks."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
PORT = 5005
DEPS = ROOT / ".testdeps"


def prepare_runtime():
    # A virtual environment owns its packages. Never shadow them with wheels
    # copied from the workstation's embedded interpreter.
    if sys.prefix != sys.base_prefix or not DEPS.is_dir():
        return
    core = DEPS / "pydantic_core"
    if os.name == "nt" and (core / "_pydantic_core.cp313-win_amd64.pyd").is_file():
        if sys.version_info[:2] != (3, 13) or sys.maxsize <= 2**32:
            python = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "LibreOffice/program/python.exe"
            if not python.is_file() or os.environ.get("U3C_RELAUNCHED"):
                raise SystemExit("This workspace needs 64-bit Python 3.13 or a clean virtual environment. See README.md.")
            print("Using Python 3.13 for the installed U3C libraries.", flush=True)
            try:
                result = subprocess.run(
                    [str(python), "-B", *sys.argv],
                    env={**os.environ, "U3C_RELAUNCHED": "1"},
                )
            except KeyboardInterrupt:
                raise SystemExit(130) from None
            raise SystemExit(result.returncode)
    sys.path.insert(0, str(DEPS))
