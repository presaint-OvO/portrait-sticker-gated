# 单张生成

`render.generate(qa, source, anchor, kind, prompt, folder, revision=1)` 同步执行一次 768 × 768 渲染。由工作进程调用，网页请求无需等待 GPU。

同一作业完成图像生成和背景分离。解码像素直接送入抠图节点，同时保存原始 RGB 和抠图 RGBA 两个输出。两份执行证据共享一个作业 ID。省略中间 PNG 量化再读入的步骤，边缘可能有细微变化。旧任务按原来的两阶段图恢复。前两版保留基础种子，从第三版起依据输入校验值、表情、提示词、版本号派生稳定的新种子，便于复现并减少近似重复。

* `qa` 指向已配置的 `portrait-sticker-qa` 本地目录。使用其中 `.work/host.json` 指定的 `runtime/.venv/Scripts/python.exe`，需要 Pillow、NumPy、SciPy 和 OpenCV。原管线负责校验模型文件并启动 127.0.0.1:8188 上的 CUDA ComfyUI。
* `source` 是未经裁剪的原始 PNG。锚点使用 `kind="neutral"` 和 `anchor=None`，沿用原管线的人脸裁剪、白底补边、风格参考和 9B 工作流。
* 表情的 `kind` 必须来自 `emotions.json`，`anchor` 必须指向 768 × 768 的 RGB PNG。上层队列需要校验该版本已经人工通过，再提交任务。渲染器只使用这张锚点作为表情图的参考。
* `prompt` 是已填入人物特征或单次修订后的完整文本。`folder` 是本次尝试的独立目录，放在输入和外部仓库之外。返回值是 `folder/{kind}.png` 的绝对路径。路径参数均传入 `pathlib.Path`。

每次尝试写入 `attempt.json` 和 `evidence/{kind}/generation.json`、`cutout.json`。前者记录原图、上游锚点、提示词、工作流、模型清单和结果的校验信息，后两者保存实际提交图、作业 ID 和事件。锚点另存裁剪结果和风格图。

对同一目录和同一配方重试，会校验并复用成品，或接续排队中的作业。修改提示词或参考图时必须创建新目录。每阶段最多等待 20 分钟，超时保留作业 ID，方便恢复。渲染器不启动服务、不清空队列、不打断其他作业。临时副本限于 ComfyUI 输入和输出中的 `psqa/gated/<随机编号>`，完成后按哈希清理本次副本。
