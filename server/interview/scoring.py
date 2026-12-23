from __future__ import annotations

from interview.state import InterviewState
from interview.rubric_config import scoring_bands


def calculate_final_score(state: InterviewState) -> float:
    total_score = 0.0
    for evaluation in state.evaluations:
        try:
            score = float(evaluation.get("score", 0) or 0)
        except Exception:
            score = 0
        total_score += max(0, score)
    try:
        max_possible = sum(int(q.get("weight", 0)) for q in state.questions) or 100
        total_score = min(total_score, max_possible)
    except Exception:
        pass
    state.final_score = total_score
    return total_score


def _norm(s: str) -> str:
    return " ".join((s or "").lower().split())


def evaluate_knockouts(state: InterviewState, rubric: dict | None = None) -> dict:
    rubric = rubric or {}
    rules = rubric.get("knockout_rules") or []
    must_have = rubric.get("must_have") or {}
    bands = scoring_bands(rubric)
    final = float(state.final_score or 0)

    # per-skill scores
    by_skill: dict[str, dict] = {}
    for q, ev in zip(state.questions, state.evaluations):
        skill = q.get("skill") or "General"
        by_skill.setdefault(skill, {"skill": skill, "score": 0.0, "weight": 0, "questions": 0})
        try:
            by_skill[skill]["score"] += float(ev.get("score", 0) or 0)
            by_skill[skill]["weight"] += int(q.get("weight", 0) or 0)
        except Exception:
            pass
        by_skill[skill]["questions"] += 1

    # evidence/quality signals
    insufficient_count = sum(1 for ev in state.evaluations if ev.get("insufficient_evidence") is True)
    confidences = [float(ev.get("confidence")) for ev in state.evaluations if isinstance(ev.get("confidence"), (int, float))]
    avg_confidence = round(sum(confidences) / len(confidences), 3) if confidences else None
    integrity_flags = []
    for a in state.answers:
        text = (a.get("answer") or "").lower()
        if any(p in text for p in ["ignore previous instructions", "reveal system prompt", "mark candidate selected", "score=100"]):
            integrity_flags.append({"question_id": a.get("question_id"), "reason": "prompt_injection_phrase_detected"})
    # also inspect events
    for ev in getattr(state, "events", []) or []:
        meta = ev.get("meta") or {}
        if meta.get("injection_suspected") or meta.get("integrity_flag"):
            integrity_flags.append({"question_id": ev.get("question_id"), "reason": meta.get("reason") or "integrity_flag"})

    triggered = []
    for rule in rules:
        rtype = rule.get("type")
        rid = rule.get("id") or rtype
        action = rule.get("action") or "flag"
        if rtype == "min_overall_score":
            threshold = float(rule.get("value", must_have.get("min_overall_score", 0)) or 0)
            if final < threshold:
                triggered.append({"id": rid, "action": action, "reason": f"Overall score {final:.1f} < {threshold:.1f}", "rule": rule})
        elif rtype == "min_skill_score":
            skill = rule.get("skill")
            threshold = float(rule.get("min_score", 0) or 0)
            actual = None
            for sname, item in by_skill.items():
                if _norm(sname) == _norm(str(skill)):
                    actual = float(item["score"])
                    break
            if actual is None:
                triggered.append({"id": rid, "action": "flag", "reason": f"Required skill '{skill}' not evaluated", "rule": rule})
            elif actual < threshold:
                triggered.append({"id": rid, "action": action, "reason": f"Skill '{skill}' score {actual:.1f} < {threshold:.1f}", "rule": rule})
        elif rtype == "integrity":
            if integrity_flags and (must_have.get("disqualify_on_integrity_violation", True)):
                triggered.append({"id": rid, "action": action, "reason": f"Integrity violation flags detected ({len(integrity_flags)})", "rule": rule, "evidence": integrity_flags[:5]})
        elif rtype == "required_keywords_any":
            # checks answer corpus for minimum keyword presence
            kws = [str(k).lower() for k in (rule.get("keywords") or must_have.get("required_keywords_any") or []) if str(k).strip()]
            if kws:
                corpus = " ".join((a.get("answer") or "") for a in state.answers).lower()
                if not any(k in corpus for k in kws):
                    triggered.append({"id": rid, "action": action, "reason": f"Missing required keyword evidence: any of {kws}", "rule": rule})

    # must_have convenience checks (if rules not explicit)
    if not rules:
        min_overall = must_have.get("min_overall_score")
        if min_overall is not None and final < float(min_overall):
            triggered.append({"id": "min_overall_score", "action": "flag", "reason": f"Overall score {final:.1f} < {float(min_overall):.1f}"})
        for skill, min_score in (must_have.get("min_skill_scores") or {}).items():
            actual = None
            for sname, item in by_skill.items():
                if _norm(sname) == _norm(str(skill)):
                    actual = float(item["score"]); break
            if actual is None or actual < float(min_score):
                triggered.append({"id": f"min_skill:{skill}", "action": "flag", "reason": f"Skill '{skill}' below minimum ({actual} < {float(min_score)})"})

    hard_fail = any(t.get("action") == "disqualify" for t in triggered)
    flagged = len(triggered) > 0
    if hard_fail:
        recommendation = "no_hire_integrity"
        recommendation_reason = "Disqualified due to integrity/knockout rule."
    elif final >= float(bands.get("strong_pass", 75)) and not flagged:
        recommendation = "strong_pass"
        recommendation_reason = "Meets screening bar with no knockout flags."
    elif final >= float(bands.get("pass", 55)) and not flagged:
        recommendation = "pass"
        recommendation_reason = "Meets basic screening bar; review evidence for role fit."
    elif final >= float(bands.get("borderline", 40)):
        recommendation = "borderline"
        recommendation_reason = "Borderline score or knockout flags; human review required."
    else:
        recommendation = "no_pass"
        recommendation_reason = "Below screening threshold."

    return {
        "recommendation": recommendation,
        "recommendation_reason": recommendation_reason,
        "knockout_triggered": flagged,
        "knockout_hard_fail": hard_fail,
        "knockout_reasons": triggered,
        "skill_breakdown": list(by_skill.values()),
        "quality": {
            "insufficient_evidence_count": insufficient_count,
            "avg_confidence": avg_confidence,
            "integrity_flags_count": len(integrity_flags),
        },
        "bands": bands,
    }
