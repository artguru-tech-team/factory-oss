# Instances

One factory machine can run several instances. Each instance has its own people, products, projects, Today
items, decisions and policies, and a person sees only the instances they belong to. This page is the operator's
guide. How the cron jobs run per instance is in [CRONS.md](CRONS.md#several-instances).

## Turn instances on

```sh
factory instances init --name "Demo instance"
```

The machine's home becomes instance #1, with the id `main`. The command writes `instances.json` and nothing
else: no file moves and no data changes. It needs a team with an owner in the config first, and it refuses
otherwise. Restart `factory serve` afterwards: the running server isolates requests by instance only after a
restart. Until you run `init`, the factory runs as one instance, as it always did.
A test (`tests/test_instances_migration_drill.py`) builds a home with data, runs `init` and an `add`, and checks
that instance #1 reads the same data as before.

## Add an instance

From the machine:

```sh
factory instances add acme-studio --name "Acme Studio" \
  --owner-email owner@example.com --owner-name "Acme owner" --product app
```

An owner of instance #1 can also create one from the page (Settings > People & instances). Only instance #1
offers that form.

The new instance lives in `<home>/instances/<id>`. Its home starts with its owner as the only person, its first
product, and the built-in default policies. Unless you pass `--no-sample` (or uncheck "Add sample items,
projects and an agent" on the page), it also gets sample Today items, projects and one agent, and Today shows
a Starter content banner. The owner
removes them with the banner's button or `factory --instance acme-studio sample remove`, or keeps them with
`sample keep`. A sample project that already holds real work (an open item, a plan, a PR, an update) is kept
open with its agent. The banner's message says that a used sample project stays open, without naming it; the
CLI prints only `ok: sample content removed`.

`factory instances list` and `factory instances show <id>` print the registry. The commands that run on an
added instance, with `factory --instance <id> ...` or `FACTORY_INSTANCE=<id>`, are `answers`, `board`, `config`, `events`,
`levels`, `loop`, `plan`, `product`, `project`, `proto`, `resolve`, `sample`, `secret`, `share` (but not
`share serve`), `snooze`, `update`, `upload` and `whoami` (`INSTANCE_COMMANDS` in `factory/cli.py`). Every other
command uses the machine and refuses `--instance`; the error lists the ones that take it.

Shared prototype links: one `factory share serve` serves the links of every instance, and `share.url` is read from
instance #1's config. Each link, its `.share-key` and its invite codes stay in their own instance's home.

## People and roles

Each instance has its own people. A person's instance role is `owner`, `member` or `viewer`, and per project
`pm`, `reviewer` or `viewer`. Owners invite, change roles and remove people in Settings > People & instances.
An instance always keeps at least one owner. A person who belongs to several instances switches with the
instance picker; the server refuses (403) any request for an instance the person does not belong to.

## GitHub access

Instance #1 uses the machine's GitHub login. An added instance never does: it reaches GitHub only through `gh`
with its own token, which the operator saves with

```sh
factory --instance acme-studio secret set github-token   # the token on stdin
```

Without a token, its jobs make no GitHub call, and its page shows no pull request or board data. `factory
doctor` checks only the machine's login, so it does not report a missing instance token. Every other command
that `sources.run` would start (git included) is refused on an added instance.

## Model access (inbox rewrites)

Instance #1 rewrites inbox items with the machine's `claude` login. An added instance never does: it calls `claude`
with its own Anthropic API key and an empty temporary `HOME`, which the operator saves with

```sh
factory --instance acme-studio secret set anthropic-api-key   # the key on stdin
```

Without a key, its items keep the agent's text and its page shows no Rewrite button. Its `inbox.rewrite.command` and
`runner.claude.bin` are ignored: it only ever runs `claude` from the server's `PATH`,
with `--setting-sources user`, from that empty temporary directory, with git context and auto memory off, so it reads and sends no CLAUDE.md,
path or git status of the machine's directory tree (its home sits inside it).
