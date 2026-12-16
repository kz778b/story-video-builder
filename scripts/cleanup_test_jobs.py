"""One-time cleanup of positively-identified test/stub jobs (Task 005).

Only job folders whose job.json carries origin == "stub" (or "test") —
the marker stamped on API-created jobs while stub mode was on — are
candidates. Everything else is kept and reported, including jobs with
owner data (script, voice, prompts, images) and jobs without any marker.
Deletion is per job folder only, never the jobs root, and requires
--confirm; without it this prints a dry-run report.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.settings import jobs_path  # noqa: E402


def find_candidates(base: Path) -> tuple[list[Path], list[Path]]:
    candidates: list[Path] = []
    kept: list[Path] = []
    if not base.is_dir():
        return candidates, kept
    for folder in sorted(base.iterdir()):
        if not folder.is_dir():
            continue
        marker = None
        job_file = folder / "job.json"
        if job_file.is_file():
            try:
                marker = json.loads(job_file.read_text(encoding="utf-8")).get("origin")
            except (OSError, ValueError, UnicodeDecodeError):
                marker = None
        if marker in {"stub", "test"}:
            candidates.append(folder)
        else:
            kept.append(folder)
    return candidates, kept


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm", action="store_true",
                        help="actually delete the identified test jobs (default: report only)")
    parser.add_argument("--jobs-dir", type=Path, default=None,
                        help="override the jobs directory (default: configured jobs path)")
    args = parser.parse_args(argv)
    base = args.jobs_dir or jobs_path()
    candidates, kept = find_candidates(base)
    for folder in candidates:
        print(f"{'DELETE' if args.confirm else 'WOULD DELETE'} test job: {folder.name} ({folder})")
        if args.confirm:
            shutil.rmtree(folder)
    for folder in kept:
        print(f"KEEP (not positively identified as test job): {folder.name}")
    print(f"{len(candidates)} test job(s) {'deleted' if args.confirm else 'found (dry run; pass --confirm to delete)'}, "
          f"{len(kept)} job(s) kept in {base}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
