"""Build the self-contained Windows installer for DocuSheet.

The result is a single ``DocuSheet-Setup-<version>.exe`` that contains:

* an embeddable Python runtime and every Python dependency,
* the Flask app and its templates/static assets,
* Tesseract OCR plus English language data,
* the OCRia-nano handwriting model (unless ``--without-ocr`` is used).

The build machine needs internet access once. The installed app never needs it.

Typical usage::

    python scripts/build_installer.py

Requirements on the build machine:
* Windows 10/11 x64
* Python 3.10 x64 with pip
* Inno Setup 6 (https://jrsoftware.org/isinfo.php)
* Tesseract installed (or pass ``--tesseract-dir``)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD_DIR = ROOT / "build" / "installer"
PAYLOAD_DIR = BUILD_DIR / "payload"
CACHE_DIR = BUILD_DIR / "cache"
DIST_DIR = ROOT / "dist"
INSTALLER_DIR = ROOT / "installer"

PYTHON_VERSION = "3.10.11"
PYTHON_EMBED_URL = (
    f"https://www.python.org/ftp/python/{PYTHON_VERSION}/"
    f"python-{PYTHON_VERSION}-embed-amd64.zip"
)

APP_ITEMS = [
    "app.py",
    "config.py",
    "db.py",
    "routes",
    "services",
    "adapters",
    "schemas",
    "ml",
    "labels",
    "templates",
    "static",
]

COPY_IGNORE = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".pytest_cache",
    ".ruff_cache",
)

TESSERACT_COMMON_DIRS = [
    Path(r"C:\Program Files\Tesseract-OCR"),
    Path(r"C:\Program Files (x86)\Tesseract-OCR"),
    Path.home() / "AppData" / "Local" / "Programs" / "Tesseract-OCR",
]


def app_version() -> str:
    """Read APP_VERSION from app.py, defaulting to 0.0.0 if not found."""
    match = re.search(
        r'^APP_VERSION\s*=\s*"([^"]+)"',
        (ROOT / "app.py").read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    return match.group(1) if match else "0.0.0"


def dotenv_value(key: str) -> str:
    """Look up a single stripped value by key from the project .env file."""
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return ""
    for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def run(command: list[str], *, env: dict[str, str] | None = None) -> None:
    """Print and run a subprocess command, raising if it exits non-zero."""
    print("  $", " ".join(str(part) for part in command))
    subprocess.run(command, check=True, env=env)


def download(url: str, destination: Path) -> Path:
    """Download a URL to destination unless a non-empty cached file already exists."""
    if destination.is_file() and destination.stat().st_size > 0:
        print(f"  using cached {destination.name}")
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    print(f"  downloading {url}")
    with urllib.request.urlopen(url, timeout=120) as response:
        with destination.open("wb") as output:
            shutil.copyfileobj(response, output)
    return destination


def prepare_runtime(python_embed: Path | None) -> Path:
    """Set up the embeddable Python runtime directory and its ._pth search paths."""
    runtime = PAYLOAD_DIR / "runtime"
    if runtime.exists():
        shutil.rmtree(runtime)
    runtime.mkdir(parents=True, exist_ok=True)

    if python_embed and python_embed.is_dir():
        print(f"  copying Python runtime from {python_embed}")
        shutil.copytree(python_embed, runtime, dirs_exist_ok=True)
    else:
        if python_embed and python_embed.is_file():
            archive = python_embed
        else:
            archive = download(
                PYTHON_EMBED_URL,
                CACHE_DIR / f"python-{PYTHON_VERSION}-embed-amd64.zip",
            )
        print(f"  extracting {archive.name}")
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(runtime)

    pth_files = list(runtime.glob("python*._pth"))
    if not pth_files:
        raise SystemExit(f"No python*._pth file found in {runtime}")
    stdlib_zip = next(
        (path.name for path in runtime.glob("python*.zip")),
        "python310.zip",
    )
    pth_files[0].write_text(
        f"{stdlib_zip}\n"
        ".\n"
        "Lib\\site-packages\n"
        "..\n"
        "import site\n",
        encoding="utf-8",
    )
    (runtime / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)
    return runtime


def install_dependencies(runtime: Path, with_ocr: bool) -> Path:
    """Install desktop Python dependencies into the embedded runtime's site-packages."""
    site_packages = runtime / "Lib" / "site-packages"
    requirements = ROOT / "requirements-desktop.txt"
    if not requirements.is_file():
        raise SystemExit(f"Missing {requirements}")

    if with_ocr:
        requirement_file = requirements
    else:
        filtered = BUILD_DIR / "requirements-desktop-no-ocr.txt"
        lines = [
            line
            for line in requirements.read_text(encoding="utf-8").splitlines()
            if not line.strip().lower().startswith("liteparse")
        ]
        filtered.write_text("\n".join(lines) + "\n", encoding="utf-8")
        requirement_file = filtered

    print("  installing Python dependencies (this can take several minutes)")
    run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--upgrade",
            "--no-compile",
            "--no-warn-script-location",
            "--disable-pip-version-check",
            "--target",
            str(site_packages),
            "-r",
            str(requirement_file),
        ]
    )
    return site_packages


def prune_runtime(site_packages: Path) -> None:
    """Drop test suites and caches that are never needed at runtime."""
    print("  pruning tests and caches from site-packages")
    for cache in list(site_packages.rglob("__pycache__")):
        shutil.rmtree(cache, ignore_errors=True)
    for test_dir in list(site_packages.rglob("tests")):
        if test_dir.is_dir():
            shutil.rmtree(test_dir, ignore_errors=True)
    for compiled in site_packages.rglob("*.pyc"):
        try:
            compiled.unlink()
        except OSError:
            pass
    for leftover in site_packages.rglob("*.whl"):
        try:
            leftover.unlink()
        except OSError:
            pass


def copy_application() -> None:
    """Copy application source files, templates, assets, and installer helpers into payload."""
    print("  copying application files")
    for name in APP_ITEMS:
        source = ROOT / name
        destination = PAYLOAD_DIR / name
        if source.is_dir():
            shutil.copytree(
                source,
                destination,
                ignore=COPY_IGNORE,
                dirs_exist_ok=True,
            )
        elif source.is_file():
            shutil.copy2(source, destination)
        else:
            raise SystemExit(f"Missing application item: {source}")

    for name in ("launcher.py", "stop.py", "config.env.example"):
        shutil.copy2(INSTALLER_DIR / name, PAYLOAD_DIR / name)

    assets = INSTALLER_DIR / "assets"
    if assets.is_dir():
        shutil.copytree(assets, PAYLOAD_DIR / "assets", dirs_exist_ok=True)


def find_tesseract_dir(explicit: str | None) -> Path:
    """Locate the directory containing tesseract.exe from explicit path, .env, PATH, or defaults."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    configured = dotenv_value("TESSERACT_CMD")
    if configured:
        candidates.append(Path(configured).parent)
    found = shutil.which("tesseract")
    if found:
        candidates.append(Path(found).parent)
    candidates.extend(TESSERACT_COMMON_DIRS)

    for candidate in candidates:
        candidate = candidate.expanduser()
        if (candidate / "tesseract.exe").is_file():
            return candidate
    raise SystemExit(
        "Tesseract was not found. Install it or pass --tesseract-dir "
        r'"C:\path\to\Tesseract-OCR".'
    )


def copy_tesseract(source_dir: Path) -> None:
    """Bundle Tesseract binaries, DLLs, licenses, and English tessdata into payload."""
    print(f"  bundling Tesseract from {source_dir}")
    destination = PAYLOAD_DIR / "tesseract"
    destination.mkdir(parents=True, exist_ok=True)

    for item in source_dir.iterdir():
        if item.is_file() and item.suffix.lower() == ".dll":
            shutil.copy2(item, destination / item.name)
        elif item.is_file() and item.name.lower() == "tesseract.exe":
            shutil.copy2(item, destination / item.name)
        elif item.is_file() and item.name.lower().startswith("license"):
            shutil.copy2(item, destination / item.name)
        elif item.is_dir() and item.name.lower() == "tessdata":
            tessdata = destination / "tessdata"
            tessdata.mkdir(parents=True, exist_ok=True)
            for name in (
                "eng.traineddata",
                "osd.traineddata",
                "eng.user-patterns",
                "eng.user-words",
                "pdf.ttf",
            ):
                source = item / name
                if source.is_file():
                    shutil.copy2(source, tessdata / name)
            for folder in ("configs", "tessconfigs"):
                source = item / folder
                if source.is_dir():
                    shutil.copytree(source, tessdata / folder, dirs_exist_ok=True)

    license_copied = any(
        item.is_file() and item.name.lower().startswith("license")
        for item in source_dir.iterdir()
    )
    if not license_copied:
        bundled_license = INSTALLER_DIR / "licenses" / "Tesseract-LICENSE.txt"
        if bundled_license.is_file():
            shutil.copy2(bundled_license, destination / "LICENSE.txt")

    if not (destination / "tessdata" / "eng.traineddata").is_file():
        raise SystemExit(
            f"Tesseract at {source_dir} has no tessdata/eng.traineddata. "
            "Install the English language data first."
        )


def ocria_model_ready(model_dir: Path) -> bool:
    """Return True if all required OCRia-nano model files exist in model_dir."""
    model = model_dir / "ocria-nano"
    return all(
        (model / name).is_file()
        for name in ("manifest.json", "det.onnx", "rec_latin.onnx", "tablenet.onnx")
    )


def install_ocria_model(site_packages: Path) -> None:
    """Download and verify the OCRia-nano model into the installer payload."""
    model_dir = PAYLOAD_DIR / "models"
    model_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(site_packages) + os.pathsep + env.get("PYTHONPATH", "")
    env["LITEPARSE_MODEL_DIR"] = str(model_dir)
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"

    print("  downloading the OCRia-nano model (about 78 MB)")
    code = """
import json
from liteparse import models

models.pull("ocria-nano")
print(json.dumps([
    {"name": m.name, "path": str(m.path), "complete": bool(m.complete)}
    for m in models.list()
]))
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    if result.returncode != 0:
        raise SystemExit(
            "Could not download the OCRia-nano model.\n"
            f"{result.stderr.strip() or result.stdout.strip()}\n"
            "Re-run with --without-ocr for a Tesseract-only installer."
        )
    rows = []
    for line in reversed(result.stdout.splitlines()):
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, list):
            rows = parsed
            break

    model = next(
        (row for row in rows if row.get("name") == "ocria-nano" and row.get("complete")),
        None,
    )
    if model is None:
        raise SystemExit("The OCRia-nano model was not installed correctly.")

    model_path = Path(str(model["path"]))
    if not str(model_path).lower().startswith(str(model_dir).lower()):
        target = model_dir / "ocria-nano"
        if target.exists():
            shutil.rmtree(target)
        print(f"  copying model from {model_path} to {target}")
        shutil.copytree(model_path, target)
    print(f"  OCRia-nano ready at {model_dir}")


def find_iscc(explicit: str | None) -> Path:
    """Locate the Inno Setup ISCC.exe compiler executable."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    found = shutil.which("iscc")
    if found:
        candidates.append(Path(found))
    local_programs = Path.home() / "AppData" / "Local" / "Programs"
    for base in (
        Path(r"C:\Program Files (x86)"),
        Path(r"C:\Program Files"),
        local_programs,
    ):
        candidates.extend(sorted(base.glob("Inno Setup *\\ISCC.exe"), reverse=True))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise SystemExit(
        "Inno Setup 6 was not found. Install it from "
        "https://jrsoftware.org/isinfo.php or pass --iscc <path>."
    )


def build_installer(version: str, iscc_path: str | None) -> Path:
    """Compile the Windows setup executable with Inno Setup and return its path."""
    iscc = find_iscc(iscc_path)
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    print(f"  compiling installer with {iscc}")
    run(
        [
            str(iscc),
            f"/DMyAppVersion={version}",
            f"/DPayloadDir={PAYLOAD_DIR}",
            f"/DOutputDir={DIST_DIR}",
            f"/DIconFile={INSTALLER_DIR / 'assets' / 'DocuSheet.ico'}",
            str(INSTALLER_DIR / "docusheet.iss"),
        ]
    )
    output = DIST_DIR / f"DocuSheet-Setup-{version}.exe"
    if not output.is_file():
        raise SystemExit(f"Inno Setup finished but {output} is missing.")
    return output


def make_portable_zip(version: str) -> Path:
    """Archive the prepared payload directory into a portable ZIP file."""
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    print("  writing portable ZIP")
    archive = DIST_DIR / f"DocuSheet-Portable-{version}.zip"
    if archive.exists():
        archive.unlink()
    shutil.make_archive(str(archive.with_suffix("")), "zip", root_dir=PAYLOAD_DIR)
    return archive


def main() -> int:
    """Parse build flags, assemble the payload, and optionally compile the installer."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default=app_version())
    parser.add_argument(
        "--python-embed",
        type=Path,
        help="Embeddable Python ZIP or extracted folder (default: download 3.10.11).",
    )
    parser.add_argument(
        "--tesseract-dir",
        help="Folder containing tesseract.exe and tessdata (default: auto-detect).",
    )
    parser.add_argument(
        "--without-ocr",
        action="store_true",
        help="Skip liteparse and OCRia-nano; use Tesseract only.",
    )
    parser.add_argument(
        "--skip-deps",
        action="store_true",
        help="Reuse the existing runtime/site-packages in build/installer/payload.",
    )
    parser.add_argument(
        "--skip-inno",
        action="store_true",
        help="Build the payload but do not compile the installer.",
    )
    parser.add_argument(
        "--portable",
        action="store_true",
        help="Also create a portable ZIP of the payload.",
    )
    parser.add_argument("--iscc", help="Path to Inno Setup ISCC.exe.")
    args = parser.parse_args()

    if os.name != "nt":
        raise SystemExit("The Windows installer must be built on Windows.")
    if sys.version_info[:2] != (3, 10) or struct.calcsize("P") * 8 != 64:
        raise SystemExit(
            "Build with 64-bit Python 3.10 so the wheels match the embedded runtime "
            f"(found {sys.version.split()[0]})."
        )
    if not (ROOT / "app.py").is_file():
        raise SystemExit(f"Run this from the repository (missing {ROOT / 'app.py'}).")

    print(f"DocuSheet installer build {args.version}")
    print(f"  payload: {PAYLOAD_DIR}")

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    if not args.skip_deps:
        if PAYLOAD_DIR.exists():
            shutil.rmtree(PAYLOAD_DIR)
        PAYLOAD_DIR.mkdir(parents=True)

    if args.skip_deps:
        if not (PAYLOAD_DIR / "runtime" / "python.exe").is_file():
            raise SystemExit("--skip-deps needs an existing payload/runtime.")
        print("  reusing existing runtime and dependencies")
    else:
        runtime = prepare_runtime(args.python_embed)
        site_packages = install_dependencies(runtime, with_ocr=not args.without_ocr)
        prune_runtime(site_packages)
    if args.skip_deps:
        prune_runtime(PAYLOAD_DIR / "runtime" / "Lib" / "site-packages")

    copy_application()
    copy_tesseract(find_tesseract_dir(args.tesseract_dir))

    if args.without_ocr:
        print("  skipping OCRia-nano (Tesseract-only build)")
    elif args.skip_deps and ocria_model_ready(PAYLOAD_DIR / "models"):
        print("  reusing existing OCRia-nano model")
    else:
        install_ocria_model(PAYLOAD_DIR / "runtime" / "Lib" / "site-packages")

    if args.portable:
        archive = make_portable_zip(args.version)
        print(f"  portable ZIP: {archive}")

    if args.skip_inno:
        print("\nPayload ready. Installer compilation skipped.")
        return 0

    output = build_installer(args.version, args.iscc)
    size_mb = output.stat().st_size / (1024 * 1024)
    print(f"\nInstaller: {output} ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
