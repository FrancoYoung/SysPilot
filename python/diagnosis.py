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


def _pick_isolation_core(evidence, workers):
    """Choose a peer logical core distinct from the foreground core (avoiding same-core HT sibling when possible)."""
    available = evidence.get("available_cores") or []
    bound = evidence.get("core")
    if bound is None and workers:
        bound = workers[0].get("core")
    others = [c for c in available if c != bound]
    if not others:
        return None
    # On SMT/hybrid CPUs, cores[0]/cores[1] often share a physical P-core; prefer others[1] (e.g. CPU 2) for high throughput.
    return others[1] if len(others) >= 2 else others[0]


def decide(state: Diagnosis) -> Diagnosis:
    workers = state["workers"]
    evidence = state["evidence"]
    periodic = [
        dict(worker, suggested_priority="Above Normal") for worker in workers
        if worker["role"] == "periodic" and worker["priority"] in ("Normal", "Below Normal")
    ]
    if evidence.get("periodic_misses") and periodic and state["goal"] in ("deadline", "foreground"):
        return {"decision": "PROTECT_DEADLINE", "reason": "定时任务已超时，建议临时提高它的优先级。", "targets": periodic}
    workers = [worker for worker in workers if worker["role"] == "background"]
    if not workers:
        return {"decision": "NO_OP", "reason": "当前没有运行中的后台工作进程。", "targets": []}

    if state["goal"] == "memory":
        targets = [
            dict(
                worker,
                suggested_priority=worker["priority"],
                suggested_memory_priority=1,
                trim_memory=True,
            )
            for worker in workers
        ]
        mem_mb = evidence.get("background_memory_mb")
        detail = f"（当前后台驻留约 {mem_mb:.0f} MiB）" if mem_mb else ""
        return {
            "decision": "TRIM_BACKGROUND_MEMORY",
            "reason": f"将后台进程内存优先级降至极低并修剪冷工作集{detail}，在不中断任务的前提下即时释放物理内存。",
            "targets": targets,
        }

    if state["goal"] == "balanced":
        iso_core = _pick_isolation_core(evidence, workers)
        if iso_core is not None:
            has_mem = (evidence.get("background_memory_mb") or 0) >= 64
            if has_mem:
                targets = [
                    dict(
                        worker,
                        suggested_priority=worker["priority"],
                        suggested_core=iso_core,
                        suggested_memory_priority=1,
                        trim_memory=True,
                    )
                    for worker in workers
                ]
                return {
                    "decision": "ISOLATE_AND_TRIM",
                    "reason": f"采用多维组合策略：将后台迁移至独立核心 CPU {iso_core} 物理隔离争用，同时降低后台内存优先级并修剪冷工作集，在保住后台吞吐的同时恢复前台流畅并释放物理内存。",
                    "targets": targets,
                }
            targets = [
                dict(
                    worker,
                    suggested_priority=worker["priority"],
                    suggested_core=iso_core,
                )
                for worker in workers
            ]
            return {
                "decision": "MIGRATE_BACKGROUND_CORES",
                "reason": f"将后台工作进程迁移至独立核心 CPU {iso_core}，避免单核降优饿死后台，同时彻底消除前台争用。",
                "targets": targets,
            }
        # Fallback on 1-core machine
        targets = [dict(worker, suggested_priority="Below Normal") for worker in workers if worker["priority"] == "Normal"]
        if targets:
            return {"decision": "DOWNGRADE_BACKGROUND", "reason": "当前仅有一个可用核心，建议临时降低后台优先级保障前台响应。", "targets": targets}
        return {"decision": "NO_OP", "reason": "当前没有可调整的后台进程。", "targets": []}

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
        result = {"decision": "NO_OP", "reason": "已采集本机负载，可一键启动沙箱演练多维调度策略。", "targets": []}

    candidates = {"NO_OP": []}
    if result["targets"]:
        candidates[result["decision"]] = result["targets"]
    background = [worker for worker in workers if worker["role"] == "background"]
    for objective in ("foreground", "background", "balanced", "memory"):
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
    "foreground": ("DOWNGRADE_BACKGROUND", "MIGRATE_BACKGROUND_CORES", "ISOLATE_AND_TRIM"),
    "background": ("RESTORE_BACKGROUND", "UPGRADE_BACKGROUND"),
    "deadline": ("PROTECT_DEADLINE", "MIGRATE_BACKGROUND_CORES"),
    "balanced": ("ISOLATE_AND_TRIM", "MIGRATE_BACKGROUND_CORES", "DOWNGRADE_BACKGROUND"),
    "memory": ("TRIM_BACKGROUND_MEMORY", "ISOLATE_AND_TRIM"),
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


def _system_observation_reason(evidence, objective):
    top = evidence.get("top_processes") or []
    top_cpu = ", ".join(f"{item['name']}({item['cpu']}%)" for item in top[:3] if item.get("cpu", 0) > 0)
    top_mem = ", ".join(
        f"{item['name']}({round(item['memory_mb'])} MiB)"
        for item in sorted(top, key=lambda x: -(x.get("memory_mb") or 0))[:2]
        if (item.get("memory_mb") or 0) > 0
    )
    if objective == "memory":
        hint = f"当前内存占比 {evidence.get('system_memory_percent')}%，较高内存应用：{top_mem or '暂无'}。"
        return hint + "点击「启动沙箱模拟」即可实测工作集修剪与内存优先级调度效果。"
    if objective == "balanced":
        hint = f"当前整机 CPU {evidence.get('system_cpu_percent')}%、内存 {evidence.get('system_memory_percent')}%。"
        if top_cpu:
            hint += f"主要活跃进程：{top_cpu}。"
        return hint + "建议通过「智能自动对照」或沙箱模拟验证跨核隔离 + EcoQoS + 内存修剪组合策略。"
    hint = f"已感知本机负载（CPU {evidence.get('system_cpu_percent')}%，内存 {evidence.get('system_memory_percent')}%）。"
    if top_cpu:
        hint += f"主要活跃进程：{top_cpu}。"
    return hint + "出于系统安全边界，Agent 仅调度受管沙箱进程；启动模拟后即可一键试跑并核验收益。"


def intent_candidates(evidence, workers, unmet):
    keep = {"decision": "NO_OP", "reason": "当前指标下暂无适合试跑的调整。", "targets": []}
    candidates = {"NO_OP": keep}
    if evidence["phase"] == "system":
        keep["reason"] = _system_observation_reason(evidence, "foreground")
        return candidates
    if evidence.get("foreground_p95_ms") is None or evidence.get("periodic_tasks") is None:
        keep["reason"] = "正在采样，获取完整数据后可以重新分析。"
        return candidates

    background = [worker for worker in workers if worker["role"] == "background"]
    periodic = [worker for worker in workers if worker["role"] == "periodic"]
    for objective, eligible in (
        ("foreground", background),
        ("background", background),
        ("balanced", background),
        ("memory", background),
        ("deadline", periodic),
    ):
        option = decide(Diagnosis(goal=objective, evidence=evidence, workers=eligible))
        if option["targets"]:
            candidates[option["decision"]] = option

    # Also offer pure core-migration separately when ISOLATE_AND_TRIM was chosen
    iso_core = _pick_isolation_core(evidence, background)
    if background and iso_core is not None and "MIGRATE_BACKGROUND_CORES" not in candidates:
        candidates["MIGRATE_BACKGROUND_CORES"] = {
            "decision": "MIGRATE_BACKGROUND_CORES",
            "reason": f"将后台工作进程迁移至独立核心 CPU {iso_core} 并开启 Windows EcoQoS，在不饿死后台的前提下保障前台流畅。",
            "targets": [
                dict(worker, suggested_priority=worker["priority"], suggested_core=iso_core, suggested_eco_qos=True)
                for worker in background
            ],
        }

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
            clean_reason = reason.strip()[:240]
            return response(
                dict(candidates[action], reason=clean_reason), evidence, "deepseek",
                intent=describe_intent(objective, limits),
            )
        ai_status = "DeepSeek 返回的意图或策略未通过白名单校验，已自动回退本地规则。"

    intent = local_intent(text, limits)
    if intent is None:
        return clarify(evidence, CLARIFICATION, ai_status)
    if len(unmet) > 1 and evidence["phase"] != "system":
        return clarify(evidence, "有多个硬约束尚未达标。你想先验证哪个目标？", ai_status)

    objective = unmet[0] if unmet else intent["objective"]
    if evidence["phase"] == "system":
        choice = {"decision": "NO_OP", "reason": _system_observation_reason(evidence, objective), "targets": []}
        return response(choice, evidence, "rules", ai_status, intent)
    choice = next((candidates[action] for action in OBJECTIVE_ACTIONS[objective] if action in candidates), candidates["NO_OP"])
    return response(choice, evidence, "rules", ai_status, intent)


def clarify(evidence, question, ai_status=None, engine="rules"):
    result = {"decision": "CLARIFY_INTENT", "reason": question, "targets": []}
    return response(result, evidence, engine, ai_status, clarification=question)
