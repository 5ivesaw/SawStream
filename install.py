"""Install SawStream into a per-user environment with native media tools."""

import os
from pathlib import Path
import shutil
import subprocess
import sys

WINDOWS = sys.platform == "win32"
HOME = Path.home()
ROOT = Path(os.environ["LOCALAPPDATA"]) / "SawStream" if WINDOWS else HOME / ".local/share/sawstream"
BIN = ROOT / "bin" if WINDOWS else HOME / ".local/bin"
ARCHIVE = "https://codeload.github.com/5ivesaw/SawStream/zip/refs/heads/main"


def run(*args):
    subprocess.run(list(map(str, args)), check=True)


def dependencies():
    missing = [tool for tool in ("mpv", "ffmpeg", "deno") if not shutil.which(tool)]
    if not missing:
        return
    print("Missing tools:", ", ".join(missing), flush=True)
    if WINDOWS and shutil.which("winget"):
        packages = {"mpv": "shinchiro.mpv", "ffmpeg": "Gyan.FFmpeg", "deno": "DenoLand.Deno"}
        for tool in missing:
            run("winget", "install", "--exact", "--id", packages[tool], "--source", "winget")
        import winreg
        for hive, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            with winreg.OpenKey(hive, key) as env:
                try:
                    os.environ["PATH"] += os.pathsep + os.path.expandvars(winreg.QueryValueEx(env, "Path")[0])
                except FileNotFoundError:
                    pass
    elif sys.platform == "darwin" and shutil.which("brew"):
        run("brew", "install", *missing)
    elif sys.platform.startswith("linux"):
        sudo = ["sudo"] if os.geteuid() else []
        native = [item for item in missing if item != "deno"]
        if shutil.which("apt-get"):
            import importlib.util
            if not importlib.util.find_spec("ensurepip"):
                native.append("python3-venv")
            if native:
                run(*sudo, "apt-get", "install", "-y", *native)
        elif shutil.which("pacman"):
            run(*sudo, "pacman", "-S", "--needed", *missing)
        elif native and shutil.which("dnf"):
            run(*sudo, "dnf", "install", *native)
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
            target.write_text('@rem SawStream\n@"%~dp0..\\venv\\Scripts\\python.exe" -m sawstream %*\n', encoding="ascii")
        else:
            target.symlink_to(scripts / name)
    if WINDOWS:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            try:
                path, kind = winreg.QueryValueEx(key, "Path")
            except FileNotFoundError:
                path, kind = "", winreg.REG_EXPAND_SZ
            if str(BIN).lower() not in path.lower().split(";"):
                winreg.SetValueEx(key, "Path", 0, kind, (path + ";" + str(BIN)).strip(";"))
        print("Open a new terminal after signing back in for PATH changes.")
    elif str(BIN) not in os.environ.get("PATH", "").split(":"):
        print('Add to your shell profile: export PATH="$HOME/.local/bin:$PATH"')


def main():
    if sys.version_info < (3, 10):
        sys.exit("Install Python 3.10 or newer first.")
    dependencies()
    env = ROOT / "venv"
    scripts = env / ("Scripts" if WINDOWS else "bin")
    python = scripts / ("python.exe" if WINDOWS else "python")
    if not python.exists():
        run(sys.executable, "-m", "venv", env)
    source = ["-e", Path(__file__).resolve().parent] if "--local" in sys.argv else [ARCHIVE]
    run(python, "-m", "pip", "install", "--upgrade", "--force-reinstall", *source)
    launchers(scripts)
    run(python, "-m", "sawstream", "--doctor")
    print("Launch with sawstream or", python, "-m sawstream")


if __name__ == "__main__":
    main()
