"""The start and build scripts stop when something is wrong, and say what."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tunnel_service import IS_WINDOWS

ROOT = Path(__file__).resolve().parent.parent


def test_one_version_number():
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    for script in ("build.sh", "build_windows.bat"):
        assert version not in (ROOT / script).read_text(encoding="utf-8")


def command(folder, name, body):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


mac_only = pytest.mark.skipif(IS_WINDOWS, reason="macOS scripts")


@mac_only
@pytest.mark.parametrize("there, expected", [
    ({"python3.12": 0}, "python3.12"),
    ({"python3.10": 0, "python3.14": 0}, "python3.14"),
    ({"python3.14": 0, "python3.13": 0}, "python3.13"),
    ({"python3.13": 1, "python3": 0}, "python3"),
])
def test_finds_a_python_that_is_new_enough(tmp_path, there, expected):
    for name, too_old in there.items():
        command(tmp_path / "bin", name, f"exit {too_old}")
    # Only the folder given here, so the Pythons of this computer do not count.
    script = re.sub(r"^PATH=.*$", "", (ROOT / "find_python.sh").read_text(encoding="utf-8"), flags=re.M)
    result = subprocess.run(["/bin/bash", "-c", script], env={"PATH": str(tmp_path / "bin")}, capture_output=True, text=True)
    assert result.stdout.strip() == str(tmp_path / "bin" / expected)


@mac_only
def test_says_so_without_a_usable_python(tmp_path):
    command(tmp_path / "bin", "python3", "exit 1")
    script = re.sub(r"^PATH=.*$", "", (ROOT / "find_python.sh").read_text(encoding="utf-8"), flags=re.M)
    result = subprocess.run(["/bin/bash", "-c", script], env={"PATH": str(tmp_path / "bin")}, capture_output=True, text=True)
    assert result.returncode == 1 and "Python 3.10 or newer" in result.stderr


@mac_only
@pytest.mark.parametrize("breaks, message", [("pip", "Could not install"), ("PyInstaller", "The build failed")])
def test_a_failed_step_stops_the_build(tmp_path, breaks, message):
    for name in ("build.sh", "find_python.sh", "VERSION", "icon.svg", "requirements.txt"):
        shutil.copy(ROOT / name, tmp_path / name)
    (tmp_path / "icon.icns").touch()
    (tmp_path / "dist" / "iPhone Spoofer.app").mkdir(parents=True)
    python = tmp_path / ".venv" / "bin" / "python3"
    command(python.parent, python.name, f'case "$2" in {breaks}) exit 1;; esac')
    result = subprocess.run(["/bin/bash", "build.sh"], cwd=tmp_path, env={"PATH": "/usr/bin:/bin", "PYTHON": str(python)},
                            capture_output=True, text=True, timeout=30)
    assert result.returncode != 0 and message in result.stderr
    assert "Build complete" not in result.stdout


@mac_only
def test_start_says_it_needs_sudo():
    result = subprocess.run(["/bin/bash", str(ROOT / "start.sh")], capture_output=True, text=True, timeout=30)
    assert result.returncode == 1 and "sudo ./start.sh" in result.stderr


@pytest.mark.parametrize("name", ["start.bat", "build_windows.bat"])
def test_windows_scripts_work_in_their_own_folder(name):
    """Started as an administrator or from elsewhere they begin in another folder, and one of them deletes there."""
    lines = [line.strip() for line in (ROOT / name).read_text(encoding="utf-8").splitlines()]
    steps = [line for line in lines if line and not line.startswith("::")]
    assert steps[:3] == ["@echo off", "setlocal", 'cd /d "%~dp0"']
    assert steps[3].startswith("if errorlevel 1")
    made = steps.index("%PYTHON% -m venv .venv")
    assert steps[made + 1].startswith("if errorlevel 1")
