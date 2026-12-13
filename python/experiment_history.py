import json
import logging
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from statistics import median

from trial_report import evaluate_gain

INBOX = Path(__file__).resolve().parents[1] / ".syspilot" / "pending"


def archive(current, auto=None):
    trial = current.trial or {}
    before = trial.get("before")
    after = trial.get("after")
    if auto:
        samples = auto["samples"]
        status = auto["status"]
        message = auto["message"]
    else:
        samples = {"idle": current.baseline, "pressure": before or current.released_pressure, "adjusted": after}
        applied_sample = getattr(current, "applied_snapshot", None)
        if applied_sample:
            samples["applied"] = applied_sample
        status = trial.get("status", "observed")
        message = (trial.get("report") or {}).get("summary") or {
            "cancelled": "试跑已取消。", "failed": "试跑或恢复失败。", "observed": "仅观察，未执行试跑。",
        }.get(status, "试跑已结束。")
    mem_freed = None
    if before and after and before.get("background_memory_mb") is not None and after.get("background_memory_mb") is not None:
        mem_freed = round(before["background_memory_mb"] - after["background_memory_mb"], 1)
    record = {
        "record_id": current.id if auto else trial.get("analysis_id", current.id),
        "id": current.id, "finished": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        "mode": "auto" if auto else "manual", "core": current.core, "window": current.window,
        "workers": current.worker_count, "samples": samples, "message": message, "status": status,
        "decision": trial.get("decision", "NO_OP"), "intent": trial.get("intent"),
        "targets": trial.get("targets", []), "restored": trial.get("restored"),
        "execution": trial.get("execution"),
        "memory_freed_mb": mem_freed,
        "report": trial.get("report"), "phase": trial.get("phase", current.phase),
        "diagnosis": (auto or {}).get("diagnosis"),
        "verdict": (auto or {}).get("verdict"),
        "rates": evaluate_gain(before, after) if before and after else None,
    }
    try:
        INBOX.mkdir(parents=True, exist_ok=True)
        destination = INBOX / (record["record_id"] + ".json")
        temporary = destination.with_suffix(".tmp")
        temporary.write_text(json.dumps(record, ensure_ascii=False, allow_nan=False), encoding="utf8")
        temporary.replace(destination)
        return True
    except (OSError, ValueError, TypeError):
        logging.exception("本轮实验未能保存")
        return False


def recent():
    connection = HTTPConnection("127.0.0.1", 18080, timeout=1)
    try:
        connection.request("GET", "/api/history?limit=100")
        response = connection.getresponse()
        if response.status == 200:
            return json.loads(response.read())["items"]
    except (OSError, ValueError, KeyError, TypeError, HTTPException):
        pass
    finally:
        connection.close()
    return None


def recall(records, current, sample, plan):
    if records is None:
        return {"message": "历史服务暂不可用，本轮仅依据实时数据。"}
    if not plan.get("targets"):
        return None
    try:
        return match_records(records, current, sample, plan)
    except (KeyError, TypeError, ValueError, AttributeError):
        return {"message": "历史记录格式异常，本轮仅依据实时数据。"}


def match_records(records, current, sample, plan):
    matches = []
    for row in records:
        if (row["id"] == current.id or row["mode"] != ("auto" if current.auto else "manual")
                or row["status"] != "completed" or not row["restored"] or row["phase"] != "pressure"
                or row["workers"] != current.worker_count or row["window"] != current.window
                or row["decision"] != plan["decision"] or row["intent"] != plan.get("intent")
                or not row["rates"]):
            continue
        if any(target.get("readback") != target.get("priority") for target in row["targets"]):
            continue
        before = row["samples"]["pressure"]
        after = row["samples"]["adjusted"]
        if min(before.get("foreground_samples", 0), after.get("foreground_samples", 0)) < 20:
            continue
        if any(not sample.get(key) or not before.get(key) or abs(before[key] / sample[key] - 1) > 0.25
               for key in ("foreground_p95_ms", "background_tasks_per_second")):
            continue
        if row["rates"]["gain"] is None or row["rates"]["loss"] is None:
            continue
        if current.auto and row["verdict"] is not None:
            success = row["verdict"]["keep"]
        elif not current.auto and (row["report"] or {}).get("status") in ("met", "partial", "not_met"):
            success = row["report"]["status"] == "met"
        else:
            continue
        matches.append((row, success))
    if not matches:
        return {"message": "近期没有足够相似的有效记录，按本轮数据判断。"}
    count = len(matches)
    passed = sum(success for _, success in matches)
    return {
        "count": count, "passed": passed, "reference": matches[0][0]["id"],
        "gain": median(row["rates"]["gain"] for row, _ in matches),
        "loss": median(row["rates"]["loss"] for row, _ in matches),
        "message": "仅有一次相似试验，建议复测。" if count == 1 else (
            "相似试验多数达标，可优先验证当前策略。" if passed * 2 > count else "历史达标率偏低，建议谨慎试跑。"),
    }
