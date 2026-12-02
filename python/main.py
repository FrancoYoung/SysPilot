import json
import math
import os
import subprocess
import sys
import time
from collections import deque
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

WINDOW_SECONDS = 5
MINIMUM_INCREASE = 0.20
WORKLOAD = Path(__file__).with_name("workload.py")
PRIORITIES = {32: "Normal", 16384: "Below Normal", 64: "Idle", 32768: "Above Normal", 128: "High", 256: "Realtime"}


class Worker:
    def __init__(self, role, core, headless=False):
        command = [sys.executable, str(WORKLOAD), role, str(core)]
        if headless:
            command.append("--headless")
        self.child = subprocess.Popen(command, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        try:
            self.process = psutil.Process(self.child.pid)
            self.created_at = self.process.create_time()
            self.name = self.process.name()
            self.original_priority = self.read_priority()
            self.process.cpu_percent()
        except Exception:
            self.stop()
            self.child.stdout.close()
            raise
        self.role = role
        self.core = core
        self.samples = deque(maxlen=600)
        self.lock = Lock()
        self.reader = Thread(target=self.read_samples, daemon=True)
        self.reader.start()

    def read_priority(self):
        value = self.process.nice()
        return PRIORITIES.get(value, str(value))

    def read_samples(self):
        with self.child.stdout as stream:
            for line in stream:
                sample = json.loads(line)
                with self.lock:
                    self.samples.append(sample)

    def samples_since(self, start):
        with self.lock:
            return [sample for sample in self.samples if sample["time"] >= start]

    def status(self):
        running = self.child.poll() is None
        priority = cpu_percent = None
        if running:
            try:
                priority = self.read_priority()
                cpu_percent = self.process.cpu_percent()
            except psutil.NoSuchProcess:
                running = False
            except psutil.AccessDenied:
                pass
        return {
            "role": self.role,
            "pid": self.child.pid,
            "name": self.name,
            "created_at": self.created_at,
            "core": self.core,
            "running": running,
            "cpu_percent": cpu_percent,
            "original_priority": self.original_priority,
            "priority": priority,
        }

    def stop(self):
        if self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        if hasattr(self, "reader"):
            self.reader.join(timeout=1)


class Experiment:
    def __init__(self, core, headless):
        self.id = str(uuid4())
        self.core = core
        self.foreground = Worker("foreground", core, headless)
        self.background = []
        self.phase = "idle"
        self.phase_started = time.monotonic()
        self.baseline = None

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
        self.phase = "pressure"
        self.phase_started = time.monotonic()

    def stop(self):
        for worker in [*self.background, self.foreground]:
            worker.stop()

    def snapshot(self):
        now = time.monotonic()
        observed_at = datetime.now(timezone.utc)
        start = max(self.phase_started, now - WINDOW_SECONDS)
        ready = now - self.phase_started >= WINDOW_SECONDS
        workers = [self.foreground, *self.background]
        processes = [worker.status() for worker in workers]
        latencies = sorted(sample["latency_ms"] for sample in self.foreground.samples_since(start))
        p95 = None
        if ready and latencies and processes[0]["running"]:
            p95 = round(latencies[math.ceil(len(latencies) * 0.95) - 1], 2)
        completed = sum(
            start <= finished <= now
            for worker in self.background
            for sample in worker.samples_since(start)
            for finished in sample["completions"]
        )
        return {
            "id": self.id,
            "observed_at": observed_at.isoformat(),
            "window_started_at": (observed_at - timedelta(seconds=now - start)).isoformat(),
            "phase": self.phase,
            "core": self.core,
            "window_seconds": WINDOW_SECONDS,
            "window_ready": ready,
            "foreground_samples": len(latencies),
            "foreground_p95_ms": p95,
            "background_tasks_per_second": round(completed / WINDOW_SECONDS, 2) if ready else None,
            "baseline_p95_ms": self.baseline,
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
        current.baseline = snapshot["foreground_p95_ms"]
        return dict(snapshot, baseline_p95_ms=current.baseline)


@app.post("/api/experiment/pressure")
def start_pressure(request: PressureRequest):
    with state_lock:
        current = active_experiment()
        if current.phase != "idle" or current.baseline is None:
            raise HTTPException(409, "请先记录无压力基线，每轮实验只启动一次后台压力。")
        current.apply_pressure(request.workers)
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
        "baseline_p95_ms", "background_tasks_per_second",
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
