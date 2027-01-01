#!/usr/bin/env python3
"""PreToolUse (Bash): refuse a PR merge unless the PR head SHA carries the commit
status factory/review=success, posted when the review loop is clean.

The status is per SHA: a push after the review leaves the new head without it,
so the merge is refused again. Covers `gh pr merge` (incl. --auto) and
`gh api .../pulls/<n>/merge`.

A merge must run as its own command: one next to ; && | ( ) or a substitution is
refused, since a scraper cannot follow how those regroup words.

Note: scrapes the command string; a merge built from shell variables, run inside
`bash -c` or `$(...)`, sent through `gh api graphql`, or from another tool (curl,
the GitHub UI) slips through. With no review.trusted set, the trusted login is the
gh user, which proves the status was posted, not that a separate reviewer posted it.
"""
import json, os, re, shlex, subprocess, sys

CONTEXT = 'factory/review'
REPO_FLAG = re.compile(r'^(?:--repo|-[dmrs]*R)(=?)(.*)$')  # -R x, -Rx, -R=x, -sR x, --repo x, --repo=x
# a command that changes the repo gh resolves (cd, GH_REPO) must name the repo explicitly
REPO_SHIFT = re.compile(r'(?:^|[\s;&|(])(?:cd|pushd)\s|\bGH_REPO=|\bGH_HOST=')
# git refs hold no whitespace but may hold ; , | ) ]: read to the next space, then drop the writer's one trailing ;
BASE_RE = re.compile(r'(?:^|[\s(\[,;|])base[:=]\s*(\S+)')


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


# A merge is checked only when it runs as its own command: a shell scraper cannot follow every way
# ; && | ( ) and substitutions regroup words, so a merge next to any of them is refused outright.
PUNCT = frozenset(';&|()\n')
# A redirection, outside quotes (group 1: kept). 2>&1 and >&- stand alone; the others (>, >|, &>, >&, <) take a file
# (group 2: set when one follows). Their & is not a separator, and they also end a word: --squash>log. An operator where
# the file should be stays, as in >(cmd), so a merge next to it is refused
REDIRECT = re.compile(r'''('[^']*'|"(?:\\[\s\S]|[^"\\])*"|\\[\s\S])|(?:(?<!\S)(?:\d+|\{\w+(?:\[\S+?\])?\})(?=[<>]))?'''
                      r'''(?:[<>]&[ \t]*(?:-|\d+-?(?=[\s;&|()<>]|$))|(?:&>>?|>&|<&|<>|<{1,3}|>[>|]?)(?:(?=[ \t\r]*[;&|()\n])|()))''')
GH_MERGE = re.compile(r'\bgh\b[\s\S]*\bmerge\b|pulls/\d+/merge', re.I)
# flags of `gh pr merge` that take the next word as their value (-sb x: it may end a group of short flags):
# that word is not the PR
TAKES_NEXT = re.compile(r'--(?:repo|subject|body|body-file|author-email|match-head-commit)|-[dmrs]*[RtbFA]')


class Unparsed(Exception):
    """The command cannot be split like the shell would: deny, never guess."""


def is_gh(word):
    return os.path.basename(word).lower() in ('gh', 'gh.exe')


def words(cmd):
    """The command's words like the shell splits them (quotes kept whole, backslash-newline joined,
    redirections dropped with their file), with operators as their own tokens. None when it cannot be split and
    holds no gh merge. No comment handling: shlex would also cut mid-word (a#b), bash does not."""
    # \0, which no command can hold, marks a redirection whose file is the next word
    text = cmd.replace('\0', '').replace('\\\n', ' ')
    text = REDIRECT.sub(lambda m: m[1] or (' ' if m[2] is None else ' \0 '), text).strip()
    lex = shlex.shlex(text, posix=True, punctuation_chars=''.join(sorted(PUNCT)))
    lex.whitespace, lex.whitespace_split, lex.commenters = ' \t\r', True, ''
    try:
        found, file = [], False
        for x in lex:
            # gh is kept: the > may end a comment line, '# save it >\', and then gh is a command
            if x != '\0' and (not file or is_gh(x)):
                found.append(x)
            file = x == '\0'
        return found
    except ValueError as e:
        # an apostrophe in a heredoc body or a comment: only a possible gh merge must be refused
        if GH_MERGE.search(cmd):
            raise Unparsed(str(e))
        return None


def targets(cmd):
    """Yield (repo or None, pr or None) for the merge in the command. A merge naming several repos or
    numbers yields each pair, so every one must be reviewed. Raises Unparsed for a merge that does
    not run as its own command."""
    w = words(cmd)
    if w is None:
        return
    found = list(_merges([x.strip('`') for x in w if x != 'rtk']))  # rtk: a command proxy some setups prefix
    if found and any((x and set(x) <= PUNCT) or '`' in x for x in w):
        raise Unparsed('a merge must run as its own command, without ; && || | & ( ) or substitutions')
    yield from found


def _merges(w):
    for i in range(len(w)):
        if not is_gh(w[i]):
            continue
        k, repo = i + 1, None
        while (f := repo_flag(w, k)):
            repo, k = f
        if w[k:k + 1] == ['pr']:  # gh also takes -R between pr and its subcommand
            k += 1
            while (f := repo_flag(w, k)):
                repo, k = f
            if w[k:k + 1] != ['merge']:
                continue
            rest = w[k + 1:]
            # Every repo and number the words name: a '# -R other' comment or a value flag the list
            # misses must not pick which one is checked, so each one is (fails closed).
            # The first plain word is the PR for gh, also when it is a branch name.
            repos, prs, first, value = [repo] if repo else [], [], True, False
            for j, a in enumerate(rest):
                # a value takes no value itself: in -t '>' 43 the PR is 43
                value = j > 0 and not value and bool(TAKES_NEXT.fullmatch(rest[j - 1]))
                if value:
                    continue
                if f := repo_flag(rest, j):
                    repos.append(f[0])
                elif m := re.fullmatch(r'https://github\.com/([^/]+/[^/]+)/pull/(\d+)\S*', a):
                    repos.append(m.group(1))
                    prs.append(m.group(2))
                    first = False
                elif a and not a.startswith('-'):
                    if first or re.fullmatch(r'\d+', a):
                        prs.append(a)
                    first = False
            for r in dict.fromkeys(repos or [None]):
                for n in dict.fromkeys(prs or [None]):
                    yield r, n
        elif w[k:k + 1] == ['api']:
            for a in w[k + 1:]:
                if m := re.search(r'repos/([^/]+/[^/]+)/pulls/(\d+)/merge\b', a):
                    yield m.group(1), m.group(2)


def main():
    p = json.load(sys.stdin)
    if p.get('tool_name') != 'Bash':
        out()
    cmd = (p.get('tool_input') or {}).get('command', '')
    if 'merge' not in cmd:
        out()
    try:
        found = list(targets(cmd))
    except Unparsed as e:
        out('deny', f'Merge blocked: {e}. Run the merge alone, with the PR number and -R owner/repo, '
                    'then run the other commands separately.')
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
            base = info.get('baseRefName') or ''
            full = re.match(r'https://github\.com/([^/]+/[^/]+)/pull/', url).group(1)
            # Full list, newest first; the combined endpoint keeps only the newest per context.
            st = json.loads(gh('api', f'repos/{full}/commits/{sha}/statuses?per_page=100'))
        except Exception as e:  # cannot verify = cannot merge
            out('deny', f'Merge blocked: could not verify the review status ({e}). '
                        'Pass the PR number and -R owner/repo explicitly and retry.')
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
        main()
    except SystemExit:
        raise
    except Exception as e:  # fail closed: an error exit would let the command run
        out('deny', f'Merge gate error: {e}')
