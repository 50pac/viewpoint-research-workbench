"""Start the classroom workbench in the foreground, without a scheduled task."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OFFLINE = "For the offline demo, open DeepCheck.html in the project folder."


def run(root: Path, *args: str) -> None:
    subprocess.run([sys.executable, "-I", *args], cwd=root, check=True)


def bootstrap(root: Path) -> None:
    """Create only an absent environment, then run all installs inside it."""
    env = root / ".venv"
    if not os.path.lexists(env):
        if sys.version_info[:2] != (3, 12):
            raise RuntimeError("Use Python 3.12 or run Setup-DeepCheck.cmd.")
        print("Creating a local Python 3.12 environment in .venv ...", flush=True)
        run(root, "-m", "venv", ".venv")
    python = env / "Scripts" / "python.exe"
    if not python.is_file() or not (env / "pyvenv.cfg").is_file() or env.resolve() != env:
        raise RuntimeError("Existing .venv is incomplete or linked. Extract to a fresh folder.")
    subprocess.run([str(python), "-I", "scripts/setup_course.py", "--local"], cwd=root, check=True)


def ready(root: Path) -> bool:
    """Reuse an exact installation, including the editable copy of this project."""
    package = importlib.util.find_spec("viewpoint_archive")
    if not package or not package.origin or Path(package.origin).resolve() != (
        root / "src" / "viewpoint_archive" / "__init__.py"
    ):
        return False
    for line in (root / "requirements.lock").read_text(encoding="utf-8-sig").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        name, _, expected = line.partition("==")
        try:
            if not expected or importlib.metadata.version(name) != expected:
                return False
        except importlib.metadata.PackageNotFoundError:
            return False
    return True


def model_cli_present(root: Path) -> bool:
    """Use the app's own discovery rules without running either CLI."""
    sys.path.insert(0, str(root / "src"))
    try:
        from viewpoint_archive.provider import resolve_antigravity_executable, resolve_codex_executable

        return bool(resolve_codex_executable() or resolve_antigravity_executable())
    finally:
        sys.path.pop(0)


def launch(root: Path) -> None:
    if (
        sys.version_info[:2] != (3, 12)
        or sys.prefix == sys.base_prefix
        or Path(sys.prefix).resolve() != root / ".venv"
    ):
        raise RuntimeError(
            "Expected an isolated .venv running Python 3.12. No packages were changed. "
            "Keep the current environment and run Setup-DeepCheck.cmd in a fresh copy."
        )
    if not ready(root):
        print("Installing locked dependencies in .venv. Internet access may be required.", flush=True)
        if importlib.util.find_spec("pip") is None:
            run(root, "-m", "ensurepip", "--upgrade")
        pip = (
            "-m", "pip", "--require-virtualenv", "--isolated", "--disable-pip-version-check",
            "--no-input", "install",
        )
        run(root, *pip, "-r", "requirements.lock")
        run(root, *pip, "-e", ".", "--no-deps")
    else:
        print("Reusing the installed project and locked dependencies.")
    if not model_cli_present(root):
        print("No model CLI found. Install Codex CLI and run 'codex login', or set up Antigravity.")
        print("Select the installed model in the workbench before starting a live analysis.")
        print(OFFLINE)
    print("Opening http://127.0.0.1:8501/  Keep this console open. Press Ctrl+C to stop.", flush=True)
    run(
        root, "-m", "streamlit", "run", "app.py", "--server.address", "127.0.0.1",
        "--server.port", "8501", "--server.headless", "false", "--browser.serverAddress",
        "127.0.0.1", "--server.fileWatcherType", "none", "--browser.gatherUsageStats", "false",
    )


def main(root: Path, *, local: bool) -> int:
    try:
        for item in ("requirements.lock", "pyproject.toml", "app.py", "src/viewpoint_archive/__init__.py"):
            if not (root / item).is_file():
                raise RuntimeError(f"Missing {item}. Extract the entire project ZIP before running setup.")
        if local:
            launch(root)
        else:
            bootstrap(root)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    except (OSError, RuntimeError, ImportError, subprocess.CalledProcessError) as exc:
        print(f"Deep Check could not start: {exc}")
        if isinstance(exc, subprocess.CalledProcessError):
            print("Check Python 3.12, package download access, and whether port 8501 is in use.")
        print(OFFLINE)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(ROOT, local=sys.argv[1:] == ["--local"]))
