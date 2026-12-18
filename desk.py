"""Loopback-only acceptance UI. Jobs keep running when the browser closes."""
import argparse
import policy
import expressions
import sheets
import focus as scoped
from collections import Counter
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import time
from urllib.parse import urlsplit,parse_qs
import zipfile

from PIL import Image, ImageOps

from store import Store, Conflict, LABELS, ROOT, sha, pack
from monitor import QueueMonitor,live

WEB = ROOT / "web"


def summary(store):
    with store.connect(False) as c:
        c.execute("BEGIN")
        states = dict(c.execute("SELECT state,count(*) FROM jobs GROUP BY state"))
        total, waiting = c.execute("SELECT count(*),sum(appearance IS NULL) FROM people").fetchone()
        hb = c.execute("SELECT v FROM settings WHERE k='heartbeat'").fetchone()
        counts = Counter()
        for r in c.execute("""SELECT (kind='neutral') AS anchor, state, count(*) AS n FROM jobs
                            GROUP BY anchor,state"""):
            counts[("a" if r["anchor"] else "e") + "_" + r["state"]] = r["n"]
        def rows(sql):
            return [dict(row) for row in c.execute(sql)]
        pending = rows("""SELECT id,pid,kind,rev,updated FROM jobs
                         WHERE state='pending' ORDER BY updated,id""")
        panels = rows("""SELECT j.id,j.pid,j.kind,j.rev,p.cause,p.opened,b.best,b.evidence
                       FROM panels p JOIN jobs j ON j.id=p.head LEFT JOIN panel_picks b ON b.head=p.head
                       WHERE j.state='panel' AND p.action IS NULL ORDER BY p.opened,j.id""")
        for panel in panels:
            panel["failures"]=store.failures(c,panel)
        policies=policy.list_all(c)
        rechecks=dict(c.execute("""SELECT count(*) total,count(completed) done,
            count(CASE WHEN completed IS NULL AND state='reviewing' THEN 1 END) active,
            count(CASE WHEN completed IS NULL AND state='blocked' THEN 1 END) blocked,
            count(CASE WHEN json_extract(result,'$.verdict')='pass' THEN 1 END) passed
            FROM rechecks JOIN jobs ON jobs.id=rechecks.job WHERE source='migration'
            AND (kind!='neutral' OR ?=0)""",(store.anchors_frozen(c),)).fetchone())
        fresh=dict(c.execute("""SELECT CASE WHEN kind='neutral' THEN 'anchor' ELSE 'expression' END,count(*)
                           FROM jobs WHERE state='review' AND verdict IS NULL GROUP BY kind='neutral'"""))
        deferred = dict(c.execute("SELECT action,count(*) FROM deferred GROUP BY action"))
        learning = rows("""SELECT p.head,j.id,j.pid,j.kind,j.rev,p.action,p.direction,p.analysis,p.lesson,
                         p.error,p.decided,json_extract(j.verdict,'$.evidence') evidence
                         FROM panels p JOIN jobs j ON j.id=p.chosen
                         WHERE p.action='redirect' OR json_extract(j.verdict,'$.verdict')!='pass'
                         UNION ALL
                         SELECT j.id,j.id,j.pid,j.kind,j.rev,'reject',j.reason,
                           coalesce(json_extract(j.repair,'$.calibration.evidence'),json_extract(j.repair,'$.review.evidence')),
                           json_extract(j.repair,'$.review.lesson'),j.error,j.decided,json_extract(j.verdict,'$.evidence')
                         FROM jobs j WHERE j.decision='reject' AND NOT EXISTS
                           (SELECT 1 FROM panels p WHERE p.head=j.id AND p.action='redirect')
                         AND (j.repair IS NULL OR json_extract(j.repair,'$.review.lesson')!='')
                         ORDER BY decided DESC,head DESC LIMIT 15""")
        recent = rows("""SELECT id,pid,kind,rev,decision,reason,decided FROM jobs
                        WHERE decision IS NOT NULL ORDER BY decided DESC,id DESC LIMIT 100""")
        attention = rows("""SELECT id,pid,kind,rev,state,error FROM jobs
                           WHERE state IN ('held','blocked') OR (error!='' AND state IN ('queued','review'))
                           ORDER BY updated DESC LIMIT 100""")
        active = rows("""SELECT id,pid,kind,rev,state FROM jobs
                         WHERE state IN ('rendering','reviewing') ORDER BY updated DESC""")
        fixes = rows("""SELECT id,pid,kind,rev, json_extract(repair,'$.review.evidence') AS evidence
                       FROM jobs WHERE state='rejected' ORDER BY updated DESC,id DESC LIMIT 12""")
        decisions = dict(c.execute("SELECT decision,count(*) FROM jobs WHERE decision IS NOT NULL GROUP BY decision"))
        batch=scoped.progress(c)
        if batch:
            states=batch["states"]
            batch["sheets"]=[pid for pid,g in batch["groups"].items()
                             if g["approved"]==15 and (sheets.directory(store)/(pid+"_4x4.png")).is_file()]
            pending=rows("""SELECT id,pid,kind,rev,updated,origin,original FROM batch_latest
                         WHERE state='pending' ORDER BY pid,(kind='upset') DESC,first_job""")
            members={r[0] for r in c.execute("SELECT id FROM focus_jobs")}
            panels=[j for j in panels if j["id"] in members]
            panels.sort(key=lambda j:j["pid"] not in batch["groups"])
            attention=[j for j in attention if j["id"] in members and j["pid"] in batch["groups"]]
            learning=[j for j in learning if j["id"] in members]
            fresh={"expression":c.execute("""SELECT count(*) FROM auto_jobs WHERE state='review'
                        AND origin='local' AND decision IS NULL""").fetchone()[0]}
            rechecks=dict(c.execute("""SELECT count(*) total,count(verdict) done,
                      sum(state='reviewing') active,sum(state='blocked') blocked,
                      sum(json_extract(verdict,'$.verdict')='pass') passed FROM auto_jobs
                      WHERE origin='recheck'""").fetchone())
        return dict(total=total, waiting=waiting or 0, states=states, counts=counts, labels=LABELS,
                    batch=batch,
                    anchorsFrozen=store.anchors_frozen(c),
                    panels=panels,learning=learning,deferred=deferred,policies=policies,rechecks=rechecks,fresh=fresh,
                    decisions=decisions, paused=store.paused(c), active=active, attention=attention,
                    online=bool(hb and time.time() - int(hb[0]) < 25), pending=pending, recent=recent, fixes=fixes)


def visible(store, jid):
    r = store.get(jid)
    if not r["verdict"] or (json.loads(r["verdict"])["verdict"] != "pass" and not r["decision"]):
        raise Conflict("仅可查看初审通过的版本")
    return r


def traceable(store, jid):
    r=store.get(jid)
    if not r["digest"] or not r["verdict"]:
        raise Conflict("此版本尚未完成初审")
    return r


def rejected(store, query):
    """Stable newest-first cursor, including a human return waiting for its new prompt."""
    parts=["(json_extract(verdict,'$.verdict')='fail' OR decision='reject')"]
    values=[]
    for key,condition in (("pid","instr(lower(pid),?)>0"),("kind","kind=?")):
        if query.get(key):
            parts.append(condition)
            values.append(query[key][0].lower().strip()[:50])
    who=query.get("who",[""])[0]
    if who=="human":
        parts.append("decision='reject'")
    elif who=="agent":
        parts.append("decision IS NOT 'reject'")
    where=" AND ".join(parts)
    with store.connect(False) as c:
        c.execute("BEGIN")
        total=c.execute("SELECT count(*) FROM jobs WHERE "+where,values).fetchone()[0]
        if query.get("before"):
            stamp,jid=map(int,query["before"][0].split("-"))
            where+=" AND (coalesce(decided,updated),id)<(?,?)"
            values.extend((stamp,jid))
        rows=[dict(r) for r in c.execute("""SELECT id,pid,kind,rev,coalesce(decided,updated) stamp,
            decision,coalesce(nullif(reason,''),json_extract(verdict,'$.evidence')) evidence
            FROM jobs WHERE """+where+" ORDER BY stamp DESC,id DESC LIMIT 41",values)]
    return dict(total=total,rows=rows[:40],more=len(rows)>40)


def trail(store,jid):
    focus=store.get(jid)
    with store.connect(False) as c:
        c.execute("BEGIN")
        family=[dict(r) for r in c.execute("""SELECT id,pid,kind,rev,state,decision,reason,parent,created,
                updated,decided,origin,due,verdict IS NOT NULL AS ready
                FROM jobs WHERE pid=? AND state!='parked' ORDER BY id""",(focus["pid"],))]
        audits=[dict(r) for r in c.execute("""SELECT p.* FROM panels p JOIN jobs j ON p.head=j.id
                      WHERE j.pid=? AND j.kind=? ORDER BY p.opened,p.head""",(focus["pid"],focus["kind"]))]
        failures=store.failures(c,focus)
        versions=[]
        for record in c.execute("""SELECT * FROM jobs WHERE pid=? AND kind=? AND state!='parked' ORDER BY rev""",
                                (focus["pid"],focus["kind"])):
            row=dict(record)
            for key in ("verdict","repair"):
                if row[key]:
                    row[key]=json.loads(row[key])
            row["checks"]=[dict(x,previous=json.loads(x["previous"])) for x in c.execute(
                "SELECT source,previous,started,completed FROM rechecks WHERE job=? ORDER BY id",(row["id"],))]
            versions.append(row)
    if focus["state"]=="parked":
        raise Conflict("该草稿尚未生成")
    return {"focus":jid,"pid":focus["pid"],"kind":focus["kind"],"family":family,"versions":versions,"audits":audits,"failures":failures}


def verified(store, r):
    with store.connect(False) as c:
        digest = c.execute("SELECT photo_digest FROM people WHERE pid=?", (r["pid"],)).fetchone()[0]
    photo, candidate = store.photo(r["pid"]), store.image(r)
    if sha(photo) != digest or sha(candidate) != r["digest"]:
        raise Conflict("图像内容与评审版本不符")
    return photo, candidate


def comparison(store, r):
    paths = verified(store, r)
    sheet = Image.new("RGB", (1552, 768), "#e8eeed")
    for path, x in zip(paths, [0, 784]):
        with Image.open(path) as image:
            sheet.paste(ImageOps.pad(image.convert("RGB"), (768, 768), color="white",
                                    method=Image.Resampling.LANCZOS), (x, 0))
    out = io.BytesIO()
    sheet.save(out, "PNG")
    return out.getvalue()


def name(r):
    return f'{r["pid"]}_{r["kind"]}_v{r["rev"]}.png'


def export(store):
    with store.connect(False) as c:
        items = [dict(r) for r in c.execute("""SELECT j.*, p.digest AS source_sha256, p.photo_digest, a.digest AS anchor_sha256
                                              FROM jobs j JOIN people p USING(pid)
                                              LEFT JOIN jobs a ON j.parent=a.id ORDER BY j.id""")]
        for row in items:
            for k in ("verdict", "repair"):
                if row[k]:
                    row[k] = json.loads(row[k])
        return dict(jobs=items, specs=dict(c.execute("SELECT * FROM specs")),
                    panels=[dict(r) for r in c.execute("SELECT * FROM panels")],policies=policy.list_all(c),
                    choices=[dict(r) for r in c.execute("SELECT * FROM choices")],
                    rechecks=[dict(r) for r in c.execute("SELECT * FROM rechecks")])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send(self, body, mime="application/json; charset=utf-8", status=200, filename=None):
        if not isinstance(body, bytes):
            body = pack(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def route(self):
        host = self.headers.get("Host")
        if host not in [f"{h}:{self.server.server_port}" for h in ("127.0.0.1", "localhost")]:
            return self.send({"error": "仅限本机"}, status=403)
        path = urlsplit(self.path).path
        store = self.server.store
        if self.command == "POST":
            if (self.headers.get("Origin") != "http://" + host or self.headers.get("X-Desk") != "1"
                    or self.headers.get_content_type() != "application/json"):
                return self.send({"error": "请求来源无效"}, status=403)
            length = int(self.headers.get("Content-Length", 0))
            if not 1 <= length <= 8192:
                raise ValueError("请求长度无效")
            d = json.loads(self.rfile.read(length))
            if path == "/api/decide":
                paused = store.decide(int(d["id"]), d["digest"], d["action"], d.get("reason", ""))
            elif path == "/api/resolve":
                paused = store.resolve(int(d["head"]),int(d["id"]),d["digest"],d["action"],d.get("direction",""))
            elif path == "/api/policy":
                try:
                    with store.connect() as c:
                        policy.choose(c,d["key"],d["choice"],d["revision"],d.get("custom"))
                        scope=c.execute("SELECT scope FROM policies WHERE key=?",(d["key"],)).fetchone()[0]
                        store.refresh_unsigned(c,None if scope=="expressions" else scope)
                        paused=store.paused(c)
                except ValueError as exc:
                    return self.send({"error":str(exc)},status=400)
            elif path == "/api/control":
                paused = store.control(d["action"], d.get("id"))
            else:
                return self.send({}, status=404)
            return self.send({"ok": True, "paused": paused})
        if path in ("/", "/app.js", "/style.css","/trace.js","/trace.css","/panel.js","/panel.css"):
            mime = "text/html" if path=="/" else "text/css" if path.endswith(".css") else "application/javascript"
            return self.send((WEB / (path[1:] or "index.html")).read_bytes(), mime + "; charset=utf-8")
        if path == "/api/summary":
            return self.send(summary(store))
        if path == "/api/criteria":
            with store.connect(False) as c:
                c.execute("BEGIN")
                profiles={k:expressions.profile(c,k) for k in LABELS if k!="neutral"}
            return self.send(profiles)
        if path == "/api/live":
            return self.send(live(store,self.server.monitor))
        match=re.fullmatch(r"/sheet/(p[0-9]+)",path)
        if match:
            pid=match[1]
            with store.connect(False) as c:
                allowed=sheets.approved(c,pid)
            file=sheets.directory(store)/(pid+"_4x4.png")
            if not allowed or not file.is_file():
                return self.send({"error":"本组尚未签满或拼图尚未导出"},status=404)
            return self.send(file.read_bytes(),"image/png",filename=file.name)
        if path == "/api/rejected":
            return self.send(rejected(store,parse_qs(urlsplit(self.path).query)))
        match = re.fullmatch(r"/api/trail/(\d+)",path)
        if match:
            return self.send(trail(store,int(match[1])))
        if path == "/export.json":
            return self.send(export(store), filename="sticker-reviews.json")
        if path == "/pending.zip":
            with store.connect(False) as c:
                source="batch_latest" if scoped.mode(c) else "jobs"
                ids = [r[0] for r in c.execute(f"SELECT id FROM {source} WHERE state='pending' ORDER BY updated,id LIMIT 50")]
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as z:
                for jid in ids:
                    row = visible(store, jid)
                    z.writestr(name(row), comparison(store, row))
            return self.send(data.getvalue(), "application/zip", filename="pending-pairs.zip")
        m = re.fullmatch(r"/(detail|source|candidate|thumb|anchor|pair)/(\d+)", path)
        if m:
            kind, jid = m[1], int(m[2])
            r = visible(store,jid) if kind=="detail" else traceable(store,jid)
            if kind == "detail":
                return self.send({k: r[k] for k in ("id", "pid", "kind", "rev", "origin", "prompt", "digest",
                                                    "parent", "decision", "reason", "spec")} |
                                 {"review": json.loads(r["verdict"])})
            if kind == "pair":
                return self.send(comparison(store, r), "image/png", filename=name(r))
            original, candidate = verified(store, r)
            if kind == "thumb":
                with Image.open(candidate) as im:
                    im.thumbnail((128, 128))
                    out = io.BytesIO()
                    im.save(out, "PNG")
                return self.send(out.getvalue(), "image/png")
            path = store.parent(r) if kind=="anchor" else original if kind=="source" else candidate
            if path:
                return self.send(path.read_bytes(), "image/png")
        return self.send({"error": "找不到资源"}, status=404)

    def do_GET(self):
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Conflict as exc:
            self.send({"error": str(exc)}, status=409)
        except (TypeError, KeyError, ValueError, FileNotFoundError):
            self.send({"error": "请求内容或文件无效"}, status=400)
        except Exception:
            import logging
            logging.exception("Request failed")
            self.send({"error": "服务异常，请重试"}, status=500)

    do_POST = do_GET


def serve(store, port):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.store = store
    server.monitor = QueueMonitor()
    return server


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8791)
    server=serve(Store(), p.parse_args().port)
    server.monitor.start()
    server.serve_forever()
