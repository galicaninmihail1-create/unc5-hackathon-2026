"""One loopback socket owns both the preflight and the server: never open an old UI."""

import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    try:
        port = int(os.getenv("HAKAI_PORT", "8000"))
        if not 1 <= port <= 65535:
            raise ValueError()
    except ValueError:
        raise SystemExit("HAKAI_PORT must be a number from 1 to 65535.") from None
    if (
        not (ROOT / "frontend/dist/index.html").is_file()
        or not (ROOT / "backend/requirements.txt").is_file()
    ):
        raise SystemExit("Incomplete R08 folder: extract the entire ZIP into a new folder.")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        if os.name == "nt":
            server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            server.bind(("127.0.0.1", port))
            server.listen(128)
        except OSError as exc:
            print(f"HAKAI R08 did NOT start on 127.0.0.1:{port}: {exc}", file=sys.stderr)
            print(
                "Close the old HAKAI server (Ctrl+C), or select a different HAKAI_PORT. "
                "See README_R08.md.",
                file=sys.stderr,
            )
            return 1
        os.environ["CORS_ORIGINS"] = ",".join(
            f"http://{h}:{p}" for p in (port, 5173) for h in ("localhost", "127.0.0.1")
        )
        import uvicorn
        from serve_r06 import app

        print(
            (
                f"HAKAI R08 Atlas | http://127.0.0.1:{port} | Ctrl+C to stop | "
                + (
                    "Live AI enabled"
                    if os.getenv("HAKAI_LIVE_AI", "").strip().lower() in {"1", "true", "yes"}
                    else "External AI disabled"
                )
            ),
            flush=True,
        )
        uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[server])
        return 0


if __name__ == "__main__":
    sys.exit(main())
