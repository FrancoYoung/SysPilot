import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import psutil


FOREGROUND_INTERVAL = 0.04
FOREGROUND_ITERATIONS = 360_000


def calculate(iterations):
    value = 0
    for index in range(iterations):
        value = (value * 33 + index) & 0xFFFFFFFF
    return value


def foreground_sample(submitted_at, counter):
    calculate(FOREGROUND_ITERATIONS)
    latency_ms = (time.perf_counter() - counter) * 1000
    print(json.dumps({"time": time.monotonic(), "submitted_at": submitted_at, "latency_ms": latency_ms}), flush=True)
    return latency_ms


def run_foreground(headless):
    if headless:
        while True:
            counter = time.perf_counter()
            foreground_sample(time.monotonic(), counter)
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
    ball = canvas.create_oval(12, 55, 32, 75, fill="#6ee7b7", outline="")
    timing = canvas.create_text(12, 105, anchor="w", fill="#cbd5e1", text="等待首个计算结果…")

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = None
        next_submission = 0
        offset = 0

        def update_frame():
            nonlocal pending, next_submission, offset
            if pending is not None and pending.done():
                latency = pending.result()
                offset = (offset + 14) % 872
                left = 12 + min(offset, 872 - offset)
                canvas.coords(ball, left, 55, left + 20, 75)
                canvas.itemconfigure(timing, text=f"最近任务耗时  {latency:.1f} ms")
                pending = None
            now = time.perf_counter()
            if pending is None and now >= next_submission:
                pending = pool.submit(foreground_sample, time.monotonic(), now)
                next_submission = now + FOREGROUND_INTERVAL
            window.after(8, update_frame)

        update_frame()
        window.mainloop()


def run_background():
    reported = time.monotonic()
    completions = []
    while True:
        calculate(150_000)
        completed = time.monotonic()
        completions.append(completed)
        if completed - reported >= 0.2:
            print(json.dumps({"time": completed, "completions": completions}), flush=True)
            reported = completed
            completions = []


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("foreground", "background"))
    parser.add_argument("core", type=int)
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()
    psutil.Process().cpu_affinity([args.core])
    print(json.dumps({"pid": os.getpid()}), flush=True)
    if args.role == "foreground":
        run_foreground(args.headless)
    else:
        run_background()
