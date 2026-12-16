"""Opt-in, finite repair of unsigned expressions in a previous closed batch."""
import re

import focus
import policy
from store import EMOTIONS, pack, repair_prompt, sha

# Each entry has an explicit human decision. Keep the original choice history.
RULES={
    "symbol-space":("expressions","图案大小与间距","按各表情原有大小与连接泡例外处理。",
        "外围每个图案最大跨度不大于单眼虹膜直径，不压人物（包括头发）或其他图案。思考主云框同样受限，小泡比框更小，无框也要小于虹膜。连接泡逐个有白边，不再允许压在头发上。单纯共白边可接受。",
        "避免图案过大、重叠，闭眼时参照锚点。"),
    "anger-upper-right":("angry","怒气符号数量及位置","1–2 个，大小可变。",
        "正好一个红黄怒气符号，在画面头像右上方空白处，不大于虹膜，不能遮挡人物。不要头后爆炸背景。保留可见瞳孔。",
        "固定数量、颜色和方位，核对人物轮廓。"),
    "touched-four":("emotionally_touched","感动外围符号数量","爱心与星芒合计 1–3 个，沿用旧特例。",
        "爱心和星芒合计 1–3 个常规，4 个也可但必须小巧、分开且白边完整，超过 4 个退回。泪光限眼角，保留原瞳色和温柔微笑。",
        "选回的四符号版本符合要求，不能仅因第四个小符号拦截。"),
    "fear-rays":("frightened","害怕的眉眼、蓝泪与放射线","眼角挂泪，头像两侧画空心水滴。",
        "紧张害怕。眉心抬高、眉尾下落，双眼睁大，保留瞳色，允许正常瞳孔。嘴角向下、短弧微张，不是咬牙或惊讶圆口。眼外角下方至上颊合计 1–2 颗独立小蓝泪，可与下眼睑分开，不画泪柱。两侧靠近太阳穴或耳侧，首选每侧约两笔、尖端向脸、外宽内窄、黑边白芯的短放射线。也接受黑色细颤线或实心短放射笔画。不能以竖直空心水滴、成排蓝水珠代替。保留白边、尺寸与无遮挡要求。",
        "主样是双侧空心短线和一滴蓝泪。带颤线或实心短线的两张签收图也是正例。区分脸上泪珠和脸外动势线。"),
    "sparkle-tips":("expressions","菱形闪星与眼内高光","闪星表意清楚即可。",
        "开心、得意、兴奋、感动的外围闪星逐颗核对。扁平黄色四尖闪星 ✦，四边内凹，深色线只描外缘。内部允许浅黄色明暗变化。内部任何黑色线条、分割线、立体宝石切面、直边菱形或五角星都退回。证据写明内部有无黑线。兴奋眼内仅自然高光，不画具象星星，保留虹膜底色。",
        "对照每颗星的尖角和眼内形状，怒气符号不套用此条。"),
    "knot-shape":("upset","烦躁符号的形状","一条线疏松交叉缠绕。",
        "一个疏松、不对称的烦躁线团，应有自然交叉和留白，不要看成数字 8。","避免两圈等大的数字形状。"),
    "tear-base":("crying","散泪相对位置","不超过三滴且在泪柱下方。",
        "每眼一条主泪柱，允许 0–3 滴散滴，必须在泪柱正下方。两侧飞溅或明显杂乱退回。可见的瞳孔和原虹膜颜色不能消失。",
        "先看左右主泪柱，再逐颗检查散滴。"),
    "kiss-small":("kissing","飞吻嘴唇比例","噘嘴可辨认。","嘴唇小巧自然，明显放大、挤占鼻嘴间隙时退回。","核对嘴形与面部比例。"),
    "lens-coverage":("expressions","双侧镜片与镜框","保留眼镜外形。",
        "先独立核对镜框主色，黑框整体变棕退回。再逐侧核对镜片下缘滤色是否连续，镜片不可部分消失，镜框不能被泪水、符号截断。允许局部自然反光。","符号和表情不应改变眼镜颜色或结构。"),
    "symbol-scale":("expressions","符号接近虹膜时的尺寸容差","单个图案最大跨度不得超过虹膜。",
        "各类外围符号以单眼虹膜直径为目标。接近或稍大、没有抢脸且无遮挡可过，明显过大仍退回。逐个比较图案本身，不计白边。任何图案都不能压人物或互相遮挡。思考主云框同样比较，小泡要更小，逐个有白边。允许纯白边共边。",
        "多次选回稍大但不抢脸的版本。不要单凭略大就退回，仍核对显著超大和遮挡。"),
    "happy-sparkles":("happy","开心闪星数量与四星例外","目标 2–3 颗，1 颗清楚可过，超过 3 颗退回。",
        "开心以 2–3 颗为目标，1 颗且表意清楚仍可过。4 颗须全部小巧、分开且白边完整。5 颗及以上退回。",
        "允许紧凑清晰的四星版本，不能把例外套给得意。"),
    "excited-sparkles":("excited","兴奋闪星数量与四星例外","外围闪星限 2–3 颗。",
        "兴奋以 2–3 颗为目标。4 颗须全部小巧、分开且白边完整。少于 2 颗或超过 4 颗退回，眼内高光不计。",
        "允许四枚小巧的独立闪星，仍须检查眼内有无具象星形。"),
}
MATCH={
    "symbol-space":"虹膜大|符号.*遮挡|不.*遮挡人物|小气泡",
    "anger-upper-right":"怒气|符号|爆炸","touched-four":"星芒|爱心|符号",
    "fear-rays":"放射|颤线|实心短线","sparkle-tips":"五角星|菱形|具体的星星",
    "knot-shape":"符号|线团|思绪团","tear-base":"泪珠|泪滴|主泪柱",
    "kiss-small":"嘴唇","lens-coverage":"眼镜|镜片|镜框",
    "symbol-scale":"虹膜大|符号.*大小","happy-sparkles":"四颗|4颗","excited-sparkles":"四颗|4颗",
}


def install(c):
    for key,topic in RULES.items():
        if c.execute("""INSERT OR IGNORE INTO policies(key,scope,title,baseline,proposal,why)
                      VALUES(?,?,?,?,?,?)""",(key,*topic)).rowcount:
            policy.choose(c,key,"new",0)
        for j in c.execute("SELECT id,kind,reason FROM focus_jobs WHERE decision='reject'"):
            if topic[0] in (j["kind"],"expressions") and re.search(MATCH[key],j["reason"]):
                c.execute("INSERT OR IGNORE INTO examples VALUES(?,?)",(j["id"],key))
    c.execute("""INSERT OR IGNORE INTO examples SELECT chosen,'touched-four' FROM signed_latest
               JOIN panels ON panels.head=signed_latest.id WHERE kind='emotionally_touched'
               AND action='accept' AND json_extract((SELECT verdict FROM jobs WHERE id=chosen),'$.checks.count')=4""")


SPARKS=" Only in the upper right blank margin add a pair of tiny flat yellow four-point light sparkles ✦, spaced apart. Concave sides, uninterrupted yellow fill, thin dark outer contour. Keep the left background blank."
ACTIONS={
    "upset":"Irritated, brows drawn together. Horizontal upper lids cut across round irises filled to the bottom. Tiny wavy mouth, dry eyes. One small asymmetric frustration scribble at the upper left, a loose black pen line crossing itself irregularly with open spaces.",
    "angry":"Glare with visible pupils and sharply lowered inner eyebrows. Clench small cartoon teeth. Draw exactly one tiny red comic anger burst with a yellow center in the white space to the upper right of the head.",
    "crying":"Sobbing with arched worried eyebrows, visible colored irises and pupils, tiny wavy frown. Exactly one clean blue tear stream per cheek from the lower eyelids. Smooth rounded ends. All surrounding space is pure empty white.",
    "emotionally_touched":"Moved and grateful. Gentle raised inner eyebrows, tender smile. Tiny moist highlights nestled inside the outer eye corners. Completely dry skin below the eyes. One tiny pink heart beside the head.",
    "proud":"Confident raised brows, slightly narrowed eyes and a small asymmetric self-satisfied smirk."+SPARKS,
    "happy":"Joyful, closed upward crescent smiling eyes, wide open laugh and red tongue."+SPARKS,
    "excited":"Excited, wide open joyful eyes, raised eyebrows, enthusiastic open grin. Original colored irises with tiny round white point reflections only."+SPARKS,
    "thinking":"Keep the face centered. Move both irises to the upper right corners, looking diagonally up with white visible below. Softly knit brows, short thoughtful mouth. Three separate miniature hollow circles ascending in the white margin to the upper right.",
    "tired":"Drowsy, fully closed lids with normal skin below the lashes, relaxed brows, tiny weary mouth. Only two miniature black capital Z letters well apart above one temple.",
    "frightened":"Scared, wide staring eyes with original iris color, eyebrows high at the center and low at the temples, a small slightly open downturned mouth. A single tiny blue tear on one cheek just below the outer eye corner. Two short black outlined white emphasis rays on each side of the head at ear level, tapering inward towards the face and fanning outward.",
    "kissing":"Close both eyes gently and purse the lips in a tiny soft pink kiss. Leave space below the nose. One tiny pink heart floats in white space beyond the right cheek.",
}


def begin(store,people,notes=None):
    """Read decisions and freeze the allowlist in the same write transaction."""
    notes=notes or {}
    if not people or len(set(people))!=len(people):
        raise ValueError("人物名单为空或重复")
    with store.connect() as c:
        if (focus.mode(c)!="done" or c.execute("SELECT 1 FROM followup_items").fetchone()
                or c.execute("SELECT 1 FROM settings WHERE k='heartbeat'").fetchone()
                or not c.execute("SELECT 1 FROM settings WHERE k='paused' AND v='1'").fetchone()
                or c.execute("SELECT 1 FROM jobs WHERE state IN ('rendering','reviewing')").fetchone()):
            raise ValueError("仅可在上轮停止、全局暂停、后台已退出时启动")
        install(c)
        for pid in people:
            rows=list(c.execute("SELECT * FROM signed_latest WHERE pid=?",(pid,)))
            if {j["kind"] for j in rows}!=set(EMOTIONS) or len({j["parent"] for j in rows})!=1:
                raise ValueError("上轮明细不完整 "+pid)
            person=c.execute("SELECT * FROM people WHERE pid=?",(pid,)).fetchone()
            if sha(store.photo(pid))!=person["photo_digest"] or sha(store.source(pid))!=person["digest"]:
                raise ValueError("输入图变化 "+pid)
            store.parent(rows[0])
            for j in rows:
                kind=j["kind"]
                first=None
                if j["signed_id"]:
                    chosen=c.execute("""SELECT * FROM jobs WHERE id=? AND pid=? AND kind=? AND parent=?
                           AND state='approved' AND decision='accept'""",(j["signed_id"],pid,kind,j["parent"])).fetchone()
                    if not chosen or sha(store.image(chosen))!=chosen["digest"]:
                        raise ValueError("签收图变化 "+pid+"/"+kind)
                else:
                    if j["decision"]!="reject" and j["state"]!="panel":
                        raise ValueError("未确认退回，不能替换 "+pid+"/"+kind)
                    if sha(store.image(j))!=j["digest"]:
                        raise ValueError("退回图变化 "+pid+"/"+kind)
                    action=ACTIONS[kind]+" "+notes.get(pid,{}).get(kind,notes.get(pid,{}).get("*",""))
                    fix="REPLACE: "+action.strip()
                    prompt=repair_prompt(kind,fix,kind=="thinking")
                    if kind=="upset":
                        prompt="Edit this chibi sticker. "+prompt.partition(". ")[2]
                    if j["decision"]=="reject":
                        feedback=dict(lesson=j["reason"],evidence="按人工退回意见调整本张图。"+j["reason"],fix=fix)
                        c.execute("UPDATE jobs SET state='rejected',repair=? WHERE id=?",
                                  (pack(dict(review=feedback,version="E10")),j["id"]))
                        c.execute("UPDATE panels SET lesson=?,analysis=? WHERE head=? AND action='redirect'",
                                  (feedback["lesson"],feedback["evidence"],j["id"]))
                    else:
                        c.execute("UPDATE jobs SET state='archived' WHERE id=?",(j["id"],))
                    first=c.execute("""INSERT INTO jobs(pid,kind,parent,rev,prompt,state)
                                     VALUES(?,?,?,?,?,'queued')""",(pid,kind,j["parent"],j["rev"]+1,prompt)).lastrowid
                c.execute("INSERT INTO followup_items VALUES(?,?,?,?)",(pid,kind,j["id"],first))
        c.execute("UPDATE settings SET v='running' WHERE k='focus'")
        return focus.progress(c)
