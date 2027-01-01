"""Update the detached live checkout from origin/main, with one recorded rollback point."""
import http.client
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from . import config, jobs, release, selfupdate_recover, store
from .store import FactoryError

REPO = Path(__file__).resolve().parent.parent
STATE = "self-update.json"
LOCK = "self-update.lock"
RECOVER = "self-update-recover.py"
MAIN = "refs/remotes/origin/main"
SERVE_PORT, DISPATCH_PORT = 3045, 3048


def _command(repo, argv, action, env=None, timeout=120, allowed=(0,)):
    try:
        proc = subprocess.run(argv, cwd=repo, env=env, capture_output=True, text=True, errors="replace",
                              stdin=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise FactoryError(f"{action} failed: {e}") from e
    if proc.returncode not in allowed:
        lines = (proc.stderr.strip() or proc.stdout.strip()).splitlines()
        detail = " | ".join(lines if len(lines) < 5 else [lines[0], *lines[-3:]])  # git names the file first
        detail = re.sub(r"://[^/\s@]+@", "://", detail)  # a remote URL may hold a token
        raise FactoryError(f"{action} failed (exit {proc.returncode}): {detail}")
    return proc


def _git(repo, *args, env=None, allowed=(0,)):
    return _command(repo, ["git", "-c", "core.hooksPath=/dev/null", *args], f"git {args[0]}", env, allowed=allowed)


def _repo():
    if REPO != Path(store.LIVE_PATH).resolve():
        raise FactoryError("self-update runs from ~/factory-live; use ~/factory-live/bin/factory")
    if Path(_git(REPO, "rev-parse", "--show-toplevel").stdout.strip()).resolve() != REPO:
        raise FactoryError("~/factory-live must be the root of its own Git checkout")
    if not store.is_primary():
        raise FactoryError("self-update uses the machine, not one instance; run it on the machine's factory home")
    return REPO


def _state():
    state = store.read(STATE, {})
    if not isinstance(state, dict):
        raise FactoryError(f"{STATE} must be a JSON object; fix or restore it")
    return state


@contextmanager
def _locked():
    repo = _repo()
    git_dir = Path(_git(repo, "rev-parse", "--absolute-git-dir").stdout.strip())
    with store.lock(git_dir / LOCK, wait=False) as acquired:
        if not acquired:
            raise FactoryError("a self-update command is already running")
        yield repo, _state()


def _head(repo):
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _summary(repo, state):
    current = _head(repo)
    newest = _git(repo, "rev-parse", "--verify", "--quiet", MAIN, allowed=(0, 1)).stdout.strip() or None
    behind = int(_git(repo, "rev-list", "--count", f"{current}..{newest}").stdout) if newest else None
    return {"current": current, "newest": newest, "behind": behind, "last": state.get("last"),
            "pending": state.get("pending")}


def status():
    return _summary(_repo(), _state())


def _fetch(repo):
    _git(repo, "fetch", "--no-tags", "--no-recurse-submodules", "origin", f"+refs/heads/main:{MAIN}")


def _close_cards(keep=None):
    for item in store.inbox()["items"]:
        if item.get("self_update_head") and item["self_update_head"] != keep:
            store.close_item(item["id"], superseded=True)


def _file(kind, title, short, context, option, extra=None):
    """File one inbox item while holding store.lock(). The page only draws an item that sits on a visible project."""
    home, products = config.get("supervisor.project"), store.products()
    projects = sorted((p for p in store.projects() if not p.get("closedAt")), key=lambda p: p["id"] != home)
    anchor = next((p["id"] for p in projects if p.get("product") in products and not store.why_hidden(p)), None)
    if anchor is None:
        print(f"factory: self-update: no open project to file {title!r} on", file=sys.stderr)
        return None
    return store.insert_ask_item(anchor, kind, title, short, store.strip_links(context), [["a", option]], "a", "",
                                 "self-update", None, extra=extra)


def _alert(title, detail, option):
    """File an urgent item. A damaged state file or a closed stderr must not undo an update or hide its error."""
    try:
        with store.lock():
            _file("urgent", title, "Self-update", detail, option)
    except Exception as e:
        with suppress(OSError, ValueError):
            print(f"factory: self-update: could not file {title!r}: {e}", file=sys.stderr)


def _check(repo, state):
    _fetch(repo)
    result = _summary(repo, state)
    head = result["newest"]
    commits = _git(repo, "log", "--format=%h %s", f"{result['current']}..{head}").stdout.splitlines()
    with store.lock():
        _close_cards(head if commits else None)
        seen = state.setdefault("notified", [])
        if commits and head not in seen:
            box = store.inbox()
            if any(item.get("self_update_head") == head for item in box["items"] + box["resolved"]) or _file(
                    "action", f"Factory update available ({head[:12]})", f"{len(commits)} commit{'s' * (len(commits) != 1)} behind origin/main",
                    "\n".join(commits[:30]) + f"\n\nTo install: factory self-update install --sha {head}",
                    "Acknowledge", {"self_update_head": head}):
                seen.append(head)
                store.write(STATE, state)
    return dict(result, commits=commits)


def check():
    with _locked() as (repo, state):
        return _check(repo, state)


def _detached(repo):
    if _git(repo, "symbolic-ref", "-q", "HEAD", allowed=(0, 1)).returncode == 0:
        raise FactoryError("the live checkout must have a detached HEAD")
    return _head(repo)


def _dirty(repo, untracked="all"):
    return bool(_git(repo, "--no-optional-locks", "status", "--porcelain", f"--untracked-files={untracked}").stdout)


def _clean_detached(repo):
    head = _detached(repo)
    if _dirty(repo):
        raise FactoryError("the live checkout is dirty; inspect git status before updating")
    return head


def _release_idle(repo, head):
    """No Factory release is running or has moved live from `head`. Only store.lock() keeps that true."""
    data = release.release()
    last = next((e["event"] for e in reversed(data["journal"]) if e.get("product") == "factory"
                 and e.get("event") in ("started", *release.CUT_FINISHED)), None)
    today = datetime.now(release.TUNIS).date()
    if last == "started" or release._has_release_in_flight(data["journal"], today, data["verdicts"], "factory"):
        raise FactoryError("a Factory release is in flight; see factory release status factory")
    if _head(repo) != head:
        raise FactoryError("live HEAD has changed; inspect git log before you run self-update again")


def _ancestor(repo, old, new):
    return _git(repo, "merge-base", "--is-ancestor", old, new, allowed=(0, 1)).returncode == 0


def _github_repo(repo):
    url = _git(repo, "remote", "get-url", "origin").stdout.strip()
    match = re.fullmatch(r"(?:(?:https?|ssh)://(?:[^/@]+@)?github\.com(?::\d+)?/|(?:[^/@]+@)?github\.com:)"
                         r"([\w.-]+/[\w.-]+?)(?:\.git)?/?", url, re.IGNORECASE)
    if not match:  # the URL may hold a token: keep it out of the message
        raise FactoryError("origin is not a github.com repository, so its CI cannot be checked; "
                           "--skip-ci installs without the check")
    return match.group(1)


def _ci_green(repo, target):
    """tests.yml must have passed on this commit's push to main. Another check can be green before it
    starts, a PR run tests a merge of the PR, and any workflow file can be named "tests"."""
    name = _github_repo(repo)
    found = release.sources.gh_json(
        "api", f"repos/{name}/actions/workflows/tests.yml/runs?head_sha={target}&event=push&branch=main")
    latest = max(found["workflow_runs"], key=lambda run: run["id"], default=None)
    return (latest is not None and latest["status"] == "completed" and latest["conclusion"] == "success"
            and release.ci_green({"repo": name}, target, require_checks=True))


def _checkout(repo, sha, env=None):
    _git(repo, "checkout", "--detach", "--no-overwrite-ignore", sha, env=env)


def _nothing_in_the_way(repo, commit):
    """Git refuses most of these too, but only after `pending` is recorded, when recovery would move them away."""
    try:
        found = selfupdate_recover.in_the_way(repo, commit)
    except RuntimeError as e:
        raise FactoryError(str(e)) from e
    if found:
        raise FactoryError(f"{', '.join(found[:5])} in the live checkout would be overwritten; move it away first")


def _factory(repo, *args, env=None):
    return _command(repo, [sys.executable, "bin/factory", *args], "factory " + " ".join(args), env).stdout


def _stage(repo, sha):
    with tempfile.TemporaryDirectory(prefix="factory-self-update-") as temp:
        stage, home = Path(temp, "checkout"), Path(temp, "home")
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "TZ") or k.startswith("LC_")}
        env.update(HOME=str(home), FACTORY_HOME=str(home / ".factory"), GIT_CONFIG_NOSYSTEM="1")
        fmt = _git(repo, "rev-parse", "--show-object-format").stdout.strip()
        _git(temp, "init", "--template=", f"--object-format={fmt}", str(stage), env=env)
        _git(stage, "fetch", "--no-tags", "--no-recurse-submodules", str(repo), sha, env=env)
        _checkout(stage, sha, env)
        _command(stage, [sys.executable, "-m", "compileall", "-q", "factory"], "staged compileall", env)
        _factory(stage, "build", env=env)
        # The new checkout's own CLI recovers an interrupted install, and --help never loads the handler.
        _factory(stage, "self-update", "rollback", "--help", env=env)
        _command(stage, [sys.executable, "-c", "from factory import selfupdate; selfupdate.rollback"],
                 "staged rollback check", env)


def _listener(repo, port, args):
    """The pid of this checkout's Factory server on `port`, or None when the port is free."""
    # A process on every address takes the port too: ss shows 0.0.0.0, or * when IPv6 is included.
    # So does one bound to a network device, which ss adds to the address: 0.0.0.0%eth0.
    taken = {f"{host}:{port}" for host in ("127.0.0.1", "0.0.0.0", "*", "[::ffff:127.0.0.1]", "[::ffff:0.0.0.0]")}
    until = time.monotonic() + 2
    while True:
        out = _command(repo, ["ss", "-H", "-ltnp", f"sport = :{port}"], f"inspect port {port}", timeout=5).stdout
        lines = [line for line in out.splitlines() if re.sub("%[^:]+", "", line.split()[3]) in taken]
        if not lines:
            return None
        pids = set(re.findall(r"\bpid=(\d+)", "\n".join(lines)))
        if len(pids) == 1:
            pid = int(pids.pop())
            proc = Path(f"/proc/{pid}")
            with suppress(OSError):  # it exited after ss saw it
                cwd = (proc / "cwd").resolve(strict=True)
                cmd = os.fsdecode((proc / "cmdline").read_bytes()).rstrip("\0").split("\0")
                if len(cmd) >= 3 and (cwd / cmd[1]).resolve() == repo / "bin/factory" and cmd[2:2 + len(args)] == args:
                    return pid
        # a server that is exiting loses its pid and command line just before its port: look again first
        if time.monotonic() >= until:
            raise FactoryError(f"port {port} is held by an unidentified process; inspect ss -ltnp")
        time.sleep(0.05)


def _wait(test, seconds, error):
    until = time.monotonic() + seconds
    while not test():
        if time.monotonic() >= until:
            raise FactoryError(error)
        time.sleep(0.2)


def _stop(repo, port, args):
    pid = _listener(repo, port, args)
    if pid is not None:
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
        _wait(lambda: _listener(repo, port, args) != pid, 10, f"Factory on port {port} did not stop")
    return pid


def _healthy(repo, port, args, old, method, path, status):
    pid = _listener(repo, port, args)
    if pid is None or pid == old:
        return False
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=b"" if method == "POST" else None)
        with conn.getresponse() as response:
            if response.status != status:
                return False
            response.read()
        return _listener(repo, port, args) == pid
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _start_dispatch(repo, env):
    plain = ["setsid", "-f", "nohup", sys.executable, "bin/factory", "dispatch", "serve", "--port", str(DISPATCH_PORT)]
    starts = [plain]
    # its own scope when run from an agent session, or it stops with that session (see deploy/watchdog.sh)
    cgroup = Path("/proc/self/cgroup")
    if cgroup.exists() and f"/user@{os.getuid()}.service/" in cgroup.read_text():
        env = {"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}", **env}
        starts.insert(0, ["systemd-run", "--user", "--scope", "--collect", "--quiet", *plain])
    with open(store.path("dispatch.log"), "ab") as log:
        for argv in starts:
            with suppress(OSError, subprocess.TimeoutExpired):
                if subprocess.run(argv, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                  timeout=10).returncode == 0:
                    return


def _activate(repo, dispatch):
    with tempfile.TemporaryDirectory(prefix="factory-bytecode-") as cache:
        env = dict(os.environ, FACTORY_HOME=store.home(), FACTORY_REPO=str(repo), FACTORY_PORT=str(SERVE_PORT))
        # only the one-shot commands: the servers started below must not keep a deleted cache folder
        build_env = dict(env, PYTHONPYCACHEPREFIX=cache, PYTHONDONTWRITEBYTECODE="1")
        _wait(lambda: json.loads(_factory(repo, "build", "--json", env=build_env))["written"], 120,
              "live build did not write the dashboard")
        old = _stop(repo, SERVE_PORT, ["serve"])
        _command(repo, ["bash", "deploy/watchdog.sh"], "dashboard watchdog", env, timeout=30)
        with store.bind(store.root()):
            path = "/?" + urlencode({"k": store.key()})
        _wait(lambda: _healthy(repo, SERVE_PORT, ["serve"], old, "GET", path, 200), 30,
              "the restarted Factory dashboard did not answer HTTP 200")
        if dispatch or _listener(repo, DISPATCH_PORT, ["dispatch", "serve"]):
            old = _stop(repo, DISPATCH_PORT, ["dispatch", "serve"])
            if _listener(repo, DISPATCH_PORT, ["dispatch", "serve"]) is None:
                _start_dispatch(repo, env)
            _wait(lambda: _healthy(repo, DISPATCH_PORT, ["dispatch", "serve"], old, "POST", "/dispatch", 413),
                  30, "the restarted Factory dispatch route did not answer")
        try:
            _factory(repo, "cron", "sync", env=build_env)
        except FactoryError as e:  # like a release: the new code is up, so this alerts and does not undo it
            with suppress(OSError, ValueError):
                print(f"factory: self-update: {e}", file=sys.stderr)
            _alert("Factory self-update: cron sync failed", str(e), "Investigate the failed sync")


def _result(state, result, detail):
    state["last"] = {"result": result, "detail": detail, "at": store.now_iso()}
    store.write(STATE, state)


def _save_recover():
    """A checkout cut short can leave `factory` unable to start, so recovery must not need the checkout's files.
    The version that changes the checkout saves its own copy: the last install was run by an older one."""
    store.write_text(RECOVER, Path(selfupdate_recover.__file__).read_text(encoding="utf-8"))


def _sync():
    """Put the recovery files on disk before the checkout changes, so that a power cut cannot lose only them."""
    for path in (store.path(STATE), store.path(RECOVER), store.home()):
        with suppress(FileNotFoundError):
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)


def _block_auto(state, sha):
    failed = state.setdefault("failed", [])
    if sha not in failed:
        failed.append(sha)


def _restore(repo, state, move):
    current = _detached(repo)
    if current not in (move["previous"], move["target"]):
        raise FactoryError("live HEAD has changed since self-update; inspect git log and save any work in the live "
                           f"checkout, run git -C {shlex.quote(str(repo))} checkout --detach --no-overwrite-ignore "
                           f"{move['previous']}, then roll back again")
    try:
        selfupdate_recover.set_aside(repo, store.home(), move["previous"], strict=True)
        if _dirty(repo, untracked="no"):  # a checkout was cut short; finishing it could fail the same way again
            _git(repo, "checkout", "--force", "--detach", move["previous"])
        elif current != move["previous"]:  # not forced: Git usually refuses to overwrite what appeared after the search
            _checkout(repo, move["previous"])
        selfupdate_recover.set_aside(repo, store.home(), move["target"])
    except RuntimeError as e:
        raise FactoryError(str(e)) from e
    _activate(repo, move["dispatch"])
    state.pop("pending", None)


def _dispatch_back():
    return "; ".join(f"factory dispatch back {job}" for job in sorted(jobs.moved()))


def _moved_note():
    """Every job the config names, also one the interrupted release retired: the version this goes back to
    may still know it. `rollback` itself uses `_dispatch_back`, whose commands this version accepts."""
    try:
        jobs.moved()  # refuses a value that is not a list of names
        commands = "; ".join(f"factory dispatch back {shlex.quote(job)}" for job in sorted(set(config.get("dispatch.moved") or [])))
    except Exception as e:
        return f". Could not list the moved dispatch jobs: {e}"
    return f". Move dispatch jobs back to cron: {commands}" if commands else ""


def _not_interrupted(state):
    if state.get("pending"):
        raise FactoryError("an interrupted self-update needs recovery; run factory self-update rollback")


def _install(repo, state, sha=None, auto=False, skip_ci=False):
    _not_interrupted(state)
    previous = _clean_detached(repo)
    _release_idle(repo, previous)
    if not auto:  # run already fetched under the same lock
        _fetch(repo)
    main = _git(repo, "rev-parse", MAIN).stdout.strip()
    if sha is not None and (not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha)
                            or _git(repo, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}",
                                    allowed=(0, 1)).stdout.strip() != sha or not _ancestor(repo, sha, main)):
        raise FactoryError("--sha must be a full commit SHA on origin/main")
    target = sha or main
    if previous == target:
        return _summary(repo, state)
    if not _ancestor(repo, previous, target):
        raise FactoryError("live HEAD is not an ancestor of the target; inspect local commits before updating")
    if not skip_ci and not _ci_green(repo, target):
        if auto:
            return dict(_summary(repo, state), skipped=f"CI is red, unfinished or missing on {target}; the next run checks again")
        raise FactoryError(f"CI is red, unfinished or missing on {target}; --skip-ci installs it anyway")
    try:
        _stage(repo, target)
    except FactoryError as e:
        _block_auto(state, target)
        _result(state, "failed", str(e))
        raise
    if _clean_detached(repo) != previous:
        raise FactoryError("live HEAD changed during staging; run self-update again to recheck it")
    _nothing_in_the_way(repo, target)
    _listener(repo, SERVE_PORT, ["serve"])  # raises now, before `pending`, if it could not restart the dashboard
    move = {"previous": previous, "target": target,
            "dispatch": bool(_listener(repo, DISPATCH_PORT, ["dispatch", "serve"]))}
    _save_recover()
    with store.lock():
        _release_idle(repo, previous)
        if auto and config.get("self_update.auto", False) is not True:
            return _summary(repo, state)
        state["pending"] = move
        _result(state, "installing", f"Installing {target} from {previous}")
    try:
        _sync()
        _checkout(repo, target)
        _activate(repo, move["dispatch"])
    except Exception as e:
        detail = f"Update to {target} failed: {e}"
        _block_auto(state, target)
        try:
            _restore(repo, state, move)
        except Exception as recovery:
            detail += (f". Recovery failed: {recovery}. Run factory self-update rollback, "
                       f"or python3 {shlex.quote(store.path(RECOVER))} if factory cannot start")
        else:
            detail += f". Restored {previous}"
        _result(state, "failed", detail)
        detail += _moved_note()
        _alert("Factory self-update failed", detail, "Investigate the failed update")
        raise FactoryError(detail) from e
    state["installed"] = state.pop("pending")
    _result(state, "installed", f"Installed {target}")
    with store.lock():
        _close_cards(None if target == main else main)
    return _summary(repo, state)


def install(sha=None, skip_ci=False):
    with _locked() as (repo, state):
        return _install(repo, state, sha, skip_ci=skip_ci)


def rollback(interrupted=False):
    with _locked() as (repo, state):
        pending = state.get("pending")
        if interrupted and not pending:
            raise FactoryError("no interrupted self-update is recorded; nothing was changed")
        move = pending or state.get("installed")
        if not move:
            raise FactoryError("no previous self-update SHA is recorded")
        if not pending:  # an interrupted update may have left live broken: nothing below may block its recovery
            _release_idle(repo, move["target"])
            if commands := _dispatch_back():
                raise FactoryError(f"move scheduled jobs back to cron before rollback: {commands}")
            _clean_detached(repo)
            _nothing_in_the_way(repo, move["previous"])
            _listener(repo, SERVE_PORT, ["serve"])
            _listener(repo, DISPATCH_PORT, ["dispatch", "serve"])
            _save_recover()
        with store.lock():
            if not pending:
                _release_idle(repo, move["target"])
            state["pending"] = move
            _block_auto(state, move["target"])
            _result(state, "rolling back", f"Restoring {move['previous']}")
        _sync()
        _restore(repo, state, move)
        if state.get("installed") == move:
            state.pop("installed")
        _result(state, "rolled back", f"Restored {move['previous']}" + (_moved_note() if pending else ""))
        return _summary(repo, state)


def run():
    with _locked() as (repo, state):
        _not_interrupted(state)  # or the job reports success, or a failed fetch, while live waits for recovery
        result = _check(repo, state)
        if not result["behind"] or config.get("self_update.auto", False) is not True:
            return result
        if result["newest"] in state.get("failed", []):
            return dict(result, skipped="this SHA was previously rejected; use install to retry manually")
        return dict(_install(repo, state, auto=True), commits=result["commits"])
