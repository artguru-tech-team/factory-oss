import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from factory import cli, config, gtm, packs, serve, store, team
from factory.store import FactoryError

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)
DAY0 = NOW - timedelta(days=9)  # a channel started on this day is on day 10 at NOW
MEASURED = {"source": "analytics export", "window": "last 90 days",
            "metrics": {"users": {"label": "Users", "value": 14200}, "active": {"label": "Active users", "value": 3900}},
            "traffic": [{"label": "Search", "value": 800}], "actions": {"reddit": 40, "pitch": 11}}


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(["--json", *argv])
    return code, (json.loads(out.getvalue()) if code == 0 and out.getvalue().strip() else None), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["FACTORY_HOME"] = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.environ.pop, "FACTORY_HOME")
        self.gtm_on("acme-tips", "acme-shop", "acme-market")

    def gtm_on(self, *products):
        """Register the products and switch the gtm pack on: its commands refuse a product with it off."""
        store.write("products.json", {**store.products(), **{k: store.new_product(k) for k in products}})
        for k in products:
            packs.on("gtm", k)

    def live(self, product="acme-tips", baseline=True):
        """A live product with active users, a kept baseline (unless baseline=False) and reddit started 9 days ago."""
        gtm.set_stage(product, "live")
        if baseline:
            gtm.baseline_set(product, MEASURED)
        gtm.goal_set(product, 500, unit="active users", base_metric="active" if baseline else None)
        gtm.goal_log(product, 3900)
        return gtm.set_channel(product, "reddit", True, now=DAY0)

    def damage(self, edit):
        """Write the gtm.json of a live product after `edit(product_record)` has damaged it, like a hand edit."""
        if os.path.exists(store.path(gtm.GTM_REL)):
            os.remove(store.path(gtm.GTM_REL))
        self.live()
        data = gtm.state()
        edit(data["products"]["acme-tips"])
        with open(store.path(gtm.GTM_REL), "w") as f:
            json.dump(data, f)

    def ch(self, v, cid="reddit"):
        return next(c for c in v["channels"] if c["id"] == cid)


class TestCases(Base):
    def test_c6_live_product_with_a_kept_baseline_counts_new_actions_only(self):
        """c6: Given a live product with a kept baseline, when the GTM overview opens, then each channel counts 100
        new actions beyond the actions already done before today (shown as 'not counted')."""
        self.live()
        gtm.log_action("acme-tips", "reddit", 3, now=NOW)
        gtm.log_action("acme-tips", "reddit", 5, at="2026-11-01", now=NOW)  # dated before the channel started
        v = gtm.status("acme-tips", NOW)
        c = self.ch(v)
        self.assertEqual((v["mode"], v["goal"]["title"]), ("baseline", "beyond the baseline"))
        self.assertEqual((c["done"], c["target"], c["unit"]), (3, 100, "new actions beyond baseline"))
        self.assertEqual((c["beforeToday"], c["beforeLabel"]), (40 + 5, "before today, not counted"))  # shown, never added
        self.assertEqual(self.ch(v, "pitch")["beforeToday"], 11)
        self.assertEqual((v["goal"]["base"], v["goal"]["progress"]), (3900, 0))  # the goal counts only beyond the baseline
        gtm.goal_log("acme-tips", 3950)
        self.assertEqual(gtm.status("acme-tips", NOW)["goal"]["progress"], 50)

    def test_c6_a_new_launch_still_counts_from_zero(self):
        """c6: ... and a new-launch product still counts from zero."""
        gtm.set_stage("acme-shop", "new")
        gtm.baseline_set("acme-shop", zero=True)
        gtm.set_channel("acme-shop", "post", True, now=DAY0)
        gtm.log_action("acme-shop", "post", 2, now=NOW)
        v = gtm.status("acme-shop", NOW)
        c = self.ch(v, "post")
        self.assertEqual((v["mode"], v["goal"]["title"], v["goal"]["base"]), ("zero", "counted from zero", 0))
        self.assertEqual((c["done"], c["beforeToday"], c["beforeLabel"]), (2, None, None))
        gtm.baseline_set("acme-shop", MEASURED)  # a baseline stored for a new launch does not move the start
        self.assertEqual(gtm.status("acme-shop", NOW)["mode"], "zero")

    def test_c5_choosing_no_baseline_lists_what_is_lost_and_counts_from_today(self):
        """c5: Given the owner chooses 'No baseline', when they read the baseline tab, then the screen lists what is
        lost (no before/after, Rule of 100 counts from today, day-100 verdict has no reference, no seasonality check),
        says the agent recommends keeping the measured one, and the Rule of 100 and goal rows switch to 'counted from today'."""
        self.live()
        gtm.log_action("acme-tips", "reddit", 4, now=NOW)
        v = gtm.baseline_skip("acme-tips", NOW)
        b, c = v["baseline"], self.ch(v)
        self.assertEqual((v["mode"], v["goal"]["title"]), ("today", "counted from today"))
        self.assertEqual((c["unit"], c["beforeToday"], c["beforeLabel"]), ("actions done since today", None, None))
        self.assertEqual(c["done"], 4)  # the switch keeps the actions already counted
        self.assertEqual(len(b["lost"]), 5)
        for part in ("No before and after", "Rule of 100 counts from today", "day-100 verdict", "No seasonality check"):
            self.assertTrue(any(part in line for line in b["lost"]), part)
        self.assertIn("recommends keeping the measured baseline", b["recommend"])
        self.assertEqual((v["goal"]["base"], v["goal"]["progress"]), (3900, 0))  # from the value when it was skipped
        gtm.goal_log("acme-tips", 3910)
        self.assertEqual(gtm.status("acme-tips", NOW)["goal"]["progress"], 10)

    def test_c5_the_measured_numbers_stay_so_measuring_again_works(self):
        self.live()
        v = gtm.baseline_skip("acme-tips")
        self.assertEqual((v["baseline"]["metrics"]["active"]["value"], v["baseline"]["canMeasureAgain"]), (3900, True))
        v = gtm.baseline_keep("acme-tips")
        self.assertEqual((v["mode"], self.ch(v, "reddit")["beforeToday"]), ("baseline", 40))
        gtm.set_stage("acme-shop", "live")
        gtm.goal_log("acme-shop", 120)
        gtm.baseline_skip("acme-shop")  # nothing was measured there: measuring again takes today's count
        v = gtm.baseline_keep("acme-shop")
        self.assertEqual((v["mode"], v["goal"]["base"], v["goal"]["progress"]), ("baseline", 120, 0))
        self.assertIn("nothing was measured", v["note"])


class TestRules(Base):
    def test_a_live_product_with_no_baseline_chosen_yet_is_counted_from_today(self):
        gtm.turn("acme-tips", True)
        self.assertEqual(gtm.status("acme-tips")["mode"], "today")
        gtm.set_stage("acme-tips", "live")
        v = gtm.goal_log("acme-tips", 5000)  # the first count: these customers existed before counting began
        self.assertEqual((v["goal"]["base"], v["goal"]["progress"]), (5000, 0))
        self.assertEqual(gtm.goal_log("acme-tips", 5012)["goal"]["progress"], 12)

    def test_every_path_into_counted_from_today_starts_from_the_count_then(self):
        gtm.set_stage("acme-shop", "new")
        gtm.goal_log("acme-shop", 40)
        self.assertEqual(gtm.status("acme-shop")["goal"]["progress"], 40)  # a new launch counts from zero
        v = gtm.set_stage("acme-shop", "live")
        self.assertEqual((v["mode"], v["goal"]["progress"]), ("today", 0))
        gtm.set_stage("acme-tips", "live")
        gtm.goal_log("acme-tips", 5000)
        v = gtm.baseline_set("acme-tips", zero=True)
        self.assertEqual((v["mode"], v["goal"]["progress"]), ("today", 0))

    def test_re_entering_counted_from_today_restarts_from_the_count_then(self):
        gtm.set_stage("acme-tips", "live")
        gtm.goal_log("acme-tips", 50)
        gtm.baseline_set("acme-tips", MEASURED)  # kept baseline for a while
        gtm.goal_log("acme-tips", 200)
        v = gtm.baseline_set("acme-tips", zero=True)  # back to counting from today
        self.assertEqual((v["mode"], v["goal"]["base"], v["goal"]["progress"]), ("today", 200, 0))
        gtm.set_stage("acme-tips", "new")
        gtm.goal_log("acme-tips", 300)
        v = gtm.set_stage("acme-tips", "live")
        self.assertEqual((v["goal"]["base"], v["goal"]["progress"]), (300, 0))

    def test_zero_keeps_the_measured_numbers_so_keep_can_return(self):
        gtm.set_stage("acme-tips", "live")
        gtm.baseline_set("acme-tips", MEASURED)
        gtm.goal_log("acme-tips", 3950)
        gtm.baseline_set("acme-tips", zero=True)
        v = gtm.baseline_keep("acme-tips")
        self.assertEqual((v["mode"], v["goal"]["base"], v["goal"]["progress"]), ("baseline", 3900, 50))

    def test_skipping_the_baseline_again_keeps_the_progress(self):
        gtm.set_stage("acme-tips", "live")
        gtm.goal_log("acme-tips", 50)
        gtm.baseline_skip("acme-tips")
        gtm.goal_log("acme-tips", 80)
        v = gtm.baseline_skip("acme-tips")  # already counting from today: nothing restarts
        self.assertEqual((v["goal"]["base"], v["goal"]["progress"]), (50, 30))

    def test_keeping_today_as_baseline_needs_a_count_first(self):
        gtm.set_stage("acme-tips", "live")
        with self.assertRaisesRegex(FactoryError, "no customer count yet"):
            gtm.baseline_keep("acme-tips")
        self.assertEqual(gtm.status("acme-tips")["mode"], "today")

    def test_a_kept_baseline_without_a_named_metric_uses_active(self):
        gtm.set_stage("acme-tips", "live")
        gtm.baseline_set("acme-tips", MEASURED)
        v = gtm.goal_log("acme-tips", 3950)
        self.assertEqual((v["mode"], v["goal"]["base"], v["goal"]["progress"]), ("baseline", 3900, 50))

    def test_a_circle_gets_only_the_customers_gained_after_counting_began(self):
        gtm.set_stage("acme-tips", "live")
        gtm.baseline_skip("acme-tips")
        gtm.goal_log("acme-tips", 5000, circle=1)
        v = gtm.goal_log("acme-tips", 5007, circle=1)
        self.assertEqual([c["count"] for c in v["circles"]][:1], [7])
        gtm.set_stage("acme-market", "live")
        gtm.baseline_set("acme-market", MEASURED)
        v = gtm.goal_log("acme-market", 3905, circle=2)
        self.assertEqual(v["circles"][1]["count"], 5)

    def test_a_date_only_action_on_the_start_day_counts(self):
        self.live()
        v = gtm.log_action("acme-tips", "reddit", 3, at=DAY0.date().isoformat(), now=DAY0 + timedelta(hours=1))
        self.assertEqual((self.ch(v)["done"], v["channels"] and self.ch(v)["day"]), (3, 1))

    def test_a_date_only_action_is_read_in_the_timezone_the_start_is_stored_in(self):
        """The channel starts 2026-12-17 23:00 UTC, written as 2026-12-18 01:00 in a +02:00 zone: a date-only action
        on the 17th happened on the start day (UTC), the 16th did not."""
        self.live()
        for tz_start in ("2026-12-17T23:00:00Z", "2026-12-18T01:00:00+02:00"):
            self.damage(lambda p: p["channels"]["reddit"].update(startedAt=tz_start, done=0, before=0))
            now = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
            gtm.log_action("acme-tips", "reddit", 2, at="2026-12-17", now=now)
            v = gtm.log_action("acme-tips", "reddit", 3, at="2026-12-16", now=now)
            self.assertEqual((self.ch(v)["done"], gtm.state()["products"]["acme-tips"]["channels"]["reddit"]["before"]), (2, 3), tz_start)
            self.assertEqual(self.ch(v, "reddit")["day"], 4, tz_start)  # the 17th, 18th, 19th and 20th (UTC)

    def test_edit_fixes_a_number_and_unknown_keys_are_refused(self):
        self.live()
        v = gtm.baseline_edit("acme-tips", {"active": 4100})
        self.assertEqual((v["baseline"]["mode"], v["goal"]["base"]), ("edit", 4100))
        with self.assertRaisesRegex(FactoryError, "no measured metric"):
            gtm.baseline_edit("acme-tips", {"nope": 1})

    def test_the_day_100_verdict_is_allowed_from_day_100_only(self):
        self.live()
        c = gtm.state()["products"]["acme-tips"]["channels"]["reddit"]
        self.assertEqual((gtm.day(c, NOW), gtm.verdict_allowed(c, NOW)), (10, False))
        self.assertEqual((gtm.day(c, DAY0 + timedelta(days=98)), gtm.verdict_allowed(c, DAY0 + timedelta(days=98))), (99, False))
        self.assertTrue(gtm.verdict_allowed(c, DAY0 + timedelta(days=99)))
        self.assertIsNone(gtm.day(gtm._channel()))
        with self.assertRaisesRegex(FactoryError, "unlocks at day 100"):
            gtm.verdict("acme-tips", "reddit", "scale", now=NOW)  # before day 100 refused

    def test_verdict_scale_kill_and_change_restarts_with_rounds(self):
        self.live()
        day100 = DAY0 + timedelta(days=99)
        gtm.log_action("acme-tips", "reddit", 12, now=day100)
        # Scale records choice without restarting
        v = gtm.verdict("acme-tips", "reddit", "scale", now=day100)
        rc = self.ch(v, "reddit")
        self.assertEqual((rc["verdict"], rc["done"], rc["rounds"]), ("scale", 12, []))
        # Kill records choice without restarting
        v = gtm.verdict("acme-tips", "reddit", "kill", now=day100)
        self.assertEqual((self.ch(v, "reddit")["verdict"], self.ch(v, "reddit")["done"]), ("kill", 12))
        # Change saves the round in rounds[] and restarts count at 0 with a new startedAt
        v = gtm.verdict("acme-tips", "reddit", "change", now=day100)
        rc = self.ch(v, "reddit")
        self.assertEqual((rc["verdict"], rc["done"], rc["day"], rc["verdictAllowed"]), (None, 0, 1, False))
        self.assertEqual(len(rc["rounds"]), 1)
        self.assertEqual((rc["rounds"][0]["verdict"], rc["rounds"][0]["done"], rc["rounds"][0]["target"]), ("change", 12, 100))
        with self.assertRaisesRegex(FactoryError, "unknown verdict"):
            gtm.verdict("acme-tips", "reddit", "pause", now=day100)

    def test_phase4_post_actions_are_owner_only_and_validate_inputs(self):
        self.live()
        gtm.set_channel("acme-tips", "post", True, now=NOW - timedelta(days=105))
        owner = team.Who(owner=True, id="olive", name="Olive", role="owner")
        # Before day 100 on reddit -> 400
        code, body = gtm.save_gtm(owner, {"action": "verdict", "product": "acme-tips", "channel": "reddit", "choice": "scale"})
        self.assertEqual(code, 400)
        self.assertIn("day 100", body["error"])
        # Day 105 on post -> 200
        code, body = gtm.save_gtm(owner, {"action": "verdict", "product": "acme-tips", "channel": "post", "choice": "change"})
        self.assertEqual(code, 200)
        self.assertEqual(len(next(c for c in body["product"]["channels"] if c["id"] == "post")["rounds"]), 1)
        # customer.log increments count & active circle
        code, body = gtm.save_gtm(owner, {"action": "customer.log", "product": "acme-tips"})
        self.assertEqual((code, body["product"]["goal"]["current"], body["product"]["circles"][0]["count"]), (200, 3901, 1))
        # on requires positioning and customer, refuses cold channel
        for bad in ({"action": "on", "product": "acme-shop", "positioning": "", "customer": "Founders"},
                    {"action": "on", "product": "acme-shop", "positioning": "Tools", "customer": ""},
                    {"action": "on", "product": "acme-shop", "positioning": "Tools", "customer": "Founders", "channels": ["cold"]}):
            code, _ = gtm.save_gtm(owner, bad)
            self.assertEqual(code, 400, bad)
        code, body = gtm.save_gtm(owner, {"action": "on", "product": "acme-shop", "positioning": "Tools",
                                            "customer": "Founders", "voice": "Plain", "goal": 100, "channels": ["reddit", "post"]})
        self.assertEqual((code, body["product"]["on"], body["product"]["via"]), (200, True, "hand"))
        self.assertIn("acme-shop", body["gtm"]["packs"][4]["products"])
        # Worker, service, and member callers refused on verdict, customer.log, on
        for action in ({"action": "verdict", "product": "acme-tips", "channel": "post", "choice": "scale"},
                       {"action": "customer.log", "product": "acme-tips"},
                       {"action": "on", "product": "acme-market", "positioning": "X", "customer": "Y"}):
            for caller in (team.Who(worker=True, id="w1", name="Worker"), team.SERVICE,
                           team.Who(owner=False, id="m1", name="Member", role="member")):
                code, body = gtm.save_gtm(caller, action)
                self.assertEqual((code, body.get("refused")), (403, "role"))

    def test_cold_email_is_locked_and_an_off_channel_takes_no_actions(self):
        with self.assertRaisesRegex(FactoryError, "not available yet"):
            gtm.set_channel("acme-shop", "cold", True)
        with self.assertRaisesRegex(FactoryError, "unknown channel"):
            gtm.set_channel("acme-shop", "fax", True)
        with self.assertRaisesRegex(FactoryError, "is off"):
            gtm.log_action("acme-shop", "reddit")
        v = gtm.set_circle("acme-shop", 3)
        self.assertIn("cold-email tool", v["circles"][2]["locked"])

    def test_counts_are_whole_numbers_from_zero(self):
        for bad in (-1, 1.5, True, "3", 10 ** 10):
            with self.assertRaises(FactoryError, msg=repr(bad)):
                gtm.goal_log("acme-shop", bad)
        with self.assertRaises(FactoryError):
            gtm.goal_set("acme-shop", 0)
        with self.assertRaises(FactoryError):
            gtm.set_target("acme-shop", "reddit", 0)
        with self.assertRaises(FactoryError):
            gtm.log_action("acme-shop", "reddit", 0)
        self.live()
        for at in ("2027-01-01", "0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00", "last tuesday"):  # also the ends of the calendar
            with self.assertRaisesRegex(FactoryError, "past date", msg=at):
                gtm.log_action("acme-tips", "reddit", 1, at=at, now=NOW)
        for raw in ({}, {"metrics": {"Bad Key": {"label": "x", "value": 1}}}, {"metrics": {"a": {"label": "x", "value": -1}}, "source": "s"},
                    {**MEASURED, "actions": {"fax": 1}}, {**MEASURED, "source": ""}):
            with self.assertRaises(FactoryError, msg=raw):
                gtm.baseline_set("acme-shop", raw)
        with self.assertRaisesRegex(FactoryError, "product"):
            gtm.turn("Not An Id", True)

    def test_stage_suggestion_uses_the_thresholds_and_config_changes_them(self):
        self.assertEqual(gtm.stage_suggest(50, 400)["value"], "new")
        self.assertEqual(gtm.stage_suggest(5000, 20)["value"], "new")  # too young, whatever the users
        s = gtm.stage_suggest(3900, 870, 30)
        self.assertEqual((s["value"], s["conf"]), ("live", "high"))
        self.assertEqual(s["evidence"][0], {"k": "Active users", "v": "3,900"})
        self.assertEqual(gtm.stage_suggest(12000, 900, 24)["value"], "est")
        self.assertEqual(gtm.stage_suggest(12000, 900, 6)["value"], "live")  # not enough history
        self.assertEqual(gtm.stage_suggest(110, 400)["conf"], "medium")  # close to a threshold
        config.set_value("gtm.stage.new_active", 5000)
        self.assertEqual(gtm.stage_suggest(3900, 870, 30)["value"], "new")
        v = gtm.suggest_stage("acme-tips", 3900, 870, 30)  # stores the detection; sets the stage only when none is set
        self.assertEqual((v["stage"]["detected"], v["stage"]["by"]), ("new", "agent"))
        v = gtm.set_stage("acme-tips", "live", why="public launch is done")
        self.assertEqual((v["stage"]["value"], v["stage"]["by"]), ("live", "owner"))
        self.assertEqual(gtm.suggest_stage("acme-tips", 50, 10)["stage"]["value"], "live")  # the owner's choice stays


    def test_a_suggestion_never_overwrites_the_evidence_of_a_stage_the_owner_set(self):
        gtm.set_stage("acme-tips", "live", why="public launch is done", evidence=[{"k": "Launch", "v": "public, 2024"}])
        v = gtm.suggest_stage("acme-tips", 50, 10)  # would suggest `new`
        st = v["stage"]
        self.assertEqual((st["value"], st["by"], st["conf"], st["evidence"]), ("live", "owner", None, [{"k": "Launch", "v": "public, 2024"}]))
        self.assertEqual((st["detected"], st["suggested"]["value"], st["suggested"]["conf"]), ("new", "new", "high"))
        self.assertEqual(st["suggested"]["evidence"][0], {"k": "Active users", "v": "50"})  # kept apart, for the page to offer
        v = gtm.suggest_stage("acme-shop", 50, 10)  # no stage yet: the suggestion becomes the stage, with its own evidence
        self.assertEqual((v["stage"]["value"], v["stage"]["conf"], v["stage"]["evidence"][0]["k"]), ("new", "high", "Active users"))
        v = gtm.set_stage("acme-shop", "live")  # the owner changes it: the agent's evidence no longer sits next to the owner's value
        self.assertEqual((v["stage"]["value"], v["stage"]["conf"], v["stage"]["evidence"], v["stage"]["suggested"]["value"]),
                         ("live", None, [], "new"))


class TestState(Base):
    def test_a_corrupt_gtm_json_raises_a_factory_error(self):
        for text in ("{not json", "[]", json.dumps({"version": 2, "products": {}, "log": []}),
                     json.dumps({"version": 1, "products": {"acme-shop": {"stage": 1}}, "log": []})):
            with open(store.path(gtm.GTM_REL), "w") as f:
                f.write(text)
            with self.assertRaises(FactoryError, msg=text):
                gtm.state()
            with self.assertRaises(FactoryError, msg=text):
                gtm.set_stage("acme-shop", "new")
            self.assertNotEqual(run("gtm", "status")[0], 0, text)  # the CLI prints the reason and exits non-zero

    DAMAGE = {  # what a hand edit can leave inside a product, each of which used to be a KeyError or a TypeError
        "a channel without done": lambda p: p["channels"]["reddit"].pop("done"),
        "a channel without on": lambda p: p["channels"]["reddit"].pop("on"),
        "a channel target as text": lambda p: p["channels"]["reddit"].update(target="100"),
        "a channel count as a float": lambda p: p["channels"]["reddit"].update(done=1.5),
        "a channel start date as a number": lambda p: p["channels"]["reddit"].update(startedAt=5),
        "a channel that is not an object": lambda p: p["channels"].update(post=[]),
        "an unknown channel": lambda p: p["channels"].update(fax=dict(p["channels"]["reddit"])),
        "circles with two entries": lambda p: p.update(circles=[1, 2]),
        "circles that are not numbers": lambda p: p.update(circles=[1, "2", 3]),
        "a circle that is not 1 to 3": lambda p: p.update(circle=7),
        "a customer count as text": lambda p: p["customers"].update(count="3900"),
        "no customers count": lambda p: p["customers"].pop("count"),
        "a goal without a count": lambda p: p["goal"].pop("count"),
        "a metric without a value": lambda p: p["baseline"]["metrics"]["active"].pop("value"),
        "actions as text": lambda p: p["baseline"]["actions"].update(reddit="40"),
        "a stage that is a list": lambda p: p["stage"].update(value=[]),
        "a stage that is not one of the three": lambda p: p["stage"].update(value="huge"),
        "stage evidence that is not a list of objects": lambda p: p["stage"].update(evidence=["x"]),
        "a baseline mode that is unknown": lambda p: p["baseline"].update(mode="maybe"),
        "a base metric that is a list": lambda p: p["goal"].update(baseMetric=[]),
        "a start value as text": lambda p: p["goal"].update(startValue="9"),
        "a channel verdict that is unknown": lambda p: p["channels"]["reddit"].update(verdict="maybe"),
        "a negative channel count": lambda p: p["channels"]["reddit"].update(done=-5),
        "a negative target": lambda p: p["channels"]["reddit"].update(target=-1),
        "a negative circle": lambda p: p.update(circles=[1, -2, 3]),
        "a negative customer count": lambda p: p["customers"].update(count=-1),
        "a negative metric": lambda p: p["baseline"]["metrics"]["active"].update(value=-3),
    }

    def test_a_hand_edited_state_gives_the_documented_error_from_the_library_the_cli_and_the_api(self):
        for name, edit in self.DAMAGE.items():
            self.damage(edit)
            with self.assertRaisesRegex(FactoryError, r"gtm\.json is not a GTM state file \(product acme-tips\)", msg=name):
                gtm.state()
            with self.assertRaises(FactoryError, msg=name):  # a write is refused too, and does not touch the file
                gtm.goal_log("acme-tips", 1)
            code, out, err = run("gtm", "status")
            self.assertNotEqual(code, 0, name)
            self.assertIn("gtm.json is not a GTM state file", err, name)
            self.assertNotIn("Traceback", err, name)
            status, body = gtm.gtm_data()
            self.assertEqual(status, 500, name)
            self.assertIn("gtm.json is not a GTM state file", body["error"], name)

    def test_no_single_damaged_field_gets_past_the_check_and_crashes_the_api(self):
        """Every leaf of a stored product replaced by an odd value: the page's GET answers 200 or the documented 500, never an exception."""
        self.live()
        gtm.set_circle("acme-tips", 2, "brand")
        base = gtm.state()

        def leaves(node, path=()):
            for k, v in (node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()):
                yield path + (k,)
                yield from leaves(v, path + (k,))
        paths = list(leaves(base["products"]["acme-tips"]))
        self.assertGreater(len(paths), 50)
        for path in paths:
            for odd in (None, [], {}, "x", -1, 1.5, True):
                data = json.loads(json.dumps(base))
                node = data["products"]["acme-tips"]
                for k in path[:-1]:
                    node = node[k]
                node[path[-1]] = odd
                with open(store.path(gtm.GTM_REL), "w") as f:
                    json.dump(data, f)
                status, body = gtm.gtm_data()  # a raw TypeError or KeyError would fail the test here
                self.assertIn(status, (200, 500), (path, odd))
                if status == 500:
                    self.assertIn("gtm.json is not a GTM state file", body["error"], (path, odd))

    def test_a_state_the_commands_wrote_always_validates(self):
        self.live()
        gtm.set_circle("acme-tips", 3, "both")
        gtm.baseline_skip("acme-tips")
        gtm.suggest_stage("acme-shop", 50, 10)
        self.assertEqual(sorted(gtm.state()["products"]), ["acme-shop", "acme-tips"])

    def test_two_instances_do_not_share_state(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        gtm.turn("acme-shop", True)
        with store.bind(other.name):
            self.assertEqual(gtm.state()["products"], {})
            self.gtm_on("acme-market")  # each instance has its own products.json and pack switches
            gtm.turn("acme-market", True)
            self.assertEqual(list(gtm.state()["products"]), ["acme-market"])
        self.assertEqual(list(gtm.state()["products"]), ["acme-shop"])

    def test_a_failed_change_writes_nothing_and_the_log_is_capped(self):
        with self.assertRaises(FactoryError):
            gtm.set_stage("acme-shop", "huge")
        self.assertEqual(gtm.state()["products"], {})
        for i in range(gtm.LOG_MAX + 5):
            gtm.goal_log("acme-shop", i)
        self.assertEqual(len(gtm.state()["log"]), gtm.LOG_MAX)

    def test_gtm_never_contacts_a_person(self):
        src = open(gtm.__file__, encoding="utf-8").read()
        self.assertIsNone(re.search(r"^\s*(import|from)\s+(smtplib|urllib|http|socket|subprocess|email)\b", src, re.M))


class TestCli(Base):
    def test_a_setup_through_the_cli_and_the_json_it_prints(self):
        f = os.path.join(self.tmp.name, "measured.json")
        json.dump(MEASURED, open(f, "w"))
        steps = (("on", "acme-tips"), ("context", "set", "acme-tips", "--field", "positioning", "--text", "Tips for makers"),
                 ("stage", "set", "acme-tips", "live", "--why", "launched"),
                 ("baseline", "set", "acme-tips", "--file", f), ("goal", "set", "acme-tips", "--count", "500", "--base-metric", "active"),
                 ("goal", "log", "acme-tips", "--count", "3900", "--circle", "1"), ("channels", "set", "acme-tips", "reddit", "on"),
                 ("rule100", "set", "acme-tips", "reddit", "--count", "60"), ("rule100", "log", "acme-tips", "reddit", "--n", "2"),
                 ("circle", "focus", "acme-tips", "2"), ("circle", "side", "acme-tips", "creator"))
        for argv in steps:
            code, out, err = run("gtm", *argv)
            self.assertEqual(code, 0, f"{argv}: {err}")
        code, out, _ = run("gtm", "status", "acme-tips")
        c = self.ch(out)
        self.assertEqual((out["on"], out["mode"], out["circle"], out["side"], out["context"]["positioning"]),
                         (True, "baseline", 2, "creator", "Tips for makers"))
        self.assertEqual((c["done"], c["target"], c["beforeToday"], out["circles"][0]["count"]), (2, 60, 40, 0))  # the 3900 measured before counting are no circle result
        code, out, _ = run("gtm", "baseline", "edit", "acme-tips", "--value", "active=4000")
        self.assertEqual((code, out["goal"]["base"]), (0, 4000))
        code, out, _ = run("gtm", "baseline", "skip", "acme-tips")
        self.assertEqual(out["mode"], "today")
        code, out, _ = run("gtm", "stage", "suggest", "acme-tips", "--active", "3900", "--age-days", "870", "--months", "30")
        self.assertEqual(out["stage"]["detected"], "live")

    def test_refusals_exit_non_zero_with_a_message(self):
        for argv in (("channels", "set", "acme-shop", "cold", "on"), ("stage", "set", "acme-shop", "huge"),
                     ("goal", "log", "acme-shop", "--count", "-4"), ("baseline", "set", "acme-shop", "--file", "/nope.json"),
                     ("baseline", "set", "acme-shop"), ("baseline", "set", "acme-shop", "--zero", "--file", "x.json"),
                     ("baseline", "edit", "acme-shop", "--value", "active=lots")):
            code, _, err = run("gtm", *argv)
            self.assertNotEqual(code, 0, argv)
            self.assertTrue(err.strip(), argv)
        self.assertNotEqual(run("gtm", "verdict", "acme-shop", "scale")[0], 0)  # no such command


class TestApi(Base):
    def test_get_api_gtm_shape_and_empty_state(self):
        self.assertEqual(gtm.state()["products"], {})  # the products switched on show before any GTM write
        self.assertEqual(sorted(gtm.gtm_data()[1]["products"]), ["acme-market", "acme-shop", "acme-tips"])
        self.live()
        self.live("acme-shop", baseline=False)
        status, body = gtm.gtm_data()
        self.assertEqual(status, 200)
        self.assertEqual(sorted(body), ["batch", "channels", "integrations", "log", "lost", "packs", "priority", "products", "setup", "stages", "thresholds"])
        self.assertEqual(sorted(body["products"]), ["acme-market", "acme-shop", "acme-tips"])
        self.assertEqual([c["id"] for c in body["channels"]], list(gtm.CHANNELS))
        self.assertEqual(len(body["lost"]), 5)
        self.assertEqual(body["products"]["acme-tips"]["mode"], "baseline")
        self.assertEqual(body["products"]["acme-shop"]["mode"], "today")
        json.dumps(body)

    def test_a_corrupt_state_is_a_500_with_the_reason(self):
        with open(store.path(gtm.GTM_REL), "w") as f:
            f.write("{nope")
        status, body = gtm.gtm_data()
        self.assertEqual(status, 500)
        self.assertIn("not valid JSON", body["error"])

    def test_the_route_is_instance_local_and_has_post(self):
        self.assertTrue(serve.instance_allowed("GET", "/api/gtm"))
        self.assertTrue(serve.instance_allowed("POST", "/api/gtm"))
        self.assertIn("/api/gtm", serve.POST_ROUTES)


if __name__ == "__main__":
    unittest.main()
