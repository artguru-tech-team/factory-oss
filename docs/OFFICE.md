# Office

The Office page, its public copy, suggestions and votes, and the Office on more machines.

## Office

The Office is a real factory page served at `/office` from `site/office.html` when installed via `factory office install <file.html>`.

- `GET /office` serves `site/office.html` with Content-Security-Policy supporting inline module scripts. When not installed, it returns 404 with an installation hint.
- Public copy: `factory build` also writes `site-public/office-public.json` from an allowlist: per agent only a hashed id, product, state (`running`, `waiting`, `stalled`, or `idle` for a done or failed agent that ended in the last 6 h, labelled "Between tasks on <product>" whichever way it ended; older done and failed rows, quota, unknown rows, tasks whose first word is `probe`, and rows without a thread or hc, are dropped; idle agents come last, newest `since` first, at most 4 per product), provider name and a generic label from a fixed table. When the public step fails the build publishes an empty office instead of keeping the old feed. Only products listed in `office.publicProducts` appear (none until it is set): `factory config set office.publicProducts '["app", ...]' --as-json`.
- Public tower: the same feed carries `projects` (`{id: {name, product}}`: open projects of public products, so a project's name is public once its product is) and a `project` on each agent (that id, or null for the product's own room). To keep a project's name private, list it in `office.hiddenProjects`: `factory config set office.hiddenProjects '["project-id"]' --as-json`; its agents then show in the product's own room. Fail closed: while the key is unset, or holds anything but a list of strings, no project is shown and the build warns; `'[]'` shows every open project. The build also warns about a listed id that no dashboard project has. Names longer than 40 characters are cut. Optional `brand` (`{name, logo?}`) is the tower's roof sign and flag: `office.brand.name` (at most 24 characters) and `office.brand.logo`, a `data:image/png;base64,` (or webp, svg+xml) URI (valid base64, nothing after it) of at most 100000 characters, since the public page loads no image from another host.
- Suggestions and votes: `factory office serve-suggest` (default `127.0.0.1:3047`, stdlib, JSON only, same CSP and frame-ancestors as the public server, never imports the dashboard server) serves `GET /suggest/ideas.json` (id, product, text, status, votes, created_at — allowlist only, never an email or a hash, cached 30 s), `POST /suggest/idea` (`{product, text, email?}`, body at most 2 KB, text 10-500 characters, configured public products only, a honeypot field, at most 5 ideas per IP hash per hour; clean ideas are public at once, held ones only to their sender) and `POST /suggest/vote` (`{idea_id, token, on}`, at most 60 votes per account per hour, one vote per idea per account, a second click removes it). The store is `suggestions.db` in the state dir; the CLI is `factory suggestions` (above).
- Vote sign-in: a visitor votes with their account on that product, so the product signs them in. The feed's `products[key].voteUrl` (config `office.voteUrl.<product>`, an https URL; anything else is skipped with a build warning, and a key no public product has warns like a typo) is where the office sends "Sign in with <product>", appending `return` (its own address) and `state` (a random value it stores first). That endpoint asks its user to log in if needed, then redirects back to `return` — validated against the office's public address, never an open redirect, or the token would leak in the fragment — with `#suggest-token=<token>&suggest-state=<state>`, echoing `state` only when it is `[A-Za-z0-9_-]{16,128}`; the office accepts the token only when the echoed value matches the one it stored, so a link carrying someone else's token does not sign its visitor in. A token is `<payload>.<sig>`: payload the compact JSON `{"product":"<key>","uid":"<user id>","exp":<unix seconds, about 1 h ahead>}` as base64url without padding, `sig` HMAC-SHA256 over the payload string with the key `suggest-vote-key-<product>` (`factory secret set suggest-vote-key-<product>`, the value moved out of band), also base64url without padding. The service checks signature, product, expiry and idea, derives `account_hash` = HMAC of `product:uid` with `.suggest-salt`, and stores no raw user id. `suggest_serve.make_vote_token` is the reference signer for ports and tests. Products framed on their own site can instead send the same token to a framed office with `postMessage`, origin-checked on both sides.
- Suggestions first look: `POST /suggest/idea` (`factory office serve-suggest`) answers 201 with `look`: `{"fit", "effort", "source": "jev"}` for a public idea, `null` for a held idea (no model call) or when the look is off, capped or failed. One call to the Jev model at `api.typesafe.ai` per public idea; it receives only the product key, the idea text and the public roadmap titles, and the reply is built from fixed strings (the model's own text is never shown). Fit is "Close to a planned item: <title>" (probability 0.5 or more), "Not on the public roadmap yet." or "No public roadmap for this product yet."; effort is one of five fixed labels. Config: `office.publicRoadmap.<product>` (JSON list of short public titles, at most 30, each at most 120 characters: `factory config set office.publicRoadmap.app '["Dark mode"]' --as-json`), `office.firstLook.enabled` (default on; only true, 1, yes or on keep it on, any other value is the kill switch), `office.firstLook.dailyMax` (default 300 calls per UTC day, counted in memory, reset on restart; a value that is not a whole number 0 or more means 0, off). A roadmap title named "none" is dropped, since that word is the "no item" answer. Secret: `typesafe-key` (`factory secret set typesafe-key`). The visitor waits at most 3 s for it (a wall-clock limit, also for a slow or stalled upstream; at most 4 calls run at once and a fifth fails at once), redirects are not followed, and a failure only logs `first look failed: <reason>` to stderr (the exception class, or a fixed reason such as a missing secret). The fit is an AI estimate the idea text can steer, not a check by the team.

- `GET /api/office` returns `site/office.json` (assembled during `factory build` with machine identity and agents in state `done` older than 1 h dropped) merged with a live `inbox` array of open items from `inbox.json`.
- `GET /api/threads/<thread-id>/messages?limit=40` (owner only: for a team member the Office cannot open that session's terminal) returns read-only conversation history (`[{"role": "user"|"assistant", "text": "...", "at": "..."}]`, oldest first, last `limit` up to 200) for a known T3 thread without making model calls.
- Answers and messages from the Office go through the same `/api/answers` and `/api/messages` endpoints as the dashboard.


## Office: more machines

Extra machines (laptops, desktops) running their own T3 can push their agent rows to the VPS every minute through the Cloudflare tunnel with a Cloudflare Access service token and a per-machine push token.

### Setup on the VPS

0. Once, in Cloudflare Zero Trust: create a service token, then a second self-hosted Access app for
   `<your-host>/api/machines` with one Service Auth policy that includes only that token. A path app
   wins over the dashboard app, so the token opens nothing else. Give the factory its audience:
```sh
factory config set access.machine_aud "<machines app AUD tag>"
```
A token from that app is never a person: it can only push agents.

1. Register the machine:
```sh
factory machine add <id> --label <label>
```
The command generates a random push token, stores only its SHA-256 hash in `machines.json`, and prints the token once to stdout.

2. Save the push token in your password manager (Bitwarden).

To rotate the push token later:
```sh
factory machine add <id> --rotate
```

List or remove machines:
```sh
factory machine list
factory machine remove <id>
```

### Setup on each extra machine

1. Store the credentials in the local factory secrets:
```sh
echo '<push-token>' | factory secret set machine-push-token
echo '<client-id>' | factory secret set access-client-id
echo '<client-secret>' | factory secret set access-client-secret
```

2. Add the cron job to crontab (`deploy/collector-crontab.txt`):
```cron
* * * * * factory collect push --url https://<host> --machine <id> >> ~/.factory/collect.log 2>&1 # factory-collect
```
