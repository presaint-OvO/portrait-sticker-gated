"""No live generation, CLI calls, real photos or production database required."""
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
from unittest.mock import patch
import zipfile

from PIL import Image
import bundle
import desk
import judge
import policy

MINOR=dict(level="minor",topic="",title="",baseline="",why="")
import priority
import review_assist
import worker
import render
import monitor
import expressions
import focus
import followup
import sheets
from store import Store, Conflict, EMOTIONS, TEMPLATE, sha, pack, LEGACY, repair_prompt


def review(r, ok=True, fix="Keep the original short hair and red jacket."):
    return dict(key=f'{r["pid"]}/{r["kind"]}/v{r["rev"]}', verdict="pass" if ok else "fail",
                evidence="短发，红色外套", inherited="", delta=MINOR, issues=[] if ok else ["identity"], lesson="", fix="" if ok else fix)


class GateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        # Legacy bootstrapping and migration fixtures start before bundled decisions.
        self.s = Store(home / "data", home / "qa", rules=None)
        self.add_person("p0001")
        self.s.scan()

    def add_person(self, pid):
        s = self.s
        for d in ("appearances", ".work/selected", ".work/inputs"):
            (s.qa / d).mkdir(exist_ok=True, parents=True)
        Image.new("RGB", (80, 120), (int(pid[1:]) % 255, 60, 90)).save(s.source(pid))
        digest = sha(s.source(pid))
        (s.qa / ".work/selected" / (pid + ".json")).write_text(pack(dict(
            id=pid, sha256=digest, author="fixture", original_url="", license="fixture")))
        (s.qa / "appearances" / (digest + ".json")).write_text(pack(dict(
            source_sha256=digest, description="Short hair.", possessive="their")))

    def generate(self):
        def fake(qa, source, anchor, kind, prompt, folder, **kwargs):
            folder.mkdir(parents=True, exist_ok=True)
            img = folder / (kind + ".png")
            Image.new("RGB", (768, 768), "skyblue").save(img)
            return img
        row = self.s.claim(True)[0]
        with patch.object(worker.render, "generate", side_effect=fake) as renderer:
            worker.produce(self.s, row)
            if row["parent"]:
                self.assertEqual(renderer.call_args.args[2], self.s.image(self.s.get(row["parent"])))
        return self.s.claim(False, 1)[0]

    def accept_anchor(self):
        r = self.generate()
        self.s.reviewed(r, review(r), "spec", "anchor")
        self.s.decide(r["id"], r["digest"], "accept")
        return r

    def scoped_fixture(self):
        s=self.s
        a=self.accept_anchor()
        self.add_person("p0002")
        s.scan()
        s.control("pause")
        with s.connect() as c:
            for j in c.execute("SELECT * FROM jobs WHERE pid='p0001' AND kind NOT IN ('neutral','upset')").fetchall():
                s.folder(j).mkdir(parents=True,exist_ok=True)
                s.image(j).write_bytes(s.image(a).read_bytes())
                c.execute("UPDATE jobs SET state='approved',decision='accept',digest=?,verdict=? WHERE id=?",
                          (a["digest"],pack(review(j)),j["id"]))
            other=c.execute("SELECT id FROM jobs WHERE pid='p0002'").fetchone()[0]
        focus.begin(s,["p0001"])
        return other

    def test_one_knot_for_scoped_retries_only(self):
        revised="Edit this sticker with one small tangled thought doodle. Preserve the brown glasses. Draw one black thought doodle. Add a white sticker rim. Keep the precise framing."
        clean=focus.single_knot(revised,1)
        self.assertNotIn("thought",clean)
        self.assertIn("one single black ink knot",clean)
        self.assertIn("Preserve the brown glasses.",clean)
        self.assertNotEqual(clean,focus.single_knot(revised,2))
        self.assertEqual(clean,focus.single_knot(clean,1))
        self.assertEqual(focus.single_knot("Original action.",1),"Original action.")
        self.assertNotIn("figure-eight",focus.single_knot(revised,4))

    def test_followup_only_replaces_unsigned_and_exports_chosen(self):
        s=self.s
        self.scoped_fixture()
        for n in range(5):
            row=self.generate()
            s.reviewed(row,review(row,False),"v","rules")
            if n==0:
                pick=row
        s.resolve(row["id"],pick["id"],pick["digest"],"accept")
        for j in s.claim(False,20):
            s.reviewed(j,review(j),"v","rules")
            if j["kind"]=="angry":
                s.decide(j["id"],j["digest"],"reject","怒气符号太大")
                base=j["id"]
            else:
                s.decide(j["id"],j["digest"],"accept")
        with s.connect() as c:
            self.assertTrue(focus.finish(c))
        batch=followup.begin(s,["p0001"])
        self.assertEqual(batch["states"],{"approved":14,"queued":1})
        self.assertRaises(ValueError,followup.begin,s,["p0001"])
        with s.connect() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM auto_jobs").fetchone()[0],1)
            self.assertIsNone(sheets.approved(c,"p0001"))
            self.assertRaises(sqlite3.IntegrityError,c.execute,
                              "UPDATE jobs SET decision=NULL,state='reviewing' WHERE id=?",(base,))
        r=self.generate()
        self.assertEqual(r["kind"],"angry")
        self.assertIn("upper right",r["prompt"])
        s.reviewed(r,review(r),"v","rules")
        with s.connect() as c:
            self.assertTrue(focus.finish(c))
            self.assertIsNone(sheets.approved(c,"p0001"))
        self.assertFalse(sheets.export_ready(s))
        s.decide(r["id"],r["digest"],"accept")
        with s.connect(False) as c:
            signed=sheets.approved(c,"p0001")
            self.assertEqual(len(signed),15)
            self.assertIn(pick["id"],{r["id"] for r in signed})
            self.assertEqual(focus.progress(c)["signed"],1)

    def test_followup_resets_failure_budget_without_losing_previous_panel(self):
        s=self.s
        self.scoped_fixture()
        for n in range(5):
            j=self.generate()
            s.reviewed(j,review(j,False),"v","rules")
        for r in s.claim(False,20):
            s.reviewed(r,review(r),"v","rules")
            s.decide(r["id"],r["digest"],"accept")
        with s.connect() as c:
            self.assertTrue(focus.finish(c))
        followup.begin(s,["p0001"])
        self.assertEqual(s.get(j["id"])["state"],"archived")
        with s.connect(False) as c:
            self.assertEqual(s.failures(c,j),0)
        for n in range(5):
            r=self.generate()
            s.reviewed(r,review(r,False),"v","rules")
            self.assertEqual(s.get(r["id"])["state"],"panel" if n==4 else "rejected")
        self.assertEqual(len(desk.summary(s)["panels"]),1)
        s.resolve(r["id"],j["id"],j["digest"],"accept")
        self.assertEqual(desk.summary(s)["batch"]["signed"],1)

    def test_confirmed_symbol_limits_and_local_fixes(self):
        self.s.recover()
        with self.s.connect() as c:
            followup.install(c)
            self.assertEqual(expressions.profile(c,"angry")["plan"]["limits"],[1,1])
            self.assertEqual(expressions.profile(c,"emotionally_touched")["plan"]["limits"],[1,4])
            self.assertEqual(expressions.profile(c,"happy")["plan"]["limits"],[1,4])
            self.assertEqual(expressions.profile(c,"excited")["plan"]["limits"],[2,4])
            self.assertIn("稍大",pack(expressions.profile(c,"angry")["plan"]))
            self.assertNotIn("不大于虹膜",pack(expressions.profile(c,"angry")["plan"]))
            self.assertNotIn("四尖菱形",pack(expressions.profile(c,"tired")["plan"]))
            self.assertIn("黑色线条",pack(expressions.profile(c,"excited")["plan"]))
            fear=pack(expressions.profile(c,"frightened")["plan"])
            self.assertIn("实心短放射",fear)
            self.assertIn("独立小蓝泪",fear)
            self.assertNotIn("不得流到脸颊",fear)
            self.assertNotIn("if glasses are present",expressions.prepare(c,dict(
                kind="excited",prompt="Excited, smiling.",appearance="Short dark hair."),EMOTIONS["excited"]["prompt"]))
            r=dict(kind="proud",prompt="Give two diamond sparkles smaller than one iris.")
            text=expressions.prepare(c,r,EMOTIONS["proud"]["prompt"])
            self.assertIn("uninterrupted yellow fill",text)
            self.assertNotIn("one iris",text)
            self.assertNotIn("diamond",text)
            policy.choose(c,"anger-upper-right","custom",1,"只检查怒气是否清楚")
            followup.install(c)
            self.assertIsNone(expressions.profile(c,"angry")["plan"]["limits"])

    def test_scope_guards_queue_resume_recovery_and_prior_approval(self):
        s=self.s
        other=self.scoped_fixture()
        self.assertEqual([j["kind"] for j in s.claim(True,preview=True)],["upset"])
        with s.connect() as c:
            self.assertEqual(focus.progress(c)["total"],15)
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("UPDATE jobs SET state='rendering' WHERE id=?",(other,))
        self.assertFalse(worker.learn_one(s))
        self.assertFalse(priority.prioritize(s))
        before=s.claim(False,1)[0]
        self.assertEqual(before["origin"],"recheck")
        self.assertEqual(s.get(before["original"])["decision"],"accept")
        s.control("pause")
        s.recover()
        self.assertFalse(s.claim(False))
        self.assertFalse(s.claim(True))
        s.control("resume")
        after=s.claim(False,1)[0]
        self.assertEqual(before["id"],after["id"])
        s.reviewed(after,review(after),"v","rules")
        self.assertEqual(s.get(after["original"])["state"],"approved")
        s.decide(after["id"],after["digest"],"accept")
        self.assertEqual(s.get(after["original"])["state"],"archived")
        self.assertEqual(s.get(after["original"])["decision"],"accept")
        self.assertEqual(s.get(other)["state"],"queued")

    def test_scope_stops_after_human_gate_and_never_drains_unrelated_work(self):
        s=self.s
        other=self.scoped_fixture()
        with s.connect() as c:
            self.assertFalse(focus.finish(c))
        for n in range(5):
            row=self.generate()
            self.assertEqual(row["kind"],"upset")
            s.reviewed(row,review(row,False),"v","rules")
        self.assertEqual(s.get(row["id"])["state"],"panel")
        self.assertFalse(s.claim(True))
        for j in s.claim(False,20):
            self.assertEqual(j["pid"],"p0001")
            s.reviewed(j,review(j),"v","rules")
        with s.connect() as c:
            self.assertTrue(focus.finish(c))
            self.assertEqual(focus.progress(c)["ready"],14)
            self.assertEqual(focus.mode(c),"done")
        self.assertEqual(len(desk.summary(s)["pending"]),14)
        with s.connect(False) as c:
            earlier=c.execute("SELECT id,digest FROM focus_jobs WHERE kind='upset' ORDER BY rev LIMIT 1").fetchone()
        s.resolve(row["id"],earlier["id"],earlier["digest"],"accept")
        self.assertEqual(desk.summary(s)["batch"]["complete"],1)
        self.assertRaises(Conflict,s.control,"resume")
        s.recover()
        self.assertFalse(s.claim(True))
        self.assertFalse(s.claim(False))
        self.assertEqual(s.get(other)["state"],"queued")

    def test_parallel_sources_not_waiting_for_human(self):
        first = self.generate()
        self.s.reviewed(first, review(first), "v1", "anchor")
        self.add_person("p0002")
        self.s.scan()
        self.s.scan()
        other = self.generate()
        self.assertEqual(other["pid"], "p0002")
        self.assertEqual(other["prompt"], first["prompt"])
        self.assertEqual(desk.summary(self.s)["states"], {"pending": 1, "reviewing": 1})
        self.assertFalse(self.s.claim(True))

    def test_pause_persists_blocks_every_producer_and_suspends_auto_reviews(self):
        self.accept_anchor()
        r=self.generate()
        s=self.s
        s.control("pause")
        self.add_person("p0002")
        with s.connect() as c:
            c.execute("INSERT INTO settings VALUES('heartbeat',unixepoch())")
        restored=Store(s.home,s.qa,rules=None)
        restored.recover()
        restored.scan()
        self.assertEqual(desk.summary(restored)["total"],1)
        self.assertFalse(restored.claim(True))
        self.assertFalse(restored.claim(True,preview=True))
        self.assertFalse(restored.claim(False))
        self.assertFalse(priority.prioritize(restored))
        with patch.object(worker,'cached') as cache, patch.object(review_assist,'assess') as assess:
            worker.prefetch(restored)
            self.assertTrue(review_assist.assist(restored))
            cache.assert_not_called()
            assess.assert_not_called()
        snap=monitor.live(restored,monitor.QueueMonitor())
        self.assertTrue(snap["paused"])
        self.assertEqual((snap["active"],snap["queue"]),([],[]))
        restored.control("resume")
        self.assertEqual(restored.claim(False)[0]["id"],r["id"])
        self.assertTrue(restored.claim(True))

    def test_pause_accept_anchor_defers_fanout_and_keeps_gate(self):
        s=self.s
        r=self.generate()
        s.reviewed(r,review(r),"v","a")
        s.control("pause")
        self.assertTrue(s.decide(r["id"],r["digest"],"accept"))
        self.assertEqual(desk.summary(s)["states"],{"approved":1})
        self.assertEqual(desk.summary(s)["deferred"],{"expressions":1})
        self.assertFalse(s.claim(True))
        s.control("resume")
        s.control("resume")
        self.assertEqual(desk.summary(s)["states"],{"approved":1,"queued":15})
        self.assertEqual(s.claim(True)[0]["parent"],r["id"])

    def test_pause_single_feedback_learns_without_prompt_or_render(self):
        s=self.s
        r=self.generate()
        s.reviewed(r,review(r),"v","a")
        s.control("pause")
        s.decide(r["id"],r["digest"],"reject","头发太长")
        job=s.claim(False)[0]
        out={"delta":MINOR,"analysis":"过长","lesson":"核对头发是否超过衣领"}
        with patch.object(judge,"invoke",return_value=out) as call, patch.object(judge,"review") as review_call:
            worker.assess(s,[job])
            review_call.assert_not_called()
            self.assertIn("头发太长",call.call_args.args[1])
            self.assertEqual(set(call.call_args.args[2]["properties"]),{"analysis","lesson","delta"})
        self.assertFalse(s.claim(False))
        self.assertEqual(len(desk.export(s)["jobs"]),1)
        self.assertEqual(s.get(job["id"])["prompt"],r["prompt"])
        self.assertEqual(s.feedback(True)[0]["reason"],out["lesson"])
        self.assertEqual(desk.summary(s)["learning"][0]["action"],"reject")
        self.assertEqual(desk.summary(s)["deferred"],{"repair":1})
        s.control("resume")
        s.control("pause")
        self.assertFalse(s.claim(False))
        s.control("resume")
        fix=s.claim(False)[0]
        self.assertEqual(worker.inputs(s,fix)["calibrated_rule"],out["lesson"])
        s.reviewed(fix,dict(review(fix,False),lesson="额外信息",issues=["human"]),"v2","repaired")
        self.assertEqual(s.feedback(True)[0]["reason"],out["lesson"])
        self.assertEqual(s.claim(True)[0]["rev"],2)

    def test_pause_allows_panel_reconsideration(self):
        chosen,_,head=self.five_versions()
        s=self.s
        s.control("pause")
        s.resolve(head["id"],chosen["id"],chosen["digest"],"accept")
        with patch.object(judge,"invoke",return_value={"delta":MINOR,"analysis":"过严","lesson":"小幅色差不拦截"}):
            self.assertTrue(worker.learn_one(s))
        self.assertIn("小幅色差",s.feedback(True,["neutral"])[0]["relaxed"])
        self.assertFalse(s.claim(True))
        self.assertEqual(len(desk.export(s)["jobs"]),5)
        s.control("resume")
        self.assertEqual(desk.summary(s)["counts"]["e_queued"],15)

    def test_pause_round_feedback_calibrates_once_before_any_new_revision(self):
        _,_,h=self.five_versions()
        s=self.s
        s.control("pause")
        s.resolve(h["id"],h["id"],h["digest"],"redirect","发型覆盖范围需要检查")
        with patch.object(judge,'invoke',return_value={"delta":MINOR,"analysis":"发型偏差","lesson":"核对覆盖范围"}):
            worker.assess(s,s.claim(False))
        self.assertFalse(s.claim(False))
        self.assertFalse(s.claim(True))
        self.assertEqual(len(desk.trail(s,h["id"])["versions"]),5)
        self.assertEqual(desk.summary(s)["learning"][0]["lesson"],"核对覆盖范围")
        self.assertEqual(monitor.live(s,monitor.QueueMonitor())["learning"],0)
        s.control("resume")
        r=s.claim(False)[0]
        self.assertEqual(r["id"],h["id"])
        s.reviewed(r,dict(review(r,False),issues=["human"],lesson="修复提示"),"r","a")
        self.assertEqual(desk.summary(s)["learning"][0]["lesson"],"核对覆盖范围")
        self.assertEqual(s.claim(True)[0]["rev"],6)

    def test_paused_panel_direction_can_resume_during_learning(self):
        _,_,h=self.five_versions()
        s=self.s
        s.control("pause")
        s.resolve(h["id"],h["id"],h["digest"],"redirect","保留刘海")
        r=s.claim(False)[0]
        self.assertTrue(r["rules_only"])
        s.control("resume")
        s.calibrated(r,{"delta":MINOR,"analysis":"发型有偏差","lesson":"核对刘海"})
        self.assertEqual(desk.summary(s)["learning"][0]["lesson"],"核对刘海")
        self.assertEqual(s.claim(False)[0]["id"],h["id"])
        self.assertFalse(desk.summary(s)["deferred"])

    def test_pause_during_review_retains_result_and_defers_retry(self):
        s=self.s
        r=self.generate()
        s.control("pause")
        s.reviewed(r,review(r,False),"v","a")
        self.assertEqual(desk.summary(s)["deferred"],{"redraw":1})
        self.assertEqual(desk.summary(s)["states"],{"rejected":1})
        s.control("resume")
        self.assertIn("red jacket",s.claim(True)[0]["prompt"])

    def test_gate_atomic_and_idempotent(self):
        r = self.generate()
        self.assertRaises(Conflict, self.s.decide, r["id"], r["digest"], "accept")
        self.assertRaises(Conflict, desk.visible, self.s, r["id"])
        self.s.reviewed(r, review(r), "spec", "anchor")
        with self.assertRaises(sqlite3.IntegrityError), self.s.connect() as c:
            c.execute("INSERT INTO jobs(pid,kind,parent,rev,prompt,state) VALUES('p0001','happy',?,1,'x','queued')",
                      (r["id"],))
        self.assertFalse(self.s.claim(True))
        self.assertRaises(Conflict, self.s.decide, r["id"], "bad", "accept")
        self.s.decide(r["id"], r["digest"], "accept")
        self.assertRaises(Conflict, self.s.decide, r["id"], r["digest"], "accept")
        self.assertRaises(Conflict, self.s.decide, r["id"], r["digest"], "reject", "test")
        with self.s.connect(False) as c:
            children = c.execute("SELECT * FROM jobs WHERE parent=?", (r["id"],)).fetchall()
        self.assertEqual(len(children), 15)
        self.assertEqual({j["kind"]:j["prompt"] for j in children},{k:v["prompt"] for k,v in EMOTIONS.items()})

    def test_machine_reject_new_local_version(self):
        r = self.generate()
        self.s.reviewed(r, review(r, False), "v1", "anchor")
        self.assertRaises(Conflict, desk.visible, self.s, r["id"])
        self.assertEqual(desk.summary(self.s)["pending"], [])
        new = self.generate()
        self.assertEqual(new["rev"], 2)
        self.assertIn("red jacket", new["prompt"])
        self.assertEqual(self.s.get(r["id"])["prompt"], TEMPLATE.format(person="Short hair.", possessive="their"))
        self.assertFalse(self.s.claim(True))

    def test_reject_human_feedback_scoped_to_stage(self):
        r = self.generate()
        self.s.reviewed(r, review(r), "v1", "anchor")
        self.assertRaises(ValueError, self.s.decide, r["id"], r["digest"], "reject", "  ")
        self.s.decide(r["id"], r["digest"], "reject", "刘海错误")
        self.assertFalse(self.s.claim(True))
        self.assertFalse(self.s.feedback(True))
        self.assertEqual(self.s.feedback(False), [])
        again = self.s.claim(False)[0]
        self.assertEqual(worker.inputs(self.s, again)["human"], "刘海错误")
        self.assertRaises(Conflict, self.s.reviewed, again, review(again), "v2", "new")
        update = dict(review(again, False),issues=["human"],lesson="有刘海时核对分缝和长度")
        judge.validate([worker.inputs(self.s,again)],{"reviews":[update]})
        self.s.reviewed(again, update, "v2", "new")
        self.assertEqual(self.s.feedback(True)[0]["reason"], update["lesson"])
        r2 = self.generate()
        self.assertIn("刘海错误", str(worker.inputs(self.s,r2)["prior"]))
        self.assertEqual(self.s.get(r["id"])["decision"], "reject")
        self.assertFalse(desk.summary(self.s)["pending"])

    def test_expression_uses_only_accepted_parent_and_retries_one(self):
        a = self.accept_anchor()
        r = self.generate()
        self.assertEqual(r["parent"], a["id"])
        self.assertEqual(worker.inputs(self.s, r)["images"][1], self.s.image(a))
        self.s.reviewed(r, review(r, False), "v2", "expression")
        with self.s.connect(False) as c:
            siblings = c.execute("SELECT * FROM jobs WHERE kind!=? AND parent IS NOT NULL", (r["kind"],)).fetchall()
            retry = c.execute("SELECT * FROM jobs WHERE rev=2").fetchone()
        self.assertEqual(len(siblings), 14)
        self.assertTrue(all(j["rev"]==1 and j["prompt"]==EMOTIONS[j["kind"]]["prompt"] for j in siblings))
        self.assertEqual(retry["parent"], a["id"])
        self.assertIn("red jacket", retry["prompt"])
        self.assertEqual(self.s.get(a["id"])["state"], "approved")
        self.s.image(a).write_bytes(b"changed")
        self.assertRaises(Conflict, self.s.parent, retry)

    def test_whole_set_independent_human_gate(self):
        self.accept_anchor()
        for i in range(15):
            j = self.generate()
            self.s.reviewed(j,review(j),"v2","expression")
        d = desk.summary(self.s)
        self.assertEqual(d["counts"]["e_pending"], 15)
        self.assertEqual(d["decisions"], {"accept":1})
        self.s.decide(j["id"], j["digest"], "accept")
        self.assertEqual(len(desk.summary(self.s)["pending"]), 14)
        self.assertFalse(self.s.claim(True))

    def test_replacement_confined_to_one_action_segment(self):
        self.accept_anchor()
        r=self.generate()
        initial=EMOTIONS[r["kind"]]["prompt"]
        replacement="Keep the complete oval sunglasses and smile with a wide grin."
        self.s.reviewed(r,review(r,False,"REPLACE: "+replacement),"v","expression")
        with self.s.connect(False) as c:
            prompt=c.execute("SELECT prompt FROM jobs WHERE rev=2").fetchone()[0]
        self.assertEqual(prompt,initial.split(". ")[0]+". "+replacement+" Keep the precise"+
                         initial.split("Keep the precise",1)[1])
        self.assertNotIn("REPLACE:",prompt)
        self.assertEqual(self.s.get(r["id"])["prompt"],initial)

    def test_upgrade_can_handle_inflight_old_critic(self):
        a=self.accept_anchor()
        fix="Crying behind dark sunglasses. The rims occlude the tears."
        with self.s.connect() as c:
            for kind, spec in EMOTIONS.items():
                c.execute("""INSERT INTO jobs(pid,kind,parent,rev,prompt,state)
                          VALUES(?,?,?,2,?,'queued')""",
                          (a["pid"],kind,a["id"],spec["prompt"]+LEGACY+fix))
            for r in c.execute("SELECT kind,prompt FROM jobs WHERE rev=2"):
                self.assertEqual(r["prompt"],repair_prompt(r["kind"],"REPLACE: "+fix))

    def test_interrupted_claim_and_error_never_auto_pass(self):
        job = self.s.claim(True)[0]
        self.s.recover()
        r = self.generate()
        self.assertEqual(job["id"], r["id"])
        self.s.recover()
        r = self.s.claim(False)[0]
        self.s.error(r, False, RuntimeError("offline"))
        self.assertFalse(desk.summary(self.s)["pending"])
        self.assertEqual(self.s.get(r["id"])["state"], "review")
        self.s.control("pause")
        self.assertFalse(self.s.claim(True))
        self.s.control("resume")

    def test_invalid_verdict(self):
        r = self.generate()
        v = review(r)
        data = worker.inputs(self.s,r)
        for payload in ([], [v,v], [dict(v,key="other")], [dict(v,issues=["pose"])],
                        [dict(v,verdict="fail")], [dict(v,evidence=" ")]):
            self.assertRaises(ValueError, judge.validate, [data], {"reviews":payload})
        self.assertRaises(ValueError, judge.validate, [dict(data,human="错")], {"reviews":[v]})

    def five_versions(self):
        attempts=[]
        for i in range(5):
            r = self.generate()
            self.s.reviewed(r, review(r,False,f"Retain the exact short black fringe, variation {i}"), "v1","a")
            attempts.append(r)
        self.assertFalse(self.s.claim(True))
        self.assertFalse(desk.summary(self.s)["pending"])
        self.assertEqual(len(desk.summary(self.s)["panels"]),1)
        return attempts[0],attempts[1],attempts[-1]

    def test_panel_atomic_select_old_anchor_and_learn(self):
        chosen,_,h=self.five_versions()
        s=self.s
        self.assertEqual(desk.summary(s)["panels"][0]["cause"],"fails")
        self.assertRaises(Conflict,s.decide,h["id"],h["digest"],"accept")
        self.assertRaises(Conflict,s.resolve,h["id"],chosen["id"],"bad","accept")
        s.resolve(h["id"],chosen["id"],chosen["digest"],"accept")
        self.assertRaises(Conflict,s.resolve,h["id"],h["id"],h["digest"],"accept")
        self.assertEqual(desk.visible(s,chosen["id"])["decision"],"accept")
        self.assertEqual(s.get(h["id"])["state"],"rejected")
        self.assertEqual(json.loads(s.get(chosen["id"])["verdict"])["verdict"],"fail")
        with s.connect(False) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM jobs WHERE parent=?",(chosen["id"],)).fetchone()[0],15)
        self.assertEqual(bundle.bundle(s,s.home/'actual.zip',15,accepted_only=True),1)
        self.assertEqual(s.feedback(False,["happy"]),[])
        self.assertFalse(s.feedback(True,["neutral"]))
        with patch.object(judge,'invoke',return_value={"delta":MINOR,"analysis":"不影响辨认","lesson":"小幅发色差异允许，发型变化仍拒绝"}) as call:
            self.assertTrue(worker.learn_one(s))
            self.assertEqual(call.call_args.args[0][0]["images"][-1],s.image(chosen))
            self.assertFalse(worker.learn_one(s))
        self.assertIn("发色差异",s.feedback(True,["neutral"])[0]["relaxed"])
        self.assertIn("不影响",desk.summary(s)["learning"][0]["analysis"])

    def test_redirect_updates_only_current_chain_and_preserves_cumulative_limit(self):
        first,_,h=self.five_versions()
        s=self.s
        self.assertRaises(ValueError,s.resolve,h["id"],h["id"],h["digest"],"redirect","  ")
        self.assertRaises(Conflict,s.resolve,h["id"],first["id"],first["digest"],"redirect","侧重点")
        s.resolve(h["id"],h["id"],h["digest"],"redirect","头发应当贴额")
        r=s.claim(False)[0]
        data=worker.inputs(s,r)
        self.assertEqual(data["human"],"头发应当贴额")
        self.assertEqual(data["previous_verdict"]["verdict"],"fail")
        v=dict(review(r,False,"Preserve the flat swept fringe."),issues=["human"],lesson="核对额前发型")
        s.reviewed(r,v,"rr","repair")
        self.assertIn("核对额前",str(s.feedback(True,["neutral"])))
        self.assertEqual(desk.summary(s)["learning"][0]["lesson"],v["lesson"])
        for i in range(6,7):
            r=self.generate()
            self.assertEqual(r["rev"],i)
            if i==6:self.assertIn("flat swept fringe",r["prompt"])
            s.reviewed(r,review(r,False,f"Keep hair visible, variation {i}"),"v","a")
        self.assertFalse(s.claim(True))
        self.assertEqual(desk.summary(s)["panels"][0]["rev"],6)

    def test_uncertain_expression_other_chain_and_tamper(self):
        a=self.accept_anchor()
        s=self.s
        v=self.generate()
        unsure=dict(review(v),verdict="unsure",issues=["emotion"])
        judge.validate([worker.inputs(s,v)],{"reviews":[unsure]})
        s.reviewed(v,unsure,"v","e")
        self.assertFalse(desk.summary(s)["panels"])
        again=s.claim(False,rechecks_only=True)[0]
        self.assertEqual(again["id"],v["id"])
        self.assertEqual(worker.inputs(s,again)["recheck"],"unsure")
        s.reviewed(again,review(v),"v2","e")
        self.assertEqual(desk.summary(s)["pending"][0]["id"],v["id"])
        other=self.generate()
        self.assertNotEqual(v["kind"],other["kind"])
        self.assertRaises(Conflict,s.resolve,v["id"],other["id"],other["digest"],"accept")
        self.assertEqual(len(desk.trail(s,v["id"])["family"]),16)
        self.assertFalse(s.feedback(False,[other["kind"]]))
        self.assertEqual(s.get(a["id"])["state"],"approved")
        s.image(other).write_bytes(b"changed")
        self.assertRaises(Conflict,s.reviewed,other,review(other),"v","e")

    def test_migrate_existing_retries_and_resume_draft(self):
        s=self.s
        for i in range(3):
            h=self.generate()
            s.reviewed(h,review(h,False),"v","a")
        with s.connect() as c:
            s.panel(c,h["id"],"limit")
            c.execute("UPDATE jobs SET state='parked' WHERE rev=4")
        s.recover()
        s.recover()
        self.assertFalse(desk.summary(s)["panels"])
        self.assertFalse(s.claim(True))
        self.assertEqual(len(desk.trail(s,h["id"])["versions"]),3)
        self.assertRaises(Conflict,s.resolve,h["id"],h["id"],h["digest"],"accept")
        r=s.claim(False,rechecks_only=True)[0]
        s.reviewed(r,review(r,False,"New individual repair."),"r","a")
        self.assertEqual(desk.trail(s,h["id"])["failures"],3)
        self.assertEqual(desk.summary(s)["rechecks"]["done"],1)
        queued=s.claim(True)[0]
        self.assertEqual(queued["rev"],4)
        self.assertIn("New individual repair",queued["prompt"])

    def test_immediate_repeat_filter_progress_and_trace(self):
        s=self.s
        m=monitor.QueueMonitor()
        self.assertEqual(monitor.live(s,m)["queue"][0]["rev"],1)
        first=self.generate()
        self.assertRaises(Conflict,desk.traceable,s,first["id"])
        s.reviewed(first,review(first,False),"x","a")
        second=self.generate()
        s.reviewed(second,review(second,False),"x","a")
        self.assertFalse(desk.summary(s)["panels"])
        self.assertEqual(s.claim(True)[0]["rev"],3)
        self.assertEqual(monitor.live(s,m)["rejected"],2)
        self.assertEqual(desk.rejected(s,{"who":["human"]})["total"],0)
        self.assertEqual(desk.rejected(s,{"who":["agent"],"pid":["0001"]})["total"],2)
        self.assertEqual(len(desk.trail(s,first["id"])["versions"]),3)
        self.assertTrue(desk.comparison(s,desk.traceable(s,first["id"])))
        self.assertRaises(Conflict, s.decide,first["id"],first["digest"],"accept")

    def test_pass_after_four_rejections_and_old_pass_recheck(self):
        s=self.s
        for i in range(4):
            r=self.generate()
            s.reviewed(r,review(r,False),"v","a")
            self.assertFalse(desk.summary(s)["panels"])
        h=self.generate()
        s.reviewed(h,review(h),"v","a")
        s.recover()
        self.assertEqual(desk.summary(s)["pending"][0]["id"],h["id"])
        with s.connect() as c:
            s.panel(c,h["id"],"limit")
        s.recover()
        self.assertFalse(desk.summary(s)["pending"])
        self.assertFalse(desk.summary(s)["panels"])
        r=s.claim(False,rechecks_only=True)[0]
        s.reviewed(r,review(r,False),"v2","b")
        self.assertEqual(desk.summary(s)["panels"][0]["failures"],5)
        self.assertEqual(desk.trail(s,h["id"])["versions"][-1]["checks"][0]["previous"]["verdict"],"pass")
        s.resolve(h["id"],h["id"],h["digest"],"redirect","保留短发")
        r=s.claim(False)[0]
        s.reviewed(r,dict(review(r,False,"Fix short black hair."),issues=["human"],lesson="短发"),"r","a")
        r=self.generate()
        s.reviewed(r,review(r),"v","a")
        s.recover()
        self.assertEqual(desk.summary(s)["pending"][0]["rev"],6)
        self.assertFalse(desk.summary(s)["panels"])
        self.assertEqual(desk.trail(s,h["id"])["failures"],5)

    def test_human_return_is_never_agent_failure(self):
        s=self.s
        r=self.generate()
        s.reviewed(r,review(r),"v","a")
        s.decide(r["id"],r["digest"],"reject","还需调整")
        j=s.claim(False)[0]
        s.reviewed(j,dict(review(j,False),lesson="检查发色",issues=["human"]),"r","a")
        s.recover()
        self.assertEqual(desk.trail(s,j["id"])["failures"],0)

    def test_major_changes_wait_for_signed_choice_and_survive_restart(self):
        s=self.s
        r=self.generate()
        s.reviewed(r,review(r),"v","a")
        s.decide(r["id"],r["digest"],"reject","所有锚点都应该闭眼")
        s.control("pause")
        major=dict(level="major",topic="eyes",title="眼睛",baseline="睁眼",why="会改变姿态要求")
        s.calibrated(s.claim(False)[0],dict(delta=major,analysis="眼睛",lesson="闭眼"))
        self.assertFalse(s.feedback(True))
        row=desk.summary(s)["policies"][0]
        self.assertIsNone(row["choice"])
        with s.connect() as c:
            policy.choose(c,row["key"],"old",0)
            self.assertRaises(ValueError,policy.choose,c,row["key"],"new",0)
        self.assertEqual(s.feedback(True)[0]["selected"],"睁眼")
        with s.connect() as c:
            policy.choose(c,row["key"],"new",1)
        s.recover()
        self.assertTrue(desk.summary(s)["paused"])
        self.assertIn(dict(kind="neutral",selected="闭眼"),s.feedback(True))
        self.assertNotIn("闭眼",str(s.feedback(False,["happy"])))
        self.assertEqual(len([x for x in desk.export(s)["choices"] if x["policy"]==row["key"]]),2)

    def test_scoped_thinking_and_symbol_exceptions(self):
        s=self.s
        self.accept_anchor()
        with s.connect() as c:
            j=c.execute("SELECT * FROM jobs WHERE kind='thinking'").fetchone()
            for key in policy.TOPICS:
                policy.propose(c,j["id"],key,policy.TOPICS[key])
                policy.choose(c,key,"new",0)
        self.assertFalse(s.feedback(True))
        self.assertEqual(len(s.feedback(False,["angry"])),1)
        self.assertEqual(len(s.feedback(False,["frightened"])),2)
        chosen=str(s.feedback(False,["thinking"]))
        for check in ("右手托下巴","食指指嘴","3–4","小气泡","共边"):
            self.assertIn(check,chosen)
        self.assertNotIn("瞳孔",chosen)
        repair=repair_prompt("thinking","REPLACE: Furrow brows and look up diagonally.",True)
        self.assertNotIn("direct gaze",repair)
        self.assertNotIn("hands out of view",repair)
        self.assertIn("hands out of view",EMOTIONS["thinking"]["prompt"])
        self.assertIn("hands out of view",repair_prompt("happy","REPLACE: Smile.",True))

    def test_signed_policy_defaults_and_ui_override(self):
        s=self.s
        s.recover()
        self.assertEqual(len(s.feedback(False,["thinking"])),3)
        self.assertIn("纯灰白",str(s.feedback(True)))
        self.assertNotIn("纯灰白",str(s.feedback(False,["thinking"])))
        with s.connect() as c:
            policy.choose(c,"gaze","old",1)
        s.recover()
        self.assertIn("专注正视",str(s.feedback(False,["thinking"])))
        self.assertNotIn("右手托下巴",str(s.feedback(False,["thinking"])))

    def test_second_unsure_retries_do_not_create_votes_or_panel(self):
        s=self.s
        r=self.generate()
        unsure=dict(review(r),verdict="unsure",issues=["pose"])
        s.reviewed(r,unsure,"v","e")
        r=s.claim(False,rechecks_only=True)[0]
        self.assertRaises(Conflict,s.reviewed,r,unsure,"v","e")
        self.assertFalse(desk.summary(s)["panels"])
        self.assertEqual(desk.trail(s,r["id"])["failures"],0)

    def test_major_selected_anchor_is_not_learned_before_confirmation(self):
        s=self.s
        chosen,_,h=self.five_versions()
        s.resolve(h["id"],chosen["id"],chosen["digest"],"accept")
        proposal=dict(level="major",topic="hat",title="帽子",baseline="保留帽子",why="影响身份")
        answer=dict(analysis="摘帽",lesson="允许摘帽",delta=proposal)
        with patch.object(judge,"invoke",return_value=answer):
            self.assertTrue(worker.learn_one(s))
        self.assertNotIn("允许摘帽",str(s.feedback(True)))
        proposal=desk.summary(s)["policies"][0]
        self.assertEqual(proposal["examples"][0]["id"],chosen["id"])
        self.assertIsNone(proposal["choice"])
        self.assertEqual(s.get(chosen["id"])["state"],"approved")

    def test_recheck_reverses_previous_fail_without_redrawing(self):
        s=self.s
        r=self.generate()
        s.reviewed(r,review(r,False),"old","a")
        with s.connect() as c:
            s.panel(c,r["id"],"repeat")
            c.execute("UPDATE jobs SET state='parked' WHERE rev=2")
        s.recover()
        s.control("pause")
        self.assertFalse(s.claim(False,rechecks_only=True))
        s.control("resume")
        j=s.claim(False,rechecks_only=True)[0]
        s.reviewed(j,review(j),"new","b")
        self.assertFalse(s.claim(True))
        self.assertEqual(s.get(r["id"])["state"],"pending")
        self.assertIsNone(s.get(r["id"])["repair"])
        trail=desk.trail(s,j["id"])
        self.assertEqual(trail["versions"][0]["checks"][0]["previous"]["verdict"],"fail")
        self.assertEqual(trail["failures"],1)
        s.decide(j["id"],j["digest"],"accept")
        self.assertEqual(desk.summary(s)["counts"]["e_queued"],15)

    def test_irritation_in_template_repairs_and_review(self):
        s=self.s
        s.recover()
        self.assertEqual(desk.summary(s)["labels"]["upset"],"烦躁")
        for prompt in (EMOTIONS["upset"]["prompt"],repair_prompt("upset","REPLACE: Preserve tinted glasses.")):
            for phrase in ("knitted brows","flat-topped round eyes","tiny wavy mouth","one isolated squiggle"):
                self.assertIn(phrase,prompt)
        spec=judge.instructions(False,s.feedback(False,["upset"]))
        for phrase in ("烦躁","仅一条","虹膜","下半眼","短小","没有泪滴"):
            self.assertIn(phrase,spec)
        self.assertNotIn("委屈",spec)
        self.assertIn("streaming blue tear drops",EMOTIONS["crying"]["prompt"].lower())
        self.assertNotIn("下半眼",str(s.feedback(False,["crying"])))

    def test_retire_legacy_upset_only_once_and_keep_signatures(self):
        s=self.s
        a=self.accept_anchor()
        s.control("pause")
        with s.connect() as c:
            jid=c.execute("SELECT id FROM jobs WHERE kind='upset'").fetchone()[0]
            old='Edit this same chibi sticker to express upset. Upset expression: unhappy eyes.'
            c.execute("""UPDATE jobs SET prompt=?,state='approved',decision='accept',verdict=?,digest='old'
                      WHERE id=?""",(old,pack(dict(verdict="fail",evidence="old")),jid))
            c.execute("INSERT INTO panels(head,action,cause,chosen) VALUES(?,'accept','limit',?)",(jid,jid))
            c.execute("INSERT INTO agent_fails(job) VALUES(?)",(jid,))
            c.execute("INSERT INTO lessons VALUES(?,'upset','reason','obsolete')",(jid,))
            policy.propose(c,jid,"old-topic",("upset","旧目标","old","obsolete","已变更"))
            policy.choose(c,"old-topic","new",0)
            c.execute("INSERT INTO rechecks(job,source,previous) VALUES(?,'migration','{}')",(jid,))
        s.recover()
        s.recover()
        self.assertFalse(s.claim(True))
        self.assertRaises(Conflict,s.get,jid)
        self.assertEqual(s.get(a["id"])["decision"],"accept")
        self.assertNotIn("obsolete",str(s.feedback(False,["upset"])))
        with s.connect(False) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM jobs WHERE parent=?",(a["id"],)).fetchone()[0],15)
            self.assertEqual(c.execute("SELECT decision FROM retired_upset_jobs WHERE id=?",(jid,)).fetchone()[0],"accept")
            self.assertEqual(c.execute("SELECT count(*) FROM retired_upset_choices").fetchone()[0],1)
            self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())
            rows=c.execute("SELECT * FROM jobs WHERE kind='upset'").fetchall()
            self.assertEqual(len(rows),1)
            r=rows[0]
            self.assertNotEqual(r["id"],jid)
            self.assertEqual((r["state"],r["rev"],r["parent"]),("queued",1,a["id"]))
            self.assertEqual(r["prompt"],EMOTIONS["upset"]["prompt"])
            self.assertEqual(s.failures(c,r),0)
            self.assertIn("upset-irritated",s.folder(r).parts)

    def test_replace_unstarted_pilot_preserve_rendered_and_other_prompts(self):
        s=self.s
        a=self.accept_anchor()
        first="Edit this same chibi sticker to show clear irritation and exasperation with furrowed brows."
        with s.connect() as c:
            c.execute("UPDATE jobs SET prompt=?,state='review',digest='rendered' WHERE kind='upset'",(first,))
            c.execute("""INSERT INTO jobs(pid,kind,parent,rev,prompt,state) VALUES(?, 'upset',?,2,?,'queued')""",
                      (a["pid"],a["id"],first))
        s.recover()
        with s.connect(False) as c:
            self.assertEqual([r[0] for r in c.execute("SELECT prompt FROM jobs WHERE kind='upset' ORDER BY rev")],
                             [first,EMOTIONS["upset"]["prompt"]])
            self.assertEqual(c.execute("SELECT prompt FROM jobs WHERE kind='crying'").fetchone()[0],EMOTIONS["crying"]["prompt"])

    def test_custom_policy_applies_verbatim_to_one_scope_and_can_switch(self):
        s=self.s
        s.recover()
        rule="保留波浪线。\n不要按波峰数驳回。"
        with s.connect() as c:
            for bad in (None,"  ",[],55,"很"*501,"a\x00b"):
                self.assertRaises(ValueError,policy.choose,c,"irritation","custom",1,bad)
            policy.choose(c,"irritation","custom",1," "+rule+" ")
            self.assertRaises(ValueError,policy.choose,c,"irritation","new",1)
        s=Store(s.home,s.qa,rules=None)
        s.recover()
        self.assertIn(dict(kind="upset",selected=rule),s.feedback(False,["upset"]))
        self.assertNotIn("波峰数",str(s.feedback(False,["crying"])))
        self.assertNotIn("波峰数",str(s.feedback(True)))
        with s.connect() as c:
            policy.choose(c,"irritation","old",2)
            self.assertEqual(c.execute("SELECT custom FROM choices WHERE policy='irritation' AND revision=2").fetchone()[0],rule)
        self.assertNotIn("波峰数",str(s.feedback(False,["upset"])))
        with s.connect() as c:
            policy.choose(c,"irritation","custom",3,"更新条件")
        self.assertIn(dict(kind="upset",selected="更新条件"),s.feedback(False,["upset"]))

    def test_upgrade_legacy_policy_schema_keeps_associations(self):
        s=self.s
        with s.connect(False) as c:
            c.executescript("""
                DROP TABLE examples;
                DROP TABLE choices;
                DROP TABLE policies;
                CREATE TABLE policies(key TEXT PRIMARY KEY,scope TEXT,title TEXT,baseline TEXT,proposal TEXT,
                 why TEXT,choice TEXT CHECK(choice IN ('old','new')),revision INTEGER DEFAULT 0,decided INTEGER);
                CREATE TABLE choices(policy TEXT REFERENCES policies(key),revision INTEGER,choice TEXT,
                 at INTEGER DEFAULT (unixepoch()),PRIMARY KEY(policy,revision));
                CREATE TABLE examples(job INTEGER REFERENCES jobs(id),policy TEXT REFERENCES policies(key),
                 PRIMARY KEY(job,policy));
                INSERT INTO policies VALUES('demo','neutral','主题','原','新','区别','new',1,unixepoch());
                INSERT INTO choices(policy,revision,choice) VALUES('demo',1,'new');
                INSERT INTO examples VALUES(1,'demo');
            """)
        s=Store(s.home,s.qa,rules=None)
        with s.connect() as c:
            self.assertEqual(policy.list_all(c)[0]["total"],1)
            self.assertEqual(policy.effective(c,True,[])[0]["selected"],"新")
            policy.choose(c,"demo","custom",1,"我的标准")
            self.assertEqual(c.execute("SELECT count(*) FROM choices").fetchone()[0],2)
            self.assertFalse(c.execute("PRAGMA foreign_key_check").fetchall())

    def test_expression_only_is_durable_and_global_resume_does_not_thaw(self):
        s=self.s
        self.accept_anchor()
        self.add_person("p0002")
        s.scan()
        s.control("freeze_anchors")
        self.add_person("p0003")
        s.scan()
        s.control("pause")
        self.assertFalse(s.claim(True))
        s.control("resume")
        s=Store(s.home,s.qa,rules=None)
        s.recover()
        snap=desk.summary(s)
        self.assertTrue(snap["anchorsFrozen"])
        self.assertEqual(snap["total"],2)
        self.assertEqual(snap["states"]["anchor_hold"],1)
        self.assertEqual(snap["counts"]["e_queued"],15)
        with patch.object(worker,"cached",side_effect=AssertionError("no anchor cache")):
            worker.prefetch(s)
        self.assertTrue(all(r["kind"]!="neutral" for r in s.claim(True,30,preview=True)))
        s.control("resume_anchors")
        self.assertFalse(desk.summary(s)["anchorsFrozen"])

    def test_frozen_anchor_review_held_and_no_priority_bypass(self):
        s=self.s
        r=self.generate()
        s.recover()
        s.control("freeze_anchors")
        self.assertFalse(s.claim(False))
        self.assertEqual(s.get(r["id"])["state"],"anchor_review_hold")
        with s.connect() as c:
            c.execute("UPDATE jobs SET decision='reject',state='rejected',reason='修改发型' WHERE id=?",(r["id"],))
            s.enqueue_revision(c,r,"another prompt")
        self.assertFalse(s.claim(True))
        with patch.object(priority,"produce") as draw:
            self.assertFalse(priority.prioritize(s))
            draw.assert_not_called()

    def test_expression_inspection_is_immediate_and_catches_stale_decisions(self):
        s=self.s
        self.accept_anchor()
        s.recover()
        a=self.generate()
        s.reviewed(a,review(a),"v","s")
        with s.connect(False) as c:
            old=expressions.profile(c,a["kind"])
        s.decide(a["id"],a["digest"],"reject","镜框下方缺失，嘴巴过宽，贴纸白边不完整")
        with s.connect(False) as c:
            new=expressions.profile(c,a["kind"])
        self.assertNotEqual(old["stamp"],new["stamp"])
        self.assertTrue({"outline","mouth","glasses"}.issubset(new["examples"]))
        self.assertIsNone(s.get(a["id"])["repair"])
        self.assertNotIn("镜框下方缺失",str(new))
        # A current result with a stale policy stamp must be re-read, without a vote.
        b=self.s.claim(True)[0]
        with patch.object(worker.render,"generate") as render_one:
            def save(qa,source,parent,kind,prompt,folder,**kw):
                folder.mkdir(parents=True)
                Image.new("RGB",(768,768)).save(folder/(kind+".png"))
            render_one.side_effect=save
            worker.produce(s,b)
        with s.connect() as c:
            c.execute("UPDATE jobs SET state='reviewing' WHERE id=?",(b["id"],))
        row=dict(s.get(b["id"]),photo_digest=b["photo_digest"],criteria="obsolete")
        self.assertFalse(s.reviewed(row,review(row),"v2","s2"))
        self.assertEqual(s.get(b["id"])["state"],"review")
        self.assertEqual(desk.trail(s,b["id"])["failures"],0)

    def test_numeric_evidence_and_missing_observations_block_approval(self):
        self.s.recover()
        with self.s.connect(False) as c:
            for kind,count,drops,expected in (("confused",1,0,"pass"),("tired",4,0,"unsure"),
                   ("happy",3,0,"pass"),("crying",2,0,"pass"),("crying",2,3,"pass"),
                   ("crying",2,6,"unsure"),("crying",1,0,"unsure"),("upset",2,0,"unsure")):
                r=dict(kind=kind,key="one",plan=expressions.profile(c,kind)["plan"])
                checks={k:dict(ok=True,evidence="画面中已核对") for k in judge.VISUAL_KEYS}
                checks.update(count=count,drops=drops)
                v=dict(review(dict(kind=kind,pid="p0001",rev=1)),key="one",checks=checks)
                result=judge.validate([r],dict(reviews=[v]))
                self.assertEqual(result["one"]["verdict"],expected)
            checks.pop("face")
            self.assertRaises(ValueError,judge.validate,[r],dict(reviews=[v]))

    def test_signed_rules_change_generation_and_preserve_submitted_work(self):
        s=self.s
        self.accept_anchor()
        s.recover()
        with s.connect() as c:
            c.execute("INSERT INTO policies(key,scope,title,baseline,proposal,why) VALUES('test-knot','upset','烦躁符号改为缠绕思绪团','原','新','更新')")
            policy.choose(c,"test-knot","new",0)
            for kind,part in [("upset","tangled"),("confused","Two distinct"),("thinking","diagonally upward"),
                              ("crying","each lower eyelid"),("frightened","original iris color")]:
                r=dict(c.execute("SELECT * FROM jobs WHERE kind=?",(kind,)).fetchone())
                s.prepare_render(c,r)
                self.assertIn(part,r["prompt"])
                self.assertNotIn("direct gaze",r["prompt"] if kind=="thinking" else "")
            other=dict(c.execute("SELECT * FROM jobs WHERE kind='tired'").fetchone())
            folder=s.folder(other)
            folder.mkdir(parents=True)
            (folder/"attempt.json").write_text("{}")
            s.prepare_render(c,other)
            self.assertEqual(other["prompt"],EMOTIONS["tired"]["prompt"])

    def test_old_repairs_follow_counts_without_breaking_removals(self):
        samples=[
            ("proud","Keep all four yellow sparkles fully bordered.","Keep both yellow sparkles fully bordered."),
            ("excited","Give each of the four floating yellow sparkles its own border.","Give each of the two floating yellow sparkles its own border."),
            ("happy","Keep the eyes, four white-bordered sparkles and necklace.","Keep the eyes, two white-bordered sparkles and necklace."),
            ("confused","Give all four question marks a solid white sticker outline.","Give both question marks a solid white sticker outline."),
        ]
        for kind,original,expected in samples:
            self.assertEqual(expressions.align_counts(original,kind,[1,3]),expected)
        for text in ["Remove four peripheral sparkles, leaving two four-point stars.",
                     "Erase all four yellow stars. Add three small yellow four-point sparkles.",
                     "Keep a white backing around all four tips and pointed valleys.",
                     "Keep two yellow four-point sparkles."]:
            self.assertEqual(expressions.align_counts(text,"happy",[1,3]),text)

    def test_local_count_wins_over_a_different_in_range_template_count(self):
        self.s.recover()
        with self.s.connect(False) as c:
            for kind,fix,expected,unwanted in [
                    ("tired","Place exactly two black uppercase Z letters beside the head.","Two simple black","Three simple black"),
                    ("confused","Retain three complete question marks.","Three distinct black","Two distinct black")]:
                base=EMOTIONS[kind]["prompt"]
                text=expressions.prepare(c,dict(kind=kind,prompt=repair_prompt(kind,fix)),base)
                self.assertIn(fix,text)
                self.assertIn(expected,text)
                self.assertNotIn(unwanted,text)

    def test_new_crying_range_keeps_history_without_repeating_the_old_constraint(self):
        self.s.recover()
        with self.s.connect() as c:
            old="每眼一条主泪柱，允许1-3滴泪滴在泪柱下方，不得出现明显杂乱"
            policy.choose(c,"crying-streams","custom",1,old)
            c.execute("""INSERT INTO policies(key,scope,title,baseline,proposal,why)
                         VALUES('no-drops','crying','哭泣允许无散滴',?,'每眼一条主泪柱，允许泪柱下方有0至3滴散滴。','避免误拦')""",(old,))
            policy.choose(c,"no-drops","new",0)
            plan=expressions.profile(c,"crying")["plan"]
            self.assertEqual((plan["limits"],plan["max_drops"]),([2,2],3))
            self.assertNotIn(old,str(plan["active"]))
            self.assertIn("0至3滴",str(plan["active"]))
            self.assertEqual(c.execute("SELECT custom FROM choices WHERE policy='crying-streams' AND revision=2").fetchone()[0],old)
            policy.choose(c,"crying-streams","custom",2,"每眼一条主泪柱，允许0-2滴泪滴在泪柱下方")
            self.assertEqual(expressions.profile(c,"crying")["plan"]["max_drops"],2)

    def test_custom_selection_overrides_numeric_defaults(self):
        s=self.s
        s.recover()
        with s.connect() as c:
            policy.choose(c,"confused-quantity","custom",1,"允许1-2个问号")
            self.assertEqual(expressions.profile(c,"confused")["plan"]["limits"],[1,2])
            policy.choose(c,"confused-quantity","custom",2,"不限制问号数量")
            self.assertIsNone(expressions.profile(c,"confused")["plan"]["limits"])
            self.assertEqual(expressions.profile(c,"happy")["plan"]["limits"],[1,3])
            policy.choose(c,"crying-streams","custom",1,"每眼一条主泪柱，允许0-3滴泪滴在泪柱下方，不得出现明显杂乱")
            plan=expressions.profile(c,"crying")["plan"]
            self.assertEqual((plan["limits"],plan["max_drops"]),([2,2],3))
            base=EMOTIONS["crying"]["prompt"]
            actual=expressions.prepare(c,dict(kind="crying",prompt=base),base)
            self.assertIn("each lower eyelid",actual)
            self.assertNotIn("splash droplets",actual)

    def test_fused_graph_preserves_raw_and_cutout(self):
        graph={"17":{"inputs":{"images":["16",0]}}}
        cut={"1":{},"2":{"inputs":{"input":["1",0]}},"6":{"inputs":{"images":["2",0]}}}
        fused=render.combined_graph(graph,cut)
        self.assertEqual(fused["cut_2"]["inputs"]["input"],["16",0])
        self.assertEqual(fused["cut_6"]["inputs"]["images"],["cut_2",0])
        self.assertEqual(fused["17"],graph["17"])
        self.assertEqual(cut["2"]["inputs"]["input"],["1",0])

    def test_resolution_http_access_and_version_history(self):
        s=self.s
        first,_,head=self.five_versions()
        server=desk.serve(s,0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        url="http://127.0.0.1:"+str(server.server_port)
        client=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def request(path,body=None,origin=url):
            headers={"Origin":origin,"Content-Type":"application/json","X-Desk":"1"}
            req=urllib.request.Request(url+path,None if body is None else pack(body).encode(),headers)
            with client.open(req,timeout=5) as response:
                return response.read()
        with s.connect() as c:
            policy.propose(c,first["id"],"demo",("neutral","样例","原规则","新规则","条件变化"))
        choice=dict(key="demo",choice="new",revision=0)
        self.assertRaises(urllib.error.HTTPError,request,"/api/policy",choice,"https://example.invalid")
        self.assertTrue(json.loads(request("/api/policy",choice))["ok"])
        self.assertRaises(urllib.error.HTTPError,request,"/api/policy",choice)
        self.assertEqual(json.loads(request("/api/summary"))["policies"][0]["choice"],"new")
        body=dict(key="demo",choice="custom",revision=1,custom="我的规则")
        self.assertRaises(urllib.error.HTTPError,request,"/api/policy",dict(body,custom="  "))
        self.assertTrue(json.loads(request("/api/policy",body))["ok"])
        self.assertEqual(json.loads(request("/api/summary"))["policies"][0]["custom"],body["custom"])
        self.assertEqual(s.feedback(True)[0]["selected"],body["custom"])
        self.assertEqual(json.loads(request("/api/live"))["rejected"],5)
        self.assertEqual(json.loads(request("/api/rejected?who=agent&pid=p0001"))["total"],5)
        self.assertEqual(len(json.loads(request("/api/trail/1"))["versions"]),5)
        self.assertEqual(request("/candidate/1"),s.image(first).read_bytes())
        self.assertEqual(request("/source/1"),s.photo(first["pid"]).read_bytes())
        self.assertRaises(urllib.error.HTTPError,request,"/detail/1")
        body=dict(head=head["id"],id=first["id"],digest=first["digest"],action="accept")
        self.assertRaises(urllib.error.HTTPError,request,"/api/resolve",body,"https://example.invalid")
        self.assertTrue(json.loads(request("/api/resolve",body))["ok"])
        self.assertRaises(urllib.error.HTTPError,request,"/api/resolve",body)
        self.assertEqual(json.loads(request("/detail/1"))["decision"],"accept")
        self.assertEqual(json.loads(request("/export.json"))["panels"][0]["chosen"],first["id"])
        self.assertFalse(json.loads(request("/api/summary"))["panels"])

    def test_monitor_stale_queue_does_not_fake_steps(self):
        import time
        m=monitor.QueueMonitor()
        item=self.s.claim(True)[0]
        item["state"]="rendering"
        folder=self.s.folder(item)/"evidence"/item["kind"]
        folder.mkdir(parents=True)
        (folder/"generation.json").write_text(pack({"status":"submitted","prompt_id":"test"}))
        self.assertIn("等待 GPU 状态",m.stage(self.s,item))
        m.snapshot=(time.time(),{"test":4},5)
        self.assertIn("第 4 位",m.stage(self.s,item))
        m.snapshot=(time.time(),{"test":0},2)
        m.progress={"test":("11",2,4)}
        self.assertIn("2/4",m.stage(self.s,item))
        m.progress={"test":("cut_2",None,None)}
        self.assertIn("抠图",m.stage(self.s,item))

    def test_concurrent_choices_only_release_one_set(self):
        a,b,h=self.five_versions()
        outcomes=[]
        def sign(r):
            try:
                self.s.resolve(h["id"],r["id"],r["digest"],"accept")
                outcomes.append(True)
            except Conflict:
                outcomes.append(False)
        threads=[threading.Thread(target=sign,args=(j,)) for j in (a,b)]
        for t in threads:t.start()
        for t in threads:t.join()
        self.assertCountEqual(outcomes,[True,False])
        self.assertEqual(desk.summary(self.s)["counts"]["e_queued"],15)

    def test_no_unreviewed_image_in_bundle(self):
        a = self.accept_anchor()
        self.generate()
        path = self.s.home / "pairs.zip"
        self.assertRaises(ValueError,bundle.bundle,self.s,path,10)
        self.assertEqual(bundle.bundle(self.s,path,10,True),1)
        with zipfile.ZipFile(path) as z:
            self.assertEqual(z.namelist(),["p0001_neutral_v1.png","manifest.json"])
            entry = json.loads(z.read("manifest.json"))[0]
            self.assertEqual(entry["sha256"],a["digest"])
            self.assertEqual(entry["status"],"approved")

    def test_supplementary_critic_does_not_claim_busy_rows(self):
        anchor = self.generate()
        for n in range(2,5):
            self.add_person(f"p{n:04d}")
        self.s.scan()
        with self.s.connect() as c:
            c.execute("INSERT INTO settings VALUES('heartbeat',unixepoch())")
            c.execute("UPDATE jobs SET state='review' WHERE state='queued'")
        with patch.object(review_assist, "assess") as assess:
            self.assertTrue(review_assist.assist(self.s))
            rows=assess.call_args.args[1]
            self.assertEqual(len(rows),3)
            self.assertNotIn(anchor["id"],[r["id"] for r in rows])
            self.assertFalse(self.s.claim(False))

    def test_priority_only_takes_new_revision_after_human_rejection(self):
        self.assertFalse(priority.prioritize(self.s))
        r = self.generate()
        self.s.reviewed(r, review(r), "v1", "anchor")
        self.s.decide(r["id"], r["digest"], "reject", "刘海错误")
        self.assertFalse(priority.prioritize(self.s))
        failed = self.s.claim(False)[0]
        self.s.reviewed(failed,review(failed,False),"v2","changed")
        with patch.object(priority,"produce") as draw:
            self.s.control("pause")
            self.assertFalse(priority.prioritize(self.s))
            self.s.control("resume")
            self.assertTrue(priority.prioritize(self.s))
            self.assertEqual(draw.call_args.args[1]["rev"],2)
            self.assertFalse(self.s.claim(True))
            self.assertFalse(priority.prioritize(self.s))

    def test_loopback_download_and_post(self):
        server = desk.serve(self.s,0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        url = "http://127.0.0.1:" + str(server.server_port)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def get(path, data=None, origin=url):
            req = urllib.request.Request(url+path, None if data is None else pack(data).encode(),
                                         {"Origin":origin,"Content-Type":"application/json","X-Desk":"1"})
            with opener.open(req,timeout=5) as res:
                return res.read()
        r = self.generate()
        self.assertRaises(urllib.error.HTTPError,get,"/candidate/1")
        self.s.reviewed(r,review(r),"v1","anchor")
        self.assertEqual(len(json.loads(get("/api/summary"))["pending"]),1)
        with zipfile.ZipFile(io.BytesIO(get("/pending.zip"))) as z:
            self.assertEqual(z.namelist(),["p0001_neutral_v1.png"])
            self.assertEqual(z.read(z.namelist()[0]),get("/pair/1"))
        post = dict(id=1,digest=r["digest"],action="accept")
        self.assertRaises(urllib.error.HTTPError,get,"/api/decide",post,"https://example.invalid")
        self.assertTrue(json.loads(get("/api/decide",post))["ok"])
        self.assertRaises(urllib.error.HTTPError,get,"/api/decide",post)
        self.assertEqual(len(json.loads(get("/export.json"))["jobs"]),16)


if __name__ == "__main__":
    unittest.main()
