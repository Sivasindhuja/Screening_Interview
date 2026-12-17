import asyncio
import json
import os
import re

from dotenv import load_dotenv
from loguru import logger

from interview.prompts import QUESTION_GENERATION_PROMPT
from interview.llm_config import gemini_model_candidates
from interview.rubric_config import load_rubric, rubric_for_prompt

load_dotenv()


def parse_json_response(response: str):
    """Robust JSON extraction: handles markdown fences, preamble, and extracts first JSON object."""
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


def validate_questions(data, expected_count: int = 6) -> list:
    if not isinstance(data, dict):
        raise ValueError("Question response must be an object")
    questions = data.get("questions")
    if not isinstance(questions, list):
        raise ValueError("Missing questions list")
    if len(questions) != expected_count:
        raise ValueError(f"Expected {expected_count} questions, got {len(questions)}")
    ids = [q.get("id") for q in questions]
    if len(set(ids)) != expected_count:
        raise ValueError("Question IDs must be unique")
    required = {"id", "question", "skill", "criteria", "weight"}
    for q in questions:
        if not isinstance(q, dict) or not required.issubset(q):
            raise ValueError(f"Malformed question missing fields: {q}")
        if not isinstance(q["criteria"], list) or not (2 <= len(q["criteria"]) <= 4):
            raise ValueError(f"Question criteria must be 2-4 items: {q}")
        try:
            q["id"] = int(q["id"])
        except Exception:
            raise ValueError(f"Invalid question id: {q.get('id')}")
        try:
            w = int(q["weight"])
            q["weight"] = w
            if w <= 0:
                raise ValueError
        except Exception:
            raise ValueError(f"Invalid weight: {q.get('weight')}")
    total = sum(int(q["weight"]) for q in questions)
    if total != 100:
        raise ValueError(f"Question weights must sum to 100, got {total}")
    return questions


async def _generate_once(prompt: str, model: str, timeout: int = 45, session_id: str | None = None) -> str:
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
        record_trace(session_id=session_id, component="question_generation", model=model, status="ok", ttft_ms=ttft_ms, total_ms=total_ms,
                     input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                     prompt_preview=prompt[:1500], output_preview=text[:1500], meta={"streaming": True})
        return text
    except Exception as e:
        total_ms = (_time.perf_counter() - start) * 1000
        record_trace(session_id=session_id, component="question_generation", model=model, status="error", ttft_ms=ttft_ms, total_ms=total_ms,
                     input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                     prompt_preview=prompt[:1500], output_preview=str(e)[:1500], meta={"streaming": True})
        raise


async def generate_questions(
    resume: str,
    job_description: str,
    rubric: dict | None = None,
    session_id: str | None = None,
):
    logger.info("Starting question generation")
    rubric = rubric or load_rubric()
    interview_cfg = rubric.get("interview") or {}
    question_count = int(interview_cfg.get("question_count", 6))
    prompt = QUESTION_GENERATION_PROMPT.format(
        resume=resume,
        job_description=job_description,
        rubric=rubric_for_prompt(rubric),
        question_count=question_count,
    )
    last_err = None
    for model in gemini_model_candidates():
        try:
            logger.info(f"QuestionGen model={model} count={question_count}")
            raw = await _generate_once(prompt, model, timeout=45, session_id=session_id)
            logger.info(f"Raw LLM response (model={model}):\n{raw}")
            data = parse_json_response(raw)
            questions = validate_questions(data, expected_count=question_count)
            return questions
        except Exception as e:
            last_err = e
            logger.warning(f"QuestionGen failed with model {model}: {e}")
    if last_err:
        raise last_err
    raise RuntimeError("Question generation failed")
