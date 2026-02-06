# 语音双Agent自动化系统（Voice + Computer）

本项目是一个“语音助手（VoiceAgent）+ 浏览器操作员（ComputerAgent）”的双智能体系统：

- 你用语音与系统交流；
- VoiceAgent 负责理解、说话、调度工具与节奏控制；
- ComputerAgent 通过 Playwright/browser-use 在浏览器中完成观察、填写与提交等操作；
- 前端示例为“机票预订表单”，用于演示多字段的采集与填写流程。

## 亮点能力

- 软等待（实时可打断）
  - 等待电脑回执时：同字段覆盖“立即派发”，其他字段自动进入“待派发队列”，回执后自动继续。
- 自愈与稳健
  - 首次失败立即允许纠正；后续 1.5s 节流；连续失败≥2 自动触发“仅观察”（10s 节流），并清空待派发队列。
- 槽位纠偏（配置驱动）
  - `config.SLOT_RULES` 按“值的形态”推断字段槽位（如日期/手机号/身份证），当 LLM 将值绑错字段名时自动纠偏。
- 版本号防旧回执
  - 每个字段带自增版本，ComputerAgent 执行前校验，迟到回执被忽略，杜绝“被改回去”。
- 观察兜底
  - 目标像观察但摘要不明显时，自动进行 DOM 扫描快照并返回字段线索。
- 注入与鲁棒
  - 对日期字段使用参数化 `evaluate` 一次性写值，过滤无效 info 项；info join 类型安全。

## 目录结构

```
voice_computer/
  ├─ main.py                 # 启动：本地静态服务器 + 两个Agent
  ├─ agent.py                # VoiceAgent：音频/VAD/STT/LLM/TTS/工具调度
  ├─ computer_agent.py       # ComputerAgent：browser-use + Playwright 执行
  ├─ computer_interface.py   # 队列与回执工具函数
  ├─ audio_handler.py        # VAD与音频缓冲
  ├─ llm_handler.py          # 流式LLM封装
  ├─ tts_handler.py          # TTS流式播放
  ├─ Frontend/index.html     # 演示表单页面（日期规范化增强）
  ├─ config.py               # 模型与槽位规则、提示词与参数
  └─ ...
```

## 快速启动

1) 准备环境变量或 `.env`

```
OPENAI_API_KEY=...
OPENAI_BASE_URL=...
```

2) 安装依赖（你已有老环境可跳过）

```
pip install -r requirements.txt
pip install browser-use playwright
playwright install
```

3) 运行

```
python main.py
```

首次启动会打开本地静态服务器（默认 1516）。系统会自动让 ComputerAgent 打开示例页面，VoiceAgent 引导观察→收集→派发→确认。

## 冒烟测试（无需语音）

已提供最小冒烟脚本，便于快速回归：

```
python smoketest_quick.py
```

脚本会：
- 启动本地静态服务器（1520端口）与 ComputerAgent；
- 发送“打开示例页面并观察”的 goal；
- 自动派发日期/目的地/姓名等字段；
- 打印 `[OBSERVATION_RESULT|EXECUTION_SUCCESS|EXECUTION_FAILURE]` 回执后退出。

如需修改字段，编辑 `smoketest_quick.py` 中的 `infos` 列表即可。

## 真语音最小体验建议

1) 运行 `python main.py`；
2) 等待播报“已启动”，直接说：
   - “出发日期九月二十六”
   - “目的地上海浦东”
   - “年龄三十二”
3) 观察：
   - 日期会立即覆盖派发；
   - 其他字段自动排队，收到回执后顺滑继续；
   - 若想修改，直接说“不是，改成……”。

## 语音交互体验（如何说）

- 连续说多个字段：例如“出发日期九月二十六、目的地上海浦东、年龄三十二”。
  - 日期会立即覆盖派发，其他字段排队；每一轮回执到达后自动继续。
- 修改/纠正：直接说“不是…改成…”；系统会停止播报并优先派发纠正。
- 插话随时有效：TTS可被抢占；软等待策略保证“同字段覆盖立刻生效，其他排队不丢失”。

## 可配置槽位规则

在 `config.py` 中的 `SLOT_RULES` 配置规则，避免硬编码：

```python
SLOT_RULES = [
    {"type": "date", "slot_name": "出发日期", "field_keywords": ["日期", "出发", "到达", "date", "departure", "arrival"]},
    {"type": "regex", "slot_name": "联系方式", "field_keywords": ["电话", "手机", "phone"], "value_pattern": r"(^1\d{10}$)"},
]
```

- 当 `field_name` 不含该槽位关键词、且 `value` 与规则命中（如日期解析/正则匹配）时，将字段纠偏到 `slot_name`。
- 你可以按需增删规则（如“身份证号码”）。

### 常见规则范式（开箱即用示例）

你可以在 `config.SLOT_RULES` 中加入/调整以下片段（按需启用）：

```python
# 手机号：允许空格/连字符/国家码，可在 _normalize 中清洗
{
    "type": "regex",
    "slot_name": "联系方式",
    "field_keywords": ["电话", "手机", "phone", "contact"],
    "value_pattern": r"^(\+?86[- ]?)?1[3-9]\d[- ]?\d{4}[- ]?\d{4}$",
},

# 身份证（18位，末位可X/x）
{
    "type": "regex",
    "slot_name": "身份证号码",
    "field_keywords": ["身份证", "id", "identity"],
    "value_pattern": r"^\d{17}[\dXx]$",
},

# Email
{
    "type": "regex",
    "slot_name": "邮箱",
    "field_keywords": ["邮箱", "email"],
    "value_pattern": r"^[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}$",
},

# 乘客数量（1-9）
{
    "type": "regex",
    "slot_name": "乘客数量",
    "field_keywords": ["人数", "乘客", "passengers"],
    "value_pattern": r"^[1-9]$",
},
```

> 提示：正则只用于“值形态”判定，真正入库/派发前可在 `agent.py` 的规范化逻辑中把空格/连字符清洗成标准形式。

## 重要参数

- 失败节流：`agent.py` 中 `failure_throttle_s=1.5`
- 自动重观察节流：`reobserve_throttle_s=10.0`
- 待派发队列最大长度：`pending_max_len=20`

## 设计要点（并发与正确性）

- 对话写入用 `RLock` 保护；耗时LLM/TTS在锁外运行，避免阻塞。
- Voice→Computer 与 Computer→Voice 通过队列解耦，无环等待；无新增共享可变全局。
- 字段派发附加版本号，ComputerAgent 在页面上记录最新版本，旧版本直接跳过。

## 迁移到你的业务（实践指南）

1) 替换/新增前端页面（或目标网站URL）。
2) 在 `SLOT_RULES` 中加入你业务常见字段（如客户号、工单号、邮箱、日期等）。
3) 若页面使用自定义控件（非原生 `<input>`），请在 `computer_agent.py` 的“日期定位增强”示例旁，增加你的控件定位与赋值逻辑；保留“失败回退到 browser-use 子任务”。
4) 验收用例：
   - 连续口述多个字段应顺滑执行；
   - 同字段反复改口以最后一次为准；
   - 连续失败≥2 应自动仅观察并给出字段线索。

## 故障排查（FAQ 扩展）

- 浏览器未弹出/报 Playwright 错：
  - 运行 `playwright install`；检查杀软/策略是否拦截；必要时设置 `headless=False`（已默认）。
- 观察结果为空：
  - 目标页结构特殊时，依赖 DOM 兜底快照；仍为空则手动补充 URL 或放宽观察目标（多给一些上下文描述）。
- 插话没立即生效：
  - 等待期同字段覆盖会即时派发；若是“其他字段”，会入队等上一条回执后自动继续（查看控制台有“🧺 软等待/➡️ 自动继续”日志）。
- 值被写错到另一个字段：
  - 打开 `SLOT_RULES` 对应规则并校验是否命中；必要时在 `agent.py` 的 `_normalize_field_value` 中做更强清洗。

## 性能与体验调优（可选）

- `failure_throttle_s`（默认1.5）：连续失败时的节流窗口；越小越“激进”。
- `reobserve_throttle_s`（默认10）：自动仅观察的最小间隔；越小越“敏捷”。
- `pending_max_len`（默认20）：待派发队列最大长度；防止积压。

## 录制动图/GIF（可选）

你可用下列工具录制体验动图并放入 `docs/`：
- Windows: ScreenToGif（推荐，轻量免费）
- macOS: Kap、Shottr
- Linux: peek、byzanz

将生成的 GIF 放到 `docs/voice_flow.gif`，并在 README 合适位置使用：

```
![demo](docs/voice_flow.gif)
```

## 常见问题

- 我在等待中改口，系统没按我最新的执行？
  - 等待期策略已放开：同字段立刻覆盖；若还是没生效，可能是回执刚到时你的口述已入队，下一轮会自动继续。
- 日期写入格式不对？
  - 系统会在后端/前端双重规范化为 `YYYY-MM-DD`；如遇到特殊页面，请增加 `SLOT_RULES` 与定位规则。

## 许可证

MIT（如无特别说明）。


