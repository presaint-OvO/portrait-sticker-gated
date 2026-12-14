"""Durable, per-attempt state. Only decide() can grant the human gate."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time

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


def repair_prompt(kind, fix):
    base = EMOTIONS[kind]["prompt"]
    head, sep, rest = base.partition(". ")
    if fix.startswith("REPLACE: ") and "Keep the precise" in base:
        rest = "Keep the precise" + base.split("Keep the precise", 1)[1]
        fix = fix.removeprefix("REPLACE: ")
    return head + sep + fix + " " + rest


class Store:
    def __init__(self, home=ROOT / ".local", qa=ROOT.parent / "portrait-sticker-qa"):
        self.home, self.qa = home.resolve(), qa.resolve()
        self.home.mkdir(exist_ok=True, parents=True)
        self.db = self.home / "desk.sqlite3"
        with self.connect(False) as c:
            c.executescript(SCHEMA)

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
        finally:
            c.close()

    def scan(self):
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
        return self.home / "attempts" / r["pid"] / r["kind"] / str(r["rev"])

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
            c.execute("UPDATE jobs SET state='queued' WHERE state='rendering'")
            c.execute("UPDATE jobs SET state='review' WHERE state='reviewing'")

    def paused(self, c):
        return bool(c.execute("SELECT 1 FROM settings WHERE k='paused' AND v='1'").fetchone())

    def claim(self, render, size=4):
        with self.connect() as c:
            if self.paused(c):
                return []
            state, active = ("queued", "rendering") if render else ("review", "reviewing")
            if render:
                c.execute("UPDATE jobs SET state='queued' WHERE state='held' AND due<=unixepoch()")
            lane = "render_turn" if render else "review_turn"
            tick = c.execute("SELECT v FROM settings WHERE k=?", (lane,)).fetchone()
            turn = int(tick[0]) if tick else 0
            # Limit speculative GPU work if vision is temporarily offline.
            limit = render and c.execute("SELECT count(*) FROM jobs WHERE state='review'").fetchone()[0] >= 12
            sql = """SELECT j.*, p.digest AS source_hash, p.appearance, p.photo_digest
                     FROM jobs j JOIN people p USING(pid)
                     WHERE j.state=? AND j.due<=unixepoch()"""
            if limit:
                sql += " AND (j.rev>1 OR j.kind!='neutral')"
            # Ensure that a long expression run cannot starve all other portraits.
            sql += """ ORDER BY (j.reason!='') DESC, EXISTS(
                       SELECT 1 FROM jobs prev WHERE prev.pid=j.pid AND prev.kind=j.kind
                       AND prev.decision='reject' AND prev.rev=j.rev-1) DESC,
                       ((j.kind='neutral')=?) DESC,
                       (j.rev>1) DESC, j.updated, p.ordinal, j.id LIMIT 50"""
            pool = [dict(r) for r in c.execute(sql, (state, turn % 4 == 3))]
            if not pool:
                return []
            neutral = pool[0]["kind"] == "neutral"
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (lane, turn+1))
            # Isolate a malformed batch on retry and keep a human correction prompt single-subject.
            alone = render or pool[0]["errors"] or pool[0]["reason"]
            batch = [r for r in pool if (r["kind"] == "neutral") == neutral][:1 if alone else size]
            for r in batch:
                c.execute("UPDATE jobs SET state=?, updated=unixepoch() WHERE id=?", (active, r["id"]))
            return batch

    def rendered(self, r, digest, origin, photo_digest):
        with self.connect() as c:
            c.execute("UPDATE people SET photo_digest=? WHERE pid=?", (photo_digest, r["pid"]))
            c.execute("""UPDATE jobs SET state='review',digest=?,origin=?,errors=0,error='',due=0,updated=unixepoch()
                         WHERE id=? AND state='rendering'""", (digest, origin, r["id"]))

    def feedback(self, neutral):
        with self.connect(False) as c:
            return [dict(r) for r in c.execute("""SELECT kind,
                coalesce(nullif(json_extract(repair,'$.review.lesson'),''),reason) AS reason FROM jobs
                WHERE (kind='neutral')=? AND decision='reject' ORDER BY decided DESC,id DESC LIMIT 20""", (neutral,))]

    def reviewed(self, r, verdict, version, spec):
        if sha(self.image(r)) != r["digest"] or sha(self.photo(r["pid"])) != r["photo_digest"]:
            raise Conflict("评审图片已变更")
        self.parent(r)
        with self.connect() as c:
            c.execute("INSERT OR IGNORE INTO specs VALUES(?,?)", (version, spec))
            job = c.execute("SELECT * FROM jobs WHERE id=? AND state='reviewing'", (r["id"],)).fetchone()
            if not job or job["digest"] != r["digest"]:
                raise Conflict("过期评审")
            if verdict["verdict"] == "pass":
                if job["decision"] or job["reason"] or verdict["issues"] or not verdict["evidence"].strip():
                    raise Conflict("不符合放行条件")
                c.execute("""UPDATE jobs SET verdict=?,spec=?,state='pending',error='',errors=0,updated=unixepoch()
                             WHERE id=?""", (pack(verdict), version, r["id"]))
                return
            if verdict["verdict"] != "fail" or not verdict["fix"].strip():
                raise Conflict("缺少修正指令")
            fix = verdict["fix"].strip()
            if r["kind"] == "neutral":
                prompt = TEMPLATE.format(person=fix, possessive=json.loads(r["appearance"])["possessive"])
            else:
                prompt = repair_prompt(r["kind"], fix)
            if c.execute("SELECT 1 FROM jobs WHERE pid=? AND kind=? AND prompt=?",
                         (r["pid"], r["kind"], prompt)).fetchone():
                raise Conflict("修改后的提示词与此前相同，重新评审")
            repair = pack(dict(review=verdict, version=version))
            c.execute("""UPDATE jobs SET state='rejected',verdict=coalesce(verdict,?),spec=coalesce(spec,?),
                        repair=?,error='',updated=unixepoch() WHERE id=?""",
                      (pack(verdict), version, repair, r["id"]))
            # Repeated visual failures cool down, then resume automatically, without bypassing either gate.
            next_state = "held" if r["rev"] % 4 == 0 and not job["reason"] else "queued"
            delay = min(21600, 900 * 2 ** min(5, r["rev"] // 4 - 1)) if next_state == "held" else 0
            c.execute("""INSERT INTO jobs(pid,kind,parent,rev,prompt,state,due)
                         VALUES(?,?,?,?,?,?,unixepoch()+?)""",
                      (r["pid"], r["kind"], r["parent"], r["rev"] + 1, prompt, next_state, delay))

    def error(self, r, render, exc):
        with self.connect() as c:
            count = r["errors"] + 1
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
            if sha(self.photo(r["pid"])) != c.execute("SELECT photo_digest FROM people WHERE pid=?",
                                                       (r["pid"],)).fetchone()[0]:
                raise Conflict("输入图已变化")
            changed = c.execute("""UPDATE jobs SET state=?,decision=?,reason=?,decided=unixepoch(),
                errors=0, due=0, updated=unixepoch() WHERE id=? AND digest=? AND state='pending'
                AND json_extract(verdict,'$.verdict')='pass'""",
                ("approved" if action == "accept" else "review", action, reason, jid, digest)).rowcount
            if not changed:
                raise Conflict("这张图已经处理")
            if action == "accept" and r["kind"] == "neutral":
                c.executemany("""INSERT INTO jobs(pid,kind,parent,rev,prompt,state)
                                 VALUES(?,?,?,1,?,'queued')""",
                              [(r["pid"], k, jid, v["prompt"]) for k, v in EMOTIONS.items()])

    def control(self, action, jid=None):
        with self.connect() as c:
            if action in ("pause", "resume"):
                c.execute("INSERT OR REPLACE INTO settings VALUES('paused',?)", ("1" if action == "pause" else "0",))
            elif action == "retry":
                if not c.execute("""UPDATE jobs SET state=CASE WHEN digest IS NULL THEN 'queued' ELSE 'review' END,
                        errors=0,error='',due=0,updated=unixepoch() WHERE id=? AND state IN ('held','blocked')""",
                                 (jid,)).rowcount:
                    raise Conflict("该任务已恢复")
            else:
                raise ValueError("未知操作")
