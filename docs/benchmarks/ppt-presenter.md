# PPT 讲解：本机端到端实测（2026-12-18）

只记录实测结果，未测项单独列出。设计见 [ADR-0012](../decisions/0012-ppt-presenter-skills.md)，协议见 [protocol.md](../architecture/protocol.md#4-rest)。

## 环境

- 代码基线 `4ae1c6e` 加本次改动，Compose 服务栈：
  - `da-orchestrator:dev-codex`，加入 LibreOffice、Poppler 和字体后为 1.14 GB；
  - `da-oac:flashhead-dev`，FlashHead Lite，在 GPU1；
  - vLLM v0.33.0 + `Qwen/Qwen3-32B-AWQ`（`0499c3a`），在 GPU0，非思考模式，`--max-model-len 16384`，开启 Hermes 工具调用。
- TTS 为 Edge TTS。讲解路径不使用 Codex。
- 客户端是本机 Electron 45 构建版，运行在 Xvfb（1440×900）下，带 `--disable-gpu`。麦克风关闭，用文字提问，不走 TURN。
- 样本：用户提供的《长护险内控稽核监管系统采购汇报1026_v2.5.pptx》，27 页，27 MB，19 张 PNG 素材，字体为 Hiragino Sans GB、Arial 和微软雅黑。文件不入库。
- 技能文档只写了文件位置：

  ```markdown
  ---
  name: present-ppt
  description: 当用户要求讲解、介绍或汇报 PPT 时使用
  ---
  # PPT 讲解

  PPT 文件位置：<本机 .pptx 路径>
  ```

- 脚本：
  - 桌面端到端：[`apps/desktop/e2e/ppt-presenter/run.sh`](../../apps/desktop/e2e/ppt-presenter/run.sh)，步骤为写技能 → 开始对话 → 点「开始讲解」→ 自动讲 3 页 → 打字提问 → 说“继续” → 点下一页 → 结束；
  - 模型行为探针：[`services/orchestrator/bench/ppt_presenter_probe.py`](../../services/orchestrator/bench/ppt_presenter_probe.py)，不经过 WebRTC，直接检查工具调用和讲稿。

```bash
npm run build -w apps/desktop
XVFB=/path/to/Xvfb apps/desktop/e2e/ppt-presenter/run.sh /tmp/ppt-e2e /path/to/deck.pptx
uv run python services/orchestrator/bench/ppt_presenter_probe.py --deck /path/to/deck.pptx --slides 4
```

## 结果

桌面端到端共跑 5 次，均通过。前 3 项时延取最后 3 次（逐页渲染修复后）；切页数据取这 3 次的第 2、3 页自动翻页，共 6 个样本。时间用渲染进程时钟测量，开口时间以数字人音轨 RMS 判定。

| 指标 | 结果 |
| --- | --- |
| 点「开始讲解」→ 出现讲解区（正在打开） | 1.42 s |
| 点「开始讲解」→ 第 1 页进入讲解。包括 LLM 调用 `open_presentation`、27 MB 本机上传、python-pptx 解析，以及调用 `start_presentation` | 2.18–2.30 s |
| 点「开始讲解」→ 第 1 页图片出现 | 7.9 s（修复前整份串行渲染为 20.9 s） |
| 上一页说完 → 翻到下一页 | 1.0–1.7 s，中位约 1.25 s |
| 翻页 → 数字人开口 | 1.1–2.0 s，中位约 1.5 s |
| 点「下一页」→ 翻页 / 开口 | 0.10 s / 1.1–1.8 s |
| 讲解中打字提问 → 状态变为暂停 | 0.1 s。打字不打断当前页，OAC 播完这页再回答 |
| 说“继续” → 进入下一页 | 0.7–0.8 s 后显示下一页。该页已完整播完，不重讲 |
| 点「结束讲解」→ 讲解区收起、停声 | 即时 |

渲染耗时，在编排器容器内测量：

- LibreOffice 转 PDF：4.7 s。
- `pdftoppm` 单进程渲染全部 27 页（1600 px 宽）：13.7 s；单渲第 1 页：1.35 s。
- 改为 4 进程逐页渲染并先渲当前页后，第 1 页图片在打开后约 5.7 s 可用。
- 图片保真度：抽查第 3、8 页，版式、配色和数字与原稿一致。替代字体使一处换行不同（“原始文件”折成两行）。

本地 Qwen3-32B-AWQ 的行为：

- **工具调用**：探针与端到端共 10 余次，每次都能从技能中原样复制带中文的 Mac 路径，依次调用 `open_presentation` 和 `start_presentation`。技能没有要求跳页时，它选择讲全部 27 页。
- **流式工具调用**：第一个工具调用片段约 0.3 s 到达，整段请求 0.56 s 结束。
- **讲稿**：首 token 0.13–0.24 s，每页 118–251 字，整页生成 1.2–1.6 s。
- **问答**：能结合当前页回答，并主动问是否继续。说“继续”时调用 `control_presentation(resume)`，说“跳到第20页”时调用 `goto`。

## 过程中发现并已修复

| 问题 | 原因 | 修复 |
| --- | --- | --- |
| 第 1 页图片要等约 21 s | 整份 PDF 串行转图，全部完成后才发布 | 4 进程逐页渲染，当前页优先，用 `ready_slides` 逐页发布 |
| 打字提问后说“继续”，重讲了已讲完的页 | 暂停时丢掉了这一页是否播完的状态 | 记录讲稿已生成、正在播放的页。暂停期间这段播放正常结束的，算已讲完 |
| 把“40.28 万人”讲成“4028 万人” | 按固定高度分行，大号数字和单位被拆到两行 | 按纵向重叠分行，同一行从左到右拼接，得到“3.09 亿人 1.3 万家 40.28 万人” |
| 把“3.09 亿”讲成“三亿零两千八百万” | 提示要求“数字按口语读”，模型把数字改写成汉字时出错 | 改为照抄原文的阿拉伯数字（Edge TTS 能正确朗读），三次复测正确 |
| 讲稿反复以“这一页讲的是”开头 | Qwen3 不太遵守否定式指令 | 编排器去掉讲稿开头的这类说法。正文中间偶尔仍会出现“这一页展示了” |
| 字幕盖住幻灯片下方的文字 | 字幕位置没有随讲解布局调整 | 讲解时把字幕放到右侧数字人下方 |

## 未测 / 限制

- Mac / Windows 真机，以及从 Mac 跨局域网上传 27 MB 文件的耗时。
- 真实麦克风下的语音插话：依赖 OAC 的 VAD 打断，本次只测了打字提问。
- 更多 PPT 类型：大量 SmartArt、图表、纯图片页、隐藏页、动画和内嵌视频。图片页和图表的含义 Qwen3-32B 读不到，因为它是纯文本模型。
- 长时间连续讲完 27 页（本次每次只讲到第 5 页），以及多会话并发。
- 讲稿内容只做了人工抽查，没有系统评估事实准确率。附录页（24–27）的技术细节是否适合口头讲解没有评估，可在技能里写“附录不讲”，由模型选择要讲的页。
