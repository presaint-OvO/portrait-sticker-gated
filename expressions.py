"""Compile one expression's current visual checks and its local rendering instructions."""
import hashlib
import json
import re

import policy

# Signed corrections. Revision 1 is only installed once, never over a later choice.
MOUTH = "嘴形短小自然，明显过宽、折线扭结或异常红唇退回。不按单眼宽度硬切。"
TEARS = "主泪水从眼睛流下。可在泪柱下方点缀散泪，位置错误或明显杂乱退回。"
SIGNED = {
    "crying-streams": ("crying","主泪珠和散滴","核对眼泪的起点与镜片遮挡。",TEARS,"保留主泪珠，减少四处飞溅的散滴。"),
    **{k+"-width": (k,"嘴宽与嘴形","能辨认情绪，嘴部结构完整。",MOUTH,"宽大、扭曲的嘴即使情绪清楚也会影响观感。")
       for k in ("crying","confused")},
}

# A reason can activate several inspection points immediately. Do not turn a raw
# comment, user-specific detail or proposed major delta into an acceptance rule.
WATCH = {
    "glasses": ("镜片|眼镜|墨镜|镜框","分别检查左右镜框、下缘、颜色与遮挡，透明镜片也不能无故变黑。"),
    "color": ("瞳色|瞳孔|眼睛.*变色","比对瞳色，区分高光与多出的瞳孔。"),
    "mouth": ("嘴|唇|口水","核对嘴宽、嘴角、唇色和线条，排查扭结或多余液滴。"),
    "outline": ("白边|轮廓|贴纸|边缘","逐个查看外围符号及主体底边是否破损，有无完整白边。"),
    "symbol": ("问号|感叹号|星星|星芒|符号|字母|爱心|思绪团|气泡|云型|云朵","核对外围符号的缺笔、离散小点、位置和形态。"),
    "tear": ("眼泪|泪滴|泪柱|泪珠|泪痕|泪水","核对每眼泪水起点、镜片前后、主泪珠和散滴分布。"),
    "gaze": ("斜上|视线|眼型|半眼|眼球|眼睛","核对双眼结构、视线和上下眼缘，保留自然遮挡。"),
    "identity": ("服饰|衣服|发型|饰品|人物变样","对照锚点检查人物和穿戴。"),
}
DETAILS = {
    "confused":"问号须有完整弯钩和下方点。检查嘴线两端是否多出折返褶皱。双眉对称本身不是错误。",
    "tired":"逐眼看闭眼线下是否自然衔接肤色，排查没有瞳孔的整块白色月牙，区分镜片反光。Z 不应带下方的点。",
    "thinking":"分开检查主云框、内部黑点和连接泡。核对位置与白边、两眼视线与手势。",
    "crying":"主泪珠左右分别核对。区分泪柱末端和独立散滴，检查眉额、镜片、脸颊遮挡关系。",
    "excited":"核对外围星芒的尖角形状。眼内单独区分高光和具象星星。保留瞳色和墨镜滤色。",
    "proud":"区分外围闪星和眼内高光，确认眼睛结构。",
    "frightened":"分别写明眉心、睁眼、嘴角与开合，外围笔画方向、形状和填色。眼泪可有可无。",
    "kissing":"检查爱心位置，避免鼻嘴粘连。",
    "upset":"核对上缘平直的圆眼、虹膜、短小嘴线与头旁符号。线团只检查位置和白边。",
    "angry":"写明怒气符号方位、颜色及构图是否协调，检查瞳孔、眼下白线和咬牙结构。",
    "surprised":"检查感叹号的点、其他无意义符号和镜片。",
    "emotionally_touched":"泪珠挂在眼角，检查是否流成哭泣的泪柱，保持温柔微笑。透明镜片也要逐侧看下镜框，泪水被不透明框线遮挡，蓝色泪珠不能压在镜框上。",
    "happy":"核对外围星星形状，弧形笑眼和开口笑与兴奋区分。",
    "shy":"检查腮红与含蓄微笑，避免误读成难过。",
    "loving":"检查眨眼、甜笑和爱心，区分原有配饰与新增杂物。",
}


def history(c,kind):
    return list(c.execute("""SELECT id,reason FROM jobs WHERE kind=? AND decision='reject'
                           ORDER BY decided DESC,id DESC""",(kind,)))


def concerns(kind,reason):
    result=[key for key,(pattern,_) in WATCH.items() if re.search(pattern,reason)]
    if kind=="crying" and "tear" in result:
        result.append("crying-streams")
    if kind+"-width" in SIGNED and "mouth" in result:
        result.append(kind+"-width")
    return result


def install(c):
    if not c.execute("INSERT OR IGNORE INTO settings VALUES('expression_checks_v1','1')").rowcount:
        return
    for key,topic in SIGNED.items():
        prior=c.execute("""SELECT key FROM policies WHERE scope=? AND
                       (key=? OR (?='crying-streams' AND key='tear-base'))""",
                       (topic[0],key,key)).fetchone()
        if not prior:
            c.execute("""INSERT INTO policies(key,scope,title,baseline,proposal,why)
                         VALUES(?,?,?,?,?,?)""",(key,*topic))
            policy.choose(c,key,"new",0)
        for row in history(c,topic[0]):
            if key in concerns(topic[0],row["reason"]):
                c.execute("INSERT OR IGNORE INTO examples VALUES(?,?)",(row["id"],prior[0] if prior else key))
    return True


def selections(c,kind):
    return {r["key"]:r for r in policy.current(c,{"expressions",kind})}


def enabled(rules,key):
    return key in rules and rules[key]["choice"]=="new"


def selected_title(rules,name):
    return any(r["title"]==name and r["choice"]=="new" for r in rules.values())


def watch_topics(c,kind,rows):
    seen={}
    for r in rows:
        for topic in concerns(kind,r["reason"]):
            if topic in WATCH:
                seen.setdefault(topic,[]).append(r["id"])
    for topic in policy.imported(c,"rulebook_watch",{}).get(kind,[]):
        seen.setdefault(topic,[])
    return seen


def profile(c,kind):
    rows=history(c,kind)
    seen=watch_topics(c,kind,rows)
    checks=[hint for key,(_,hint) in WATCH.items() if key in seen]
    active=policy.effective(c,False,[kind])
    plan=dict(kind=kind,inspect=DETAILS[kind],focus=checks,limits=None,active=active)
    stamp=hashlib.sha256(json.dumps(plan,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:12]
    return dict(plan=plan,stamp=stamp,returns=len(rows),examples={k:v[:3] for k,v in seen.items() if v})


def prepare(c,r,base):
    """Adapt only not-yet-submitted jobs. Never edit shared templates, photos or anchors."""
    kind=r["kind"]
    rules=selections(c,kind)
    if not rules:
        return r["prompt"]
    prompt=r["prompt"]
    _,_,body=base.partition(". ")
    action,_,tail=body.partition("Keep the precise")
    new=None
    if kind=="crying" and (enabled(rules,"tear-base") or "crying-streams" in rules):
        new=("Worried raised brows, sad eyes, a small natural wavy frown. One clear blue tear stream "
             "from each lower eyelid, behind any glasses. Keep the forehead and the space around the head clean. "
             "Keep the two streams simple and uncluttered.")
    elif kind=="angry" and enabled(rules,"anger-upper-right"):
        new="Sharp inward eyebrows, visible pupils and clenched cartoon teeth. A single tiny red anger burst with a yellow center in empty space at the upper right of the portrait."
    elif kind=="frightened" and enabled(rules,"fear-rays"):
        new="Scared wide eyes, original iris color, inner brows raised, small open downturned mouth. A single blue tear below one outer eye corner on the cheek. Two short hollow emphasis rays fan out on each side, black edges with white centers and tips pointing towards the face."
    elif kind=="frightened" and enabled(rules,"pupils"):
        new="Frightened, wide worried eyes with the original iris color, raised eyebrows, tense small open mouth. One blue sweat drop and short trembling lines beside the head."
    elif kind=="excited" and enabled(rules,"sparkle-tips"):
        new="Excited wide sparkling eyes with the original iris color and bright catchlights, raised eyebrows, enthusiastic open grin. Two soft yellow four-point sparkles beside the head."
    elif kind=="emotionally_touched" and selected_title(rules,"感动泪滴限于眼角"):
        new="Soft watery eyes with a tiny glistening tear resting at the corner of the eye, dry cheeks, tender smile and a tiny heart. Any glasses rims remain continuous in front of the tears."
    elif kind=="confused" and enabled(rules,"confused-width"):
        new="Puzzled eyes, a slight brow quirk and a tiny natural unsure mouth with smooth corners. Two distinct black question marks beside the head, each with a curved hook and its own dot."
    elif kind=="tired" and enabled(rules,"outline"):
        new="Sleepy fully closed eyelids with uninterrupted skin tone directly beneath the lashes, relaxed eyebrows and small tired mouth. Three simple black Z letters without dots beside the head."
    elif kind=="happy" and enabled(rules,"outline"):
        new="Upward arc-shaped smiling eyes and a big joyful open grin with a red tongue. Two small yellow four-point sparkles beside the face."
    elif kind=="proud" and enabled(rules,"sparkle-tips"):
        new="Confident slight squint, raised eyebrows and a small self-satisfied smirk. Two small soft yellow four-point sparkles beside the head."
    elif kind=="thinking" and enabled(rules,"gaze") and enabled(rules,"dots"):
        new="Focused gently furrowed brows and a small thoughtful mouth. Both eyes glance diagonally upward together. A single cloud-shaped thought bubble contains three clear black dots."
        if enabled(rules,"symbol-scale"):
            new="Gently knit brows, small thoughtful mouth. Both eyes glance diagonally upward together. Three separate tiny hollow circles in a rising trail in the white space above the right temple."
        prompt=prompt.replace("direct gaze when the eyes are open, ","")
    elif kind=="upset" and (enabled(rules,"knot-shape") or selected_title(rules,"烦躁符号改为缠绕思绪团")):
        # The old first sentence is also present after an action replacement.
        prompt=prompt.replace("one isolated squiggle","one small tangled thought doodle")
        knot="ONE small black thought doodle beside the head: a single line loosely tangled in two open crossing loops with plenty of white space inside. It has a complete white sticker outline."
        new=action.split("Place ONE isolated")[0]+knot+" Keep the rest of the background clear and the cheeks dry."
    if new and action and tail and action in prompt:
        prompt=prompt.replace(action,new.strip()+" ",1)
    if enabled(rules,"outline") and "white sticker border around each" not in prompt:
        prompt+=" Keep a complete white sticker border around each floating symbol."
    if kind in ("happy","excited","proud","emotionally_touched") and enabled(rules,"sparkle-tips"):
        prompt=re.sub(r"\bdiamond(?:[- ]shaped)? (?=(?:four[- ]point|sparkle|star|glint|twinkle))",
                      "flat four-tipped ",prompt,flags=re.I)
        if re.search(r"\b(?:stars?|sparkles?|glints?|twinkles?)\b",prompt,re.I) and "uninterrupted yellow fill" not in prompt:
            prompt+=" Each ✦ is flat with four concave sides and uninterrupted yellow fill. Dark ink only on its outer contour."
    if (re.search(r"glasses|spectacles|eyewear",dict(r).get("appearance") or "",re.I)
            and "glasses" in watch_topics(c,kind,history(c,kind))
            and "Keep the lens tint" not in prompt):
        prompt+=" Keep the lens tint and both lower rims intact if glasses are present."
    return prompt
