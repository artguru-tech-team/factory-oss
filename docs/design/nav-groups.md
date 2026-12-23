# Navigation: five groups, one inbox

Status: built. The prototype was validated by the owner (nav v7), and this file
records what the validation settled so the build follows it instead of
re-deciding. The last phase (setup checklist and cleanup) is in, so the page has
its final structure: five groups, 18 tabs and 59 addresses (a tab, or a pill or
section inside one).

## Why

The old page had 13 sections and 26 sub-tabs. It showed nine different
"waiting on you" numbers, and two screens disagreed on the count of
unreleased PRs. Sub-tabs were not in the URL, and the phone bar broke at
390 px wide.

## The groups

Four groups in the sidebar, Settings below them, and all five in the phone bar.

| Group | Tabs (pills, or sections of a one-page tab) |
|---|---|
| Today | Waiting on me, Delegated and Worker queue (owner only), Decisions |
| Pipeline | Flow (Items, PM drafts, Suggestions†, Intake queue, Unreleased), Projects (Burn-up, Roadmap), Launch & grow (Releases, Changelog, Coming next, Release plans, Comms, Comms changelog, Email, Video, Approval, Experiments) |
| Agents | Live (Control, Sessions), Team (Org chart, Timeline 24 h, Supervisor, PM, Growth today, Growth history, Growth runs, Content ideas, Sales FAQ, Battle cards, Help gaps), Autopilot |
| Factory | Metrics*, Spend & quota (Spend, Quota, Dispatcher read, By day, By agent, By PR & issue, Token sources, Cost per PR), Health (Jobs, Uptime, Infra*, Incidents‡) |
| Settings | Policies (Action levels, Review routing, Intake rules, Comms rules, PM rules, Growth steering), People & instances (By person, Matrix, Access and refresh‡), Products & sources (Setup checklist, Products, Metric sources), Skills, Where did it go? |

The 18 tabs are the validated prototype's 16 plus Delegated and Worker queue,
which the send-an-item feature added under Today (owner only). The prototype's
17th screen, Roadmap fit, is not a screen: it is a table about one roadmap and
would be wrong on any other instance, so it lives in
[roadmap-fit.md](roadmap-fit.md).

Marks: `*` prototype, `†` in build, `‡` planned. A marked tab still opens. It
shows what the page will do, its mark, and a link to its project or
prototype. It never shows mock data as if it were measured.

Most pills are the screens of the earlier seven-group layout, one each. Today
and Pipeline are composed: Today adds "Broke since yesterday" and "Shipped this
week", Flow holds the lifecycle, sprint, signal, prototype, fit and open-PR
screens in its drawers, and Releases adds the growth loops.
[p6-moved-actions.md](p6-moved-actions.md) lists where each of their buttons went.

Five tabs are one page: Agents > Live, Agents > Team, Factory > Spend & quota,
Factory > Health and Settings > Policies. Their entries in the table are not
pills. Each is a section of the page with the same address, and an old link
scrolls to it. On Team, "Org chart" and "Timeline 24 h" are sections and the
other eight open a role drawer (Supervisor, Product manager, Growth, Support
sweep). The factory PM's talk box is the Ask panel with the "Factory PM"
context. "PM rules" lands on Action levels.
[p7-moved-actions.md](p7-moved-actions.md) lists where each button went.

### A new instance

A `FACTORY_HOME` with no product still builds its page (`factory build` used to
stop with "no products yet"). The page then opens on Settings > Products &
sources, not on an empty Today, and Today says there is no product yet and links
there. Every other screen shows an honest empty state: no number it does not
have, no empty panel, no loading state that never ends.
`tests/test_empty_browser.mjs` visits every address of that instance at 1280 px
and 390 px and fails on a console error, an empty panel, `undefined` or `NaN`.

Products & sources has three sections:

1. **Setup checklist.** The checks of `factory doctor`, failing ones first. Each
   row says passes, not set up (optional) or fix this, with the check's own
   message and, where the message does not already say it, how to fix it. The
   checks can read the network (`gh`), so `factory/doctor.py` keeps the last run
   in `doctor.json`. `GET /api/doctor` returns it and never runs a check. The
   first visit on an instance that never ran them starts one run, and Refresh
   (`POST /api/doctor`) runs them again. Both are owner only.
2. **Products.** What the instance works on, with its project count; with none,
   the command that adds the first.
3. **Metric sources.** The growth agent's source for each product (the old
   Agents > Growth > Sources screen).

### Where did it go?

Settings > Where did it go? has two tables: the map of every group, tab and pill
with its mark, and a row for every screen of the earlier layouts. The second one
is built from `OLD_WAY` in `template/factory.html`: each row is the old name,
what it held, the old view, and a note when the screen is gone (`Removed`, or
`Office button`). The link in a row opens that old view through the same
redirects a bookmark uses, so a row and a bookmark always agree.
`tests/test_empty_browser.mjs` fails when one of the 70 views of the seven-group
layout has no row, or a row opens a screen that renders nothing.

### Where this lives in `template/factory.html`

`GROUPS` is the only place a screen has an address. Each pill names its *view*,
the screen's path in the earlier layout (`ship/prs/list`). The view still picks
what renders (`navView`, `navSyncState`, `HOW_TO_READ`), and `hrefOf` takes a
view and returns today's URL, so moving a screen means moving one line of
`GROUPS`. `ROUTES` (view to place) is built from it, `OLD_VIEWS` adds the
paths that are no view of their own, and `MOVED` names the screens that are now
part of another one, with the drawer to open there. `ONE_PAGE` names the tabs
that draw all their screens at once (`template/ui/agents.js`).
`tests/test_nav_browser.mjs` lists every old path and its new one.

## Decisions from validation

1. **One "waiting on you" number.** A single function counts the items that
   wait on the owner. The sidebar, the phone bar, Today and every card read
   that function. Other screens link to Today; they do not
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
9. **Settings > Where did it go?** lists every group, tab and pill with its
   mark, and answers "where did it go?" for every old section and screen name.
10. **Escape closes** any open drawer or panel.

## Build units

1. Shell: groups, routes, redirects, the one waiting count, the phone bar,
   placeholders for marked tabs, Settings > Coverage (now Where did it go?).
2. Graphs: card sparkline, product burn-up with weekly velocity, the forecast
   rule above.
3. Sprint: Projects > Sprint with the board and the priority table; fit check
   and effort dial as marked placeholders. (Replaced by Flow in the next pass.)
4. Help: "How to read this page" and tooltips on every page, mock and
   measured labels.
5. Org: the session roles in the org chart.
