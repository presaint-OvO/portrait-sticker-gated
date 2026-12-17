"""Portable review rules. No photos, example IDs, raw rejections or task history."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

import expressions
import judge
import policy

ROOT = Path(__file__).resolve().parent
RULES = ROOT / "rules"
COLUMNS = ("key","scope","title","baseline","proposal","why","choice","revision","decided","custom")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def record(row):
    return {k: (None if k=="custom" and row["choice"]!="custom" else row[k]) for k in COLUMNS}


def snapshot(c):
    rows = [record(r) for r in policy.confirmed(c)]
    neutral = policy.effective(c,True,[])
    data = {"global.json":dict(format=1, policies=rows, neutral=neutral, stamp=digest(neutral)[:12]),
            "learned.json":list(policy.observations(c))}
    for kind in expressions.DETAILS:
        profile = expressions.profile(c,kind)
        checks = profile["plan"]["focus"]
        watch = [key for key,(_,hint) in expressions.WATCH.items() if hint in checks]
        data[f"emotions/{kind}.json"] = dict(kind=kind, watch=watch, stamp=profile["stamp"], plan=profile["plan"])
    # Include the shared critic instructions, not just the mutable database clauses.
    plans = {k:data[f"emotions/{k}.json"]["plan"] for k in expressions.DETAILS}
    spec = "\n".join([judge.instructions(True,neutral),judge.instructions(False,[]),judge.AUDIT,
                      json.dumps(plans,ensure_ascii=False,sort_keys=True)])
    data["global.json"]["review_digest"] = hashlib.sha256(spec.encode()).hexdigest()
    return data


def changelog(data):
    lines = ["# 已确认的评审策略", "",
             "按最近确认时间排列。表情目录中的 plan 是合并后的执行规则，历史选择可能已被后续规则替代。",
             "原始意见、图片和逐次改选历史留在本机。跨版本变化可查看 Git 历史。", "",
             "| 确认日期 | 适用范围 | 策略 | 最近选择 | 修订 |", "|---|---|---|---|---|"]
    labels = {"new":"采用新规则","old":"沿用原规则","custom":"自定义"}
    for r in reversed(data["global.json"]["policies"]):
        day = datetime.fromtimestamp(r["decided"],timezone(timedelta(hours=8))).date()
        title = " ".join(r["title"].split()).replace("|",r"\|")
        lines.append(f"| {day} | {r['scope']} | {title} | {labels[r['choice']]} | {r['revision']} |")
    return "\n".join(lines)+"\n"


def write(directory, data):
    """Write changed files only. Publish the checksum last so a torn set cannot load."""
    documents = dict(data)
    manifest = dict(documents.pop("global.json"), checksum=digest(data))
    documents["global.json"] = manifest
    files = {"changelog.md":changelog(data)}
    files.update({k:json.dumps(v,ensure_ascii=False,indent=2)+"\n" for k,v in documents.items()})
    for name,content in files.items():
        path = directory/name
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.read_text("utf-8")==content:
            continue
        with NamedTemporaryFile(dir=path.parent,delete=False) as out:
            out.write(content.encode())
        try:
            Path(out.name).replace(path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def read(directory):
    names = ["global.json","learned.json",*(f"emotions/{k}.json" for k in expressions.DETAILS)]
    data = {k:json.loads((directory/k).read_text("utf-8")) for k in names}
    manifest = data["global.json"]
    check = manifest.pop("checksum",None)
    if manifest.get("format")!=1 or digest(data)!=check:
        raise ValueError("评审规则文件不完整或版本不一致，请检查 rules 目录")
    return data


def remember_version(c,data):
    origin = {r["key"]:digest(r) for r in data["global.json"]["policies"]}
    c.executemany("INSERT OR REPLACE INTO settings VALUES(?,?)",
                  [("rulebook_id",digest(data)),("rulebook_origin",json.dumps(origin))])


def install(c,data):
    """Merge confirmed rules into a fresh or updated checkout, keeping local choices."""
    last = c.execute("SELECT v FROM settings WHERE k='rulebook_id'").fetchone()
    if last and last[0]==digest(data):
        return
    previous = policy.imported(c,"rulebook_origin",{})
    defaults = {*policy.TOPICS,*expressions.SIGNED,"color","irritation"}
    for r in data["global.json"]["policies"]:
        key = r["key"]
        current = c.execute("SELECT * FROM policies WHERE key=?",(key,)).fetchone()
        if current:
            local = record(current)
            if local==r:
                continue
            # A legacy install can have newer timestamps on the old factory defaults.
            factory = not last and key in defaults and local["revision"]==1 and local["choice"]=="new"
            if not factory and previous.get(key)!=digest(local):
                logging.warning("Preserving local rule override: %s",key)
                continue
            if local["revision"]>r["revision"]:
                continue
            if local["revision"]==r["revision"] and (local["choice"],local["custom"])!=(r["choice"],r["custom"]):
                logging.warning("Conflicting rule revision, keeping local setting: %s",key)
                continue
        c.execute("""INSERT INTO policies(key,scope,title,baseline,proposal,why,choice,revision,decided,custom)
                  VALUES(:key,:scope,:title,:baseline,:proposal,:why,:choice,:revision,:decided,:custom)
                  ON CONFLICT(key) DO UPDATE SET scope=:scope,title=:title,baseline=:baseline,
                  proposal=:proposal,why=:why,choice=:choice,revision=:revision,decided=:decided,
                  custom=coalesce(:custom,policies.custom)""",r)
        c.execute("""INSERT OR IGNORE INTO choices(policy,revision,choice,at,custom)
                  VALUES(:key,:revision,:choice,:decided,:custom)""",r)
    watch = {k:data[f"emotions/{k}.json"]["watch"] for k in expressions.DETAILS}
    c.executemany("INSERT OR REPLACE INTO settings VALUES(?,?)",
                  [("rulebook_lessons",json.dumps(data["learned.json"],ensure_ascii=False)),
                   ("rulebook_watch",json.dumps(watch))])
    remember_version(c,data)


def publish_if_dirty(c,directory):
    if not c.execute("SELECT 1 FROM settings WHERE k='rules_dirty' AND v='1'").fetchone():
        return
    # Serialise desk and worker publications after their decision commits.
    try:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("DELETE FROM settings WHERE k='rules_dirty' AND v='1'").rowcount:
            version = c.execute("SELECT v FROM settings WHERE k='rulebook_id'").fetchone()[0]
            if digest(read(directory))!=version:
                raise ValueError("磁盘规则已更新，重启验收台后再同步")
            data = snapshot(c)
            if digest(data)!=version:
                verify(data)
                write(directory,data)
                remember_version(c,data)
        c.commit()
    except Exception:
        if c.in_transaction:
            # Avoid retrying on each worker heartbeat. The next decision retries.
            c.execute("INSERT OR REPLACE INTO settings VALUES('rules_dirty','retry')")
            c.commit()
        logging.exception("验收已保存，规则文件尚未同步。可运行 python rulebook.py export 重试")


def verify(data):
    """Recreate a blank desk in RAM. Compare the inputs the critic actually consumes."""
    from store import SCHEMA, EMOTIONS
    import focus
    import upgrades
    if set(EMOTIONS)!=set(expressions.DETAILS):
        raise ValueError("表情清单与检查项不一致")
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    try:
        c.executescript(SCHEMA+policy.SCHEMA+focus.SCHEMA)
        install(c,data)
        upgrades.migrate_upset(c,EMOTIONS["upset"]["prompt"])
        upgrades.refine_upset(c,EMOTIONS["upset"]["prompt"])
        policy.bootstrap(c)
        expressions.install(c)
        check_profiles(data,snapshot(c))
    finally:
        c.close()


def check_profiles(expected,actual):
    if expected["global.json"]["neutral"]!=actual["global.json"]["neutral"]:
        raise ValueError("锚点评审内容不一致")
    for k in expressions.DETAILS:
        name = f"emotions/{k}.json"
        if expected[name]!=actual[name]:
            raise ValueError("表情评审内容不一致 "+k)
    if expected["global.json"]["review_digest"]!=actual["global.json"]["review_digest"]:
        raise ValueError("评审指令与规则版本不一致")


def local_snapshot(db):
    with sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True) as c:
        c.row_factory = sqlite3.Row
        c.execute("BEGIN")
        return snapshot(c)


def main():
    parser = argparse.ArgumentParser(description="离线导出或核对已确认的评审规则，不启动工作台")
    parser.add_argument("action",choices=("export","check","compare"))
    parser.add_argument("--db",type=Path,default=ROOT/".local"/"desk.sqlite3")
    args = parser.parse_args()
    if args.action=="export":
        data = local_snapshot(args.db)
        verify(data)
        write(RULES,data)
    data = read(RULES)
    verify(data)
    if args.action!="check":
        check_profiles(data,local_snapshot(args.db))
    print(f"锚点和 {len(expressions.DETAILS)} 种表情的评审规则校验通过  {digest(data)[:12]}")


if __name__=="__main__":
    main()
