# Loom 管理台

给 **AMD Loom 推理引擎**用的图形管理台：下载或导入 GGUF 模型、自动生成 Loom 算子包、一键加载、中文对话、实时监控，并对外提供 OpenAI 兼容接口。

不需要命令行、不需要手写 `model.json`、不需要懂 `.loom` 算子——装好、点两下，模型就能跑起来。

![平台](https://img.shields.io/badge/Windows-10%2F11%20x64-0078D6)
![目标设备](https://img.shields.io/badge/AMD-Ryzen%20AI%20Max%E2%80%AF%2B%20395%20(gfx1151)-ED1C24)
![接口](https://img.shields.io/badge/API-OpenAI%20%E5%85%BC%E5%AE%B9-10A37F)

---

## 核心目标

1. **给普通用户一个图形入口**：把 Loom 运行时的启动参数、算子编译、模型注册这些「会的人不用、不会的人搞不定」的步骤全部收进界面，零配置开箱即用。
2. **给 Loom 扩展可用模型**：大部分标准 GGUF 模型下载后，都能在界面里自动生成对应算子包并交给 Loom 运行，而不是只限于官方预编译的那几个包。

## 功能

- **模型获取**：内置下载器（Hugging Face / 魔塔 ModelScope），或直接导入本地 `.gguf`（硬链接，不复制几十 GB）
- **算子自动生成**：读取 GGUF 元数据 → 匹配同架构模板 → 生成 `program/` + `llm_config.json` + `model.json`，权重零拷贝
- **一键加载/卸载**：多模型并行、运行状态、Token 吞吐、失败原因一目了然
- **中文对话**：流式输出、思考过程折叠、温度/Top-P/最大输出、JSON 模式
- **实时监控**：CPU / 内存 / 共享显存 / NPU 仪表，引擎内部面板（吞吐、队列、弹性内存池、模型表）
- **OpenAI 兼容 API**：`/v1/models`、`/v1/chat/completions`，可直接接入 Cherry Studio、Open WebUI、ChatBox 等客户端
- **算子工作台（进阶）**：手写/编辑 `.loom`，编译成 `hsaco`、静态检查、真机运行
- **托盘常驻**：关窗口不卸载模型，托盘或 `Ctrl+Alt+L` 唤回；从托盘退出时自动卸载所有模型

---

## 系统要求

| 项目 | 要求 |
|---|---|
| 系统 | Windows 10 / 11，64 位 |
| 显卡 | **AMD Ryzen AI Max+ 395（Radeon 8060S，gfx1151）** 为目标平台；其他 RDNA3/RDNA4 设备需要自行确认 Loom 运行时是否提供对应 kernel |
| 内存 | 模型 + KV 缓存必须装得进**可用共享内存**（UMA 架构，显存与内存是同一块物理内存的两种划分）。参考：37 GB 的 Q4 模型跑 32K 上下文约需 40 GB，跑 256K 约需 77 GB |
| 磁盘 | 单个模型 2–40 GB 不等 |
| 运行时 | Loom `loom-serve`（会自动探测本机已安装的版本，也可在设置里指定目录） |

> 显存与内存的关系：Ryzen AI Max+ 395 是统一内存架构，BIOS 里分配的「显存」只是从同一块 LPDDR5X 里划出来的一段。因此本应用把「能不能装下模型」按**可用共享内存**来估算，而不是按独立显卡的显存。设置页的「显存预算」可以手动提高这个上限。

---

## 安装

### 方式一：安装包（推荐）

双击 `LoomConsole-Setup-x.y.z.exe`，按提示完成安装，从桌面快捷方式启动。

安装包自带 Python 运行时，**无需**另装 Python；程序装到 `%LOCALAPPDATA%\LoomConsole`，卸载时只删程序，不删模型。

### 方式二：从源码运行（开发者）

```bash
git clone https://github.com/qyidc/loom-console.git
cd loom-console
cp config.example.json config.json    # 按需修改端口/运行时目录
python server.py                      # 打开 http://127.0.0.1:8788
```

需要 Python 3.11+ 与 Microsoft Edge WebView2（桌面壳用）。

---

## 快速开始

> 全新安装时本机没有任何模型，按下面顺序操作即可。

1. **拿到一个模型**
   - 点「下载模型」：选 Hugging Face 或魔塔 → 搜 `Qwen3.5-4B` 这类关键词 → 选一个 `.gguf` 下载（自动建包）；
   - 或者点「导入本地 GGUF」，填你已经有的 `.gguf` 文件路径。
2. **看卡片状态**
   模型卡片会显示 `权重 ✓ / 算子 ✓ / 配置 ✓`。
   - 三个都 ✓：可以直接用。
   - 只有 `权重 ✓`、`算子 ✗`：点卡片上的「生成算子」，进入算子工作台后点「生成算子包」，几十秒到几分钟即可。
3. **加载并对话**
   点「加载」→ 状态变「运行中」→ 切到「对话」页发消息。

如果你本机已经装过别的工具（Loom、Lemonade 等）并留有模型，启动时「模型包」页会自动扫描常见位置（生成目录、已配置的包目录、Hugging Face 缓存），扫到就出现在列表里，不用重新下载。

---

## 页面

| 页面 | 能做什么 |
|---|---|
| 模型包 | 浏览/下载/导入/删除模型，加载与卸载，查看量化、上下文、估算内存；支持一次加载多个模型 |
| 对话 | 与当前模型聊天；流式输出、思考过程折叠、对话参数、JSON 模式、停止生成 |
| 算子工作台 | 从任意 GGUF 生成 Loom 算子包（检查 → 选模板 → 生成）；高级模式可手写/编译/运行单个 `.loom` |
| 监控 | CPU/内存/共享显存/NPU 仪表，吞吐与会话统计，引擎面板（内存池、模型表、设备） |
| 日志 | 引擎与管理器日志 |
| 设置 | 运行时目录、端口、设备、推理引擎、显存预算、模型仓库、目录、组件更新、主题 |

---

## OpenAI 兼容 API

加载模型后，管理器就是一个 OpenAI 兼容服务：

```bash
curl http://127.0.0.1:8788/v1/models

curl http://127.0.0.1:8788/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"<上一步返回的 id>","messages":[{"role":"user","content":"你好"}],"stream":true}'
```

- `base_url`：`http://127.0.0.1:8788/v1`
- API Key：任意值（只监听本机，不做鉴权）
- 支持 `stream`、`temperature`/`top_p`/`top_k`、`max_tokens`、`response_format`、`tools`、思考开关

---

## 托盘与退出

- 点窗口 **X**：隐藏到系统托盘，**模型继续运行**
- 双击托盘图标 或 `Ctrl+Alt+L`：唤回窗口
- 托盘右键 →「退出」：**先卸载所有模型**，再关闭后端
- 首次运行图标可能在任务栏「^」溢出区里，可拖出来固定

---

## 数据目录

| 内容 | 默认位置 |
|---|---|
| 程序与配置 | `%LOCALAPPDATA%\LoomConsole`（`config.json`、`logs/`） |
| 模型包 | `%LOCALAPPDATA%\LoomConsole\packages` |
| 下载文件 | `%LOCALAPPDATA%\LoomConsole\models\downloads` |
| 算子模板 | `%LOCALAPPDATA%\LoomConsole\templates` |
| Hugging Face 缓存（只读，如存在） | `%USERPROFILE%\.cache\huggingface\hub` |

---

## 已知限制

1. **目标平台单一**：主要面向 Ryzen AI Max+ 395（gfx1151）。其他 AMD 设备需要 Loom 提供对应 kernel，本应用不保证可用。
2. **共享内存是瓶颈**：大模型能否加载取决于可用共享内存；37 GB 模型在 1M 上下文下需要约 77 GB，小内存机器会被拒绝。
3. **算子生成依赖模板**：Loom 官方仓库没有对应架构模板时，只能导入成「缺算子」的包，无法加载。
4. **embedding 模型**：当前模板面向 chat 结构，embedding 模型生成后层形状不匹配，暂不支持。
5. **稳定性**：MTP + 超大上下文在部分驱动上会触发 `DATA_LOSS`，可用「稳定性模式」规避（关 MTP、限制上下文）。

---

## 常见问题

**加载时提示超出显存/内存预算？**
检查可用共享内存；或降低上下文（设置 → 生成上下文）、换更小的量化、在设置里提高「显存预算」。

**加载成功但一会儿变 failed？**
看日志。常见是驱动重置（`DATA_LOSS`）；管理器会自动重启并切换到稳定性模式。反复出现就把稳定性模式设为常开。

**速度比预期慢？**
先在监控页确认是否同时驻留了多个模型实例——多个大模型会互相挤占内存带宽。

**下载卡在 99%？**
进度到 100% 后还要校验并建包，会短暂停一下；长时间不动可重新点下载，会断点续传。

**托盘看不到图标？**
Win11 默认把新图标收进「^」；也不要把程序放在受限目录里启动。

**卸载会删模型吗？**
不会。卸载只删程序与快捷方式。

---

## 开发与贡献

- 代码结构：`server.py`（管理器）、`ggufgen.py`（算子包生成）、`engines.py`（引擎探测/安装）、`web/`（前端）、`desktop/`（WinForms 壳）
- 冒烟测试：`python smoke_full.py`（29 项，覆盖接口、包、算子、引擎、对话）
- 开发记录与踩坑：见 [docs/开发过程与踩坑记录.md](docs/开发过程与踩坑记录.md)

## 许可

Apache License 2.0，见 [LICENSE](LICENSE)。第三方运行时（Loom、Python、WebView2）见 [NOTICE](NOTICE)。

## 变更：稳定模式上下文 32K → 128K（2026-12-14）

- 用户反馈：正常对话几轮后报 `400 CONTEXT_OVERFLOW`（当前包上下文 32768）。
- 根因：稳定模式影子包把上下文**写死**成 32768，且影子包命名会递归叠加（`_stability__stability_…`）。
- 修复：`serve.stability_ctx`（默认 131072）可配；影子包命名先剥掉已有的 `_stability_` 前缀，不再套娃。
- 同时把 `gen_context` 调到 131072：重新生成的包 preset 为 262144（引擎上限），稳定模式实际按 128K 运行。
