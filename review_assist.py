"""Optional second critic. No GPU access. Requires a live primary worker."""
import logging
import time

from store import Store
from worker import assess, prefetch


def assist(store):
    with store.connect() as c:
        heartbeat = c.execute("SELECT v FROM settings WHERE k='heartbeat'").fetchone()
        if not heartbeat or time.time() - int(heartbeat[0]) > 30:
            return False
        if store.paused(c):
            return True
        # Support a running first-release worker through a rolling upgrade.
        c.execute("UPDATE jobs SET due=unixepoch()+900 WHERE state='held' AND due=0")
        c.execute("UPDATE jobs SET state='queued' WHERE state='held' AND due<=unixepoch()")
    prefetch(store)
    with store.connect() as c:
        if store.paused(c):
            return True
        # Help only if a primary critic is busy. Don't multiply ordinary expression requests.
        busy = c.execute("SELECT count(*) FROM jobs WHERE state='reviewing'").fetchone()[0]
        if not busy:
            return True
        rows = [dict(r) for r in c.execute("""SELECT j.*,p.photo_digest,p.appearance FROM jobs j JOIN people p USING(pid)
                WHERE state='review' AND due<=unixepoch() AND (kind='neutral' OR reason!='')
                ORDER BY (reason!='') DESC, (rev>1) DESC, updated, id LIMIT 5""")]
        if not rows:
            return True
        if rows[0]["reason"] or rows[0]["errors"]:
            rows = rows[:1]
        elif len(rows)<3:
            return True
        c.executemany("UPDATE jobs SET state='reviewing',updated=unixepoch() WHERE id=?",[(r["id"],) for r in rows])
    try:
        assess(store, rows)
    except Exception as exc:
        logging.exception("Supplementary review")
        for r in rows:
            store.error(r, False, exc)
    return True


if __name__ == "__main__":
    import render
    s=Store()
    logging.basicConfig(filename=s.home/"assist.log",level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    _, _, storage=render._renderer(s.qa)
    try:
        with storage.lock(s.home/"assist.lock"):
            while assist(s):
                time.sleep(15)
    except storage.WorkerBusy:
        print("Second critic already running")
