"""Process the next revision of outstanding human returns without waiting behind GPU batches."""
import logging
import focus
import time

from store import Store
from worker import produce


def prioritize(store):
    with store.connect() as c:
        if focus.mode(c) or store.paused(c):
            return False
        r = c.execute("""SELECT j.*, p.digest AS source_hash, p.photo_digest, p.appearance
            FROM jobs j JOIN people p USING(pid)
            JOIN jobs prev ON prev.pid=j.pid AND prev.kind=j.kind AND prev.rev=j.rev-1
            WHERE prev.decision='reject' AND j.state='queued' AND j.due<=unixepoch()
            AND (j.kind!='neutral' OR ?=0)
            ORDER BY prev.decided,j.id LIMIT 1""",(store.anchors_frozen(c),)).fetchone()
        if not r:
            return False
        job = dict(r)
        store.prepare_render(c,job)
        c.execute("UPDATE jobs SET state='rendering',updated=unixepoch() WHERE id=?", (job["id"],))
    try:
        produce(store, job)
        logging.info("Rendered correction %s %s v%s",job["pid"],job["kind"],job["rev"])
    except Exception as exc:
        logging.exception("Failed correction %s",job["id"])
        store.error(job,True,exc)
    return True


if __name__=="__main__":
    import render
    s=Store()
    logging.basicConfig(filename=s.home/"priority.log",level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    _,_,storage=render._renderer(s.qa)
    try:
        with storage.lock(s.home/"priority.lock"):
            while True:
                with s.connect(False) as conn:
                    beat=conn.execute("SELECT v FROM settings WHERE k='heartbeat'").fetchone()
                    if not beat or time.time()-int(beat[0])>30:
                        break
                if not prioritize(s):
                    time.sleep(5)
    except storage.WorkerBusy:
        print("Priority lane already running")
