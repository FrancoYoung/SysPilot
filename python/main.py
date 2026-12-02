import json
import math
import os
import subprocess
import sys
import time
from collections import deque
from concurrent.futures import Future
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock, Thread
from typing import Literal
from uuid import uuid4

import psutil
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from diagnosis import preview
from workload import PERIODIC_DEADLINE, PERIODIC_INTERVAL, ForegroundResponse

WINDOW_SECONDS = 5
WORKER_START_TIMEOUT = 5
CPU_SAMPLE_MIN_SECONDS = 0.5
MINIMUM_INCREASE = 0.20
WORKLOAD = Path(__file__).with_name("workload.py")
MEASUREMENT_FIELDS = (
    "foreground_p95_ms", "foreground_tasks_per_second", "background_tasks_per_second",
    "periodic_tasks", "periodic_misses",
)
PRIORITIES = {32: "Normal", 16384: "Below Normal", 64: "Idle", 32768: "Above Normal", 128: "High", 256: "Realtime"}


class Worker:
    def __init__(self, role, core, headless=False):
        command = [sys.executable, str(WORKLOAD), role, str(core)]
        if headless:
            command.append("--headless")
        feedback = role == "foreground" and not headless
        if feedback:
            command.append("--feedback")
        self.role = role
        self.core = core
        self.samples = deque(maxlen=600)
        self.lock = Lock()
        self.process = None
        self.child = subprocess.Popen(
            command, stdin=subprocess.PIPE if feedback else subprocess.DEVNULL,
            stdout=subprocess.PIPE, text=True, encoding="utf-8",
        )
        ready = Future()
        self.reader = Thread(target=self.read_samples, args=(ready,), daemon=True)
        self.reader.start()
        try:
            # Windows virtual environments can start Python through a separate launcher.
            startup = ready.result(timeout=WORKER_START_TIMEOUT)
            if not startup:
                raise RuntimeError("负载进程在就绪前退出。")
            process = psutil.Process(json.loads(startup)["pid"])
            if process.pid != self.child.pid and process.ppid() != self.child.pid:
                raise RuntimeError("负载进程的 PID 与启动器不匹配。")
            self.process = process
            self.created_at = self.process.create_time()
            self.name = self.process.name()
            self.original_priority = self.read_priority()
            self.process.cpu_percent()
            self.cpu_sampled_at = time.monotonic()
            self.cpu_percent = None
        except Exception:
            self.stop()
            raise

    def read_priority(self):
        value = self.process.nice()
        return PRIORITIES.get(value, str(value))

    def read_samples(self, ready):
        with self.child.stdout as stream:
            try:
                ready.set_result(stream.readline())
            except (OSError, ValueError) as error:
                ready.set_exception(error)
                return
            for line in stream:
                sample = json.loads(line)
                with self.lock:
                    self.samples.append(sample)

    def samples_since(self, start):
        with self.lock:
            return [sample for sample in self.samples if sample["time"] >= start]

    def show_response(self, level):
        if self.child.stdin is not None:
            try:
                os.write(self.child.stdin.fileno(), str(level).encode("ascii"))
            except OSError:
                pass

    def status(self):
        running = self.process.is_running()
        priority = cpu_percent = None
        if running:
            try:
                priority = self.read_priority()
                now = time.monotonic()
                if now - self.cpu_sampled_at >= CPU_SAMPLE_MIN_SECONDS:
                    self.cpu_percent = self.process.cpu_percent()
                    self.cpu_sampled_at = now
                cpu_percent = self.cpu_percent
            except psutil.NoSuchProcess:
                running = False
            except psutil.AccessDenied:
                pass
        return {
            "role": self.role,
            "pid": self.process.pid,
            "name": self.name,
            "created_at": self.created_at,
            "core": self.core,
            "running": running,
            "cpu_percent": cpu_percent,
            "original_priority": self.original_priority,
            "priority": priority,
        }

    def stop(self):
        if self.process is not None and self.process.pid != self.child.pid:
            try:
                self.process.terminate()
            except psutil.NoSuchProcess:
                pass
        if self.child.poll() is None:
            try:
                if self.process is None or self.process.pid == self.child.pid:
                    self.child.terminate()
                self.child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        self.reader.join(timeout=1)
        if self.child.stdin is not None:
            self.child.stdin.close()


class Experiment:
    def __init__(self, core, headless):
        self.id = str(uuid4())
        self.core = core
        self.foreground = Worker("foreground", core, headless)
        try:
            self.periodic = Worker("periodic", core)
        except Exception:
            self.foreground.stop()
            raise
        self.background = []
        self.set_phase("idle")
        self.baseline = None
        self.released_pressure = None
        self.response = ForegroundResponse()

    def set_phase(self, phase):
        self.phase = phase
        self.phase_started = time.perf_counter()
        self.phase_started_at = datetime.now(timezone.utc).isoformat()

    def apply_pressure(self, count):
        workers = []
        try:
            for _ in range(count):
                workers.append(Worker("background", self.core))
        except Exception:
            for worker in workers:
                worker.stop()
            raise
        self.background = workers
        self.set_phase("pressure")

    def release_pressure(self, pressure):
        for worker in self.background:
            worker.stop()
        self.background.clear()
        self.released_pressure = pressure
        self.set_phase("recovery")

    def stop(self):
        for worker in [*self.background, self.periodic, self.foreground]:
            worker.stop()

    def snapshot(self):
        now = time.perf_counter()
        observed_at = datetime.now(timezone.utc)
        start = max(self.phase_started, now - WINDOW_SECONDS)
        ready = now - self.phase_started >= WINDOW_SECONDS
        workers = [self.foreground, self.periodic, *self.background]
        processes = [worker.status() for worker in workers]
        latencies = sorted(
            sample["latency_ms"] for sample in self.foreground.samples_since(start)
            if sample["submitted_at"] >= self.phase_started and sample["time"] <= now
        )
        p95 = None
        if ready and latencies and processes[0]["running"]:
            p95 = round(latencies[math.ceil(len(latencies) * 0.95) - 1], 2)
        baseline_p95 = self.baseline["foreground_p95_ms"] if self.baseline else None
        previous_level = self.response.level
        self.response.update(p95, baseline_p95, now)
        if previous_level != self.response.level:
            self.foreground.show_response(self.response.level)
        completed = sum(
            start <= finished <= now
            for worker in self.background
            for sample in worker.samples_since(start)
            for finished in sample["completions"]
        )
        releases = [
            sample for sample in self.periodic.samples_since(start)
            if sample["released_at"] >= start and sample["time"] <= now
        ]
        periodic_tasks = len(releases) if releases and processes[1]["running"] else None
        metrics = {
            "foreground_p95_ms": p95,
            "foreground_tasks_per_second": round(len(latencies) / WINDOW_SECONDS, 2) if p95 is not None else None,
            "background_tasks_per_second": round(completed / WINDOW_SECONDS, 2) if ready else None,
            "periodic_tasks": periodic_tasks,
            "periodic_misses": sum(sample["missed"] for sample in releases) if periodic_tasks is not None else None,
        }
        measurement = metrics if p95 is not None else None
        return {
            "id": self.id,
            "observed_at": observed_at.isoformat(),
            "phase_started_at": self.phase_started_at,
            "window_started_at": (observed_at - timedelta(seconds=now - start)).isoformat(),
            "phase": self.phase,
            "core": self.core,
            "window_seconds": WINDOW_SECONDS,
            "window_ready": ready,
            "foreground_samples": len(latencies),
            "foreground_response": self.response.status(),
            "periodic_interval_seconds": PERIODIC_INTERVAL,
            "periodic_deadline_ms": round(PERIODIC_DEADLINE * 1000),
            **metrics,
            "baseline_p95_ms": baseline_p95,
            "comparison": {
                "baseline": self.baseline,
                "pressure": measurement if self.phase == "pressure" else self.released_pressure,
                "recovery": measurement if self.phase == "recovery" else None,
            },
            "system_cpu_percent": psutil.cpu_percent(),
            "system_memory_percent": psutil.virtual_memory().percent,
            "processes": processes,
        }


class StartRequest(BaseModel):
    core: int | None = Field(default=None, ge=0)
    headless: bool = False


class PressureRequest(BaseModel):
    workers: int = Field(default=3, ge=1, le=8)


class PreviewRequest(BaseModel):
    goal: Literal["foreground", "background"] = "foreground"


experiment: Experiment | None = None
state_lock = Lock()


def active_experiment():
    if experiment is None:
        raise HTTPException(409, "请先启动实验。")
    return experiment


@asynccontextmanager
async def lifespan(_app):
    try:
        yield
    finally:
        stop_experiment()


app = FastAPI(title="SysPilot 实验服务", lifespan=lifespan)


@app.get("/api/health")
def health():
    return {"status": "ok", "platform": os.name}


@app.get("/api/experiment")
def read_experiment():
    with state_lock:
        return experiment.snapshot() if experiment else None


@app.post("/api/experiment/start", status_code=201)
def start_experiment(request: StartRequest):
    global experiment
    with state_lock:
        if experiment is not None:
            raise HTTPException(409, "已有运行中的实验。")
        allowed_cores = psutil.Process().cpu_affinity()
        core = allowed_cores[0] if request.core is None else request.core
        if core not in allowed_cores:
            raise HTTPException(422, "所选逻辑核心当前不可用。")
        experiment = Experiment(core, request.headless)
        return experiment.snapshot()


@app.post("/api/experiment/baseline")
def record_baseline():
    with state_lock:
        current = active_experiment()
        snapshot = current.snapshot()
        if current.phase != "idle" or snapshot["foreground_p95_ms"] is None:
            raise HTTPException(409, "请等待无压力采样窗口完成后记录基线。")
        current.baseline = {field: snapshot[field] for field in MEASUREMENT_FIELDS}
        snapshot["comparison"]["baseline"] = current.baseline
        return dict(snapshot, baseline_p95_ms=current.baseline["foreground_p95_ms"])


@app.post("/api/experiment/pressure")
def start_pressure(request: PressureRequest):
    with state_lock:
        current = active_experiment()
        if current.phase != "idle" or current.baseline is None:
            raise HTTPException(409, "请先记录无压力基线，每轮实验只启动一次后台压力。")
        current.apply_pressure(request.workers)
        return current.snapshot()


@app.post("/api/experiment/release")
def release_pressure():
    with state_lock:
        current = active_experiment()
        if current.phase == "idle":
            raise HTTPException(409, "请先启动后台压力。")
        if current.phase == "pressure":
            current.release_pressure(current.snapshot()["comparison"]["pressure"])
        return current.snapshot()


@app.post("/api/experiment/preview")
def preview_experiment(request: PreviewRequest):
    with state_lock:
        snapshot = active_experiment().snapshot()
    workers = [
        row for row in snapshot["processes"] if row["role"] == "background" and row["running"] and row["priority"] is not None
    ]
    evidence = {key: snapshot[key] for key in (
        "id", "observed_at", "window_started_at", "phase", "window_seconds", "foreground_samples", "foreground_p95_ms",
        "baseline_p95_ms", "background_tasks_per_second", "periodic_tasks", "periodic_misses",
    )}
    return preview(request.goal, dict(evidence, minimum_increase=MINIMUM_INCREASE), workers)


@app.post("/api/experiment/stop", status_code=204)
def stop_experiment():
    global experiment
    with state_lock:
        if experiment is not None:
            experiment.stop()
            experiment = None


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
