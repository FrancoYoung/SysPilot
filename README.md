# SysPilot

SysPilot 是 Windows 11 上的 CPU 争用实验平台，可以对比同一逻辑核心上的前台动画、后台批处理和有截止时间的定时任务。

## 启动

准备 Python 3.12（含 Tkinter）、JDK 21 和 Node.js 22，确保 `python`、`java` 和 `node` 可从终端运行。首次打包后端还需要 Maven 3.9。

在 Windows 资源管理器中双击 `start.cmd`，或在仓库根目录运行 `.\start.cmd`。首次启动会创建 Python 虚拟环境、安装依赖并打包后端。三个服务就绪后会自动打开看板。默认使用 `5173`，端口占用时会选择空闲端口，并在启动窗口显示地址。

在启动窗口按 `Ctrl+C` 结束当前实验并停止服务。运行日志位于 `.syspilot` 目录。只启动服务时可运行 `.\start.cmd --no-browser`。

### 手动启动

在仓库根目录打开三个 PowerShell 终端。

**终端一 · Python 实验服务**

```powershell
python -m venv python/.venv
python/.venv/Scripts/python.exe -m pip install -r python/requirements-agent.txt
python/.venv/Scripts/python.exe python/main.py
```

LangGraph 调用确定性诊断节点，运行时无需模型 API 密钥。只需验证负载和采样时，可以在新的虚拟环境中使用 `python/requirements.txt` 安装基础依赖，此时由实验服务直接调用同一诊断规则。

**终端二 · Spring Boot 接口入口**

```powershell
mvn -f backend/pom.xml spring-boot:run
```

已有打包产物时，可执行 `java -jar backend/target/syspilot-backend-0.1.0.jar`。

**终端三 · Vue 看板**

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

打开 [SysPilot 看板](http://127.0.0.1:5173)。三个服务均监听本机回环地址，浏览器接口请求经 Vite 转发到 `18080`，再由 Spring Boot 转发到 `8000`。

## 调度分析

首页输入一句话说明目标，例如「保存必须准时，界面尽量流畅」。点击「分析意图」查看 Agent 对目标和约束的理解。也可以直接在系统观察模式下使用 CPU、内存与核心负载的汇总指标获取建议。

1. 点「启动模拟」打开前台动画和定时任务。定时任务每秒触发一次，截止时间为 120 ms。
2. 无压力时也可以分析意图。需要对照高压时，在基线采样完成后点「开始施压」。默认启动 6 个后台批处理进程。
3. 确认 Agent 理解正确后，点「试跑策略」。系统保持现有负载，仅临时调整本轮进程。采样结束时再次读回优先级，恢复设置后，用前后指标核验目标是否达成。详细测量可在报告中展开。
4. 点击「解除压力」观察恢复，或直接「结束实验」。

## DeepSeek 配置

复制 `.env.example` 为项目根目录的 `.env`，填写 `DEEPSEEK_API_KEY`。默认模型为 `deepseek-flash`。每次调用读取当前配置。缺少密钥或 API 出错时，看板会说明原因，并标明使用的是本地规则。

后端向 `POST https://api.deepseek.com/chat/completions` 发送 `Authorization: Bearer <密钥>` 与 `Content-Type: application/json`。请求体格式如下：

```json
{
  "model": "deepseek-flash",
  "messages": [
    {"role": "system", "content": "将意图映射到 objective，返回允许的 action、中文 reason 和可选的 clarification。"},
    {"role": "user", "content": "{\"intent\":\"保存必须准时，界面尽量流畅\",\"constraints\":{\"max_periodic_misses\":0,\"max_foreground_p95_ms\":null,\"min_background_tasks_per_second\":null},\"metrics\":{\"periodic_misses\":2},\"allowed_actions\":[\"NO_OP\",\"PROTECT_DEADLINE\"]}"}
  ],
  "thinking": {"type": "disabled"},
  "response_format": {"type": "json_object"},
  "max_tokens": 400
}
```

使用 DeepSeek 分析意图时，请求包含输入的意图文本、汇总指标与本轮允许的动作。自动采集的 PID 和进程名称仅在本地处理，试跑报告根据本机采样生成。`.env` 已加入 Git 忽略项。

## 接口与进度

- [Python 接口文档](http://127.0.0.1:8000/docs) 可直接调用实验接口。`POST /api/experiment/start` 支持 `{"headless":true}`，用于无窗口验证。
- Spring Boot 提供固定路由的接口转发。试跑只接受本轮已生成的建议，执行前核对进程身份与优先级，采样完成后读回确认恢复。
