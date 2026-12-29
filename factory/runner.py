"""Runner seam for launching, polling, and messaging agent sessions across backends."""
from contextlib import closing
from datetime import datetime, timezone
import inspect
import json
import os
import re
import shutil
import subprocess
import fcntl
from contextlib import contextmanager

from . import assign, config, relay, store, t3
from .store import FactoryError

STATES = ("running", "waiting", "done", "failed")
_MIN_DT = datetime.min.replace(tzinfo=timezone.utc)
DEFAULT_CLAUDE_BIN = "claude"
# Headless runs cannot ask for approval: allow what the factory's lanes run (git, gh, factory, tests).
# ponytail: python3/node/npx run any code, so this is close to full trust; narrow it in runner.claude.args
DEFAULT_CLAUDE_ARGS = ("--permission-mode", "acceptEdits", "--allowedTools",
                       "Bash(git:*)", "Bash(gh:*)", "Bash(factory:*)", "Bash(python3:*)", "Bash(pytest:*)",
                       "Bash(node:*)", "Bash(npm:*)", "Bash(npx:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(mkdir:*)")
_WRAPPER_SH = '"$@" < "$RUN/in.txt" >> "$RUN/out.jsonl" 2>> "$RUN/err.log"; echo $? > "$RUN/exit.tmp"; mv "$RUN/exit.tmp" "$RUN/exit"'
_TRAILING_MD_RE = re.compile(r"[\s*_`]+$")


def resolve(run_id, threads):
    """The thread id behind a run id, among loaded T3 threads: `title:<title>` (what `T3Runner.launch` returns) is the
    newest thread titled so, or None when there is none yet; any other value is returned as it is."""
    if str(run_id).startswith("title:"):
        return _newest_titled(threads, run_id[len("title:"):])
    return run_id


def _resolve_title(con, title):
    """Newest live thread id whose title matches exactly, or None."""
    return _newest_titled(t3.load_threads(con)[1], title)


def _newest_titled(threads, title):
    matches = [(tid, info) for tid, info in threads.items() if info.get("title") == title]
    if not matches:
        return None
    matches.sort(
        key=lambda item: (t3.ts(item[1].get("created")) or item[1].get("updated") or _MIN_DT, item[0]),
        reverse=True,
    )
    return matches[0][0]


class T3Runner:
    """Runner backed by T3 threads, the T3 sqlite DB, and the relay outbox."""

    name = "t3"
    answerable = True  # a waiting T3 thread is alive: someone answers it in T3, then it goes on

    def launch(self, brief, title):
        if not title or '"' in title or "\\" in title:
            # relay.requested_launches reads the title back from `titled "X"`; a quote or backslash breaks it
            raise FactoryError(f"bad launch title {title!r}: no quotes or backslashes")
        disp = assign.dispatcher()
        if not disp:
            raise FactoryError(f"no live dispatcher session: {assign.FIX}")
        text = (
            f'Launch a T3 worktree thread ({assign.quota_hint("antigravity")}), '
            f'titled "{title}", give it this brief:\n{brief}'
        )
        relay.enqueue_message(disp, text)
        return f"title:{title}"

    def status(self, run_id):
        with closing(t3.connect()) as con:
            if run_id.startswith("title:"):
                tid = _resolve_title(con, run_id[len("title:"):])
                if not tid:
                    return "running"
            else:
                tid = run_id
            return t3.thread_status(con, tid)

    def send(self, run_id, text, kind="message", label=None):
        if run_id.startswith("title:"):
            title = run_id[len("title:"):]
            with closing(t3.connect()) as con:
                tid = _resolve_title(con, title)
            if not tid:
                raise FactoryError(f"no thread yet for {title}")
        else:
            tid = run_id
        return relay.enqueue_message(tid, text, kind=kind, label=label)


def _slugify(title):
    """Return a [a-z0-9-] slug up to 40 chars, falling back to 'run'."""
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    slug = slug[:40].rstrip("-")
    return slug or "run"


NO_MODEL_LOGIN = "this instance has no model login of its own, so it starts no agent run"


def _claude_command_config():
    """Read and validate runner.claude.bin and runner.claude.args. An added instance has no model login of its own:
    the claude on this machine is signed in as the machine's, so it never starts one there."""
    if store.added_instance():
        raise FactoryError(NO_MODEL_LOGIN)
    claude_bin = config.get("runner.claude.bin")
    if claude_bin is None:
        claude_bin = DEFAULT_CLAUDE_BIN
    elif not isinstance(claude_bin, str) or not claude_bin.strip():
        raise FactoryError(f"bad runner.claude.bin {claude_bin!r}: expected a command name or path")
    if shutil.which(claude_bin) is None:
        raise FactoryError(f"claude binary {claude_bin!r} not found on PATH")

    raw_args = config.get("runner.claude.args")
    if raw_args is None:
        extra_args = list(DEFAULT_CLAUDE_ARGS)
    elif not isinstance(raw_args, list) or not all(isinstance(arg, str) for arg in raw_args):
        raise FactoryError(
            "runner.claude.args must be a JSON list of strings "
            "(use: factory config set runner.claude.args --as-json '[...]')"
        )
    else:
        extra_args = list(raw_args)
    return claude_bin, extra_args


def _run_dir(run_id):
    """Resolve an existing run directory under $FACTORY_HOME/runs, or raise FactoryError."""
    if not isinstance(run_id, str) or not run_id or "/" in run_id or "\\" in run_id or run_id in (".", ".."):
        raise FactoryError(f"unknown run {run_id!r}")
    d = store.path("runs", run_id)
    if not os.path.isdir(d):
        raise FactoryError(f"unknown run {run_id!r}")
    return d


def _pid_alive(pid):
    """Return True when pid is alive (treating PermissionError as alive), False otherwise."""
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _ends_with_question(text):
    """Return True if text ends with '?' after stripping whitespace and trailing markdown."""
    cleaned = _TRAILING_MD_RE.sub("", text or "")
    return cleaned.endswith("?")


def _unlink_if_exists(file_path):
    try:
        os.unlink(file_path)
    except FileNotFoundError:
        pass


def _spawn_wrapper(run_dir, work_cwd, claude_bin, extra_args):
    """Start a detached shell wrapper running claude -p with stdin/stdout/stderr redirected into run_dir."""
    cmd = [
        "sh", "-c", _WRAPPER_SH, "sh",
        claude_bin, "-p", "--output-format", "stream-json", "--verbose",
        "--add-dir", store.path("protos"),  # the run reads prototypes; never the rest of the home (answers, keys)
        *extra_args,
    ]
    env = dict(os.environ)
    env["RUN"] = run_dir
    return subprocess.Popen(
        cmd,
        cwd=work_cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def read_transcript(transcript_path):
    """Parse stream-json out.jsonl into session_id, assistant_text, stop_reason, pending_tools, result, ended."""
    session_id = None
    assistant_text = ""
    stop_reason = None
    pending_tools = set()
    result = None

    try:
        f = open(transcript_path, encoding="utf-8")
    except FileNotFoundError:
        f = None

    if f is not None:
        with f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue

                sid = obj.get("session_id")
                if isinstance(sid, str) and sid:
                    session_id = sid

                typ = obj.get("type")
                if typ == "system" and obj.get("subtype") == "init":
                    # A resumed invocation starts a fresh turn; clear any prior turn's result.
                    assistant_text = ""
                    stop_reason = None
                    pending_tools.clear()
                    result = None
                elif typ == "assistant":
                    msg = obj.get("message")
                    if isinstance(msg, dict):
                        stop_reason = msg.get("stop_reason")
                        content = msg.get("content")
                        if isinstance(content, list):
                            texts = []
                            for block in content:
                                if not isinstance(block, dict):
                                    continue
                                btype = block.get("type")
                                if btype == "text" and isinstance(block.get("text"), str):
                                    texts.append(block["text"])
                                elif btype == "tool_use":
                                    tid = block.get("id")
                                    if isinstance(tid, str) and tid:
                                        pending_tools.add(tid)
                            assistant_text = "".join(texts)
                elif typ == "user":
                    msg = obj.get("message")
                    if isinstance(msg, dict):
                        content = msg.get("content")
                        if isinstance(content, list):
                            for block in content:
                                if isinstance(block, dict) and block.get("type") == "tool_result":
                                    tid = block.get("tool_use_id")
                                    if isinstance(tid, str) and tid:
                                        pending_tools.discard(tid)
                elif typ == "result":
                    result = obj

    # Turn-ended rule ported from an MIT-licensed session reader.
    ended = (result is not None) or (stop_reason == "end_turn" and not pending_tools)
    return {
        "session_id": session_id,
        "assistant_text": assistant_text,
        "stop_reason": stop_reason,
        "pending_tools": pending_tools,
        "result": result,
        "ended": ended,
    }


@contextmanager
def _run_lock(run_dir):
    """One run at a time: launch, status and send hold this, so a check and the spawn after it are atomic."""
    with open(os.path.join(run_dir, "lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


class ClaudeRunner:
    """Runner backed by headless `claude -p` sessions stored under $FACTORY_HOME/runs."""

    name = "claude"
    answerable = False  # nobody answers a headless run: waiting means it stopped

    def launch(self, brief, title, cwd=None):
        claude_bin, extra_args = _claude_command_config()
        ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        base_id = f"c-{ts}-{_slugify(title)}"
        runs_root = store.path("runs")
        store.mkdir(runs_root)

        idx = 0
        while True:
            run_id = base_id if idx == 0 else f"{base_id}-{idx + 1}"
            run_dir = os.path.join(runs_root, run_id)
            try:
                os.mkdir(run_dir, 0o700)
                os.chmod(run_dir, 0o700)
                break
            except FileExistsError:
                idx += 1

        with _run_lock(run_dir):
            work_cwd = os.path.abspath(cwd or os.getcwd())
            store.write_text(os.path.join("runs", run_id, "brief.txt"), brief)
            store.write_text(os.path.join("runs", run_id, "in.txt"), brief)
            _unlink_if_exists(os.path.join(run_dir, "exit"))
            proc = _spawn_wrapper(run_dir, work_cwd, claude_bin, extra_args)
            store.write(
                os.path.join("runs", run_id, "meta.json"),
                {
                    "title": title,
                    "cwd": work_cwd,
                    "started": store.now_iso(),
                    "pid": proc.pid,
                    "turns": 1,
                },
            )
        return run_id

    def status(self, run_id):
        run_dir = _run_dir(run_id)
        with _run_lock(run_dir):
            return self._status(run_dir, run_id)

    def _status(self, run_dir, run_id):
        exit_path = os.path.join(run_dir, "exit")
        if os.path.exists(exit_path):
            try:
                with open(exit_path, encoding="utf-8") as f:
                    code = int(f.read().strip())
            except (OSError, ValueError):
                return "failed"
            if code != 0:
                return "failed"
            info = read_transcript(os.path.join(run_dir, "out.jsonl"))
            res = info["result"]
            # no result line or an error: failed. Refused tool calls alone are not: the agent may have worked
            # around them, and each feature stage checks the real outcome (proto, PR, review status) itself
            if not info["ended"] or res is None or res.get("is_error") is True:
                return "failed"
            final_text = (
                res.get("result")
                if res is not None and isinstance(res.get("result"), str)
                else info["assistant_text"]
            )
            return "waiting" if _ends_with_question(final_text) else "done"

        meta = store.read(os.path.join("runs", run_id, "meta.json"), {})
        pid = meta.get("pid") if isinstance(meta, dict) else None
        if _pid_alive(pid):
            return "running"
        if os.path.exists(exit_path):  # the run ended between the two checks: read its result
            return self._status(run_dir, run_id)
        return "failed"

    def send(self, run_id, text, kind="message", label=None):
        claude_bin, extra_args = _claude_command_config()
        run_dir = _run_dir(run_id)
        with _run_lock(run_dir):
            if self._status(run_dir, run_id) == "running":
                raise FactoryError(f"run {run_id} is still running")
            info = read_transcript(os.path.join(run_dir, "out.jsonl"))
            session_id = info["session_id"]
            if not session_id:
                raise FactoryError(f"run {run_id} has no session_id in transcript")
            meta_rel = os.path.join("runs", run_id, "meta.json")
            meta = store.read(meta_rel, None)
            if not isinstance(meta, dict):
                raise FactoryError(f"missing or invalid meta.json for run {run_id}")
            work_cwd = meta.get("cwd") or os.getcwd()
            turns = (meta.get("turns") if type(meta.get("turns")) is int else 1) + 1
            store.write_text(os.path.join("runs", run_id, "in.txt"), text)
            _unlink_if_exists(os.path.join(run_dir, "exit"))
            proc = _spawn_wrapper(run_dir, work_cwd, claude_bin, [*extra_args, "--resume", session_id])
            meta["pid"] = proc.pid
            meta["turns"] = turns
            store.write(meta_rel, meta)

        entry = {
            "id": f"{run_id}-t{turns}",
            "thread": run_id,
            "text": text,
            "kind": kind,
            "state": "sent",
        }
        if label:
            entry["label"] = label
        return entry


BACKENDS = {"t3": T3Runner, "claude": ClaudeRunner}


def get():
    """Return an instance of the configured runner backend (default 't3')."""
    name = config.get("runner.backend") or "t3"
    cls = BACKENDS.get(name) if isinstance(name, str) else None
    if cls is None:
        raise FactoryError(f"unknown runner backend {name!r} (known: {', '.join(sorted(BACKENDS))})")
    return cls()


def launch_with_cwd(brief, title, cwd):
    """Launch a session via runner.get(), passing cwd when the backend accepts it."""
    r = get()
    kwargs = {}
    sig = inspect.signature(r.launch)
    if "cwd" in sig.parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        kwargs["cwd"] = cwd
    return r.launch(brief, title=title, **kwargs)
