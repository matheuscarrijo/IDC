"""Prepare a monthly IDC update from an already fetched origin/main commit."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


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

    template_dir = Path("outputs/report/template-latex")
    assets = [template_dir / "template.tex", template_dir / "logo.png"]
    for asset in assets:
        if not (root / asset).is_file():
            raise FileNotFoundError(root / asset)

    runs_dir = root / "outputs" / "report" / ".idc-runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    worktree = Path(tempfile.mkdtemp(prefix=f"{period}-", dir=runs_dir))
    try:
        git(root, "worktree", "add", "--detach", str(worktree), base)
    except subprocess.CalledProcessError:
        if not any(worktree.iterdir()):
            worktree.rmdir()
        raise

    try:
        (worktree / template_dir).mkdir(parents=True, exist_ok=True)
        for asset in assets:
            shutil.copy2(root / asset, worktree / asset)
        status = git(worktree, "status", "--porcelain=v1", "--untracked-files=all")
        if status:
            raise RuntimeError(f"New worktree is not clean:\n{status}")
    except (OSError, RuntimeError, subprocess.CalledProcessError):
        print(f"Inspect the isolated worktree at {worktree}", file=sys.stderr)
        raise
    return {"status": "ready", "period": period, "base": base, "worktree": str(worktree)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="commit of origin/main from the successful fetch")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="primary checkout")
    args = parser.parse_args()
    today = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    try:
        result = prepare(args.repo, args.base, today)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"IDC preflight failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
