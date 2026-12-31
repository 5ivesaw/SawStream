"""Find per-user WinGet installations even in an old terminal session."""
import os
from pathlib import Path
import shutil
import subprocess

PACKAGES = {"mpv": "shinchiro.mpv", "ffmpeg": "Gyan.FFmpeg", "deno": "DenoLand.Deno"}


def locate(tool):
    exe = tool + ".exe"
    found = shutil.which(exe)
    if found:
        return Path(found)
    roots = [Path(os.environ[key]) for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
             if os.environ.get(key)]
    for root in roots:
        for folder in ("MPV Player", "mpv", "ffmpeg/bin", "deno", "Microsoft/WinGet/Links", "Programs/mpv",
                       "Programs/MPV Player", "Programs/ffmpeg/bin", "Programs/deno"):
            path = root / folder / exe
            if path.is_file():
                return path
        for packages in (root / "Microsoft/WinGet/Packages", root / "WinGet/Packages"):
            for package in sorted(packages.glob(PACKAGES[tool] + "_*"), reverse=True):
                for path in package.rglob(exe):
                    if path.is_file():
                        return path
    return None


def configure(install=False):
    for tool, package in PACKAGES.items():
        path = locate(tool)
        if not path and install and shutil.which("winget"):
            result = subprocess.run(["winget", "install", "--exact", "--id", package, "--source", "winget"])
            # An installed package with no upgrade available also returns nonzero.
            path = locate(tool)
            if not path:
                print(f"{tool}.exe still missing after WinGet ({result.returncode}). Check {package}.")
        if not path and install and not shutil.which("winget") and shutil.which("choco"):
            subprocess.run(["choco", "install", tool, "-y"])
            path = locate(tool)
        if not path and install:
            print(f"Missing {tool}. Install {package} with WinGet or add {tool}.exe to PATH.")
        if path and not shutil.which(tool + ".exe"):
            os.environ["PATH"] = str(path.parent) + os.pathsep + os.environ.get("PATH", "")


if __name__ == "__main__" and os.name == "nt":
    configure(install=True)
