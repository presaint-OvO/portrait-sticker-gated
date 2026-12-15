"""Read-only view of the local GPU queue and our stage transitions."""
import asyncio
import json
import threading
import time

from store import read
import focus


class QueueMonitor:
    def __init__(self):
        self.snapshot = (0, {}, 0)
        self.progress = {}

    def start(self):
        threading.Thread(target=lambda: asyncio.run(self.listen()), daemon=True).start()

    async def listen(self):
        import aiohttp
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session:
            await asyncio.gather(self.poll(session), self.steps(session))

    async def poll(self, session):
        while True:
            try:
                async with session.get("http://127.0.0.1:8188/queue") as response:
                    q = await response.json()
                positions = {}
                all_jobs = q["queue_running"] + sorted(q["queue_pending"], key=lambda j: j[0])
                for i, job in enumerate(all_jobs):
                    if any(str(n["inputs"].get("filename_prefix","")).startswith("psqa/gated/")
                           for n in job[2].values()):
                        positions[job[1]] = 0 if i < len(q["queue_running"]) else i + 1
                self.snapshot = (time.time(), positions, len(all_jobs))
            except Exception:
                self.snapshot = (0, {}, 0)
            await asyncio.sleep(1.5)

    async def steps(self, session):
        while True:
            try:
                async with session.ws_connect("http://127.0.0.1:8188/ws", heartbeat=25) as ws:
                    async for msg in ws:
                        if not isinstance(msg.data,str):
                            continue
                        event = json.loads(msg.data)
                        data = event.get("data") or {}
                        key = data.get("prompt_id")
                        if not key or event.get("type") not in ("executing","progress"):
                            continue
                        self.progress = {key: (str(data.get("node")), data.get("value"), data.get("max"))}
            except Exception:
                pass
            await asyncio.sleep(4)

    def stage(self, store, job):
        if job["state"]=="reviewing":
            return "分析退回原因并改写提示词" if job["reason"] else "锚点视觉评审" if job["kind"]=="neutral" else "表情视觉评审"
        folder = store.folder(job) / "evidence" / job["kind"]
        for phase in ("cutout","generation"):
            path = folder/(phase+".json")
            if not path.exists():
                continue
            try:
                evidence = read(path)
            except (OSError,ValueError):
                return "读取生成记录"
            if evidence["status"]=="success":
                return "合成白边与阴影" if phase=="cutout" else "准备抠图"
            key=evidence["prompt_id"]
            when, positions, _ = self.snapshot
            if time.time()-when > 6:
                return "已提交 · 等待 GPU 状态"
            if key not in positions:
                return "等待 GPU 回传"
            rank = positions[key]
            if rank:
                return f"GPU 排队 · 第 {rank} 位"
            node, value, maximum = self.progress.get(key, ("",None,None))
            if phase=="cutout" or node.startswith("cut_"):
                return "背景分离与抠图"
            if value is not None and maximum:
                return f"图像采样 · {value}/{maximum} 步"
            if node in ("16","17"):
                return "图像解码与保存"
            return "GPU 正在生成"
        return "准备输入与参考图"


def live(store, monitor):
    now = int(time.time())
    with store.connect(False) as c:
        c.execute("BEGIN")
        def rows(sql, params=()):
            return [dict(r) for r in c.execute(sql,params)]
        active=rows("""SELECT id,pid,kind,rev,state,updated,reason,
                EXISTS (SELECT 1 FROM rechecks WHERE job=jobs.id AND completed IS NULL) recheck FROM jobs
                       WHERE state IN ('rendering','reviewing') ORDER BY state,updated,id""")
        timeline=rows("""SELECT e.job AS id,j.pid,j.kind,j.rev,e.state,e.at,j.decision,j.decided,j.verdict IS NOT NULL AS ready,
                    json_extract(j.repair,'$.rules_only') AS calibrated,
                    EXISTS(SELECT 1 FROM rechecks k WHERE k.job=j.id AND k.started=e.at) recheck
                    FROM events e JOIN jobs j ON j.id=e.job
                    WHERE e.state IN ('pending','approved','rejected','blocked','held','review','panel')
                    AND NOT (j.state='panel' AND e.state IN ('pending','rejected'))
                    ORDER BY e.id DESC LIMIT 24""")
        stats=rows("""SELECT e.state,count(*) n, sum(j.kind!='neutral' AND j.rev=1) firsts
                      FROM events e JOIN jobs j ON j.id=e.job
                      WHERE e.at>=unixepoch()-900 AND e.state IN ('review','pending','approved','rejected')
                      AND (e.state!='review' OR (j.origin='local' AND e.id=(
                         SELECT min(x.id) FROM events x WHERE x.job=e.job AND x.state='review')
                         AND EXISTS(SELECT 1 FROM events x WHERE x.job=e.job AND x.state='rendering' AND x.id<e.id)))
                      GROUP BY e.state""")
        totals=rows("""SELECT kind='neutral' AS anchor, count(*) AS total, sum(digest IS NOT NULL) AS done
                       FROM jobs WHERE rev=1 GROUP BY anchor""")
        waiting=rows("""SELECT id,pid,kind,rev,updated,reason,
                EXISTS (SELECT 1 FROM rechecks WHERE job=jobs.id AND completed IS NULL) recheck FROM jobs WHERE state='review'
                    ORDER BY (reason!='') DESC,updated LIMIT 6""")
        held=rows("""SELECT id,pid,kind,rev,state,error,due FROM jobs
                  WHERE state IN ('held','blocked') OR (errors>0 AND state IN ('review','queued'))
                  ORDER BY due LIMIT 100""")
        rejected=c.execute("SELECT count(*) FROM jobs WHERE json_extract(verdict,'$.verdict')='fail' OR decision='reject'").fetchone()[0]
        paused=store.paused(c)
        deferred=dict(c.execute("SELECT action,count(*) FROM deferred GROUP BY action"))
        learning=c.execute("""SELECT count(*) FROM jobs WHERE state IN ('review','reviewing')
                            AND decision='reject' AND json_extract(repair,'$.rules_only') IS NOT 1""").fetchone()[0]
        learning+=c.execute("""SELECT count(*) FROM panels p JOIN jobs j ON j.id=p.chosen
                        WHERE p.action='accept' AND p.lesson IS NULL
                        AND json_extract(j.verdict,'$.verdict') IN ('fail','unsure')""").fetchone()[0]
        if focus.mode(c):
            learning=0
            deferred={}
            members={r[0] for r in c.execute("SELECT id FROM focus_jobs")}
            held=[r for r in held if r["id"] in members]
            timeline=[r for r in timeline if r["id"] in members]
            waiting=rows("""SELECT id,pid,kind,rev,updated,reason,origin='recheck' AS recheck
                          FROM focus_latest WHERE state='review' AND decision IS NULL
                          ORDER BY (kind='upset') DESC,(origin='recheck'),updated,id LIMIT 6""")
            for r in active:
                if r["state"]=="reviewing" and c.execute(
                        "SELECT 1 FROM focus_jobs WHERE id=? AND origin='recheck'",(r["id"],)).fetchone():
                    r["recheck"]=True
    for j in active:
        j["operation"]=("复评原图与当前版本" if j["recheck"] else
                        "根据反馈校准评审规则" if paused and j["reason"] else monitor.stage(store,j))
    preview=[{k:r[k] for k in ("id","pid","kind","rev")} for r in store.claim(True,6,preview=True)]
    when, positions, total=monitor.snapshot
    return dict(now=now, active=active, queue=preview, waiting=waiting, attention=held,
                stats={v["state"]:v for v in stats},totals=totals, timeline=timeline, rejected=rejected,
                paused=paused, deferred=deferred, learning=learning,
                gpu=None if time.time()-when>6 else {"total":total,"own":len(positions)})
