# SysPilot

SysPilot 是 Windows 11 上的 CPU 争用实验平台。第一阶段覆盖实验启动、无压力基线、后台施压、同屏监控、影子预览和实验清理。

## 启动

准备 Python 3.12（含 Tkinter）、JDK 21 和 Node.js 22，确保 `python`、`java` 和 `node` 可从终端运行。首次打包后端还需要 Maven 3.9。

在 Windows 资源管理器中双击 `start.cmd`，或在仓库根目录运行 `.\start.cmd`。首次启动会创建 Python 虚拟环境、安装依赖并打包后端。三个服务就绪后会自动打开 [SysPilot 看板](http://127.0.0.1:5173)。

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

## 演示流程

1. 点击「启动实验」。置顶动画里的小球每完成一个前台计算任务就移动一格。
2. 等待无压力采样完成，点击「记录基线」。
3. 选择增强（6 个进程）或标准（3 个进程）并点击「开始施压」。前后台会争用同一逻辑核心。观察小球速度以及看板上的前台 P95 和完成速率。
4. 施压采样结束后，在「策略预览」直接点击「前台优先」或「后台优先」。前台 P95 升幅达到 20% 时，前台优先建议降低普通后台进程的优先级。后台优先会优先建议恢复之前被下调的后台进程，或建议将普通后台进程提到高于普通。两种操作都只生成建议。
5. 点击「解除压力」，观察同一个小球在后台进程停止后的表现。恢复采样完成后，看板会展示三个阶段的对照。点击「结束实验」停止前台负载并保留本轮结果。

前台 P95 衡量单次固定计算任务从提交到完成的延迟。恢复阶段用来观察移除争用后的表现。评估优先级调整的收益还需要在同等后台压力下对比调度前后的数据。

## 接口与进度

- [Python 接口文档](http://127.0.0.1:8000/docs) 可直接调用实验接口。`POST /api/experiment/start` 支持 `{"headless":true}`，用于无窗口验证。
- Spring Boot 当前提供固定路由的接口转发。授权签发、进程白名单执行校验、H2 审计与自动回滚属于后续闭环。当前阶段的优先级建议仅在预览中返回。
