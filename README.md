# Loom 管理台（loom-gui）

仿「Gufo 管理台」的 **AMD Loom 本地大模型 GUI**：模型包管理、OpenAI 兼容对话、GPU 监控、日志，外加
**算子工作台**（`.loom` 内核的编辑 / 编译 / 检查 / 真机运行）。

```
桌面壳 Loom Console.exe (WinForms + WebView2)
        │ HTTP 127.0.0.1:8788
        ▼
server.py（管理器：包扫描 / loom-serve 生命周期 / SSE 代理 / 算子工具调用）
        │ HTTP 127.0.0.1:18080
        ▼
loom-serve.exe（Loom 运行时，OpenAI 兼容接口 + /dashboard/ 内置看板）
        │
        ▼
loom-compile.exe / loom-check.exe / loom-run.exe（算子工作台后端）
```

## 快速开始

1. 双击 `start-loom-gui.bat`（或 `desktop\Loom Console.exe`）。
   - 桌面壳会自动在 `%APPDATA%\pythoncore` 中找 `pythonw.exe` 并用任务计划程序拉起管理器；
     若权限不足自动回退 `cmd start`。也可手动：`python server.py`（会打开浏览器）。
2. 管理器默认端口 **8788**，引擎端口 **18080**（与 Gufo 的 8787/9898 区分开）。
3. 「模型包」页 → 选择 HF 缓存里的 Loom 包 → 「加载」。
   等价命令：`loom-serve --device=rdna://0 --listen=127.0.0.1:18080 --model=<包目录>`。

> ⚠ 本机（31.6 GB RAM）装不下 36 GB 的 Qwen4-35B-A3B 权重包（运行需 ~83 GB），
> 界面会给出「超出本机内存预算」提示；需要大内存/独显 R9700 的环境。

## 页面

| 页面 | 功能 |
|---|---|
| 📦 模型包 | 自动扫描 HF 缓存 `models--*`、生成目录及用户追加目录中的 `model.json` 包；每张卡片标注 **算子 ✓/✗、配置 ✓/✗、权重 ✓/✗、架构、量化**；缺算子的包显示「生成」按钮，缺权重/无 model.json 的包也可「导入」或「生成」 |
| 💬 对话 | SSE 流式对话，思考过程折叠展示；温度 / Top-P / 最大输出 / 思考开关 / 推理强度 |
| 🧩 算子工作台 | 主流程：**本机 GGUF 列表 → 检查架构 → 自动匹配同架构模板 → 生成算子包**（复刻 loom-port-llm 思路：复制模板 `program/`、改写 `llm_config.json`/`model.json`、权重硬链接零拷贝）；「本机 GGUF」支持搜索 HF 缓存/任意目录下的 `.gguf`（主模型 + MTP/MMPROJ 辅助件自动识别）；「高级」折叠区保留手写 `.loom` 的编辑 / 编译 / 检查 / 真机运行 |
| 📊 监控 | CPU / 内存 / GPU 仪表 + 设备信息 + loom-serve `/dashboard/` 链接；显存优先用注册表 `qwMemorySize`（本机 96 GB 显存 + 31.6 GB 内存） |
| 📜 日志 | loom-serve 输出实时查看 |
| ⚙ 设置 | loom_dir、端口、设备、包目录（`package_dirs`）、**模型仓库（Hugging Face / 魔塔 ModelScope）**、生成目录 `generated_dir` |

## 算子工作台速查

模板：`kernels/templates/row_scale.loom`（f16 行缩放 kernel，已验证可编译+可运行）。

- 编译：`loom-compile <file.loom> --target=amdgpu:gfx1151 --format=amdgpu-hsaco --output=out/x.hsaco`
- 运行：`loom-run <file.loom> --device=rdna://0 --root=g_row_scale_f16 --workgroup-count=4,1,1
  --kernel-input-value=i32=4 --kernel-input-value=i32=256
  --kernel-input-buffer="4x256xf32=0.1" --kernel-input-buffer="4x2xf32=0" --kernel-input-buffer="4x256xf16"`
  → 输出 `4x256xf16 = 0.0999756`（0.1 的 f16 表示，正确）。

界面输入约定（每行一个）：
```
value:i32=4
value:i32=256
buffer:4x256xf32=0.1
buffer:4x2xf32=0
buffer:4x256xf16
```

已知限制：
- 标量 ABI 用 **i32/u32**；i64/u64 会报 `dense arguments do not match function reflection`。
- 动态 workload kernel 必须给 `--workgroup-count`。
- 文件格式列表：`amdgpu-hsaco`、`spirv`、`vm`、`xdna`、`x86-elf`、`x86-elf-shared`、`x86-hal`；
  target 必须 `family:selector`（如 `amdgpu:gfx1151`）。

## 通用 GGUF → 算子包（本页核心流程）

无需手工写 `model.json`：管理器读 GGUF 元数据 → 找同架构的现有 Loom 包作模板 → 复制编辑其算子程序与配置 → 生成新的 `model.json`。

- 检查：`POST /api/models/inspect` `{"path": "<gguf>"}` → 架构 / 层数 / 上下文 / 量化 / 专家数 / MTP / 推荐模板 / 是否可生成。
- 生成：`POST /api/models/generate` `{"path": "<gguf>", "name": "可选", "template": "可选"}` → 新包目录（默认 `packages/<name>`）含 `model.json`、`program/`、`weights.loom`、`head_weights.loom`、`tokenizer.json`、`llm_config.json`；权重与 MTP/MMPROJ 以硬链接接入 `parameter/`。
- 导入（不生成算子）：`POST /api/models/import` `{"path": "<gguf>", "name": "..."}` → 建包目录 + 链接权重 + 基础 `model.json`。
- 模板来源：任何带 `program/` 与 `tokenizer.json` 的 Loom 包（默认自动匹配同名/同架构）。
- GGUF 搜索：`GET /api/models/gguf-files?q=<关键字>` 扫描 HF 缓存 `models--*` 与自定义目录中的 `.gguf`。
- 仓库搜索：`GET /api/repos/search?q=<关键字>&repo=hf|ms` —— HF 走 `huggingface.co/api/models?search=`，ModelScope 走 `modelscope.cn/api/v1/models?Name=`。

## 管理器 API（供调试 / 二次开发）

```
GET  /api/version             loom-serve 版本
GET  /api/devices             amdf-info 设备 + 主机内存 + 注册表显存
GET  /api/packages            模型包列表（?force=1 强刷；含算子/配置/权重状态）
POST /api/serve/start         {"package": "<包目录>|null", "device": "rdna://0"}
POST /api/serve/stop
GET  /api/serve/status        进程状态 + 日志尾部
GET  /api/serve/log?n=400
GET  /api/loom/status|models|metrics   代理 loom-serve 端点
POST /api/loom/register       空引擎注册模型 {"path": "<包目录>", "name": "..."}
POST /api/chat                SSE 流式代理（OpenAI messages）
GET  /api/kernels             工作区文件树（templates/ out/）
GET  /api/kernels/file?path=
POST /api/kernels/save|compile|check|run
GET  /api/kernels/templates|samples|copy_sample
GET  /api/models/gguf-files   本机 GGUF 扫描（?q=）
GET  /api/models/templates    可用模板包
POST /api/models/inspect      检查 GGUF 可生成性
POST /api/models/generate     GGUF → 算子包
POST /api/models/import       GGUF → 权重导入包
GET  /api/repos/search        模型仓库搜索（?q= &repo=hf|ms）
GET/POST /api/config
POST /api/manager/shutdown
```

## 配置 config.json（首启自动生成）

```json
{
  "loom_dir": "C:\\Users\\<you>\\.cache\\lemonade\\bin\\loom\\releases\\v0.3.0",
  "manager_port": 8788,
  "serve_port": 18080,
  "device": "rdna://0",
  "package_dirs": ["C:\\Users\\<you>\\.cache\\huggingface\\hub"]
}
```

## 排障

- **引擎起不来 / 0xC0000005**：gufo 踩坑记录里提到 `C:\ai` 下加载大模型会崩（ACL 沙箱遗留），
  本工具把 loom-serve 放在 Lemonade 缓存目录运行、管理器只做编排，规避了该问题。
- **端口占用**：管理器会明确报 `端口 18080 已被占用`；8788 冲突时改 `config.json`。
- **SSE 被缓冲**：代理逐块 flush 并带 `X-Accel-Buffering: no`。
- **HF 下载**：GitHub/TLS 走代理时 shell 可能报 SSL exit 35，属环境问题，与本工具无关。
- 桌面壳日志：`desktop\loom-desktop.log`；管理器日志：`logs\`。

## 目录结构

```
loom-gui/
├── server.py            管理器（约 1440 行）
├── config.json          运行配置（自动生成）
├── collect_metrics.ps1  GPU/CPU/内存指标（复用 Gufo 方案）
├── web/                 index.html / app.js / style.css（Gufo 主题）/ loom-extra.css
├── kernels/             算子工作区：templates/ 模板、out/ 产物
├── desktop/             桌面壳源码 + Loom Console.exe + WebView2 DLL + 图标
├── logs/                loom-serve 与管理器日志
└── start-loom-gui.bat   一键启动
```

## v2 更新（2026-12-11）

- **模型仓库选择**：设置页 `repo` 支持 `hf`（Hugging Face）/ `ms`（魔塔 ModelScope），
  生成页可用仓库搜索拉取远程 GGUF 名称与体积。
- **导入本地 GGUF**：模型包页「＋ 导入本地 GGUF」，任意本地 `.gguf` → 建包目录 + 硬链接权重 + 基础 `model.json`。
- **从 GGUF 生成算子包**：读取主 GGUF 元数据（架构/层数/上下文/量化/MTP），自动匹配同架构 Loom 模板包，
  复制 `program/`、`weights.loom`、`head_weights.loom`、`tokenizer.json`，改写 `llm_config.json` 与 `model.json`，
  权重与 MTP/MMPROJ 硬链接进 `parameter/`（零拷贝、秒级完成）。
- **模型状态标注**：模型包卡片显示 算子/配置/权重 ✓✗ 与架构/量化；缺算子的包自动出现「生成」按钮。
- **显存识别修正**：`/api/devices` 改用注册表 `qwMemorySize`（本机 96 GB 显存），不再误报 31 GB。
- **托盘修复**：X = 最小化到托盘，托盘右键「退出」真正退出；**低完整性会话（从沙箱/受限启动器拉起）自动退化为"最小化到任务栏"，绝不退出进程。**
- **界面拆分**：算子工作台不再与对话面板混排，生成器为独立主面板，手写编辑器收进「高级」折叠区。

## 桌面壳行为

- 关闭窗口 = 最小化到托盘（任务栏不再残留按钮）；托盘图标双击还原，右键 → 退出。
- **托盘图标只在"中完整性"启动时出现**：请**双击** `desktop\Loom Console.exe`（或 `start-loom-gui.bat`）启动，
  不要从受限启动器/代理 shell 拉起——低完整性进程注册的托盘图标会被 Windows 外壳忽略（`PromoteTrayIcon`
  注册表访问也会被拒，这是正常现象）。
- 低完整性会话下托盘不可用：**第一次点 X 最小化到任务栏并弹出提示；再点一次 X 即真正退出**
  （避免"窗口驻留任务栏、怎么点都关不掉"）。也可以右键任务栏关闭——第二次关闭同样会退出。

## 常见问题

- **打开后模型列表一直"加载中"**：v2.3 修复。根因是 `/api/serve/status` 在持有 `SERVE_LOCK` 时做
  `connect` 探测（管理器重启后 `18080` 上可能残留半开监听），connect 阻塞 → 所有轮询请求排队。
  现在探测移出锁外、改用短超时原始 socket，并做 1.5s 结果缓存；`/api/serve/status` 响应 < 5 ms。
  若仍出现，先重启管理器（`python server.py`）。
- **点 X 图标消失、找不到托盘**：用双击方式启动；低完整性回退时窗口会最小化到任务栏而非退出。
- **点"生成算子"没反应**：v2.3 起会跳到「算子工作台」并自动填入该包的主 GGUF、立刻做架构检查；
  若本机没有同架构模板会明确提示「本地没有 arch=xxx 的 Loom 模板包」。
- **模型无法加载（超过内存预算）**：本机 31.6 GB 内存装不下 36 GB 包属正常，需换更小量化或更大内存；
  程序会给出"运行需 xx GB"提示。
- **加载后对话报 `model 'default' was not found` / `select a preset explicitly`**：v2.2 已修
  （生成/导入的 `model.json` 补齐顶层 `services` 与 `presets`，`loom-serve` 启动带 `--preset=chat`；
  对话代理自动从 `/v1/models` 解析真实模型 id）。重生成一次包即可。
- **对话验证**：用 Qwen3.5-4B（`C:\ai\loom-gui\models\Qwen3.5-4B-Q4_K_M.gguf`）生成的包实测可用——
  `loom-serve` 加载后 `/v1/chat/completions` 正常返回；4B 属小模型，首 token 快、输出质量有限，仅作连通性验证。
- **MTP 投机**：模板包的 `weights.loom` 含 `blk.40.nextn` 时，若没有可用的 MTP 头会报
  `no parameter found in index with key 'blk.40.nextn.enorm.weight'`；官方 Qwen4 包自带 `mtp-*.gguf`，
  自建包要么放入匹配的 MTP 头、要么用不带 MTP 的模板程序。

## v3 更新（2026-12-11）

- **监控四仪表**：CPU / 内存 / 显存 / NPU 四个环形仪表。显存按「专用 + 共享」合计计算，
  总量取注册表 `qwMemorySize`（本机 96 GB），NPU 显示 `amdf-info` 报告的 xdna 设备并标注在线。
  同时修正 `collect_metrics.ps1` 的 GPU 适配器内存单位（Windows 计数器给的是**字节**，原先误按 KB 除）。
- **模型加载等待与错误提示**：`serve_start` 现在会等 loom-serve 把模型注册到 `ready` 才算成功；
  注册失败（如超出弹性池）会回传错误信息并自动清理进程，UI 顶部弹 toast、监控页显示红色错误条。
- **API 信息卡**：监控页新增「API 信息 · OpenAI 兼容」——Base URL / 对话接口 / 模型名 / 上下文 /
  最大输出 / 鉴权说明 / 弹性池上限，一键复制 Base URL。`GET /api/api-info` 提供同源数据。
- **浅色主题**：导航栏 ☀/🌙 一键切换，写入 `config.json` 的 `theme`，刷新后保持。
- **弹性池说明**：loom-serve 的 elastic pool 按**系统内存**（本机 31.6 GB）限制，不是 96 GB 共享显存，
  这也是 37 GB 的 Qwen4 包会报 `model parameters exceed the physical pool budget` 的原因；4B 包可正常加载对话。
- **`/v1/status` 解析**：管理器从真实 `loom-serve /v1/status` 读取模型注册状态与 pool 上限，不再猜测。

### v12（2026-12-11 08:40）：卸载修复 + 渲染稳定性 + 交互加固

- 修复 `POST /api/serve/stop` 500（`'NoneType' object has no attribute 'splitlines'`）：`_port_pids()` 在 GUI 启动的进程下 `netstat` 的 `stdout` 可能为 None，改为 `or ""`；卸载在任何场景（本进程启动 / 接管遗留进程）都可用。
- 模型包列表/侧栏渲染加签名缓存：内容不变时不再每 2 秒重建 DOM，避免点击瞬间元素失效、也降低刷新感。
- 「监控」「对话」「算子工作台」浅色主题补全：`.kb-side`、`.kfile.on`、`.side-head` 等配色与主题一致。
- 启动/卸载全链路实测：加载 Qwen3.5-4B（3.0s 到 ready）→ 对话（26 个 SSE chunk，1.3s）→ `/api/serve/metrics` 有数据 → UI 卸载成功并回到「未启动」。

### v13（2026-12-11 08:45）：加载模型不再弹 cmd 窗口

- 根因：管理器以 `pythonw`（无控制台）运行时，子进程 `loom-serve.exe` 是控制台程序，会新建一个控制台窗口；关闭该窗口会触发 `CTRL_CLOSE_EVENT`，loom-serve 退出 → 模型自动卸载。
- 修复：`serve_start()` 用 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP` 启动 loom-serve —— 不分配控制台、不弹窗、与任何控制台窗口无关；同时保留进程组以便优雅停止。
- 停止逻辑改为「CTRL_BREAK → 4s → terminate → 5s → kill」，避免 DETACHED 下 CTRL_BREAK 失效导致卸载卡顿。
- `start-loom-gui.bat` 缺 exe 时优先用 `pythonw.exe` 启动管理器（无控制台）。
- 实测：加载 Qwen3.5-4B 后无 cmd 窗口出现；`tasklist` 中 loom-serve.exe 正常驻留；管理器「退出管理器」会同时停掉 loom-serve（`_shutdown_all` → `serve_stop`）。

### v14（2026-12-11 09:05）：上下文护栏 + 生成上下文可配置

- **问题**：小上下文模型（如 32k）对话报 `OUT_OF_RANGE ... 125 input tokens and max_tokens=65536 require 65660 stored tokens`。loom-serve 的默认 `max_tokens` 等于模型 `max_output_tokens`（32k 包为 32768），客户端再传大值就会溢出。
- **修复（server.py `_chat_proxy`）**：
  - 缓存模型上下文（`SERVE["context"]`，启动时从 `/v1/status` 取 `context_length`）；
  - 请求未指定 `max_tokens` 或大于上下文时，自动裁剪为 `上下文 - 输入估算 - 64`；
  - 输入本身已超上下文时直接返回 400 中文提示（不再透传 loom-serve 的英文 400）。
- **生成上下文可配置**：设置页新增「生成包上下文 gen_context」（32k/64k/128k/256k/1M），`ggufgen._services_and_presets()` 写入 `presets.chat.execution.context_capacity`，内存估算同步使用该值。已有包需重新生成才会生效。
- 模型卡预算提示改为引擎运行时使用真实弹性池上限（`/v1/status` 的 `retained.limit_bytes`），未运行时才用「显存/内存」估算，并显示具体来源。
---

## v15：OpenAI 兼容 API 与更大上下文（2026-12-11）

### 1. 管理器直接提供 OpenAI 兼容接口
- `GET  http://127.0.0.1:8788/v1/models`
- `POST http://127.0.0.1:8788/v1/chat/completions`（`stream` 可 true/false）

该入口复用界面同一套上下文护栏：`max_tokens` 缺省或超过上下文时自动裁剪为「上下文 − 输入估算 − 64」；输入本身超上下文时返回
`{"error":{"message":"输入超过模型上下文（N tokens）…","type":"invalid_request_error","code":"CONTEXT_OVERFLOW"}}`。
直连 `http://127.0.0.1:18080/v1` 仍然可用，但那是 loom-serve 原生接口，错误信息是英文且不做保护。

### 2. 给模型包换更大的上下文
loom-serve 的可用上下文由包的 `model.json → presets.chat.execution.context_capacity` 决定。改法（已验证 32K → 128K）：
1. 复制包目录（权重用硬链接，不占额外磁盘）：
   `python -c "import os,shutil;src=r'C:\ai\loom-gui\packages\uncensored-q4km';dst=src+'-128k';(os.makedirs(dst,exist_ok=True))"`
2. 改 `model.json` 的 `presets.chat.execution.context_capacity = 131072`（同时改 `model.id`/`name` 以免重名），`llm_config.json` 的 `context_length` 可选。
3. 在界面「模型包」页点该包的「加载」，`/v1/status` 会显示 `context_length: 131072`。
4. 也可以直接在设置里选「生成包上下文」（32K/64K/128K/256K/1M）后用「从 GGUF 生成算子包」重新生成一个新包。

参考值（qwen4exp：kv_layers=10、kv_heads=2、head_dim=256、f16 KV，约 20KB/token）：
32K≈0.6GB、128K≈2.6GB、256K≈5.2GB、1M≈21GB KV。权重 37.4GB + KV 后别超过弹性池上限（当前 63.6GB）。

### 3. 其他
- 接管外部 loom-serve 时也会解析出真实 pid（之前显示 `pid -`）。
- 模型卡「运行约 X GB」改用该包自己的上下文估算（不再一律按 32K）。
### v16 补充：把上下文调到模型原生上限（1M）

- 该 uncensored 包原生上下文 1,048,576，已生成并实测 `uncensored-q4km-1m`：`/v1/status` 返回 `context_length=1048576`，250,000 字符（约 12.5 万 token）输入可正常受理。
- 生成方式与 128K 相同：硬链接复制包目录 → `model.json → presets.chat.execution.context_capacity = 1048576`、`model.id/name` 改名 → `llm_config.json → context_length = 1048576` → 加载。
- 内存参考：KV≈20KB/token → 1M≈21GB，权重 37.4GB，合计约 59GB，接近 63.6GB 弹性池上限；若与其它进程共用内存建议 512K/256K。
- 设置页「生成包上下文」新增 512k 选项。
### v17：503 RESOURCE_EXHAUSTED 的原因与处理（2026-12-11）

现象：`retained state leaves insufficient completion capacity; release a checkpoint, lower max_tokens, or use elastic backing with a larger memory budget`（HTTP 503）。

原因：上下文越大，KV 常驻越多，弹性池里留给「补全/草稿/临时缓冲」的空间越小。
- 1M 上下文：KV≈21.5GB + 权重 37.4GB ≈ 59GB，池 63.6GB 只剩约 4.7GB 余量；大 max_tokens 或高并发时会触发 503，严重时模型会被引擎摘除（registration=failed）。
- 256K 上下文：KV≈5.2GB，合计≈42.6GB，余量≈21GB，稳定得多。

处理（已内置）：
1. 管理器的 `/v1` 兼容层现在把 `max_tokens` 上限压到 8192（`config.chat.max_tokens_cap` 可调），客户端不传也不会再要 1M 的补全预算；
2. 503 RESOURCE_EXHAUSTED 会翻译成中文并附建议；
3. 模型卡在「估算内存 > 池上限 85%」时提示「池余量偏小，长输出可能失败」。

建议：日常 API 用 **256K** 包（`packages/uncensored-q4km-256k`，当前已加载）；确实需要超长输入时再切 1M（`packages/uncensored-q4km-1m`），并控制并发与 max_tokens。

### v18：Agent 调用"只思考、不出正文"（退化回合）的根因修复（2026-12-11）

现象：DSH 等 Agent 客户端接本地 loom 模型时，助手回合只有 reasoning、正文 0 字、无工具调用，bili/ACP 报 `turn degenerated after the continuation nudge`；继续追问仍复现。

根因：管理器的 `/v1/chat/completions` 转发层只复制了 messages/采样参数，**把客户端发来的 `tools`/`tool_choice` 丢掉了**。模型提示里被要求"必须用工具"，却拿不到工具清单 → 只能反复思考、无法产出 tool_call 或正文，回合以空内容结束。

修复：
1. 转发层现在完整透传 `tools`、`tool_choice`、`parallel_tool_calls`；实测两轮工具链路正常：第 1 轮 `finish=tool_calls`，回填 tool 结果后第 2 轮输出正文；
2. 新增 `POST /api/serve/restart`（停止→按上次包重启），用于 GPU 驱动瞬时错误（日志 `DATA_LOSS kernel_queue_refresh_status`，registration=failed）后的恢复；
3. 监控页增加引擎健康提示：检测到模型 registration≠ready 时显示横幅并提供「重启引擎」按钮。

### v19：GPU 瞬时故障（DATA_LOSS 15）自动恢复（2026-12-11）

现象：连续压测（如 10 轮）时偶发 `502 loom-serve HTTP 503: model is unavailable`，监控页横幅提示「模型不可用 / 错误码 15」。引擎日志：
```
IREE HAL device event: type=driver_failure severity=error sequence=0
  driver_failure: status=DATA_LOSS(15) backend_result=0x0000000000000009 message="kernel_queue_refresh_status"
```
这是 AMD 驱动在持续高负载下重置队列（非模型/包问题），引擎会把模型摘除（registration=failed），必须重启引擎才能恢复。

已内置三层自愈：
1. **后台巡检**：管理器每 15s 检查一次，发现模型注册失败且有上次加载的包时，自动停止并重启引擎（`config.serve.auto_recover`，默认开启；冷却 90s，`auto_recover_cooldown` 可调），日志写入 `logs/manager.log`（`[auto-recover] ...`）。
2. **请求内自愈**：`/v1` 转发遇到 503 `model is unavailable` 时，若距上次恢复超过 20s，会先重启引擎再重试该次请求一次。
3. **断流保护**：客户端中途断开时，管理器改为继续读空上游流，避免半路掐断引擎队列引发同类故障。

实测：故障后约 15s 触发恢复、25s 完成重启、40s 内恢复 ready；单次请求在恢复后可自动重试成功。若仍需手动处理，监控页横幅的「重启引擎」按钮或 `POST /api/serve/restart` 均可。

### v20：根治压测崩溃——单会话串行 + 小 prefill（2026-12-11）

**复现**：两个 6 万 token 长上下文请求同时发出（模拟两个 DSH 会话 / 主请求+标题请求并发）→ 99.5s 后双双 502，模型 failed，错误码 15，引擎日志同 DATA_LOSS。单次 18 万 token 的单个请求反而稳定（86s 正常）。

**结论**：触发源是**并发的长 prefill**。`presets.chat.execution.rows=4` 允许 4 个会话并行；两个 6 万 token 的 prefill 同时跑，驱动队列超时重置（DATA_LOSS 15）。

**修复**：
1. 所有模型包 `presets.*.execution` 统一为 `rows=1`、`prefill_capacity=2048`（原 4 / 4096）。引擎改为请求排队：并发请求按到达顺序执行，不会互相挤爆 GPU。
2. `ggufgen.py` 生成/导入新包时固定写入 `rows=1`、`prefill_capacity=2048`，不再继承模板的 4 / 4096。
3. 保留 v19 自动恢复作为兜底（万一仍触发）。

**验证**：
- 修复前：2×60K 并发 → 99.5s 后 502，模型 failed。
- 修复后：2×60K 并发 → 127.9s 两个请求全部成功（串行执行），模型保持 ready。
- 长+短并发（6 万 + 800 token，模拟主请求 + 标题请求）→ 26s 全部成功，模型 ready。
- 代价：并发请求会排队，第二个请求要等第一个结束；单请求速度基本不变。

**如需更高并发**：可把 rows 调回 2 并观察是否复现；`rows=1` 是已验证稳定的配置。

### v21：监控实时化、模型下载/删除、多模型并行、显存预算（2026-12-11）

1. **监控不再卡顿**：新增常驻采集循环 `collect_metrics_loop.ps1`（每 100ms 采样、1s 写 `logs/metrics-latest.json`），`GET /api/metrics` 直接读快照（6s 内有效），不再每次请求都同步跑 PowerShell；并修复 PowerShell 5.1 写出的 UTF-8 BOM 导致 JSON 解析失败、进而 CPU/内存指标为空的问题（`utf-8-sig` 读取 + 采集脚本改为无 BOM 写入，派生 `cpu_util`/`mem_percent`）。
2. **模型下载**：`GET /api/repos/search?repo=hf|ms&q=` 搜索 HF / 魔塔仓库；`POST /api/models/download` {source, repo, file, name} 后台下载并自动落到 `<generated_dir>/<name>/parameter/`；`GET /api/models/download/progress` 轮询进度（已下载字节/百分比/状态）。前端「下载模型」弹窗支持选源、搜索、选文件、进度条，完成后自动刷新包列表。
3. **删除模型**：`POST /api/models/delete` {path}（仅允许删除含 `model.json` 的包目录；运行中的包先卸载）；卡片和侧栏均有「删除」按钮（二次确认）。
4. **多模型并行**：`POST /api/serve/start {packages:[...]}` 一次把多个包传给 `loom-serve --model=` 多次（同进程多模型）；`POST /api/serve/unload {model}` 通过 `POST /v1/models/unregister` 卸载单个模型（仅剩一个时退化为整体停止）。前端「多模型并行」弹窗勾选多个包；卡片/侧栏按已加载模型集合显示「运行中 / 卸载」。
5. **显存预算**：设置页新增「显存预算（GB，留空自动）」，通过 `--memory_bytes=<N>GiB` 传给 loom-serve；修复前未传预算导致 loom-serve 按系统内存 32GB 自建弹性池。显存/内存预算显示为「min(显存, 内存)」，并区分 `memory_source: card`（模型卡官方评估）与 `estimate`（按上下文估算）。
6. 修复 `shutil` 未导入导致删除 500；修复侧栏模型行按钮溢出（grid 布局）。

### v22：删除策略调整（2026-12-11）

按来源区分两种「删除」：

| 包目录位置 | 行为 |
|---|---|
| `packages/`、生成目录（`generated_dir`）、`models/` 之下 | 删除整个目录（含权重文件） |
| 其它路径（额外模型目录、HF 缓存、共享模型目录） | **只移除列表/配置项**，写入 `config.hidden_packages`，不删除任何模型文件（模型可能被其它引擎复用） |

- 外部包的确认弹窗文案会变成「确定从列表移除…只会移除配置信息，不会删除模型文件」，按钮为「确定移除」。
- 设置页新增「已隐藏的模型」列表，可点「恢复显示」（`POST /api/models/unhide`）把包重新加回列表。
- 若需要彻底删除外部目录，请手动删除，或在「模型包目录」中移除该路径后手动处理文件。

## 变更记录 v23（2026-12-11 下午，模板自动下载 + 生成器健壮性）

- **本地无模板时自动下载**：`从 GGUF 生成算子包` 命中「本地没有 arch=xxx 的 Loom 模板包」时，现在会去 Hugging Face `loom-fun` 组织自动检索同架构的 `*-loom` 仓库，下载其 `llm_config.json / weights.loom / tokenizer.json / model.json / program/*` 等到 `templates/<repo>`，随后自动继续生成。首次生成嵌入模型耗时约 1 分钟（含下载）。
- **原地升级导入包**：已导入但没生成算子的包，再次生成时不再报「输出目录已存在」，而是原地补上 `program/` 与 `loom_config` 并提示「已原地升级为算子包」。
- **同源重复生成 = 覆盖**：同一 GGUF 再次生成时用 `. __new / . __old` 原子替换旧包（不再生成 `-loom2` 副本）；不同来源同名文件仍用 `-loomN` 避免互相覆盖。覆盖时对被杀毒/索引占用的文件做 6 次退避重试，解决偶发 `WinError 32`。
- **量化/服务类型提示**：模板按 Q4_K_M 生成而当前 GGUF 是 Q8_0 等格式时，控制台会警告「加载时可能因量化不匹配被引擎拒绝」；嵌入模型会额外提示「生成的 chat 包只用于验证算子」。
- **已知限制（重要）**：Loom 暂无 `embedding` 服务类型，`Qwen3-Embedding` 这类嵌入模型的 GGUF 生成出的 chat 包在加载时会被引擎拒绝（权重 entry 尺寸与模板策略不符，如 `token_embd.weight requires 319065600 bytes ... entry has 165015872`）。真正的任意架构/量化移植仍需 `loom-port-llm` 工作流；GUI 的生成器定位是「同架构 + 同量化族」的快速复用。


## 近期更新 v24：视觉包、llama.cpp 后端、生成器增强（2026-12-11 下午）

### 视觉（多模态）包
- 支持把 `mmproj-*.gguf` 接进 Loom 聊天包：`services.chat.components.image` + `parameters.vision.files`。
- 生成器新增显式投影器：`POST /api/models/generate` 的 `mmproj` 字段（如 `.../mmproj-F16.gguf`），会自动：
  - 复制投影器到 `parameter/mmproj-F16.gguf`（节省空间用硬链接）；
  - 在 `model.json` 写入 `services.chat.components.image`、`parameters.vision.files`；
  - 卡片 `features.image=true`。
- 实测：Qwen3.5-4B 包接入 `Qwen3.5-4B-MTP/mmproj-F16.gguf`（672 MB）后，`/v1/models` 显示 `in=['text','image']`，发图提问可正确识别（红圆示例）。

### llama.cpp 后端（可选）
- 设置页新增「推理引擎」：`loom`（默认，AMD 原生，吞吐约为 llama 的 2 倍）或 `llama`（兼容 GO 后端）。
- llama-server 自动探测：`C:\Users\sft33\.cache\lemonade\bin\llamacpp\rocm-stable\llama-server.exe`、`C:\ai\_gufo_lm\llama-server.exe`；也可在设置里手动指定。
- 启动参数：`-m <主GGUF> -c <上下文> --host 127.0.0.1 --port <serve_port> -ngl 999 --alias <包名> --parallel 1`；`/health` 就绪检测，`/v1/models` + `/v1/chat/completions` 均走 OpenAI 兼容。
- 切换后状态栏显示「llama 运行中」，模型卡「加载」按当前引擎启动；loom 与 llama 共用同一端口，切换前自动停旧进程。

### 生成器增强
- 自动下载同架构模板：本地 `templates/` 无匹配时，从 `loom-fun` 组织检索 `*-loom` 包拉取（缓存到 `templates/<repo名>`）。
- 导入包原地升级：导入的纯 GGUF 包再次生成时直接补算子，不再新建 `-loom` 重复目录。
- 同源重复生成原子替换（`.__new` → `.__old` 交换），并在文件被占时退避重试。
- 串行锁 `GGUF_GEN_LOCK`：并发生成排队，避免模板缓存冲突。
- 量化正则补齐 `Q4_K_XL` 等。

### 已知限制
- Loom 没有 Qwen3-Embedding 的 embedding 程序包，Qwen3-Embedding-0.6B 目前只能生成算子包，加载会被引擎拒绝（`token_embd.weight` 尺寸不匹配）。DSH 知识库所需的向量服务建议先用 OpenAI/兼容 API 或等 loom-port-llm 移植结果。
- 视觉模型在同一 GGUF 架构下可用；非 `qwen3vl_merger` 家族的投影器暂不支持。

## 近期更新 v25：嵌入服务（/v1/embeddings）

- 新增 OpenAI 兼容 **`/v1/embeddings`**：管理器直通当前引擎（无需另开进程）。
- **llama 引擎原生支持嵌入**：加载 embedding 包（目录名/模型名含 embed，或 model.json 声明 `kind:embedding`）时自动追加
  `--embedding --pooling last --embd-normalize 2`；实测 Qwen3-Embedding-0.6B-Q8_0 返回 **1024 维**向量。
- 用法：设置里把引擎切到 `llama` → 模型包页加载 `Qwen3-Embedding 0.6b` → `POST http://127.0.0.1:8788/v1/embeddings {"input": "..."}`。
- loom 引擎暂无 embedding 程序包（loom-fun 未发布，需用 loom-port-llm 移植）；在迁移完成前，**嵌入走 llama 引擎、聊天走 loom 引擎**即可（两者共用端口，切换前自动停旧进程）。

## v26（2026-12-11）：加载回归修复与多模型

- **修复：切回 loom 后加载失败**（`runtime/src/iree/hal/driver_registry.c:407: NOT_FOUND; no driver 'llama' registered`）
  - 原因：llama 引擎启动时把状态 `device` 写成 `llama`，前端把它回填到设备下拉框；切回 loom 后请求带上 `device:"llama"`。
  - 修复：前端只在 device 含 `://` 时才回填；`/api/serve/start` 对不含 `://` 的 device 一律回落到设置里的 `device`（默认 rdna://0）。
- **修复：单模型经 `{packages:[...]}` 调用时未带 `--model`**（引擎空启动、90 秒后报"内存池预算"误导性错误，见 15:38 的 `ready models:0` 日志）
  - 修复：`serve_start` 把单元素 packages 规范化为单模型路径，正确附加 `--model` 与 `--preset`。
- **修复：模板选错导致生成包被删掉投机头**（`unknown parameter scope 'draft'`）
  - 原因：`find_template` 只按目录顺序取第一个同架构模板，qwen35 有两个模板（2B/4B），可能选中没有 DFlash 投机头的 2B 模板，导致 `draft` 被移除、而模板程序仍引用 draft scope。
  - 修复：按 `hidden/layers/vocab/kv_heads` 与 GGUF 元数据打分选模板，并加分"模板自带投机器"的候选。
- **多模型并行**：`/api/serve/start {"packages":[p1,p2]}` 可同时注册多个包；实测 qwen35-4b + 第二个同源小包（两个 ready）且各模型按 id 路由对话正常；受系统内存约束，同时只装得下约一个 37GB 级模型 + 若干小模型。
- 清理：测试产生的临时包已删除（drafttest / drafttest2 / apitest-draft / reldir-test / absdir-noMM / qwen35-4b-vl2 / qwen35-4b-b）。

## v27：界面整修（2026-12-11 晚）

- **设置页布局**：`#tab-settings` 改为「滚动区 + 固定底栏」两段式，保存/退出按钮移出滚动容器（`settings-foot`），彻底解决按钮压在列表上的问题；同时修正 `#tab-settings` 的 `display` 优先级（此前 id 选择器覆盖 `.tab-panel{display:none}`，导致设置内容渗透到其他页面）。
- **已隐藏模型列表**：行内容改为内联样式渲染（保证在任何主题/层叠顺序下都可见），路径省略号 + 「恢复显示」按钮。
- **对话页排版**：助手消息改为纵向（思考过程整宽、正文气泡整宽），不再左右挤压；思考框加边框与折叠三角。
- **浅色主题**：算子工作台左侧 GGUF/模板列表、隐藏模型行、设置底栏全部补浅色样式；深色保持原样。
- 排查记录：隐藏列表「看不见」的根因是 CSS 层叠覆盖了行内布局（行仍存在于 DOM/a11y 树），改为内联样式后可见。

## v28：吞吐会话图表修复（2026-12-11 晚）

- **黑块根因**：`<polyline>` 未设置 `fill`/`stroke`，SVG 默认 `fill:black`、`stroke:none`，于是折线被填充成一块黑色多边形。
- 改为：折线 `fill="none"` + `stroke="currentColor"`（颜色取主题强调色），并叠加一条同色渐变面积（`<linearGradient>`，不透明度 0.28→0.02），深色/浅色主题都自适应。
- 服务端吞吐改为 **10 秒滑动窗口平均**：原来按「两次轮询差 / 时间差」计算，浏览器 2s 轮询经常恰好落在两次采样之间，长期显示 0 tok/s；现在保留 45s 采样历史，窗口内无新增才开始衰减。
- 说明：loom-serve 的 `input_tokens_total` 在解码阶段也会随生成 token 增长（每个生成 token 会作为下一步输入），所以生成期间「输入 tok/s」与「输出 tok/s」数值接近，属引擎统计口径，不是显示错误。
- 实测：生成中显示 17–30 tok/s，曲线为绿色折线 + 渐变填充；空闲后平滑回落到 0。

## v29：修复「运行中」卡片错位（点 1M 却显示 128K 在跑）

- 现象：点「Qwen4-35B-A3B-Uncensored (1M)」的加载，引擎里实际注册的是 `uncensored-q4km-1m`（`/v1/status` 可见），但界面把「运行中/卸载」标在了 128K 卡片上。
- 根因：管理器重启/切换模型后内存态 `SERVE["pkg"]` 可能停留在上一次启动的包路径；前端 `loadedPkgKeys()` 优先信任 `serve.pkg`，于是按陈旧路径点亮卡片。
- 修复：
  - `server.py serve_status()`：进程存活时用 `/v1/status` 里实际注册的模型 id 反查包路径，校正 `SERVE["pkg"]`/`base["pkg"]`（以引擎实际状态为准，而不是内存记忆）。
  - `web/app.js loadedPkgKeys()`：优先按 `serve.models[].id` 逐一匹配包目录/id，`serve.pkg` 仅在模型列表为空时兜底。
  - `startServe()` 切换模型的确认改用站内统一确认框（`confirmDialog`），不再弹浏览器原生 confirm。
- 验证：依次切换 1M → 128K → 1M，`/api/serve/status` 的 `pkg`、`models[].id`、`context_length` 三者一致；界面「运行中」跟随实际模型。

## v30：维护性加固（2026-12-12）

按 AUDIT.md 的结论只做低风险项，不做模块拆分：

- **git 基线**：`git init` + `.gitignore`（排除 logs/ packages/ models/ templates/ _attic/ WebView2 用户数据），首个提交为当前可用状态。
- **清理**：把 36 个补丁脚本、`.bak`、临时探针与旧日志移入 `_attic/`（已 gitignore），避免误运行补丁脚本改坏代码。
- **日志轮转**：`_rotate_logs(keep=20)`，管理器启动与每次引擎停止后各执行一次；实测把 logs/ 从 119 个降到 25 个。
- **收窄吞错**：`_body()` 请求体解析失败、`_autoheal_loop` 巡检异常、`serve_start` 切换探测/读取 context 失败，改为写 `logs/manager.log`（原来静默 pass）。其余防御式 `except` 保持原样。
- **删除死代码**：`_probe_serve`（无调用者，已被 `_probe_status` 取代）。
- **新增 `smoke_test.py`**：13 项冒烟（静态页、10 个关键 GET 端点、引擎状态字段、一次真实对话；模型 preparing 时自动跳过对话）。

```bat
python smoke_test.py            REM 默认 http://127.0.0.1:8788
python smoke_test.py --no-chat  REM 只测接口
```

## v31：输出上限分层（2026-12-12）

「达到最大输出上限」不是 DSH 单独决定的，而是**最紧的那一层预算**在起作用。本项目涉及三层：

| 层 | 位置 | 默认值 | 行为 |
|---|---|---|---|
| DSH 模型配置 | `~/.dsh/profiles/desktop/cordis.patch.yml` 的 `maxTokens` | 8192 | DSH 按此算输出预算；ACP 代理用 `window = contextWindow − maxTokens` |
| 管理器 `/v1` 代理 | `config.json` 的 `chat.max_tokens_cap` | 原 8192，现 32768（0=不限） | 会把客户端请求的 `max_tokens` 静默压到该值，**这是最容易被误当成“模型上限”的一层** |
| loom-serve | 包内 `presets.chat.max_tokens` | 65536 | 引擎在收到 `max_tokens` 处停止，返回 `finish_reason: length` |

本次改动：

- `chat.max_tokens_cap` 默认 8192 → **32768**，并支持 `0 = 不额外限制`（只受上下文剩余额度约束）。
- 设置页新增「单次生成上限 max_tokens_cap」输入框（原来这个键只能改配置文件）。
- 真裁剪时写一条日志：`max_tokens 被裁剪：请求 X -> Y（cap=…, avail=…）`，以后“为什么被截断”可直接查 `logs/manager.log`。
- DSH 侧 `uncensored-q4km-1m` 的 `maxTokens` 8192 → 32768（备份 `cordis.patch.yml.bak-maxout`；**需重启 DSH 生效**）。

注意：1M 包单请求 32k 输出在 17 tok/s 下约 30 分钟，且长连续生成可能触发 GPU `DATA_LOSS`（错误码 15）；追求稳定建议 8k–16k。

## v32：监控页新增「引擎面板」（对标 loom-serve 自带 /dashboard/ 的中文版）

- loom-serve 自带的 `http://127.0.0.1:18080/dashboard/` 是英文实时看板（前端走 WebSocket `loom.observe.v1`），管理器不复刻它的推送协议，改为 2 秒轮询 `GET /v1/status` + `GET /metrics` 做中文对照版。
- 新接口 `GET /api/engine/dashboard`：返回 worker_count / model_capacity / connection_capacity / pools（retained 的 limit·committed·cached·peak）/ devices / models（id·context_length·max_output_tokens·registration）/ throughput·activity。
- 监控页新增「引擎面板」区块（位于四个环形仪表下方、服务与硬件上方）：
  - 三块指标：输出吞吐（tok/s，附输入吞吐与请求/s）、请求与队列（活跃/排队 · 完成数 · 平均延迟）、弹性内存池（committed/limit 进度条 + 缓存/峰值）；
  - 模型表：模型 / 状态（ready·preparing·failed 配色）/ 上下文 / 输出上限（引擎原生值）；
  - 页脚：设备名（driver/backend）· 工作线程数 · 连接上限；
  - 引擎未启动时显示「引擎未启动」，不阻塞其他卡片。
- 深色/浅色主题均已适配（`html[data-theme="light"]` 覆盖）。

## v33：下载器重写（分片并发 + 断点续传 + 停滞重试），进度条显示速度/ETA

**问题**：从魔塔下载 6 GB GGUF 时长时间「没有进度」。实测原因两层：

1. **单连接被限速**：旧实现是单线程 `urllib` 流式下载，本机对该 CDN 连接只有约 **51 KB/s**（6 GB 要 30 多小时）；换新连接同一文件可达 3 MB/s+，说明是连接级限速/劣化，不是网络整体问题。
2. **进度显示看不出变化**：前端只显示「X.Y / Z.Z GB」（1 位小数），51 KB/s 下 0.1 GB 要 30 分钟才跳一次，看起来就像卡死。

**改法**：

- `ggufgen.download_file` 重写：先用 `Range: bytes=0-0` 探测总大小与 Range 支持，支持则按 **8 分片并发**拉取（每片独立连接、`seek` 写同一 `.part`），实测本机 **23–34 MB/s**（约 1000 倍）；不支持 Range 时自动退回单流。
- **断点续传**：进度写入 `<file>.part.json`（每片 start/end/done），中断后重下同一文件从已完成偏移继续。
- **停滞重试**：单连接读超时 25 s 视为停滞，从当前偏移重连，最多 4 次；单流失败自动升级为分片。
- `server.py` 下载线程新增可观测字段：`source / repo / relpath / speed`（指数平滑）/ `started / at`，开始与失败都写 `logs/manager.log`。
- 前端进度条改为：`已下载 / 总大小（百分比）· 速度 · 剩余时间`，例如 `2.31 / 5.54 GB（41.7%）· 24.8 MB/s · 剩余 2 分 10 秒`。

**验证**：`unsloth/Qwen3.5-4B-GGUF :: Qwen3.5-4B-UD-Q8_K_XL.gguf`（5.54 GB）分片下载 210 秒完成（约 27 MB/s），文件大小与远端 `Content-Length` 一致（5,952,048,288 字节），随后自动导入为模型包。

### v33 补记（进度显示修复）

- **进度文案**：原来 `X.Y / Z.Z GB  GB（%）` 重复了 GB；现格式为 `文件名 · 已下载 / 总大小（百分比）· 速度 · 剩余时间`，例如 `mmproj-BF16.gguf · 0.24 / 0.63 GB（38.5%）· 1.7 MB/s · 剩余 3 分 55 秒`。
- **刷新恢复**：进度轮询抽成 `watchDownload()`；打开「下载模型」弹窗时若后端仍有下载在跑，会自动恢复进度条（页面刷新/关闭弹窗都不再丢失进度显示）。
- **辅助文件**：`.gguf` 里 `mmproj-*`、`mtp-*` 只下载、不自动建包，完成后提示「已下载（辅助文件，不生成模型包）」。
- 校验：`/api/models/download/progress` 返回 `speed/eta/source/repo/relpath`，浏览器实测弹窗显示 `mmproj-BF16.gguf · 0.24 / 0.63 GB（38.5%）· 1.7 MB/s · 剩余 3 分 55 秒`。

## v34：下载慢的根因是"来源值没归一"（2026-12-12 晚）

- **魔塔请求实际走的是 HuggingFace 链接**：前端传 `source="ms"`，`ggufgen._dl_url()` 只认 `"modelscope"` → 一直用 `huggingface.co` 直链（`.part.json` 里的 url 可证），单连接 0.76 MB/s。
- 修复：新增 `_norm_source()`（`ms`/`modelscope`/`魔塔` 等 → `modelscope`），全部来源判断统一走它；魔塔直链改为官方 `https://modelscope.cn/models/<repo>/resolve/master/<file>`（保留旧 API 形式备用）。
- 实测：魔塔直链单连接 **25–39 MB/s**（2.74 GB 约 70 秒），HF 单连接 0.76 MB/s；多连接分片在两家 CDN 上都会被打到 0 字节，故默认单连接 + 断点续传。
- 「100% 卡住」：完成/辅助文件两条分支只置 `done:True` 未复位 `active` → 前端永远转圈且拒绝新任务；已补 `active:False, speed:0.0`，新增 `GET /api/models/download/reset`。
- 模型列表去重修复：此前按 `model.id` 去重，导致同名不同量化的包（如 `Qwen3.5-4B` 的 Q4_K_M / Q8_K_XL）只显示一个；改为仅对同一 HF 缓存仓库的多个 snapshot 去重，同名不同量化包显示为 `Qwen3.5-4B (Q4_K_M)` / `Qwen3.5-4B (Q8_K_XL)`。
- 量化识别支持 `Q8_K_XL` 这类长后缀。

## v35：魔塔仓库搜索修复（2026-12-12）

- 现象：把来源归一化到 `modelscope` 后，魔塔模式搜不到任何结果（此前"能搜到"其实是误走了 HuggingFace 搜索）。
- 根因：魔塔官方搜索接口 `POST /api/v1/models` 现已要求登录（返回 `user not logged in`）；GET 形式的 `GET /api/v1/models?Search=` 与 `/api/v1/dolphin/models*` 均 404。匿名可用的是**仓库详情**与**文件列表**接口。
- 修复策略（`ggufgen.search_repo`）：
  1. 查询词含 `/`（如 `unsloth/Qwen3.5-4B-GGUF`）→ 直接用详情接口校验，命中即返回单条（`exact`）。
  2. 有魔塔 Token（设置页新增 `ms_token`）→ 走官方搜索。
  3. 无 Token → 用 HuggingFace 检索，再逐个用魔塔详情接口核对存在性，只保留魔塔上真实存在的仓库，并在弹窗顶部提示"魔塔搜索接口需登录，已用 HF 检索并逐个核对魔塔存在性"。
- 结果只保留含 GGUF 的仓库（按 `gguf` 标签过滤），点击后文件列表走 `GET /api/v1/models/<repo>/repo/files`（匿名可读，实测 29 个文件）。

## v36：生成算子改为原地升级（2026-12-12）

- 现象：在卡片上点「生成算子」再点「生成算子包」，模型列表里会**多出一张卡片**，原有的缺算子卡片还在。
- 根因：卡片按钮只是把 GGUF 路径填进算子工作台，提交时前端没带包目录、后端拿不到原包路径，于是按 GGUF 文件名重新推导 slug → 另建了一个同名新包。
- 修复：
  1. `server.py` `_models_generate()`：请求体无 `name` 时，从 GGUF 路径向上找含 `model.json` 的祖先目录，沿用**包目录名**作为目标 → 原地升级；
  2. `web/app.js`：卡片「生成算子」记录来源包（`S.genPackage`），提交时带上 `package`；路径不属于该包时自动忽略；
  3. `ggufgen.py` 增加 `_pkg_main_gguf()` / `_same_weights()` 防护：只有**同一份权重**（同 inode 或同名同大小）才原地升级，否则另建 `<slug>-loomN` 并提示「同名目录里的权重与本次源文件不同」，避免覆盖其他量化的包；
  4. 修复重复执行时 `mmproj`/`mtp` 硬链接重复告警（已存在同大小文件视为已链接）。
- 顺带修掉的数据问题：`packages/Qwen3.5-4B` 之前被误覆盖成 Q4_K_M，已按 `Qwen3.5-4B-UD-Q8_K_XL.gguf` 重新生成（6.2 GB，算子 ✓）；卡片现在区分显示 `Qwen3.5-4B (Q8_K_XL)` / `(Q4_K_M)`。
- 实测：导入一个缺算子包 → 卡片显示「算子 ✗」+「生成算子」；点按钮 → 工作台预填路径 → 生成后**同一张卡片变成「算子 ✓」**，列表数量不变；重复生成走「已存在且同源：已重新生成（覆盖）」。

## v37：4B 模型加载失败排查与修复（2026-12-12）

用户反馈两个 4B 包都加载不了。定位出三个独立问题：

1. **上下文超上限**（两个包都有）：生成时 `gen_context` 配成了 524288，写入 preset 的 `execution.context_capacity=524288`，loom-serve 硬上限是 262144，报
   `llm requires pooled epochs without MTP, at most 128 shapes and a context of at most 262144`。
   修复：`ggufgen._clamp_ctx()` 把上下文夹到 `min(gen_context, 模型原生上下文, 262144)`；生成配置改回 262144。
2. **权重不是官方文件**：`models/downloads/Qwen3.5-4B-Q4_K_M.gguf` 是 2,834,975,040 字节，而 unsloth 官方（`unsloth/Qwen3.5-4B-GGUF@e87f1764`）是 2,740,937,888 字节——同名不同源，导致
   `weight 'blk.4.attn_qkv.weight' requires 14417920 bytes ... entry has 11796480`。
   修复：从魔塔（与 HF 逐字节同尺寸）重新下载官方 Q4_K_M（39 MB/s），重建包后**加载成功、对话正常**。
3. **量化与模板不匹配**：qwen35 模板的权重策略是按 **Q4_K_M** 生成的，喂 Q8_K_XL 虽然能注册成功，但输出全是 `!!!!!`；喂 UD-Q4_K_XL 则直接报 `blk.12.ffn_gate.weight` 尺寸不符。
   修复：`ggufgen.generate()` 增加量化守卫——模板量化与目标 GGUF 量化不一致时**直接拒绝生成**并给出可读原因（`can_force`），算子工作台新增「允许量化不匹配（可能不可用）」勾选框强制放行；拒绝时清理半成品目录。

结果：两个 4B 包里只有 Q4_K_M 能在 qwen35 模板下正常工作，Q8_K_XL / UD 变体已删除（保留会一直是坏卡片）；当前 4B 卡片「算子 ✓ / 配置 ✓ / 权重 ✓」，加载后 `finish_reason=stop`，回答正常。

## v38：托盘行为整改（2026-12-13）

用户要求：① 常驻**系统托盘**（不是任务栏）；② 点 X 只隐藏、**不卸载模型**；③ 从**托盘退出**时自动卸载所有模型。

- **根因**：桌面壳在某些启动方式下以低完整性运行（日志里的 `IL=1000`），旧代码遇到低完整性就跳过创建托盘图标，退化到"最小化到任务栏"；再次关闭时又直接退出，且退出流程只关管理器、不卸载模型。
- **修复**：
  - 托盘图标**总是尝试创建**（`BuildTray: ok IL=…`），只有真正失败才 `trayFailed`；`TrayUsable()` 不再看完整性级别。
  - 点 X：`e.Cancel=true` → `Hide()` 到托盘（气泡提示"已最小化到托盘，右键托盘图标退出"）；托盘不可用时退化为最小化任务栏并提示，**绝不静默退出**。
  - 托盘右键「退出」：先 `POST /api/serve/stop`（卸载所有模型，日志 `serve stop ok (models unloaded)`），再 `/api/manager/shutdown`，最后清理计划任务与残留进程；全程在前台线程执行，避免半途退出。
  - 恢复窗口时若管理器已停，会自动重新拉起。
  - 新增兜底：**Ctrl+Alt+L** 全局热键随时呼出管理台（防止托盘图标被系统收纳后找不到入口）。
- **验证（低完整性实测）**：`BuildTray: ok IL=1000` → 点 X → `MinimizeToTray: hidden, tray visible=True`，进程存活、`MainWindowHandle=0`、模型仍在运行；`Ctrl+Alt+L` 成功唤回窗口；等价退出序列（serve/stop + manager/shutdown）后 8788/18080 均释放。
- 注意：请**双击桌面版 exe**（或 `开始菜单/Loom Console`）启动，这样是正常完整性；从沙箱终端里直接拉起可能仍是低完整性，但托盘同样会创建。

## v39：托盘图标修复（完整性标签 + 中完整性安装位置，2026-12-13）

**现象**：点 X 能隐藏、Ctrl+Alt+L 能召回、模型也在跑，但**托盘区看不到图标**。

**根因（两层）**
1. `C:\ai\loom-gui` 下的文件带 **Low 完整性标签**（沙箱写文件留下的 `Mandatory Label\Low Mandatory Level:(I)(NW)`），Windows 会按可执行文件的标签把进程降为低完整性（日志 `BuildTray: ok IL=1000`）。**低完整性进程调用 Shell_NotifyIcon 会被系统静默丢弃**——托盘图标创建"成功"但根本不出现。
2. 低完整性下 `PromoteTrayIcon` 写注册表也被拒（`不允许所请求的注册表访问权`），即使图标进了通知区也会被折叠到"隐藏的图标"浮层。

**修复**
- 桌面壳**安装到 `%LOCALAPPDATA%\LoomConsole\`**（无 Low 标签 → 进程以 Medium IL=2000 运行）；
- 该目录放 `loom-root.txt`（内容 `C:\ai\loom-gui`）指向应用目录；外壳已支持 `loom-root.txt` / 环境变量 `LOOM_GUI_ROOT`，不再依赖"exe 在应用树里"；
- 安装目录需带 `Microsoft.Web.WebView2.Core.dll`、`Microsoft.Web.WebView2.WinForms.dll`、`WebView2Loader.dll`（缺了会弹"启动失败：未能加载程序集"）；
- 新增桌面快捷方式「Loom Console」；`start-loom-gui.bat` 优先启动新位置。

**验证**：计划任务以 Limited 身份启动 → 日志
`BuildTray: ok IL=2000` / `PromoteTrayIcon: 12179169818450577706` / `RegisterHotKey Ctrl+Alt+L = True`，
任务栏托盘区**出现幽灵图标**（loom.ico 就是青色小幽灵），点 X 隐藏、热键召回均正常。

**注意**：`C:\ai\loom-gui\desktop\Loom Console.exe` 仍是低完整性副本，**请从桌面快捷方式或 `%LOCALAPPDATA%\LoomConsole\` 启动**；如需彻底修掉旧副本，需要管理员执行
`icacls "C:\ai\loom-gui" /setintegritylevel (OI)(CI)Medium /T`。

## v40：正式安装包（NSIS）

用 NSIS 3.11（便携版，源在 `installer/nsis-3.11-portable.zip`）构建：

```
installer/
  LoomConsole.nsi          # 安装脚本（per-user，装到 %LOCALAPPDATA%\LoomConsole）
  stage/                   # 打包内容：Loom Console.exe + WebView2 DLL x3 + loom.ico + README.md
  build-installer.ps1      # 一键构建
```

产物：`C:i\_installer\LoomConsole-Setup-1.0.0.exe`（约 320 KB，含向导/卸载/开始菜单/桌面快捷方式）。

安装脚本做的事：
- 以**当前用户**安装（`RequestExecutionLevel user`，不弹 UAC）到 `%LOCALAPPDATA%\LoomConsole`；
- 复制 exe、`Microsoft.Web.WebView2.Core.dll`、`Microsoft.Web.WebView2.WinForms.dll`、`WebView2Loader.dll`、`loom.ico`、`README.md`；
- 若已有 `loom-root.txt` 保留不动，否则自动探测 `C:\ai\loom-gui\server.py` 并写入该路径（找不到则写安装目录）；
- 桌面 + 开始菜单快捷方式，注册到「应用和功能」（HKCU Uninstall，含 QuietUninstallString）；
- 安装时检测 `python` 与 WebView2 Evergreen 运行时，缺失则提示（不阻断）；
- 卸载时先 `POST /api/serve/stop` 卸载所有模型、再 `POST /api/manager/shutdown` 关后端，最后结束客户端进程；**不删除模型目录**。

注意：沙箱写出的安装包自身带 Low 完整性标签，双击会被降级；安装包已复制到桌面（复制动作会重贴 Medium 标签），请从桌面运行。

## v41：独立安装包 1.1.0 + 组件自动检查/升级（2026-12-13）

- **独立安装包**：`installer` 由「只装外壳」升级为自带运行时的完整包（NSIS 3.11 便携版构建）。
  - 安装目录 `%LOCALAPPDATA%\LoomConsole`：`Loom Console.exe` + WebView2 DLL + `app\`（server.py、ggufgen.py、web、kernels\templates、collect_metrics.ps1）+ `python\`（Python 3.12 embeddable）。
  - 安装时用自带 python 跑 `app\init_config.py` 生成 `config.json`：自动填入 HF 缓存目录、已有的生成目录、Lemonade 里的 loom 运行时目录；之后可在设置页改。
  - 覆盖安装前先 `taskkill` 旧客户端，避免「无法写入文件」；版本 1.0.1 → 1.1.0。
  - 卸载会先 `/api/serve/stop` 卸载模型、`/api/manager/shutdown` 关后端，再删 `app\`/`python\`/`data\`，**不删模型文件**；HKCU 卸载项 + 桌面/开始菜单快捷方式齐全（设置里可见「Loom 管理台 1.1.0」）。
  - 外壳启动顺序改为：**安装目录自带 python 直启** → 任务计划 → cmd start（任务计划在受限调用方下会 PermissionDenied，直启更可靠）。
- **组件与更新**（设置页）：检测 `loom-serve` 与 `llama-server` 版本、与 Lemonade 上游 recipe 版本对比，提供「检查更新 / 升级」。
  - 后端：`GET /api/components`、`POST /api/components/upgrade`；版本对比取 Lemonade `GET /api/v1/system-info` 的 `recipes.<loom|llamacpp>.backends.<hrx|rocm>.version`，升级调 `POST /api/v1/install {recipe, backend}`。
  - 前端：「组件与更新」表格 + 状态标签（已是最新/可升级）+ 检查按钮 + 升级按钮（3s 轮询 40 次）。
- 验证：安装到 `C:\ai\_installer\_full_test` 后用自带 python 起后端（`_full_test\python\pythonw.exe -u _full_test\app\server.py`），`/api/version` 正常；X 关闭 → 窗口隐藏、进程与后端存活、模型不卸载。
- 已知限制：沙箱内无法以「正常权限」启动进程（IL=1000），托盘图标是否显示需用户双击桌面快捷方式实测；已提供 `Ctrl+Alt+L` 全局热键保底（并在托盘不可用时保持进程存活）。

### 安装包 1.1.1（独立版，构建与验证）

- 构建：`powershell -NoProfile -ExecutionPolicy Bypass -File installer\build-installer.ps1`（自动解压 NSIS 3.11 与 Python 3.12 embeddable，暂存 stage 后调 makensis）。
- 产物：`C:\ai\_installer\LoomConsole-Setup-1.1.1.exe`（约 9.6 MB），并复制到桌面。
- 已修正：卸载不再只删文件——`un.onInit` 里 `SetShellVarContext current`，并把 `DeleteRegKey` 提前到删目录之前；安装前 taskkill 旧客户端，覆盖安装不再报「无法写入文件」。
- 已验证（安装到临时目录）：文件齐全（`app\` 1.5 MB、`python\` 3.12）、`config.json` 由自带 python 生成（HF 缓存 + 已有生成目录 + Lemonade loom 路径）、`/api/version` 由 `_full_test\python\pythonw.exe -u _full_test\app\server.py` 提供；X 关闭 → 隐藏到托盘、进程与后端存活。
- 沙箱限制：本环境只能用低完整性（IL=1000）起进程，托盘图标在低完整性下会被系统拦掉（`PromoteTrayIcon` 注册表被拒）；用户从桌面快捷方式（正常完整性）启动时应可见，已加 `Ctrl+Alt+L` 热键保底。

## v42：修复「启动管理台时同时弹出 Chrome 窗口」（2026-12-13）

- 现象：双击桌面快捷方式，除了 Loom 管理台窗口，还会额外弹出一个默认浏览器（Chrome）窗口，打开的正是 `http://127.0.0.1:8788/`。
- 根因：`server.py` 的 `main()` 里有一段历史逻辑——启动 0.8 秒后调用 `webbrowser.open()` 打开管理台页面（当时为命令行使用方便加的）。桌面客户端用 WebView2 内嵌显示，后端再弹一个浏览器就重复了。
- 修复：
  1. `server.py` 改为**默认不打开浏览器**，只有显式 `--open-browser` 才弹（命令行手动调试用）；`--no-browser` 仍然兼容。
  2. `LoomManager.cs` 的三条后端启动路径（`SpawnDirect` / `SpawnViaTask` / `SpawnViaCmd`）全部追加 `--no-browser`，这样即使是旧的 1.1.x 后端也不会再弹浏览器。
- 验证：`pythonw.exe -u "<dir>\server.py" --no-browser` 启动后 8788 监听正常，Chrome 进程数前后不变（6 → 6）。
- 安装包升到 **1.1.2**（9,584,976 B），桌面只保留这一个安装包。
- 说明：如果以后仍看到疑似浏览器窗口，先看进程名——WebView2 用的是 `msedgewebview2.exe`（系统 Edge 内核，正常）；`chrome.exe` 才是外部浏览器。

## v43：MTP 过滤 / 导入目录 / 全链路冒烟（2026-12-13）

**用户反馈的两个 bug 根因**

1. **导入目录找不到模型**：`_models_import` 只接受 `.gguf` 文件路径，传目录直接拒绝；而「检查」和「生成」按钮也无视目录。修复：新增 `_pick_main_gguf()`（目录里挑体积最大的主权重，排除 mtp-/nextn-/mmproj/dflash），导入、检查、生成三个入口统一走它，所以现在传 GGUF 文件或整个包目录都行。
2. **生成算子后加载"先 running 后失败"**：模型自带的 `mtp-Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf` 是 Q4_K_M（file_type=15），被当作独立 MTP 头写进卡片；loom 的 nextn 头必须是 f16 几何，注册时报
   `weight 'blk.40.nextn.eh_proj.weight' requires 8912896 bytes ... entry has 4718592`。loom 的注册是异步的，所以状态先显示 running、片刻后 failed。修复：`ggufgen` 只接受 `file_type ∈ {0,1,7,32}`（F16/BF16/F32/Q8_0）的 MTP 头，其余忽略并给出 warning；全被忽略时写 `mtp: []` 并注明"投机解码已禁用"。同名包/重复导入也不再报 `WinError 183`（已存在则跳过硬链接、原地升级而非新建）。

**全链路冒烟测试**：新增 `smoke_full.py`，29 项覆盖——配置/设备/包列表/看板/组件、导入（文件、目录、重复导入）、生成（force，校验 `services/presets/context_capacity/draft_depth`）、卸载→加载→等 ready→对话→再卸载、算子模板与编译、仓库检索、清理。
用法：`python smoke_full.py`（默认打 8788，`--base`/`--gguf`/`--keep` 可调），退出码 0 全过、1 有失败、2 无法运行。当前结果 **29/29 通过**。

**安装包 1.1.3**：lzma 压缩时报 `Internal compiler error #12345`（mmap 尺寸），改用 zlib；产物 `LoomConsole-Setup-1.1.3.exe`（11.7 MB），已放桌面。注意：安装器以当前用户权限运行、会先结束正在运行的客户端；沙箱低完整性下无法验证静默安装，请在自己桌面双击安装。

## v44：首次运行自适应（2026-12-13）

以前 `DEFAULT_CONFIG` 里写死了我这台机器的 `C:\Users\sft33\.cache\...`，换台电脑装完会出现"找不到 loom、列表全空"。现在改成运行时探测：

- `_detect_loom_dir()`：依次找 `%LOCALAPPDATA%\Lemonade\bin\loom\releases\*`、`~/.cache/lemonade/...`、`C:\ai\_gufo_lm`，返回含 `loom-serve.exe` 的最新版本目录（找不到则为空，由设置页指定）。
- `_detect_hf_hub()`：`HF_HOME` → `~/.cache/huggingface/hub`。
- `package_dirs` 只保留真实存在的目录；首次运行自动写出 `config.json`（`_ensure_config_file`），用户改过的配置不会再被覆盖。
- 安装器不再调用已不存在的 `app\init_config.py`（改为后端自愈），版本 1.1.4。

数据来源说明（也是接口语义）：

- **本机 GGUF 列表** = `package_dirs`（默认 HF 缓存）+ `generated_dir` 下：`models--*/snapshots/*/*.gguf`、根目录与子目录里的 `*.gguf`；去重、按体积降序、最多 300 条，`main=false` 表示 mtp/mmproj 这类辅助文件。
- **可用模板包** = 同上目录里"有 `program/*.loom` + `llm_config.json`"的包（`ggufgen.list_templates`），并标注 `arch`、程序数、有无权重/tokenizer/mtp/mmproj；`has_weights=false` 的只作模板，不可直接加载。
- 新机器上两个列表都为空是正常的：模型靠「下载模型/导入本地 GGUF」得到，模板在生成算子时若缺会自动从 `loom-fun` 的 HF 仓库拉同架构包（`fetch_template`）。

## v45：自带引擎下载（不再依赖 Lemonade）+ 下载 GGUF 同步取 MTP（2026-12-13）

**新模块 `engines.py`**：应用自己下载、自己管理两个推理引擎，装到 `<安装目录>\app\engines\`，不再读 Lemonade 的缓存。

- **Loom**：查 PyPI `hrx-loom` 的 `win_amd64` 轮子 → 解出 `.data/scripts/` 下的 `loom-serve.exe`/`loom-compile.exe`/`loomc.dll` 等 → `engines/loom/<版本>/`，并写回 `loom_dir`。
- **llama.cpp**：查 GitHub `ggml-org/llama.cpp` 的发布列表，优先 `llama-<build>-bin-win-vulkan-x64.zip`（AMD/NVIDIA 都能跑），回退 `win-cpu-x64` → 解压到 `engines/llama/<build>/`，写回 `llama_server`。
- **首次启动自动补齐**：`main()` 里检查两个引擎，缺哪个就后台装哪个（`auto_update_engines`，默认开）；设置页「引擎」区块显示版本/安装状态/进度，并有「下载/更新」按钮可手动升到最新。
- **缺引擎时的提示**：加载模型不再报底层错误，而是"本机还没有 Loom 运行时，请到设置→引擎下载"。

**下载模型时同步取 MTP**：`_download_worker` 拉完主权重后，用 `list_repo_files` 在同仓库找 `mtp*`/`nextn*` 的 `.gguf`（同量化优先），下载到同一目录；生成算子时 `ggufgen` 自动挑选可用头（只有 F16/BF16/F32/Q8_0 会被接受，K-quant 头会被忽略并提示），`draft_depth` 对应设置。

**验证**：本机实测 `engines/llama/b13171/llama-server.exe` 下载安装成功，用 llama 引擎加载 4B 包 → `registration=ready`；冒烟测试扩到 **31 项**（新增「Loom 引擎可用」），**31/31 通过**。

**安装包 1.1.5**：`LoomConsole-Setup-1.1.5.exe`（11.7 MB）。全新电脑装完首次启动会自动下这两个引擎（约 19 MB Loom + 39 MB llama）。

### v46 补丁

- `serve_start` 现在无论 loome/llama 都会写 `SERVE["engine"]`，状态页不会再显示上一个引擎的名字。
- 本机实测：`engines/loom/0.3.0/loom-serve.exe`（PyPI 轮子解出）+ `engines/llama/b13171/llama-server.exe`（GitHub 发布包）均已本地可用；用本地 loom 加载 4B 包 → `registration=ready`、`context_length=262144`。
- 安装包 1.1.6。

## v47：速度回退与 DATA_LOSS 崩溃的根因（2026-12-13）

用户反馈"只有 20 tok/s、以前能到 80，且使用中引擎退出"。定位结论：**元凶是 MTP 投机解码，不是上下文大小**。

实测（同一台机、同一 loom-serve 0.3.0）：

| 配置 | decode 速度 | 稳定性 |
|---|---|---|
| draft_depth=0（无投机），32K/64K/128K/256K 上下文 | 66.4 / 67.3 / 66.6 / 66.9 t/s | 稳定 |
| draft_depth=2（MTP 开），官方包 | 8.4 t/s | 使用中 DATA_LOSS(15) 退出 |
| 4B + MTP | 11.4 t/s | — |

- 现象特征：显卡 compute 只在前 2–4 秒跑到 ~100%，之后长期 0%，CPU 约 1 核，磁盘 0，内存充足 → 每 token 固定 ~80–128 ms 等待。
- DATA_LOSS 日志：`driver_failure: status=DATA_LOSS(15) ... message="kernel_queue_refresh_status"`，属 AMD 驱动复位置位；触发条件与 MTP + 大上下文的内存/队列压力相关。

修复（`server.py` + `ggufgen.py` + `web/`）：

1. **默认关闭投机解码**：`ggufgen` 不再从模板继承 `draft_depth`（生成包默认 0）；`serve_start` 在 `speculative=false` 时自动用"影子包"把 preset 的 `draft_depth` 置 0（junction 复用 parameter/program，不复制权重）。
2. **稳定模式**：`serve.stability_mode=true` 时影子包再把上下文夹到 32768、`prefill_capacity` 夹到 512（单会话串行 `rows=1`）。
3. **崩溃自愈**：`/api/serve/status` 扫 serve 日志识别 `DATA_LOSS` 并返回中文说明；`recover_serve` 记录 `recover_fail`，连续 2 次失败自动打开稳定模式并落盘。
4. 设置页新增「稳定模式」复选框；「启用投机解码（MTP）」默认关闭（高级项）。

结果：用户机器上 35B 实测 **60–62 t/s**（三轮 168 token / 2.7–2.8 s），内容正常，无 DATA_LOSS。

## v48：MTP 实测结论（2026-12-13）

用 `/v1/chat/completions` 的 `usage.completion_tokens` 口径（非 SSE 行数，避免多 token 合并导致误算）对比：

| 配置 | 实测 tok/s | 稳定性 |
|---|---|---|
| 无 MTP（draft 0） | **63–67** | 稳（多轮无 DATA_LOSS） |
| MTP draft 2，正确注册 Q8_0 头（uncensored 包） | 57 | 稳 |
| MTP draft 2，official loom-fun 包 | 60 | 稳 |
| MTP draft 3 | 42 | — |
| MTP 声明但**缺头文件**（早期生成器把 mtp 滤掉） | 8–12 | 崩溃 DATA_LOSS |

要点：

1. MTP 必须把 `parameter/mtp-*.gguf` 注册进 `variants.gguf.services.chat.parameters.model.files`（与主权重并列，官方包即如此），只在 preset 里写 `draft_depth: 2` 而没有头文件，会走慢路径并触发驱动复位——这正是"20 tok/s + 用着崩"的真因。
2. 本机（RDNA3.5 / gfx1151）实测 MTP 并不加速（57 vs 67），已把「投机解码 MTP」做成设置项，默认关闭；需要时可勾选对比。
3. 电源方案（平衡/高性能）、`--wait_mode`、`completion_spin_ns`、`--memory_bytes` 28–103 GB 均无显著差异；GPU 在生成中后期掉到 0% 属"每 token 等一次 draft 校验"的特征。

## v49：安装包"无法写入 _bz2.pyd"（2026-12-13）

- 现象：运行 `LoomConsole-Setup-1.1.7.exe` 报"无法打开要写入的文件 `_bz2.pyd`"。
- 原因：安装目录下的 `python\pythonw.exe` 后端仍在运行（首次运行时由客户端拉起），它把 `python\*.pyd` 映射进进程；旧安装脚本只 `taskkill "Loom Console.exe"`，没结束这个 python 后端，Windows 因此拒绝覆盖。
- 修复（1.1.8）：安装前用 `$PLUGINSDIR\killapp.ps1` 枚举并结束**安装目录下**的所有进程（按 `ExecutablePath` 前缀匹配 `$INSTDIR`），再结束 `Loom Console` 窗口；不再用粗暴的 `taskkill /IM pythonw.exe`，避免误杀用户其它 Python 程序。
- 另：客户端退出时（托盘"退出"）已先 `POST /api/serve/stop` 卸载模型再关后端，正常路径不会留下占用。

## v50：安装包"无法打开要写入的文件 _bz2.pyd / Loom Console.exe"

**成因**：安装时应用仍在运行——客户端 `Loom Console.exe` 与它拉起的后端 `python\pythonw.exe` 都映射着安装目录里的文件（`python\_bz2.pyd`、`Loom Console.exe` 等），Windows 拒绝覆盖被映射的可执行文件/模块。
之前的 `.onInit` 只 `taskkill /IM "Loom Console.exe"`，**没有结束 python 后端**，所以覆盖 `_bz2.pyd` 时必然失败。

**修复（1.2.0 起）**：
1. 安装器启动时先释放并执行 `killapp.ps1`：枚举 `ExecutablePath` 位于安装目录下的所有进程（客户端 + python 后端 + 任何残留），逐个结束，再兜底 `taskkill /F /IM "Loom Console.exe" /T`。
2. 注册表写入（含 `DisplayVersion`）提前到「释放文件之后、创建快捷方式之前」，这样即使快捷方式创建失败（策略限制/桌面重定向），"设置 → 应用"里也能看到正确版本。
3. 快捷方式段加 `ClearErrors` 容错，失败只记录不中断安装。
4. `killapp.ps1` 随安装包以 `$PLUGINSDIR` 形式释放并执行。

**验证**：沙箱里先启动 `Loom Console.exe`，再跑 1.2.1 —— 安装器 `.onInit` 阶段客户端进程被结束（进程表中消失），随后文件覆盖成功、走到"安装程序结束"页；沙箱内注册表写入被环境拦截（隔离测试：单独 NSIS 写 DisplayVersion 也不生效），版本号需在你本机确认。

## v52：版本可见性 + 安装器版本守卫（1.2.3）

**需求**：安装前要判断版本新旧；安装后要能明显看到当前版本。

1. **版本号单一来源 = `VERSION` 文件**
   - 源码 `loom-gui/VERSION`（当前 `1.2.2`），安装包构建时写入 `stage/VERSION`，安装到 `$INSTDIR/VERSION`；卸载时删除。
   - `server.py`：`_read_app_version()` 读 `VERSION`（先 `parent.parent` 再 `parent`），`APP_VERSION` 随 `/api/version` 返回 `app_version` 字段。
2. **界面显示**
   - 设置页顶部版本条：徽章 `v1.2.x` + 「Loom 管理台 · 桌面客户端 + 内置后端」+ 「检查更新」按钮；
   - 侧栏底部常驻 `v1.2.x`；
   - `renderVersion()` 在启动和每次 `refreshAll()` 时刷新。
3. **安装器版本守卫（NSIS `.onInit`）**
   - 读 `HKCU\...\Uninstall\LoomConsole\DisplayVersion`，与安装包 `APPVER` 比较：
     - 已装版本 **更高** → 弹「会降级到 vX，确定继续吗？」，否则退出；
     - 已装版本 **相同** → 弹「是否重新安装（覆盖修复）？」；
     - 新包更高 → 直接安装；
     - 静默安装（/S）遇到 ≥ 情况一律退出，不覆盖。
   - 比较逻辑用 `vercmp.ps1`（PowerShell `[version]` 比较，写 1/0/2），因为实测 NSIS 自带 `${VersionCompare}`（WordFunc.nsh）在本机把 1.0.0 vs 1.1.8 判成"相同"。
4. **实测**
   - 已装 1.1.8，跑 1.2.3 → 无提示，直接进欢迎页 ✓
   - 已装 1.1.8，跑 1.0.0 → 「已安装的版本 v1.1.8 比当前安装包 v1.0.0 更新，继续安装会把应用【降级】…」✓
   - 安装后 `/api/version` 返回 `app_version` = `$INSTDIR\VERSION` 内容；1.2.2 安装后实测为 `1.2.2` ✓
- 安装包：`C:\Users\sft33\Desktop\LoomConsole-Setup-1.2.3.exe`（11,674,054 B）；构建脚本 `_installer\build.ps1 -Ver <ver>`。

## v53：性能回归修复——默认设备、MTP 与内存守卫（2026-12-13）

用户反馈同一台机器上 Lemonade 自带 loom 端点 ~78 t/s，我们的管理台只有 50.5 t/s。逐项排除后确认是三个叠加因素：

1. **两个 37 GB 模型同时驻留（主因）**：Lemonade 的 loom-serve 常驻 36.6 GB 权重，我们再加载一个 36.6 GB 包，物理内存 63.6 GB 装不下 → 权重被换页到磁盘。实测单实例 73 t/s，两个实例并存时掉到 50–55 t/s；首包 TTFT 也从 0.07 s 涨到 4.6 s。
   → 新增 `_serve_memory_guard()`：加载前读 `GlobalMemoryStatusEx` 与包内 `parameter/*.gguf` 大小，若已有 loom-serve 在跑或可用内存 < 权重 85%，返回可读告警并带 `can_force`；界面弹「强制加载」确认，API 传 `force:true` 放行。
2. **默认关掉了 MTP**：早期为规避 DATA_LOSS 把 draft 强制改 0（`_stability_shadow` 无条件介入）。官方包 preset `draft_depth=2`，关掉后少约 15%。
   → 现在只有显式 `stability_mode` 或崩溃自动降级时才做 draft=0 影子包；默认按模型卡 preset 走（MTP 保留）。
3. **默认设备 `rdna://0` 没有 spin 等待**：`amdgpu://?completion_spin_ns=4294967295` 在小 batch 解码上快 10–20%。
   → `DEFAULT_DEVICE` 改为 amdgpu spin URI；旧配置里的 `rdna://0` 在首次加载时自动迁移并写回 config。

实测（同一台机器，单实例、warm）：
| 路径 | 之前 | 现在 |
| --- | --- | --- |
| 官方 Qwen4-35B-A3B（1M，MTP） | 55.4 | **71.6 t/s** |
| Uncensored Q4_K_M（无 MTP 头） | 50.5 | **65.1 t/s** |
| 两个模型同时驻留 | 50–55 | 仍会掉速（已加告警，不再静默变慢） |

其余：1.2.4 安装包 = 11,675,836 B；冒烟 31 项通过 26（5 项失败均为沙箱低完整性下 `packages\` 目录写权限被拒，正常用户会话不受影响）。

### v53 补充（1.2.5）

- 代理新增透传：`response_format` / `stop` / `presence_penalty` / `frequency_penalty` / `repetition_penalty` / `min_p` / `top_a` / `logprobs` / `top_logprobs` / `stream_options`。
  之前 `_chat_payload()` 只转发白名单字段，客户端要求 `response_format=json_object` 时被丢掉，模型看不到"输出 JSON"的约束——这就是「JSON 模式 0/10」的直接原因。修复后实测同一请求能返回 JSON（模型可能仍用 ```json 代码块包裹，属模型侧习惯）。
- 安装包 1.2.5 = 11,676,741 B。

## v55：修「误报已加载模型」+ 快捷方式图标（2026-12-13 夜）

**1) 加载时误报「loom-serve 已经加载了一个 37G 的模型」**
- 原因：`_serve_memory_guard()` 用 `tasklist /FI IMAGENAME eq loom-serve.exe` 数字数，**把管理器自己刚起的实例也算作「别的实例」**。所以即使一个模型都没加载（或点「加载」替换正在运行的那个），也会弹出「另有 37G 模型在跑」。
- 修复：改为双通道枚举（`tasklist` + `Get-CimInstance`）后，排除两类自家进程：① `SERVE["pid"]`（当前实例）；② 监听 `serve_port`（18080）的进程（重启前残留）。只有真正的第三方实例才算「外部」，并列出 pid。
- 同时把「同包重复加载」改为幂等返回 `{"ok": true, "note": "already-loaded"}`，不再报错。
- 验证：① 无任何 loom-serve → 加载成功、无告警（`logs/guard.log`: `inst=[] foreign=[]`）；② 替换自家实例 → 不告警（`inst=[自家pid] foreign=[]`）；③ 外部实例确实存在时才会提示（低完整性沙箱里看不到 MSYS 起的进程，需在正常用户会话复现）。
- 诊断日志：`%LOCALAPPDATA%\LoomConsole\app\logs\guard.log`，每行记录 `need/avail/pid/port/inst/foreign/force`，下次再遇到误报可直接看这一行。

**2) 新版本桌面快捷方式图标空白**
- 原因：`.lnk` 的 `IconLocation` 指向外置 `loom.ico`，Windows 图标缓存（尤其 Win11）在覆盖安装后常拿不到/缓存旧图。
- 修复：安装脚本改为**引用程序自身的嵌入图标** `"$INSTDIR\Loom Console.exe" 0`；安装结束时 `.onGUIEnd` 调 `ie4uinit.exe -show` 刷新图标缓存。已就地修好现有桌面快捷方式（`IconLocation=...\Loom Console.exe,0`）。

**3) 安装包**：`LoomConsole-Setup-1.2.6.exe`（11,681,551 B，桌面）。
