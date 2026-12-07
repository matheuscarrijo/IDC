"""Prepare a monthly IDC update from an already fetched origin/main commit."""

import argparse
import filecmp
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


RUNS_DIR = Path("outputs/report/.idc-runs")
TEMPLATE_DIR = Path("outputs/report/template-latex")
REPORT_ASSETS = (TEMPLATE_DIR / "template.tex", TEMPLATE_DIR / "logo.png")


def scheduled_period(today: date) -> str | None:
    if today.day >= 27:
        return today.strftime("%Y%m")
    if today.day <= 7:
        return (today.replace(day=1) - timedelta(days=1)).strftime("%Y%m")
    return None


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def prepare(repo: Path, base: str, today: date) -> dict[str, str]:
    root = Path(git(repo, "rev-parse", "--show-toplevel"))
    base = git(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")
    period = scheduled_period(today)
    if period is None:
        return {"status": "outside_schedule", "date": today.isoformat()}

    table = f"data/raw/{period}/{period}_Tabelas_de_estatisticas_monetarias_e_de_credito.xlsx"
    if git(root, "ls-tree", "--name-only", base, "--", table):
        return {"status": "already_published", "period": period, "base": base}

    branch = f"idc-update-{period}"
    if git(root, "branch", "--list", branch) or git(
        root, "ls-remote", "--heads", "origin", f"refs/heads/{branch}"
    ):
        return {"status": "branch_exists", "period": period, "branch": branch}

    for asset in REPORT_ASSETS:
        if not (root / asset).is_file():
            raise FileNotFoundError(root / asset)

    runs_dir = root / RUNS_DIR
    runs_dir.mkdir(parents=True, exist_ok=True)
    worktree = Path(tempfile.mkdtemp(prefix=f"{period}-", dir=runs_dir))
    try:
        git(root, "worktree", "add", "--detach", str(worktree), base)
    except subprocess.CalledProcessError:
        if not any(worktree.iterdir()):
            worktree.rmdir()
        raise

    try:
        (worktree / TEMPLATE_DIR).mkdir(parents=True, exist_ok=True)
        for asset in REPORT_ASSETS:
            shutil.copy2(root / asset, worktree / asset)
        status = git(worktree, "status", "--porcelain=v1", "--untracked-files=all")
        if status:
            raise RuntimeError(f"New worktree is not clean:\n{status}")
    except (OSError, RuntimeError, subprocess.CalledProcessError):
        print(f"Inspect the isolated worktree at {worktree}", file=sys.stderr)
        raise
    return {"status": "ready", "period": period, "base": base, "worktree": str(worktree)}


def discard_unused(repo: Path, base: str, worktree: Path) -> dict[str, str]:
    """Remove the current run's checkout only if it contains no work to retain."""
    root = Path(git(repo, "rev-parse", "--show-toplevel"))
    worktree = worktree.resolve(strict=True)
    if worktree.parent != root / RUNS_DIR or not re.fullmatch(r"[0-9]{6}-.+", worktree.name):
        raise ValueError(f"Not an IDC run directory: {worktree}")
    if Path(git(worktree, "rev-parse", "--show-toplevel")) != worktree:
        raise ValueError(f"Not a worktree root: {worktree}")

    retained = {"status": "retained", "worktree": str(worktree)}
    if git(worktree, "branch", "--show-current") or git(worktree, "rev-parse", "HEAD") != base:
        return retained

    # Plain worktree removal may delete ignored files. Enumerate them explicitly
    # and allow only unchanged copies of the two input assets.
    status = git(
        worktree, "status", "--porcelain=v1", "-z", "--untracked-files=all",
        "--ignored=traditional", "--ignore-submodules=none",
    )
    assets = {f"!! {asset.as_posix()}": asset for asset in REPORT_ASSETS}
    for entry in filter(None, status.split("\0")):
        asset = assets.get(entry)
        if asset is None or (worktree / asset).is_symlink():
            return retained
        if not filecmp.cmp(worktree / asset, root / asset, shallow=False):
            return retained

    git(root, "worktree", "remove", str(worktree))
    return {"status": "discarded", "worktree": str(worktree)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="commit of origin/main from the successful fetch")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="primary checkout")
    parser.add_argument("--discard-unused", type=Path, help="remove the unused worktree after a 404")
    args = parser.parse_args()
    try:
        if args.discard_unused is None:
            today = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
            result = prepare(args.repo, args.base, today)
        else:
            result = discard_unused(args.repo, args.base, args.discard_unused)
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as error:
        print(f"IDC preflight failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
