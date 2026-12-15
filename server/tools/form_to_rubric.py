"""Map a Google Form response (JSON/CSV export) to server/rubric.json.

Usage:
  python server/tools/form_to_rubric.py --input form_response.json --output server/rubric.json
  python server/tools/form_to_rubric.py --input responses.csv --row 0 --output server/rubric.json

Expected JSON shape (single response object or {"responses":[...]}):
{
  "role_name": "AI Engineer",
  "duration_minutes": 10,
  "question_count": 6,
  "focus_areas": [
    {"name":"Python fundamentals","weight":20,"description":"..."},
    {"name":"LLM basics","weight":25,"description":"..."}
  ],
  "instructions_for_agent": ["...", "..."]
}

CSV columns (flexible names): role_name, duration_minutes, question_count,
focus_area_1_name, focus_area_1_weight, focus_area_1_description, ... up to 10.
Also accepts a single 'focus_areas_json' column.
"""
from __future__ import annotations

import argparse
import csv
import json
import pathlib
from typing import Any


def _int(v: Any, default: int) -> int:
    try:
        return int(float(str(v).strip()))
    except Exception:
        return default


def _norm_weights(areas: list[dict]) -> list[dict]:
    areas = [a for a in areas if a.get("name")]
    if not areas:
        return areas
    total = sum(_int(a.get("weight", 0), 0) for a in areas)
    if total == 100:
        for a in areas:
            a["weight"] = _int(a.get("weight", 0), 0)
        return areas
    if total <= 0:
        # equal weights summing to 100
        base = 100 // len(areas)
        rem = 100 - base * len(areas)
        for i, a in enumerate(areas):
            a["weight"] = base + (1 if i < rem else 0)
        return areas
    # scale to 100
    scaled = []
    running = 0
    for i, a in enumerate(areas):
        if i == len(areas) - 1:
            w = 100 - running
        else:
            w = max(1, round(_int(a.get("weight", 0), 0) * 100 / total))
            running += w
        na = dict(a)
        na["weight"] = w
        scaled.append(na)
    # fix rounding drift
    drift = 100 - sum(a["weight"] for a in scaled)
    scaled[-1]["weight"] += drift
    return scaled


def from_json(data: dict) -> dict:
    interview = data.get("interview") or {}
    focus_areas = data.get("focus_areas") or []
    if isinstance(focus_areas, str):
        focus_areas = json.loads(focus_areas)
    norm_areas = []
    for a in focus_areas:
        if not isinstance(a, dict):
            continue
        norm_areas.append({
            "name": str(a.get("name", "")).strip(),
            "weight": _int(a.get("weight", 0), 0),
            "description": str(a.get("description", "")).strip(),
        })
    norm_areas = _norm_weights(norm_areas)
    instructions = data.get("instructions_for_agent") or data.get("instructions") or []
    if isinstance(instructions, str):
        instructions = [x.strip() for x in instructions.split("\n") if x.strip()]
    return {
        "role_name": str(data.get("role_name") or "AI Engineer (Screening)").strip(),
        "interview": {
            "duration_minutes": _int(data.get("duration_minutes", interview.get("duration_minutes", 10)), 10),
            "question_count": _int(data.get("question_count", interview.get("question_count", 6)), 6),
            "target_answer_seconds": _int(data.get("target_answer_seconds", interview.get("target_answer_seconds", 90)), 90),
            "max_followups_per_question": _int(data.get("max_followups_per_question", interview.get("max_followups_per_question", 1)), 1),
            "offer_retry_on_incomplete": bool(data.get("offer_retry_on_incomplete", interview.get("offer_retry_on_incomplete", True))),
        },
        "focus_areas": norm_areas,
        "instructions_for_agent": [str(x).strip() for x in instructions if str(x).strip()] or [
            "This is a first-round screening, not a deep interview.",
            "Ask elementary but meaningful questions that test real fundamentals.",
            "Prioritize what the company needs for the role over what the candidate wants to showcase.",
            "If an answer is incomplete or half-finished, ask once if the candidate wants to add more or retry before moving on.",
            "Be friendly and neutral. Do not reveal scores or hiring decisions."
        ],
        "scoring": data.get("scoring") or {
            "scale_max": 100,
            "recommendation_bands": {"strong_pass": 75, "pass": 55, "borderline": 40}
        },
    }


def from_csv_row(row: dict) -> dict:
    # Allow a single JSON column
    if row.get("focus_areas_json"):
        try:
            row = dict(row)
            row["focus_areas"] = json.loads(row["focus_areas_json"])
        except Exception:
            pass
    areas = row.get("focus_areas") or []
    if not areas:
        for i in range(1, 11):
            name = (row.get(f"focus_area_{i}_name") or row.get(f"focus_area_{i}") or "").strip()
            if not name:
                continue
            areas.append({
                "name": name,
                "weight": _int(row.get(f"focus_area_{i}_weight") or 0, 0),
                "description": (row.get(f"focus_area_{i}_description") or "").strip(),
            })
    row = dict(row)
    row["focus_areas"] = areas
    return from_json(row)


def load_input(path: pathlib.Path, row_index: int = 0) -> dict:
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        if not rows:
            raise SystemExit("CSV has no rows")
        return from_csv_row(rows[row_index])
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        data = data[row_index]
    if isinstance(data, dict) and "responses" in data and isinstance(data["responses"], list):
        data = data["responses"][row_index]
    if not isinstance(data, dict):
        raise SystemExit("Input JSON must be an object or list of objects")
    return from_json(data)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True, help="Path to form response JSON/CSV")
    ap.add_argument("--output", default="server/rubric.json", help="Output rubric.json path")
    ap.add_argument("--row", type=int, default=0, help="Row/response index for CSV or JSON arrays")
    args = ap.parse_args()

    rubric = load_input(pathlib.Path(args.input), row_index=args.row)
    out = pathlib.Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rubric, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote rubric to {out}")
    print(f"Role: {rubric['role_name']}")
    print(f"Questions: {rubric['interview']['question_count']}, Duration: {rubric['interview']['duration_minutes']} min")
    for a in rubric.get("focus_areas", []):
        print(f" - {a['name']}: {a['weight']}")


if __name__ == "__main__":
    main()
