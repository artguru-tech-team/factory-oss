# Roadmap fit: where each roadmap item lands

The validated dashboard prototype had a seventeenth screen, Settings > Roadmap fit,
with this table. It is a table about one roadmap, so on any other instance it would
be wrong or empty. It is not a screen: the dashboard has 16 screens plus the two
owner-only Today tabs (see [nav-groups.md](nav-groups.md)), and this table lives
here.

**The rule.** A new roadmap item fills a slot in this table. It lands in a tab,
a section or a drawer that exists. A new group or tab needs an owner decision.

Stages are as validated in the prototype. They show where an item was expected to
land, not whether it has shipped; the roadmap holds the current stage. Screens that
now exist are written with their built names.

| Roadmap item | Stage in the prototype | Lands in |
|---|---|---|
| Multi-tenant instances | Now, phase 1 | Instance and person picker (top left), Today per person, Settings > People & instances |
| Send an inbox item to a team member | In a project | Today row, "Send to...". Today > Delegated and Worker queue |
| Action levels | Next | Settings > Policies, and "Make it a policy" in Today |
| Quickstart demo | Next | A demo instance in the picker. Settings > Products & sources checklist |
| Version-checked source adapters | Next | Settings > Products & sources |
| Dashboard key in a cookie | Next | Settings > People & instances (Access and refresh) |
| SEO projects | Next | Pipeline > Launch & grow, as loops |
| Agent hygiene, supervisor as code, event log | Next, later | Agents > Live state, no new screen |
| Growth lane, PM phase 2 and 3, feature suggestions | Later | Pipeline > Flow, Idea column |
| Decision quality | Later | Today check-ins, Today > Decisions hit rate, Factory > Metrics |
| Factory metrics | Later | Factory > Metrics |
| Quota board, spend budgets | Later | Factory > Spend & quota |
| Incident lane, uptime monitors, infra lane, rollback drill | Later | Factory > Health |
| Autopilot: a session proposes its goal | Later | Agents > Autopilot |
| Code split: JavaScript out of `factory.html` | Later | One file per group in `template/ui/`, inlined by the build |
