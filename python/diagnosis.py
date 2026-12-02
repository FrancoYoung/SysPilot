from typing import TypedDict


class Diagnosis(TypedDict, total=False):
    goal: str
    evidence: dict
    workers: list[dict]
    decision: str
    reason: str
    targets: list[dict]


def decide(state: Diagnosis) -> Diagnosis:
    workers = state["workers"]
    evidence = state["evidence"]
    if not workers:
        return {"decision": "NO_OP", "reason": "当前没有运行中的后台工作进程。", "targets": []}

    if state["goal"] == "background":
        targets = [
            worker for worker in workers
            if worker["priority"] in ("Idle", "Below Normal")
            and worker["original_priority"] in ("Normal", "Above Normal")
        ]
        if targets:
            return {
                "decision": "RESTORE_BACKGROUND",
                "reason": "将先前被下调的后台进程恢复到启动时的优先级。",
                "targets": [dict(worker, suggested_priority=worker["original_priority"]) for worker in targets],
            }
        if not evidence.get("background_tasks_per_second"):
            return {"decision": "INSUFFICIENT_DATA", "reason": "需要一段有效的后台吞吐量采样。", "targets": []}
        targets = [dict(worker, suggested_priority="Above Normal") for worker in workers if worker["priority"] == "Normal"]
        if targets:
            return {
                "decision": "UPGRADE_BACKGROUND",
                "reason": "让后台任务获得更多调度机会，前台响应可能变慢。",
                "targets": targets,
            }
        return {"decision": "NO_OP", "reason": "当前没有普通优先级的后台工作进程。", "targets": []}
    baseline = evidence["baseline_p95_ms"]
    current = evidence["foreground_p95_ms"]
    if not baseline or current is None:
        return {"decision": "INSUFFICIENT_DATA", "reason": "需要无压力基线及完整的压力采样窗口。", "targets": []}
    if current < baseline * (1 + evidence["minimum_increase"]):
        return {"decision": "NO_OP", "reason": "前台 P95 延迟升幅低于预览阈值。", "targets": []}
    targets = [dict(worker, suggested_priority="Below Normal") for worker in workers if worker["priority"] == "Normal"]
    if targets:
        return {"decision": "DOWNGRADE_BACKGROUND", "reason": "施加压力后，前台 P95 延迟升幅达到预览阈值。", "targets": targets}
    return {"decision": "NO_OP", "reason": "当前没有普通优先级的后台工作进程。", "targets": []}


try:
    from langgraph.graph import END, START, StateGraph
except ModuleNotFoundError as exc:
    if exc.name != "langgraph":
        raise
    graph = None
else:
    builder = StateGraph(Diagnosis)
    builder.add_node("decide", decide)
    builder.add_edge(START, "decide")
    builder.add_edge("decide", END)
    graph = builder.compile()


def preview(goal, evidence, workers):
    state = Diagnosis(goal=goal, evidence=evidence, workers=workers)
    result = graph.invoke(state) if graph is not None else decide(state)
    return {
        "mode": "shadow",
        "engine": "langgraph" if graph is not None else "rules",
        "decision": result["decision"],
        "reason": result["reason"],
        "targets": result["targets"],
        "evidence": evidence,
    }
