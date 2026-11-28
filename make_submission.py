"""Run: python make_submission.py

Creates submission/chaos_lab_<date>.zip with your project files, WITHOUT:
  - the virtual environment (.venv), caches and editor settings
  - your .env file (it contains your API key)
  - SQLite databases (they are your local history)
Before zipping it scans the files and REFUSES to create the zip if anything that looks like an
API key is found. Screenshots, reports and docs are included."""

import os
import re
import sys
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent

EXCLUDE_DIRS = {".venv", "venv", "__pycache__", ".pytest_cache", ".git", "submission", ".idea", ".vscode"}
EXCLUDE_NAMES = {".env"}
EXCLUDE_SUFFIXES = (".pyc", ".db", ".db-wal", ".db-shm", ".zip")

# Real Anthropic keys start with sk-ant- followed by a long random string.
KEY_PATTERN = re.compile(r"sk-ant-[A-Za-z0-9_\-]{40,}")
MAX_SCAN_BYTES = 5_000_000


def iter_files(root):
    """Every file that belongs in the submission, in a stable order."""
    root = Path(root)
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS)
        for name in sorted(files):
            if name in EXCLUDE_NAMES or name.endswith(EXCLUDE_SUFFIXES):
                continue
            yield Path(folder) / name


def find_secrets(files):
    """(path, line number) of every line that looks like an API key."""
    hits = []
    for path in files:
        try:
            if path.stat().st_size > MAX_SCAN_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if KEY_PATTERN.search(line):
                hits.append((path, number))
    return hits


def build_zip(root, out_path, files=None):
    """Write the zip. Returns the number of files added."""
    root = Path(root)
    files = list(files) if files is not None else list(iter_files(root))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, arcname=f"{root.name}/{path.relative_to(root).as_posix()}")
    return len(files)


def main(root=ROOT):
    root = Path(root)
    files = list(iter_files(root))
    hits = find_secrets(files)
    if hits:
        print("STOP: something that looks like an API key was found. No zip was created.\n")
        for path, number in hits:
            print(f"  {path.relative_to(root)} (line {number})")
        print("\nRemove the key from those files (keys belong only in .env), then run this again.")
        return 1

    out = root / "submission" / f"chaos_lab_{date.today().isoformat()}.zip"
    count = build_zip(root, out, files)
    megabytes = out.stat().st_size / 1_000_000
    print(f"Created {out}")
    print(f"{count} files, {megabytes:.1f} MB")
    print("\nNot included on purpose: .venv, .env (your API key), databases, caches.")
    print("Next: unzip it into a NEW folder and run the fresh-install test from docs/FINAL_CHECKLIST.md.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
