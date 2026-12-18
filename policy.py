"""Only compatible, scoped lessons and explicit choices reach the critic."""
import hashlib
import json
import re

SCHEMA = """
CREATE TABLE IF NOT EXISTS policies(
 key TEXT PRIMARY KEY, scope TEXT, title TEXT, baseline TEXT, proposal TEXT, why TEXT,
 choice TEXT CHECK(choice IN ('old','new','custom')), revision INTEGER DEFAULT 0, decided INTEGER,
 custom TEXT, CHECK(choice IS NOT 'custom' OR coalesce(length(trim(custom)),0) BETWEEN 1 AND 500));
CREATE TABLE IF NOT EXISTS examples(
 job INTEGER REFERENCES jobs(id), policy TEXT REFERENCES policies(key), PRIMARY KEY(job,policy));
CREATE TABLE IF NOT EXISTS lessons(
 job INTEGER PRIMARY KEY REFERENCES jobs(id), scope TEXT, field TEXT, lesson TEXT);
CREATE TABLE IF NOT EXISTS choices(
 policy TEXT REFERENCES policies(key), revision INTEGER, choice TEXT, at INTEGER DEFAULT (unixepoch()),
 custom TEXT, PRIMARY KEY(policy,revision));
"""


def upgrade(c):
    """Widen the old choice check while retaining references and decision history."""
    if any(row[1]=="custom" for row in c.execute("PRAGMA table_info(policies)")):
        return
    names=("policies","examples","choices")
    for name in names:
        c.execute(f"ALTER TABLE {name} RENAME TO previous_{name}")
    # executescript commits first. Keep the entire migration in the caller's transaction.
    for statement in SCHEMA.split(";"):
        if statement.strip():
            c.execute(statement)
    for name in names:
        columns=",".join(x[1] for x in c.execute(f"PRAGMA table_info(previous_{name})"))
        c.execute(f"INSERT INTO {name}({columns}) SELECT {columns} FROM previous_{name}")
    for name in reversed(names):
        c.execute(f"DROP TABLE previous_{name}")

# User-selected expression criteria, persisted once and editable in the desk.
TOPICS = {
    "outline": ("expressions","外围符号的白边","整体边缘完整，明显破损或影响观感时退回。",
                "逐个检查外围符号，均需完整贴纸白边，允许与主体共边。",
                "星星、问号或爱心单独缺边时，即使主体完整也会退回。"),
    "gaze": ("thinking","思考时的视线","专注正视加清晰思考气泡也可通过。",
             "允许两种思考动作。① 视线斜向上。② 正视、眉头微皱，同时右手托下巴或食指指嘴。第二种允许相应的自然手部动作。","仅正视加气泡不够。思考允许指定手势，其他表情的手部限制不变。"),
    "dots": ("thinking","思考气泡里的点","可辨认的思考气泡或点即可。",
             "有云状思考框时，框内要有黑点。没有云框时允许用气泡。","云框不能留空。气泡无需各自再加黑点。"),
    "pupils": ("frightened","害怕时的瞳孔","以缩小的瞳孔作为惊恐特征之一。",
               "恐惧感清楚时允许正常大小的瞳孔，仍拒绝重复、错位等结构错误。",
               "睁大双眼但瞳孔未缩小的图也可以通过。"),
}


COLOR = ("neutral","特殊色彩与灰白照片","允许轻微色偏，黑白图仅核对看得清的差异。",
         "先保留人物必要特征。特殊彩光、渐变或滤色优先保留原图的有趣配色，允许合理调整。纯灰白照片可以自然上色，不凭空断言真实色值。以合理、有趣、能认出人物为准。",
         "只放宽色彩。发型轮廓、关键穿戴和其他显著特征仍按原规范核对，不能用好看的配色抵消身份变化。")


def matches(kind, text):
    if kind=="neutral":
        return
    if re.search("符号|星星|爱心|感叹号|问号",text) and re.search("贴纸|白边",text):
        yield "outline"
    if kind=="thinking":
        if re.search("斜上|往上瞟|往上看",text):
            yield "gaze"
        if re.search("[3三].{0,4}[4四].{0,6}点",text):
            yield "dots"
    if kind=="frightened" and re.search("不需要.*瞳孔缩小|不用缩瞳|不必缩瞳",text):
        yield "pupils"


def propose(c, job, key, topic):
    c.execute("""INSERT OR IGNORE INTO policies(key,scope,title,baseline,proposal,why)
              VALUES(?,?,?,?,?,?)""",(key,*topic))
    c.execute("INSERT OR IGNORE INTO examples VALUES(?,?)",(job,key))


def bootstrap(c):
    # Explicit user decisions dated 2026-12-15, including clean installs. Later
    # revisions from the workbench always take precedence over these defaults.
    if c.execute("INSERT OR IGNORE INTO settings VALUES('signed_expression_v1','1')").rowcount:
        for key,topic in TOPICS.items():
            c.execute("""INSERT OR IGNORE INTO policies(key,scope,title,baseline,proposal,why)
                         VALUES(?,?,?,?,?,?)""",(key,*topic))
            if c.execute("SELECT 1 FROM policies WHERE key=? AND revision=0",(key,)).fetchone():
                choose(c,key,"new",0)
    if c.execute("INSERT OR IGNORE INTO settings VALUES('signed_color_v1','1')").rowcount:
        c.execute("""INSERT OR IGNORE INTO policies(key,scope,title,baseline,proposal,why)
                     VALUES('color',?,?,?,?,?)""",COLOR)
        if c.execute("SELECT 1 FROM policies WHERE key='color' AND revision=0").fetchone():
            choose(c,"color","new",0)
        for row in c.execute("""SELECT chosen FROM panels WHERE action='accept'
                            AND lesson LIKE '%卷发改齐刘海%' AND lesson LIKE '%彩虹渐变%'"""):
            c.execute("INSERT OR IGNORE INTO examples VALUES(?, 'color')",(row["chosen"],))
        if c.execute("SELECT 1 FROM policies WHERE key='hair-outfit' AND revision=0").fetchone():
            choose(c,"hair-outfit","old",0)
    if not c.execute("INSERT OR IGNORE INTO settings VALUES('policy_v1','1')").rowcount:
        return
    for row in c.execute("""SELECT j.id,j.kind,j.reason,j.decision,p.lesson,
                        json_extract(j.repair,'$.review.lesson') learned FROM jobs j
                        LEFT JOIN panels p ON p.chosen=j.id AND p.action='accept'
                        WHERE (j.decision='reject' OR p.lesson IS NOT NULL)
                        AND NOT EXISTS(SELECT 1 FROM examples WHERE job=j.id)"""):
        kind=row["kind"]
        keys=list(matches(kind,row["reason"]))
        if keys:
            for key in keys:
                propose(c,row["id"],key,TOPICS[key])
            continue
        # Retain compatible past examples. Do not generalize exceptional selections.
        if row["lesson"]:
            if kind=="neutral" and "卷发改齐刘海" in row["lesson"]:
                # A signed color exception does not relax identity or wardrobe.
                continue
            elif kind!="thinking":
                remember(c,row,"relaxed",row["lesson"])
        elif row["learned"] and (kind=="neutral" or re.search("镜片|镜框|双瞳|两个瞳孔|五官异常|不明符号",row["reason"])):
            remember(c,row,"reason",row["learned"])


def rules_changed(c):
    # This flag rolls back with the user's decision. Never publish a failed edit.
    c.execute("""INSERT OR REPLACE INTO settings SELECT 'rules_dirty','1'
                 WHERE EXISTS(SELECT 1 FROM settings WHERE k='rulebook_id')""")


def remember(c,row,field,lesson):
    if c.execute("""SELECT 1 FROM examples JOIN policies ON policy=key WHERE job=?
                    AND (choice IS NULL OR choice!='new' OR scope='neutral')""", (row["id"],)).fetchone():
        return
    c.execute("INSERT OR IGNORE INTO lessons VALUES(?,?,?,?)",(row["id"],row["kind"],field,lesson))
    rules_changed(c)


def learn(c,row,result,field):
    rules_changed(c)
    kind=row["kind"]
    keys=list(matches(kind,row["reason"]))
    delta=result.get("delta") or {}
    for key in keys:
        propose(c,row["id"],key,TOPICS[key])
    level=delta.get("level")
    key=delta.get("topic","")
    if key:
        known=c.execute("SELECT * FROM policies WHERE key=? AND scope IN (?,?)",
                        (key,kind,kind if kind=="neutral" else "expressions")).fetchone()
        if known:
            c.execute("INSERT OR IGNORE INTO examples VALUES(?,?)",(row["id"],key))
            if level=="minor" and known["scope"]=="expressions":
                remember(c,row,field,result["lesson"])
            return
    if level=="major":
        c.execute("DELETE FROM lessons WHERE job=?",(row["id"],))
        title=delta["title"].strip()
        key=hashlib.sha256((kind+"|"+(key or title)).encode()).hexdigest()[:16]
        propose(c,row["id"],key,(kind,title,delta["baseline"],result["lesson"],delta["why"]))
    elif level=="minor" and result["lesson"].strip():
        remember(c,row,field,result["lesson"])


# Do not reimport obsolete symbol constraints from an existing desk. Keep its
# decision history and any unrelated local rules intact.
RETIRED = {
    "787817d117948c1b", "bea62f9af09e8128", "8ba2a6664a1556d4", "af7238ffdaaa6289",
    "596e09c992dd8734", "eebb425636c70f25", "4191f1b7106a9d1c", "c1cd237f3fe67358",
    "1330b8dcb536ffa6", "90b1fcab86c5d3c5", "1450503a2aa79b93", "5284abb51d1ba34d",
    "4be5621427a482a2", "436f7efb20c634b4", "symbol-space", "fear-drops",
    "happy-sparkles", "excited-sparkles", "happy-quantity", "tired-quantity", "confused-quantity",
}


def retired(c):
    # Older desks can have a second factory copy of the tear rule. Do not
    # present it as an active policy or show it to the feedback agent.
    if c.execute("""SELECT 1 FROM policies WHERE key='crying-streams' AND revision=1 AND choice='new'
                  AND EXISTS(SELECT 1 FROM policies WHERE key='tear-base' AND choice IS NOT NULL)""").fetchone():
        return RETIRED | {"crying-streams"}
    return RETIRED


def confirmed(c):
    rows=list(c.execute("""SELECT p.* FROM policies p LEFT JOIN choices h
                          ON p.key=h.policy AND p.revision=h.revision WHERE p.choice IS NOT NULL
                          ORDER BY p.decided,h.rowid,p.key"""))
    hidden=retired(c)
    return [r for r in rows if r["key"] not in hidden]


def current(c,scopes):
    """Resolve overlapping signed clauses without modifying any choice or its history."""
    chosen=[]
    for row in confirmed(c):
        if row["scope"] not in scopes:
            continue
        field={"old":"baseline","new":"proposal","custom":"custom"}[row["choice"]]
        item=dict(row,selected=row[field])
        if row["key"]=="sparkle-tips" and not scopes.intersection({"happy","excited","proud","emotionally_touched"}):
            continue
        if row["scope"]=="crying" and row["title"]=="哭泣允许无散滴" and row["choice"]=="new":
            chosen=[p for p in chosen if not (p["scope"]=="crying" and
                    (p["key"]=="crying-streams" or p["title"]=="哭泣表情散滴数量控制"))]
        chosen.append(item)
    return chosen


def imported(c,key,default):
    row=c.execute("SELECT v FROM settings WHERE k=?",(key,)).fetchone()
    return json.loads(row[0]) if row else default


def observations(c):
    """Keep the order and policy dependencies of lessons, without exporting job IDs."""
    local=[dict(scope=r["scope"],field=r["field"],lesson=r["lesson"],requires=json.loads(r["depends"]))
           for r in c.execute("""SELECT l.*, (SELECT json_group_array(policy) FROM
               (SELECT policy FROM examples WHERE job=l.job ORDER BY policy)) AS depends
               FROM lessons l JOIN jobs j ON l.job=j.id ORDER BY j.decided DESC,j.id DESC""")]
    enabled={r[0] for r in c.execute("SELECT key FROM policies WHERE choice='new'")} - retired(c)
    seen=set()
    anchors=0
    for row in local+imported(c,"rulebook_lessons",[]):
        token=(row["scope"],row["field"],row["lesson"])
        if token in seen or not enabled.issuperset(row["requires"]):
            continue
        if row["scope"]=="neutral":
            if anchors>=12:
                continue
            anchors+=1
        seen.add(token)
        yield row


def effective(c,neutral,kinds):
    scopes={"neutral"} if neutral else (set(kinds)-{"neutral"})|{"expressions"}
    notes=[dict(kind=r["scope"],selected=r["selected"]) for r in current(c,scopes)]
    for row in observations(c):
        if row["scope"] in scopes:
            notes.append({"kind":row["scope"],row["field"]:row["lesson"]})
    return notes


def topics(c,kind):
    hidden=retired(c)
    return [dict(r) for r in c.execute("""SELECT key,title,CASE WHEN choice='custom' THEN custom
             ELSE proposal END proposal,choice FROM policies WHERE scope=? OR
             (scope='expressions' AND ?!='neutral')""",(kind,kind)) if r["key"] not in hidden]


def list_all(c):
    hidden=retired(c)
    data=[]
    for row in c.execute("SELECT * FROM policies ORDER BY choice IS NOT NULL,decided DESC,key"):
        if row["key"] in hidden:
            continue
        examples=[dict(e) for e in c.execute("""SELECT id,pid,kind,rev FROM examples JOIN jobs ON job=id
                  WHERE policy=? ORDER BY decided DESC,id DESC""",(row["key"],))]
        data.append(dict(row,total=len(examples),examples=examples[:4]))
    return data


def choose(c,key,choice,revision,custom=None):
    if choice not in ("old","new","custom") or not isinstance(key,str) or type(revision)!=int:
        raise ValueError("策略选项无效")
    if choice=="custom":
        if not isinstance(custom,str) or not 1<=len(custom.strip())<=500 or "\x00" in custom:
            raise ValueError("请填写 1–500 字的自定义评审规则")
        custom=custom.strip()
    else:
        custom=None
    if not c.execute("""UPDATE policies SET choice=?,custom=coalesce(?,custom),revision=revision+1,
                      decided=unixepoch() WHERE key=? AND revision=?""",(choice,custom,key,revision)).rowcount:
        raise ValueError("策略已更新，请刷新后再选")
    c.execute("INSERT INTO choices(policy,revision,choice,custom) VALUES(?,?,?,?)",
              (key,revision+1,choice,custom))
    rules_changed(c)
