import json
import pathlib
from functools import lru_cache

from loguru import logger

DEFAULT_RUBRIC_PATH = pathlib.Path(__file__).resolve().parent.parent / "rubric.json"


@lru_cache(maxsize=1)
def load_rubric(path: str | None = None) -> dict:
    p = pathlib.Path(path) if path else DEFAULT_RUBRIC_PATH
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("rubric.json must be a JSON object")
        return data
    except Exception as e:
        logger.warning(f"Failed to load rubric config from {p}: {e}. Using defaults.")
        return default_rubric()


def default_rubric() -> dict:
    return {
        "role_name": "AI Engineer (Screening)",
        "interview": {
            "duration_minutes": 10,
            "question_count": 6,
            "target_answer_seconds": 90,
            "max_followups_per_question": 1,
            "offer_retry_on_incomplete": True,
        },
        "focus_areas": [],
        "instructions_for_agent": [],
        "scoring": {"scale_max": 100, "recommendation_bands": {"strong_pass": 75, "pass": 55, "borderline": 40}},
    }


def rubric_for_prompt(rubric: dict) -> str:
    """Compact rubric text injected into prompts (company-configured)."""
    lines = []
    role = rubric.get("role_name") or "Screening Interview"
    lines.append(f"Role: {role}")
    interview = rubric.get("interview") or {}
    lines.append(f"Duration: {interview.get('duration_minutes', 10)} minutes")
    lines.append(f"Question count: {interview.get('question_count', 6)}")
    lines.append("Focus areas (what to test, with weightage):")
    for area in rubric.get("focus_areas") or []:
        name = area.get("name", "")
        weight = area.get("weight", "")
        desc = area.get("description", "")
        lines.append(f"- {name} (weight {weight}): {desc}")
    instructions = rubric.get("instructions_for_agent") or []
    if instructions:
        lines.append("Company instructions:")
        for ins in instructions:
            lines.append(f"- {ins}")
    return "\n".join(lines)


def scoring_bands(rubric: dict) -> dict:
    return ((rubric.get("scoring") or {}).get("recommendation_bands") or {"strong_pass": 75, "pass": 55, "borderline": 40})
