# Brooks Audit — <repo>

> 架构审计 · 模式：Architecture Audit（brooks-audit）
> 审计范围：server.py · ggufgen.py · web/ · desktop/LoomManager.cs · 补丁脚本 · 配置
> 预设：balanced（无 .brooks-lint.yaml，取默认）

## Health Score

**68 / 100**（复审 v30 · 2026-12-12）· 上轮 v29：52 / 100 · **Δ +16**

| 维度 | v29 | v30 | 变化 |
|---|---|---|---|
| 🔴 Critical | 2（−30） | 1（−15） | C1 已修复 ✓ |
| 🟡 Warning | 3（−15） | 3（−15） | W1/W3 部分修复，仍计 Warning |
| 🟢 Suggestion | 3（−3） | 2（−2） | S3 已修复 ✓ |

> v30「维护性加固」修掉了快速胜利项（git、日志轮转、死代码、冒烟测试、收窄最重的吞错），但结构性重活（上帝模块拆分、HTTP 去重、组合根、数据袋→类、魔法数）仍待做。68 分反映：安全网已建立，枢纽仍过载。下面每条发现都给出 Symptom → Source → Consequence → Remedy，并标注 v30 修复状态。

---

## 复审 · v30 修复情况（2026-12-12）

v30 提交 `81a93f4`「chore(v30): 维护性加固」（3 文件，+183/−48）。逐项核对：

### ✓ 已修复（3 项）
| 发现 | 修复 | 证据 |
|---|---|---|
| **C1 · R2 变更传播** | `git init` + 2 commits（`928f6a6` 基线、`81a93f4` v30）；删 14 个 `.bak` 与 7 个 `_patch_v2*.py` | `git log` 2 commits；`ls *.bak*` / `ls _patch_v2*.py` 均空 |
| **S3 · R4 日志无轮转** | `_rotate_logs(keep=20)` @ server.py:61，启动（:81）与引擎停止后（:1364）各执行一次 | logs/ 119 → 25 |
| **W1 死代码** | 删除 `_probe_serve`（零调用者） | grep 不再命中 |

### ◐ 部分修复（2 项）
| 发现 | 已修 | 剩余 |
|---|---|---|
| **W1 · R4 错误吞噬** | 收窄最重 3 处（_body/_autoheal_loop/serve_start）为具体异常类型 + 写 manager.log（:49） | `grep -c "except Exception"` = **99**（反 +1，_rotate_logs 新增 3 处）；多数吞错仍在 |
| **W3 · R5 可测试性** | 新增 `smoke_test.py`（135 行，13 项冒烟，13/13 通过）——一个真接缝 | 无组合根/注入；`sys.path.insert` hack 仍在 :45；Handler 仍拥有领域逻辑 |

### ✗ 未修复（5 项）
| 发现 | 现状 |
|---|---|
| **C2 · R1 上帝模块** | server.py 仍 2430 行；`serve_start:1017-1164` ~147 行；`_generate_locked:545-864` 320 行 |
| **W2 · R3 HTTP 重复** | 仍三处：`server.py:186 http_get` / `ggufgen.py:461 _http_get` + `:467 _http_json` |
| **S1 · R6 数据袋** | `SERVE = {` 仍在 :112，`DL_STATE` 仍在 :36 |
| **S2 · R1 魔法数** | `creationflags=0x00000008\|0x00000200` 仍在 :1096/:1263/:2401 |
| **W3 组合根** | （见上「部分修复」） |

### 复审结论
v30 是一次教科书式 **sweep**：把快速胜利项全修了（git、日志轮转、死代码、冒烟测试、收窄最重吞错），+16 分。但结构性重活未动——C2（上帝模块）仍是唯一 Critical，W2/W3/S1/S2 原样。**下一步应攻 C2**：按职责拆 server.py（serve 生命周期 / 包扫描 / 聊天代理 / 内核工具 / 指标采集），让红色枢纽变绿，并连带化解 W2/W3/S1。

---

## Module Dependency Graph

```mermaid
graph TD
    subgraph Desktop["桌面壳"]
        LM["Loom Console.exe<br/>desktop/LoomManager.cs · 876 行<br/>WinForms + WebView2"]
    end
    subgraph Manager["管理器 · HTTP 8788"]
        SRV["server.py<br/>2446 行 · 54 函数 · 8 处全局可变状态"]
        GG["ggufgen.py<br/>1105 行 · GGUF 解析/生成库"]
    end
    subgraph Frontend["前端 SPA"]
        WEB["web/app.js + index.html<br/>1484 行 · 90 函数 · 全局 S"]
    end
    subgraph Runtime["运行时 · HTTP 18080"]
        LS["loom-serve.exe<br/>OpenAI 兼容接口"]
        LC["loom-compile / check / run.exe<br/>算子工具"]
        AMDF["amdf-info.exe<br/>设备信息"]
        PS1["collect_metrics_loop.ps1<br/>指标采集"]
    end
    CFG["config.json"]

    LM -->|"进程拉起"| SRV
    LM -->|"WebView2 宿主"| WEB
    WEB -->|"HTTP fetch"| SRV
    SRV -->|"import（sys.path hack @45）"| GG
    SRV -->|"subprocess"| LS
    SRV -->|"subprocess"| LC
    SRV -->|"subprocess"| AMDF
    SRV -->|"subprocess"| PS1
    SRV -->|"读写"| CFG

    classDef crit fill:#ff6b6b,stroke:#c92a2a,color:#fff
    classDef ok fill:#51cf66,stroke:#2b8a3e,color:#fff
    class SRV crit
    class GG,LM,WEB ok
```

**读图**：`server.py` 是唯一的红色枢纽——所有运行时子进程、配置读写、前端请求、领域逻辑都汇聚于此。`ggufgen.py`、`LoomManager.cs`、`web/` 各自干净（绿），但它们都**依赖** server.py 的形态。server.py 的每一次膨胀都会沿这张图传播。

---

## Findings

### 🔴 Critical

#### C1 · R2 变更传播 — 无版本控制 + 补丁脚本字符串手术 + .bak 全文件回滚

- **Symptom**：`git status` → `fatal: not a git repository`。树里留着 7 个 `_patch_v2*.py` 一次性补丁脚本（如 `_patch_v21a.py` 用 `s.replace(old_sig, new_sig)` 改 serve_start 签名、`_patch_v22_delete.py` 用 `assert old in s` + replace 加 hidden_packages 过滤）和 14 个 `.bak_v10/v11/v21/v27` 全文件备份。
- **Source**：Feathers《Working Effectively with Legacy Code》——遗留代码 = 没有测试的代码，sensing/separation 全靠手工；Brooks《The Mythical Man-Month》——变更传播是沟通开销，没有安全网时每次改动都要人工重走全链路。
- **Consequence**：2446 行的 server.py 没有任何回滚锚点。补丁脚本是字符串手术——目标文本一旦漂移，`replace` 静默失配（只有部分脚本带 `assert`）；`.bak` 是手工复制，证明回滚已经在用「复制回去」而非 diff。下一次改动仍然裸奔。
- **Remedy**：`git init` + 首次提交（把 .bak/补丁脚本纳入 .gitignore 或归档）；删除已应用的补丁脚本；在下次改动前为 serve_start 的参数构造和 _chat_payload 的护栏写特征测试（characterization test）。

#### C2 · R1 认知过载 — server.py 上帝模块 + serve_start / _generate_locked 上帝函数

- **Symptom**：server.py 2446 行、54 个顶层函数、8 处模块级可变状态（DL_STATE:36 · SERVE:89 · SERVE_LOCK:99 · PKG_CACHE:100 · _PROBE_CACHE:423 · _STATUS_CACHE:464 · _HW_CACHE:528 · _METRICS_*:817-821）。`serve_start:1035-1179` 145 行混合了配置解析、端口清理、参数构造、Popen、SERVE.update、健康轮询、超时消息六件事；`_generate_locked:545-864`（ggufgen.py）320 行；`Handler.do_GET` 是 ~75 行 if-chain 路由，且 Handler 同时拥有领域逻辑（_chat_payload:1834 上下文护栏、模型解析）。
- **Source**：Fowler《Refactoring》——Long Method / God Class；McConnell《Code Complete》——gestalt 与规模：读者无法在脑中装下整个文件。
- **Consequence**：任何改动（加第三种引擎、改聊天护栏、换端口）都要把整个文件读进工作记忆。双引擎路径（loom vs llama）在 serve_start 内再翻倍分支。SERVE 状态机转换散落在多个函数里，没有单一所有者。
- **Remedy**：按职责拆分模块——serve 生命周期 / 包扫描 / 聊天代理 / 内核工具 / 指标采集；把 serve_start 的六个阶段抽成命名函数；Handler 只留 HTTP 编解码，领域逻辑上移。

---

### 🟡 Warning

#### W1 · R4 偶然复杂度 — 98 个 `except Exception` 吞错 + 死代码

- **Symptom**：`grep -c "except Exception" server.py` → **98**。典型：`serve_start:1055-1056` `except Exception: pass`；`_body():1509` 任何解析错误返回 `{}`；`_autoheal_loop` 整体 `except Exception: pass`。另有死代码 `_probe_serve:426`（手写 socket GET /v1/models，docstring 还警告「不能在持有 SERVE_LOCK 时调用」）零调用者。
- **Source**：McConnell《Code Complete》——错误处理：吞掉的错误变成沉默的失败；Osherove《The Art of Unit Testing》——不可观测的失败路径无法测试。
- **Consequence**：配置解析的 bug 看起来像空结果；启动失败看起来像「没起来」。调试靠加 print。死代码让读者怀疑「是不是有个调用路径我没找到」。
- **Remedy**：收窄异常类型；把吞掉的错误写进 manager.log；让真正意外的异常冒泡到 500 处理器；删除 _probe_serve。

#### W2 · R3 知识重复 — HTTP 助手三处重复 + 错误消息构造重复

- **Symptom**：同一份 HTTP GET helper 文本出现三次——`server.py:163 http_get(url, timeout=3)`、`ggufgen.py:461 _http_get(url, timeout=20)` + `:467 _http_json`、`_patch_v23_fetch.py:10`；另 server.py 内 8 处内联 `urllib.request.urlopen`（:1207/:1826/:1841/:1918/:1931/:2004/:2043）。错误消息构造重复：`_forward_sse:1920-1933`（503 model is unavailable → recover_serve 重试）vs `_oai_chat:2007-2022`（insufficient completion capacity / RESOURCE_EXHAUSTED / context 消息映射）。
- **Source**：Fowler《Refactoring》——Duplicated Code；DDD——ubiquitous language 要求同一概念只有一处定义。
- **Consequence**：改一个超时或 User-Agent 要动 3+ 处；补丁脚本证明重复已经漂移（timeout=3 vs 20）。错误消息映射不一致会让前端看到两种措辞。
- **Remedy**：抽一个共享 http 助手模块（统一 timeout/UA/重试）；把错误消息映射抽成单一函数供 _forward_sse 与 _oai_chat 共用。

#### W3 · R5 依赖失序 — 传输层拥有领域逻辑 + 全局状态无注入 + 零测试无接缝

- **Symptom**：`Handler(BaseHTTPRequestHandler)` 同时是 HTTP 传输层和领域层——_chat_payload:1834 做上下文护栏与模型解析，_oai_chat/_oai_embeddings 做 OpenAI 协议语义。8 处模块级全局（SERVE/DL_STATE/各缓存）被任意函数直接读写，无注入。`server.py:45` 用 `sys.path.insert(0, str(HERE))` hack 导入 ggufgen。全树**零测试**（find 只命中 logs/metrics-test.json、kernels/out/api_test.hsaco 等数据文件）。
- **Source**：Martin《Clean Architecture》——依赖规则：内层不应知道外层（HTTP 不该拥有领域决策）；Feathers《Working Effectively with Legacy Code》——接缝（seam）：没有接缝就无法在不动全局的情况下测试。
- **Consequence**：Handler 方法无法脱离 HTTP 测试；全局缓存让测试顺序相关；sys.path hack 让 ggufgen 无法独立导入。这是 C1（无安全网）的结构性根因。
- **Remedy**：在 main() 建组合根（composition root），把 serve 状态/配置注入 Handler；领域逻辑（护栏、模型解析、错误映射）移出 Handler；为纯函数（est_in 启发式、参数构造）先写测试。

---

### 🟢 Suggestion

#### S1 · R6 领域模型失真 — SERVE/DL_STATE 数据袋 + loom/gufo/lemonade 命名漂移

- **Symptom**：`SERVE:89` 与 `DL_STATE:36` 是无行为字典；`scan_packages/_add_pkg` 构造多字段字典（贫血模型）。命名漂移：README 说「仿 Gufo 管理台」、缓存目录叫 `lemonade`、运行时叫 `loom-serve/loom-compile/loom-check/loom-run`、「pkg」vs「package」vs「model」混用。
- **Source**：Evans《Domain-Driven Design》——Anemic Domain Model（不变量无所有者）；Ubiquitous Language（同一概念多个名字）。
- **Consequence**：SERVE["proc"] 的生命周期不变量散落在 serve_start/_shutdown_all/recover_serve 多处；读者要靠猜推断状态机转换。新读者要在 gufo/lemonade/loom 三个词之间建立映射。
- **Remedy**：把 SERVE 升级为 ServeState 类，拥有 start/stop/adopt/recover 转换；统一词汇表（建议一律用 loom，README 注明历史名）。

#### S2 · R1 魔法数 — creationflags / est_in / 端口 / deadline 散落

- **Symptom**：`creationflags=0x00000008 | 0x00000200` @ server.py:1114,1281（DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP）+ `0x00000008` @2417，而 `NOWIN=0x08000000` @134 用于 :148/:924/:967/:978/:986/:1790——两套旗标并存。`est_in = sum(...) // 2 + 16 * len(msgs) + 32` @1887 是裸启发式。90s deadline @1125、8192 max_tokens cap @1891、端口 8788/18080 散布 README+config.json+LoomManager.cs ReadConfigPort:227、`_memory_budget_gb` 的 `min(112, max(48, round(vram*1.5)))` @647。
- **Source**：Fowler《Refactoring》——Replace Magic Number with Symbolic Constant。
- **Consequence**：同一常量在不同处含义不同（两套 creationflags）；改端口要动 3 个文件；est_in 的 `//2` 和 `+32` 无人知道为什么。
- **Remedy**：模块顶部命名常量（DETACHED、CREATE_NEW_GROUP、SERVE_DEADLINE_S、MAX_TOKENS_CAP、DEFAULT_PORT）；给 est_in 加一行注释说明启发式来源。

#### S3 · R4 日志无轮转 — 119 个日志文件

- **Symptom**：`ls logs | wc -l` → **119**。每次启动写一个 `loom-serve-YYYYMMDD-HHMMSS.log`，无清理、无轮转。
- **Source**：McConnell《Code Complete》——资源管理：无界增长的资源终将变成负担。
- **Consequence**：logs/ 目录越来越难导航；磁盘占用无上限；旧日志淹没新日志。
- **Remedy**：启动时保留每引擎最近 N 个（如 N=20），或按大小轮转。

---

## 审计结论（复审 v30）

loom-gui 是一个**功能完整、零依赖、文档良好**的本地 AI 模型管理工具。v30 已把安全网建起来（git + 冒烟测试 + 日志轮转 + 死代码清理），52 → 68。问题仍在「能不能改」：

1. **安全网已建**（C1 ✓）：git init + 删 .bak/补丁脚本。但特征测试仍缺——smoke_test.py 是端点级冒烟，不是 serve_start 参数构造的特征测试。
2. **枢纽过载**（C2 ✗）：server.py 仍是唯一红色节点，2430 行 + 54 函数 + 8 全局状态 + ~147/320 行上帝函数。**这现在是最高优先级**——拆分它会让整张依赖图变绿，并连带化解 W2/W3/S1。
3. **结构性根因**（W3 ◐）：冒烟测试造出了接缝，但组合根/注入仍缺。建组合根、注入状态，是解锁 C2 的钥匙。

**建议修复顺序**：C2（拆 server.py）→ W3（组合根 + 注入）→ W2（HTTP 去重）→ W1（收窄剩余吞错）→ S1/S2。

---

*生成于 2026-12-11 · 复审于 2026-12-12 · brooks-audit · balanced 预设 · v29 52/100 → v30 68/100*
