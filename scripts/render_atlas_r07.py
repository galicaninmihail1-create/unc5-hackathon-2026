"""Render login-slide stills directly from the production worlds; no user or network assets."""

import argparse
import io
import os
import subprocess
import time
import urllib.request
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

front = Path(__file__).resolve().parents[1] / "frontend"
worlds = ["harbor", "garden", "observatory"]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "scenes", nargs="*", metavar="WORLD", help="harbor, garden, or observatory; default: all"
)
parser.add_argument("--port", type=int, default=4633)
options = parser.parse_args()
unknown = set(options.scenes) - set(worlds)
if unknown:
    parser.error("unknown world: " + ", ".join(sorted(unknown)))
port = options.port


def render():
    server = subprocess.Popen(
        [
            str(front / "node_modules/.bin/vite"),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--strictPort",
        ],
        cwd=front,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(45):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/atlas-capture.html", timeout=1)
                break
            except OSError:
                if server.poll() is not None:
                    raise RuntimeError(f"Cannot start atlas preview on port {port}")
                time.sleep(0.2)
        else:
            raise RuntimeError(f"Atlas preview on port {port} did not respond")
        with sync_playwright() as pw:
            br = pw.chromium.launch(
                executable_path=os.environ.get("HAKAI_CHROMIUM"),
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--enable-unsafe-swiftshader",
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                ],
            )
            for name in options.scenes or worlds:
                pg = br.new_page(viewport={"width": 960, "height": 920}, reduced_motion="reduce")
                pg.on("pageerror", lambda e: print(e, flush=True))
                pg.on(
                    "response",
                    lambda r: (
                        print("HTTP", r.status, r.url, flush=True) if r.status >= 400 else None
                    ),
                )
                pg.goto(f"http://127.0.0.1:{port}/atlas-capture.html#{name}")
                pg.locator("[data-webgl=ready]").wait_for(timeout=40000)
                pg.wait_for_timeout(300)
                img = Image.open(io.BytesIO(pg.screenshot()))
                img.save(front / "public/atlas" / f"{name}.webp", quality=89, method=4)
                print(name, img.size, flush=True)
                pg.close()
            br.close()
    finally:
        server.terminate()
        server.wait()


if __name__ == "__main__":
    render()
