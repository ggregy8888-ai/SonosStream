"""Per-user Windows installer. Keeps one working release for rollback."""
import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid
import venv

SOURCE = Path(__file__).resolve().parent
FILES = ("setup_windows.py", "sonos_stream.pyw", "analog_presets.py", "analog_artifacts.py", "stream_settings.py", "stream_clock.py",
         "studio.py", "studio_ui.py", "speaker_status.py", "level_meter.py",
         "latency_calibration.py", "measure_latency.py", "measure_latency.bat", "check_rates.py",
         "requirements.txt", "README.md", "README.txt", "README-FIXED.md", "LICENSE", "ANALOG_MODEL.md")

def shell_folder(csidl):
    import ctypes
    path = ctypes.create_unicode_buffer(260)
    # Resolve redirected folders, including OneDrive.
    ctypes.OleDLL("shell32").SHGetFolderPathW(None, csidl, None, 0, path)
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
    pairs = []
    for csidl, filename in ((0x10, "shortcut.sha256"), (0x02, "start-menu.sha256")):
        path = shell_folder(csidl) / "Sonos Stream Fixed 1.6.2.lnk"
        stamp = root / filename
        for old in ("1.6.1", "1.6.0"):
            adopt_old_link(path.with_name(f"Sonos Stream Fixed {old}.lnk"), path, stamp)
        verify_link_owner(path, stamp)
        pairs.append((path, stamp))
    for path, stamp in pairs:
        update_link(root, name, path, stamp)


def adopt_old_link(old, path, stamp):
    """Rename the shortcut this installation made for an older 1.6.x instead of leaving it behind."""
    if old.is_file() and not path.exists() and stamp.is_file():
        verify_link_owner(old, stamp)
        old.rename(path)


def verify_link_owner(path, stamp):
    if not path.exists() and not stamp.exists():
        return
    if (not path.is_file() or not stamp.is_file() or
            hashlib.sha256(path.read_bytes()).hexdigest() != stamp.read_text(encoding="utf-8").strip()):
        raise RuntimeError(f"Shortcut ownership mismatch. Preserved: {path}")


def update_link(root, name, path, stamp):
    """Update a shortcut and its ownership stamp as one recoverable transaction."""
    verify_link_owner(path, stamp)

    if not name:
        if not path.exists() and not stamp.exists():
            return
        link_data = path.read_bytes()
        stamp_data = stamp.read_bytes()
        try:
            path.unlink()
            stamp.unlink()
        except Exception as exc:
            try:
                if not path.exists():
                    path.write_bytes(link_data)
                if not stamp.exists():
                    stamp.write_bytes(stamp_data)
            except Exception as rollback:
                raise RuntimeError(f"Shortcut cleanup and rollback failed: {path}, {stamp}") from rollback
            raise RuntimeError("Shortcut cleanup failed; the original pair was restored.") from exc
        return

    folder = root / name
    token = uuid.uuid4().hex
    temp = path.with_name(f"SonosStreamFixed160-{token}.lnk")
    stamp_temp = stamp.with_name(f"{stamp.name}.{token}.tmp")
    backup_link = path.with_name(f"{path.name}.{token}.bak")
    backup_stamp = stamp.with_name(f"{stamp.name}.{token}.bak")
    had_link, had_stamp = path.exists(), stamp.exists()
    link_replaced = stamp_replaced = False
    keep_backups = False
    try:
        # The managed environment includes the Unicode ShellLink bindings.
        run_checked([folder / "env/Scripts/python.exe", "-B", "-c",
                        "from setup_windows import make_link, Path, sys; "
                        "make_link(Path.cwd(), Path(sys.argv[1]))", temp], folder)
        stamp_temp.write_text(hashlib.sha256(temp.read_bytes()).hexdigest(), encoding="utf-8")
        if had_link:
            shutil.copy2(path, backup_link)
        if had_stamp:
            shutil.copy2(stamp, backup_stamp)
        temp.replace(path)
        link_replaced = True
        stamp_temp.replace(stamp)
        stamp_replaced = True
    except Exception as exc:
        try:
            if stamp_replaced:
                if had_stamp:
                    os.replace(backup_stamp, stamp)
                else:
                    stamp.unlink(missing_ok=True)
            if link_replaced:
                if had_link:
                    os.replace(backup_link, path)
                else:
                    path.unlink(missing_ok=True)
        except Exception as rollback:
            keep_backups = True
            raise RuntimeError(
                f"Shortcut update and rollback failed; backups were retained near {path} and {stamp}."
            ) from rollback
        raise
    finally:
        temp.unlink(missing_ok=True)
        stamp_temp.unlink(missing_ok=True)
        if not keep_backups:
            backup_link.unlink(missing_ok=True)
            backup_stamp.unlink(missing_ok=True)


def run_checked(command, folder):
    try:
        subprocess.run(command, cwd=folder, check=True, stderr=subprocess.PIPE, text=True, errors="replace")
    except subprocess.CalledProcessError as exc:
        logging.error("%s", exc.stderr)
        print(exc.stderr, file=sys.stderr)
        raise


def matches_download(root, folder):
    try:
        if not (folder / "env/Scripts/pythonw.exe").is_file():
            return False
        for filename in FILES:
            if (SOURCE / filename).read_bytes() != (folder / filename).read_bytes():
                return False
        for path in (SOURCE / "chrome-extension").rglob("*"):
            if path.is_file():
                relative = path.relative_to(SOURCE)
                data = path.read_bytes()
                if any((base / relative).read_bytes() != data for base in (folder, root)):
                    return False
        return (SOURCE / "chrome-extension/manifest.json").is_file()
    except OSError:
        return False


def verify(folder):
    run_checked([folder / "env/Scripts/python.exe", "-B", "-c",
                 "import soco,soundcard,lameenc,soundfile,tkinter,runpy,pythoncom,scipy; "
                 "from win32com.shell import shell; runpy.run_path('sonos_stream.pyw')"], folder)


def prepare(folder):
    folder.mkdir()
    for name in FILES:
        shutil.copy2(SOURCE / name, folder / name)
    shutil.copytree(SOURCE / "chrome-extension", folder / "chrome-extension")
    venv.create(folder / "env", with_pip=True)
    python = folder / "env/Scripts/python.exe"
    run_checked([python, "-m", "pip", "install", "--disable-pip-version-check",
                 "-r", "requirements.txt", "pywin32"], folder)
    verify(folder)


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


def finish(root, name, interactive, changed=True):
    folder = root / name
    desktop = shell_folder(0x10) / "Sonos Stream Fixed 1.6.2.lnk"
    print("Sonos Stream Fixed 1.6.2 is ready. Find it in the Start menu or on your desktop.")
    print("Source folder:", SOURCE)
    print("Application file:", folder / "sonos_stream.pyw")
    print("Desktop shortcut:", desktop)
    print("Installation:", root)
    if changed:
        print("Optional Chrome sync: open chrome://extensions and Load unpacked from:")
        print(root / "chrome-extension")
        print("Updates: click Reload on Sonos Stream Fixed 1.6.2 and refresh video tabs.")
    if interactive:
        while True:
            try:
                choice = input("[1] Launch Sonos Stream Fixed 1.6.2  [2] Show desktop shortcut  [Enter] Exit: ").strip()
            except EOFError:
                return
            if not choice:
                return
            if choice == "1":
                subprocess.Popen([folder / "env/Scripts/pythonw.exe", folder / "sonos_stream.pyw"], cwd=folder)
                return
            if choice == "2":
                subprocess.Popen(["explorer.exe", "/select," + str(desktop)])


def install(root, action, interactive=False):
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
        print("Remove Sonos Stream Fixed 1.6.2 from chrome://extensions. Settings remain in %APPDATA%\\SonosStreamFixed160.")
        return
    if action in ("install", "repair"):
        if SOURCE == root:
            raise ValueError("Run install.bat from the extracted download to install or repair.")
        if action == "install" and current and matches_download(root, root / current):
            print("Checking the existing installation...")
            try:
                verify(root / current)
            except (OSError, subprocess.CalledProcessError):
                print("Verification failed. Rebuilding the application environment...")
            else:
                shortcut(root, current)
                print("Already installed. Shortcuts refreshed. No packages installed.")
                return finish(root, current, interactive, changed=False)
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
    finish(root, previous if action == "rollback" else name, interactive)


def main():
    import msvcrt
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "repair", "rollback", "uninstall"), default="install", nargs="?")
    parser.add_argument("--interactive", action="store_true")
    args = parser.parse_args()
    root = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "SonosStreamFixed160"
    root.mkdir(parents=True, exist_ok=True)
    log = root / "setup.log"
    logging.basicConfig(filename=log, encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    print("Installing Sonos Stream Fixed 1.6.2")
    print("Source folder:", SOURCE)
    print("Destination:", root)
    source_app = SOURCE / "sonos_stream.pyw"
    if args.action in ("install", "repair") and 'APP_VERSION = "1.6.2"' not in source_app.read_text(encoding="utf-8"):
        raise ValueError("Source version mismatch. Open install.bat from the SonosStream-1.6.2 folder.")
    print("Setup log:", log)
    logging.info("Starting %s", args.action)
    with (root / "setup.lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        install(root, args.action, args.interactive)
        logging.info("Finished %s", args.action)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        logging.exception("Setup failed")
        message = f"Setup process exited with {exc.returncode}" if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        print(f"Setup failed: {message}", file=sys.stderr)
        raise SystemExit(1)
