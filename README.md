# SysPilot

**SysPilot** 是一个基于 **Windows 11 用户态原生调度 + AI Agent 控制面** 的智能资源调度实验平台，旨在用自然语言弥合“人类体验诉求”与“操作系统底层资源控制”之间的语义鸿沟。

无需内核驱动或管理员权限，通过免费 Windows Win32 原生 API 与受控沙箱负载，直观演示 Agent 如何进行 **CPU 优先级、跨核隔离、Windows EcoQoS、内存优先级与工作集修剪** 的多维联合调度、收益核验与自动回滚重规划。

---

## 核心特性

- **多维 OS 调度原语（零付费 / 免管理员）**：
  - **CPU 优先级与跨核隔离**：通过 `psutil` 调整优先级与逻辑核心亲和性，物理隔离前后台争用。
  - **Windows 11 内存调度 & EcoQoS**：基于 Python 内置 `ctypes` 调用 Win32 原生接口 `SetProcessInformation`（`ProcessMemoryPriority`、`ProcessPowerThrottling`）与 `psapi.EmptyWorkingSet`，实现后台冷内存即时修剪与效率模式切换，全程支持读回核验与原子恢复。
- **Agent 场景诊断与反思重规划（Plan → Act → Verify → Rollback → Re-plan）**：
  - 支持自然语言场景输入（如*“开会共享屏幕，后台别把界面卡住，但也别停后台”*、*“释放后台冷内存”*），结合 DeepSeek（或本地 LangGraph / 规则引擎兜底）生成多维组合策略。
  - **一键智能对照**：先试跑策略 A（同核降优），若后台吞吐损失超过 15%，自动回滚并由 Agent 反思重规划策略 B（跨核隔离 + 内存工作集修剪），完整展示纠错闭环。
- **实时体感工作台与进程可视化**：
  - **实时体验体感舱**：内置逐帧耗时波形（Frame-Time ECG）、双轴 ECharts 趋势图（前台 P95 延迟 vs 后台吞吐量）、后台驻留内存释放对比与定时任务超时监控。
  - **实时进程空间 & 逐核热力图**：支持按 **CPU 占比 / 内存驻留 (RSS)** 切换气泡视图、暂停冻结画面、双色高亮前台绑定核与后台隔离核。
  - **6 步决策闭环 & 策略记忆**：可视化展示 `负载感知 → 竞争诊断 → 策略选择 → 授权执行 → 收益复测 → 恢复核验`，实验记录持久化至本地 H2 数据库并支持相似历史实验召回。
- **算力自校准 & 安全边界**：
  - 前台与定时负载启动时在目标核心自动标定算力，消除不同硬件/P-E 核差异导致的波动；所有调度仅限本机回环地址与本轮受管白名单进程（校验 `PID + 创建时间`），结束后自动恢复并读回确认。

---

## 系统架构

```text
Vue 3 + ECharts 看板 (127.0.0.1:5173)
        │  /api/*
        ▼
Spring Boot 网关 & H2 历史库 (127.0.0.1:18080)
        │  白名单转发 / .syspilot/pending 异步入库
        ▼
Python FastAPI 执行器 + Agent + Win32 控制 (127.0.0.1:8000)
        │  psutil + ctypes (Win32 API)
        ▼
受控实验沙箱进程（前台响应 / 定时任务 / 后台 CPU+内存负载）
```

---

## 快速开始

### 环境要求

- Windows 11（推荐，完整支持 Win32 内存调度与 EcoQoS）
- Python 3.12+、JDK 21+、Node.js 22+（首次打包后端需 Maven 3.9+）

### 一键启动

在仓库根目录双击 `start.cmd` 或运行：

```powershell
.\start.cmd
```

脚本会自动准备 Python 虚拟环境、打包 Spring Boot、安装前端依赖并启动全部服务，随后打开看板 `http://127.0.0.1:5173`。在终端按 `Ctrl+C` 即可安全清理负载并停止服务（仅启动不弹浏览器可运行 `.\start.cmd --no-browser`）。

### 配置 DeepSeek（可选）

复制 `.env.example` 为 `.env` 并填入密钥（无密钥时自动使用本地规则引擎，所有核心功能均可运行）：

```env
DEEPSEEK_API_KEY=your_api_key_here
DEEPSEEK_MODEL=deepseek-flash
```

---

## 推荐演示流程（3 分钟）

1. **实时观察**：打开看板，切换「按 CPU 占用 / 按内存驻留 (RSS)」查看本机高负载进程与 CPU 逐核热力图。
2. **一键智能对照**：点击左侧 **「一键智能对照（含反思重规划）」**，观察无压力基线 → 竞争飙红 → 策略 A 回滚 → Agent 重规划跨核隔离与内存修剪 → 完整恢复的全闭环。
3. **自然语言多维调度**：点击「启动手动沙箱」→ 施加 CPU + 内存压力 → 点击场景芯片（如*“开会防卡（不杀后台）”*或*“释放后台内存”*）→ 授权试跑，观察延迟骤降、物理内存瞬时释放及热力图负载迁移。
4. **历史复核**：切换顶部「实验历史」标签页，复查历次实验的改善率、吞吐代价与逐进程恢复读回记录。

---

## 运行测试

```powershell
Set-Location python
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## 目录结构

```text
syspilot/
├── frontend/          # Vue 3 + Vite + ECharts 工作台看板
├── backend/           # Spring Boot 统一接口网关与 H2 实验历史服务
├── python/            # FastAPI 调度执行器、Win32 原生控制、Agent 诊断与单元测试
├── start.cmd / .py    # Windows 一键环境准备与多服务启动脚本
└── .env.example       # DeepSeek 可选配置模板
```
