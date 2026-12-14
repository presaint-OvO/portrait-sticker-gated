"""Loopback-only acceptance UI. Jobs keep running when the browser closes."""
import argparse
from collections import Counter
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
import zipfile

from PIL import Image, ImageOps

from store import Store, Conflict, LABELS, ROOT, sha, pack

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
        return dict(total=total, waiting=waiting or 0, states=states, counts=counts, labels=LABELS,
                    decisions=decisions, paused=store.paused(c), active=active, attention=attention,
                    online=bool(hb and time.time() - int(hb[0]) < 25), pending=pending, recent=recent, fixes=fixes)


def visible(store, jid):
    r = store.get(jid)
    if not r["verdict"] or json.loads(r["verdict"])["verdict"] != "pass":
        raise Conflict("仅可查看初审通过的版本")
    return r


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
        return dict(jobs=items, specs=dict(c.execute("SELECT * FROM specs")))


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
                store.decide(int(d["id"]), d["digest"], d["action"], d.get("reason", ""))
            elif path == "/api/control":
                store.control(d["action"], d.get("id"))
            else:
                return self.send({}, status=404)
            return self.send({"ok": True})
        if path in ("/", "/app.js", "/style.css"):
            mime = {"/": "text/html", "/app.js": "application/javascript", "/style.css": "text/css"}[path]
            return self.send((WEB / (path[1:] or "index.html")).read_bytes(), mime + "; charset=utf-8")
        if path == "/api/summary":
            return self.send(summary(store))
        if path == "/export.json":
            return self.send(export(store), filename="sticker-reviews.json")
        if path == "/pending.zip":
            with store.connect(False) as c:
                ids = [r[0] for r in c.execute("SELECT id FROM jobs WHERE state='pending' ORDER BY updated,id LIMIT 50")]
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as z:
                for jid in ids:
                    row = visible(store, jid)
                    z.writestr(name(row), comparison(store, row))
            return self.send(data.getvalue(), "application/zip", filename="pending-pairs.zip")
        m = re.fullmatch(r"/(detail|source|candidate|thumb|anchor|pair)/(\d+)", path)
        if m:
            kind, jid = m[1], int(m[2])
            r = visible(store, jid)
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
            path = {"source": original, "candidate": candidate, "anchor": store.parent(r)}[kind]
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
    return server


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8791)
    serve(Store(), p.parse_args().port).serve_forever()
