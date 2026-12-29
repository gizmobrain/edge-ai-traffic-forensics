"""Launch the Addsoft U3C local video demo or check the running server."""
import argparse
import json
import sys
from http.client import HTTPConnection, HTTPException
from preview_runtime import PORT, ROOT, prepare_runtime


def running(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/control/state")
        response = connection.getresponse()
        if response.status != 200:
            return False
        state = json.load(response)
        if not isinstance(state, dict) or not all(k in state for k in ("device", "modes", "clips")):
            return False
        started = state.get("detector_started", 0)
        if any((ROOT / "ai-detector" / name).stat().st_mtime > started
               for name in ("rules.py", "detector.py")):
            print("Detector update pending. Save temporary NOC evidence, press Ctrl+C in the "
                  "original server terminal, then run python run.py again.")
        return True
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true", help="Check the preview without starting it")
    args = parser.parse_args()
    if running(PORT):
        print(f"U3C is already running.\nNOC:  http://localhost:{PORT}/\nEdge: http://localhost:{PORT}/edge")
        return 0
    if args.status:
        print(f"No U3C preview responded on port {PORT}.")
        return 1
    prepare_runtime()
    if sys.version_info < (3, 11):
        parser.error("Use Python 3.11 or newer. See README.md.")

    try:
        import preview

        preview.main()
    except ImportError as exc:
        parser.error(f"Could not load the preview dependencies: {exc}. See README.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
