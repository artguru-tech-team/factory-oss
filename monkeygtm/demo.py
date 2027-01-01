"""Fill an empty MonkeyGTM with made-up products, so you can click around without connecting anything.

    python demo.py                      # writes state/gtm.db (refuses if you already have products)
    bin/gtm serve --no-schedule         # http://127.0.0.1:3050

Every product, person and number below is invented. Agents start paused, so no button can start one until you press Resume.
Emails and automatic runs are switched off.
"""
import datetime as dt
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from gtm import chaser, control, crm, db, growth, notify, posts, scheduler, team  # noqa: E402

NOW = dt.datetime.now().astimezone()
random.seed(7)


def ago(**kw) -> str:
    return (NOW - dt.timedelta(**kw)).isoformat(timespec="seconds")


def day(n: int) -> str:
    return (NOW.date() + dt.timedelta(days=n)).isoformat()


def sql(q: str, *args) -> None:
    with db.tx() as c:
        c.execute(q, args)


def numbers(pid: str, price: float, **metrics) -> None:
    """60 days per metric, from its first value to its last, with noise and quieter weekends."""
    rows = []
    for metric, (first, last) in metrics.items():
        for i in range(60):
            d = NOW.date() - dt.timedelta(days=59 - i)
            v = (first + (last - first) * i / 59) * (0.7 if d.weekday() > 4 else 1.0) * random.uniform(0.82, 1.18)
            rows.append((metric, d.isoformat(), round(v)))
            if metric == "sales":
                rows.append(("revenue", d.isoformat(), round(v) * price))
    with db.tx() as c:
        growth.upsert(c, pid, rows)


def owner_steps(minutes: int, *steps, details: str = "") -> str:
    return f"## To do (~{minutes} min)\n" + "\n".join(f"- [ ] {s}" for s in steps) + "\n- [ ] Press **Mark done**" + (
        f"\n\n## Details\n{details}" if details else "")


def main() -> None:
    if db.products():
        sys.exit("this database already has products: demo.py only fills an empty one")
    scheduler.set_config(enabled=False)
    chaser.set_config(enabled=False)
    notify.set_config(enabled=False)

    for pid, name, prefix, tagline, target in (
            ("acme", "Acme", "ACM", "Grinders for people who like good coffee", 120),
            ("globex", "Globex", "GLO", "Invoices that chase themselves", 90),
            ("initech", "Initech", "INI", "Status pages for tiny teams", 60)):
        db.product_add(pid, name, prefix=prefix, url=f"https://{pid}.example")
        db.product_update(pid, tagline=tagline, stage="growing", goalMetric="sales", goalTarget=target, goalDue=day(38))
    numbers("acme", 89, sessions=(210, 640), organic_clicks=(60, 260), organic_impressions=(3100, 9800), sales=(1.2, 4.6))
    numbers("globex", 29, sessions=(160, 380), organic_clicks=(35, 120), organic_impressions=(1900, 5200), sales=(0.9, 3.1))
    numbers("initech", 12, sessions=(90, 310), organic_clicks=(12, 95), organic_impressions=(700, 3900), sales=(0.4, 2.2))

    guides = db.project_add("acme", "Grind-size guides", kind="experiment", status="active", health="on_track", channel="SEO",
                            hypothesis="If we publish one guide per brew method, searches for grind size become sales.",
                            metric="Organic clicks", unit="clicks/day", baseline=60, target=300, dueDate=day(24))["key"]
    pages = db.project_add("globex", "Late-payment letter templates", kind="campaign", status="active", health="at_risk",
                           channel="SEO", metric="Signups", baseline=0, target=40, dueDate=day(17))["key"]
    db.project_add("initech", "Open-source launch", kind="campaign", status="planned", channel="Launch", metric="Stars", target=500)
    for key, values in ((guides, (64, 92, 131, 170, 214, 248)), (pages, (1, 3, 6, 9, 11, 12))):
        for i, v in enumerate(values):
            db.metric_add(key, v, date=day(-7 * (len(values) - 1 - i)), source="demo")

    task = lambda pid, title, **f: db.task_add(pid, title, actor=f.pop("by", "strategist"), **f)["key"]
    task("acme", "Record a 20-second clip of the new grinder", status="owner", assignee="owner", priority=1, projectId=guides, dueDate=day(1),
         description=owner_steps(5, "Film the grinder from the side, phone held upright", "Drop the file in the shared folder",
                                 details="The Editor needs it for the pour-over reel. No talking, natural light."))
    task("globex", "Reply to the reviewer in the app store", status="owner", assignee="owner", priority=2,
         description=owner_steps(3, "Open the review thread", "Paste the reply from Details", details="```\nThanks for the review! CSV export ships on Friday.\n```"))
    task("acme", "Newsletter: which grinder for which brew", status="review", agent="builder", priority=2, projectId=guides,
         description="**If you approve:** it goes to 1,840 subscribers tomorrow at 09:00.\n\nSubject: *You're probably grinding too fine*")
    task("globex", "Pricing page: annual plan first", status="review", agent="builder", priority=2,
         description="**If you approve:** the annual plan becomes the default tab. Prices don't change.")
    task("acme", "Write the French-press grind guide", status="in_progress", agent="builder", priority=1, projectId=guides, labels="seo")
    task("initech", "Compare page: hosted or self-hosted", status="in_progress", agent="builder", priority=2, labels="seo")
    for pid, title, who, project in (("acme", "Link the guides from the shop pages", "builder", guides), ("globex", "Fix the slow signup form on mobile", "builder", None),
                                     ("globex", "Three more letter templates", "builder", pages), ("initech", "Find 10 changelogs we can learn from", "scout", None)):
        task(pid, title, status="todo", agent=who, priority=2, **({"projectId": project} if project else {}))
    for pid, title in (("acme", "Quiz: find your grind size"), ("acme", "Compare hand and electric grinders"), ("globex", "Free late-fee calculator"),
                       ("globex", "Guide: how to ask twice, politely"), ("initech", "Uptime badge people can embed"), ("initech", "Post-mortem template")):
        task(pid, title, agent="builder", priority=3)
    for hours, pid, title, link in ((3, "acme", "Published the espresso grind guide", "/guides/espresso"), (7, "globex", "Letter template: first reminder", "/letters/first-reminder"),
                                    (11, "initech", "Fixed the broken RSS feed", "/feed"), (26, "acme", "Shorter titles on 12 product pages", "/shop"),
                                    (52, "globex", "Signup form: 3 fields instead of 7", "/signup")):
        key = task(pid, title, status="done", agent="builder", link=f"https://{pid}.example{link}", by="builder")
        sql("UPDATE tasks SET completed_at=?, updated_at=?, created_at=? WHERE key=?", ago(hours=hours), ago(hours=hours), ago(hours=hours + 30), key)

    db.decision_add("acme", "Run a two-week test on coffee forums?", options=[("a", "Yes, 5 answers a week"), ("b", "Not now")], reco="a",
                    why="23 threads this month ask which grinder to buy.", effort="You: 10 min a week · Agents: 3 h", impact="10 to 20 sales (guess)", actor="strategist",
                    body="The Community agent drafts, you approve each answer. We stop if two get removed.")
    db.decision_add("initech", "Set the first goal: stars or paying teams?", options=[("a", "20 paying teams by spring"), ("b", "500 stars first")], reco="a",
                    why="Stars don't tell us whether anyone would pay.", effort="You: 1 min", impact="Everything else is ranked by it", actor="strategist")
    db.decision_add("globex", "Add a late-fee table for 12 countries", options=[("a", "Go"), ("b", "Skip")], reco="a", auto=True,
                    why="Agent-only, free, and easy to undo.", effort="You: 0 min · Agents: 4 h", impact="+300 visits a month (guess)", actor="strategist")

    crm.set_product("acme", on=True, target=8, kinds=["partner", "press", "creator"], brief="Baristas who teach, small coffee magazines")
    people = (("Nora Lindqvist", "Head barista and trainer", "Example Coffee School", "partner", 9, "Teaches grind size every week and has no grinder partner."),
              ("Tomas Adeyemi", "Editor", "The Example Brew", "press", 8, "Runs a yearly grinder round-up, next one in spring."),
              ("Priya Raman", "Home-brewing videos", "Example Pour", "creator", 8, "Her viewers ask which grinder she uses in every video."),
              ("Jonas Weber", "Owner", "Example Roasters", "partner", 7, "Sells beans online, sends buyers elsewhere for grinders."),
              ("Mei Tanaka", "Writer", "Example Kitchen", "press", 6, "Writes gift guides."))
    leads = [crm.add("acme", name, why, "https://example.com/team", headline=f"{role}, {company}", company=company, role=role, kind=kind, fit=fit,
                     angle="Open with their last piece.")["key"] for name, role, company, kind, fit, why in people]
    for key in leads[:3]:
        crm.move(key, "approve")
    crm.draft(leads[0], "Hi Nora, your class on dialling in espresso is the clearest I've seen. Would you try our grinder with your next group? "
                        "I'd send one, no strings.", next_step="Send, then wait 5 days")
    crm.draft(leads[1], "Hi Tomas, I make a small burr grinder. Is the spring round-up still open?")
    crm.move(leads[1], "sent")

    made = (("acme", "The 18-second grind", "acme-1.jpg", "big-number", 8, 9, "Clean. More like this."), ("acme", "Blade or burr", "acme-2.jpg", "versus", 7, 8, "The dots explain it at once."),
            ("globex", "It asked three times", "globex-1.jpg", "ui-mock", 8, 9, "Shows the product. Yes."), ("globex", "Who still owes you?", "globex-2.jpg", "question", 7, None, ""),
            ("initech", "One bad Tuesday", "initech-1.jpg", "chart", 7, None, ""), ("initech", "Down? Say so.", "initech-2.jpg", "type-poster", 8, None, ""))
    for i, (pid, title, image, layout, own, score, note) in enumerate(made):
        key = posts.post_add(pid, title, f"{title} → {pid}.example", [str(HERE / "demo" / image)], layout=layout, self_score=own,
                             image_source="code-only", auto_schedule=False)["key"]
        if score:
            posts.score(key, score, note)
        sql("UPDATE posts SET created_at=? WHERE key=?", ago(hours=5 * (len(made) - i)), key)

    for text, kind, pid, who in (("Short titles win: every guide over 60 characters lost clicks", "win", "acme", "analyst"), ("Never open a post with the logo", "pref", "all", "designer"),
                                 ("Gift-guide writers answer in October, not December", "fact", "acme", "connector"), ("Long letters flop: people copy the 4-line ones", "flop", "globex", "analyst")):
        team.learn(pid, text, kind=kind, author=who)
    team.say("What should I do first today?")
    team.say("The grinder clip (5 min). Two guides and a reel wait for it. After that, two approvals in Quick wins.", author="reporter")
    db.report_add("all", "daily", "# Daily brief\n**Waiting on you:** 6\n## What changed\n- Acme: organic clicks up 24% in 7 days\n- Globex: signups flat, form fix is next\n"
                                  "## Today's one thing\n- The grinder clip (5 min)", actor="reporter")

    for hours, job, agent, summary in ((26, "daily", "scout", "9 signals, 2 pitches"), (20, "posts", "designer", "Made 3 posts"), (9, "watch", "analyst", "1 alert: Acme clicks up, two guides planned"),
                                       (5, "work", "builder", "Shipped 2, sent 2 to Review"), (2, "prospects", "connector", "Acme: 5 new people, 2 messages drafted")):
        run = db.run_start(job, agent=agent)
        db.run_finish(run["id"], summary=summary)
        sql("UPDATE runs SET started_at=?, finished_at=? WHERE id=?", ago(hours=hours), ago(hours=hours, minutes=-24), run["id"])
    with db.connect() as c:  # spread the feed over two days instead of one second
        ids = [r[0] for r in c.execute("SELECT id FROM activity ORDER BY id")]
    with db.tx() as c:
        c.executemany("UPDATE activity SET created_at=? WHERE id=?", [(ago(minutes=30 * (len(ids) - i)), rid) for i, rid in enumerate(ids)])
    live = db.run_start("work", agent="builder")["id"]
    for text, key in (("Reading the search data for Acme", ""), ("Drafting the French-press guide", "ACM-3"), ("Taking screenshots at 1440 and 390 px", "ACM-3")):
        team.run_step(live, text, agent="builder", entity=key)
    control.pause(note="demo")
    print("ok: 3 made-up products, agents paused. Now run: bin/gtm serve --no-schedule")


if __name__ == "__main__":
    main()
