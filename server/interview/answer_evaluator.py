import asyncio
import json
import os
import re

from dotenv import load_dotenv
from loguru import logger

from interview.prompts import ANSWER_EVALUATION_PROMPT
from interview.llm_config import gemini_model
from interview.rubric_config import load_rubric, rubric_for_prompt

load_dotenv()


def parse_json_response(response: str):
    raw = (response or "").strip()
    fence_match = re.search(r"```(?:json)?\s*(.*?)\s*```", raw, re.DOTALL | re.IGNORECASE)
    if fence_match:
        raw = fence_match.group(1).strip()
    else:
        first_brace = raw.find("{")
        last_brace = raw.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            candidate = raw[first_brace : last_brace + 1]
            try:
                return json.loads(candidate)
            except Exception:
                pass
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?", "", raw, flags=re.IGNORECASE).strip()
    if raw.endswith("```"):
        raw = raw[:-3].strip()
    return json.loads(raw)


def _parse_score(raw, weight: int) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"Invalid score: {raw}")
    if isinstance(raw, (int, float)):
        score = int(round(float(raw)))
    elif isinstance(raw, str):
        m = re.search(r"-?\d+(?:\.\d+)?", raw)
        if not m:
            raise ValueError(f"Invalid score: {raw}")
        score = int(round(float(m.group(0))))
    else:
        raise ValueError(f"Invalid score: {raw}")
    if score < 0 or score > weight:
        raise ValueError(f"Score {score} out of range 0..{weight}")
    return score


def _as_str_list(value, *, min_items=0, max_items=6, field="field") -> list[str]:
    if value is None:
        value = []
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list")
    out = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{field} items must be strings")
        s = item.strip()
        if s:
            out.append(s[:300])
    if len(out) < min_items:
        # allow empty for strengths/improvements but keep type strict
        pass
    return out[:max_items]


def _parse_confidence(raw) -> float:
    if isinstance(raw, bool) or raw is None:
        raise ValueError("confidence must be a number")
    if isinstance(raw, (int, float)):
        v = float(raw)
    elif isinstance(raw, str):
        m = re.search(r"-?\d+(?:\.\d+)?", raw)
        if not m:
            raise ValueError("confidence must be numeric")
        v = float(m.group(0))
    else:
        raise ValueError("confidence must be numeric")
    if v < 0.0 or v > 1.0:
        raise ValueError("confidence out of range 0..1")
    return round(v, 3)


def validate_evaluation_schema(data: dict, weight: int) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Evaluation must be a JSON object")
    allowed = {"score", "feedback", "strengths", "improvements", "confidence", "insufficient_evidence", "evidence"}
    # allow extra keys? no, be strict-ish but tolerate none from prompt drift except known.
    extra = set(data.keys()) - allowed
    if extra:
        # don't fail hard on harmless extras, but log; schema consumers get normalized shape
        logger.warning(f"Evaluation has extra keys ignored: {sorted(extra)}")

    score = _parse_score(data.get("score"), weight)
    feedback = data.get("feedback")
    if not isinstance(feedback, str) or not feedback.strip():
        raise ValueError("feedback must be a non-empty string")
    strengths = _as_str_list(data.get("strengths", []), field="strengths")
    improvements = _as_str_list(data.get("improvements", []), field="improvements")
    evidence = _as_str_list(data.get("evidence", []), field="evidence", max_items=8)
    insufficient = data.get("insufficient_evidence")
    if not isinstance(insufficient, bool):
        # tolerate common string/bool-ish but keep strict
        if isinstance(insufficient, str) and insufficient.lower() in {"true", "false"}:
            insufficient = insufficient.lower() == "true"
        else:
            raise ValueError("insufficient_evidence must be boolean")
    confidence = _parse_confidence(data.get("confidence"))

    # consistency guardrails
    if insufficient and score > max(1, int(weight * 0.25)):
        # cap inflated scores when model admits insufficient evidence
        score = min(score, max(1, int(weight * 0.25)))
    if not evidence:
        # require at least one evidence marker
        evidence = ["No concrete evidence cited; answer was too limited to verify."] if insufficient else ["Evaluator did not provide evidence quotes; treat with caution."]
        if not insufficient:
            confidence = min(confidence, 0.6)

    return {
        "score": score,
        "confidence": confidence,
        "insufficient_evidence": insufficient,
        "evidence": evidence,
        "feedback": feedback.strip()[:1000],
        "strengths": strengths,
        "improvements": improvements,
    }


def _build_prompt(question: dict, answer: str) -> str:
    criteria = question.get("criteria", [])
    if not isinstance(criteria, list):
        criteria = [str(criteria)]
    criteria_text = "\n".join(f"- {c}" for c in criteria)
    weight = int(question.get("weight", 0))
    return ANSWER_EVALUATION_PROMPT.format(
        question=question.get("question", ""),
        skill=question.get("skill", ""),
        criteria=criteria_text,
        weight=weight,
        answer=answer,
    )


async def _generate_once(prompt: str, model: str, timeout: int = 30, session_id: str | None = None) -> str:
    """Streaming Gemini SDK call with TTFT/latency trace."""
    from google import genai
    from observability import record_trace
    import time as _time

    client = genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))
    start = _time.perf_counter()
    ttft_ms = None
    chunks: list[str] = []
    usage = {}

    def _stream():
        nonlocal ttft_ms
        for chunk in client.models.generate_content_stream(model=model, contents=prompt):
            if ttft_ms is None:
                ttft_ms = (_time.perf_counter() - start) * 1000
            t = getattr(chunk, "text", None)
            if t:
                chunks.append(t)
            um = getattr(chunk, "usage_metadata", None)
            if um:
                usage["input_tokens"] = getattr(um, "prompt_token_count", None)
                usage["output_tokens"] = getattr(um, "candidates_token_count", None)
        return "".join(chunks)

    try:
        text = (await asyncio.wait_for(asyncio.to_thread(_stream), timeout=timeout)).strip()
        total_ms = (_time.perf_counter() - start) * 1000
        if not text:
            raise RuntimeError("Empty LLM response")
        record_trace(session_id=session_id, component="answer_evaluation", model=model, status="ok", ttft_ms=ttft_ms, total_ms=total_ms,
                     input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                     prompt_preview=prompt[:1500], output_preview=text[:1500], meta={"streaming": True})
        return text
    except Exception as e:
        total_ms = (_time.perf_counter() - start) * 1000
        record_trace(session_id=session_id, component="answer_evaluation", model=model, status="error", ttft_ms=ttft_ms, total_ms=total_ms,
                     input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                     prompt_preview=prompt[:1500], output_preview=str(e)[:1500], meta={"streaming": True})
        raise


async def evaluate_answer(question: dict, answer: str, session_id: str | None = None) -> dict:
    model = gemini_model()
    logger.info(f"Starting evaluation for question {question.get('id')} with model={model}")
    prompt = _build_prompt(question, answer)
    last_err = None
    for attempt in range(2):  # second attempt is schema-repair retry
        try:
            active_prompt = prompt
  
            if attempt == 1:
                active_prompt = prompt + "\n\nIMPORTANT: Your previous output failed schema validation. Return ONLY valid JSON matching the schema exactly."
            raw = await _generate_once(active_prompt, model, timeout=30, session_id=session_id)
            logger.info(f"Raw evaluation response (attempt={attempt+1}):\n{raw}")
            parsed = parse_json_response(raw)
            data = validate_evaluation_schema(parsed, int(question.get("weight", 0)))
            return data
        except Exception as e:
            last_err = e
            logger.warning(f"Evaluation attempt {attempt+1} failed: {e}")
    logger.warning(f"Answer evaluation failed after schema retries: {last_err}")
    return {
        "score": 0,
        "confidence": 0.0,
        "insufficient_evidence": True,
        "evidence": ["Evaluation failed schema/LLM validation; manual review required."],
        "feedback": "Evaluation unavailable for this answer (schema/LLM error).",
        "strengths": [],
        "improvements": ["Re-run evaluation or review manually."],
        "error": str(last_err) if last_err else "unknown",
    }
