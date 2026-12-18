"""Maintainer utility. Bake all three authentic scenes;
no UI, users, network assets or camera controls.
"""

import io
import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

front = Path(__file__).resolve().parents[1] / "frontend"
port = 4633
with tempfile.TemporaryDirectory() as td:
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
                time.sleep(0.2)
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
            for name in ["harbor", "garden", "observatory"]:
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
