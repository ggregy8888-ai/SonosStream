"""Per-user Windows installer. Keeps one working release for rollback."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid
import venv

SOURCE = Path(__file__).resolve().parent
FILES = ("setup_windows.py", "sonos_stream.pyw", "analog_presets.py", "analog_artifacts.py", "stream_settings.py",
         "latency_calibration.py", "measure_latency.py", "measure_latency.bat", "check_rates.py",
         "requirements.txt", "README.md", "README.txt", "LICENSE", "ANALOG_MODEL.md")

def desktop_path():
    import ctypes
    path = ctypes.create_unicode_buffer(260)
    # CSIDL_DESKTOPDIRECTORY resolves redirected desktops too.
    ctypes.OleDLL("shell32").SHGetFolderPathW(None, 0x10, None, 0, path)
    return Path(path.value)


def make_link(folder, path):
    from win32com.shell import shell
    import pythoncom

    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                      shell.IID_IShellLink)
    link.SetPath(str(folder / "env/Scripts/pythonw.exe"))
    link.SetArguments(f'"{folder / "sonos_stream.pyw"}"')
    link.SetWorkingDirectory(str(folder))
    link.SetIconLocation(str(Path(os.environ["SystemRoot"]) / "System32/SndVol.exe"), 0)
    link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(path), True)


def shortcut(root, name):
    import hashlib

    path = desktop_path() / "Sonos Stream.lnk"
    stamp = root / "shortcut.sha256"
    if not name:
        if path.exists() and stamp.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == stamp.read_text():
            path.unlink()
        stamp.unlink(missing_ok=True)
        return
    folder = root / name
    temp = path.with_name(f"Sonos-{uuid.uuid4().hex}.lnk")
    try:
        # The managed environment includes the Unicode ShellLink bindings.
        subprocess.run([folder / "env/Scripts/python.exe", "-B", "-c",
                        "from setup_windows import make_link, Path, sys; "
                        "make_link(Path.cwd(), Path(sys.argv[1]))", temp], cwd=folder, check=True)
        stamp.write_text(hashlib.sha256(temp.read_bytes()).hexdigest())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def prepare(folder):
    folder.mkdir()
    for name in FILES:
        shutil.copy2(SOURCE / name, folder / name)
    shutil.copytree(SOURCE / "chrome-extension", folder / "chrome-extension")
    venv.create(folder / "env", with_pip=True)
    python = folder / "env/Scripts/python.exe"
    subprocess.run([python, "-m", "pip", "install", "--disable-pip-version-check", "-r", "requirements.txt", "pywin32"], cwd=folder, check=True)
    subprocess.run([python, "-c", "import soco,soundcard,lameenc,soundfile,tkinter,runpy; "
                    "runpy.run_path('sonos_stream.pyw')"], cwd=folder, check=True)


def valid_release(name):
    return isinstance(name, str) and len(name) == 40 and name.startswith("release-") and all(
        c in "0123456789abcdef" for c in name[8:])


def activate(root, name, previous):
    live = root / "chrome-extension"
    stage = root / ("stage-" + uuid.uuid4().hex)
    old = root / ("old-" + uuid.uuid4().hex)
    manifest = root / "versions.json"
    temp = root / "versions.tmp"
    shutil.copytree(root / name / "chrome-extension", stage)
    temp.write_text(json.dumps({"current": name, "previous": previous}), encoding="utf-8")
    swapped = False
    try:
        if live.exists():
            live.rename(old)
        stage.rename(live)
        swapped = True
        shortcut(root, name)
        temp.replace(manifest)
    except Exception:
        if swapped:
            live.rename(stage)
        if old.exists():
            old.rename(live)
        if previous:
            shortcut(root, previous)
        elif swapped:
            shortcut(root, "")
        raise
    finally:
        for folder in (old, stage):
            if folder.exists() and live.exists():
                shutil.rmtree(folder, ignore_errors=True)
        temp.unlink(missing_ok=True)


def install(root, action):
    manifest = root / "versions.json"
    versions = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
    current, previous = versions.get("current"), versions.get("previous")
    for name in (current, previous):
        if name is not None and not valid_release(name):
            raise ValueError("Invalid installation metadata.")
    if action == "uninstall":
        if not current:
            raise ValueError("No managed installation found.")
        print("Remove installed releases and extension files. User settings and system Python are kept.")
        if input("Type REMOVE to continue: ").strip() != "REMOVE":
            return
        shortcut(root, "")
        for folder in root.iterdir():
            if folder.name == "chrome-extension" or valid_release(folder.name):
                shutil.rmtree(folder)
        manifest.unlink()
        (root / "setup_windows.py").unlink(missing_ok=True)
        print("Remove Sonos Stream from chrome://extensions. Settings remain in %APPDATA%\\SonosStream.")
        return
    if action == "install":
        # The maintenance entry point survives deletion of the downloaded archive.
        maintenance = root / "setup_windows.py"
        if SOURCE != root:
            shutil.copy2(SOURCE / "setup_windows.py", root / "maintenance.tmp")
            (root / "maintenance.tmp").replace(maintenance)
    if action == "rollback":
        if not previous:
            raise ValueError("No previous release available.")
        activate(root, previous, current)
    else:
        name = "release-" + uuid.uuid4().hex
        folder = root / name
        try:
            prepare(folder)
            activate(root, name, current)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        if previous:
            shutil.rmtree(root / previous, ignore_errors=True)
    print("Maintenance: py -3", root / "setup_windows.py", "rollback or uninstall")
    print("Desktop shortcut ready. Open chrome://extensions.")
    print("First install or migration: remove the old unpacked copy and Load unpacked from:")
    print(root / "chrome-extension")
    print("Updates: click Reload on Sonos Stream and refresh video tabs.")


def main():
    import msvcrt
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "rollback", "uninstall"), default="install", nargs="?")
    args = parser.parse_args()
    root = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "SonosStream"
    root.mkdir(parents=True, exist_ok=True)
    with (root / "setup.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        install(root, args.action)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        message = f"Setup process exited with {exc.returncode}" if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        print(f"Setup failed: {message}", file=sys.stderr)
        raise SystemExit(1)
