"""Independent producer and visual critic. Neither waits for a human response."""
import json
import logging
import shutil
import threading
import time

from PIL import Image, ImageOps
import judge
import expressions
import focus
import policy
import render
import sheets
from store import EMOTIONS, PROMPTS, read, sha


def cached(store, r):
    """Only reuse the very first anchor when the source and recipe checks agree."""
    if r["kind"] != "neutral" or r["rev"] != 1:
        return None
    old = store.qa / ".work/completed" / r["pid"]
    marker = old / "complete.json"
    if not marker.exists():
        return None
    data = read(marker)
    renderer = store.qa / "pipeline/renderer"
    assets = data["recipe"]["assets"]
    if (data["source_sha256"] != r["source_hash"] or data["appearance"] != json.loads(r["appearance"])
            or data["anchor_template_sha256"] != sha(PROMPTS / "neutral_prompt.txt")
            or sha(renderer / "imaging.py") != data["recipe"]["imaging_sha256"]
            or any(sha(renderer / "assets" / f) != assets[f] for f in
                   ("models.lock.json", "style_reference.png", "presentation.json",
                    "workflows/neutral.json", "workflows/cutout.json"))):
        return None
    proof = old / "evidence/neutral"
    tile = read(proof / "tile.json")
    gen = read(proof / "generation.json")
    if (sha(proof / "tile.json") != data["stage_evidence_sha256"]["neutral"]
            or sha(proof / "generation.json") != tile["generation_evidence_sha256"]
            or sha(proof / "cutout.json") != tile["cutout_evidence_sha256"]
            or gen["graph"]["5"]["inputs"]["text"] != r["prompt"]
            or sha(old / "neutral.png") != tile["output_sha256"] or tile["output_sha256"] != data["anchor_sha256"]
            or sha(old / "input.png") != data["input_sha256"]):
        return None
    folder = store.folder(r)
    folder.mkdir(exist_ok=True, parents=True)
    shutil.copyfile(old / "neutral.png", store.image(r))
    shutil.copyfile(old / "input.png", store.photo(r["pid"]))
    shutil.copyfile(marker, folder / "cache.json")
    return data["anchor_sha256"]


def produce(store, r):
    pid = r["pid"]
    source, photo = store.source(pid), store.photo(pid)
    if sha(source) != r["source_hash"]:
        raise ValueError("输入图哈希不符 " + pid)
    photo.parent.mkdir(exist_ok=True, parents=True)
    anchor = store.parent(r)
    prior = cached(store, r)
    if prior:
        origin = "cache"
    else:
        if not r["photo_digest"]:
            with Image.open(source) as im:
                im = ImageOps.exif_transpose(im).convert("RGBA")
                composite = Image.new("RGBA", im.size, "white")
                composite.alpha_composite(im)
                composite.convert("RGB").save(photo)
        elif sha(photo) != r["photo_digest"]:
            raise ValueError("原图副本已变化")
        render.generate(store.qa, source, anchor, r["kind"], r["prompt"], store.folder(r), revision=r["rev"])
        origin = "local"
    target = store.image(r)
    with Image.open(target) as im:
        if im.size != (768, 768) or im.mode != "RGB" or im.format != "PNG":
            raise ValueError("输出规格不符")
        im.verify()
    digest = sha(target)
    if prior and digest != prior:
        raise ValueError("缓存校验失败")
    store.rendered(r, digest, origin, sha(photo))


def inputs(store, r):
    candidate = store.image(r)
    photo = store.photo(r["pid"])
    if sha(candidate) != r["digest"] or sha(photo) != r["photo_digest"]:
        raise ValueError("图片已变化")
    anchor = store.parent(r)
    with store.connect(False) as c:
        learning = r["reason"] or r["decision"]=="accept"
        topics = policy.topics(c,r["kind"]) if learning else []
        active = policy.effective(c,not anchor,[r["kind"]]) if learning else []
        past = c.execute("""SELECT reason,repair FROM jobs WHERE pid=? AND kind=? AND rev<?
                            ORDER BY rev DESC LIMIT 4""", (r["pid"], r["kind"], r["rev"])).fetchall()
    history = [dict(human=row["reason"], last_fix=json.loads(row["repair"])["review"]["fix"])
               for row in past if row["repair"]]
    saved = json.loads(r["repair"] or "{}")
    return dict(key=f'{r["pid"]}/{r["kind"]}/v{r["rev"]}', kind=r["kind"], human=r["reason"],
                recheck=dict(r).get("recheck"),topics=topics,active=active,
                calibrated_rule=saved["review"]["lesson"] if saved.get("rules_only") else None,
                previous_verdict=json.loads(r["verdict"]) if r["reason"] and r["verdict"] else None,
                prior=history, target=r["prompt"] if anchor else "neutral",
                images=[photo, anchor, candidate] if anchor else [photo, candidate])


def assess(store, jobs):
    batch = []
    for r in jobs:
        try:
            batch.append((r, inputs(store, r)))
        except Exception as exc:
            logging.exception("Reading %s", r["id"])
            store.error(r, False, exc)
    if not batch:
        return
    if batch[0][0].get("rules_only"):
        # Feedback claims are singletons. Never call the prompt repair model here.
        if len(batch)!=1:
            raise ValueError("Expected a single human decision")
        r, data = batch[0]
        result = judge.learn_rule(data, data["previous_verdict"], store.home / "scratch", rejected=True)
        store.calibrated(r, result)
        logging.info("Calibrated %s from human feedback", data["key"])
        return
    feedback=[]
    if batch[0][0]["kind"]=="neutral":
        feedback=store.feedback(True,["neutral"])
    else:
        with store.connect(False) as c:
            c.execute("BEGIN")
            for r,data in batch:
                current=expressions.profile(c,r["kind"])
                data["plan"]=current["plan"]
                r["criteria"]=current["stamp"]
                data.pop("active",None)
    result, version, spec = judge.review([data for _, data in batch], feedback, store.home / "scratch")
    for r, data in batch:
        try:
            verdict = result[data["key"]]
            if store.reviewed(r, verdict, version, spec) is False:
                logging.info("Criteria changed during review, requeued %s",data["key"])
                continue
            logging.info("Review %s %s %s", data["key"], version, verdict["verdict"])
        except Exception as exc:
            logging.exception("Recording %s", r["id"])
            store.error(r, False, exc)


def loop(store, render_mode, stop, expressions_only=False, rechecks_only=False):
    while not stop.is_set():
        jobs = []
        try:
            if not render_mode:
                # Coalesce arrivals briefly so consecutive GPU outputs share one CLI session.
                with store.connect(False) as c:
                    table="auto_jobs" if focus.mode(c) else "jobs"
                    criteria="AND decision IS NULL" if table=="auto_jobs" else ""
                    pending = c.execute(f"""SELECT count(*),min(updated),max(reason!='') FROM {table}
                                WHERE state='review' AND due<=unixepoch() {criteria}""").fetchone()
                if 0 < pending[0] < 3 and time.time()-pending[1] < 12 and not pending[2]:
                    stop.wait(2)
                    continue
            jobs = store.claim(render_mode, size=4, expressions_only=expressions_only, rechecks_only=rechecks_only)
            if not jobs:
                stop.wait(2)
            elif render_mode:
                produce(store, jobs[0])
            else:
                assess(store, jobs)
        except Exception as exc:
            logging.exception("Batch %s", [r["id"] for r in jobs])
            for r in jobs:
                store.error(r, render_mode, exc)
            stop.wait(10 if render_mode else 30)


def pick_one(store):
    """Select outside the write lock. Never change an existing decision or release a parent."""
    with store.connect(False) as c:
        table = "auto_jobs" if focus.mode(c) else "jobs"
        head = c.execute(f"""SELECT j.*,s.photo_digest,p.failures FROM panels p
            JOIN {table} j ON j.id=p.head JOIN people s ON s.pid=j.pid
            WHERE j.state='panel' AND p.action IS NULL AND p.cause='fails' AND p.due<=unixepoch()
            AND NOT EXISTS(SELECT 1 FROM panel_picks WHERE head=j.id)
            ORDER BY p.opened,p.head LIMIT 1""").fetchone()
        if not head:
            return False
        rows = list(c.execute(f"""SELECT j.* FROM {table} j JOIN agent_fails f ON f.job=j.id
            WHERE j.pid=? AND j.kind=? AND j.parent IS ? AND j.rev<=?
            ORDER BY j.rev""",(head["pid"],head["kind"],head["parent"],head["rev"])))
        criteria = (policy.effective(c,True,[]) if head["kind"]=="neutral"
                    else expressions.profile(c,head["kind"])["plan"])
    try:
        refs = [store.photo(head["pid"])]
        if sha(refs[0])!=head["photo_digest"] or any(sha(store.image(r))!=r["digest"] for r in rows):
            raise ValueError("择优前图片已变化")
        if head["parent"]:
            refs.append(store.parent(head))
        candidates = {r["rev"]:store.image(r) for r in rows}
        pick = judge.pick_best(head["kind"],refs,candidates,criteria,store.home/"scratch",
                               store.folder(head)/"unpassed")
        best = next(r for r in rows if r["rev"]==pick["rev"])
        with store.connect() as c:
            c.execute("""INSERT INTO panel_picks SELECT head,?,? FROM panels
                      WHERE head=? AND action IS NULL""",(best["id"],pick["evidence"],head["id"]))
            c.execute("UPDATE panels SET failures=0,error='',due=0 WHERE head=? AND action IS NULL",
                      (head["id"],))
    except Exception as exc:
        logging.exception("Comparing rejected versions %s",head["id"])
        with store.connect() as c:
            c.execute("""UPDATE panels SET failures=failures+1,error=?,due=unixepoch()+?
                      WHERE head=? AND action IS NULL""",
                      (type(exc).__name__,min(3600,60*2**min(head["failures"],6)),head["id"]))
    return True


def pick_loop(store,stop):
    while not stop.is_set():
        try:
            if pick_one(store):
                continue
        except Exception:
            logging.exception("Review selection")
        stop.wait(5)


def learn_one(store):
    with store.connect(False) as c:
        if focus.mode(c):
            return False
        row = c.execute("""SELECT j.*,s.photo_digest,p.head,p.failures FROM panels p
                       JOIN jobs j ON j.id=p.chosen JOIN people s ON s.pid=j.pid
                       WHERE p.action='accept' AND p.lesson IS NULL AND p.due<=unixepoch()
                       AND json_extract(j.verdict,'$.verdict') IN ('fail','unsure')
                       ORDER BY p.decided LIMIT 1""").fetchone()
    if not row:
        return False
    try:
        out=judge.reconsider(inputs(store,row),json.loads(row['verdict']),store.home/'scratch')
        with store.connect() as c:
            policy.learn(c,row,out,"relaxed")
            store.refresh_unsigned(c,row["kind"])
            c.execute("""UPDATE panels SET analysis=?,lesson=?,error='' WHERE head=?""",
                      (out["analysis"],out["lesson"],row["head"]))
    except Exception as exc:
        logging.exception("Analyzing selected version %s",row["id"])
        with store.connect() as c:
            c.execute("""UPDATE panels SET failures=failures+1,error=?,due=unixepoch()+? WHERE head=?""",
                      (type(exc).__name__, min(3600,60*2**min(row["failures"],6)),row["head"]))
    return True


def learning_loop(store, stop):
    while not stop.is_set():
        feedback=None
        try:
            if learn_one(store):
                continue
            # The visual diagnosis of a human return can run independently of the
            # prompt repair backlog. A transactional claim keeps both lanes exclusive.
            with store.connect() as c:
                row=c.execute("""SELECT j.*,p.photo_digest,p.appearance FROM jobs j JOIN people p USING(pid)
                       WHERE j.state='review' AND j.kind!='neutral' AND j.decision='reject'
                       AND j.reason!='' AND j.repair IS NULL AND j.errors=0 AND j.due<=unixepoch()
                       ORDER BY j.decided DESC,j.id DESC LIMIT 1""").fetchone()
                if row:
                    c.execute("UPDATE jobs SET state='reviewing',updated=unixepoch() WHERE id=?",(row["id"],))
                    feedback=dict(row,rules_only=True)
            if feedback:
                assess(store,[feedback])
            else:
                stop.wait(5)
        except Exception as exc:
            logging.exception("Learning queue")
            if feedback:
                store.error(feedback,False,exc)
            stop.wait(20)


def scan_loop(store, stop):
    while not stop.wait(90):
        try:
            store.scan()
        except Exception:
            logging.exception("Scanning for new sources")


def prefetch(store):
    """Copy verified first rounds in parallel with GPU repairs. Never submit GPU work here."""
    with store.connect(False) as c:
        if store.paused(c) or store.anchors_frozen(c):
            return
        room = 15 - c.execute("SELECT count(*) FROM jobs WHERE state='review'").fetchone()[0]
        if room < 3:
            return
        pool = [dict(r) for r in c.execute("""SELECT j.*, p.digest AS source_hash,p.appearance,p.photo_digest
            FROM jobs j JOIN people p USING(pid)
            WHERE j.kind='neutral' AND rev=1 AND state='queued' AND errors=0
            ORDER BY p.ordinal LIMIT 60""")]
    for r in pool:
        if not (store.qa / ".work/completed" / r["pid"] / "complete.json").exists():
            continue
        with store.connect() as c:
            if store.paused(c) or store.anchors_frozen(c):
                return
            if not c.execute("UPDATE jobs SET state='rendering' WHERE id=? AND state='queued'", (r["id"],)).rowcount:
                continue
        try:
            photo = store.photo(r["pid"])
            photo.parent.mkdir(exist_ok=True, parents=True)
            if sha(store.source(r["pid"])) != r["source_hash"]:
                raise ValueError("Source hash mismatch")
            digest = cached(store, r)
            if digest and digest == sha(store.image(r)):
                store.rendered(r, digest, "cache", sha(photo))
                room -= 1
                if room == 0:
                    return
        finally:
            with store.connect() as c:
                c.execute("UPDATE jobs SET state='queued' WHERE id=? AND state='rendering'", (r["id"],))


def cache_loop(store, stop):
    while not stop.is_set():
        try:
            prefetch(store)
        except Exception:
            logging.exception("Cache read failed")
        stop.wait(30)


def start(store):
    store.recover()
    store.scan()
    stop = threading.Event()
    threads = []
    with store.connect(False) as c:
        scoped=focus.mode(c)
    if scoped:
        tasks=[(loop,(store,True,stop))]*2+[(loop,(store,False,stop,True))]*4
    else:
        tasks=[(loop, (store, True, stop)), (loop, (store, True, stop)),
                     (loop, (store, False, stop)), (loop, (store, False, stop, True)),
                     (loop, (store, False, stop, False, True)),
                     (learning_loop,(store,stop)), (scan_loop, (store, stop)), (cache_loop, (store, stop))]
    tasks.append((pick_loop,(store,stop)))
    for fn,args in tasks:
        thread = threading.Thread(target=fn, args=args, daemon=True)
        thread.start()
        threads.append(thread)
    return stop, threads


if __name__ == "__main__":
    from store import Store
    s = Store()
    logging.basicConfig(filename=s.home / "worker.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    _, _, storage = render._renderer(s.qa)
    try:
        with storage.lock(s.home / "worker.lock"):
            signal, threads = start(s)
            with s.connect() as conn:
                conn.execute("INSERT OR REPLACE INTO settings VALUES('engine','expression-v6')")
            while not signal.is_set():
                with s.connect() as conn:
                    conn.execute("INSERT OR REPLACE INTO settings VALUES('heartbeat',unixepoch())")
                    if focus.finish(conn):
                        logging.info("Selected batch complete. All automatic claims stopped.")
                    if conn.execute("DELETE FROM settings WHERE k='drain' AND v='1'").rowcount:
                        signal.set()
                if not signal.is_set():
                    try:
                        for path in sheets.export_ready(s):
                            logging.info("Signed sheet %s",path.name)
                    except Exception:
                        logging.exception("Exporting signed sheets")
                signal.wait(5)
            for thread in threads:
                thread.join()
            with s.connect() as conn:
                conn.execute("DELETE FROM settings WHERE k='heartbeat'")
    except storage.WorkerBusy:
        print("Workbench worker already running")
