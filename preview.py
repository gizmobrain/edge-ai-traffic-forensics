"""Run an unauthenticated dashboard preview on a trusted LAN with disposable NOC records."""
import asyncio
import errno
import os
import re
import socket
import sys
import tempfile
from pathlib import Path

from preview_runtime import PORT, ROOT, prepare_runtime

if __name__ == "__main__":
    prepare_runtime()
sys.path.insert(0, str(ROOT / "ai-detector"))

import imageio_ffmpeg
import uvicorn
from fastapi import BackgroundTasks, FastAPI
from fastapi.responses import HTMLResponse


def start(directory):
    os.chdir(ROOT)
    os.environ.update(
        EVIDENCE_DIR=directory, ENABLE_EXTERNAL_ALERTS="0",
        EDGE_KEY="", OPERATOR_KEY="", NOC_PUBLIC_HOST="127.0.0.1",
        U3C_PREVIEW="1", NOC_STREAM_URL="", NOC_WEBHOOK="", SITE_ID="CTC_OFFICE_01",
        FFMPEG=imageio_ffmpeg.get_ffmpeg_exe(), YOLO_CONFIG_DIR=str(ROOT / ".preview"),
        YOLO_AUTOINSTALL="false", INFER_DEVICE="cpu",
        CAMERA_LOCATIONS='{"CTC_OFFICE_01/cam_64":{"latitude":20.4625,"longitude":85.883}}',
    )
    from noc import main
    import detector

    app = FastAPI(docs_url=None, redoc_url=None, lifespan=detector.lifespan)
    app.mount("/noc-api", main.app)
    app.mount("/control", detector.app)
    sample = main.drill(BackgroundTasks())["incident"]
    main.update_incident_triage(sample["id"], main.TriageUpdate(
        action="acknowledge", operator="Preview operator", notes="Local review only"
    ))

    def page(file, message, link, caption):
        html = (ROOT / file).read_text(encoding="utf8")
        banner = f"""<div style="background:#352749;color:#f4eaff;padding:8px 16px;
            font:13px system-ui"><b>LOCAL PREVIEW</b> &nbsp; {message}
            &nbsp; <a style="color:#93e5ff" href="{link}">{caption}</a></div>"""
        html = html.replace("<body>", '<body data-preview="true">' + banner)
        html = re.sub(r'<div class="suite-links">.*?</div>', "", html, flags=re.S)
        html = html.replace('src="${c.url}"', 'src="/offline"')
        html = html.replace("feed.src=inc.live_url;", "feed.src='/offline';")
        html = html.replace("http://${HOST}:8889/${streamPath}/", "/offline")
        html = html.replace("ctc-srv10", "local preview").replace(" (192.168.3.203)", "")
        return HTMLResponse(html, headers={
            "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-src 'self'; connect-src 'self'",
            "Cache-Control": "no-store",
        })

    @app.get("/")
    def dashboard():
        return page("noc/index.html", "Temporary drills only. Cameras disconnected. Map coordinates are illustrative.",
                    "/edge", "View Edge wall")

    @app.get("/edge")
    def wall():
        return page("demo-wall.html", "Local YOLOv8n video analysis · CCTV disconnected · Demo alerts only",
                    "/", "View NOC")

    @app.get("/offline", response_class=HTMLResponse)
    def offline():
        return """<body style="margin:0;display:grid;place-items:center;height:100vh;
        background:radial-gradient(#14263c,#0a1220);color:#9aacbf;font:13px system-ui">
        <div style="text-align:center"><svg width="42" height="36" viewBox="0 0 42 36"
        fill="none" stroke="#6086aa" stroke-width="2"><rect x="3" y="8" width="24"
        height="19" rx="4"/><path d="M27 14L39 8V27L27 21M5 2L37 34"/></svg>
        <p>Camera offline in local preview</p></div></body>"""

    @app.get("/api/v3/paths/list")
    def paths():
        return {"items": []}

    # Use one predictable address for the dashboards and the Edge heartbeat.
    host = "0.0.0.0"
    port = PORT
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if sys.platform == "win32":
            # A loopback-only listener can otherwise shadow this wildcard bind.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((host, port))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE and getattr(exc, "winerror", None) not in (10048, 10013):
                raise
            raise SystemExit(
                f"Port {port} is busy or unavailable. If the preview is already "
                f"running, open http://localhost:{port}/ or http://localhost:{port}/edge."
            ) from None
        detector.NOC_WEBHOOK = f"http://127.0.0.1:{port}/noc-api"
        print(f"Listening on {host}:{port} (unauthenticated preview, trusted LAN only)", flush=True)
        print(f"NOC dashboard  http://localhost:{port}/", flush=True)
        print(f"Edge wall      http://localhost:{port}/edge", flush=True)
        try:
            addresses = sorted({addr for addr in socket.gethostbyname_ex(socket.gethostname())[2]
                                if not addr.startswith(("127.", "169.254."))})
        except OSError:
            addresses = []
        for addr in addresses:
            print(f"LAN dashboard  http://{addr}:{port}/   Edge wall  http://{addr}:{port}/edge", flush=True)
        config = uvicorn.Config(app, host=host, port=port, access_log=False)
        server = uvicorn.Server(config)
        if sys.platform == "win32":
            # Avoid the Proactor socket shutdown race on cancelled video requests.
            # This preview uses synchronous FFmpeg workers, not asyncio subprocesses.
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                runner.run(server.serve(sockets=[listener]))
        else:
            server.run(sockets=[listener])


def main():
    with tempfile.TemporaryDirectory(prefix="u3c-preview-") as directory:
        start(directory)


if __name__ == "__main__":
    main()
