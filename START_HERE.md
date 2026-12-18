# 接手指南 · 评审 Agent 调试与管线接入

这个仓库负责**调试人像贴纸的视觉评审 Agent，并向生成管线提供可复现的评审规则**。我们用人工签收、退回和选回的版本校准评审，重点减少两类错误——好图被拦、同一缺陷反复漏过。验收台负责收集证据和验证改动。方法 1 只为当前人物的当前目标改写修图指令，通用生成 Prompt 的优化另行处理。

本文按 2026-12-18 的 [`4a50038`](https://github.com/presaint-OvO/portrait-sticker-gated/commit/4a50038d7491f1398fd34a89308179464406b9d2) 核对。下次接手先确认当前提交，再以同一提交的代码和通过校验的 `rules/` 为准。后文的版本号和本机状态只描述这次交接。

## 前五分钟

在仓库根目录运行，Python 3.11+ 即可。下面的检查不需要照片、GPU、Codex 登录或验收数据库。

```powershell
git status --short --branch
git log -1 --oneline
python rulebook.py check
python -m unittest -q test_rulebook
```

- 本次 `check` 应复现锚点和 15 种表情，快照摘要为 `6454bcf35938`。它会在内存里模拟新机安装。其他提交可以有不同摘要。
- 要同步上游，先检查未提交的规则和本地提交。工作区干净且需要更新时运行 `git pull --ff-only`，再做一次检查。保留他人未提交的改动。
- **接入管线**，直接看[如何读取规则](#如何读取规则)。**排查错判**，从[还原一次评审](#还原一次评审)开始。**修改标准**，先看[校准与发布](#校准与发布)。
- 只读规则时无需运行 `start.ps1`、`worker.py` 或实例化默认的 `Store()`。这些入口会连接或初始化本地验收库，部分还会启动后台任务。

### 本次交接停在哪里

上次限定的五组 `p0008`、`p0108`、`p0206`、`p0305`、`p0501` 已结束，75 张表情已人工签收。这些是历史样本，签收时的标准可能与今天不同。当时本机 `paused=1`、`anchors_frozen=1`、`focus=done`。**保持暂停和锚点冻结，接下来的工作优先校准表情评审。** 新任务按用户指定的人物和表情做，勿自行恢复全量队列。新机器克隆后不会带来这些任务或文件。

**原机的验收库和 Git 发布版有差异。** 仓库自检通过，原机 `python rulebook.py compare` 首先报 `表情评审内容不一致 confused`。只读比对全部计划发现锚点一致，15 类表情均有差异。在临时副本模拟升级时保留了 8 条本机选择，涉及困惑、思考、生气、感动、烦躁、哭泣、害怕和通用符号。原库未迁移。

管线可以直接使用通过校验的发布版。若继续在原机调试，第一步是[核对已有验收库](#核对已有验收库)。先看影响全部表情的 `symbol-scale`，再查各类独立选择，分清旧限制和用户有意保留的例外。

## 如何读取规则

管线应固定一个 Git 提交，连同评审代码和规则一起取用。按需在这个检出目录运行独立 Python 进程。拉取本仓不会自动更新外部管线正在使用的版本。

| 要找的内容 | 入口与读法 |
| --- | --- |
| 共同指令、证据格式与输出校验 | [judge.py](judge.py) 的 `instructions`、`AUDIT`、`SCHEMA`、`EXPRESSION_SCHEMA`、`validate`。`instructions` 从同一份检出读取两份基础规范。 |
| 锚点 | [anchor.md](rules/anchor.md) 配合 [global.json](rules/global.json) 的 `neutral`。先找原照中至少两个能核实的人物特征，再看发型、服饰、配件、结构和贴纸完整性。 |
| 单个表情 | [expression.md](rules/expression.md) 配合 [emotions/](rules/emotions/) 下对应文件的整个 `plan`。例如 [烦躁](rules/emotions/upset.json)、[害怕](rules/emotions/frightened.json)。类别键见 [emotions.json](prompts/emotions.json)。 |
| 为什么生效 | [policy.py](policy.py) 筛选作用域、已确认选项、依赖和已废弃策略，[expressions.py](expressions.py) 的 `profile` 组装计划。`global.json` 的 `policies` 和 [changelog.md](rules/changelog.md) 保留决策来历，里面可能同时出现相反的选项。 |
| 从误判学到什么 | [learned.json](rules/learned.json) 保存去重的条件化观察项。`requires` 限定依赖的策略。原图、逐条退回原文、待选策略及完整版本链留在本机。 |

**离线取得本批实际评审指令。** 在仓库根目录启动 `python`，粘贴下面的代码。示例只拼装指令，不发图、不写库。

```python
import json
import judge
import rulebook

book = rulebook.read(rulebook.RULES)
rulebook.verify(book)
kind = "frightened"
entry = book[f"emotions/{kind}.json"]
anchor_spec = judge.instructions(True, book["global.json"]["neutral"])
plans = {kind: entry["plan"]}
expression_spec = (
    judge.instructions(False, []) + "\n" + judge.AUDIT
    + "\n按表情类别查找对应的 plan。\n"
    + json.dumps(plans, ensure_ascii=False)
)
print(rulebook.digest(book)[:12], kind, entry["stamp"])
print(expression_spec)  # 查锚点时改为 print(anchor_spec)
```

这里的 `spec` 还缺每张图的上下文和图片。真正调用时优先复用 `judge.review(rows, feedback, scratch)`，让它自行拼装，避免重复追加指令。它会调用已登录的 `codex exec` 并提交图片与上下文，只有在任务包含实际视觉评审时才运行。没有工作台的管线可按下表构造参数，`scratch` 传入指向可写临时目录的 `Path`。

| 阶段 | 每条记录的 `images` 顺序（本地 `Path`） | `target` 和 `plan` | 批次 `feedback` |
| --- | --- | --- | --- |
| `neutral` | 原图 → 候选锚点 | `target="neutral"`，省略 `plan` | `book["global.json"]["neutral"]` |
| 表情 | 原图 → 已人工签收的锚点 → 候选表情 | `target` 为这张图的实际生成提示词，`plan` 取对应类别 | `[]` |

- 同一批只能有一个阶段。每条带唯一 `key`（如 `p0008/frightened/v2`）和 `kind`。首评可用 `human=""`、`prior=[]`、`recheck=None`。复评、人工退回和历史修正按 [worker.py](worker.py) 的 `inputs`、`assess` 构造。人工退回原因只填到对应版本，非空会要求本张判退。
- 返回 `(按 key 索引的结果, version, spec)`。管线自行保存批次指令、版本和图像标识，按 `key` 配对。`review` 本身不负责签收、排队或生成。换执行器时也要保留图片顺序、输出 schema 和 `judge.validate` 校验。
- 规则包摘要标识整套快照。`global.json` 的 `review_digest` 覆盖两阶段指令和全部表情计划，单类 `stamp` 标识该类计划。`version` 则取本批 `spec` 的 SHA-256 前 12 位，批次包含的类别变化时也可能变化。

## 还原一次评审

[worker.py](worker.py) 取图并组装输入 → [judge.py](judge.py) 看图和校验 → [store.py](store.py) 的 `Store.reviewed` 复查图片、父锚点及判定，保存结果。排查时先定位到**人物、表情、版本、父锚点**，再追当时生效的规则。

1. 已有验收服务时，从[退回记录](http://127.0.0.1:8791/#returns)、[多版复核](http://127.0.0.1:8791/#cases)或 `GET /api/trail/<任务ID>` 找到原图、签收锚点、前后版本、人工理由和 `fix`。本机 `jobs.spec` 对应 `specs.version`，可查当时的完整指令。用 `verdict.criteria`（如有）对照单类 `stamp`。先排除用错图、评错版本或旧规则还在运行。
2. 看 `evidence` 里的具体位置。表情逐项检查 `checks.face / symbols / edges / identity` 的 `ok` 和中文证据。锚点已有且未加重的偏差记在 `inherited`。若同一人的多个表情都有同一问题，先回看锚点，不要给每个类别各加一条限制。
3. 看判定流转。`pass` 进入 `pending` 等待人签收，人工接受才是 `approved`。锚点经人接受后才可派发 15 个表情。`fail` 必须有 `issues`、证据和针对本图的英文 `fix`。需要重写表情动作时用 `REPLACE: ` 给出完整动作，保留已修好的部分。重绘从已签收锚点出发。
4. `unsure` 或声称通过却有检查项不合格时，先独立重看同一张图。持续无法判断则按技术异常重试，累计四次暂停该项。普通表情评审期间计划变更也会重新入评。这些情况都不额外计驳回票。
5. 同人物同目标累计 **6 个不同版本**被 Agent 明确驳回且最新版仍为 `fail`，才进 `panel`。同版复评和人工退回不重复计票。`judge.pick_best` 会推荐一版并在末版目录 `unpassed/` 标出“未通过”。由人选回任意可用版本，或给出新的修改方向。

### 容易误用的旧标准

判定先看 `judge.AUDIT` 和该类 `plan.active` 中的 `selected`，冲突时按适用的较新具体决策。`inspect` 告诉你看哪里，`focus`、`reason`、`relaxed` 和历史 `prior` 用于提醒。生成模板和历史修图目标可能更具体，不能据此追加驳回条件。例如生成提示写了泪珠，害怕仍可无泪通过。

| 场景 | 本次发布版的判法 |
| --- | --- |
| 外围符号 | 大小、数量都不设门槛。`count`、`drops` 仅记录，可填 `-1`。允许与头发或脸颊部分重合。仍看类别、清晰度、杂乱程度、五官是否受遮挡，以及逐个符号的完整白边，允许与主体共边。 |
| [开心](rules/emotions/happy.json)、得意、兴奋、感动的闪星 | 扁平黄色、四边内凹、四尖，深线只描外缘。内部可有黄色明暗，黑色分割线、宝石切面或直边菱形应退回。 |
| [烦躁](rules/emotions/upset.json) `upset` | 皱眉，圆眼压平上缘、下缘保留圆弧，短小波浪嘴，无泪。线团只查头旁位置和白边。旧“委屈”案例不能复用为目标。 |
| [害怕](rules/emotions/frightened.json) `frightened` | 眉心抬高、睁眼、短弧嘴微张且嘴角下沉。允许正常瞳孔和无泪，保留瞳色。看两侧放射笔画或颤线，不能用成排蓝水珠代替。 |
| [思考](rules/emotions/thinking.json) `thinking` | 斜上看，或正视、微皱眉并右手托下巴或食指指嘴。云框内要有黑点，数量不限，也可只用气泡。 |
| [哭泣](rules/emotions/crying.json)与[感动](rules/emotions/emotionally_touched.json) | 区分悲伤泪流和含泪微笑。核对泪水起点、散滴位置及眼镜前后关系，仍要检查镜框、镜片下缘和瞳色。 |

## 校准与发布

1. **收集反例。** 从[评审复盘](http://127.0.0.1:8791/#learning)找 Agent 放行后用户退回的漏判，以及 Agent 拒绝后用户选回的误拦。用同一版本的原判和人工结论配对。给每个拟改条件同时留一个应放行和一个仍应退回的案例。人工未判的图不算标准答案。
2. **判断反馈适用范围。** `judge.learn_rule` 和 `reconsider` 提炼反馈，[policy.py](policy.py) 的 `learn` 处理 `delta`。`local` 只处理本图。兼容的 `minor` 观察记录为 `reason` 或 `relaxed`。新增硬门槛、显著放宽或冲突属于 `major`，列清旧标准、新建议、影响及反例，交给用户在[策略选择](http://127.0.0.1:8791/#policies)选原规则、新规则或填写自定义规则。未决定前沿用原规则。
3. **在隔离环境验证。** 按 [test_rulebook.py](test_rulebook.py) 的 `PortableRules` 复制规则目录，在临时目录建立 `Store`。复现问题再调整。逐类检查项看 `expressions.DETAILS`，跨类别约束看 `judge.AUDIT` 和基础规范，策略合并看 `policy.current`。普通策略改选走 `policy.choose`，保留修订记录。不要手改单个生成的 JSON。
4. **验证效果。** 有授权样本时固定原图、锚点和候选像素，用同一批留出的案例比较新旧判定。分别报告误拦、漏放、存疑的数量与样本数，附变动案例和证据。规则一致性测试只能证明可复现，不能证明视觉效果更好。
5. **发布同一套文件。** 工作台确认策略或学习后，由 `Store.connect` 调用 `rulebook.publish_if_dirty` 更新本地规则。若改了公共指令或计划构造逻辑，要用已核准的策略集重新生成配套快照。核对 `git diff -- rules`、测试和所有改动，连同匹配的代码、规则、测试一起提交。工作台不会自动推送。向管线提供提交号、快照摘要、影响类别和回归结果。

```powershell
python rulebook.py check
python -m unittest -q test_rulebook
python -m unittest -q
git diff --check
git status --short
```

完整测试使用装有 Pillow 的项目 Python 环境，样例和数据库都在临时目录。发布前排除 `.local/`、照片、原始反馈、账号配置及生成物。管线更新到新提交后重跑 `check`，需要回退时一起切回上一套已验证的代码和规则。

### 在临时目录重建规则

改了基础规范或组装逻辑后，如果 `check` 报指令或计划不同，用下面的代码从 Git 已确认的决策重建候选快照。它不读取旧库，也不写入仓库。若 `read` 已报文件不完整，先查清缺失或被改动的文件，别跳过校验。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import rulebook
from store import Store

base = rulebook.read(rulebook.RULES)
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    rules = shutil.copytree(rulebook.RULES, root / "rules")
    desk = Store(root / "desk", root / "qa", rules=rules)
    with desk.connect(False) as conn:
        candidate = rulebook.snapshot(conn)
    rulebook.verify(candidate)
    print("发生变化的文件", [k for k in base if base[k] != candidate[k]])
    print("候选摘要", rulebook.digest(candidate)[:12])
```

未改动的发布版应得到空列表。需要查看具体变化时，逐项比较 `base` 和 `candidate`。确认差异符合本次修改后，才用 [rulebook.py](rulebook.py) 的 `rulebook.write(rulebook.RULES, candidate)` 成套写回并复跑验证。这个流程只重建已发布的决策，不会带入本机新反馈。

### 核对已有验收库

有本机 `.local/desk.sqlite3` 时才执行 `python rulebook.py compare`。它只读核对本机当前代码从库中算出的规则，遇到首个差异就退出。要一次列出全部不同的类别，可在根目录运行以下代码。

```python
from pathlib import Path
import rulebook

release = rulebook.read(rulebook.RULES)
local = rulebook.local_snapshot(Path(".local/desk.sqlite3"))
print("锚点一致", release["global.json"]["neutral"] == local["global.json"]["neutral"])
for name, expected in release.items():
    if name.startswith("emotions/") and expected != local[name]:
        print(name, "Git", expected["stamp"], "本机", local[name]["stamp"])
```

逐项比较差异文件的 `plan.active`、`focus` 和 `inspect`，再对照[当前标准](http://127.0.0.1:8791/#criteria)和历史 `specs`。`rulebook.install` 会保留独立改选或有修订冲突的本机规则，重启后也可能不同。需要合并时先备份，在副本验证，涉及判定标准的实质变化由用户决定。**`python rulebook.py export` 会用数据库内容覆盖仓库规则文件，绝不能用它消除来历不明的差异。**

### 工作台的运行边界

- 常规模式暂停生成后，已有任务会收尾，后台仍可从人工反馈学习。指定人物模式由 [focus.py](focus.py) 和 [followup.py](followup.py) 限定范围，`worker.start` 不启动常规学习循环。此时收到退回意见，不代表规则已经更新。多版择优还有独立线程。
- 确需操作真实验收台时，先读 [README](README.md) 的启动和暂停说明，确认同级 [portrait-sticker-qa](https://github.com/presaint-OvO/portrait-sticker-qa) 的环境和素材、授权范围及[实时进度](http://127.0.0.1:8791/#monitor)。更新代码后要确认服务和 worker 实际加载了新版本。
- [独立标注台](annotation/README.md) 的 8793 端口只写标注 CSV，不会自动回流到 8791 的验收、策略或生成队列。
