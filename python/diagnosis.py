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
    if state["goal"] == "background":
        targets = [worker for worker in workers if worker["priority"] != worker["original_priority"]]
        if targets:
            return {
                "decision": "RESTORE_BACKGROUND",
                "reason": "检测到优先级与启动时记录不同的后台工作进程。",
                "targets": [dict(worker, suggested_priority=worker["original_priority"]) for worker in targets],
            }
        return {"decision": "NO_OP", "reason": "后台工作进程已处于原始优先级。", "targets": []}

    if not workers:
        return {"decision": "NO_OP", "reason": "当前没有运行中的后台工作进程。", "targets": []}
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
