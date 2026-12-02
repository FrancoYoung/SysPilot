import argparse
import hashlib
import json
import msvcrt
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent
PYTHON_DIR = ROOT / "python"
BACKEND_DIR = ROOT / "backend"
FRONTEND_DIR = ROOT / "frontend"
RUN_DIR = ROOT / ".syspilot"
PYTHON_URL = "http://127.0.0.1:8000"
BACKEND_URL = "http://127.0.0.1:18080"
DASHBOARD_PORT = 5173
HTTP = build_opener(ProxyHandler({}))


def run(command, directory=ROOT):
    subprocess.run([str(part) for part in command], cwd=directory, check=True)


def require_tool(name, label):
    executable = shutil.which(name)
    if executable is None:
        raise RuntimeError(f"未找到 {label}，请安装后重新双击启动脚本。")
    return executable


def find_maven():
    executable = shutil.which("mvn.cmd")
    if executable:
        return executable
    maven_home = os.getenv("MAVEN_HOME") or os.getenv("M2_HOME")
    if maven_home:
        candidate = Path(maven_home) / "bin" / "mvn.cmd"
        if candidate.is_file():
            return candidate
    wrapper_cache = Path.home() / ".m2" / "wrapper" / "dists"
    candidates = list(wrapper_cache.glob("apache-maven-*/*/apache-maven-*/bin/mvn.cmd"))
    if candidates:
        return max(candidates, key=lambda candidate: candidate.stat().st_mtime)
    raise RuntimeError("首次打包需要 Maven。请安装 Maven 并将 bin 加入 PATH。")


def prepare_python():
    interpreter = PYTHON_DIR / ".venv" / "Scripts" / "python.exe"
    if not interpreter.is_file() or not interpreter.with_name("pip.exe").is_file():
        print("正在创建 Python 虚拟环境……", flush=True)
        run([sys.executable, "-m", "venv", ".venv"], PYTHON_DIR)
    digest = hashlib.sha256()
    for name in ("requirements.txt", "requirements-agent.txt"):
        digest.update((PYTHON_DIR / name).read_bytes())
    fingerprint = digest.hexdigest()
    marker = interpreter.parents[1] / ".syspilot-requirements"
    if not marker.is_file() or marker.read_text(encoding="ascii") != fingerprint:
        print("正在安装 Python 依赖……", flush=True)
        run([interpreter, "-m", "pip", "install", "-r", "requirements-agent.txt"], PYTHON_DIR)
        marker.write_text(fingerprint, encoding="ascii")
    return interpreter


def prepare_backend():
    pom = BACKEND_DIR / "pom.xml"
    project = ElementTree.parse(pom).getroot()
    namespace = {"pom": "http://maven.apache.org/POM/4.0.0"}
    name = project.findtext("pom:artifactId", namespaces=namespace)
    version = project.findtext("pom:version", namespaces=namespace)
    jar = BACKEND_DIR / "target" / f"{name}-{version}.jar"
    sources = (file.stat().st_mtime for file in (BACKEND_DIR / "src").rglob("*") if file.is_file())
    latest_change = max(pom.stat().st_mtime, max(sources, default=0))
    if not jar.is_file() or jar.stat().st_mtime < latest_change:
        print("正在打包 Spring Boot 后端……", flush=True)
        run([find_maven(), "-B", "package"], BACKEND_DIR)
    if not jar.is_file():
        raise RuntimeError("Maven 未生成预期的 Spring Boot 启动包。")
    return jar


def prepare_frontend():
    vite = FRONTEND_DIR / "node_modules" / "vite" / "bin" / "vite.js"
    installed_lock = FRONTEND_DIR / "node_modules" / ".package-lock.json"
    source_lock = FRONTEND_DIR / "package-lock.json"
    if not vite.is_file() or not installed_lock.is_file() or installed_lock.stat().st_mtime < source_lock.stat().st_mtime:
        print("正在安装前端依赖……", flush=True)
        run([
            require_tool("npm.cmd", "npm"), "ci", "--no-audit", "--no-fund",
            "--cache", RUN_DIR / "npm-cache",
        ], FRONTEND_DIR)
    return vite


def ensure_ports_free():
    for port in (8000, 18080):
        with socket.socket() as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError(f"本机端口 {port} 已有服务监听，请关闭该服务后重试。")


def choose_dashboard_port():
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", DASHBOARD_PORT))
        except OSError:
            probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def start_service(services, name, command, directory=ROOT):
    log = RUN_DIR / f"{name}.log"
    with log.open("wb") as output:
        process = subprocess.Popen(
            [str(part) for part in command], cwd=directory, stdin=subprocess.DEVNULL,
            stdout=output, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    services.append((name, process))
    print(f"正在启动 {name}，日志位于 {log}。", flush=True)


def check_services(services):
    for name, process in services:
        if process.poll() is not None:
            raise RuntimeError(f"{name} 已退出，退出码 {process.returncode}。请查看 {RUN_DIR / (name + '.log')}。")


def wait_ready(services, base_url):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        check_services(services)
        try:
            with HTTP.open(base_url + "/api/health", timeout=2) as response:
                if json.load(response).get("status") == "ok":
                    return
        except (OSError, URLError, ValueError):
            pass
        time.sleep(0.25)
    raise RuntimeError(f"{base_url} 的健康检查超时。请查看 {RUN_DIR} 中的启动日志。")


def stop_services(services):
    if services and services[0][1].poll() is None:
        request = Request(PYTHON_URL + "/api/experiment/stop", data=b"{}", method="POST", headers={"Content-Type": "application/json"})
        try:
            with HTTP.open(request, timeout=5):
                pass
        except (OSError, URLError):
            pass
    for name, process in reversed(services):
        if process.poll() is not None:
            continue
        if name == "Python":
            try:
                process.send_signal(signal.CTRL_BREAK_EVENT)
                process.wait(timeout=5)
                continue
            except (OSError, subprocess.TimeoutExpired):
                pass
        # Windows 上 Java 路径代理和虚拟环境启动器都可能另外创建服务进程。
        subprocess.run(
            ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if process.poll() is None:
            process.terminate()
        process.wait()


def launch(open_browser):
    if sys.version_info < (3, 12):
        raise RuntimeError("请使用 Python 3.12 或更高版本。")
    ensure_ports_free()
    java = require_tool("java", "JDK 21")
    node = require_tool("node", "Node.js 22")
    python = prepare_python()
    jar = prepare_backend()
    vite = prepare_frontend()
    services = []
    try:
        start_service(services, "Python", [python, "-u", "main.py"], PYTHON_DIR)
        wait_ready(services, PYTHON_URL)
        start_service(services, "Spring", [java, "-jar", jar], BACKEND_DIR)
        wait_ready(services, BACKEND_URL)
        dashboard_port = choose_dashboard_port()
        dashboard_url = f"http://127.0.0.1:{dashboard_port}"
        start_service(services, "Vite", [node, vite, "--port", dashboard_port], FRONTEND_DIR)
        wait_ready(services, dashboard_url)
        print(f"SysPilot 已启动。看板地址 {dashboard_url}，按 Ctrl+C 停止。", flush=True)
        if open_browser:
            try:
                os.startfile(dashboard_url)
            except OSError:
                print("无法自动打开浏览器，请手动访问看板地址。", flush=True)
        while True:
            check_services(services)
            time.sleep(0.5)
    finally:
        stop_services(services)


def main():
    signal.signal(signal.SIGBREAK, signal.default_int_handler)
    parser = argparse.ArgumentParser(description="启动 SysPilot 本地服务。")
    parser.add_argument("--no-browser", action="store_true", help="就绪后暂不打开浏览器。")
    args = parser.parse_args()
    try:
        RUN_DIR.mkdir(exist_ok=True)
        with (RUN_DIR / "launcher.lock").open("a+b") as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise RuntimeError("已有 SysPilot 启动脚本正在运行。") from error
            launch(not args.no_browser)
    except KeyboardInterrupt:
        print("SysPilot 已停止。")
        return 0
    except subprocess.CalledProcessError as error:
        print(f"依赖准备失败，退出码 {error.returncode}。请查看上方命令输出。", file=sys.stderr)
        return 1
    except (OSError, RuntimeError) as error:
        print(f"启动失败。{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
