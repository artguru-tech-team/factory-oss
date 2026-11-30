# Navigation: seven groups, one inbox

Status: prototype validated by the owner (nav v7). This file records what the
validation settled, so the build follows the prototype instead of re-deciding.

## Why

The old page had 13 sections and 26 sub-tabs. It showed nine different
"waiting on you" numbers, and two screens disagreed on the count of
unreleased PRs. Sub-tabs were not in the URL, and the phone bar broke at
390 px wide.

## The groups

| Group | Scope | Tabs (sub-tabs) |
|---|---|---|
| Inbox | all products | Waiting, History |
| Projects | one product or all | Cards, Board (Lanes, PM drafts, Signals), Lifecycle (Stages, Sweep, 7 gated stages*), Prototypes, Sprint (Sprint board, Priority, Fit check, Effort dial*), Suggestions† |
| Ship | one product or all | Intake (Queue, Rules and sweeps), PRs (Pipeline, Open PRs), Release (Per product, Unreleased), Comms (Timeline, Changelog, Email, Video, Approval, Rules), Day 7/30 |
| Agents | all products | Sessions, Roles (Org chart, Timeline 24 h), Skills, Autopilot, Supervisor, PM (Runs and chat, Rules), Growth (Today, Experiments, Steer, Runs, Sources), Support outputs (Content ideas, Sales FAQ, Battle cards, Help gaps) |
| Usage | all products | Tokens (By day, By agent, Sources), Quota (Accounts, Dispatcher read), Spend, Cost per PR‡, Metrics* |
| Health | all products | Jobs, Uptime*, Infra*, Incidents‡ |
| Settings | all products, behind the gear | General (Access and refresh‡, Office, Open source‡), Team‡, Policies‡ (Action levels‡, Review routing‡), Coverage |

Marks: `*` prototype, `†` in build, `‡` planned. A marked tab still opens. It
shows what the page will do, its mark, and a link to its project or
prototype. It never shows mock data as if it were measured.

## Decisions from validation

1. **One "waiting on you" number.** A single function counts the items that
   wait on the owner. The sidebar, the phone bar, the Inbox tab and every
   card read that function. Other screens link to the Inbox; they do not
   print their own count.
2. **Every place has a URL.** Route format: `#/<product>/<group>/<tab>[/<sub>]`.
   Old links (`#/<product>`, `#/<product>/roadmap`, `#/p/<id>`, ...) redirect
   to their new place, so bookmarks keep working.
3. **The project graph stays.** A project opens as a drawer from its card and
   keeps the burn-up: scope and merged units by day, today, the due date and
   the predicted finish. Each card shows a small version.
4. **Each product gets the same graph**, summed over its projects, with weekly
   velocity bars under it. "All products" shows one small chart per product.
5. **One forecast rule.** Velocity is the units merged in the last 7 days. No
   merge in 7 days means no forecast, said in words. A product's finish date
   is the latest finish date of its projects, never a pooled velocity. When
   some projects have no forecast, the product line says how many.
6. **"Everything shipped" is a state**, not an empty chart: it says so.
7. **Every page has "How to read this page"** help and tooltips on every
   number, badge and button whose meaning is not obvious from its label.
   Mock and measured data carry a label.
8. **The org chart keeps every role**, including the session roles
   (prototyper, builder, reviewer, simplifier, triage), with who each reports
   to, its jobs, its last 24 h, its sessions, skills and failure rate.
9. **Settings > Coverage** lists every group, tab and sub-tab with its mark,
   and answers "where did it go?" for each old section name.
10. **Escape closes** any open drawer or panel, the sprint panel included.

## Build units

1. Shell: groups, routes, redirects, the one waiting count, the phone bar,
   placeholders for marked tabs, Settings > Coverage.
2. Graphs: card sparkline, product burn-up with weekly velocity, the forecast
   rule above.
3. Sprint: Projects > Sprint with the board and the priority table; fit check
   and effort dial as marked placeholders.
4. Help: "How to read this page" and tooltips on every page, mock and
   measured labels.
5. Org: the session roles in the org chart.
