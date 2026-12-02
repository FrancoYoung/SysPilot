import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor

import psutil


def calculate(iterations):
    value = 0
    for index in range(iterations):
        value = (value * 33 + index) & 0xFFFFFFFF
    return value


def foreground_sample(submitted):
    calculate(80_000)
    completed = time.monotonic()
    print(json.dumps({"time": completed, "latency_ms": (completed - submitted) * 1000}), flush=True)


def run_foreground(headless):
    if headless:
        while True:
            foreground_sample(time.monotonic())
            time.sleep(0.05)

    import tkinter as tk

    window = tk.Tk()
    window.title("SysPilot 前台实验负载")
    canvas = tk.Canvas(window, width=480, height=130, bg="#111827", highlightthickness=0)
    canvas.pack()
    ball = canvas.create_oval(12, 55, 32, 75, fill="#6ee7b7", outline="")
    started = time.monotonic()

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = None

        def animate():
            offset = ((time.monotonic() - started) * 180) % 872
            left = 12 + min(offset, 872 - offset)
            canvas.coords(ball, left, 55, left + 20, 75)
            window.after(16, animate)

        def submit_sample():
            nonlocal pending
            if pending is None or pending.done():
                pending = pool.submit(foreground_sample, time.monotonic())
            window.after(50, submit_sample)

        animate()
        submit_sample()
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
    if args.role == "foreground":
        run_foreground(args.headless)
    else:
        run_background()
