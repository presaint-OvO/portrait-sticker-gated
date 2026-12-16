"""One finite pass over an explicit list of approved anchor families."""
import re
import shutil
from collections import Counter

SCHEMA="""
CREATE TABLE IF NOT EXISTS focus_items(
    pid TEXT, kind TEXT CHECK(kind!='neutral'), parent INTEGER NOT NULL REFERENCES jobs(id),
    original INTEGER REFERENCES jobs(id), first_job INTEGER UNIQUE NOT NULL REFERENCES jobs(id),
    PRIMARY KEY(pid,kind));
CREATE VIEW IF NOT EXISTS focus_jobs AS
  SELECT j.*, f.first_job, f.original FROM jobs j INNER JOIN focus_items f
  ON f.pid=j.pid AND f.kind=j.kind AND f.parent=j.parent AND j.id>=f.first_job;
CREATE VIEW IF NOT EXISTS focus_latest AS
  SELECT j.* FROM focus_jobs j WHERE NOT EXISTS (
      SELECT 1 FROM jobs later WHERE later.pid=j.pid AND later.kind=j.kind AND later.rev>j.rev);
CREATE TRIGGER IF NOT EXISTS scope_fence BEFORE UPDATE OF state ON jobs
WHEN NEW.state IN ('rendering','reviewing') AND EXISTS(SELECT 1 FROM settings WHERE k='focus')
 AND (NOT EXISTS(SELECT 1 FROM settings WHERE k='focus' AND v='running')
   OR NOT EXISTS(SELECT 1 FROM focus_jobs WHERE id=NEW.id AND decision IS NULL))
BEGIN SELECT RAISE(ABORT,'Outside active review batch'); END;
CREATE TABLE IF NOT EXISTS followup_items(
    pid TEXT,kind TEXT,base INTEGER NOT NULL REFERENCES jobs(id),
    first_job INTEGER UNIQUE REFERENCES jobs(id),PRIMARY KEY(pid,kind),
    FOREIGN KEY(pid,kind) REFERENCES focus_items(pid,kind));
CREATE VIEW IF NOT EXISTS auto_jobs AS
  SELECT j.* FROM focus_jobs j WHERE NOT EXISTS(SELECT 1 FROM followup_items)
    OR EXISTS(SELECT 1 FROM followup_items x WHERE x.pid=j.pid AND x.kind=j.kind AND j.id>=x.first_job);
CREATE TRIGGER IF NOT EXISTS followup_fence BEFORE UPDATE OF state ON jobs
WHEN NEW.state IN ('rendering','reviewing') AND EXISTS(SELECT 1 FROM followup_items)
 AND NOT EXISTS(SELECT 1 FROM auto_jobs WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT,'Outside selected retry list'); END;
CREATE VIEW IF NOT EXISTS signed_latest AS
  SELECT j.*, CASE WHEN p.action='accept' THEN p.chosen
                WHEN j.state='approved' AND j.decision='accept' THEN j.id END AS signed_id
  FROM focus_latest j LEFT JOIN panels p ON p.head=j.id;
CREATE VIEW IF NOT EXISTS batch_latest AS
  SELECT j.* FROM signed_latest j WHERE NOT EXISTS(SELECT 1 FROM followup_items)
    OR EXISTS(SELECT 1 FROM followup_items x WHERE x.pid=j.pid AND x.kind=j.kind);
"""

def mode(c):
    row=c.execute("SELECT v FROM settings WHERE k='focus'").fetchone()
    return row[0] if row else None


def begin(store, people):
    from store import EMOTIONS, sha
    if not people or len(set(people))!=len(people):
        raise ValueError("需要明确且无重复的人物清单")
    with store.connect() as c:
        if (not store.paused(c) or mode(c) or c.execute("SELECT 1 FROM focus_items").fetchone()
            or c.execute("SELECT 1 FROM settings WHERE k='heartbeat'").fetchone()
            or c.execute("SELECT 1 FROM jobs WHERE state IN ('rendering','reviewing')").fetchone()):
            raise ValueError("仅可在全局已暂停且后台已收尾时启动一次")
        for pid in people:
            rows={r["kind"]:r for r in c.execute("""SELECT * FROM jobs WHERE pid=?
                  AND state='approved' AND decision='accept'""",(pid,))}
            if set(rows)!=(set(EMOTIONS)-{"upset"})|{"neutral"}:
                raise ValueError(f"{pid} 并非只差烦躁")
            parent=rows.pop("neutral")
            person=c.execute("SELECT * FROM people WHERE pid=?",(pid,)).fetchone()
            if (sha(store.source(pid))!=person["digest"] or sha(store.photo(pid))!=person["photo_digest"]
                    or sha(store.image(parent))!=parent["digest"]):
                raise ValueError("原图或锚点发生变化 "+pid)
            missing=c.execute("""SELECT * FROM jobs WHERE pid=? AND kind='upset'
                                ORDER BY rev DESC LIMIT 1""",(pid,)).fetchone()
            if (not missing or missing["parent"]!=parent["id"] or missing["state"]!="queued"
                    or missing["digest"] or missing["decision"] or missing["errors"]
                    or (store.folder(missing)/"attempt.json").exists()):
                raise ValueError("没有可领取的烦躁草稿 "+pid)
            # Clean obsolete, unsubmitted wave instructions while preserving identity corrections.
            prompt=re.sub(r"one (?:continuous|uninterrupted) vertical black squiggle(?: with two bends)?",
                          "one loose black thought doodle with two open crossing loops",missing["prompt"])
            prompt=prompt.replace("crossing itself repeatedly","crossing itself twice with ample white space")
            c.execute("UPDATE jobs SET prompt=? WHERE id=?",(prompt,missing["id"]))
            c.execute("INSERT INTO focus_items VALUES(?, 'upset', ?,NULL,?)",
                      (pid,parent["id"],missing["id"]))
            for kind,r in rows.items():
                if r["parent"]!=parent["id"] or sha(store.image(r))!=r["digest"]:
                    raise ValueError("原签收图发生变化 "+pid+"/"+kind)
                rev=c.execute("SELECT max(rev)+1 FROM jobs WHERE pid=? AND kind=?",(pid,kind)).fetchone()[0]
                # A new audit record, preserving the old verdict, decision, image and all later attempts.
                audit=c.execute("""INSERT INTO jobs(pid,kind,parent,rev,prompt,origin,digest,state)
                    VALUES(?,?,?,?,?,'recheck',?,'review')""",
                    (pid,kind,parent["id"],rev,r["prompt"],r["digest"])).lastrowid
                dest=store.image(dict(pid=pid,kind=kind,rev=rev))
                dest.parent.mkdir(parents=True,exist_ok=True)
                if not dest.exists():
                    with store.image(r).open("rb") as src, dest.open("xb") as dst:
                        shutil.copyfileobj(src,dst)
                if sha(dest)!=r["digest"]:
                    raise ValueError("无法验证签收图副本 "+pid+"/"+kind)
                c.execute("INSERT INTO focus_items VALUES(?,?,?,?,?)",(pid,kind,parent["id"],r["id"],audit))
        if c.execute("SELECT count(*) FROM focus_latest").fetchone()[0]!=len(people)*len(EMOTIONS):
            raise ValueError("本轮明细不完整")
        c.execute("INSERT INTO settings VALUES('focus','running')")


def recover(c):
    c.execute("""UPDATE jobs SET state=CASE state WHEN 'rendering' THEN 'queued' ELSE 'review' END
                 WHERE id IN (SELECT id FROM auto_jobs WHERE state IN ('rendering','reviewing'))""")


def single_knot(prompt,attempt):
    """Describe the symbol once. Keep the critic's local face, pose and clothing corrections."""
    head,sep,body=prompt.partition(". ")
    if not sep or "one small tangled thought doodle" not in head:
        return prompt
    action,sep,tail=body.partition("Keep the precise")
    if not sep or not re.search(r"thought|doodle|tangle|scribble",action,re.I):
        return prompt
    # The word 'thought' and a second symbol in the template often create extra bubbles.
    face=[]
    for sentence in re.split(r"(?<=\.)\s+",action.strip()):
        if re.search(r"^(?:Surround it|Give it|Enclose it)|(?:left|right) (?:side|area).*(?:blank|empty|clear)",sentence,re.I):
            continue
        if re.search(r"\b(?:thought|doodle|tangle|scribble|knots?|loop[s]?|crossings?|swirl|squiggles?|"
                     r"bubble[s]?|surrounding|symbol|rim around|decoration[s]?|mark[s]?|sticker|stroke|"
                     r"interior[s]?|internal|white space|circles?|trail[s]?|enclose)\b",sentence,re.I):
            if not re.search(r"mouth|brows|eyelids?|irises|lashes|glasses|lens|stubble|beard",sentence,re.I):
                continue
        face.append(sentence)
    if attempt<=1:
        accent=("In the white space just above the left temple put one single black ink knot. "
                "One continuous pen line makes three loose overlapping oval loops with large open white centers.")
    elif attempt==2:
        accent=("Only at the upper left, add a single small frustration mark, one open-ended black line "
                "curled into two broad intersecting loops. Keep the curves airy and far apart.")
    else:
        accent=("Draw one tiny asymmetric frustration scribble outside the upper left hairline. "
                "A thin black wandering pen stroke crosses itself irregularly with plenty of white space.")
    return ("Edit this chibi sticker. Irritated face, knitted brows, flat upper lids over round irises, "
            "a tiny horizontal wavy mouth and dry cheeks. "+" ".join(face)+" "+accent+
            " Give it a continuous white die-cut rim. Leave the rest of the background entirely blank. "
            +sep+tail)


def claim(store,c,render,size,preview):
    if mode(c)!="running":
        return []
    state,active=("queued","rendering") if render else ("review","reviewing")
    # Original images awaiting re-evaluation do not consume fresh rendering capacity.
    if render and c.execute("""SELECT count(*) FROM auto_jobs WHERE state='review'
                       AND origin='local' AND decision IS NULL""").fetchone()[0]>=24:
        return []
    rows=[dict(r) for r in c.execute("""SELECT j.*,p.digest source_hash,p.photo_digest,p.appearance,
              coalesce((SELECT source FROM rechecks a WHERE a.job=j.id AND completed IS NULL),
              CASE WHEN j.origin='recheck' THEN 'signed' END) recheck
              FROM auto_jobs j JOIN people p ON j.pid=p.pid
              WHERE j.state=? AND j.decision IS NULL AND j.due<=unixepoch()
              ORDER BY (j.kind='upset') DESC, (j.id=j.first_job AND j.kind='upset') DESC,
                       (j.origin='recheck') ASC,j.updated,j.id LIMIT 48""",(state,))]
    if not rows or preview:
        return rows[:size]
    batch=rows[:1] if render or rows[0]["errors"] else [j for j in rows if not j["errors"]][:size]
    for r in batch:
        if render:
            store.prepare_render(c,r)
            if (r["kind"]=="upset" and r["id"]!=r["first_job"] and not r["errors"]
                    and not (store.folder(r)/"attempt.json").exists()):
                clean=single_knot(r["prompt"],store.failures(c,r))
                if clean!=r["prompt"]:
                    c.execute("UPDATE jobs SET prompt=? WHERE id=? AND state='queued'",(clean,r["id"]))
                    r["prompt"]=clean
        c.execute("UPDATE jobs SET state=?,updated=unixepoch() WHERE id=?",(active,r["id"]))
    return batch


def finish(c):
    if mode(c)=="running" and not c.execute("""SELECT 1 FROM auto_jobs WHERE decision IS NULL
            AND state IN ('queued','rendering','review','reviewing','held') LIMIT 1""").fetchone():
        c.execute("UPDATE settings SET v='done' WHERE k='focus'")
        return True
    return False


def before_accept(c,row):
    """Only an explicit human action may supersede a prior approval."""
    if not mode(c):
        return
    item=c.execute("SELECT * FROM focus_items WHERE pid=? AND kind=? AND parent=?",
                   (row["pid"],row["kind"],row["parent"])).fetchone()
    if not item:
        raise ValueError("不在本轮验收范围")
    if item["original"] and item["original"]!=row["id"]:
        c.execute("UPDATE jobs SET state='archived' WHERE id=? AND state='approved'",(item["original"],))


def progress(c):
    status=mode(c)
    if not status:
        return None
    groups={}
    counts=Counter()
    upset=Counter()
    for r in c.execute("SELECT pid,kind,state,decision,signed_id FROM batch_latest ORDER BY pid"):
        key="approved" if r["signed_id"] else "feedback" if r["decision"]=="reject" else r["state"]
        counts[key]+=1
        groups.setdefault(r["pid"],Counter())[key]+=1
        if r["kind"]=="upset":
            upset[key]+=1
    return dict(mode=status,groups=groups,states=counts,upset=upset,total=sum(counts.values()),
                ready=sum(counts[k] for k in ("pending","approved")),
                complete=sum(g["pending"]+g["approved"]==15 for g in groups.values()),
                retry=bool(c.execute("SELECT 1 FROM followup_items").fetchone()),
                signed=sum(g["approved"]==15 for g in groups.values()),
                rendered=c.execute("SELECT count(*) FROM auto_jobs WHERE origin='local' AND digest IS NOT NULL").fetchone()[0])
