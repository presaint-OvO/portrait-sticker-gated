"""Durable attempts. Human decisions are atomic in decide() and resolve()."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import time

import judge
import policy
import expressions
import focus
import rulebook
from upgrades import legacy_upset, migrate_upset, refine_upset

LIMIT = judge.REJECTION_LIMIT

ROOT = Path(__file__).resolve().parent
PROMPTS = ROOT / "prompts"
TEMPLATE = (PROMPTS / "neutral_prompt.txt").read_text("utf-8")
EMOTIONS = json.loads((PROMPTS / "emotions.json").read_text("utf-8"))
LABELS = {"neutral": "中性锚点", **{k: v["label"] for k, v in EMOTIONS.items()}}
if len(EMOTIONS) != 15 or "neutral" in EMOTIONS:
    raise ValueError("Expected 15 distinct emotions")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def pack(data):
    return json.dumps(data, ensure_ascii=False)


class Conflict(Exception):
    pass


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS people(
 pid TEXT PRIMARY KEY, digest TEXT NOT NULL, ordinal INTEGER NOT NULL,
 appearance TEXT, photo_digest TEXT);
CREATE TABLE IF NOT EXISTS specs(version TEXT PRIMARY KEY, spec TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(
 id INTEGER PRIMARY KEY, pid TEXT NOT NULL REFERENCES people(pid), kind TEXT NOT NULL,
 parent INTEGER REFERENCES jobs(id), rev INTEGER NOT NULL, prompt TEXT NOT NULL,
 state TEXT NOT NULL, digest TEXT, origin TEXT, verdict TEXT, spec TEXT REFERENCES specs(version),
 decision TEXT, reason TEXT DEFAULT '', decided INTEGER, repair TEXT,
 errors INTEGER DEFAULT 0, error TEXT DEFAULT '', due INTEGER DEFAULT 0,
 created INTEGER DEFAULT (unixepoch()), updated INTEGER DEFAULT (unixepoch()),
 UNIQUE(pid,kind,rev), CHECK((kind='neutral') = (parent IS NULL)),
 CHECK(state!='approved' OR decision='accept'));
CREATE INDEX IF NOT EXISTS by_state ON jobs(state,due,id);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY,v TEXT);
CREATE TABLE IF NOT EXISTS deferred(
 job INTEGER PRIMARY KEY REFERENCES jobs(id),
 action TEXT NOT NULL CHECK(action IN ('expressions','repair','redraw')), prompt TEXT);
CREATE TABLE IF NOT EXISTS panels(
 head INTEGER PRIMARY KEY REFERENCES jobs(id), cause TEXT NOT NULL, opened INTEGER DEFAULT (unixepoch()),
 action TEXT, chosen INTEGER REFERENCES jobs(id), direction TEXT, decided INTEGER, previous TEXT,
 lesson TEXT, analysis TEXT, failures INTEGER DEFAULT 0, due INTEGER DEFAULT 0, error TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS panel_picks(
 head INTEGER PRIMARY KEY REFERENCES panels(head) ON DELETE CASCADE,
 best INTEGER NOT NULL REFERENCES jobs(id), evidence TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS single_approval ON jobs(pid,kind) WHERE state='approved';
CREATE TABLE IF NOT EXISTS rechecks(
 id INTEGER PRIMARY KEY,job INTEGER REFERENCES jobs(id),source TEXT NOT NULL,
 previous TEXT NOT NULL,spec TEXT,repair TEXT,panel TEXT,started INTEGER DEFAULT (unixepoch()),
 completed INTEGER,result TEXT,new_spec TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS rechecking ON rechecks(job) WHERE completed IS NULL;
CREATE INDEX IF NOT EXISTS checked_job ON rechecks(job);
CREATE TABLE IF NOT EXISTS agent_fails(job INTEGER PRIMARY KEY REFERENCES jobs(id));
CREATE TRIGGER IF NOT EXISTS agent_vote AFTER UPDATE OF verdict ON jobs
WHEN json_extract(NEW.verdict,'$.verdict')='fail' AND NEW.decision IS NULL
BEGIN INSERT OR IGNORE INTO agent_fails VALUES(NEW.id); END;
CREATE TABLE IF NOT EXISTS events (
 id INTEGER PRIMARY KEY, job INTEGER REFERENCES jobs(id), state TEXT, at INTEGER DEFAULT (unixepoch()));
CREATE INDEX IF NOT EXISTS event_time ON events(at);
CREATE INDEX IF NOT EXISTS event_job ON events(job,id);
CREATE TRIGGER IF NOT EXISTS job_events AFTER UPDATE OF state ON jobs WHEN OLD.state!=NEW.state
BEGIN INSERT INTO events(job,state) VALUES(NEW.id,NEW.state); END;
CREATE TRIGGER IF NOT EXISTS new_job_events AFTER INSERT ON jobs
BEGIN INSERT INTO events(job,state) VALUES(NEW.id,NEW.state); END;
CREATE TRIGGER IF NOT EXISTS check_parent BEFORE INSERT ON jobs WHEN NEW.kind!='neutral'
BEGIN
 SELECT CASE WHEN NOT EXISTS(
 SELECT 1 FROM jobs WHERE id=NEW.parent AND pid=NEW.pid AND kind='neutral'
 AND state='approved' AND decision='accept' AND digest IS NOT NULL)
 THEN RAISE(ABORT,'Missing human anchor approval') END;
END;
"""

# During a rolling upgrade, an already-running critic may still append an action
# replacement to the original template. Expand it at insert time, before claim.
LEGACY = " Specific correction for this image only: REPLACE: "
SCHEMA += f"""
CREATE TRIGGER IF NOT EXISTS local_action_replacement AFTER INSERT ON jobs
WHEN NEW.kind!='neutral' AND NEW.rev>1 AND NEW.state IN ('held','queued')
 AND instr(NEW.prompt,'{LEGACY}')>instr(NEW.prompt,'Keep the precise')
 AND instr(NEW.prompt,'Keep the precise')>instr(NEW.prompt,'. ')
 AND instr(NEW.prompt,'. ')>0
BEGIN
 UPDATE jobs SET prompt=substr(NEW.prompt,1,instr(NEW.prompt,'. ')+1)
   || substr(NEW.prompt,instr(NEW.prompt,'{LEGACY}')+length('{LEGACY}'))
   || ' ' || substr(NEW.prompt,instr(NEW.prompt,'Keep the precise'),
                     instr(NEW.prompt,'{LEGACY}')-instr(NEW.prompt,'Keep the precise'))
 WHERE id=NEW.id;
END;
"""


def repair_prompt(kind, fix, thinking_action=False):
    base = EMOTIONS[kind]["prompt"]
    if kind=="thinking" and thinking_action:
        # Discard incompatible direct-gaze and no-hands instructions only for
        # the local repair. The artist chooses one signed-off pose in the fix.
        base = base.replace("direct gaze when the eyes are open, ", "")
        base = base.replace("The upper arms stay down at the sides and are cropped above the elbows, with hands out of view. Only edit facial expression and its small floating symbols. ", "")
        if not fix.startswith("REPLACE: "):
            fix = "REPLACE: " + fix
    head, sep, rest = base.partition(". ")
    if fix.startswith("REPLACE: ") and "Keep the precise" in base:
        rest = "Keep the precise" + base.split("Keep the precise", 1)[1]
        fix = fix.removeprefix("REPLACE: ")
    return head + sep + fix + " " + rest


class Store:
    def __init__(self, home=ROOT / ".local", qa=ROOT.parent / "portrait-sticker-qa", *, rules=rulebook.RULES):
        self.home, self.qa = home.resolve(), qa.resolve()
        self.rules = Path(rules).resolve() if rules is not None else None
        # Sandboxes may read the bundled rules but must never rewrite the main checkout.
        self.publish_rules = self.rules is not None and (
            self.home == (ROOT / ".local").resolve() or self.rules != rulebook.RULES.resolve())
        self.home.mkdir(exist_ok=True, parents=True)
        self.db = self.home / "desk.sqlite3"
        with self.connect(False) as c:
            c.executescript(SCHEMA + policy.SCHEMA + focus.SCHEMA)
        with self.connect() as c:
            policy.upgrade(c)
            # An old worker must archive the retired target before importing its replacement.
            if self.rules and not legacy_upset(c):
                rulebook.install(c, rulebook.read(self.rules))

    @contextmanager
    def connect(self, write=True):
        c = sqlite3.connect(self.db, timeout=15)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA foreign_keys=ON")
            if write:
                c.execute("BEGIN IMMEDIATE")
            yield c
            c.commit()
            if write and self.publish_rules and c.total_changes:
                rulebook.publish_if_dirty(c, self.rules)
        finally:
            c.close()

    def scan(self):
        with self.connect(False) as c:
            if self.paused(c) or self.anchors_frozen(c):
                return
        work = self.qa / ".work"
        if not (work / "selected").is_dir():
            raise FileNotFoundError(work / "selected")
        with self.connect(False) as c:
            people = {r["pid"]: r["appearance"] for r in c.execute("SELECT * FROM people")}
        new, ready = [], []
        for f in sorted((work / "selected").glob("p*.json")):
            pid = f.stem
            if not re.fullmatch("p[0-9]{4,6}", pid) or people.get(pid):
                continue
            m = read(f)
            digest = m["sha256"]
            if m["id"] != pid or not re.fullmatch("[a-f0-9]{64}", digest):
                raise ValueError("Bad metadata for " + pid)
            n = int(pid[1:]) - 1
            new.append((pid, digest, (n % 100) * 10000 + n // 100))
            path = self.qa / "appearances" / (digest + ".json")
            if path.exists() and self.source(pid).is_file():
                a = read(path)
                if a["source_sha256"] == digest and a["description"].strip():
                    ready.append((pid, digest, pack(a), TEMPLATE.format(person=a["description"],
                                                                       possessive=a["possessive"])))
        with self.connect() as c:
            if self.paused(c) or self.anchors_frozen(c):
                return
            c.executemany("INSERT OR IGNORE INTO people(pid,digest,ordinal) VALUES(?,?,?)", new)
            for pid, digest, a, prompt in ready:
                changed = c.execute("UPDATE people SET appearance=? WHERE pid=? AND digest=? AND appearance IS NULL",
                                    (a, pid, digest)).rowcount
                if changed:
                    c.execute("INSERT INTO jobs(pid,kind,rev,prompt,state) VALUES(?,'neutral',1,?,'queued')",
                              (pid, prompt))

    def source(self, pid):
        return self.qa / ".work/inputs" / (pid + ".png")

    def photo(self, pid):
        return self.home / "photos" / (pid + ".png")

    def folder(self, r):
        kind = "upset-irritated" if r["kind"]=="upset" else r["kind"]
        return self.home / "attempts" / r["pid"] / kind / str(r["rev"])

    def image(self, r):
        return self.folder(r) / (r["kind"] + ".png")

    def get(self, jid):
        with self.connect(False) as c:
            r = c.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
            if not r:
                raise Conflict("找不到该版本")
            return dict(r)

    def parent(self, r):
        if r["kind"] == "neutral":
            return None
        a = self.get(r["parent"])
        if (a["pid"] != r["pid"] or a["kind"] != "neutral" or a["state"] != "approved"
                or a["decision"] != "accept" or sha(self.image(a)) != a["digest"]):
            raise Conflict("锚点未放行或文件已变化")
        return self.image(a)

    def recover(self):
        with self.connect() as c:
            if focus.mode(c):
                focus.recover(c)
                return
            if migrate_upset(c, EMOTIONS["upset"]["prompt"]) and self.rules:
                rulebook.install(c, rulebook.read(self.rules))
            refine_upset(c, EMOTIONS["upset"]["prompt"])
            c.execute("UPDATE jobs SET state='queued' WHERE state='rendering'")
            c.execute("UPDATE jobs SET state='review' WHERE state='reviewing'")
            c.execute("""INSERT OR IGNORE INTO agent_fails
                      SELECT id FROM jobs WHERE json_extract(verdict,'$.verdict')='fail'
                      AND NOT EXISTS(SELECT 1 FROM json_each(verdict,'$.issues') WHERE value='human')""")
            policy.bootstrap(c)
            expressions.install(c)
            self.refresh_unsigned(c)
            # Migrate only unsigned selections. Archive the panel and its original
            # assessment before sending the existing pixels back to the critic.
            for row in list(c.execute("""SELECT p.*,j.pid,j.kind,j.verdict FROM panels p
                    JOIN jobs j ON j.id=p.head WHERE p.action IS NULL AND j.state='panel'""")):
                if self.eligible(c,row):
                    c.execute("UPDATE panels SET cause='fails' WHERE head=?", (row["head"],))
                    continue
                panel = dict(c.execute("SELECT * FROM panels WHERE head=?", (row["head"],)).fetchone())
                self.recheck(c,row["head"],"migration",pack(panel))
                c.execute("DELETE FROM panels WHERE head=? AND action IS NULL", (row["head"],))
            if self.anchors_frozen(c):
                self.hold_anchors(c)

    @staticmethod
    def failures(c, r):
        if focus.mode(c) and c.execute("SELECT 1 FROM focus_items WHERE pid=? AND kind=?",
                                      (r["pid"],r["kind"])).fetchone():
            return c.execute("""SELECT count(*) FROM focus_jobs j JOIN agent_fails f ON j.id=f.job
                              LEFT JOIN followup_items x ON x.pid=j.pid AND x.kind=j.kind
                              WHERE j.pid=? AND j.kind=? AND (x.first_job IS NULL OR j.id>=x.first_job)""",
                             (r["pid"],r["kind"])).fetchone()[0]
        return c.execute("""SELECT count(*) FROM jobs j JOIN agent_fails f ON j.id=f.job
                         WHERE j.pid=? AND j.kind=?""",(r["pid"],r["kind"])).fetchone()[0]

    @classmethod
    def eligible(cls,c,r):
        return json.loads(r["verdict"])["verdict"]=="fail" and cls.failures(c,r)>=LIMIT

    @staticmethod
    def recheck(c,jid,source,panel=None):
        c.execute("""INSERT INTO rechecks(job,source,previous,spec,repair,panel)
                  SELECT id,?,verdict,spec,repair,? FROM jobs WHERE id=?""",(source,panel,jid))
        c.execute("""UPDATE jobs SET state='review',due=0,errors=0,error='',updated=unixepoch()
                  WHERE id=?""",(jid,))

    def refresh_unsigned(self,c,kind=None):
        stamps={}
        scope=focus.mode(c)
        if scope and scope!="running":
            return
        for j in list(c.execute("""SELECT id,kind,verdict FROM jobs WHERE state='pending'
                AND decision IS NULL AND kind!='neutral' AND (? IS NULL OR kind=?)
                AND (? IS NULL OR id IN (SELECT id FROM auto_jobs))""",(kind,kind,scope))):
            if j["kind"] not in stamps:
                stamps[j["kind"]]=expressions.profile(c,j["kind"])["stamp"]
            if json.loads(j["verdict"]).get("criteria")!=stamps[j["kind"]]:
                self.recheck(c,j["id"],"criteria")

    def on_return(self,c,r):
        if r["kind"]=="neutral":
            if self.anchors_frozen(c):
                self.hold_anchors(c)
            return
        policy.rules_changed(c)
        row=c.execute("SELECT reason FROM jobs WHERE id=?",(r["id"],)).fetchone()
        for key in expressions.concerns(r["kind"],row["reason"]):
            if key in expressions.SIGNED:
                c.execute("""INSERT OR IGNORE INTO examples(job,policy) SELECT ?,key FROM policies
                          WHERE key=? OR (?='crying-streams' AND key='tear-base')""",
                          (r["id"],key,key))
        self.refresh_unsigned(c,r["kind"])

    @staticmethod
    def panel(c, jid, cause):
        c.execute("INSERT INTO panels(head,cause) VALUES(?,?)", (jid,cause))
        c.execute("""UPDATE jobs SET state='panel',errors=0,error='',due=0,updated=unixepoch()
                     WHERE id=?""", (jid,))

    def release(self, c, r):
        if r["kind"] == "neutral":
            if self.paused(c):
                c.execute("INSERT INTO deferred(job,action) VALUES(?,'expressions')", (r["id"],))
                return
            c.executemany("""INSERT INTO jobs(pid,kind,parent,rev,prompt,state)
                             VALUES(?,?,?,1,?,'queued')""",
                          [(r["pid"], k, r["id"], v["prompt"]) for k, v in EMOTIONS.items()])

    def resolve(self, head, jid, digest, action, direction=""):
        """Sign exactly one reviewed version or request a new, directed round."""
        if action not in ("accept","redirect") or not isinstance(direction,str):
            raise ValueError("复核判定无效")
        direction = direction.strip()
        if action=="redirect" and not 1 <= len(direction) <= 500:
            raise ValueError("请填写 1–500 字的修改方向")
        with self.connect() as c:
            h = c.execute("""SELECT j.* FROM panels p JOIN jobs j ON j.id=p.head
                          WHERE p.head=? AND p.action IS NULL AND j.state='panel'""",(head,)).fetchone()
            if not h or not self.eligible(c,h) or (action=="redirect" and head!=jid):
                raise Conflict("本组已处理或版本已更新，请刷新")
            if focus.mode(c) and not c.execute("SELECT 1 FROM focus_jobs WHERE id=?",(head,)).fetchone():
                raise Conflict("不在本轮范围")
            r = c.execute("""SELECT j.*,p.photo_digest FROM jobs j JOIN people p USING(pid)
                          WHERE j.id=? AND j.pid=? AND j.kind=? AND j.parent IS ? AND j.rev<=?
                          AND j.state IN ('panel','rejected','archived','approved') AND j.verdict IS NOT NULL""",
                          (jid,h["pid"],h["kind"],h["parent"],h["rev"])).fetchone()
            if (not r or not digest or r["digest"]!=digest or sha(self.image(r))!=digest
                    or sha(self.photo(r["pid"]))!=r["photo_digest"]):
                raise Conflict("请选择本组已评审、内容未变化的图片")
            self.parent(r)
            previous = {key:r[key] for key in ("decision","decided","reason","state","repair")}
            c.execute("""UPDATE panels SET action=?,chosen=?,direction=?,decided=unixepoch(),previous=?
                      WHERE head=?""", (action,jid,direction if action=="redirect" else "",pack(previous),head))
            if action=="accept":
                focus.before_accept(c,r)
                if r["decision"]=="reject" and r["kind"]!="neutral":
                    policy.rules_changed(c)
                if head!=jid:
                    c.execute("""UPDATE jobs SET state=CASE WHEN json_extract(verdict,'$.verdict')='fail'
                               OR decision='reject' THEN 'rejected' ELSE 'archived' END WHERE id=?""",(head,))
                c.execute("""UPDATE jobs SET state='approved',decision='accept',decided=unixepoch(),
                           reason='',updated=unixepoch() WHERE id=?""",(jid,))
                self.release(c,r)
            else:
                c.execute("""UPDATE jobs SET state='review',decision='reject',reason=?,decided=unixepoch(),
                           repair=NULL,updated=unixepoch() WHERE id=?""",(direction,head))
                self.on_return(c,h)
            return self.paused(c)

    def paused(self, c):
        status=focus.mode(c)
        if status:
            return status!="running"
        return bool(c.execute("SELECT 1 FROM settings WHERE k='paused' AND v='1'").fetchone())

    @staticmethod
    def anchors_frozen(c):
        return bool(focus.mode(c) or c.execute("SELECT 1 FROM settings WHERE k='anchors_frozen' AND v='1'").fetchone())

    @staticmethod
    def hold_anchors(c):
        c.execute("""UPDATE jobs SET state=CASE state WHEN 'queued' THEN 'anchor_hold'
                     ELSE 'anchor_review_hold' END WHERE kind='neutral' AND state IN ('queued','review')""")

    def prepare_render(self,c,r):
        if r["kind"]=="neutral":
            if self.anchors_frozen(c):
                raise Conflict("锚点生成已停止")
            return
        # A submitted graph, even one interrupted by a restart, has immutable inputs.
        if r["errors"] or (self.folder(r)/"attempt.json").exists():
            return
        prompt=expressions.prepare(c,r,EMOTIONS[r["kind"]]["prompt"])
        if prompt!=r["prompt"]:
            c.execute("UPDATE jobs SET prompt=? WHERE id=? AND state='queued'",(prompt,r["id"]))
            r["prompt"]=prompt

    def claim(self, render, size=4, preview=False, expressions_only=False, rechecks_only=False):
        with self.connect(not preview) as c:
            if focus.mode(c):
                return focus.claim(self,c,render,size,preview)
            rules_only = self.paused(c)
            if (rules_only and render) or (rechecks_only and (render or rules_only)):
                return []
            state, active = ("queued", "rendering") if render else ("review", "reviewing")
            if render and not preview:
                c.execute("UPDATE jobs SET state='queued' WHERE state='held' AND due<=unixepoch()")
            lane = "render_turn" if render else "review_turn"
            tick = c.execute("SELECT v FROM settings WHERE k=?", (lane,)).fetchone()
            turn = int(tick[0]) if tick else 0
            # Limit unreviewed work when a downstream service falls behind.
            waiting = dict(c.execute("SELECT kind='neutral',count(*) FROM jobs WHERE state='review' AND verdict IS NULL GROUP BY kind='neutral'"))
            sql = """SELECT j.*, p.digest AS source_hash, p.appearance, p.photo_digest,
                     (SELECT source FROM rechecks a WHERE a.job=j.id AND completed IS NULL) recheck
                     FROM jobs j JOIN people p USING(pid)
                     WHERE j.state=? AND j.due<=unixepoch()"""
            if rechecks_only:
                sql += " AND recheck IS NOT NULL"
            if rules_only:
                # No automatic judging or prompt writing. Only learn from human decisions.
                sql += """ AND j.decision='reject' AND j.reason!=''
                           AND json_extract(j.repair,'$.rules_only') IS NOT 1"""
            if self.anchors_frozen(c) or expressions_only or (render and waiting.get(1,0)>=20):
                sql += " AND j.kind!='neutral'"
            if render and waiting.get(0,0)>=24:
                sql += " AND j.kind='neutral'"
            # Six fresh expressions, two early corrections, one anchor and one
            # difficult case in ten slots. Vacant slots go to the next ready job.
            classes = ('new','new','fix','new','anchor','new','fix','new','hard','new')
            priority = classes[turn % len(classes)] if render else ('anchor' if turn%4==3 else 'expression')
            category = """CASE WHEN j.kind='neutral' THEN 'anchor'
                        WHEN j.rev=1 THEN 'new' WHEN j.rev<=4 THEN 'fix' ELSE 'hard' END"""
            weight = category if render else "CASE WHEN j.kind='neutral' THEN 'anchor' ELSE 'expression' END"
            # Keep newly rendered images moving even with hundreds of old panels
            # or a backlog of signed corrections. One worker still prioritizes feedback.
            fresh_first = not (rules_only or render or expressions_only or rechecks_only) and turn%4!=3
            sql += " ORDER BY " + ("(j.verdict IS NULL) DESC," if fresh_first else "")
            sql += """ (j.reason!='') DESC, (recheck IS NULL) DESC, EXISTS(
                       SELECT 1 FROM jobs prev WHERE prev.pid=j.pid AND prev.kind=j.kind
                       AND prev.decision='reject' AND prev.rev=j.rev-1) DESC,
                       (""" + weight + """=?) DESC, (j.kind!='neutral') DESC,"""
            if render:
                sql += """ (j.rev=1 AND j.kind!='neutral') DESC,
                    (j.rev<=4) DESC, (j.kind='neutral' AND j.rev>1) DESC,"""
            sql += " j.updated, j.id LIMIT 50"
            pool = [dict(r) for r in c.execute(sql, (state, priority))]
            if preview:
                return pool[:size]
            if not pool:
                return []
            neutral = pool[0]["kind"] == "neutral"
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (lane, turn+1))
            # Isolate a malformed batch on retry and keep a human correction prompt single-subject.
            alone = render or pool[0]["errors"] or pool[0]["reason"]
            batch = [pool[0]] if alone else [r for r in pool if (r["kind"] == "neutral") == neutral
                                               and not r["errors"] and not r["reason"]][:size]
            for r in batch:
                r["rules_only"] = rules_only
                if render:
                    self.prepare_render(c,r)
                c.execute("UPDATE jobs SET state=?, updated=unixepoch() WHERE id=?", (active, r["id"]))
            return batch

    def rendered(self, r, digest, origin, photo_digest):
        with self.connect() as c:
            c.execute("UPDATE people SET photo_digest=? WHERE pid=?", (photo_digest, r["pid"]))
            c.execute("""UPDATE jobs SET state='review',digest=?,origin=?,errors=0,error='',due=0,updated=unixepoch()
                         WHERE id=? AND state='rendering'""", (digest, origin, r["id"]))

    def feedback(self, neutral, kinds=()):
        with self.connect(False) as c:
            return policy.effective(c,neutral,kinds)

    def calibrated(self, r, result):
        """Record the human rule now. A separate prompt repair can run after resume."""
        if not r.get("rules_only") or not r["reason"] or not result["lesson"].strip():
            raise Conflict("缺少人工反馈或校准规则")
        if sha(self.image(r)) != r["digest"] or sha(self.photo(r["pid"])) != r["photo_digest"]:
            raise Conflict("复盘图片已变更")
        self.parent(r)
        review = dict(evidence=result["analysis"], lesson=result["lesson"], fix="")
        with self.connect() as c:
            paused = self.paused(c)
            changed = c.execute("""UPDATE jobs SET state=?,repair=?,errors=0,error='',due=0,updated=unixepoch()
                       WHERE id=? AND state='reviewing' AND decision='reject' AND digest=? AND reason=?""",
                       ("rejected" if paused else "review",pack(dict(rules_only=True,review=review)),
                        r["id"],r["digest"],r["reason"])).rowcount
            if not changed:
                raise Conflict("校准记录已变更")
            c.execute("""UPDATE panels SET analysis=?,lesson=? WHERE head=? AND action='redirect'""",
                      (result["analysis"],result["lesson"],r["id"]))
            policy.learn(c,r,result,"reason")
            self.refresh_unsigned(c,r["kind"])
            if paused:
                c.execute("INSERT INTO deferred(job,action) VALUES(?,'repair')", (r["id"],))

    def reviewed(self, r, verdict, version, spec):
        if r.get("rules_only"):
            raise Conflict("仅校准时不能改写生成提示词")
        if sha(self.image(r)) != r["digest"] or sha(self.photo(r["pid"])) != r["photo_digest"]:
            raise Conflict("评审图片已变更")
        self.parent(r)
        with self.connect() as c:
            c.execute("INSERT OR IGNORE INTO specs VALUES(?,?)", (version, spec))
            job = c.execute("SELECT * FROM jobs WHERE id=? AND state='reviewing'", (r["id"],)).fetchone()
            if not job or job["digest"] != r["digest"]:
                raise Conflict("过期评审")
            if r.get("criteria") and not job["reason"]:
                if expressions.profile(c,r["kind"])["stamp"]!=r["criteria"]:
                    c.execute("UPDATE jobs SET state='review',updated=unixepoch() WHERE id=?",(r["id"],))
                    return False
                verdict=dict(verdict,criteria=r["criteria"])
            if verdict["verdict"]=="unsure" and c.execute(
                    "SELECT 1 FROM rechecks WHERE job=? AND source='unsure' AND completed IS NULL",
                    (r["id"],)).fetchone():
                raise Conflict("复评证据仍不足，将单独重试，不计入驳回次数")
            c.execute("""UPDATE rechecks SET completed=unixepoch(),result=?,new_spec=?
                       WHERE job=? AND completed IS NULL""",(pack(verdict),version,r["id"]))
            if verdict["verdict"]=="unsure":
                if job["reason"] or not verdict["evidence"].strip():
                    raise Conflict("无法确认的版本缺少疑点或人工指令")
                c.execute("UPDATE jobs SET verdict=?,spec=?,repair=NULL WHERE id=?",(pack(verdict),version,r["id"]))
                self.recheck(c,r["id"],"unsure")
                return
            if verdict["verdict"] == "pass":
                if job["decision"] or job["reason"] or verdict["issues"] or not verdict["evidence"].strip():
                    raise Conflict("不符合放行条件")
                c.execute("""UPDATE jobs SET verdict=?,spec=?,repair=NULL,state='pending',error='',errors=0,updated=unixepoch()
                             WHERE id=?""", (pack(verdict), version, r["id"]))
                return
            if verdict["verdict"] != "fail" or not verdict["fix"].strip():
                raise Conflict("缺少修正指令")
            fix = verdict["fix"].strip()
            if r["kind"] == "neutral":
                prompt = TEMPLATE.format(person=fix, possessive=json.loads(r["appearance"])["possessive"])
            else:
                pose = r["kind"]=="thinking" and c.execute(
                    "SELECT 1 FROM policies WHERE key='gaze' AND choice IN ('new','custom')").fetchone()
                prompt = repair_prompt(r["kind"], fix, bool(pose))
            repeat=c.execute("SELECT 1 FROM jobs WHERE pid=? AND kind=? AND prompt=? AND state!='parked'",
                             (r["pid"], r["kind"], prompt)).fetchone()
            if repeat and job["reason"]:
                raise Conflict("修改后的提示词与此前相同，重新评审")
            prior = json.loads(job["repair"] or "{}")
            calibration = prior.get("review") if prior.get("rules_only") else None
            if calibration:
                verdict = dict(verdict, lesson=calibration["lesson"])
            repair = pack(dict(review=verdict, version=version, calibration=calibration))
            c.execute("""UPDATE jobs SET state='rejected',verdict=CASE WHEN reason='' THEN ? ELSE verdict END,
                        spec=CASE WHEN reason='' THEN ? ELSE spec END,
                        repair=?,error='',updated=unixepoch() WHERE id=?""",
                      (pack(verdict), version, repair, r["id"]))
            if job["reason"] and not calibration:
                c.execute("""UPDATE panels SET lesson=?,analysis=? WHERE head=? AND action='redirect'""",
                          (verdict.get("lesson"),verdict["evidence"],r["id"]))
                policy.learn(c,r,verdict,"reason")
                self.refresh_unsigned(c,r["kind"])
            if not job["reason"] and self.failures(c,r)>=LIMIT:
                self.panel(c,r["id"],"fails")
                return
            if self.paused(c) and not focus.mode(c):
                # A regular review already running when pause was clicked may finish.
                c.execute("INSERT INTO deferred(job,action,prompt) VALUES(?,'redraw',?)", (r["id"],prompt))
            else:
                self.enqueue_revision(c,r,prompt)

    @staticmethod
    def enqueue_revision(c, r, prompt):
        c.execute("""INSERT INTO jobs(pid,kind,parent,rev,prompt,state)
                     VALUES(?,?,?,?,?,'queued') ON CONFLICT(pid,kind,rev) DO UPDATE SET prompt=excluded.prompt,
                     state='queued',due=0,error='',errors=0,updated=unixepoch() WHERE jobs.state='parked'""",
                  (r["pid"], r["kind"], r["parent"], r["rev"] + 1, prompt))

    def resume_deferred(self, c):
        # Same transaction as the mode switch. Retries, concurrent clicks and
        # restarts cannot dispatch a partial set of children or duplicate work.
        rows = list(c.execute("""SELECT j.*,d.action,d.prompt AS next_prompt FROM deferred d
                               JOIN jobs j ON d.job=j.id ORDER BY j.updated,j.id"""))
        for r in rows:
            if r["action"]=="expressions":
                self.release(c,r)
            elif r["action"]=="repair":
                c.execute("UPDATE jobs SET state='review',updated=unixepoch() WHERE id=?", (r["id"],))
            else:
                self.enqueue_revision(c,r,r["next_prompt"])
            c.execute("DELETE FROM deferred WHERE job=?", (r["id"],))

    def error(self, r, render, exc):
        with self.connect() as c:
            count = r["errors"] + 1
            if isinstance(exc, subprocess.TimeoutExpired):
                exc = "视觉评审超时，将拆分为单图重试"
            state = "queued" if render else "review"
            c.execute("""UPDATE jobs SET errors=?, error=?, state=?, due=?, updated=unixepoch()
                WHERE id=? AND state IN ('rendering','reviewing')""",
                      (count, str(exc)[:400], state if count < 4 else "blocked",
                       int(time.time()) + min(600, 20 * 2**min(count, 4)), r["id"]))

    def decide(self, jid, digest, action, reason=""):
        if action not in ("accept", "reject") or not isinstance(reason, str):
            raise ValueError("判定无效")
        reason = reason.strip() if action == "reject" else ""
        if action == "reject" and not 1 <= len(reason) <= 500:
            raise ValueError("请填写 1–500 字的退回原因")
        r = self.get(jid)
        if r["state"] != "pending" or r["digest"] != digest or sha(self.image(r)) != digest:
            raise Conflict("该版本已处理或文件已变化，请刷新")
        self.parent(r)
        with self.connect() as c:
            if focus.mode(c):
                if not c.execute("SELECT 1 FROM focus_jobs WHERE id=?",(jid,)).fetchone():
                    raise Conflict("不在本轮范围")
                if action=="accept":
                    focus.before_accept(c,r)
            if sha(self.photo(r["pid"])) != c.execute("SELECT photo_digest FROM people WHERE pid=?",
                                                       (r["pid"],)).fetchone()[0]:
                raise Conflict("输入图已变化")
            changed = c.execute("""UPDATE jobs SET state=?,decision=?,reason=?,decided=unixepoch(),
                errors=0, due=0, updated=unixepoch() WHERE id=? AND digest=? AND state='pending'
                AND json_extract(verdict,'$.verdict')='pass'""",
                ("approved" if action == "accept" else "review", action, reason, jid, digest)).rowcount
            if not changed:
                raise Conflict("这张图已经处理")
            if action == "accept":
                self.release(c,r)
            else:
                self.on_return(c,r)
            return self.paused(c)

    def control(self, action, jid=None):
        with self.connect() as c:
            status=focus.mode(c)
            if status:
                if action in ("pause","resume"):
                    if status=="done":
                        raise Conflict("本轮已截止，其余队列仍暂停")
                    c.execute("UPDATE settings SET v=? WHERE k='focus'",("paused" if action=="pause" else "running",))
                    return self.paused(c)
                if action!="retry" or not c.execute("SELECT 1 FROM auto_jobs WHERE id=? AND state='blocked' AND id IN (SELECT id FROM focus_latest)",(jid,)).fetchone():
                    raise Conflict("不在本轮可重试范围")
                if status=="done":
                    c.execute("UPDATE settings SET v='running' WHERE k='focus'")
            if action in ("freeze_anchors","resume_anchors"):
                c.execute("INSERT OR REPLACE INTO settings VALUES('anchors_frozen',?)",
                          ("1" if action=="freeze_anchors" else "0",))
                if action=="freeze_anchors":
                    self.hold_anchors(c)
                else:
                    c.execute("""UPDATE jobs SET state=CASE state WHEN 'anchor_hold' THEN 'queued' ELSE 'review' END
                                 WHERE kind='neutral' AND state IN ('anchor_hold','anchor_review_hold')""")
            elif action in ("pause", "resume"):
                c.execute("INSERT OR REPLACE INTO settings VALUES('paused',?)", ("1" if action == "pause" else "0",))
                if action=="resume":
                    self.resume_deferred(c)
            elif action == "retry":
                if not c.execute("""UPDATE jobs SET state=CASE WHEN digest IS NULL THEN 'queued' ELSE 'review' END,
                        errors=0,error='',due=0,updated=unixepoch() WHERE id=? AND state IN ('held','blocked')""",
                                 (jid,)).rowcount:
                    raise Conflict("该任务已恢复")
            else:
                raise ValueError("未知操作")
            if not status and self.anchors_frozen(c):
                self.hold_anchors(c)
            return self.paused(c)
