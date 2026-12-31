"""Install SawStream into a per-user environment with native media tools."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import importlib.util

WINDOWS = sys.platform == "win32"
HOME = Path.home()
ROOT = Path(os.environ["LOCALAPPDATA"]) / "SawStream" if WINDOWS else HOME / ".local/share/sawstream"
BIN = ROOT / "bin" if WINDOWS else HOME / ".local/bin"
ARCHIVE = "https://codeload.github.com/5ivesaw/SawStream/zip/refs/heads/main"


def run(*args):
    subprocess.run(list(map(str, args)), check=True)


def dependencies():
    missing = [tool for tool in ("mpv", "ffmpeg", "deno") if not shutil.which(tool)]
    need_venv = importlib.util.find_spec("ensurepip") is None
    if not missing and not need_venv:
        return
    if missing:
        print("Missing tools:", ", ".join(missing), flush=True)
    if sys.platform == "darwin" and missing and shutil.which("brew"):
        run("brew", "install", *missing)
    elif sys.platform.startswith("linux"):
        sudo = ["sudo"] if os.geteuid() else []
        native = [item for item in missing if item != "deno"]
        if shutil.which("apt-get"):
            if need_venv:
                native.append("python3-venv")
            if "deno" in missing and not shutil.which("npm"):
                native.append("npm")
            if native:
                run(*sudo, "apt-get", "install", "-y", *native)
        elif missing and shutil.which("pacman"):
            run(*sudo, "pacman", "-S", "--needed", *missing)
        elif shutil.which("dnf"):
            if "deno" in missing and not shutil.which("npm"):
                native.append("npm")
            if native:
                run(*sudo, "dnf", "install", "-y", *native)
        if not shutil.which("deno") and shutil.which("npm"):
            run("npm", "install", "--prefix", ROOT / "runtime", "deno@2")
    else:
        print("Automatic media setup needs WinGet or Homebrew. Install missing tools on PATH.")


def launchers(scripts):
    BIN.mkdir(parents=True, exist_ok=True)
    for name in ("sawstream", "yt"):
        target = BIN / (name + ".cmd" if WINDOWS else name)
        if target.exists() or target.is_symlink():
            if target.is_symlink() and target.resolve() == (scripts / name).resolve():
                continue
            if not WINDOWS or target.is_symlink() or not target.read_bytes().startswith(b"@rem SawStream"):
                print("Keeping existing launcher", target)
                continue
        if WINDOWS:
            target.write_text('@rem SawStream\n@"%~dp0..\\venv\\Scripts\\python.exe" -I -m sawstream %*\n', encoding="ascii")
        else:
            target.symlink_to(scripts / name)
    if WINDOWS:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            try:
                path, kind = winreg.QueryValueEx(key, "Path")
            except FileNotFoundError:
                path, kind = "", winreg.REG_EXPAND_SZ
            parts = [p for p in path.split(";") if p and p.lower() != str(BIN).lower()]
            winreg.SetValueEx(key, "Path", 0, kind, ";".join([str(BIN), *parts]))
        print("Open a new terminal after signing back in for PATH changes.")
    elif str(BIN) not in os.environ.get("PATH", "").split(":"):
        print('Add to your shell profile: export PATH="$HOME/.local/bin:$PATH"')


def healthy(python):
    try:
        return python.is_file() and subprocess.run(
            [python, "-I", "-c", "import sys, pip; sys.exit(sys.version_info < (3, 10))"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def install(source, repair):
    """Keep the last environment usable if a fresh install fails."""
    ROOT.mkdir(parents=True, exist_ok=True)
    env = ROOT / "venv"
    scripts = env / ("Scripts" if WINDOWS else "bin")
    python = scripts / ("python.exe" if WINDOWS else "python")
    backup = None
    fresh = repair or not healthy(python)
    if fresh and (env.exists() or env.is_symlink()):
        if Path(sys.prefix).resolve() == env.resolve():
            sys.exit("Close SawStream and run the installer from outside its virtual environment.")
        backup = Path(tempfile.mkdtemp(prefix="previous-", dir=ROOT)) / "venv"
        env.rename(backup)
    try:
        if fresh:
            run(sys.executable, "-I", "-m", "venv", env)
        run(python, "-I", "-m", "pip", "install", "--no-cache-dir", "--upgrade", "--force-reinstall", *source)
        if WINDOWS:
            run(python, "-I", "-m", "sawstream.wintools")
        run(python, "-I", "-m", "sawstream", "--doctor")
        run(python, "-I", "-m", "sawstream.selftest")
        launchers(scripts)
    except BaseException:
        if backup:
            if env.exists():
                env.rename(backup.parent / "incomplete")
            backup.rename(env)
            print("Restored the previous SawStream environment.")
        raise
    if backup:
        print("Previous environment saved at", backup)
    return python


def main():
    if sys.version_info < (3, 10):
        sys.exit("Install Python 3.10 or newer first.")
    if not WINDOWS:
        dependencies()
    source = ["-e", Path(__file__).resolve().parent] if "--local" in sys.argv else [ARCHIVE]
    python = install(source, "--repair" in sys.argv)
    if "--launch" in sys.argv:
        run(python, "-I", "-m", "sawstream")
    print("Launch with sawstream or", python, "-m sawstream")


if __name__ == "__main__":
    main()
