OBJECTIVE_LABELS = {
    "foreground": "前台 P95 降低",
    "background": "后台吞吐量提高",
    "deadline": "定时任务超时率降低",
}


def miss_rate(measurement):
    if measurement["periodic_tasks"] and measurement["periodic_misses"] is not None:
        return measurement["periodic_misses"] / measurement["periodic_tasks"]
    return None


def compare_trend(label, before, after, increasing=False):
    if before is None or after is None:
        return {"label": label, "status": "unknown"}
    improved = after > before if increasing else after < before
    return {"label": label, "status": "met" if improved else "not_met"}


def format_delta(label, before, after, unit):
    if before is None or after is None:
        return None
    delta = round(after - before, 2)
    if delta == 0:
        return f"{label}持平"
    direction = "增加" if delta > 0 else "减少"
    return f"{label}{direction} {abs(delta):g} {unit}"


def summarize_trial(intent, before, after):
    if intent is None or after is None:
        return None

    constraints = intent["constraints"]
    misses = constraints.get("max_periodic_misses")
    latency = constraints.get("max_foreground_p95_ms")
    throughput = constraints.get("min_background_tasks_per_second")
    observed_misses = after["periodic_misses"] if after["periodic_tasks"] else None
    checks = []
    for bound, actual, label, minimum in (
        (misses, observed_misses, "定时任务全部准时" if misses == 0 else f"超时不超过 {misses} 次", False),
        (latency, after["foreground_p95_ms"], f"前台 P95 不高于 {latency} ms", False),
        (throughput, after["background_tasks_per_second"], f"后台不少于 {throughput} 任务/秒", True),
    ):
        if bound is None:
            continue
        status = "unknown"
        if actual is not None:
            met = actual >= bound if minimum else actual <= bound
            status = "met" if met else "not_met"
        checks.append({"label": label, "status": status})

    objective = intent["objective"]
    if objective == "foreground" and latency is None:
        checks.append(compare_trend(OBJECTIVE_LABELS[objective], before["foreground_p95_ms"], after["foreground_p95_ms"]))
    if objective == "background" and throughput is None:
        checks.append(compare_trend(
            OBJECTIVE_LABELS[objective], before["background_tasks_per_second"], after["background_tasks_per_second"],
            increasing=True,
        ))
    if objective == "deadline" and misses is None:
        checks.append(compare_trend(OBJECTIVE_LABELS[objective], miss_rate(before), miss_rate(after)))

    statuses = {check["status"] for check in checks}
    if statuses == {"met"}:
        status, summary = "met", "本次采样达到目标。"
    elif "not_met" in statuses:
        status, summary = ("partial", "本次采样只达到部分目标。") if "met" in statuses else ("not_met", "本次采样未达到目标。")
    else:
        status, summary = "unknown", "目前的数据不足以确认所有目标是否达成。"

    changes = [
        format_delta("前台 P95 ", before["foreground_p95_ms"], after["foreground_p95_ms"], "ms"),
        format_delta("后台吞吐量", before["background_tasks_per_second"], after["background_tasks_per_second"], "任务/秒"),
    ]
    if miss_rate(before) is not None and miss_rate(after) is not None:
        changes.append(f"定时任务超时从 {before['periodic_misses']}/{before['periodic_tasks']} 变为 "
                       f"{after['periodic_misses']}/{after['periodic_tasks']}")
    measured = "，".join(change for change in changes if change is not None)
    return {"status": status, "summary": summary + (measured + "。" if measured else ""), "checks": checks}


def evaluate_gain(before, after):
    """按竞争基线比较，使用未舍入的差值判定边界。"""
    def reduction(key):
        base, actual = before.get(key), after.get(key)
        if not base or base < 0 or actual is None or actual < 0:
            return None
        return (base - actual) * 100 / base

    gain = reduction("foreground_p95_ms")
    loss = reduction("background_tasks_per_second")
    reasons = []
    if any(sample.get("foreground_samples", 0) < 20 for sample in (before, after)):
        reasons.append("竞争或调度阶段前台样本不足 20 个")
    if gain is None or loss is None:
        reasons.append("缺少有效样本或基准为零")
    else:
        if gain < 20 - 1e-9:
            reasons.append("前台改善不足 20%")
        if loss > 15 + 1e-9:
            reasons.append("后台吞吐损失超过 15%")
    return {"gain": gain, "loss": loss, "keep": not reasons, "reason": "，".join(reasons) or "两项指标均达标"}
