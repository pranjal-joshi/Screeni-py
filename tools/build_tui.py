"""Package the momentum terminal so that it runs without Python: dist/screenipy-tui-<version>-<system>-<cpu>.

    uv sync --frozen --only-group tui-build
    uv run --no-sync python tools/build_tui.py

PyInstaller cannot cross-compile, so run it on each system. GitHub Actions does that for releases.
"""
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYSTEMS = {"Darwin": "macos", "Windows": "windows", "Linux": "linux"}
CPUS = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def main() -> None:
    version = re.search(r'^VERSION = "(.+)"', (ROOT / "src/classes/Changelog.py").read_text(encoding="utf-8"), re.M)[1]
    system, cpu = SYSTEMS[platform.system()], CPUS[platform.machine().lower()]
    work, dist = ROOT / "build" / "tui", ROOT / "dist"
    work.mkdir(parents=True, exist_ok=True)
    entry = work / "screenipy_tui.py"
    entry.write_text("from tui.app import main\nmain()\n")
    subprocess.run([sys.executable, "-m", "PyInstaller", str(entry), "--noconfirm", "--clean", "--onedir", "--console",
                    "--name", "screenipy-tui", "--paths", str(ROOT / "src"),
                    "--add-data", f"{ROOT / 'src/tui/app.tcss'}:tui", "--collect-submodules", "textual.widgets",
                    "--collect-data", "yfinance", "--collect-data", "tzdata",
                    "--distpath", str(dist), "--workpath", str(work), "--specpath", str(work)], check=True)
    folder = dist / "screenipy-tui"
    shutil.copy(ROOT / "LICENSE", folder / "LICENSE.txt")
    program = folder / ("screenipy-tui.exe" if system == "windows" else "screenipy-tui")
    subprocess.run([str(program), "--self-test"], check=True, timeout=300)
    # tar keeps the executable flags and links that macOS and Linux need
    archive = shutil.make_archive(str(dist / f"screenipy-tui-{version}-{system}-{cpu}"),
                                  "zip" if system == "windows" else "gztar", dist, "screenipy-tui")
    print(f"{archive} ({Path(archive).stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
