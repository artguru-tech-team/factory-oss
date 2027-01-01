import os
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from factory import cli, release, selfupdate as update, store
from factory.store import FactoryError


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    state = home / ".factory"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FACTORY_HOME", str(state))
    monkeypatch.delenv("FACTORY_MACHINE_HOME", raising=False)
    monkeypatch.delenv("FACTORY_INSTANCE", raising=False)
    monkeypatch.delenv(store.INSTANCE_ENV, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "--initial-branch=main", "--template=")
    git(origin, "config", "user.name", "Factory Test")
    git(origin, "config", "user.email", "factory@example.test")
    (origin / "factory").mkdir()
    (origin / "factory/sample.py").write_text("VERSION = 1\n")
    (origin / "factory/selfupdate.py").write_text("def rollback(): pass\n")
    (origin / "bin").mkdir()
    (origin / "bin/factory").write_text(
        "import os, sys\nfrom pathlib import Path\n"
        "if sys.argv[1:] == ['self-update', 'rollback', '--interrupted']:\n"
        "    bound = {'FACTORY_MACHINE_HOME', 'FACTORY_BOUND_INSTANCE', 'FACTORY_INSTANCE'} & set(os.environ)\n"
        "    sys.exit(f'still bound: {bound}' if bound else print('rollback ran on', os.environ['FACTORY_HOME']))\n"
        "assert sys.argv[1:] in (['build'], ['self-update', 'rollback', '--help'])\n"
        "assert Path(os.environ['FACTORY_HOME']).parent == Path.home()\n"
        "assert Path.home().parent == Path.cwd().parent\n"
        "assert 'SELF_UPDATE_TEST_SECRET' not in os.environ\n"
        "assert not Path(os.environ['FACTORY_HOME']).exists()\n"
    )
    git(origin, "add", ".")
    git(origin, "commit", "-m", "initial")
    base = git(origin, "rev-parse", "HEAD")
    live = home / "factory-live"
    git(home, "clone", str(origin), str(live))
    git(live, "checkout", "--detach", base)
    git(live, "config", "user.name", "Factory Test")
    git(live, "config", "user.email", "factory@example.test")
    monkeypatch.setattr(update, "REPO", live)
    monkeypatch.setattr(store, "LIVE_PATH", str(live))
    monkeypatch.setenv("SELF_UPDATE_TEST_SECRET", "not for the staged build")
    monkeypatch.setattr(store, "products", lambda: {"acme": {}})
    monkeypatch.setattr(store, "projects", lambda: [  # the page draws only the last one
        {"id": "old", "product": "removed", "kind": "build"}, {"id": "loop", "product": "acme", "kind": "loop"},
        {"id": "ops", "product": "acme", "kind": "build"}])
    return SimpleNamespace(origin=origin, live=live, base=base, state=state)


def commit(repo, subject, file="factory/sample.py", content=None):
    (repo / file).write_text(content if content is not None else f"VERSION = {subject!r}\n")
    git(repo, "add", file)
    git(repo, "commit", "-m", subject)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def runtime(checkout, monkeypatch):
    """Use Git and the staged subprocesses for real. Fake live build, listeners and cron."""
    calls = []
    command = update._command
    factory = update._factory
    activate = SimpleNamespace(calls=calls, fail_health=None)

    def fake_command(repo, argv, action, *args, **kwargs):
        if argv == ["bash", "deploy/watchdog.sh"]:
            calls.append(("watchdog", git(repo, "rev-parse", "HEAD")))
        elif argv[0] == "ss":
            pytest.fail("a test attempted to inspect a real listener")
        else:
            return command(repo, argv, action, *args, **kwargs)

    def fake_factory(repo, *args, **kwargs):
        if repo != checkout.live:
            return factory(repo, *args, **kwargs)
        calls.append((" ".join(args), git(repo, "rev-parse", "HEAD")))
        return '{"written": true}'

    def fake_health(repo, port, args, old, method, path, status):
        sha = git(repo, "rev-parse", "HEAD")
        assert port == update.SERVE_PORT and old == 123 and (method, status) == ("GET", 200)
        assert path.startswith("/?k=")
        calls.append(("health", sha))
        return sha != activate.fail_health

    def once(test, _seconds, error):
        if not test():
            raise FactoryError(error)

    monkeypatch.setattr(update, "_command", fake_command)
    monkeypatch.setattr(update, "_factory", fake_factory)
    monkeypatch.setattr(update, "_github_repo", lambda repo: "acme/factory")
    monkeypatch.setattr(release, "ci_green", lambda *args, **kwargs: True)
    monkeypatch.setattr(release.sources, "gh_json", lambda *_: {
        "workflow_runs": [{"id": 1, "status": "completed", "conclusion": "success"}]})
    monkeypatch.setattr(update, "_listener", lambda *_: None)
    monkeypatch.setattr(update, "_stop", lambda repo, *_: calls.append(("stop", git(repo, "rev-parse", "HEAD"))) or 123)
    monkeypatch.setattr(update, "_healthy", fake_health)
    monkeypatch.setattr(update, "_wait", once)
    return activate


def test_status_is_read_only_and_check_is_up_to_date(checkout):
    assert update.status() == {"current": checkout.base, "newest": checkout.base, "behind": 0,
                               "last": None, "pending": None}
    assert not checkout.state.exists()
    assert update.check()["commits"] == []
    assert not store.inbox()["items"]


def test_check_lists_commits_and_files_one_card_per_head(checkout):
    first = commit(checkout.origin, "first change")
    assert update.status()["newest"] == checkout.base
    result = update.check()
    assert (result["newest"], result["behind"], result["commits"]) == (first, 1, [f"{first[:7]} first change"])
    [original] = store.inbox()["items"]
    assert (original["project"], original["kind"]) == ("ops", "action")  # the page skips an item on no project
    update.check()
    assert store.inbox()["items"] == [original]

    second = commit(checkout.origin, "second change")
    assert update.check()["behind"] == 2
    box = store.inbox()
    assert [i["self_update_head"] for i in box["items"]] == [second]
    assert [(i["id"], i["superseded"]) for i in box["resolved"]] == [(original["id"], True)]
    store.resolve_item(box["items"][0]["id"])
    update.check()
    assert not store.inbox()["items"]


def test_check_files_the_card_once_a_project_exists(checkout, monkeypatch, capsys):
    head = commit(checkout.origin, "first change")
    with monkeypatch.context() as m:
        m.setattr(store, "projects", lambda: [])
        assert update.check()["behind"] == 1
    assert "no open project" in capsys.readouterr().err
    update.check()
    assert [i["self_update_head"] for i in store.inbox()["items"]] == [head]


def test_install_rejects_non_live_checkout(checkout, monkeypatch):
    monkeypatch.setattr(update, "REPO", checkout.origin)
    with pytest.raises(FactoryError, match="runs from ~/factory-live"):
        update.install()
    assert not checkout.state.exists()


@pytest.mark.parametrize("problem, message", [("dirty", "dirty"), ("local", "not an ancestor"),
                                             ("attached", "detached HEAD")])
def test_install_refuses_unsafe_git_state(checkout, problem, message):
    commit(checkout.origin, "upstream")
    if problem == "dirty":
        (checkout.live / "untracked").write_text("keep me")
    elif problem == "local":
        commit(checkout.live, "local detached commit")
    else:
        git(checkout.live, "checkout", "main")
    current = git(checkout.live, "rev-parse", "HEAD")
    with pytest.raises(FactoryError, match=message):
        update.install()
    assert git(checkout.live, "rev-parse", "HEAD") == current


def test_install_refuses_release_in_flight(checkout):
    commit(checkout.origin, "upstream")
    data = release.release()
    data["journal"].append({"product": "factory", "event": "started", "at": "2026-01-01T10:00:00Z"})
    release.save_release(data)
    with pytest.raises(FactoryError, match="release is in flight"):
        update.install()
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base


@pytest.mark.parametrize("file, content, message", [("factory/sample.py", "!!!", "staged compileall"),
                                                    ("bin/factory", "raise RuntimeError('bad build')", "factory build")])
def test_staged_failure_leaves_live_untouched(checkout, runtime, file, content, message):
    bad = commit(checkout.origin, "bad", file, content)
    with pytest.raises(FactoryError, match=message):
        update.install()
    assert runtime.calls == []
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base
    assert git(checkout.live, "status", "--porcelain") == ""
    assert update.status()["last"]["result"] == "failed"
    assert store.read(update.STATE, {})["failed"] == [bad]


def test_install_pins_full_sha_and_activates_in_order(checkout, runtime, monkeypatch):
    target = commit(checkout.origin, "install this")
    newest = commit(checkout.origin, "skip this")
    real_checkout = update._checkout

    def checkout_sha(repo, sha, env=None):
        if repo == checkout.live:
            assert store.read(update.STATE, {})["pending"]["previous"] == checkout.base
            runtime.calls.append(("checkout", sha))
        return real_checkout(repo, sha, env)

    monkeypatch.setattr(update, "_checkout", checkout_sha)
    result = update.install(target)
    assert runtime.calls == [(step, target) for step in ("checkout", "build --json", "stop", "watchdog", "health", "cron sync")]
    assert (result["current"], result["newest"], result["behind"]) == (target, newest, 1)
    assert result["last"]["result"] == "installed" and result["pending"] is None
    with pytest.raises(FactoryError, match="full commit SHA"):
        update.install(newest[:7])


def test_install_refuses_commit_off_main(checkout):
    git(checkout.origin, "checkout", "-b", "side")
    side = commit(checkout.origin, "side branch")
    git(checkout.live, "fetch", "origin", "side")
    with pytest.raises(FactoryError, match="full commit SHA on origin/main"):
        update.install(side)


def test_failed_health_restores_live_and_run_skips_failed_sha(checkout, runtime):
    bad = commit(checkout.origin, "bad health")
    runtime.fail_health = bad
    store.write("config.json", {"self_update": {"auto": True}, "dispatch": {"moved": ["build", "sweep"]}})
    with pytest.raises(FactoryError, match="did not answer HTTP 200"):
        update.run()
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base
    assert runtime.calls == [(step, bad) for step in ("build --json", "stop", "watchdog", "health")] + [
        (step, checkout.base) for step in ("build --json", "stop", "watchdog", "health", "cron sync")]
    [urgent] = [item for item in store.inbox()["items"] if item["kind"] == "urgent"]
    assert "did not answer HTTP 200" in urgent["context"]
    assert all(f"factory dispatch back {job}" in urgent["context"] for job in ("build", "sweep"))
    runtime.calls.clear()
    assert "previously rejected" in update.run()["skipped"]
    assert runtime.calls == []


def test_run_checks_with_auto_off(checkout, runtime):
    head = commit(checkout.origin, "waiting")
    result = update.run()
    assert (result["current"], result["newest"], result["behind"]) == (checkout.base, head, 1)
    assert runtime.calls == []
    assert len(store.inbox()["items"]) == 1


def interrupt(*_):
    raise KeyboardInterrupt


def test_interrupted_install_can_roll_back(checkout, runtime, monkeypatch):
    target = commit(checkout.origin, "interrupted")
    with monkeypatch.context() as m:
        m.setattr(update, "_activate", interrupt)
        with pytest.raises(KeyboardInterrupt):
            update.install()
    assert update.status()["pending"] == {"previous": checkout.base, "target": target, "dispatch": False}
    assert git(checkout.live, "rev-parse", "HEAD") == target
    with pytest.raises(FactoryError, match="interrupted"):
        update.install()
    # Through the CLI, as an operator runs it: green tests then prove that a target can recover itself.
    assert cli.main(["self-update", "rollback"]) == 0
    result = update.status()
    assert result["current"] == checkout.base
    assert result["pending"] is None
    assert result["last"]["result"] == "rolled back"


@pytest.mark.parametrize("move", ["install", "rollback"])
def test_scheduled_run_fails_until_an_interrupted_update_is_recovered(checkout, runtime, monkeypatch, capsys, move):
    commit(checkout.origin, "interrupted")
    store.write("config.json", {"self_update": {"auto": True}})
    if move == "rollback":
        update.install()
    with monkeypatch.context() as m:
        m.setattr(update, "_activate", interrupt)
        with pytest.raises(KeyboardInterrupt):
            getattr(update, move)()
    # Neither leaves the job anything to install: live is at the tip of main, or the tip was rejected.
    with monkeypatch.context() as m:
        m.setattr(update, "_fetch", interrupt)  # the refusal comes first: no fetch, and no card about an update
        assert cli.main(["self-update", "run"]) == 1
    assert "an interrupted self-update needs recovery" in capsys.readouterr().err
    update.rollback()
    assert cli.main(["self-update", "run"]) == 0


def hold(monkeypatch, held):
    def listener(_repo, port, _args):
        if port == held:
            raise FactoryError(f"port {port} is held by an unidentified process")

    monkeypatch.setattr(update, "_listener", listener)


def test_rollback_recovers_a_half_written_checkout(checkout, runtime, monkeypatch):
    target = commit(checkout.origin, "adds a file", "factory/added.py", "NEW = 1\n")
    git(checkout.live, "fetch", "origin")
    (checkout.live / "factory/added.py").write_text("NEW =")  # killed while Git wrote files: HEAD has not moved yet
    store.write(update.STATE, {"pending": {"previous": checkout.base, "target": target, "dispatch": False}})
    store.write("config.json", {"dispatch": {"moved": ["build", "retired"]}})  # the new release dropped `retired`
    data = release.release()
    data["journal"].append({"product": "factory", "event": "started", "at": "2026-01-01T10:00:00Z"})
    release.save_release(data)
    hold(monkeypatch, update.SERVE_PORT)
    result = update.rollback()
    assert (result["current"], result["pending"]) == (checkout.base, None)
    assert "factory dispatch back build; factory dispatch back retired" in result["last"]["detail"]
    assert git(checkout.live, "status", "--porcelain") == ""


def test_a_failed_recovery_is_reported_when_the_moved_jobs_cannot_be_read(checkout, runtime, monkeypatch):
    commit(checkout.origin, "cannot start")
    (checkout.state / "config.json").mkdir(parents=True)

    def broken(*_):
        raise FactoryError("no dashboard")

    monkeypatch.setattr(update, "_activate", broken)
    with pytest.raises(FactoryError, match="Recovery failed: no dashboard. Run factory self-update rollback, or .*"
                                           "Could not list the moved dispatch jobs"):
        update.install()


def recover(checkout):
    return subprocess.run([sys.executable, checkout.state / update.RECOVER], capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("name", ["FACTORY_MACHINE_HOME", store.INSTANCE_ENV, "FACTORY_INSTANCE"])
def test_recovery_from_a_shell_of_an_added_instance_rolls_back_the_machine(checkout, runtime, monkeypatch, name):
    commit(checkout.origin, "interrupted")
    with monkeypatch.context() as m:
        m.setattr(update, "_activate", interrupt)
        with pytest.raises(KeyboardInterrupt):
            update.install()
    monkeypatch.setenv("FACTORY_HOME", str(checkout.state / "instances/acme"))
    monkeypatch.setenv(name, "acme")
    done = recover(checkout)
    assert (done.returncode, done.stdout) == (0, f"rollback ran on {checkout.state}\n"), done.stderr
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base


def test_recovery_says_how_to_go_on_after_a_manual_deploy(checkout, runtime, monkeypatch, tmp_path):
    commit(checkout.origin, "interrupted")
    with monkeypatch.context() as m:
        m.setattr(update, "_activate", interrupt)
        with pytest.raises(KeyboardInterrupt):
            update.install()
    newer = commit(checkout.origin, "newer")
    git(checkout.live, "fetch", "origin")
    git(checkout.live, "checkout", "--detach", newer)
    way_out = ["git", "-C", str(checkout.live), "checkout", "--detach", "--no-overwrite-ignore", checkout.base]
    with pytest.raises(FactoryError) as refused:
        update.rollback()
    for message in (str(refused.value), recover(checkout).stderr):
        assert "save any work" in message and f"run {shlex.join(way_out)}, then" in message
    subprocess.run(way_out, cwd=tmp_path, check=True, capture_output=True)  # not in the live checkout
    assert update.rollback()["pending"] is None


@pytest.mark.parametrize("head_moved", [False, True])
def test_recovery_script_works_when_factory_cannot_start(checkout, runtime, monkeypatch, head_moved):
    commit(checkout.origin, "adds a file", "factory/added.py", "NEW = 1\n")

    def killed(repo, sha, env=None):
        if repo != checkout.live:
            return real(repo, sha, env)
        if head_moved:
            real(repo, sha, env)
        (repo / "bin/factory").unlink()
        (repo / "factory/added.py").write_text("NEW =")
        raise KeyboardInterrupt

    real = update._checkout
    monkeypatch.setattr(update, "_checkout", killed)
    with pytest.raises(KeyboardInterrupt):
        update.install()
    lock = checkout.live / ".git/index.lock"
    lock.touch()
    blocked = recover(checkout)
    assert blocked.returncode == 1 and "index.lock" in blocked.stderr
    lock.unlink()
    done = recover(checkout)
    assert (done.returncode, done.stdout) == (0, f"rollback ran on {checkout.state}\n"), done.stderr
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base
    assert git(checkout.live, "status", "--porcelain") == ""


@pytest.mark.parametrize("script", [False, True])
def test_recovery_never_writes_the_target_again_and_deletes_nothing(checkout, runtime, script):
    (checkout.origin / "locked").mkdir()
    (checkout.origin / "new").mkdir()
    for name in ("locked/a.py", "factory/mine.py"):
        commit(checkout.origin, name, name, "NEW = 1\n")
    target = commit(checkout.origin, "last", "new/b.py", "NEW = 1\n")
    git(checkout.live, "fetch", "origin")
    (checkout.live / "locked").write_text("in the way")  # Git cannot write locked/a.py
    (checkout.live / "factory/mine.py").write_text("an operator's file\n")
    (checkout.live / "new").mkdir()
    (checkout.live / "new/b.py").write_bytes(b"NEW = 1\r\n")  # Git may convert line endings
    (checkout.live / "factory/sample.py").unlink()
    store.write(update.STATE, {"pending": {"previous": checkout.base, "target": target, "dispatch": False}})
    if script:
        store.write_text(update.RECOVER, Path(update.selfupdate_recover.__file__).read_text())
        done = recover(checkout)
        assert done.returncode == 0 and done.stderr.count("self-update: moved ") == 3, done.stderr
    else:
        assert cli.main(["self-update", "rollback", "--interrupted"]) == 0
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base
    [kept] = checkout.state.glob("self-update-leftovers-*")
    assert (kept / "locked").read_text() == "in the way"
    assert (kept / "factory/mine.py").read_text() == "an operator's file\n"
    assert (kept / "new/b.py").exists() and not (checkout.live / "factory/mine.py").exists()
    assert not (checkout.live / "new").exists()
    assert (checkout.live / "factory/sample.py").read_text() == "VERSION = 1\n"


def interrupted_with_my_file(checkout, tracked="part", mine="part", head_moved=True):
    """The update stopped tracking a file, then one of mine took its place."""
    (checkout.origin / tracked).parent.mkdir(exist_ok=True)
    previous = commit(checkout.origin, "tracks it", tracked, "PART = 1\n")
    git(checkout.origin, "rm", tracked)
    git(checkout.origin, "commit", "-m", "stops tracking it")
    target = git(checkout.origin, "rev-parse", "HEAD")
    git(checkout.live, "fetch", "origin")
    git(checkout.live, "checkout", "--detach", previous)
    git(checkout.live, "checkout", "--detach", target)
    if not head_moved:  # killed after Git changed the files, before it saved its index and HEAD
        git(checkout.live, "reset", "-q", previous)
    (checkout.live / mine).parent.mkdir(exist_ok=True)
    (checkout.live / mine).write_text("MINE = 1\n")
    store.write(update.STATE, {"pending": {"previous": previous, "target": target, "dispatch": False}})
    return previous


@pytest.mark.parametrize("script", [False, True])
@pytest.mark.parametrize("tracked, mine, head_moved, ignored", [
    ("part", "part", True, False), ("part", "part/.env", True, True),
    ("part", "part/.env", False, False), ("part/app.py", "part", False, True),
])
def test_recovery_moves_a_file_that_it_would_overwrite(checkout, runtime, script, tracked, mine, head_moved, ignored):
    if ignored:
        (checkout.live / ".git/info/exclude").write_text("/part\n")
    previous = interrupted_with_my_file(checkout, tracked, mine, head_moved)
    if script:
        store.write_text(update.RECOVER, Path(update.selfupdate_recover.__file__).read_text())
        done = recover(checkout)
        assert done.returncode == 0, done.stderr
    else:
        assert update.rollback()["pending"] is None
    assert git(checkout.live, "rev-parse", "HEAD") == previous and git(checkout.live, "status", "--porcelain") == ""
    [kept] = checkout.state.glob("self-update-leftovers-*")
    assert (kept / mine).read_text() == "MINE = 1\n"


@pytest.mark.parametrize("reason", [PermissionError("read-only"), RecursionError("too deep")])
def test_recovery_stops_at_a_file_that_it_would_overwrite_and_cannot_move(checkout, runtime, monkeypatch, reason):
    def refuse(*_):
        raise reason

    interrupted_with_my_file(checkout)
    monkeypatch.setattr(update.selfupdate_recover.shutil, "move", refuse)
    with pytest.raises(FactoryError, match=f"cannot move .*/part out of the way: {reason}"):
        update.rollback()
    assert (checkout.live / "part").read_text() == "MINE = 1\n" and update.status()["pending"]


def test_a_move_to_another_disk_saves_the_copy_before_it_deletes_the_original(checkout, monkeypatch):
    def another_disk(*_):
        raise OSError("another disk")

    previous, mine, saved = interrupted_with_my_file(checkout), checkout.live / "part", []
    mine.chmod(0o600)
    monkeypatch.setattr(os, "rename", another_disk)
    monkeypatch.setattr(os, "fsync", lambda fd: saved.append((os.pread(fd, 99, 0), mine.exists())))
    update.selfupdate_recover.set_aside(checkout.live, checkout.state, previous, strict=True)
    [kept] = checkout.state.glob("self-update-leftovers-*/part")
    assert saved == [(b"MINE = 1\n", True)] and not mine.exists()
    assert kept.read_text() == "MINE = 1\n" and kept.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("script", [False, True])
def test_recovery_stops_at_a_file_that_appears_after_it_looked(checkout, runtime, monkeypatch, tmp_path, script):
    interrupted_with_my_file(checkout)
    (checkout.live / "part").rename(checkout.live / "notes")  # in the way of nothing
    store.write_text(update.RECOVER, Path(update.selfupdate_recover.__file__).read_text())
    late = tmp_path / "bin/git"
    late.parent.mkdir()
    late.write_text('#!/bin/sh\ncase " $* " in *" checkout "*) echo "MINE = 1" > part;; esac\n'
                    f'exec {shlex.quote(shutil.which("git"))} "$@"\n')
    late.chmod(0o755)
    with monkeypatch.context() as m:
        m.setenv("PATH", f"{late.parent}:{os.environ['PATH']}")
        if script:
            refused = recover(checkout)
            assert refused.returncode == 1 and "\tpart\n" in refused.stderr
        else:
            with pytest.raises(FactoryError, match="git checkout failed .*\tpart "):
                update.rollback()
    assert (checkout.live / "part").read_text() == "MINE = 1\n" and update.status()["pending"]
    assert update.rollback()["pending"] is None
    [kept] = checkout.state.glob("self-update-leftovers-*")
    assert (kept / "part").read_text() == "MINE = 1\n" and (checkout.live / "notes").exists()


def test_recovery_moves_a_repository_as_one(checkout, runtime):
    interrupted_with_my_file(checkout, head_moved=False)
    (checkout.live / "part").unlink()
    git(checkout.live, "init", "part")
    assert update.rollback()["pending"] is None
    [kept] = checkout.state.glob("self-update-leftovers-*")
    assert git(kept / "part", "rev-parse", "--git-dir") == ".git"


def test_what_git_does_not_list_is_in_the_way_too(checkout):
    """Git's list of untracked files leaves these out, but a forced checkout replaces them."""
    git(checkout.origin, "rm", "-r", "factory")
    (checkout.origin / "locked").mkdir()
    for name in ("broken", "empty", "factory", "locked/mine", "pipe"):
        (checkout.origin / name).write_text("THEIRS = 1\n")
    git(checkout.origin, "add", ".")
    git(checkout.origin, "commit", "-m", "adds files")
    git(checkout.live, "fetch", "origin")
    for folder in ("broken/.git", "empty/empty", "locked"):
        (checkout.live / folder).mkdir(parents=True)
    for name in ("broken/.git/mine", "locked/mine"):
        (checkout.live / name).write_text("MINE = 1\n")
    os.mkfifo(checkout.live / "pipe")
    for folder in ("factory", "locked"):
        (checkout.live / folder).chmod(0o300)  # only root can list it; `factory` holds nothing of mine
    found = update.selfupdate_recover.in_the_way(checkout.live, "origin/main")
    for folder in ("factory", "locked"):
        (checkout.live / folder).chmod(0o700)
    assert found == ["broken", "locked/mine", "pipe"]


def test_a_file_deep_in_a_tracked_folder_is_in_the_way(checkout):
    commit(checkout.origin, "adds a file", "part", "THEIRS = 1\n")
    git(checkout.live, "fetch", "origin")
    folder = "part" + "/a" * 600  # too deep for a function that calls itself for each folder
    (checkout.live / folder).mkdir(parents=True)
    for name in ("mine", "tracked"):
        (checkout.live / folder / name).touch()
    git(checkout.live, "add", f"{folder}/tracked")
    assert update.selfupdate_recover.in_the_way(checkout.live, "origin/main") == [f"{folder}/mine"]


def test_an_ignored_file_in_the_way_stops_the_update_before_it_starts(checkout, runtime):
    commit(checkout.origin, "adds .env", ".env", "KEY=\nMORE=1\n")
    (checkout.live / ".git/info/exclude").write_text(".env\n")
    (checkout.live / ".env").write_text("KEY=")
    with pytest.raises(FactoryError, match=r"\.env in the live checkout would be overwritten"):
        update.install()
    assert (checkout.live / ".env").read_text() == "KEY=" and update.status()["pending"] is None
    assert runtime.calls == []


@pytest.mark.parametrize("before, after, mine", [
    ("part", None, "part"), ("part", "part/app.py", "part/.env"), ("part/app.py", None, "part"),
])
def test_an_ignored_file_in_the_way_stops_a_rollback_before_it_starts(checkout, runtime, before, after, mine):
    def add(name):
        (checkout.origin / name).parent.mkdir(exist_ok=True)
        commit(checkout.origin, name, name, "PART = 1\n")

    add(before)
    update.install()
    git(checkout.origin, "rm", before)
    if after:
        add(after)
    else:
        git(checkout.origin, "commit", "-m", "removes a file")
    update.install()
    (checkout.live / ".git/info/exclude").write_text(f"/{mine}\n")
    (checkout.live / mine).write_text("MINE = 1\n")
    with pytest.raises(FactoryError, match=f"{mine} in the live checkout would be overwritten"):
        update.rollback()
    assert (checkout.live / mine).read_text() == "MINE = 1\n" and update.status()["pending"] is None


@pytest.mark.parametrize("port", [update.SERVE_PORT, update.DISPATCH_PORT])
def test_a_held_port_stops_a_rollback_before_it_starts(checkout, runtime, monkeypatch, port):
    target = commit(checkout.origin, "good")
    update.install()
    runtime.calls.clear()
    hold(monkeypatch, port)
    with pytest.raises(FactoryError, match=f"port {port} is held"):
        update.rollback()
    assert runtime.calls == [] and update.status()["pending"] is None
    assert git(checkout.live, "rev-parse", "HEAD") == target


@pytest.mark.parametrize("mine", ["local.py", "built_in.py"])
def test_only_a_clashing_file_in_a_nested_repository_stops_the_update(checkout, runtime, mine):
    (checkout.origin / "plugins").mkdir()
    target = commit(checkout.origin, "adds a plugin", "plugins/built_in.py", "THEIRS = 1\n")
    (checkout.live / ".git/info/exclude").write_text("/plugins/\n")
    git(checkout.live, "init", "plugins")
    commit_as = ["-c", "user.name=Me", "-c", "user.email=me@example.test"]
    (checkout.live / "plugins" / mine).write_text("MINE = 1\n")
    git(checkout.live / "plugins", "add", ".")
    git(checkout.live / "plugins", *commit_as, "commit", "-m", "mine")
    if mine == "local.py":
        assert update.install()["current"] == target
        assert (checkout.live / "plugins/built_in.py").read_text() == "THEIRS = 1\n"
    else:
        with pytest.raises(FactoryError, match="^plugins/built_in.py in the live checkout would be overwritten"):
            update.install()
        assert update.status()["pending"] is None
    assert (checkout.live / "plugins" / mine).read_text() == "MINE = 1\n"


@pytest.mark.parametrize("movable", [True, False])
def test_an_ignored_leftover_is_moved_or_named(checkout, runtime, monkeypatch, capsys, movable):
    target = commit(checkout.origin, "adds a file", "factory/added.py", "NEW = 1\n")
    git(checkout.live, "fetch", "origin")
    (checkout.live / ".git/info/exclude").write_text("added.py\n")
    (checkout.live / "factory/added.py").write_text("NEW =")
    store.write(update.STATE, {"pending": {"previous": checkout.base, "target": target, "dispatch": False}})
    if not movable:
        def refuse(*_):
            raise PermissionError("read-only")

        monkeypatch.setattr(update.selfupdate_recover.shutil, "move", refuse)
    assert update.rollback()["pending"] is None
    if movable:
        assert update.install()["current"] == target
    else:
        assert "added.py in place: read-only" in capsys.readouterr().err
        with pytest.raises(FactoryError, match="factory/added.py in the live checkout would be overwritten"):
            update.install()


def test_recovery_script_refuses_a_branch(checkout, runtime):
    target = commit(checkout.origin, "good")
    update.install()
    git(checkout.live, "checkout", "-b", "repair")
    (checkout.live / "factory/sample.py").write_text("FIX = 1\n")
    git(checkout.live, "add", ".")
    store.write(update.STATE, {"pending": {"previous": checkout.base, "target": target, "dispatch": False}})
    refused = recover(checkout)
    assert refused.returncode == 1 and "on a branch" in refused.stderr
    assert f"run {shlex.join(['git', '-C', str(checkout.live), 'checkout', '--detach'])}\n" in refused.stderr
    assert git(checkout.live, "symbolic-ref", "--short", "HEAD") == "repair"
    assert (checkout.live / "factory/sample.py").read_text() == "FIX = 1\n"


def test_interrupted_rollback_does_not_undo_a_finished_install(checkout, runtime):
    target = commit(checkout.origin, "good")
    update.install()
    with pytest.raises(FactoryError, match="no interrupted self-update"):
        update.rollback(interrupted=True)
    assert git(checkout.live, "rev-parse", "HEAD") == target


def test_recovery_files_reach_the_disk_before_the_checkout_changes(checkout, runtime, monkeypatch):
    commit(checkout.origin, "good")
    synced, fsync, real = [], os.fsync, update._checkout

    def record(fd):
        synced.append(os.readlink(f"/proc/self/fd/{fd}"))
        fsync(fd)

    def checked(repo, sha, env=None):
        if repo == checkout.live:
            files = [str(checkout.state / name) for name in (update.STATE, update.RECOVER)]
            assert synced == [*files, str(checkout.state)]
            assert Path(files[1]).read_text() == Path(update.selfupdate_recover.__file__).read_text()
            synced.clear()
        return real(repo, sha, env)

    monkeypatch.setattr(os, "fsync", record)
    monkeypatch.setattr(update, "_checkout", checked)
    update.install()
    store.write_text(update.RECOVER, "the script of the older version that ran the last install")
    update.rollback()


def test_recovery_script_changes_nothing_without_an_interrupted_update(checkout, runtime):
    target = commit(checkout.origin, "good")
    update.install()
    edited = checkout.live / "factory/sample.py"
    edited.write_text("MINE = 1\n")
    refused = recover(checkout)
    assert refused.returncode == 1 and "no interrupted self-update" in refused.stderr
    store.write(update.STATE, {"pending": {"previous": checkout.base, "target": checkout.base, "dispatch": False}})
    refused = recover(checkout)
    assert refused.returncode == 1 and "HEAD has changed" in refused.stderr
    with update._locked():
        refused = recover(checkout)
    assert refused.returncode == 1 and "already running" in refused.stderr
    assert edited.read_text() == "MINE = 1\n" and git(checkout.live, "rev-parse", "HEAD") == target


@pytest.mark.parametrize("broken", [
    None, FactoryError("broken inbox.json"), TypeError("products.json is null"), OSError("disk full"),
    ValueError("I/O operation on closed file")])
def test_failed_cron_sync_alerts_and_keeps_the_update(checkout, runtime, monkeypatch, capsys, broken):
    target = commit(checkout.origin, "good code")
    factory = update._factory

    def sync_fails(repo, *args, **kwargs):
        if args == ("cron", "sync"):
            raise FactoryError("no crontab")
        return factory(repo, *args, **kwargs)

    def cannot(*_args, **_kwargs):
        raise broken

    monkeypatch.setattr(update, "_factory", sync_fails)
    if broken:
        monkeypatch.setattr(update, "_file", cannot)
    if isinstance(broken, (OSError, ValueError)):  # then the log cannot be written either
        monkeypatch.setattr(sys.stderr, "write", cannot)
    assert update.install()["current"] == target
    if not broken:
        [urgent] = store.inbox()["items"]
        assert (urgent["kind"], urgent["context"]) == ("urgent", "no crontab")
    if not isinstance(broken, (OSError, ValueError)):
        printed = capsys.readouterr().err
        assert "no crontab" in printed and str(broken or "") in printed


@pytest.mark.skipif(not shutil.which("ss"), reason="needs ss")
def test_real_listener_is_identified_probed_and_stopped(checkout):
    (checkout.live / "bin/factory").write_text(
        "import http.server\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n        self.send_response(200)\n        self.end_headers()\n"
        "s = http.server.HTTPServer(('127.0.0.1', 0), H)\nprint(s.server_port, flush=True)\ns.serve_forever()\n")
    proc = subprocess.Popen([sys.executable, "bin/factory", "serve"], cwd=checkout.live, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True)
    try:
        port = int(proc.stdout.readline())
        assert update._listener(checkout.live, port, ["serve"]) == proc.pid
        assert update._healthy(checkout.live, port, ["serve"], None, "GET", "/", 200)
        with pytest.raises(FactoryError, match="unidentified process"):
            update._listener(checkout.live, port, ["dispatch", "serve"])
        assert update._stop(checkout.live, port, ["serve"]) == proc.pid
        assert update._listener(checkout.live, port, ["serve"]) is None
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()


@pytest.mark.skipif(not shutil.which("ss"), reason="needs ss")
@pytest.mark.parametrize("address", ["0.0.0.0", "0.0.0.0%lo", "::", "::ffff:127.0.0.1", "::ffff:0.0.0.0"])
def test_a_process_on_an_address_that_covers_the_servers_holds_the_port(checkout, address):
    address, _, device = address.partition("%")
    ipv6 = ":" in address
    if ipv6 and not socket.has_dualstack_ipv6():
        pytest.skip("needs IPv6")
    family = socket.AF_INET6 if ipv6 else socket.AF_INET
    with socket.create_server((address, 0), family=family, dualstack_ipv6=ipv6) as other:
        if device:
            try:
                other.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, device.encode())
            except PermissionError:
                pytest.skip("binding to a device needs Linux 5.7 or root")
        with pytest.raises(FactoryError, match="unidentified process"):
            update._listener(checkout.live, other.getsockname()[1], ["serve"])


def test_a_server_that_is_exiting_is_not_an_unidentified_process(checkout, monkeypatch):
    seen = iter(["LISTEN 0 5 127.0.0.1:3045 0.0.0.0:*\n", ""])
    monkeypatch.setattr(update, "_command", lambda *_a, **_kw: subprocess.CompletedProcess([], 0, next(seen), ""))
    assert update._listener(checkout.live, update.SERVE_PORT, ["serve"]) is None


def test_an_unidentified_dashboard_stops_the_install_before_it_starts(checkout, runtime, monkeypatch):
    commit(checkout.origin, "new")

    def listener(_repo, port, _args):
        if port == update.SERVE_PORT:
            raise FactoryError(f"port {port} is held by an unidentified process; inspect ss -ltnp")

    monkeypatch.setattr(update, "_listener", listener)
    with pytest.raises(FactoryError, match="unidentified process"):
        update.install()
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base
    assert not store.read(update.STATE, {}).get("pending") and runtime.calls == []


def test_restarted_servers_do_not_inherit_the_build_cache_settings(checkout, runtime, monkeypatch):
    commit(checkout.origin, "new")
    command, envs = update._command, {}

    def spy(repo, argv, action, env=None, *args, **kwargs):
        envs[argv[-1]] = env
        return command(repo, argv, action, env, *args, **kwargs)

    monkeypatch.setattr(update, "_command", spy)
    update.install()
    assert "PYTHONDONTWRITEBYTECODE" not in envs["deploy/watchdog.sh"]
    assert envs["deploy/watchdog.sh"]["FACTORY_PORT"] == str(update.SERVE_PORT)


def test_moved_jobs_block_manual_rollback(checkout, runtime):
    target = commit(checkout.origin, "installed")
    update.install()
    store.write("config.json", {"dispatch": {"moved": ["relay", "build"]}})
    runtime.calls.clear()
    with pytest.raises(FactoryError, match="factory dispatch back build; factory dispatch back relay"):
        update.rollback()
    assert git(checkout.live, "rev-parse", "HEAD") == target
    assert runtime.calls == []


def test_a_retired_job_does_not_block_rollback(checkout, runtime):
    commit(checkout.origin, "installed")
    update.install()
    store.write("config.json", {"dispatch": {"moved": ["retired"]}})  # `dispatch back` refuses an unknown job
    assert update.rollback()["current"] == checkout.base


def test_update_lock_refuses_concurrent_writes_but_status_works(checkout):
    with store.lock(checkout.live / ".git" / update.LOCK):
        assert update.status()["current"] == checkout.base
        for fn in (update.check, update.install, update.run, update.rollback):
            with pytest.raises(FactoryError, match="already running"):
                fn()


def test_dispatch_is_restarted_if_running(checkout, runtime, monkeypatch):
    head = commit(checkout.origin, "new dispatch")
    real_run, healthy, stop = subprocess.run, update._healthy, update._stop
    listeners = {update.DISPATCH_PORT: 456}

    def run(argv, **kwargs):
        if argv[0] == "systemd-run":
            raise FileNotFoundError(argv[0])  # no systemd: the plain start must follow
        if argv[:3] == ["setsid", "-f", "nohup"]:
            assert argv[-4:] == ["dispatch", "serve", "--port", str(update.DISPATCH_PORT)]
            assert kwargs["cwd"] == checkout.live
            listeners[update.DISPATCH_PORT] = 789
            runtime.calls.append(("start dispatch", git(checkout.live, "rev-parse", "HEAD")))
            return SimpleNamespace(returncode=0)
        else:
            return real_run(argv, **kwargs)

    def stop_port(repo, port, args):
        if port == update.SERVE_PORT:
            return stop(repo, port, args)
        runtime.calls.append(("stop dispatch", git(repo, "rev-parse", "HEAD")))
        return listeners.pop(port)

    def probe(repo, port, args, old, method, path, status):
        if port == update.SERVE_PORT:
            return healthy(repo, port, args, old, method, path, status)
        assert (old, method, path, status) == (456, "POST", "/dispatch", 413)
        runtime.calls.append(("health dispatch", git(repo, "rev-parse", "HEAD")))
        return listeners[port] == 789

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(update, "_listener", lambda repo, port, args: listeners.get(port))
    monkeypatch.setattr(update, "_stop", stop_port)
    monkeypatch.setattr(update, "_healthy", probe)
    update.install()
    assert runtime.calls[-4:] == [(step, head) for step in ("stop dispatch", "start dispatch", "health dispatch", "cron sync")]


def test_probe_rejects_the_old_listener(checkout, monkeypatch):
    monkeypatch.setattr(update, "_listener", lambda *_: 123)
    monkeypatch.setattr(update.http.client, "HTTPConnection", lambda *_args, **_kw: pytest.fail("old listener"))
    assert not update._healthy(checkout.live, update.SERVE_PORT, ["serve"], 123, "GET", "/", 200)


def test_red_ci_blocks_manual_install(checkout, runtime, monkeypatch):
    target = commit(checkout.origin, "red ci")
    calls = []

    def red(product, sha=None, require_checks=False):
        calls.append((product, sha, require_checks))
        return False

    monkeypatch.setattr(release, "ci_green", red)
    with pytest.raises(FactoryError, match=f"CI is red, unfinished or missing on {target}.*--skip-ci"):
        update.install()
    assert calls == [({"repo": "acme/factory"}, target, True)]
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base
    assert store.read(update.STATE, {}).get("failed", []) == []


@pytest.mark.parametrize("tests, scan, green", [
    (["success"], "success", True), ([], "success", False), (["skipped"], "success", False), ([None], "success", False),
    (["success", "failure"], "success", False), (["failure", "success"], "success", True), (["success"], "failure", False),
])
def test_ci_needs_the_tests_workflow_and_every_check(checkout, monkeypatch, tests, scan, green):
    monkeypatch.setattr(update, "_github_repo", lambda repo: "acme/factory")

    def gh(_api, path):
        if path.endswith("/status"):
            return {"state": "pending", "total_count": 0}
        if "/actions/" in path:  # only the push to main of tests.yml counts, not a PR run or a workflow's name
            assert path == ("repos/acme/factory/actions/workflows/tests.yml/runs"
                            f"?head_sha={checkout.base}&event=push&branch=main")
            return {"workflow_runs": [{"id": i, "status": "completed" if result else "in_progress", "conclusion": result}
                                      for i, result in enumerate(tests)]}
        return {"check_runs": [{"id": 1, "name": "scan", "conclusion": scan}]}

    monkeypatch.setattr(release.sources, "gh_json", gh)
    assert update._ci_green(checkout.live, checkout.base) is green


def test_target_without_a_recovery_command_is_refused(checkout, runtime):
    commit(checkout.origin, "no self-update", "bin/factory", "import sys\nassert sys.argv[1:] == ['build']\n")
    with pytest.raises(FactoryError, match="self-update rollback --help failed"):
        update.install()
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base
    assert runtime.calls == []


def test_target_without_a_rollback_handler_is_refused(checkout, runtime):
    commit(checkout.origin, "no handler", "factory/selfupdate.py", "def install(): pass\n")
    with pytest.raises(FactoryError, match="staged rollback check failed.*rollback"):
        update.install()
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base
    assert runtime.calls == []


def test_a_leftover_git_lock_is_named(checkout):
    lock = checkout.live / ".git/index.lock"
    lock.touch()
    with pytest.raises(FactoryError, match="index.lock"):
        update._checkout(checkout.live, checkout.base)


def test_command_errors_hide_url_credentials(checkout):
    with pytest.raises(FactoryError, match="://example.test/x") as error:
        update._command(checkout.live, ["bash", "-c", "echo https://user:secret@example.test/x >&2; exit 1"], "fetch")
    assert "secret" not in str(error.value)


def test_skip_ci_installs_with_red_ci(checkout, runtime, monkeypatch):
    target = commit(checkout.origin, "skip ci")
    monkeypatch.setattr(release, "ci_green", lambda *_args, **_kwargs: pytest.fail("CI checked despite --skip-ci"))
    result = update.install(target, skip_ci=True)
    assert result["current"] == target


def test_ci_lookup_error_blocks_install(checkout, runtime, monkeypatch):
    commit(checkout.origin, "gh down")

    def broken(*_args, **_kwargs):
        raise FactoryError("gh api failed")

    monkeypatch.setattr(release, "ci_green", broken)
    with pytest.raises(FactoryError, match="gh api failed"):
        update.install()
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base
    assert store.read(update.STATE, {}).get("failed", []) == []


def test_run_skips_red_ci_and_installs_once_green(checkout, runtime, monkeypatch):
    target = commit(checkout.origin, "green later")
    green = {"value": False}
    monkeypatch.setattr(release, "ci_green", lambda *_args, **_kwargs: green["value"])
    store.write("config.json", {"self_update": {"auto": True}})
    skipped = update.run()
    assert (skipped["current"], skipped["skipped"]) == (
        checkout.base, f"CI is red, unfinished or missing on {target}; the next run checks again")
    assert git(checkout.live, "rev-parse", "HEAD") == checkout.base
    assert runtime.calls == []
    assert store.read(update.STATE, {}).get("failed", []) == []
    green["value"] = True
    installed = update.run()
    assert installed["current"] == target
    assert "skipped" not in installed


@pytest.mark.parametrize("url", [
    "https://github.com/acme/factory.git",
    "https://github.com/acme/factory",
    "https://github.com/acme/factory/",
    "https://user:secret@github.com/acme/factory.git",
    "ssh://git@github.com/acme/factory.git",
    "ssh://git@github.com/acme/factory",
    "git@github.com:acme/factory.git",
    "git@github.com:acme/factory",
])
def test_github_origin_url_forms(checkout, url):
    git(checkout.live, "remote", "set-url", "origin", url)
    assert update._github_repo(checkout.live) == "acme/factory"


@pytest.mark.parametrize("url", [
    "https://gitlab.com/acme/factory.git",
    "https://user:secret@example.com/github.com/acme/factory.git",
    "git@bitbucket.org:acme/factory.git",
    "/tmp/origin",
])
def test_non_github_origin_urls_refused(checkout, url):
    git(checkout.live, "remote", "set-url", "origin", url)
    with pytest.raises(FactoryError, match="--skip-ci") as error:
        update._github_repo(checkout.live)
    assert "secret" not in str(error.value)


def test_rollback_refuses_release_started_after_first_check(checkout, runtime, monkeypatch):
    target = commit(checkout.origin, "installed")
    update.install()
    data = release.release()
    data["products"]["factory"] = {
        "repo": "acme/factory", "flow": "factory", "base": "main", "head": "main", "thread": None,
        "red_paths": [], "yellow_paths": [], "project": "ops", "mode": "live", "checks": [],
    }
    release.save_release(data)
    clean = update._clean_detached
    once = {"done": False}

    def clean_with_release(repo):
        head = clean(repo)
        if not once["done"]:
            once["done"] = True
            release.record("factory", "started", sha=head)
        return head

    monkeypatch.setattr(update, "_clean_detached", clean_with_release)
    with pytest.raises(FactoryError, match="release is in flight"):
        update.rollback()
    assert git(checkout.live, "rev-parse", "HEAD") == target
    assert update.status()["pending"] is None


@pytest.mark.parametrize("move", ["install", "rollback"])
def test_a_release_that_ran_during_the_last_checks_is_not_undone(checkout, runtime, monkeypatch, move):
    first = commit(checkout.origin, "first")
    released = commit(checkout.origin, "released")
    if move == "rollback":
        update.install(first)
    git(checkout.live, "fetch", "origin")
    # It has started and finished, so the journal says that none is running.
    monkeypatch.setattr(update, "_listener", lambda *_: git(checkout.live, "checkout", "--detach", released) and None)
    with pytest.raises(FactoryError, match="live HEAD has changed"):
        update.install(first) if move == "install" else update.rollback()
    assert git(checkout.live, "rev-parse", "HEAD") == released
    assert update.status()["pending"] is None


def test_an_added_instance_cannot_update_the_machine(checkout, monkeypatch):
    store.write("instances.json", {"instances": {"main": {"dir": ".", "primary": True},
                                                 "second": {"dir": "instances/second"}}})
    update.status()
    for name, value in store.instance_env("second").items():
        monkeypatch.setenv(name, value)
    with pytest.raises(FactoryError, match="not one instance"):
        update.status()


def test_cli_status_and_install_are_registered(checkout, capsys):
    assert cli.main(["--json", "self-update", "status"]) == 0
    assert checkout.base in capsys.readouterr().out
    args = cli.parser().parse_args(["self-update", "install", "--sha", checkout.base, "--skip-ci"])
    assert (args.sha, args.skip_ci) == (checkout.base, True)
