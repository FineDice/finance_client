"""Install local commit/push secret checks without changing Git's global configuration."""

import argparse
import hashlib
import io
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import urllib.request
import zipfile

from check_secrets import VERSION


ARCHIVE_SHA256 = "d29144deff3a68aa93ced33dddf84b7fdc26070add4aa0f4513094c8332afc4e"
BINARY_SHA256 = "17157e2ee8b76fc8b1d8bee607a250e34b8a8023c8bc81822d4b5ee4d78fcb7c"


def install(root, executable=None):
    existing = subprocess.run(["git", "config", "--local", "--get", "core.hooksPath"], cwd=root,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if existing.returncode == 0 and existing.stdout.decode().strip() != ".githooks":
        raise RuntimeError("Existing core.hooksPath must be integrated before installing these hooks.")
    hooks = Path(subprocess.check_output(["git", "rev-parse", "--git-path", "hooks"], cwd=root).decode().strip())
    if not hooks.is_absolute():
        hooks = root / hooks
    if existing.returncode != 0 and any((hooks / name).exists() for name in ("pre-commit", "pre-merge-commit", "pre-push")):
        raise RuntimeError("Existing hooks must be integrated before installing these hooks.")
    if executable is None:
        if os.name == "nt" and platform.machine().lower() in ("amd64", "x86_64"):
            executable = Path(os.environ["LOCALAPPDATA"]) / "finance-secret-check/gitleaks" / VERSION / "gitleaks.exe"
            if not executable.is_file() or hashlib.sha256(executable.read_bytes()).hexdigest() != BINARY_SHA256:
                url = f"https://github.com/gitleaks/gitleaks/releases/download/v{VERSION}/gitleaks_{VERSION}_windows_x64.zip"
                request = urllib.request.Request(url, headers={"User-Agent": "finance-secret-check-setup"})
                with urllib.request.urlopen(request, timeout=60) as response:
                    archive = response.read()
                if hashlib.sha256(archive).hexdigest() != ARCHIVE_SHA256:
                    raise RuntimeError("Gitleaks download checksum did not match the pinned release.")
                with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
                    binary = zipped.read("gitleaks.exe")
                if hashlib.sha256(binary).hexdigest() != BINARY_SHA256:
                    raise RuntimeError("Gitleaks binary checksum did not match the pinned release.")
                executable.parent.mkdir(parents=True, exist_ok=True)
                executable.write_bytes(binary)
        else:
            executable = shutil.which("gitleaks")
            if not executable:
                raise RuntimeError(f"Install Gitleaks {VERSION}, then rerun this command.")
    executable = Path(executable).resolve()
    version = subprocess.check_output([str(executable), "version"]).decode().strip().removeprefix("v")
    if version != VERSION:
        raise RuntimeError(f"Gitleaks {VERSION} is required.")
    for path in (root / ".githooks").iterdir():
        if path.is_file():
            # These scripts must have LF endings even before Git has staged them.
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
            path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    for key, value in (("secrets.gitleaksPath", executable.as_posix()),
                       ("secrets.pythonPath", Path(sys.executable).resolve().as_posix()),
                       ("core.hooksPath", ".githooks")):
        subprocess.run(["git", "config", "--local", key, value], cwd=root, check=True)
    print(f"Commit, merge-commit and push secret checks enabled (Gitleaks {VERSION}).")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gitleaks", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    try:
        install(root, args.gitleaks)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        print("Secret-check setup failed. Check existing hooks and the pinned Gitleaks installation.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
