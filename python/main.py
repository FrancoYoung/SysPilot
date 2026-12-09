import json
import math
import os
import subprocess
import sys
import time
from collections import Counter, deque
from concurrent.futures import Future
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Annotated, Literal
from uuid import uuid4

import psutil
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, StringConstraints

from diagnosis import decide, preview
from experiment_history import archive, recall, recent
from trial_report import evaluate_gain, summarize_trial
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
TRIAL_PRIORITIES = {label: value for value, label in PRIORITIES.items() if label not in ("High", "Realtime")}


class Worker:
    def __init__(self, role, core, headless=False, deadline=None):
        command = [sys.executable, str(WORKLOAD), role, str(core)]
        if deadline is not None:
            command.extend(["--deadline", str(deadline)])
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
            startup = json.loads(startup)
            self.first_release_at = startup.get("first_release_at")
            process = psutil.Process(startup["pid"])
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

    def set_priority(self, label):
        if not self.process.is_running() or self.process.create_time() != self.created_at:
            raise psutil.NoSuchProcess(self.process.pid)
        self.process.nice(TRIAL_PRIORITIES[label])
        if self.read_priority() != label:
            raise RuntimeError("优先级读回与目标不一致。")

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
        priority = cpu_percent = memory_mb = None
        if running:
            try:
                priority = self.read_priority()
                now = time.monotonic()
                if now - self.cpu_sampled_at >= CPU_SAMPLE_MIN_SECONDS:
                    self.cpu_percent = self.process.cpu_percent()
                    self.cpu_sampled_at = now
                cpu_percent = self.cpu_percent
                memory_mb = round(self.process.memory_info().rss / 1024**2, 1)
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
            "memory_mb": memory_mb,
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
    def __init__(self, core, headless, automatic=False):
        self.auto = {"samples": {}, "message": "正在采集无压力基线"} if automatic else None
        self.cancel = Event()
        self.window = 3 if automatic else WINDOW_SECONDS
        deadline = time.perf_counter() + 25 if automatic else None
        self.id = str(uuid4())
        self.core = core
        self.foreground = Worker("foreground", core, headless, deadline)
        try:
            self.periodic = Worker("periodic", core, deadline=deadline)
        except Exception:
            self.foreground.stop()
            raise
        self.background = []
        self.worker_count = 0
        self.records = []
        self.set_phase("idle")
        self.baseline = None
        self.released_pressure = None
        self.response = ForegroundResponse()
        self.analysis = None
        self.trial = None
        self.trial_event = None
        self.trial_changes = []
        self.trial_finished_at = None

    def set_phase(self, phase):
        self.phase = phase
        self.phase_started = time.perf_counter()
        self.phase_started_at = datetime.now(timezone.utc).isoformat()

    def apply_pressure(self, count):
        deadline = time.perf_counter() + 15 if self.auto else None
        workers = []
        try:
            for _ in range(count):
                workers.append(Worker("background", self.core, deadline=deadline))
        except Exception:
            for worker in workers:
                worker.stop()
            raise
        self.background = workers
        self.worker_count = count
        self.set_phase("pressure")

    def release_pressure(self, pressure):
        if not self.finish_trial("cancelled"):
            raise HTTPException(409, "仍有优先级未恢复，请结束实验清理负载。")
        for worker in self.background:
            worker.stop()
        self.background.clear()
        self.released_pressure = pressure
        self.set_phase("recovery")

    def stop(self):
        self.cancel.set()
        self.finish_trial("cancelled")
        for worker in [*self.background, self.periodic, self.foreground]:
            worker.stop()

    def start_trial(self, analysis_id):
        if self.trial_changes:
            raise HTTPException(409, "已有试跑或恢复任务未完成。")
        analysis = self.analysis
        if not analysis or analysis["analysis_id"] != analysis_id or analysis["evidence"]["phase"] != self.phase:
            raise HTTPException(409, "实验状态已变化，请重新调用 Agent。")
        before = self.snapshot(measurement_started=self.trial_finished_at)
        if (before["foreground_p95_ms"] is None or before["periodic_tasks"] is None
            or not all(row["running"] for row in before["processes"])):
            raise HTTPException(409, "请等待完整采样窗口后再试跑。")
        workers = {worker.process.pid: worker for worker in [self.periodic, *self.background]}
        changes = []
        for target in analysis["targets"]:
            worker = workers.get(target["pid"])
            try:
                valid = (worker is not None and worker.process.is_running() and worker.created_at == target["created_at"]
                         and target["priority"] in TRIAL_PRIORITIES and target["suggested_priority"] in TRIAL_PRIORITIES
                         and worker.read_priority() == target["priority"])
            except (psutil.Error, OSError):
                valid = False
            if not valid:
                raise HTTPException(409, "目标进程或优先级已变化，请重新调用 Agent。")
            changes.append((worker, target))
        if not changes:
            raise HTTPException(409, "当前建议无需调整进程。")

        self.trial = {
            "status": "running", "analysis_id": analysis_id, "phase": self.phase,
            "intent": analysis.get("intent"), "decision": analysis.get("decision"),
            "targets": [{key: target.get(key) for key in ("pid", "created_at", "priority", "suggested_priority")}
                        for _, target in changes],
            "before": {key: before[key] for key in MEASUREMENT_FIELDS},
        }
        self.trial["before"]["foreground_samples"] = before["foreground_samples"]
        self.analysis = None
        self.trial_event = Event()
        try:
            applied = Counter()
            for worker, target in changes:
                previous, requested = target["priority"], target["suggested_priority"]
                self.trial_changes.append((worker, previous, requested))
                worker.set_priority(requested)
                applied[worker.role, previous, requested] += 1
            self.trial["actions"] = [
                {"role": role, "before": previous, "after": requested, "count": count}
                for (role, previous, requested), count in applied.items()
            ]
            if self.auto:
                return
            Thread(target=complete_trial, args=(self, self.trial_event, time.perf_counter()), daemon=True).start()
        except (psutil.Error, OSError, RuntimeError):
            self.finish_trial("failed")
            raise HTTPException(409, "试跑未能应用，请查看恢复状态。")

    def finish_trial(self, status, after=None):
        if not self.trial_changes:
            return True
        self.trial_event.set()
        unrestored = []
        targets = {row["pid"]: row for row in self.trial["targets"]}
        for worker, priority, requested in reversed(self.trial_changes):
            target = targets[worker.process.pid]
            try:
                worker.set_priority(priority)
                target["readback"] = priority
            except psutil.NoSuchProcess:
                target["readback"] = "已退出"
            except (psutil.Error, OSError, RuntimeError):
                target["readback"] = "未确认"
                unrestored.append((worker, priority, requested))
        self.trial_changes = unrestored
        report = None
        if status == "completed" and not unrestored:
            report = summarize_trial(self.trial["intent"], self.trial["before"], after)
        self.trial = dict(self.trial, status=status if not unrestored else "failed", after=after,
                          restored=not unrestored, report=report)
        self.trial_finished_at = time.perf_counter()
        if not self.auto:
            self.trial["saved"] = archive(self)
        return not unrestored

    def snapshot(self, measurement_started=None):
        now = time.perf_counter()
        observed_at = datetime.now(timezone.utc)
        phase_start = max(self.phase_started, measurement_started or self.phase_started)
        start = max(phase_start, now - self.window)
        ready = now - phase_start >= self.window
        workers = [self.foreground, self.periodic, *self.background]
        processes = [worker.status() for worker in workers]
        latencies = sorted(
            sample["latency_ms"] for sample in self.foreground.samples_since(start)
            if sample["submitted_at"] >= phase_start and sample["time"] <= now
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
        periodic_tasks = periodic_misses = None
        first_release = self.periodic.first_release_at
        if first_release is not None and processes[1]["running"]:
            first = max(0, math.ceil((start - first_release) / PERIODIC_INTERVAL))
            last = math.floor((now - PERIODIC_DEADLINE - first_release) / PERIODIC_INTERVAL)
            if last >= first:
                on_time = sum(
                    first <= round((sample["released_at"] - first_release) / PERIODIC_INTERVAL) <= last
                    for sample in self.periodic.samples_since(start)
                    if not sample["missed"] and sample["time"] <= now
                )
                periodic_tasks = last - first + 1
                periodic_misses = periodic_tasks - on_time
        metrics = {
            "foreground_p95_ms": p95,
            "foreground_tasks_per_second": round(len(latencies) / self.window, 2) if p95 is not None else None,
            "background_tasks_per_second": round(completed / self.window, 2) if ready else None,
            "periodic_tasks": periodic_tasks,
            "periodic_misses": periodic_misses,
        }
        measurement = metrics if p95 is not None else None
        return {
            "id": self.id,
            "observed_at": observed_at.isoformat(),
            "phase_started_at": self.phase_started_at,
            "window_started_at": (observed_at - timedelta(seconds=now - start)).isoformat(),
            "phase": self.phase,
            "core": self.core,
            "window_seconds": self.window,
            "auto": self.auto,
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
            "trial": self.trial,
        }


class StartRequest(BaseModel):
    core: int | None = Field(default=None, ge=0)
    headless: bool = False


class PressureRequest(BaseModel):
    workers: int = Field(default=3, ge=1, le=8)


class PreviewRequest(BaseModel):
    goal: Literal["foreground", "background"] = "foreground"
    intent: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)] | None = None


class TrialRequest(BaseModel):
    analysis_id: str


experiment: Experiment | None = None
state_lock = Lock()


class ProcessMonitor:
    def __init__(self):
        self.lock = Lock()
        self.tracked = {}
        self.last_sampled_at = 0.0
        self.cached = None
        self.logical_cpus = psutil.cpu_count(logical=True) or 1
        self.previous_times = []

    def sample_cores(self):
        # 请求可能由不同线程处理，共用上一次 Windows 累计时间作为采样起点。
        previous = self.previous_times
        current = psutil.cpu_times(percpu=True)
        self.previous_times = current
        if len(previous) != len(current):
            return [None] * len(current)
        loads = []
        for start, end in zip(previous, current):
            busy = (end.user - start.user) + (end.system - start.system)
            idle = end.idle - start.idle
            total = busy + idle
            loads.append(round(100 * busy / total, 1) if total > 0 and min(busy, idle) >= 0 else None)
        return loads

    def sample(self, managed_processes):
        now = time.monotonic()
        with self.lock:
            if self.cached is not None and now - self.last_sampled_at < CPU_SAMPLE_MIN_SECONDS:
                return self._merge_managed(self.cached, managed_processes)
            seen = set()
            items = []
            total_count = 0
            for proc in psutil.process_iter(["pid", "name", "create_time"]):
                pid = proc.info.get("pid")
                if not pid:
                    continue
                total_count += 1
                created_at = proc.info.get("create_time") or 0.0
                key = (pid, created_at)
                seen.add(key)
                tracked_proc = self.tracked.get(key)
                if tracked_proc is None:
                    tracked_proc = proc
                    self.tracked[key] = tracked_proc
                    try:
                        tracked_proc.cpu_percent(interval=None)
                    except (psutil.Error, OSError):
                        continue
                    raw_cpu = 0.0
                else:
                    try:
                        raw_cpu = tracked_proc.cpu_percent(interval=None)
                    except (psutil.Error, OSError):
                        continue
                try:
                    memory_mb = round(tracked_proc.memory_info().rss / (1024 * 1024), 1)
                except (psutil.Error, OSError):
                    memory_mb = None
                try:
                    priority_val = tracked_proc.nice()
                    priority = PRIORITIES.get(priority_val, str(priority_val))
                except (psutil.Error, OSError):
                    priority = None
                cpu_percent = round(min(100.0, raw_cpu / self.logical_cpus), 1)
                items.append({
                    "pid": pid,
                    "name": proc.info.get("name") or f"PID {pid}",
                    "created_at": created_at,
                    "cpu_percent": cpu_percent,
                    "core_cpu_percent": round(raw_cpu, 1),
                    "memory_mb": memory_mb,
                    "priority": priority,
                    "role": "other",
                    "running": True,
                    "is_experiment": False,
                })
            for stale_key in list(self.tracked.keys()):
                if stale_key not in seen:
                    del self.tracked[stale_key]
            self.last_sampled_at = now
            memory = psutil.virtual_memory()
            loads = self.sample_cores()
            self.logical_cpus = len(loads) or self.logical_cpus
            self.cached = {
                "observed_at": datetime.now(timezone.utc).isoformat(),
                "logical_cpus": self.logical_cpus,
                "core_cpu_percents": loads,
                "system_cpu_percent": round(psutil.cpu_percent(interval=None), 1),
                "system_memory_percent": round(memory.percent, 1),
                "memory_total_mb": memory.total / 1024**2,
                "memory_available_mb": memory.available / 1024**2,
                "total_processes": total_count,
                "processes": items,
            }
            return self._merge_managed(self.cached, managed_processes)

    def _merge_managed(self, snapshot, managed_processes):
        managed_by_pid = {row["pid"]: row for row in managed_processes}
        merged = []
        included_pids = set()
        for item in snapshot["processes"]:
            managed = managed_by_pid.get(item["pid"])
            if managed is not None:
                included_pids.add(item["pid"])
                core_cpu = managed.get("cpu_percent")
                sys_cpu = (
                    round(min(100.0, core_cpu / self.logical_cpus), 1)
                    if core_cpu is not None
                    else item["cpu_percent"]
                )
                merged.append({
                    **item,
                    "role": managed["role"],
                    "core": managed.get("core"),
                    "running": managed["running"],
                    "original_priority": managed.get("original_priority"),
                    "priority": managed.get("priority") or item["priority"],
                    "cpu_percent": sys_cpu,
                    "core_cpu_percent": round(core_cpu, 1) if core_cpu is not None else item["core_cpu_percent"],
                    "is_experiment": True,
                })
            else:
                merged.append(item)
        for managed in managed_processes:
            if managed["pid"] not in included_pids:
                core_cpu = managed.get("cpu_percent")
                merged.append({
                    "pid": managed["pid"],
                    "name": managed["name"],
                    "created_at": managed["created_at"],
                    "cpu_percent": round(min(100.0, core_cpu / self.logical_cpus), 1) if core_cpu is not None else 0.0,
                    "core_cpu_percent": round(core_cpu, 1) if core_cpu is not None else 0.0,
                    "memory_mb": managed.get("memory_mb"),
                    "priority": managed.get("priority"),
                    "original_priority": managed.get("original_priority"),
                    "core": managed.get("core"),
                    "role": managed["role"],
                    "running": managed["running"],
                    "is_experiment": True,
                })
        merged.sort(key=lambda row: (not row["is_experiment"], -(row["cpu_percent"] or 0.0), -(row["memory_mb"] or 0.0)))
        return {
            **snapshot,
            "processes": merged,
        }


process_monitor = ProcessMonitor()


def complete_trial(current, cancelled, started_at):
    if cancelled.wait(WINDOW_SECONDS + 0.25):
        return
    with state_lock:
        if experiment is not current or cancelled.is_set():
            return
        after = None
        try:
            sample = current.snapshot(measurement_started=started_at)
            priorities = {row["pid"]: row["priority"] for row in sample["processes"]}
            applied = all(priorities.get(worker.process.pid) == requested for worker, _, requested in current.trial_changes)
            if (sample["foreground_p95_ms"] is not None and sample["periodic_tasks"] is not None
                and applied and all(row["running"] for row in sample["processes"])):
                after = {key: sample[key] for key in MEASUREMENT_FIELDS}
                after["foreground_samples"] = sample["foreground_samples"]
        finally:
            current.finish_trial("completed" if after else "failed", after)


def active_experiment():
    if experiment is None:
        raise HTTPException(409, "请先启动实验。")
    if experiment.auto:
        raise HTTPException(409, "自动对照中，请先停止本轮实验。")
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


@app.get("/api/processes")
def list_processes():
    with state_lock:
        managed = [worker.status() for worker in [experiment.foreground, experiment.periodic, *experiment.background]] if experiment else []
    return process_monitor.sample(managed)


@app.get("/api/experiment")
def read_experiment():
    with state_lock:
        return experiment.snapshot() if experiment else None


last_auto = None


def finish_auto(current, message, status="failed"):
    global experiment, last_auto
    current.stop()
    if current.trial_changes:
        status = "failed"
        message = "恢复读回未通过，已停止实验负载。"
    last_auto = dict(current.auto, id=current.id, message=message, status=status, final_phase=current.phase)
    last_auto["saved"] = archive(current, last_auto)
    experiment = None


def auto_step(current):
    phase = current.phase
    result = current.auto
    samples = result["samples"]
    if phase == "kept":
        return rollback_control(current)
    snapshot = current.snapshot()
    if not all(row["running"] for row in snapshot["processes"]):
        finish_auto(current, "实验进程已退出，已中止并清理负载。")
        return
    sample = {key: snapshot[key] for key in MEASUREMENT_FIELDS}
    sample["foreground_samples"] = snapshot["foreground_samples"]
    samples[phase] = sample
    if phase == "idle":
        if not sample["foreground_p95_ms"]:
            finish_auto(current, "无有效前台基线，未施压。")
            return
        current.baseline = sample
        current.apply_pressure(2)
        result["message"] = "正在采集未调整的竞争基线"
    elif phase == "pressure":
        workers = [row for row in snapshot["processes"] if row["role"] == "background"]
        plan = decide({"goal": "foreground", "workers": workers,
                       "evidence": dict(snapshot, minimum_increase=MINIMUM_INCREASE)})
        result["diagnosis"] = {
            "decision": plan["decision"], "reason": plan["reason"],
            "baseline": snapshot["baseline_p95_ms"], "current": sample["foreground_p95_ms"],
        }
        if not sample["background_tasks_per_second"] or len(plan["targets"]) != 2:
            finish_auto(current, "未调整。" + (plan["reason"] if not plan["targets"] else "无法取得完整竞争基线。"), "skipped")
            return
        result["memory"] = recall(current.records, current, sample, plan)
        current.analysis = dict(plan, analysis_id=str(uuid4()), evidence={"phase": phase})
        current.start_trial(current.analysis["analysis_id"])
        samples[phase] = current.trial["before"]
        result["pids"] = [row["pid"] for row in workers]
        result["message"] = "已降低两个后台进程的优先级，正在复测"
        current.set_phase("adjusted")
    elif phase == "adjusted":
        if any(worker.read_priority() != requested for worker, _, requested in current.trial_changes):
            finish_auto(current, "优先级发生变化，已中止并清理负载。")
            return
        verdict = evaluate_gain(samples["pressure"], sample)
        result["verdict"] = verdict
        if verdict["keep"]:
            current.set_phase("kept")
            result["message"] = "收益达标，保留策略 2 秒后恢复做对照"
        else:
            rollback_control(current)
    elif phase == "rollback":
        if any(worker.read_priority() != worker.original_priority for worker in current.background):
            finish_auto(current, "恢复后优先级不一致，对照无效。")
            return
        if not sample["foreground_p95_ms"]:
            finish_auto(current, "已恢复，回滚后前台样本不足。")
            return
        outcome = "达标，短时保留后已恢复" if result["verdict"]["keep"] else "未达标或数据不足，已自动回滚"
        finish_auto(current, outcome + "。同压力对照完成，负载已停止。", "completed")


def rollback_control(current):
    if not current.finish_trial("completed", current.auto["samples"]["adjusted"]):
        finish_auto(current, "恢复失败，已停止负载。")
        return
    current.set_phase("rollback")
    current.auto["message"] = "已恢复原优先级，保持相同压力采集对照"


def run_auto(current):
    while not current.cancel.wait(2 if current.phase == "kept" else current.window + 0.15):
        with state_lock:
            if experiment is not current:
                return
            try:
                auto_step(current)
            except Exception:
                finish_auto(current, "采样或执行异常，已中止并清理负载。")
                return


@app.post("/api/experiment/auto", status_code=202)
def start_auto():
    global experiment
    records = recent()
    with state_lock:
        if experiment is not None:
            raise HTTPException(409, "已有运行中的实验。")
        cores = psutil.Process().cpu_affinity()
        if len(cores) < 2:
            raise HTTPException(409, "可用逻辑核心不足两个，已取消实验。")
        experiment = Experiment(cores[-1], headless=True, automatic=True)
        experiment.records = records
        try:
            snapshot = experiment.snapshot()
            Thread(target=run_auto, args=(experiment,), daemon=True).start()
            return snapshot
        except Exception:
            finish_auto(experiment, "自动对照启动失败。")
            raise


@app.post("/api/experiment/auto-result")
def auto_result():
    with state_lock:
        return last_auto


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
        if current.trial_changes:
            raise HTTPException(409, "请等待试跑和恢复完成。")
        snapshot = current.snapshot(measurement_started=current.trial_finished_at)
        if current.phase != "idle" or snapshot["foreground_p95_ms"] is None:
            raise HTTPException(409, "请等待无压力采样窗口完成后记录基线。")
        current.baseline = {field: snapshot[field] for field in MEASUREMENT_FIELDS}
        current.analysis = None
        snapshot["comparison"]["baseline"] = current.baseline
        return dict(snapshot, baseline_p95_ms=current.baseline["foreground_p95_ms"])


@app.post("/api/experiment/pressure")
def start_pressure(request: PressureRequest):
    with state_lock:
        current = active_experiment()
        if current.trial_changes:
            raise HTTPException(409, "请等待试跑和恢复完成。")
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
            pressure = current.snapshot(measurement_started=current.trial_finished_at)["comparison"]["pressure"]
            if current.trial and current.trial["phase"] == "pressure" and (current.trial_changes or pressure is None):
                pressure = current.trial["before"]
            current.release_pressure(pressure)
        return current.snapshot()


@app.post("/api/experiment/preview")
def preview_experiment(request: PreviewRequest):
    with state_lock:
        current = experiment
        if current and (current.auto or current.trial_changes):
            raise HTTPException(409, "请等待试跑和恢复完成。")
        snapshot = current.snapshot() if current else None
        baseline = current.baseline if current else None
        trial_finished_at = current.trial_finished_at if current else None
    if snapshot is None:
        cores = psutil.cpu_percent(interval=0.2, percpu=True)
        return preview(request.goal, {
            "phase": "system",
            "system_cpu_percent": round(sum(cores) / len(cores), 1),
            "system_memory_percent": psutil.virtual_memory().percent,
            "logical_cpus": len(cores),
            "busy_cores": sum(load >= 85 for load in cores),
        }, [], intent_text=request.intent)

    workers = [
        row for row in snapshot["processes"] if row["role"] in ("background", "periodic") and row["running"]
        and row["priority"] in TRIAL_PRIORITIES
    ]
    evidence = {key: snapshot[key] for key in (
        "id", "observed_at", "window_started_at", "phase", "window_seconds", "foreground_samples", "foreground_p95_ms",
        "baseline_p95_ms", "background_tasks_per_second", "periodic_tasks", "periodic_misses", "periodic_deadline_ms",
    )}
    result = preview(request.goal, dict(evidence, minimum_increase=MINIMUM_INCREASE), workers, intent_text=request.intent)
    if snapshot["phase"] == "pressure" and result["targets"]:
        result["memory"] = recall(recent(), current, snapshot, result)
    with state_lock:
        if (experiment is not current or current.phase_started_at != snapshot["phase_started_at"]
            or current.trial_changes or current.trial_finished_at != trial_finished_at or current.baseline is not baseline):
            raise HTTPException(409, "实验状态已变化，请重新调用 Agent。")
        current.analysis = dict(result, analysis_id=str(uuid4()))
        return current.analysis


@app.post("/api/experiment/trial", status_code=202)
def start_trial(request: TrialRequest):
    with state_lock:
        current = active_experiment()
        current.start_trial(request.analysis_id)
        return current.snapshot()


@app.post("/api/experiment/stop", status_code=204)
def stop_experiment():
    global experiment
    with state_lock:
        if experiment is not None:
            if experiment.auto:
                finish_auto(experiment, "已手动停止，未继续执行策略。", "cancelled")
                return
            experiment.stop()
            if not experiment.trial:
                archive(experiment)
            experiment = None


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
