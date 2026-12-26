# Instances

One factory machine can run several instances. Each instance has its own people, products, projects, Today
items, decisions and policies, and a person sees only the instances they belong to. This page is the operator's
guide. How the cron jobs run per instance is in [CRONS.md](CRONS.md#several-instances).

## Turn instances on

```sh
factory instances init --name "Demo instance"
```

The machine's home becomes instance #1, with the id `main`. The command writes `instances.json` and nothing
else: no file moves and no data changes. Until you run it, the factory runs as one instance, as it always did.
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
product, and the built-in default policies. Unless you pass `--no-sample` (or uncheck seeding on the page), it
also gets sample Today items, projects and one agent, and Today shows a Starter content banner. The owner
removes them with the banner's button or `factory --instance acme-studio sample remove`, or keeps them with
`sample keep`. A sample project that already holds real work is kept, and the command says so.

`factory instances list` and `factory instances show <id>` print the registry. Any command runs on an added
instance with `factory --instance <id> ...` or `FACTORY_INSTANCE=<id>`. Commands that read the machine (`serve`,
`build`, `quota`, `cron sync` and others) refuse `--instance`.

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

Without a token, its jobs make no GitHub call and its page says what is missing. `factory doctor` names the
command too. Every other command that `sources.run` would start (git included) is refused on an added instance.
