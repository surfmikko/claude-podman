"""Shared by agent-test and agent-lint: run context, log, output rules.

Importing does no work; a caller creates a Context(tool, root) and calls
setup(). Output rules (doc/agent-test.md): the agent sees a short verdict
and the relevant lines only, everything goes to the log under
.claude-data/var/log/.
"""
import ast
import atexit
import fcntl
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

MAX_WIDTH = 200  # longest line shown to the agent; the log keeps all
MAX_LINES = 50  # most output lines shown with a verdict
KEEP_DAYS = 1  # logs and coverage folders older than this are deleted

STOP = ("Stop. Do not retry, widen the scope or raise the limit.\n"
        "Report this to the caller (user or manager agent) and mark the "
        "task `[~]`.")

VERDICT = {1: "FAILED", 2: "PROVISIONING FAILED"}

TIMEOUT_HINT = ("A test that timed out has failed. Fix it only if your own "
                "change made it slow or hang.\nOtherwise, or if the fix "
                "needs a bigger change to the tests, stop and ask the user "
                "first.\nDo not raise the limit.")

# Lines the agent does not need: pip progress, passing tests, banners,
# coverage tables.
NOISE = re.compile(
    r"^\s*(Collecting |Downloading |Using cached |Requirement already satisfied"
    r"|Installing collected packages|Successfully installed )"
    r"|^\s*━{3,}"
    r"| PASSED( |$)"
    r"|^=+ .*(test session starts|passed in).*=+$"
    r"|^(platform |rootdir:|plugins:|cachedir:|collected )"
    r"|^(Name +Stmts|TOTAL |-{10,}$)")


def describe(cmd):
    """The command for messages; a multi-line argument (a script) is cut."""
    return shlex.join(a.split("\n")[0] + "…" if "\n" in a else a
                      for a in cmd)


class Context:
    def __init__(self, tool, root, timeout=300):
        self.tool = tool
        self.root = Path(root)
        self.timeout = timeout
        self.data = self.root / ".claude-data"
        self.venv = self.data / "opt" / "venv"
        stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        self.log = self.data / "var" / "log" / f"agent-{tool}-{stamp}.log"
        self.env = dict(os.environ)  # what every command runs with
        self.last = 0  # where the last command's output starts in the log

    def setup(self):
        """Create the data directories and delete day-old logs."""
        self.log.parent.mkdir(parents=True, exist_ok=True)
        (self.data / "opt").mkdir(exist_ok=True)
        (self.data / ".gitignore").write_text("*\n")
        old = [*self.log.parent.glob("agent-test-*"),
               *self.log.parent.glob("agent-lint-*"),
               *(self.data / "var" / "coverage").glob("*")]
        for path in old:
            try:  # a parallel run may delete it first
                if time.time() - path.stat().st_mtime > KEEP_DAYS * 86400:
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
            except FileNotFoundError:
                pass

    def say(self, text):
        """Print to the agent, cutting every line to MAX_WIDTH characters."""
        for line in text.split("\n"):
            print(line if len(line) <= MAX_WIDTH
                  else line[:MAX_WIDTH - 1] + "…")

    def last_output(self, count):
        """The last `count` relevant lines of the last command's output.

        Blank, noise and repeated lines are dropped.
        """
        text = self.log.read_bytes()[self.last:].decode(errors="replace")
        seen, lines = set(), []
        for line in text.splitlines():
            if line.strip() and not NOISE.search(line) and line not in seen:
                seen.add(line)
                lines.append(line)
        return lines[-count:]

    def log_name(self):
        """The log path, relative to the root when it is inside."""
        if self.log.is_relative_to(self.root):
            return self.log.relative_to(self.root)
        return self.log

    def die(self, code, message, verdict=None, hint=None):
        self.say(f"agent-{self.tool}: {verdict or VERDICT[code]}: {message}")
        if code in (1, 2) and self.log.exists():  # what the command said
            lines = self.last_output(MAX_LINES)
            if lines:
                self.say("\n".join(lines))
        if self.log.exists():
            self.say(f"log: {self.log_name()}")
        if code == 2:
            self.say(STOP)
        if hint:
            self.say(hint)
        sys.exit(code)

    def run(self, cmd, fail=1, ok=(0,), verdict=None, stderr_log=None):
        """Run cmd with the time limit. Exit with `fail` if it fails.

        `ok` lists the exit codes that count as success; `verdict` replaces
        the default one in the failure message. With `stderr_log` (a path)
        stderr goes there, so the log holds stdout only.
        """
        text = describe(cmd)
        err = stderr_log.open("a") if stderr_log else None
        with self.log.open("a") as log:
            log.write(f"\n$ {text}\n")
            log.flush()
            self.last = log.tell()
            try:
                proc = subprocess.Popen(
                    cmd, cwd=self.root, env=self.env, stdout=log,
                    stderr=err or subprocess.STDOUT, start_new_session=True)
            except OSError as error:
                self.die(fail, f"{text} (cannot run: {error})", verdict=verdict)
            finally:
                if err:
                    err.close()
            try:
                code = proc.wait(self.timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                except ProcessLookupError:  # it exited meanwhile
                    pass
                self.die(fail,
                         f"{text} (timed out after {self.timeout}s)",
                         verdict=verdict,
                         hint=TIMEOUT_HINT if fail == 1 else None)
        if code not in ok:
            self.die(fail, f"{text} (command exited {code})", verdict=verdict)
        return code

    def provision_once(self, inputs, build, stamp=".provisioned"):
        """Call build() unless the venv is newer than all the input files.

        This module is an input too. The lock makes parallel agents wait
        instead of building twice.
        """
        stamp = self.venv / stamp
        inputs = [*inputs, Path(__file__)]
        with (self.data / "opt" / "provision.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if stamp.exists() and all(
                    stamp.stat().st_mtime >= f.stat().st_mtime
                    for f in inputs):
                return
            build()
            stamp.touch()

    def use_venv(self):
        self.env["VIRTUAL_ENV"] = str(self.venv)
        self.env["PATH"] = f"{self.venv / 'bin'}:{self.env['PATH']}"


# -- git+ssh requirements -> local clones in repos/ -----------------------

REWRITE_GLOBS = ("Makefile", "makefile", "requirements*.txt", "setup.cfg",
                 "pyproject.toml")
GIT_SSH = re.compile(
    r"(?P<at>@\s*)?git\+ssh://(?P<url>[^\s'\"#,;)]+)(?:#[^\s'\"]*)?")
LOCK = None  # held while files are rewritten, so runs do not overlap


def repo_name(url):
    """group/name.git@ref in git@host/group/name.git@ref -> name"""
    path = url.split("/", 1)[1] if "/" in url else ""
    path = path.rsplit("@", 1)[0].rstrip("/")
    return path.rsplit("/", 1)[-1].removesuffix(".git")


def restore_files(ctx):
    for saved in (ctx.data / "var" / "backup").glob("*"):
        shutil.copy2(saved, ctx.root / saved.name)  # copy2 keeps the mtime
        saved.unlink()


def localize_git_ssh(ctx):
    """Point git+ssh requirements at repos/<name> until the run ends."""
    global LOCK
    repos = ctx.root / "repos"
    backup = ctx.data / "var" / "backup"
    backup.mkdir(parents=True, exist_ok=True)
    LOCK = (ctx.data / "opt" / "rewrite.lock").open("w")
    fcntl.flock(LOCK, fcntl.LOCK_EX)
    restore_files(ctx)  # a killed earlier run left these
    missing, changes = set(), {}

    def local(match):
        name = repo_name(match["url"])
        if not (repos / name).is_dir():
            missing.add(name)
        path = repos / name
        return f"{match['at']}file://{path}" if match["at"] else str(path)

    for pattern in REWRITE_GLOBS:
        for path in ctx.root.glob(pattern):
            old = path.read_text(errors="replace")
            new = GIT_SSH.sub(local, old)
            # Makefile and makefile are one file on a case-insensitive
            # filesystem; backing it up twice would save the rewrite.
            if new != old and not any(path.samefile(p) for p in changes):
                changes[path] = new
    if missing:
        ctx.die(2, "git+ssh requirements need local clones, missing: "
                   + ", ".join(f"repos/{n}" for n in sorted(missing)))
    if not changes:
        LOCK.close()
        return
    atexit.register(restore_files, ctx)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    for path, new in changes.items():
        stat = path.stat()
        shutil.copy2(path, backup / path.name)
        path.write_text(new)
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


# -- git: changed lines and measured source ---------------------------------

HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")


def git(root, *args):
    """Stdout of `git <args>` in root. RuntimeError without git or a repo."""
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotePath=false", *args], cwd=root,
            capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as error:
        raise RuntimeError(f"cannot run git: {error}")
    if proc.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {proc.stderr.strip()}")
    return proc.stdout


def tree_files(root):
    """Tree files: tracked and untracked, not ignored."""
    out = git(root, "ls-files", "-z", "--cached", "--others",
              "--exclude-standard")
    return sorted({p for p in out.split("\0") if p
                   and (Path(root) / p).is_file()})


def diff_path(text):
    """The path of a `+++ b/<path>` line; git quotes odd names."""
    if text.startswith('"'):
        return ast.literal_eval(text)[2:]
    return text.removesuffix("\t")[2:]


def changed_lines(root):
    """New-side changed line numbers per tree file, {path: {line, ...}}."""
    root = Path(root)
    git(root, "rev-parse", "--git-dir")  # RuntimeError without git or repo
    try:
        git(root, "rev-parse", "--verify", "-q", "HEAD")
        have_head = True
    except RuntimeError:
        have_head = False
    if not have_head:  # no commits: every tree file is new
        return {p: set(range(1, len((root / p).read_bytes().splitlines()) + 1))
                for p in tree_files(root)}
    changed = {}
    path = None
    header = False  # inside a file header, where ---/+++ are not content
    after_minus = False
    for line in git(root, "diff", "HEAD", "-U0", "-M", "--no-color",
                    "--no-ext-diff", "--src-prefix=a/",
                    "--dst-prefix=b/").split("\n"):
        if line.startswith("diff --git "):
            header, after_minus = True, False
        elif header and line.startswith("--- "):
            after_minus = True
        elif header and after_minus and line.startswith("+++ "):
            path = None if line == "+++ /dev/null" else diff_path(line[4:])
            header = after_minus = False
        elif path and (hunk := HUNK.match(line)):
            start, count = int(hunk[1]), int(hunk[2] or 1)
            changed.setdefault(path, set()).update(
                range(start, start + count))
    tracked = set(git(root, "ls-files", "-z").split("\0"))
    for path in tree_files(root):
        if path not in tracked:
            size = len((root / path).read_bytes().splitlines())
            changed[path] = set(range(1, size + 1))
    return changed


def measured_files(root):
    """Sorted tree .py files minus tests/ and repos/."""
    return [p for p in tree_files(root) if p.endswith(".py")
            and p.split("/")[0] not in ("tests", "repos")]


def measured_source(root):
    """Coverage source: top-level dirs plus root-level module names."""
    source = set()
    for path in measured_files(root):
        top, _, rest = path.partition("/")
        source.add(top if rest else top.removesuffix(".py"))
    return sorted(source)


# -- shared by the dispatcher and the tools ---------------------------------

def check_repo_root(ctx):
    """Exit 2 when run from a subdirectory of a checkout (wrong root)."""
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                             cwd=ctx.root, capture_output=True, text=True,
                             check=False)
    except FileNotFoundError:  # no git: nothing to compare against
        return
    git_root = Path(top.stdout.strip()).resolve()
    if top.returncode == 0 and git_root != ctx.root.resolve():
        ctx.die(2, f"run from the repo root {top.stdout.strip()}, "
                   f"not {ctx.root}.", verdict="WRONG DIRECTORY")


def find_makefile(ctx):
    """The override Makefile, else the repo's, else None."""
    return next((p for d in (ctx.data / "test", ctx.root)
                 for p in map(d.joinpath, ("Makefile", "makefile"))
                 if p.is_file()), None)


def make_target(makefile, name):
    text = makefile.read_text(errors="replace") if makefile else ""
    return re.search(rf"^{name}\s*:(?!=)", text, re.M)


def passed(ctx, tool="agent-test"):
    ctx.say(f"{tool}: PASSED")
    ctx.say("\n".join(ctx.last_output(3)))
    ctx.say(f"log: {ctx.log_name()}")
