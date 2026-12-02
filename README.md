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

## 高压实验

1. 点击「启动实验」。置顶小球随前台任务完成而移动，定时任务每秒触发一次，截止时间为 120 ms。
2. 基线采样完成后点击「开始施压」。看板记录基线并启动后台进程，默认高压为 6 个，可在「压力设置」选标准的 3 个。三类任务争用同一逻辑核心。
3. 施压采样完成后点击「调用 Agent」，查看分析时的前台 P95、后台吞吐量、定时任务超时次数和策略建议。首次按前台优先分析，可在结果卡切换到后台优先。
4. 点击「解除压力」可以观察恢复，或直接「结束实验」停止本轮负载。结束后看板保留已采集的阶段数据和最近一次建议。

前台优先在前台 P95 升幅达到 20% 时建议降低普通后台进程的优先级。后台优先建议恢复曾被下调的后台进程，或将普通后台进程提到高于普通。调用 Agent 仅生成策略预览，便于在持续施压时比较建议。

## 接口与进度

- [Python 接口文档](http://127.0.0.1:8000/docs) 可直接调用实验接口。`POST /api/experiment/start` 支持 `{"headless":true}`，用于无窗口验证。
- Spring Boot 当前提供固定路由的接口转发。授权签发、进程白名单执行校验、H2 审计与自动回滚属于后续闭环。当前阶段的优先级建议仅在预览中返回。
