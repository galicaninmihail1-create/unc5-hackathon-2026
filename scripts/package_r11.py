"""Reproducible release, from the allowlisted product files; exclude databases, credentials and environments."""

import hashlib
import sys
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
out = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else root.parent / "HAKAI_R11_Atlas.zip"
allowed = {
    "frontend/sandbox": {".mjs", ".js", ".html"},
    "frontend/src": {".js", ".jsx", ".json", ".css"},
    "frontend/dist": {".js", ".css", ".html", ".svg", ".webp", ".png", ".woff2"},
    "frontend/public/atlas": {".webp"},
    "backend": {".py", ".txt", ".js", ".css"},
    "docs": {".md", ".json", ".txt", ".svg", ".png"},
    "design": {".svg", ".png"},
    "qa/harness": {".py"},
    "verification": {".md", ".json"},
}
files = set()
for k, ext in allowed.items():
    d = root / k
    if d.exists():
        for p in d.rglob("*"):
            if (
                p.is_file()
                and (p.suffix in ext or p.name in {"LICENSE", ".gitkeep"})
                and not p.is_symlink()
                and "__pycache__" not in p.parts
            ):
                files.add(p)
for n in [
    "README_R11.md",
    "HAKAI_R11_Routes.html",
    "scripts/serve_r11.py",
    "scripts/package_r11.py",
    "README_R10.md",
    "scripts/serve_r10.py",
    "scripts/live_hako_worker.py",
    "README_R09.md",
    "scripts/serve_r09_app.py",
    "scripts/serve_r09.py",
    "scripts/package_r09.py",
    "AGENTS.md",
    "pyproject.toml",
    "README_R06.md",
    "README_R07.md",
    "README_R08.md",
    "scripts/serve_r08.py",
    "scripts/package_r08.py",
    "START_WINDOWS.cmd",
    "START_POSIX.sh",
    "frontend/index.html",
    "frontend/vite.config.js",
    "frontend/atlas-capture.html",
    "frontend/floor-bake.mjs",
    "frontend/package.json",
    "frontend/package-lock.json",
    "scripts/atlas_icons_r07.py",
    "scripts/render_atlas_r07.py",
    "scripts/package_r07.py",
    "scripts/serve_r06.py",
    "scripts/seed_r06.py",
    "scripts/browser_r06.py",
    "scripts/build_catalog.py",
]:
    files.add(root / n)
with zipfile.ZipFile(out, "w") as z:
    for p in sorted(files):
        f = p.relative_to(root).as_posix()
        assert not any(x in f for x in ("__pycache__", "node_modules", ".venv", ".env", ".sqlite"))
        data = p.read_bytes()
        if f.endswith(".cmd"):
            data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        i = zipfile.ZipInfo("HAKAI_R11/" + f)
        i.external_attr = (0o755 if f.endswith(".sh") else 0o644) << 16
        z.writestr(i, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
with zipfile.ZipFile(out) as z:
    assert z.testzip() is None
    assert len(set(n.lower() for n in z.namelist())) == len(z.namelist())
    print(
        len(z.namelist()), "files", out.stat().st_size, hashlib.sha256(out.read_bytes()).hexdigest()
    )
