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
import priority
import review_assist
import worker
from store import Store, Conflict, EMOTIONS, TEMPLATE, sha, pack, LEGACY, repair_prompt


def review(r, ok=True, fix="Keep the original short hair and red jacket."):
    return dict(key=f'{r["pid"]}/{r["kind"]}/v{r["rev"]}', verdict="pass" if ok else "fail",
                evidence="短发，红色外套", inherited="", issues=[] if ok else ["identity"], lesson="", fix="" if ok else fix)


class GateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.s = Store(home / "data", home / "qa")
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
        def fake(qa, source, anchor, kind, prompt, folder):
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
        self.assertEqual(self.s.feedback(True)[0]["reason"], "刘海错误")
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

    def test_four_failures_cool_down_and_resume(self):
        for i in range(4):
            r = self.generate()
            self.s.reviewed(r, review(r,False,f"Retain the exact short black fringe, variation {i}"), "v1","a")
        self.assertEqual(len(desk.summary(self.s)["attention"]),1)
        self.assertFalse(self.s.claim(True))
        with self.s.connect() as c:
            c.execute("UPDATE jobs SET due=unixepoch() WHERE state='held'")
        self.assertEqual(self.s.claim(True)[0]["rev"],5)
        self.assertFalse(desk.summary(self.s)["pending"])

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
