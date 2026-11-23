"""
Self-update from GitHub for a NodeHop that runs from a git checkout.

Only safe operations are used: ``git fetch`` and a fast-forward-only pull. Local edits
to tracked files, or local commits the remote does not have, stop the update instead of
being merged or overwritten. No Qt here: the UI calls these from a worker thread.
"""
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import List, Optional

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# check() states
NOT_REPO = "not_repo"          # not running from a git checkout (ZIP download, frozen build)
NO_GIT = "no_git"              # git is not installed / not on PATH
NO_UPSTREAM = "no_upstream"    # branch does not track a remote branch
UP_TO_DATE = "up_to_date"
AVAILABLE = "available"        # remote has new commits and a fast-forward is possible
DIVERGED = "diverged"          # local commits the remote does not have
ERROR = "error"                # network / git failure


class UpdateError(Exception):
    pass


@dataclass
class UpdateStatus:
    state: str
    message: str = ""
    branch: str = ""
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    dirty_files: List[str] = field(default_factory=list)
    commits: List[str] = field(default_factory=list)  # "abc1234 subject", newest first


@dataclass
class UpdateResult:
    old_head: str
    new_head: str
    changed_files: List[str]

    @property
    def requirements_changed(self) -> bool:
        return any(os.path.basename(f) == "requirements.txt" for f in self.changed_files)


def find_git() -> Optional[str]:
    git = shutil.which("git")
    if git:
        return git
    if sys.platform == "win32":
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                     os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                     os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
            cand = os.path.join(base, "Git", "cmd", "git.exe")
            if base and os.path.isfile(cand):
                return cand
    return None


def _run(git: str, *args: str, timeout: float = 30.0, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"      # never hang waiting for a password
    env["GCM_INTERACTIVE"] = "never"
    env["LC_ALL"] = "C"                   # stable, parseable messages
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run([git, *args], cwd=REPO_DIR, env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL, **kwargs)
    except subprocess.TimeoutExpired:
        raise UpdateError(f"git {args[0]} timed out after {int(timeout)} s")
    except OSError as e:
        raise UpdateError(f"Could not run git: {e}")
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise UpdateError(detail or f"git {args[0]} failed (exit code {proc.returncode})")
    return proc


def _is_checkout() -> bool:
    return os.path.exists(os.path.join(REPO_DIR, ".git"))


def _dirty_files(git: str) -> List[str]:
    # Untracked files are ignored: a fast-forward refuses by itself if it would overwrite one
    out = _run(git, "status", "--porcelain", "--untracked-files=no").stdout
    return [line[3:] for line in out.splitlines() if line.strip()]


def check(fetch: bool = True) -> UpdateStatus:
    """Fetches the tracked remote branch and reports whether an update can be applied."""
    if getattr(sys, "frozen", False) or not _is_checkout():
        return UpdateStatus(NOT_REPO, "NodeHop is not running from a git folder, so it cannot "
                                      "update itself. Download the new version from GitHub instead.")
    git = find_git()
    if not git:
        return UpdateStatus(NO_GIT, "Git is not installed (or not on PATH), so NodeHop cannot "
                                    "update itself. Install Git from https://git-scm.com and try again.")
    try:
        branch = _run(git, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        up = _run(git, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False)
        if up.returncode != 0 or not up.stdout.strip():
            return UpdateStatus(NO_UPSTREAM, f"The branch '{branch}' does not track a GitHub branch, "
                                             "so there is nothing to update from.", branch=branch)
        upstream = up.stdout.strip()
        if fetch:
            remote = upstream.split("/", 1)[0]
            _run(git, "fetch", "--quiet", remote, timeout=90)
        counts = _run(git, "rev-list", "--left-right", "--count", "HEAD...@{u}").stdout.split()
        ahead, behind = int(counts[0]), int(counts[1])
        dirty = _dirty_files(git)
        commits = []
        if behind:
            log = _run(git, "log", "--no-merges", "-n", "30", "--format=%h %s", "HEAD..@{u}").stdout
            commits = [c for c in log.splitlines() if c.strip()]
    except UpdateError as e:
        return UpdateStatus(ERROR, f"Could not check GitHub for updates:\n{e}")
    except (ValueError, IndexError) as e:
        return UpdateStatus(ERROR, f"Unexpected answer from git: {e}")

    st = UpdateStatus(UP_TO_DATE, branch=branch, upstream=upstream, ahead=ahead,
                      behind=behind, dirty_files=dirty, commits=commits)
    if behind == 0:
        st.message = "NodeHop is up to date."
    elif ahead:
        st.state = DIVERGED
        st.message = (f"This copy has {ahead} commit(s) that GitHub does not have, and GitHub has "
                      f"{behind} new one(s). Merge them by hand (git pull) so nothing is lost.")
    else:
        st.state = AVAILABLE
        st.message = f"{behind} update(s) available on {upstream}."
    return st


def apply() -> UpdateResult:
    """Fast-forwards the checkout to its upstream. Raises UpdateError when that is not safe."""
    if not _is_checkout():
        raise UpdateError("NodeHop is not running from a git folder.")
    git = find_git()
    if not git:
        raise UpdateError("Git is not installed.")
    dirty = _dirty_files(git)
    if dirty:
        shown = "\n".join(f"  {f}" for f in dirty[:10]) + ("\n  …" if len(dirty) > 10 else "")
        raise UpdateError("These files were changed in this copy and would be affected by the "
                          f"update:\n{shown}\n\nCommit or undo those changes first.")
    old = _run(git, "rev-parse", "HEAD").stdout.strip()
    _run(git, "pull", "--ff-only", "--quiet", timeout=180)
    new = _run(git, "rev-parse", "HEAD").stdout.strip()
    changed = []
    if new != old:
        changed = [f for f in _run(git, "diff", "--name-only", old, new).stdout.splitlines() if f.strip()]
    return UpdateResult(old, new, changed)


def relaunch_args() -> List[str]:
    """Command line that starts this NodeHop again (same interpreter, same arguments)."""
    main_py = os.path.join(REPO_DIR, "main.py")
    return [sys.executable, main_py, *sys.argv[1:]]


def spawn_relaunch() -> None:
    kwargs = {"cwd": REPO_DIR, "close_fds": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(relaunch_args(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, **kwargs)
