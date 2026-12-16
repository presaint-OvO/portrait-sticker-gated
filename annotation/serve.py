"""Stand-alone review of finished sheets. Only standard library, no pipeline imports."""
import argparse
import csv
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from urllib.parse import urlsplit
import webbrowser
from base64 import b64encode

HERE = Path(__file__).resolve().parent
DEFAULT_IMAGES = HERE.parents[1] / "已验收表情包"
EMOTIONS = dict(zip(
    "happy crying angry loving shy surprised confused tired proud emotionally_touched kissing upset thinking excited frightened".split(),
    "开心 哭泣 生气 喜爱 害羞 惊讶 困惑 疲惫 得意 感动 飞吻 烦躁 思考 兴奋 害怕".split(), strict=True))
FIELDS = "id emotion label verdict sheet_sha256 reason_tags reason_text marked_at source".split()
PNG = b"\x89PNG\r\n\x1a\n"


def scan(folder, credits=None):
    metadata = {}
    if credits and credits.is_file():
        for row in json.loads(credits.read_text("utf-8-sig")):
            metadata[row["id"]] = {k: row.get(k, "") for k in ("author", "license", "original_url")}
    samples = []
    for file in sorted(folder.glob("p*_4x4.png")):
        if not re.fullmatch(r"p[0-9]{4,}_4x4\.png", file.name) or file.is_symlink():
            continue
        pid = file.name.split("_")[0]
        data = file.read_bytes()
        if not data.startswith(PNG) or int(pid[1:]) < 1:
            raise ValueError("请检查成品文件 " + file.name)
        digest = sha256(data).hexdigest()
        samples.append(dict(id=pid, task=(int(pid[1:])-1)//100+1, sheet_sha256=digest,
                            sheet=f"/sheet/{pid}/{digest}.png", **metadata.get(pid, {})))
    if not samples:
        raise ValueError(f"没有在 {folder} 找到 p0001_4x4.png 格式的成品")
    return samples


def page(samples, offline=False):
    config = dict(samples=samples, emotions=list(EMOTIONS.items()), fields=FIELDS, offline=offline)
    data = json.dumps(config, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    text = (HERE / "page.html").read_text("utf-8")
    for name in ("style.css", "csv.js", "app.js"):
        text = text.replace("/*"+name+"*/", (HERE / name).read_text("utf-8"))
    return text.replace("<!--catalog-->", data).encode("utf-8")


def bundle(folder, samples, dest):
    embedded = []
    for r in samples:
        data = (folder / (r["id"] + "_4x4.png")).read_bytes()
        if sha256(data).hexdigest() != r["sheet_sha256"]:
            raise ValueError("成品版本已变化，请重新打包")
        embedded.append(dict(r, sheet="data:image/png;base64," + b64encode(data).decode("ascii")))
    if dest.suffix.lower() != ".html":
        raise ValueError("打包目标需为 .html")
    dest.write_bytes(page(embedded, offline=True))


def safe_text(s):
    # Prefix formula-like free text for spreadsheet users. Also escape a literal prefix.
    return "'" + s if s.startswith("'") or s.lstrip().startswith(("=", "+", "-", "@")) else s


def encode(rows, header=False):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=FIELDS, quoting=csv.QUOTE_ALL)
    if header:
        writer.writeheader()
    for row in rows:
        writer.writerow({k: safe_text(row[k]) for k in FIELDS})
    return buf.getvalue().encode("utf-8-sig" if header else "utf-8")


class Ledger:
    """One visible event per judgment, including imports and deliberate revisions."""
    def __init__(self, folder, samples, path):
        self.path = path
        self.folder = folder
        self.hashes = {s["id"]: s["sheet_sha256"] for s in samples}
        self.lock = threading.Lock()
        path.parent.mkdir(exist_ok=True, parents=True)
        if not path.exists():
            with path.open("xb") as f:
                f.write(encode([], header=True))
        with path.open("r", newline="", encoding="utf-8-sig") as f:
            if next(csv.reader(f), None) != FIELDS:
                raise ValueError(f"{path} 的表头不匹配，已停止写入")

    def snapshot(self):
        with self.lock:
            raw = self.path.read_bytes()
        return dict(revision=sha256(raw).hexdigest(), csv=raw.decode("utf-8-sig"))

    def save(self, body):
        if not isinstance(body, dict) or body.get("source") not in ("manual", "import"):
            raise ValueError("未知标注操作")
        source = body["source"]
        rows = body.get("rows")
        if not isinstance(rows, list) or not rows or len(rows) > 100000:
            raise ValueError("标注数据为空或超出上限")
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        output, images = [], set()
        for r in rows:
            if not isinstance(r, dict) or any(not isinstance(r.get(k), str) for k in
                    ("id", "emotion", "verdict", "sheet_sha256", "reason_tags", "reason_text")):
                raise ValueError("缺少标注字段")
            pid, code, choice = r["id"], r["emotion"], r["verdict"]
            if self.hashes.get(pid) != r["sheet_sha256"] or code not in EMOTIONS:
                raise ValueError("图片版本或表情编号不匹配")
            tags, note = r["reason_tags"].strip(), r["reason_text"].strip()
            if choice not in ("failed", "pass", "unsure") or len(tags) > 1000 or len(note) > 2000:
                raise ValueError("判定或原因格式错误")
            if choice == "failed" and not (tags.strip("| ") or note) and source != "import":
                raise ValueError("请至少选择或填写一条原因")
            if choice != "failed" and (tags or note):
                raise ValueError("仅失败项可填写原因")
            images.add(pid)
            output.append(dict(id=pid, emotion=code, label=EMOTIONS[code], verdict=choice,
                               sheet_sha256=r["sheet_sha256"], reason_tags=tags, reason_text=note,
                               marked_at=stamp, source=source))
        with self.lock:
            raw = self.path.read_bytes()
            if body.get("revision") != sha256(raw).hexdigest():
                raise FileExistsError("记录在其他页面发生变化，请刷新后重新提交")
            for pid in images:
                data = (self.folder / (pid+"_4x4.png")).read_bytes()
                if sha256(data).hexdigest() != self.hashes[pid]:
                    raise ValueError("成品已更新，请重新启动标注页")
            if not raw.endswith((b"\n", b"\r")):
                raise ValueError("CSV 末行不完整，已暂停写入")
            updated = raw + encode(output)
            # Publish a whole import at once. A locked file leaves the previous CSV intact.
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
                temp = Path(tmp.name)
                try:
                    tmp.write(updated)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                except OSError:
                    tmp.close()
                    temp.unlink(missing_ok=True)
                    raise
            try:
                os.replace(temp, self.path)
            finally:
                temp.unlink(missing_ok=True)
        return dict(revision=sha256(updated).hexdigest(), marked_at=stamp)


def make_server(folder, samples, path, port):
    ledger = Ledger(folder, samples, path)
    html = page(samples)
    images = {r["sheet"]: r for r in samples}

    class Handler(BaseHTTPRequestHandler):
        def respond(self, data, status=200, mime="application/json; charset=utf-8"):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "private, max-age=86400" if mime == "image/png" else "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_request(self, write=False):
            host = self.headers.get("Host")
            hosts = [f"{name}:{self.server.server_port}" for name in ("localhost", "127.0.0.1")]
            if host not in hosts or self.headers.get("Origin", "http://"+host) != "http://"+host:
                return self.respond({"error": "仅限本机使用"}, 403)
            uri = urlsplit(self.path).path
            if write:
                if uri != "/api/marks" or self.headers.get_content_type() != "application/json":
                    return self.respond({}, 400)
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 32 * 1024 * 1024:
                    return self.respond({"error": "请求过大或为空"}, 413)
                return self.respond(ledger.save(json.loads(self.rfile.read(size))))
            if uri in ("/", "/index.html"):
                return self.respond(html, mime="text/html; charset=utf-8")
            if uri == "/api/marks":
                return self.respond(ledger.snapshot())
            if uri in images:
                item = images[uri]
                data = (folder / (item["id"]+"_4x4.png")).read_bytes()
                if sha256(data).hexdigest() != item["sheet_sha256"]:
                    return self.respond({}, 409)
                return self.respond(data, mime="image/png")
            self.respond({}, 404)

        def dispatch(self, write):
            try:
                self.handle_request(write)
            except FileExistsError as exc:
                self.respond({"error": str(exc)}, 409)
            except ValueError as exc:
                self.respond({"error": str(exc)}, 400)
            except OSError:
                self.respond({"error": "文件读写失败，请检查权限或关闭正在编辑的 CSV 后重试"}, 500)

        def do_GET(self):
            self.dispatch(False)

        def do_POST(self):
            self.dispatch(True)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--images", type=Path, default=DEFAULT_IMAGES)
    parser.add_argument("--credits", type=Path, default=HERE.parents[1]/"portrait-sticker-qa"/"selected.json")
    parser.add_argument("--port", type=int, default=8793)
    parser.add_argument("--log", type=Path)
    parser.add_argument("--build", type=Path, metavar="HTML")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    folder = args.images.resolve()
    samples = scan(folder, args.credits)
    if args.build:
        bundle(folder, samples, args.build)
        print(args.build, len(samples))
        return
    logfile = args.log or folder / "标注记录.csv"
    if args.open and not args.log and args.port:
        # The desktop launcher may be used while the same local page is running.
        conn = HTTPConnection("127.0.0.1", args.port, timeout=2)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            if response.status == 200 and response.read() == page(samples):
                webbrowser.open(f"http://127.0.0.1:{args.port}/")
                return
        except (HTTPException, OSError):
            pass
        finally:
            conn.close()
    with make_server(folder, samples, logfile, args.port) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(url, logfile, flush=True)
        if args.open:
            webbrowser.open(url)
        server.serve_forever()


if __name__ == "__main__":
    main()
