from typing import TypedDict

from deepseek import interpret_intent, recommend
from intent import (
    CLARIFICATION, CONSTRAINT_CLARIFICATION, OBJECTIVES, describe_intent,
    extract_constraints, local_intent, unsupported_intent,
)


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
    periodic = [
        dict(worker, suggested_priority="Above Normal") for worker in workers
        if worker["role"] == "periodic" and worker["priority"] in ("Normal", "Below Normal")
    ]
    if evidence.get("periodic_misses") and periodic:
        return {"decision": "PROTECT_DEADLINE", "reason": "定时任务已超时，建议临时提高它的优先级。", "targets": periodic}
    workers = [worker for worker in workers if worker["role"] == "background"]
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


def preview(goal, evidence, workers, intent_text=None):
    if intent_text is not None:
        return preview_intent(intent_text, evidence, workers)

    state = Diagnosis(goal=goal, evidence=evidence, workers=workers)
    result = graph.invoke(state) if graph is not None else decide(state)
    if evidence["phase"] == "system":
        result = {"decision": "NO_OP", "reason": "已采集系统负载。可启动模拟以试跑优先级调整。", "targets": []}

    candidates = {"NO_OP": []}
    if result["targets"]:
        candidates[result["decision"]] = result["targets"]
    background = [worker for worker in workers if worker["role"] == "background"]
    for objective in ("foreground", "background"):
        option = decide(Diagnosis(goal=objective, evidence=evidence, workers=background))
        if option["targets"]:
            candidates[option["decision"]] = option["targets"]
    ai_result, ai_status = recommend(goal, evidence, list(candidates))
    engine = "langgraph" if graph is not None else "rules"
    if ai_result is not None:
        decision, reason = ai_result
        result = {"decision": decision, "reason": reason, "targets": candidates[decision]}
        engine = "deepseek"
    return response(result, evidence, engine, ai_status)


def response(result, evidence, engine, ai_status=None, intent=None, clarification=None):
    return {
        "mode": "shadow",
        "engine": engine,
        "ai_status": ai_status,
        "intent": intent,
        "clarification": clarification,
        "decision": result["decision"],
        "reason": result["reason"],
        "targets": result["targets"],
        "evidence": evidence,
    }


OBJECTIVE_ACTIONS = {
    "foreground": ("DOWNGRADE_BACKGROUND",),
    "background": ("RESTORE_BACKGROUND", "UPGRADE_BACKGROUND"),
    "deadline": ("PROTECT_DEADLINE",),
}


def unmet_constraints(evidence, limits):
    unmet = []
    misses = evidence.get("periodic_misses")
    p95 = evidence.get("foreground_p95_ms")
    throughput = evidence.get("background_tasks_per_second")
    if misses is not None and limits["max_periodic_misses"] is not None and misses > limits["max_periodic_misses"]:
        unmet.append("deadline")
    if p95 is not None and limits["max_foreground_p95_ms"] is not None and p95 > limits["max_foreground_p95_ms"]:
        unmet.append("foreground")
    if throughput is not None and limits["min_background_tasks_per_second"] is not None and throughput < limits["min_background_tasks_per_second"]:
        unmet.append("background")
    return unmet


def intent_candidates(evidence, workers, unmet):
    keep = {"decision": "NO_OP", "reason": "当前指标下暂无适合试跑的调整。", "targets": []}
    candidates = {"NO_OP": keep}
    if evidence["phase"] == "system":
        keep["reason"] = "已采集系统负载。可启动模拟以试跑优先级调整。"
        return candidates
    if evidence.get("foreground_p95_ms") is None or evidence.get("periodic_tasks") is None:
        keep["reason"] = "正在采样，获取完整数据后可以重新分析。"
        return candidates

    background = [worker for worker in workers if worker["role"] == "background"]
    periodic = [worker for worker in workers if worker["role"] == "periodic"]
    for objective, eligible in (("foreground", background), ("background", background), ("deadline", periodic)):
        option = decide(Diagnosis(goal=objective, evidence=evidence, workers=eligible))
        if option["targets"]:
            candidates[option["decision"]] = option

    if "foreground" in unmet and "DOWNGRADE_BACKGROUND" not in candidates:
        targets = [dict(worker, suggested_priority="Below Normal") for worker in background if worker["priority"] == "Normal"]
        if targets:
            candidates["DOWNGRADE_BACKGROUND"] = {
                "decision": "DOWNGRADE_BACKGROUND", "reason": "前台 P95 超过指定上限，建议临时降低后台优先级。", "targets": targets,
            }
    if unmet:
        allowed = {action for objective in unmet for action in OBJECTIVE_ACTIONS[objective]}
        candidates = {action: result for action, result in candidates.items() if action == "NO_OP" or action in allowed}
    return candidates


def preview_intent(text, evidence, workers):
    if unsupported_intent(text):
        return clarify(evidence, CLARIFICATION)
    limits = extract_constraints(text)
    if limits is None:
        return clarify(evidence, CONSTRAINT_CLARIFICATION)

    unmet = unmet_constraints(evidence, limits)
    candidates = intent_candidates(evidence, workers, unmet)
    result, ai_status = interpret_intent(text, evidence, list(candidates), limits)
    if result is not None:
        question = result.get("clarification")
        objective = result.get("objective")
        action, reason = result.get("action"), result.get("reason")
        if isinstance(question, str) and question.strip() and objective is None and action == "NO_OP":
            return clarify(evidence, question.strip()[:160], engine="deepseek")
        if (question is None and isinstance(objective, str) and objective in OBJECTIVES
            and isinstance(action, str) and action in candidates and isinstance(reason, str) and reason.strip()
            and (action == "NO_OP" or unmet or action in OBJECTIVE_ACTIONS[objective])):
            return response(
                dict(candidates[action], reason=reason.strip()[:240]), evidence, "deepseek",
                intent=describe_intent(objective, limits),
            )
        ai_status = "DeepSeek 返回的意图或策略无法校验。"

    intent = local_intent(text, limits)
    if intent is None:
        return clarify(evidence, CLARIFICATION, ai_status)
    if len(unmet) > 1 and evidence["phase"] != "system":
        return clarify(evidence, "有多个硬约束尚未达标。你想先验证哪个目标？", ai_status)

    objective = unmet[0] if unmet else intent["objective"]
    choice = next((candidates[action] for action in OBJECTIVE_ACTIONS[objective] if action in candidates), candidates["NO_OP"])
    return response(choice, evidence, "rules", ai_status, intent)


def clarify(evidence, question, ai_status=None, engine="rules"):
    result = {"decision": "CLARIFY_INTENT", "reason": question, "targets": []}
    return response(result, evidence, engine, ai_status, clarification=question)
