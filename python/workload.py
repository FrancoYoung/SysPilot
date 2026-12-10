import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from queue import SimpleQueue
from threading import Thread

import psutil


FOREGROUND_INTERVAL = 0.04
FOREGROUND_TARGET_MS = 18.0
FOREGROUND_ITERATIONS = 360_000
RESPONSE_STYLES = (
    ("流畅", (110, 231, 183)),
    ("有点卡顿", (253, 224, 71)),
    ("非常卡顿", (251, 113, 133)),
)
RESPONSE_CONFIRM_SECONDS = 1.5
RESPONSE_TRANSITION_SECONDS = 0.3
PERIODIC_INTERVAL = 1.0
PERIODIC_DEADLINE = 0.12
PERIODIC_TARGET_MS = 32.0
PERIODIC_ITERATIONS = 420_000


def calibrate_iterations(target_ms, fallback):
    """Measure current core speed once so idle latency is predictable across P/E cores and CPUs."""
    probe = 60_000
    t0 = time.perf_counter()
    calculate(probe)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    if elapsed_ms <= 0.1:
        return fallback
    estimated = int(probe * (target_ms / elapsed_ms))
    return max(40_000, min(1_500_000, estimated))


def response_color(level):
    start = min(int(level), 1)
    fraction = level - start
    rgb = (
        round(low + fraction * (high - low))
        for low, high in zip(RESPONSE_STYLES[start][1], RESPONSE_STYLES[start + 1][1])
    )
    return "#" + "".join(f"{channel:02x}" for channel in rgb)


class ForegroundResponse:
    def __init__(self):
        self.level = None
        self.candidate = None
        self.candidate_since = 0

    def update(self, latency_ms, baseline_ms, now):
        if latency_ms is None:
            self.candidate = None
            return
        if baseline_ms is None or self.level is None:
            self.level = 0
            self.candidate = None
            return

        # A 40 ms reference floor avoids overreacting to small delays on faster machines.
        increase = (latency_ms - baseline_ms) / max(baseline_ms, 40)
        yellow = 0.15 if self.level >= 1 else 0.25
        red = 0.5 if self.level == 2 else 0.65
        level = 2 if increase >= red else 1 if increase >= yellow else 0
        if level == self.level:
            self.candidate = None
        elif level != self.candidate:
            self.candidate = level
            self.candidate_since = now
        elif now - self.candidate_since >= RESPONSE_CONFIRM_SECONDS:
            self.level = level
            self.candidate = None

    def status(self):
        if self.level is None:
            return None
        return {"label": RESPONSE_STYLES[self.level][0], "color": response_color(self.level)}


def read_response_levels(levels):
    # Each update is one ASCII digit, so any read can keep just its newest level.
    while data := os.read(sys.stdin.fileno(), 64):
        level = data[-1] - ord("0")
        if 0 <= level < len(RESPONSE_STYLES):
            levels.put(level)


def calculate(iterations):
    value = 0
    for index in range(iterations):
        value = (value * 33 + index) & 0xFFFFFFFF
    return value


def foreground_sample(submitted_at, iterations=FOREGROUND_ITERATIONS):
    calculate(iterations)
    completed = time.perf_counter()
    latency_ms = (completed - submitted_at) * 1000
    print(json.dumps({"time": completed, "submitted_at": submitted_at, "latency_ms": latency_ms}), flush=True)
    return latency_ms


def run_foreground(headless, feedback=False, iterations=FOREGROUND_ITERATIONS):
    if headless:
        while True:
            counter = time.perf_counter()
            foreground_sample(counter, iterations)
            time.sleep(max(0, FOREGROUND_INTERVAL - (time.perf_counter() - counter)))

    import tkinter as tk

    window = tk.Tk()
    window.title("SysPilot 前台实验负载")
    window.attributes("-topmost", True)
    window.geometry("-24-70")
    canvas = tk.Canvas(window, width=480, height=130, bg="#111827", highlightthickness=0)
    canvas.pack()
    canvas.create_text(12, 22, anchor="w", fill="#e5e7eb", text="每完成一个计算任务，小球前进一步")
    canvas.create_line(22, 65, 458, 65, fill="#475569", width=2)
    ball = canvas.create_oval(12, 55, 32, 75, fill="#94a3b8", outline="")
    timing = canvas.create_text(12, 105, anchor="w", fill="#cbd5e1", text="等待首个计算结果…")
    levels = SimpleQueue()
    if feedback:
        Thread(target=read_response_levels, args=(levels,), daemon=True).start()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = None
        submitted_at = None
        last_latency = None
        displayed = None
        target_level = None
        color_level = None
        last_frame = time.perf_counter()
        offset = 0

        def update_frame():
            nonlocal pending, submitted_at, last_latency, displayed, offset, target_level, color_level, last_frame
            if pending is not None and pending.done():
                last_latency = pending.result()
                offset = (offset + 14) % 872
                left = 12 + min(offset, 872 - offset)
                canvas.coords(ball, left, 55, left + 20, 75)
                pending = None
            now = time.perf_counter()
            if not levels.empty():
                target_level = levels.get_nowait()
                if color_level is None:
                    color_level = target_level
            if color_level is not None:
                step = (now - last_frame) / RESPONSE_TRANSITION_SECONDS
                color_level += max(-step, min(step, target_level - color_level))
            last_frame = now
            if last_latency is not None:
                detail = f"最近任务耗时  {last_latency:.1f} ms"
                visual = ("#94a3b8", detail) if color_level is None else (
                    response_color(color_level), f"{RESPONSE_STYLES[target_level][0]} · {detail}",
                )
                if visual != displayed:
                    canvas.itemconfigure(ball, fill=visual[0])
                    canvas.itemconfigure(timing, fill=visual[0], text=visual[1])
                    displayed = visual
            if pending is None and (submitted_at is None or now - submitted_at >= FOREGROUND_INTERVAL):
                submitted_at = now
                pending = pool.submit(foreground_sample, now, iterations)
            window.after(8, update_frame)

        update_frame()
        window.mainloop()


def run_background(memory_mb=0):
    # Optional resident buffer simulates background cache/build memory for safe Win32 working-set scheduling.
    _cache_buffer = None
    if memory_mb > 0:
        size = int(memory_mb) * 1024 * 1024
        _cache_buffer = bytearray(size)
        for offset in range(0, size, 4096):
            _cache_buffer[offset] = 1
    reported = time.perf_counter()
    completions = []
    while True:
        calculate(150_000)
        completed = time.perf_counter()
        completions.append(completed)
        if completed - reported >= 0.2:
            print(json.dumps({"time": completed, "completions": completions}), flush=True)
            reported = completed
            completions = []


def run_periodic(release, iterations=PERIODIC_ITERATIONS):
    while True:
        delay = release - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        deadline = release + PERIODIC_DEADLINE
        # Record expired releases without spending CPU to catch up on old work.
        started = time.perf_counter()
        if started < deadline:
            calculate(iterations)
        observed = time.perf_counter()
        missed = started >= deadline or observed > deadline
        print(json.dumps({"time": observed, "released_at": release, "missed": missed}), flush=True)
        release += PERIODIC_INTERVAL


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("foreground", "background", "periodic"))
    parser.add_argument("core", type=int)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--feedback", action="store_true")
    parser.add_argument("--deadline", type=float)
    parser.add_argument("--memory-mb", type=int, default=0)
    args = parser.parse_args()
    if args.deadline is not None:
        def time_limit():
            time.sleep(max(0, args.deadline - time.perf_counter()))
            os._exit(1)

        Thread(target=time_limit, daemon=True).start()
    psutil.Process().cpu_affinity([args.core])
    calibrated_fg = calibrate_iterations(FOREGROUND_TARGET_MS, FOREGROUND_ITERATIONS) if args.role == "foreground" else FOREGROUND_ITERATIONS
    calibrated_periodic = calibrate_iterations(PERIODIC_TARGET_MS, PERIODIC_ITERATIONS) if args.role == "periodic" else PERIODIC_ITERATIONS
    startup = {"pid": os.getpid()}
    if args.role == "periodic":
        startup["first_release_at"] = time.perf_counter() + PERIODIC_INTERVAL
    print(json.dumps(startup), flush=True)
    if args.role == "foreground":
        run_foreground(args.headless, args.feedback, calibrated_fg)
    elif args.role == "periodic":
        run_periodic(startup["first_release_at"], calibrated_periodic)
    else:
        run_background(args.memory_mb)
