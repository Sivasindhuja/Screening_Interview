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
    else:
        text = str(raw).strip()
        match = re.match(r"(-?\d+(?:\.\d+)?)", text)
        if not match:
            raise ValueError(f"Invalid score: {raw}")
        score = int(round(float(match.group(1))))
    return max(0, min(score, weight))


async def _evaluate_once(prompt: str, model: str, timeout: int = 45, session_id: str | None = None) -> str:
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
            text = getattr(chunk, "text", None)
            if text:
                chunks.append(text)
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


async def evaluate_answer(
    question: dict,
    answer: str,
    session_id: str | None = None,
) -> dict:
    logger.info("Starting answer evaluation")
    rubric = load_rubric()
    prompt = ANSWER_EVALUATION_PROMPT.format(
        question_id=question["id"],
        question=question["question"],
        skill=question["skill"],
        criteria=json.dumps(question["criteria"], indent=2),
        weight=question["weight"],
        answer=answer,
        rubric=rubric_for_prompt(rubric),
    )
    model = gemini_model()
    weight = int(question.get("weight", 100))
    last_error = None
    for attempt in range(3):
        try:
            logger.info(f"Evaluate model={model} attempt={attempt + 1} Q{question.get('id')}")
            raw = await _evaluate_once(prompt, model, timeout=45, session_id=session_id)
            logger.info(f"Raw evaluation response:\n{raw}")
            evaluation = parse_json_response(raw)
            if not isinstance(evaluation, dict):
                raise ValueError(f"Malformed evaluation JSON: {evaluation}")
            for field in ("question_id", "score", "feedback", "strengths", "improvements"):
                if field not in evaluation:
                    raise ValueError(f"Missing field '{field}' in evaluation: {evaluation}")
            evaluation["score"] = _parse_score(evaluation["score"], weight)
            if not isinstance(evaluation.get("strengths"), list):
                evaluation["strengths"] = []
            if not isinstance(evaluation.get("improvements"), list):
                evaluation["improvements"] = []
            if not isinstance(evaluation.get("feedback"), str):
                evaluation["feedback"] = str(evaluation.get("feedback", ""))
            evaluation["question_id"] = int(question["id"])
            evaluation.pop("error", None)
            return evaluation
        except Exception as e:
            last_error = e
            logger.warning(f"Evaluate attempt {attempt + 1} failed for Q{question.get('id')}: {e}")
            await asyncio.sleep(0.4 * (attempt + 1))
    raise last_error
