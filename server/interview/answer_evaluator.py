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


async def _evaluate_once(prompt: str, model: str, timeout: int = 45) -> str:
    """Direct Gemini SDK call (no Pipecat pipeline/signals)."""
    from google import genai

    client = genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))

    def _call(m):
        return client.models.generate_content(model=m, contents=prompt)

    response = await asyncio.wait_for(asyncio.to_thread(_call, model), timeout=timeout)
    text = (getattr(response, "text", None) or "").strip()
    if not text:
        raise RuntimeError("Empty LLM response")
    return text


async def evaluate_answer(
    question: dict,
    answer: str,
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
            raw = await _evaluate_once(prompt, model, timeout=45)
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
