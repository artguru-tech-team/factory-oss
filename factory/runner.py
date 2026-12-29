"""Runner seam for launching, polling, and messaging agent sessions across backends."""
from contextlib import closing
from datetime import datetime, timezone
import json
import math
import os
import re
import shutil
import signal
import subprocess
import fcntl
import time
from contextlib import contextmanager

from . import assign, config, quota, relay, store, t3
from .store import FactoryError

STATES = ("running", "waiting", "done", "failed")
_MIN_DT = datetime.min.replace(tzinfo=timezone.utc)
DEFAULT_CLAUDE_BIN = "claude"
DEFAULT_OPENCODE_BIN = "opencode"
DEFAULT_CODEX_BIN = "codex"
# codex exec: edits inside the work dir; network on so git push and gh work (the pod is the outer sandbox)
DEFAULT_CODEX_ARGS = ("--sandbox", "workspace-write", "-c", "sandbox_workspace_write.network_access=true")
DEFAULT_CHAIN_COOLDOWN_MINUTES = 60
# Claude stream-json is silent while a tool runs (a long factory-test batch) or while it waits for a background
# sub-agent (up to CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS): the idle bound must sit above both
DEFAULT_IDLE_SECONDS = 3300
_IDLE_MARGIN_SECONDS = 600
DEFAULT_MAX_MINUTES = 240
_LIMIT_RE = re.compile(
    r"usage limit|quota|rate limit|insufficient credit|no capacity|(?<!\d)(?:429|402)(?!\d)",
    re.IGNORECASE,
)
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


def _claude_command_config():
    """Read and validate runner.claude.bin and runner.claude.args."""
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


def _opencode_command_config():
    """Read and validate runner.opencode.bin, .model (required) and .variant (optional)."""
    oc_bin = config.get("runner.opencode.bin")
    if oc_bin is None:
        oc_bin = DEFAULT_OPENCODE_BIN
    elif not isinstance(oc_bin, str) or not oc_bin.strip():
        raise FactoryError(f"bad runner.opencode.bin {oc_bin!r}: expected a command name or path")
    if shutil.which(oc_bin) is None:
        raise FactoryError(f"opencode binary {oc_bin!r} not found on PATH")

    model = config.get("runner.opencode.model")
    if not isinstance(model, str) or not model.strip():
        raise FactoryError("runner.opencode.model is required (run: factory config set runner.opencode.model provider/model)")
    variant = config.get("runner.opencode.variant")
    if variant is not None:
        if not isinstance(variant, str) or not variant.strip():
            raise FactoryError(f"bad runner.opencode.variant {variant!r}: expected a non-empty string")
        variant = variant.strip()
    return oc_bin, model.strip(), variant


def _opencode_argv(oc_bin, model, variant, work_cwd, run_dir, session_id=None):
    argv = [oc_bin, "run", "--format", "json", "-m", model]
    if variant:
        argv += ["--variant", variant]
    argv += ["--dir", work_cwd]
    if session_id:
        argv += ["--session", session_id]
    argv += ["-f", os.path.join(run_dir, "in.txt"), "Do the task in the attached file."]
    return argv


def _spawn_wrapper_argv(run_dir, work_cwd, argv):
    """Start a detached shell wrapper running argv with stdin/stdout/stderr redirected into run_dir."""
    cmd = ["sh", "-c", _WRAPPER_SH, "sh", *argv]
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


def _spawn_wrapper(run_dir, work_cwd, claude_bin, extra_args):
    """Start a detached shell wrapper running claude -p with stdin/stdout/stderr redirected into run_dir."""
    argv = [
        claude_bin, "-p", "--output-format", "stream-json", "--verbose",
        "--add-dir", store.path("protos"),  # the run reads prototypes; never the rest of the home (answers, keys)
        *extra_args,
    ]
    return _spawn_wrapper_argv(run_dir, work_cwd, argv)


def _meta_rel(run_id):
    return os.path.join("runs", run_id, "meta.json")


def _read_meta(run_id):
    try:
        meta = store.read(_meta_rel(run_id), {})
    except FactoryError:
        return {}
    return meta if isinstance(meta, dict) else {}


def _write_meta(run_id, meta):
    store.write(_meta_rel(run_id), meta)


def _positive_config_number(key, default):
    raw = config.get(key)
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    return val if math.isfinite(val) and val > 0 else default


def _default_idle_seconds():
    """3300 s, or the Claude background-wait ceiling plus a margin when that is higher."""
    try:
        ceiling = float(os.environ.get("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS", "")) / 1000
    except ValueError:
        ceiling = 0
    if not math.isfinite(ceiling) or ceiling <= 0:
        return DEFAULT_IDLE_SECONDS
    return max(DEFAULT_IDLE_SECONDS, ceiling + _IDLE_MARGIN_SECONDS)


def _iso_epoch(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _write_exit_file(run_dir, code):
    tmp = os.path.join(run_dir, "exit.killed.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(f"{code}\n")
    os.replace(tmp, os.path.join(run_dir, "exit"))


def _check_watchdog(run_dir, run_id):
    """Kill a live run that stopped writing output or ran too long. Return the kill reason or None."""
    meta = _read_meta(run_id)
    pid = meta.get("pid")
    if not _pid_alive(pid):
        return None
    now = time.time()
    started_ts = meta.get("started_ts")
    initialized = False
    if not isinstance(started_ts, (int, float)) or isinstance(started_ts, bool):
        started_ts = now
        meta["started_ts"] = started_ts
        initialized = True
    activity_ts = meta.get("activity_ts")
    if not isinstance(activity_ts, (int, float)) or isinstance(activity_ts, bool):
        activity_ts = started_ts
        meta["activity_ts"] = activity_ts
        initialized = True
    out_path = os.path.join(run_dir, "out.jsonl")
    try:
        size = os.path.getsize(out_path)
    except OSError:
        size = 0
    last_size = meta.get("out_size")
    if not isinstance(last_size, int) or isinstance(last_size, bool):
        last_size = size
        meta["out_size"] = size
        initialized = True
    if size > last_size:
        try:
            activity_ts = max(activity_ts, os.path.getmtime(out_path))
        except OSError:
            activity_ts = now
        meta["out_size"] = size
        meta["activity_ts"] = activity_ts
        initialized = True
    if initialized:
        _write_meta(run_id, meta)

    idle_seconds = _positive_config_number("runner.idle_seconds", _default_idle_seconds())
    max_minutes = _positive_config_number("runner.max_minutes", DEFAULT_MAX_MINUTES)
    reason = None
    if now - started_ts > max_minutes * 60:
        reason = "timeout"
    elif now - activity_ts > idle_seconds:
        reason = "idle"
    if reason is None:
        return None

    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        _write_exit_file(run_dir, 124)
    except OSError:
        pass
    meta = _read_meta(run_id)
    meta["killed"] = reason
    meta["exit_code"] = 124
    _write_meta(run_id, meta)
    return reason


def _tail_lines(path, max_bytes=65536):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read()
    except OSError:
        return []
    return data.decode("utf-8", errors="replace").splitlines()


def _is_error_event(line):
    """Only error events of out.jsonl count: tool output may quote code that says 'quota' or '429'."""
    try:
        obj = json.loads(line)
    except ValueError:
        return False
    if not isinstance(obj, dict):
        return False
    return (obj.get("type") in ("error", "turn.failed")  # codex exec --json reports failures as these two
            or (obj.get("type") == "result" and obj.get("is_error") is True))


def _find_limit_line(run_dir):
    for name in ("err.log", "out.jsonl"):
        for line in _tail_lines(os.path.join(run_dir, name)):
            stripped = line.strip()
            if not stripped or not _LIMIT_RE.search(stripped):
                continue
            if name == "out.jsonl" and not _is_error_event(stripped):
                continue
            return stripped[:200]
    return None


def _failed_status(run_dir, run_id, backend):
    """Record a quota-limit line from a failed run and mark its configured account/family out."""
    try:
        limit = _find_limit_line(run_dir)
    except Exception:
        limit = None
    if limit:
        meta = _read_meta(run_id)
        changed = False
        if meta.get("limit") != limit:
            meta["limit"] = limit
            changed = True
        account = family = None
        try:
            account = config.get(f"runner.{backend}.account")
            family = config.get(f"runner.{backend}.family")
        except Exception:
            pass
        if (isinstance(account, str) and account.strip() and isinstance(family, str) and family.strip()
                and not meta.get("limit_marked")):
            try:
                quota.set_mark(account.strip(), family.strip(), out=True, source="run", error=limit)
                meta["limit_marked"] = True
                changed = True
            except Exception:
                pass
        if changed:
            try:
                _write_meta(run_id, meta)
            except Exception:
                pass
    return "failed"


def read_opencode_transcript(transcript_path):
    """Parse opencode --format json events into session_id and the last assistant text."""
    session_id = None
    assistant_text = ""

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
                sid = None
                for container in (obj, obj.get("part"), obj.get("message"), obj.get("info")):
                    if not isinstance(container, dict):
                        continue
                    for key in ("sessionID", "session_id", "sessionId"):
                        value = container.get(key)
                        if isinstance(value, str) and value:
                            sid = value
                            break
                    if sid:
                        break
                if sid:
                    session_id = sid
                typ = obj.get("type")
                part = obj.get("part")
                text = None
                if typ == "text":
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        text = part["text"]
                    elif isinstance(obj.get("text"), str):
                        text = obj["text"]
                elif typ == "assistant" and isinstance(obj.get("message"), dict):
                    content = obj["message"].get("content")
                    if isinstance(content, list):
                        parts = [b.get("text") for b in content
                                 if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]
                        if parts:
                            text = "".join(parts)
                if text and text.strip():
                    assistant_text = text

    return {"session_id": session_id, "assistant_text": assistant_text}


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
            now_ts = time.time()
            proc = _spawn_wrapper(run_dir, work_cwd, claude_bin, extra_args)
            store.write(
                os.path.join("runs", run_id, "meta.json"),
                {
                    "title": title,
                    "cwd": work_cwd,
                    "started": store.now_iso(),
                    "started_ts": now_ts,
                    "activity_ts": now_ts,
                    "out_size": 0,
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
                return _failed_status(run_dir, run_id, "claude")
            if code != 0:
                return _failed_status(run_dir, run_id, "claude")
            info = read_transcript(os.path.join(run_dir, "out.jsonl"))
            res = info["result"]
            # no result line or an error: failed. Refused tool calls alone are not: the agent may have worked
            # around them, and each feature stage checks the real outcome (proto, PR, review status) itself
            if not info["ended"] or res is None or res.get("is_error") is True:
                return _failed_status(run_dir, run_id, "claude")
            final_text = (
                res.get("result")
                if res is not None and isinstance(res.get("result"), str)
                else info["assistant_text"]
            )
            return "waiting" if _ends_with_question(final_text) else "done"

        meta = _read_meta(run_id)
        pid = meta.get("pid")
        if _pid_alive(pid):
            if _check_watchdog(run_dir, run_id):
                return _failed_status(run_dir, run_id, "claude")
            return "running"
        if os.path.exists(exit_path):  # the run ended between the two checks: read its result
            return self._status(run_dir, run_id)
        return _failed_status(run_dir, run_id, "claude")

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
            now_ts = time.time()
            try:
                out_size = os.path.getsize(os.path.join(run_dir, "out.jsonl"))
            except OSError:
                out_size = 0
            proc = _spawn_wrapper(run_dir, work_cwd, claude_bin, [*extra_args, "--resume", session_id])
            meta["pid"] = proc.pid
            meta["turns"] = turns
            meta["started_ts"] = now_ts
            meta["activity_ts"] = now_ts
            meta["out_size"] = out_size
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


class OpenCodeRunner:
    """Runner backed by headless `opencode run --format json` sessions stored under $FACTORY_HOME/runs."""

    name = "opencode"
    answerable = False

    def launch(self, brief, title, cwd=None):
        oc_bin, model, variant = _opencode_command_config()
        ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        base_id = f"o-{ts}-{_slugify(title)}"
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
            now_ts = time.time()
            argv = _opencode_argv(oc_bin, model, variant, work_cwd, run_dir)
            proc = _spawn_wrapper_argv(run_dir, work_cwd, argv)
            meta = {
                "title": title,
                "cwd": work_cwd,
                "started": store.now_iso(),
                "started_ts": now_ts,
                "activity_ts": now_ts,
                "out_size": 0,
                "pid": proc.pid,
                "turns": 1,
                "model": model,
            }
            if variant:
                meta["variant"] = variant
            store.write(os.path.join("runs", run_id, "meta.json"), meta)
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
                return _failed_status(run_dir, run_id, "opencode")
            if code != 0:
                return _failed_status(run_dir, run_id, "opencode")
            info = read_opencode_transcript(os.path.join(run_dir, "out.jsonl"))
            if not info["assistant_text"].strip():
                return _failed_status(run_dir, run_id, "opencode")
            return "done"

        meta = _read_meta(run_id)
        pid = meta.get("pid")
        if _pid_alive(pid):
            if _check_watchdog(run_dir, run_id):
                return _failed_status(run_dir, run_id, "opencode")
            return "running"
        if os.path.exists(exit_path):
            return self._status(run_dir, run_id)
        return _failed_status(run_dir, run_id, "opencode")

    def send(self, run_id, text, kind="message", label=None):
        oc_bin, model, variant = _opencode_command_config()
        run_dir = _run_dir(run_id)
        with _run_lock(run_dir):
            if self._status(run_dir, run_id) == "running":
                raise FactoryError(f"run {run_id} is still running")
            info = read_opencode_transcript(os.path.join(run_dir, "out.jsonl"))
            session_id = info["session_id"]
            if not session_id:
                raise FactoryError(f"run {run_id} has no session_id in transcript")
            meta = store.read(os.path.join("runs", run_id, "meta.json"), None)
            if not isinstance(meta, dict):
                raise FactoryError(f"missing or invalid meta.json for run {run_id}")
            work_cwd = meta.get("cwd") or os.getcwd()
            turns = (meta.get("turns") if type(meta.get("turns")) is int else 1) + 1
            store.write_text(os.path.join("runs", run_id, "in.txt"), text)
            _unlink_if_exists(os.path.join(run_dir, "exit"))
            now_ts = time.time()
            try:
                out_size = os.path.getsize(os.path.join(run_dir, "out.jsonl"))
            except OSError:
                out_size = 0
            argv = _opencode_argv(oc_bin, model, variant, work_cwd, run_dir, session_id=session_id)
            proc = _spawn_wrapper_argv(run_dir, work_cwd, argv)
            meta["pid"] = proc.pid
            meta["turns"] = turns
            meta["started_ts"] = now_ts
            meta["activity_ts"] = now_ts
            meta["out_size"] = out_size
            store.write(os.path.join("runs", run_id, "meta.json"), meta)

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


def _codex_command_config():
    """Read and validate runner.codex.bin, .model, .effort (optional) and .args (JSON list, optional)."""
    cx_bin = config.get("runner.codex.bin")
    if cx_bin is None:
        cx_bin = DEFAULT_CODEX_BIN
    elif not isinstance(cx_bin, str) or not cx_bin.strip():
        raise FactoryError(f"bad runner.codex.bin {cx_bin!r}: expected a command name or path")
    if shutil.which(cx_bin) is None:
        raise FactoryError(f"codex binary {cx_bin!r} not found on PATH")
    picked = {}
    for key in ("model", "effort"):
        val = config.get(f"runner.codex.{key}")
        if val is not None and (not isinstance(val, str) or not val.strip()):
            raise FactoryError(f"bad runner.codex.{key} {val!r}: expected a non-empty string")
        picked[key] = val.strip() if isinstance(val, str) else None
    args = config.get("runner.codex.args")
    if args is None:
        args = list(DEFAULT_CODEX_ARGS)
    elif not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise FactoryError(f"bad runner.codex.args {args!r}: expected a JSON list of strings")
    return cx_bin, picked["model"], picked["effort"], list(args)


def _codex_resume_args(args):
    """`codex exec resume` has no --sandbox flag: carry the sandbox choice over as a config override."""
    out, i = [], 0
    while i < len(args):
        if args[i] in ("-s", "--sandbox") and i + 1 < len(args):
            out += ["-c", f'sandbox_mode="{args[i + 1]}"']
            i += 2
            continue
        out.append(args[i])
        i += 1
    return out


def _codex_argv(cx_bin, model, effort, args, session_id=None):
    """The prompt is read from stdin (the wrapper feeds in.txt): `-` says so explicitly."""
    argv = [cx_bin, "exec"]
    if session_id:
        argv += ["resume", "--json", *_codex_resume_args(args)]
    else:
        argv += ["--json", "--skip-git-repo-check", *args]
    if model:
        argv += ["-m", model]
    if effort:
        argv += ["--effort", effort]
    if session_id:
        argv.append(session_id)
    argv.append("-")
    return argv


def read_codex_transcript(transcript_path):
    """Parse `codex exec --json` events: thread id, last agent message, whether the turn completed or failed."""
    info = {"session_id": None, "assistant_text": "", "ended": False, "failed": False}
    try:
        f = open(transcript_path, encoding="utf-8")
    except FileNotFoundError:
        return info
    with f:
        for line in f:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            typ = obj.get("type")
            if typ == "thread.started" and isinstance(obj.get("thread_id"), str) and obj["thread_id"]:
                info["session_id"] = obj["thread_id"]
            elif typ == "turn.started":
                info["ended"] = info["failed"] = False  # a resumed turn starts over
            elif typ == "turn.completed":
                info["ended"] = True
            elif typ in ("turn.failed", "error"):
                info["failed"] = True
            elif typ == "item.completed":
                item = obj.get("item")
                if (isinstance(item, dict) and item.get("type") == "agent_message"
                        and isinstance(item.get("text"), str) and item["text"].strip()):
                    info["assistant_text"] = item["text"]
    return info


def _new_run_dir(prefix, title):
    ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    base_id = f"{prefix}-{ts}-{_slugify(title)}"
    runs_root = store.path("runs")
    store.mkdir(runs_root)
    idx = 0
    while True:
        run_id = base_id if idx == 0 else f"{base_id}-{idx + 1}"
        run_dir = os.path.join(runs_root, run_id)
        try:
            os.mkdir(run_dir, 0o700)
            os.chmod(run_dir, 0o700)
            return run_id, run_dir
        except FileExistsError:
            idx += 1


class CodexRunner:
    """Runner backed by headless `codex exec --json` sessions (ChatGPT plan login) stored under $FACTORY_HOME/runs.

    Same wrapper, watchdog and quota detection as the opencode backend."""

    name = "codex"
    answerable = False

    def launch(self, brief, title, cwd=None):
        cx_bin, model, effort, args = _codex_command_config()
        run_id, run_dir = _new_run_dir("x", title)
        with _run_lock(run_dir):
            work_cwd = os.path.abspath(cwd or os.getcwd())
            store.write_text(os.path.join("runs", run_id, "brief.txt"), brief)
            store.write_text(os.path.join("runs", run_id, "in.txt"), brief)
            _unlink_if_exists(os.path.join(run_dir, "exit"))
            now_ts = time.time()
            proc = _spawn_wrapper_argv(run_dir, work_cwd, _codex_argv(cx_bin, model, effort, args))
            meta = {"title": title, "cwd": work_cwd, "started": store.now_iso(), "started_ts": now_ts,
                    "activity_ts": now_ts, "out_size": 0, "pid": proc.pid, "turns": 1}
            if model:
                meta["model"] = model
            if effort:
                meta["effort"] = effort
            store.write(os.path.join("runs", run_id, "meta.json"), meta)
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
                return _failed_status(run_dir, run_id, "codex")
            info = read_codex_transcript(os.path.join(run_dir, "out.jsonl"))
            if code != 0 or info["failed"] or not info["ended"] or not info["assistant_text"].strip():
                return _failed_status(run_dir, run_id, "codex")
            return "done"
        meta = _read_meta(run_id)
        if _pid_alive(meta.get("pid")):
            if _check_watchdog(run_dir, run_id):
                return _failed_status(run_dir, run_id, "codex")
            return "running"
        if os.path.exists(exit_path):
            return self._status(run_dir, run_id)
        return _failed_status(run_dir, run_id, "codex")

    def send(self, run_id, text, kind="message", label=None):
        cx_bin, model, effort, args = _codex_command_config()
        run_dir = _run_dir(run_id)
        with _run_lock(run_dir):
            if self._status(run_dir, run_id) == "running":
                raise FactoryError(f"run {run_id} is still running")
            session_id = read_codex_transcript(os.path.join(run_dir, "out.jsonl"))["session_id"]
            if not session_id:
                raise FactoryError(f"run {run_id} has no thread id in transcript")
            meta = store.read(os.path.join("runs", run_id, "meta.json"), None)
            if not isinstance(meta, dict):
                raise FactoryError(f"missing or invalid meta.json for run {run_id}")
            work_cwd = meta.get("cwd") or os.getcwd()
            turns = (meta.get("turns") if type(meta.get("turns")) is int else 1) + 1
            store.write_text(os.path.join("runs", run_id, "in.txt"), text)
            _unlink_if_exists(os.path.join(run_dir, "exit"))
            try:
                out_size = os.path.getsize(os.path.join(run_dir, "out.jsonl"))
            except OSError:
                out_size = 0
            now_ts = time.time()
            proc = _spawn_wrapper_argv(run_dir, work_cwd,
                                       _codex_argv(cx_bin, model, effort, args, session_id=session_id))
            meta.update(pid=proc.pid, turns=turns, started_ts=now_ts, activity_ts=now_ts, out_size=out_size)
            store.write(os.path.join("runs", run_id, "meta.json"), meta)
        entry = {"id": f"{run_id}-t{turns}", "thread": run_id, "text": text, "kind": kind, "state": "sent"}
        if label:
            entry["label"] = label
        return entry


_PREFIXES = {"c": "claude", "o": "opencode", "x": "codex"}
# put before the brief relaunched on the next backend: the work dir already holds the previous backend's work
HANDOFF_NOTE = ("A previous engine stopped on a usage limit in the middle of this task. This work dir already holds "
                "its work: read it first (git status, git diff, git log, the current branch, any open PR) and carry "
                "on from there. Do not start over and do not discard or redo what is already done.\n\n")
_CHAIN_OUT_REL = os.path.join("runs", "chain-out.json")


def _chain_config():
    names = config.get("runner.chain")
    if (not isinstance(names, list) or not names
            or not all(isinstance(n, str) and n in _PREFIXES.values() for n in names)):
        raise FactoryError(f"bad runner.chain {names!r}: expected a JSON list drawn from "
                           f"{', '.join(sorted(_PREFIXES.values()))} (e.g. [\"codex\", \"claude\"])")
    return names


class ChainRunner:
    """Headless backends in order (`runner.chain`). Never waits for a quota: a backend whose run fails on a quota or
    rate limit is set aside for `runner.chain.cooldown_minutes`, and the same brief is relaunched at once, in the
    same work dir, on the next backend. The chain run id stays the same for the feature."""

    name = "chain"
    answerable = False

    @staticmethod
    def _backend(name):
        return BACKENDS[name]()

    @staticmethod
    def _cooling(now=None):
        now = now or time.time()
        try:
            data = store.read(_CHAIN_OUT_REL, {})
        except FactoryError:
            data = {}
        return {k: v for k, v in (data.items() if isinstance(data, dict) else ())
                if isinstance(v, (int, float)) and v > now}

    def _set_aside(self, name):
        minutes = _positive_config_number("runner.chain.cooldown_minutes", DEFAULT_CHAIN_COOLDOWN_MINUTES)
        with store.lock(".chain-out.lock"):  # never the default lock: a caller may already hold it
            data = self._cooling()
            data[name] = time.time() + minutes * 60
            store.write(_CHAIN_OUT_REL, data)

    def _start(self, names, brief, title, cwd, tried):
        cooling = self._cooling()
        errors = []
        for name in names:
            if name in tried or name in cooling:
                continue
            try:
                return name, self._backend(name).launch(brief, title, cwd=cwd)
            except FactoryError as e:  # binary missing or not configured: try the next one
                errors.append(f"{name}: {e}")
                tried.append(name)
        detail = "; ".join(errors) or "every backend is cooling down after a quota limit"
        raise FactoryError(f"no runner backend could start ({detail})")

    def launch(self, brief, title, cwd=None):
        names = _chain_config()
        run_id, run_dir = _new_run_dir("k", title)
        work_cwd = os.path.abspath(cwd or os.getcwd())
        tried = []
        with _run_lock(run_dir):
            name, inner = self._start(names, brief, title, work_cwd, tried)
            store.write_text(os.path.join("runs", run_id, "brief.txt"), brief)
            _write_meta(run_id, {"title": title, "cwd": work_cwd, "started": store.now_iso(), "chain": names,
                                 "backend": name, "inner": inner, "tried": tried + [name], "handoffs": []})
        return run_id

    @staticmethod
    def _launched_elsewhere(run_id):
        """A run started before runner.backend became `chain` (c-, o-, x-): its own backend still owns it."""
        prefix = str(run_id).split("-", 1)[0]
        return BACKENDS[_PREFIXES[prefix]]() if prefix in _PREFIXES else None

    def status(self, run_id):
        other = self._launched_elsewhere(run_id)
        if other is not None:
            return other.status(run_id)
        run_dir = _run_dir(run_id)
        with _run_lock(run_dir):
            return self._status(run_id)

    def _status(self, run_id):
        meta = _read_meta(run_id)
        name, inner = meta.get("backend"), meta.get("inner")
        if name not in BACKENDS or not isinstance(inner, str):
            return "failed"
        st = self._backend(name).status(inner)
        if st != "failed" or not _read_meta(inner).get("limit"):
            return st
        # quota or rate limit: never wait, hand the same brief to the next backend now
        self._set_aside(name)
        tried = list(meta.get("tried") or [name])
        try:
            with open(store.path("runs", run_id, "brief.txt"), encoding="utf-8") as f:
                brief = f.read()
            nxt, nxt_inner = self._start(meta.get("chain") or _chain_config(), HANDOFF_NOTE + brief,
                                         meta.get("title") or run_id,
                                         meta.get("cwd"), tried)
        except FactoryError:
            return "failed"
        meta.update(backend=nxt, inner=nxt_inner, tried=tried + [nxt],
                    handoffs=list(meta.get("handoffs") or []) + [{"from": name, "run": inner, "at": store.now_iso(),
                                                                   "limit": _read_meta(inner).get("limit")}])
        _write_meta(run_id, meta)
        return "running"

    def send(self, run_id, text, kind="message", label=None):
        other = self._launched_elsewhere(run_id)
        if other is not None:
            return other.send(run_id, text, kind=kind, label=label)
        meta = _read_meta(run_id)
        name, inner = meta.get("backend"), meta.get("inner")
        if name not in BACKENDS or not isinstance(inner, str):
            raise FactoryError(f"run {run_id} has no live backend")
        entry = self._backend(name).send(inner, text, kind=kind, label=label)
        return {**entry, "thread": run_id}


BACKENDS = {"t3": T3Runner, "claude": ClaudeRunner, "opencode": OpenCodeRunner, "codex": CodexRunner,
            "chain": ChainRunner}


def get():
    """Return an instance of the configured runner backend (default 't3')."""
    name = config.get("runner.backend") or "t3"
    cls = BACKENDS.get(name) if isinstance(name, str) else None
    if cls is None:
        raise FactoryError(f"unknown runner backend {name!r} (known: {', '.join(sorted(BACKENDS))})")
    return cls()
