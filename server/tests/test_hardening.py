import os, sys, json
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import app
from interview.state import InterviewState
from interview.answer_evaluator import validate_evaluation_schema
from interview.scoring import evaluate_knockouts

client = TestClient(app)


def _fake_state():
    return InterviewState(
        resume="Python dev",
        job_description="AI role",
        questions=[
            {"id": 1, "question": "Tell me about Python.", "skill": "Python fundamentals", "criteria": ["basics"], "weight": 50},
            {"id": 2, "question": "What is an LLM?", "skill": "ML/LLM fundamentals", "criteria": ["concept"], "weight": 50},
        ],
    )


def _auth(email, password):
    r = client.post('/api/auth/login', json={'email': email, 'password': password})
    assert r.status_code == 200, r.text
    return {'Authorization': f"Bearer {r.json()['access_token']}"}


def _create_session(monkeypatch):
    async def fake_create(*a, **k): return _fake_state()
    monkeypatch.setattr('interview.controller.InterviewController.create_interview', fake_create)
    r = client.post('/api/interview/create', data={'resume_text': 'python dev', 'consent': 'true', 'candidate_name': 'Test'})
    assert r.status_code == 200, r.text
    return r.json()


def test_eval_schema_requires_evidence_confidence_and_insufficient():
    good = {
        "score": 7,
        "confidence": 0.8,
        "insufficient_evidence": False,
        "evidence": ["Mentioned lists and dicts"],
        "feedback": "Clear basics.",
        "strengths": ["Clear"],
        "improvements": ["More depth"]
    }
    out = validate_evaluation_schema(good, 10)
    assert out["confidence"] == 0.8
    assert out["insufficient_evidence"] is False
    assert out["evidence"]

    bad = {"score": 7, "feedback": "ok", "strengths": [], "improvements": []}
    with pytest.raises(Exception):
        validate_evaluation_schema(bad, 10)


def test_eval_schema_caps_inflated_score_when_insufficient():
    data = {
        "score": 9,
        "confidence": 0.2,
        "insufficient_evidence": True,
        "evidence": ["No answer"],
        "feedback": "Too vague",
        "strengths": [],
        "improvements": ["Answer the question"]
    }
    out = validate_evaluation_schema(data, 10)
    assert out["score"] <= 2
    assert out["insufficient_evidence"] is True


def test_knockout_rules_trigger():
    state = _fake_state()
    state.evaluations = [
        {"question_id": 1, "score": 2, "confidence": 0.9, "insufficient_evidence": False, "evidence": ["weak"], "feedback": "weak", "strengths": [], "improvements": []},
        {"question_id": 2, "score": 1, "confidence": 0.9, "insufficient_evidence": False, "evidence": ["weak"], "feedback": "weak", "strengths": [], "improvements": []},
    ]
    state.answers = [{"question_id": 1, "answer": "idk"}, {"question_id": 2, "answer": "idk"}]
    state.final_score = 3
    rubric = {
        "scoring": {"recommendation_bands": {"strong_pass": 75, "pass": 55, "borderline": 40}},
        "knockout_rules": [
            {"id": "min_overall", "type": "min_overall_score", "value": 40, "action": "flag"},
            {"id": "python_must", "type": "min_skill_score", "skill": "Python fundamentals", "min_score": 8, "action": "flag"}
        ]
    }
    out = evaluate_knockouts(state, rubric)
    assert out["knockout_triggered"] is True
    assert any(r["id"] == "min_overall" for r in out["knockout_reasons"])
    assert out["recommendation"] in {"no_pass", "borderline"}


def test_rbac_admin_can_access_any_session_candidate_cannot(monkeypatch):
    s = _create_session(monkeypatch)
    sid = s['session_id']
    tok = s['session_token']

    # admin can access without session token
    admin_h = _auth('admin@demo.local', 'Admin@123')
    r = client.get(f'/api/interview/{sid}/report', headers=admin_h)
    assert r.status_code == 200

    # candidate cannot access someone else's session without token
    cand_h = _auth('candidate@demo.local', 'Candidate@123')
    r2 = client.get(f'/api/interview/{sid}/report', headers=cand_h)
    assert r2.status_code in (401, 403)

    # correct session token works
    r3 = client.get(f'/api/interview/{sid}/report?token={tok}')
    assert r3.status_code == 200


def test_session_progress_requires_access(monkeypatch):
    s = _create_session(monkeypatch)
    sid = s['session_id']
    # no token no auth
    r = client.get(f'/api/interview/{sid}/progress')
    assert r.status_code in (401, 403)
    # token works
    r2 = client.get(f"/api/interview/{sid}/progress?token={s['session_token']}")
    assert r2.status_code == 200
    body = r2.json()
    assert 'current_index' in body
    assert 'total' in body


def test_pii_delete_redacts_session(monkeypatch):
    s = _create_session(monkeypatch)
    sid = s['session_id']; tok = s['session_token']
    # submit an answer
    r = client.post(f'/api/interview/{sid}/answer?token={tok}', json={'answer': 'My name is John and my email is john@example.com'})
    assert r.status_code == 200
    # delete PII
    r2 = client.delete(f'/api/interview/{sid}/pii?token={tok}')
    assert r2.status_code == 200
    # fetch session as admin
    admin_h = _auth('admin@demo.local', 'Admin@123')
    r3 = client.get(f'/api/interview/{sid}', headers=admin_h)
    assert r3.status_code == 200
    d = r3.json()
    assert d.get('candidate_name') is None
    assert d.get('deleted_at') is not None
    assert all(a.get('answer') == '[deleted]' for a in d.get('answers', []))


def test_pdf_export_returns_pdf(monkeypatch):
    s = _create_session(monkeypatch)
    sid = s['session_id']; tok = s['session_token']
    # answer all questions
    for _ in range(2):
        client.post(f'/api/interview/{sid}/answer?token={tok}', json={'answer': 'Some answer about Python and LLM basics.'})
    # fake report generation
    async def fake_eval(self, state, concurrency=3, session_id=None):
        state.evaluations = [
            {"question_id": 1, "score": 40, "confidence": 0.8, "insufficient_evidence": False, "evidence": ["mentioned basics"], "feedback": "ok", "strengths": ["clear"], "improvements": []},
            {"question_id": 2, "score": 35, "confidence": 0.7, "insufficient_evidence": False, "evidence": ["mentioned tokens"], "feedback": "ok", "strengths": [], "improvements": ["more detail"]},
        ]
        state.final_score = 75
        state.report_status = 'ready'
        state.report_summary = {"recommendation":"strong_pass","recommendation_reason":"ok","knockout_triggered":False,"knockout_hard_fail":False,"knockout_reasons":[],"skill_breakdown":[],"quality":{"insufficient_evidence_count":0,"avg_confidence":0.75,"integrity_flags_count":0},"bands":{}}
        return {**state.report_summary, "evaluations": state.evaluations, "final_score": 75, "strengths": ["clear"], "improvements": ["more detail"]}
    monkeypatch.setattr('interview.controller.InterviewController.evaluate_interview', fake_eval)
    # generate report
    rr = client.post(f'/api/interview/{sid}/report?token={tok}')
    assert rr.status_code == 200
    # pdf
    p = client.get(f'/api/interview/{sid}/report.pdf?token={tok}')
    assert p.status_code == 200
    assert p.headers['content-type'].startswith('application/pdf')
    assert p.content.startswith(b'%PDF')



def test_report_payload_includes_knockout_and_evidence_fields(monkeypatch):
    s = _create_session(monkeypatch)
    sid = s['session_id']; tok = s['session_token']
    for _ in range(2):
        client.post(f'/api/interview/{sid}/answer?token={tok}', json={'answer': 'Answer'})
    async def fake_eval(self, state, concurrency=3, session_id=None):
        state.evaluations = [
            {"question_id": 1, "score": 10, "confidence": 0.5, "insufficient_evidence": True, "evidence": ["vague"], "feedback": "thin", "strengths": [], "improvements": ["be specific"]},
            {"question_id": 2, "score": 10, "confidence": 0.5, "insufficient_evidence": True, "evidence": ["vague"], "feedback": "thin", "strengths": [], "improvements": ["be specific"]},
        ]
        state.final_score = 20
        state.report_status = 'ready'
        from interview.scoring import evaluate_knockouts
        state.report_summary = {"evaluations": state.evaluations, "final_score": 20, "strengths": [], "improvements": ["be specific"], **evaluate_knockouts(state, {"scoring":{"recommendation_bands":{"strong_pass":75,"pass":55,"borderline":40}},"knockout_rules":[{"id":"min_overall","type":"min_overall_score","value":40,"action":"flag"}]})}
        return state.report_summary
    monkeypatch.setattr('interview.controller.InterviewController.evaluate_interview', fake_eval)
    rr = client.post(f'/api/interview/{sid}/report?token={tok}')
    assert rr.status_code == 200
    body = rr.json()
    assert body['recommendation'] in {'no_pass','borderline','pass','strong_pass','no_hire_integrity'}
    assert 'knockout_triggered' in body
    assert 'quality' in body
    assert body['evaluations'][0]['confidence'] == 0.5
    assert body['evaluations'][0]['insufficient_evidence'] is True
    assert isinstance(body['evaluations'][0]['evidence'], list)
