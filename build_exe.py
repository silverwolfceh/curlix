"""
PyInstaller build script for Curlix.
Packages Curlix into a standalone single-file Windows executable (.exe).

Usage:
    python build_exe.py
"""

import json
import os
import shutil
import sys
import subprocess


def get_version_info(root_dir):
    version_file = os.path.join(root_dir, "version.json")
    app_name = "curlix"
    version = "1.0"
    if os.path.isfile(version_file):
        try:
            with open(version_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                app_name = str(data.get("app_name") or app_name).strip().lower()
                version = str(data.get("version") or version).strip().lstrip("v")
        except Exception as e:
            print(f"Warning: could not read version.json ({e}), using default v{version}")
    return app_name, version


def build():
    root_dir = os.path.dirname(os.path.abspath(__file__))
    os.chdir(root_dir)

    app_name, version = get_version_info(root_dir)
    target_name = f"{app_name}-v{version}"

    print(f"=== Building {target_name} Standalone Executable with PyInstaller ===")

    # Ensure static directory exists
    static_dir = os.path.join(root_dir, "static")
    if not os.path.isdir(static_dir):
        print(f"Error: static directory not found at {static_dir}")
        sys.exit(1)

    # Use semicolon on Windows, colon on Unix for --add-data
    sep = ";" if sys.platform.startswith("win") else ":"
    add_data_static = f"static{sep}static"
    add_data_version = f"version.json{sep}."

    # Hidden imports required by uvicorn, starlette, fastapi, and async backends
    hidden_imports = [
        "uvicorn",
        "uvicorn.logging",
        "uvicorn.loops",
        "uvicorn.loops.auto",
        "uvicorn.protocols",
        "uvicorn.protocols.http",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan",
        "uvicorn.lifespan.on",
        "uvicorn.lifespan.off",
        "starlette",
        "starlette.routing",
        "starlette.middleware",
        "starlette.responses",
        "fastapi",
        "fastapi.routing",
        "fastapi.staticfiles",
        "fastapi.responses",
        "sqlite3",
        "requests",
        "requests_ntlm",
        "requests_kerberos",
        "bcrypt",
        "cryptography",
        "websockets",
        "websockets.legacy",
        "websockets.legacy.server",
        "pydantic",
        "pydantic_core",
        "anyio",
        "anyio._backends",
        "anyio._backends._asyncio",
    ]

    cmd = [
        sys.executable, "-m", "PyInstaller",
        f"--name={target_name}",
        "--onefile",
        "--clean",
        "--noconfirm",
        f"--add-data={add_data_static}",
        f"--add-data={add_data_version}",
    ]

    for hi in hidden_imports:
        cmd.extend(["--hidden-import", hi])

    cmd.append("main.py")

    print(f"Running command: {' '.join(cmd)}")
    result = subprocess.run(cmd)

    if result.returncode != 0:
        print(f"\nBuild failed with exit code {result.returncode}")
        sys.exit(result.returncode)

    ext = ".exe" if sys.platform.startswith("win") else ""
    versioned_exe = os.path.join(root_dir, "dist", f"{target_name}{ext}")
    default_exe = os.path.join(root_dir, "dist", f"{app_name}{ext}")

    if os.path.exists(versioned_exe):
        size_mb = os.path.getsize(versioned_exe) / (1024 * 1024)
        print(f"\n[SUCCESS] Built executable: {versioned_exe} ({size_mb:.1f} MB)")
        # Also copy as curlix.exe for standard convenience
        try:
            shutil.copyfile(versioned_exe, default_exe)
            print(f"[INFO] Created copy: {default_exe}")
        except Exception as copy_err:
            print(f"Notice: could not create copy {default_exe}: {copy_err}")
    else:
        print("\nBuild completed.")


if __name__ == "__main__":
    build()
