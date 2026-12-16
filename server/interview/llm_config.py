import os

DEFAULT_GEMINI_MODEL = "gemini-flash-latest"
FALLBACK_MODELS = [
    "gemini-flash-latest",
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-1.5-flash-latest",
]

_UNAVAILABLE = {
    "gemini-2.5-flash-lite",
    "models/gemini-2.5-flash-lite",
}


def gemini_model() -> str:
    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip()
    if not model or model in _UNAVAILABLE:
        return DEFAULT_GEMINI_MODEL
    return model


def gemini_model_candidates() -> list[str]:
    primary = gemini_model()
    out = [primary]
    for m in FALLBACK_MODELS:
        if m not in out:
            out.append(m)
    return out
