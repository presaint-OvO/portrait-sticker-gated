"""Compile one expression's current visual checks and its local rendering instructions."""
import hashlib
import json
import re

import policy

# Signed corrections. Revision 1 is only installed once, never over a later choice.
MOUTH = "嘴形短小自然，明显过宽、折线扭结或异常红唇退回。不按单眼宽度硬切。"
TEARS = "每眼一条主泪珠。可在泪柱下方点缀 2–3 滴散泪，不能多于 3 滴，位置错误或明显杂乱退回。"
QUANTITY = "目标 2–3 个，只有 1 个且表意清楚可通过，超过 3 个退回。"
SIGNED = {
    "crying-streams": ("crying","主泪珠和散滴","核对眼泪的起点与镜片遮挡。",TEARS,"保留主泪珠，减少四处飞溅的散滴。"),
    **{k+"-width": (k,"嘴宽与嘴形","能辨认情绪，嘴部结构完整。",MOUTH,"宽大、扭曲的嘴即使情绪清楚也会影响观感。")
       for k in ("crying","confused")},
    **{k+"-quantity": (k,name+"数量","表意清楚时允许少量增减。",name+"数量"+QUANTITY,
                       "按整张图统计外围符号，避免堆叠。")
       for k,name in {"confused":"问号","tired":"Z 字","happy":"星星"}.items()},
}

# A reason can activate several inspection points immediately. Do not turn a raw
# comment, user-specific detail or proposed major delta into an acceptance rule.
WATCH = {
    "glasses": ("镜片|眼镜|墨镜|镜框","分别检查左右镜框、下缘、颜色与遮挡，透明镜片也不能无故变黑。"),
    "color": ("瞳色|瞳孔|眼睛.*变色","比对瞳色，区分高光与多出的瞳孔。"),
    "mouth": ("嘴|唇|口水","核对嘴宽、嘴角、唇色和线条，排查扭结或多余液滴。"),
    "outline": ("白边|轮廓|贴纸|边缘","逐个查看外围符号及主体底边是否破损，有无完整白边。"),
    "symbol": ("问号|感叹号|星星|星芒|符号|字母|爱心|思绪团|气泡|云型|云朵","数清外围符号，核对缺笔、离散小点、位置和形态。"),
    "tear": ("眼泪|泪滴|泪柱|泪珠|泪痕|泪水","核对每眼泪水起点、镜片前后、主泪珠和散滴数量及分布。"),
    "gaze": ("斜上|视线|眼型|半眼|眼球|眼睛","核对双眼结构、视线和上下眼缘，保留自然遮挡。"),
    "identity": ("服饰|衣服|发型|饰品|人物变样","对照锚点检查人物和穿戴。"),
}
DETAILS = {
    "confused":"问号须有完整弯钩和下方点，按完整问号个数计。检查嘴线两端是否多出折返褶皱。双眉对称本身不是错误。",
    "tired":"逐眼看闭眼线下是否自然衔接肤色，排查没有瞳孔的整块白色月牙，区分镜片反光。数 Z 字而非整组。Z 不应带下方的点。",
    "thinking":"分开检查主云框、内部黑点和连接泡。分别写明主框和最大小泡相对虹膜的尺寸、是否压住头发、两眼视线与手势。",
    "crying":"主泪珠左右分别核对。区分泪柱末端和独立散滴，检查眉额、镜片、脸颊遮挡关系。",
    "excited":"计外围星芒，逐个数尖角。眼内单独区分高光和具象星星。保留瞳色和墨镜滤色。",
    "proud":"计外围闪星，不计眼内高光，确认眼睛结构。",
    "frightened":"分别写明眉心、睁眼、嘴角与开合，脸上独立泪珠数与位置，外围笔画方向、形状和填色。区分脸上的泪珠与头外的动势线。",
    "kissing":"检查单颗爱心与鼻嘴间隙、位置和尺度。",
    "upset":"核对上缘平直的圆眼、虹膜、短小嘴线与头旁唯一符号。符号形状按最新选择判断。",
    "angry":"写明怒气符号方位、颜色、数量、相对虹膜大小和遮挡，检查瞳孔、眼下白线和咬牙结构。",
    "surprised":"检查感叹号的点、其他无意义符号和镜片。",
    "emotionally_touched":"泪珠挂在眼角，检查是否流成哭泣的泪柱，保持温柔微笑。透明镜片也要逐侧看下镜框，泪水被不透明框线遮挡，蓝色泪珠不能压在镜框上。",
    "happy":"数清外围星星，弧形笑眼和开口笑与兴奋区分。",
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
    if kind+"-quantity" in SIGNED and "symbol" in result:
        result.append(kind+"-quantity")
    return result


def install(c):
    if not c.execute("INSERT OR IGNORE INTO settings VALUES('expression_checks_v1','1')").rowcount:
        return
    for key,topic in SIGNED.items():
        prior=c.execute("""SELECT key FROM policies WHERE scope=? AND
                       (key=? OR (?='crying-streams' AND title='哭泣表情散滴数量控制'))""",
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


def limits(kind,rules):
    # Field values are counts reported from the image, not estimates from text.
    for r in reversed(list(rules.values())):
        if r["choice"]=="custom" and r["scope"]==kind:
            text=r["custom"]
            if kind=="crying" and re.search("每眼一条主泪[珠柱]",text):
                return [2,2]
            if kind!="crying" and "数量" in r["title"]:
                parts=re.findall(r"([0-9])\s*[-–—~～至到]\s*([0-9])\s*[枚个颗]",text)
                if len(parts)==1 and not re.search("例外|也可|也能|可以只有|至少|至多|不要|多于|超过",text):
                    lo,hi=map(int,parts[0])
                    if lo<=hi:
                        return [lo,hi]
            if "数量" in r["title"] or "嘴宽与符号" in r["title"]:
                return None
    if kind=="angry" and enabled(rules,"anger-upper-right"):
        return [1,1]
    if kind=="emotionally_touched" and enabled(rules,"touched-four"):
        return [1,4]
    if kind=="happy" and enabled(rules,"happy-sparkles"):
        return [1,4]
    if kind=="excited" and enabled(rules,"excited-sparkles"):
        return [2,4]
    if enabled(rules,kind+"-quantity"):
        return [1,3]
    if kind=="crying" and (enabled(rules,"crying-streams") or selected_title(rules,"哭泣允许无散滴")):
        return [2,2]
    if kind=="upset" and enabled(rules,"irritation"):
        return [1,1]
    if kind=="excited" and selected_title(rules,"兴奋星芒数量限制"):
        return [2,3]
    if kind=="proud" and selected_title(rules,"得意表情的闪星数量限制"):
        return [2,3]
    return None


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
    rules=selections(c,kind)
    rows=history(c,kind)
    seen=watch_topics(c,kind,rows)
    checks=[hint for key,(_,hint) in WATCH.items() if key in seen]
    active=policy.effective(c,False,[kind])
    plan=dict(kind=kind,inspect=DETAILS[kind],focus=checks,limits=limits(kind,rules),active=active)
    if kind=="crying" and plan["limits"]:
        for rule in rules.values():
            if rule["choice"]=="custom":
                matched=re.search(r"([0-9])\s*[-–—~～至到]\s*([0-9])\s*滴",rule["custom"])
                if matched:
                    plan["max_drops"]=int(matched[2])
        plan.setdefault("max_drops",3)
    stamp=hashlib.sha256(json.dumps(plan,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:12]
    return dict(plan=plan,stamp=stamp,returns=len(rows),examples={k:v[:3] for k,v in seen.items() if v})


SYMBOL_WORDS={
    "proud":"sparkles|stars|starbursts", "happy":"sparkles|stars|starbursts",
    "excited":"sparkles|stars|starbursts", "confused":"question marks",
    "tired":"Z letters|Zs|Z marks", "angry":"anger marks|starbursts|anger symbols",
}


def align_counts(text,kind,bounds,*,template_start=None):
    """Correct explicit counts in older English repairs, leaving removal instructions intact."""
    if kind not in SYMBOL_WORDS or not bounds or not 2<=bounds[1]<=4:
        return text
    words="zero one two three four five six seven eight nine ten eleven twelve".split()
    # Restrict adjectives to avoid mistaking "four-point" or "four tips" for four symbols.
    pattern=re.compile(r"\b(?P<all>all )?(?P<num>[0-9]+|"+"|".join(words[2:])+r")(?= (?:"
                       r"(?:small|tiny|floating|bright|black|red|yellow|soft|external|outer|peripheral|uppercase|simple|distinct|complete|"
                       r"white-bordered|four[- ]point(?:ed)?) )*(?:"+SYMBOL_WORDS[kind]+r")\b)",re.I)
    requested=None
    def adjust(match):
        nonlocal requested
        word=match["num"].lower()
        n=int(word) if word.isdigit() else words.index(word)
        clause=re.split(r"[.,;!?]",text[:match.start()])[-1]
        if re.search(r"\b(remov\w*|eras\w*|delet\w*|clear\w*|replac\w*|reduc\w*|from|without|instead of|not)\b",clause,re.I):
            return match[0]
        target=n if n<=bounds[1] else max(2,bounds[0])
        if template_start is not None:
            if match.start()<template_start:
                requested=target if bounds[0]<=target<=bounds[1] else None
            elif requested is not None:
                target=requested
        if target==n:
            return match[0]
        result="both" if target==2 and match["all"] else words[target]
        return result.capitalize() if match[0][0].isupper() else result
    return pattern.sub(adjust,text)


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
    if kind=="crying" and limits(kind,rules)==[2,2]:
        new=("Worried raised brows, sad eyes, a small natural wavy frown. One clear blue tear stream "
             "from each lower eyelid, behind any glasses. Keep the forehead and the space around the head clean. "
             "Keep the two streams simple and uncluttered.")
    elif kind=="angry" and enabled(rules,"anger-upper-right"):
        new="Sharp inward eyebrows, visible pupils and clenched cartoon teeth. A single tiny red anger burst with a yellow center in empty space at the upper right of the portrait."
    elif kind=="angry" and limits(kind,rules)==[1,2]:
        new="Sharp inward eyebrows, narrow glaring eyes and clenched cartoon teeth. One red anger starburst beside the head, with an intact outline."
    elif kind=="frightened" and enabled(rules,"fear-rays"):
        new="Scared wide eyes, original iris color, inner brows raised, small open downturned mouth. A single blue tear below one outer eye corner on the cheek. Two short hollow emphasis rays fan out on each side, black edges with white centers and tips pointing towards the face."
    elif kind=="frightened" and enabled(rules,"pupils"):
        new="Frightened, wide worried eyes with the original iris color, raised eyebrows, tense small open mouth. One blue sweat drop and short trembling lines beside the head."
    elif kind=="excited" and (selected_title(rules,"兴奋星芒数量限制") or enabled(rules,"excited-sparkles")):
        new="Excited wide sparkling eyes with the original iris color and bright catchlights, raised eyebrows, enthusiastic open grin. Two soft yellow four-point sparkles beside the head."
    elif kind=="emotionally_touched" and selected_title(rules,"感动泪滴限于眼角"):
        new="Soft watery eyes with a tiny glistening tear resting at the corner of the eye, dry cheeks, tender smile and a tiny heart. Any glasses rims remain continuous in front of the tears."
    elif kind=="confused" and enabled(rules,"confused-quantity"):
        new="Puzzled eyes, a slight brow quirk and a tiny natural unsure mouth with smooth corners. Two distinct black question marks beside the head, each with a curved hook and its own dot."
    elif kind=="tired" and enabled(rules,"tired-quantity"):
        new="Sleepy fully closed eyelids with uninterrupted skin tone directly beneath the lashes, relaxed eyebrows and small tired mouth. Three simple black Z letters without dots beside the head."
    elif kind=="happy" and (enabled(rules,"happy-quantity") or enabled(rules,"happy-sparkles")):
        new="Upward arc-shaped smiling eyes and a big joyful open grin with a red tongue. Two small yellow four-point sparkles beside the face."
    elif kind=="proud" and selected_title(rules,"得意表情的闪星数量限制"):
        new="Confident slight squint, raised eyebrows and a small self-satisfied smirk. Two small soft yellow four-point sparkles beside the head."
    elif kind=="thinking" and enabled(rules,"gaze") and enabled(rules,"dots"):
        new="Focused gently furrowed brows and a small thoughtful mouth. Both eyes glance diagonally upward together. A single cloud-shaped thought bubble contains three clear black dots."
        if enabled(rules,"symbol-space") or enabled(rules,"symbol-scale"):
            new="Gently knit brows, small thoughtful mouth. Both eyes glance diagonally upward together. Three separate tiny hollow circles in a rising trail in the white space above the right temple."
        prompt=prompt.replace("direct gaze when the eyes are open, ","")
    elif kind=="kissing" and selected_title(rules,"飞吻爱心尺寸容差"):
        new="Eyes softly closed, relaxed brows and puckered lips blowing a kiss. A small pink heart floats outside the right cheek with a clear gap from the face."
    elif kind=="upset" and selected_title(rules,"烦躁符号改为缠绕思绪团"):
        # The old first sentence is also present after an action replacement.
        prompt=prompt.replace("one isolated squiggle","one small tangled thought doodle")
        knot="ONE small black thought doodle beside the head: a single line loosely tangled in two open crossing loops with plenty of white space inside. It has a complete white sticker outline."
        new=action.split("Place ONE isolated")[0]+knot+" Keep the rest of the background clear and the cheeks dry."
    template_start=None
    if new and action and tail and action in prompt:
        template_start=prompt.index(action)
        prompt=prompt.replace(action,new.strip()+" ",1)
    if enabled(rules,"outline") and "white sticker border around each" not in prompt:
        prompt+=" Keep a complete white sticker border around each floating symbol."
    if (enabled(rules,"symbol-space") or enabled(rules,"symbol-scale")) and kind!="crying":
        # The artist sometimes illustrates a size reference as a separate eyeball.
        # The critic alone compares with the actual iris in the anchor.
        prompt=re.sub(r"(?:no (?:bigger|larger|wider|taller) than|smaller than|less than|below|under|"
                      r"(?:three quarters|one half|half|two thirds)(?: of)?) "
                      r"(?:(?:one|each|an?|the|visible|single|her|his|original|full|character's) )*"
                      r"iris(?:['’]s|['’])?(?: (?:diameter|width|height|size))?\b",
                      "under four percent of the image height",prompt,flags=re.I)
        if "four percent of the image height" not in prompt:
            prompt+=" Floating marks are miniature, each under four percent of the image height. Leave white space between marks and the character."
    if kind in ("happy","excited","proud","emotionally_touched") and enabled(rules,"sparkle-tips"):
        prompt=re.sub(r"\bdiamond(?:[- ]shaped)? (?=(?:four[- ]point|sparkle|star|glint|twinkle))",
                      "flat four-tipped ",prompt,flags=re.I)
        if re.search(r"\b(?:stars?|sparkles?|glints?|twinkles?)\b",prompt,re.I) and "uninterrupted yellow fill" not in prompt:
            prompt+=" Each ✦ is flat with four concave sides and uninterrupted yellow fill. Dark ink only on its outer contour."
    if (re.search(r"glasses|spectacles|eyewear",dict(r).get("appearance") or "",re.I)
            and "glasses" in watch_topics(c,kind,history(c,kind))
            and "Keep the lens tint" not in prompt):
        prompt+=" Keep the lens tint and both lower rims intact if glasses are present."
    return align_counts(prompt,kind,limits(kind,rules),template_start=template_start)
