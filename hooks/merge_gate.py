#!/usr/bin/env python3
"""PreToolUse (Bash, PowerShell and T3 Code's merge tool): refuse a PR merge unless the PR head SHA carries the commit
status factory/review=success, posted when the review loop is clean.

The status is per SHA: a push after the review leaves the new head without it,
so the merge is refused again. Covers `gh pr merge` (incl. --auto),
`gh api .../pulls/<n>/merge` and T3 Code's `pull_request_merge` tool.
`gh api .../pulls/<n>/merge-async` is refused: it can merge a whole stack of PRs.
Only the head at that moment is checked: when GitHub merges later (`gh pr merge --auto`,
or a base branch with a merge queue), it may merge a newer push that nothing here saw.
PowerShell is not parsed: a command there that names both `gh` and `merge` is refused.
A branch protection rule or ruleset requiring factory/review is the server-side control
for what this cannot see.

Note: scrapes the command string; a merge built from shell variables, run inside
`bash -c` or `$(...)`, sent through `gh api graphql`, or from another tool (curl,
the GitHub UI) slips through. With no review.trusted set, the trusted login is the
gh user, which proves the status was posted, not that a separate reviewer posted it.
"""
import json, os, re, shlex, subprocess, sys

CONTEXT = 'factory/review'
T3_MERGE = 'mcp__t3-code__pull_request_merge'  # keep in step with the matcher in hooks.json
REPO_FLAG = re.compile(r'^(?:--repo|-[A-Za-z]*R)(=?)(.*)$')  # -R x, -Rx, -R=x, -sR x, --repo x, --repo=x
# a command that changes the repo gh resolves (cd, GH_REPO) must name the repo explicitly
REPO_SHIFT = re.compile(r'(?:^|[\s;&|(])(?:cd|pushd)\s|\bGH_REPO=|\bGH_HOST=')
# git refs hold no whitespace but may hold ; , | ) ]: read to the next space, then drop the writer's one trailing ;
BASE_RE = re.compile(r'(?:^|[\s(\[,;|])base[:=]\s*(\S+)')
# the path of a merge-async call, not a text or a field (key=...) that mentions one
MERGE_ASYNC = re.compile(r'''[^\s="']*repos/[^/\s]+/[^/\s]+/pulls/[^/]+/merge-async(?![\w-])''')


def reviewed_base(desc):
    """Return the base branch recorded in a factory/review status description, or None."""
    if not isinstance(desc, str) or not desc:
        return None
    for m in BASE_RE.finditer(desc):
        base = re.sub(r"[;,|)\]]$", "", m.group(1))
        if base:
            return base
    return None


def repo_flag(words, k):
    """(repo, next index) when words[k] is a -R/--repo flag, else None."""
    m = REPO_FLAG.match(words[k]) if k < len(words) else None
    if not m:
        return None
    if m.group(1) or m.group(2):
        return m.group(2), k + 1
    return (words[k + 1] if k + 1 < len(words) else None), k + 2


def out(decision=None, reason=''):
    if decision:
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                                 'permissionDecision': decision,
                                                 'permissionDecisionReason': reason}}))
    sys.exit(0)


def gh(*args):
    r = subprocess.run(['gh', *args], capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    return r.stdout


def _logins(text):
    """Logins from a JSON list or a comma-separated string."""
    try:
        v = json.loads(text)
    except ValueError:
        v = text.split(',')
    if isinstance(v, str):
        v = v.split(',')
    if not isinstance(v, list):
        return set()
    return {str(x).strip() for x in v if str(x).strip()}


def trusted_accounts():
    """Trusted GitHub logins: env FACTORY_REVIEW_TRUSTED, else config review.trusted, else the gh user.
    Raises when the config cannot be read, or is set but names no login: the gate must not widen trust."""
    home = os.environ.get('FACTORY_HOME')
    if home and not os.path.isdir(os.path.expanduser(home)):
        raise RuntimeError(f'FACTORY_HOME {home!r} is not a directory')
    env = os.environ.get('FACTORY_REVIEW_TRUSTED', '')
    if env.strip():
        logins = _logins(env)
        if not logins:
            raise RuntimeError('FACTORY_REVIEW_TRUSTED names no login')
        return logins
    try:
        r = subprocess.run(['factory', 'config', 'get', 'review.trusted'],
                           capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        r = None  # no factory CLI on PATH: no config to read
    if r is not None and r.returncode == 0:
        logins = _logins(r.stdout)
        if not logins:
            raise RuntimeError('config review.trusted is set but names no login')
        return logins
    if r is not None and 'not set' not in (r.stderr or ''):
        raise RuntimeError('cannot read config review.trusted (is FACTORY_HOME set in this environment?): '
                           + (r.stderr or r.stdout).strip()[:200])
    login = gh('api', 'user', '-q', '.login').strip()
    if not login:
        raise RuntimeError('no gh login')
    return {login}


def case_gate(repo, url, sha, cwd=None):
    """The reason a PR linked to acceptance cases may not merge yet (`factory proto cases gate`), or None.
    Fails closed: only a machine with no factory at all (no CLI on PATH, no FACTORY_HOME, no ~/.factory) has no cases to check."""
    pr = url.rstrip('/').rsplit('/', 1)[-1]
    try:
        r = subprocess.run(['factory', 'proto', 'cases', 'gate', f'{repo}#{pr}', sha],
                           capture_output=True, text=True, timeout=30, cwd=cwd)
    except FileNotFoundError:  # the live CLI reads ~/.factory when FACTORY_HOME is unset
        if os.environ.get('FACTORY_HOME') or os.path.isdir(os.path.expanduser('~/.factory')):
            return 'could not check the acceptance cases: a factory home exists but no factory CLI is on PATH'
        return None
    if r.returncode == 0:
        return None
    if r.returncode == 3:
        return (r.stdout or r.stderr).strip().removeprefix('blocked: ')[:400]
    return f'could not check the acceptance cases ({(r.stderr or r.stdout).strip()[:200]})'


def targets(cmd):
    """Yield (repo or None, pr or None) for every merge found in the command."""
    for seg in re.split(r'&&|\|\||;|\||\n', cmd):
        try:
            w = shlex.split(seg)
        except ValueError:
            w = seg.split()
        w = [x.strip('()') for x in w if x != 'rtk']  # rtk: a command proxy some setups prefix
        for i in range(len(w)):
            if os.path.basename(w[i]) != 'gh':
                continue
            k, repo = i + 1, None
            while (f := repo_flag(w, k)):
                repo, k = f
            if w[k:k + 2] == ['pr', 'merge']:
                rest, pr = w[k + 2:], None
                for j, a in enumerate(rest):
                    if f := repo_flag(rest, j):
                        repo = f[0]
                    elif re.fullmatch(r'\d+', a) and (j == 0 or rest[j - 1] not in ('-R', '--repo', '-t', '--subject', '-b', '--body')):
                        pr = pr or a
                    elif m := re.fullmatch(r'https://github\.com/([^/]+/[^/]+)/pull/(\d+)\S*', a):
                        repo, pr = m.group(1), m.group(2)
                yield repo, pr
            elif w[k:k + 1] == ['api']:
                for a in w[k + 1:]:
                    if MERGE_ASYNC.match(a):
                        out('deny', 'Merge blocked: `merge-async` can also merge the PRs below the one it names, and those '
                                    'are not checked. Run `gh pr merge <number> -R <owner/repo>` for each PR, lowest first.')
                    if m := re.search(r'repos/([^/]+/[^/]+)/pulls/(\d+)/merge\b', a):
                        yield m.group(1), m.group(2)


def names_a_merge(ps):
    """Whether a PowerShell command names both gh and a merge ("-" joins words: --merged, gh-pages)."""
    ps = ps.lower().replace('`', '')
    ps += '\n' + re.sub(r"""["']""", '', ps)  # quotes may split a word: me"rge"
    if not re.search(r'(?<![\w-])gh(?![\w-])', ps):
        return False
    return bool(re.search(r'(?<![\w-])merge(?![\w-])', ps)
                or 'pulls/' in ps and re.search(r'/merge-async(?![\w/-])', ps))  # not a repo of that name


def t3_target(args):
    """(repo, pr) of a T3 Code merge call. Denies a call that leaves open which PR it merges: T3 would
    fill the gap from its own checkout, which may not be this one. Also denies `stack`, which merges layers
    never checked here, and `auto`, which lets GitHub merge a later push that was never reviewed."""
    if args.get('stack'):
        out('deny', 'Merge blocked: a stack merge also merges the PRs below this one, and the gate checks one PR '
                    'at a time. Merge each layer on its own, lowest first, without `stack`.')
    if args.get('auto'):
        out('deny', 'Merge blocked: with `auto`, GitHub merges later, and a commit pushed in between would be merged '
                    'without a review. Wait until the checks pass, then merge without `auto`.')
    repo, pr = str(args.get('repository') or ''), str(args.get('number') or '')
    if not re.fullmatch(r'[\w.-]+/[\w.-]+', repo) or not re.fullmatch(r'[0-9]+', pr):
        out('deny', 'Merge blocked: the call does not say which PR it merges. '
                    'Pass `repository` as owner/repo and `number`, and retry.')
    return repo, pr


def main():
    p = json.load(sys.stdin)
    tool, args, cmd, expected = p.get('tool_name'), p.get('tool_input') or {}, '', None
    if tool == 'PowerShell':  # not parsed: refused on the two words alone
        if names_a_merge(str(args.get('command') or '')):
            out('deny', 'Merge blocked: merges are not checked in PowerShell, so they are refused there. '
                        'Run `gh pr merge <number> -R <owner/repo>` in the Bash tool, or use T3 Code\'s merge tool, '
                        'where the review status is checked. If neither is available, ask the owner to merge on GitHub. '
                        'If the command does not merge a PR, reword or split it so it does not mention both words.')
        out()
    if tool == T3_MERGE:
        found, expected = [t3_target(args)], str(args.get('expectedHeadSha') or '')
    else:
        cmd = args.get('command', '') if tool == 'Bash' else ''
        found = list(targets(cmd)) if 'merge' in re.sub(r"""["'\\]""", '', cmd) else []
    if not found:
        out()
    if REPO_SHIFT.search(cmd) and any(not repo for repo, _ in found):
        out('deny', 'Merge blocked: the command changes the repo gh uses (cd, GH_REPO). '
                    'Pass the PR number and -R owner/repo explicitly and retry.')
    try:
        trusted = trusted_accounts()
    except Exception as e:  # cannot tell who is trusted = cannot merge
        out('deny', f'Merge blocked: no trusted reviewer login ({e}). Set review.trusted or FACTORY_REVIEW_TRUSTED.')
    cwd = p.get('cwd') or None
    for repo, pr in found:
        try:
            args = ['pr', 'view'] + ([pr] if pr else []) + (['-R', repo] if repo else [])
            # cwd matters when the repo or PR is implied by the current branch.
            r = subprocess.run(['gh', *args, '--json', 'headRefOid,url,baseRefName'], capture_output=True,
                               text=True, timeout=30, cwd=cwd)
            if r.returncode:
                raise RuntimeError((r.stderr or r.stdout).strip()[:300])
            info = json.loads(r.stdout)
            sha, url = info['headRefOid'], info['url']
            if expected is not None and expected.lower() != sha.lower():  # T3 merges expectedHeadSha: check that same commit
                out('deny', f'Merge blocked: expectedHeadSha is not the head of {url} ({sha}). '
                            'Read the PR again and pass its current full head SHA.')
            base = info.get('baseRefName') or ''
            full = re.match(r'https://github\.com/([^/]+/[^/]+)/pull/', url).group(1)
            # Full list, newest first; the combined endpoint keeps only the newest per context.
            st = json.loads(gh('api', f'repos/{full}/commits/{sha}/statuses?per_page=100'))
        except Exception as e:  # cannot verify = cannot merge
            hint = 'Check `repository` and `number`' if tool == T3_MERGE else 'Pass the PR number and -R owner/repo explicitly'
            out('deny', f'Merge blocked: could not verify the review status ({e}). {hint} and retry.')
        mine = [s for s in st if s.get('context') == CONTEXT]
        newest = mine[0] if mine else {}
        ok = newest.get('state') == 'success' and (newest.get('creator') or {}).get('login') in trusted
        if not ok:
            out('deny', f'Merge blocked: {url} head {sha[:8]} has no {CONTEXT}=success status from a trusted account (newest {CONTEXT} entry must be success). '
                        'Every PR gets the review loop in skills/factory-policies/SKILL.md; post '
                        f'{CONTEXT}=success on the exact head SHA when the loop is clean. A push after '
                        'the review needs a new round.')
        gate = case_gate(full, url, sha, cwd)
        if gate:
            out('deny', f'Merge blocked: {gate}. Run the spec lens of the review loop on {sha[:8]} and record it '
                        'with `factory review record ... --lens spec`.')
        rev_base = reviewed_base(newest.get('description'))
        if rev_base and rev_base != base:
            out('deny', f'Merge blocked: {url} head {sha[:8]} was reviewed against base {rev_base!r}, '
                        f'but the PR now targets {base or "unknown"!r}. Re-run the review against '
                        f'{base or "the new base"!r} and post {CONTEXT}=success again.')
    out()


if __name__ == '__main__':
    try:
        sys.stdin.reconfigure(encoding='utf-8')  # Claude Code writes UTF-8; Windows would read cp1252
        main()
    except SystemExit:
        raise
    except Exception as e:  # fail closed: an error exit would let the command run
        out('deny', f'Merge gate error: {e}')
