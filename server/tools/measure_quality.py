"""Measure hardening quality gates for the Screening Interview project.
Runs local (no external LLM/API) checks using TestClient and static inspection.
Outputs JSON with measurable before/after metrics.
"""
from __future__ import annotations
import json, os, sys, time, statistics
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from app import app
from interview.state import InterviewState
from interview.answer_evaluator import validate_evaluation_schema
from interview.scoring import evaluate_knockouts

client = TestClient(app)


def fake_state():
    return InterviewState(
        resume="Python dev", job_description="AI role",
        questions=[
            {"id": 1, "question": "Tell me about Python.", "skill": "Python fundamentals", "criteria": ["basics"], "weight": 50},
            {"id": 2, "question": "What is an LLM?", "skill": "ML/LLM fundamentals", "criteria": ["concept"], "weight": 50},
        ],
    )


def auth(email, password):
    r = client.post('/api/auth/login', json={'email': email, 'password': password})
    return {'Authorization': f"Bearer {r.json()['access_token']}"}


def create_session():
    r = client.post('/api/interview/create', data={'resume_text': 'python dev', 'consent': 'true'})
    return r.json()


def main():
    from interview.controller import InterviewController
    orig = InterviewController.create_interview
    async def fake_create(*a, **k):
        return fake_state()
    InterviewController.create_interview = fake_create
    try:
        results = {}

        # 1) RBAC ownership coverage
        s = create_session()
        sid = s['session_id']; tok = s['session_token']
        admin_h = auth('admin@demo.local', 'Admin@123')
        cand_h = auth('candidate@demo.local', 'Candidate@123')
        endpoints = [
            ('GET', f'/api/interview/{sid}'),
            ('GET', f'/api/interview/{sid}/progress'),
            ('GET', f'/api/interview/{sid}/report'),
            ('POST', f'/api/interview/{sid}/report'),
            ('GET', f'/api/interview/{sid}/transcript'),
        ]
        protected = 0
        admin_ok = 0
        token_ok = 0
        for method, url in endpoints:
            r = client.request(method, url)
            if r.status_code in (401, 403):
                protected += 1
            r2 = client.request(method, url, headers=admin_h)
            if r2.status_code in (200, 202, 400):
                admin_ok += 1
            sep = '&' if '?' in url else '?'
            r3 = client.request(method, url + f'{sep}token={tok}')
            if r3.status_code in (200, 202, 400):
                token_ok += 1
        results['rbac'] = {
            'session_endpoints_checked': len(endpoints),
            'blocked_without_auth': protected,
            'admin_access_allowed': admin_ok,
            'owner_token_access_allowed': token_ok,
            'ownership_enforced_pct': round(protected / len(endpoints) * 100, 1),
        }

        # 2) Eval schema strictness
        schema_cases = [
            ({'score': 5, 'feedback': 'ok', 'strengths': [], 'improvements': []}, False, 'missing confidence/evidence/insufficient_evidence'),
            ({'score': 5, 'confidence': 0.8, 'insufficient_evidence': False, 'evidence': ['x'], 'feedback': 'ok', 'strengths': [], 'improvements': []}, True, 'valid full schema'),
            ({'score': 'bad', 'confidence': 0.8, 'insufficient_evidence': False, 'evidence': ['x'], 'feedback': 'ok', 'strengths': [], 'improvements': []}, False, 'bad score type'),
            ({'score': 5, 'confidence': 2, 'insufficient_evidence': False, 'evidence': ['x'], 'feedback': 'ok', 'strengths': [], 'improvements': []}, False, 'confidence out of range'),
            ({'score': 9, 'confidence': 0.2, 'insufficient_evidence': True, 'evidence': ['none'], 'feedback': 'vague', 'strengths': [], 'improvements': []}, True, 'insufficient evidence caps score'),
        ]
        passed = 0
        details = []
        for payload, should_pass, name in schema_cases:
            ok = False
            out = None
            err = None
            try:
                out = validate_evaluation_schema(payload, 10)
                ok = True
            except Exception as e:
                err = str(e)
            case_pass = (ok == should_pass)
            if case_pass:
                passed += 1
            details.append({'case': name, 'expected_pass': should_pass, 'actual_pass': ok, 'case_ok': case_pass, 'capped_score': out.get('score') if out else None, 'error': err})
        results['eval_schema'] = {'cases': len(schema_cases), 'passed': passed, 'pass_pct': round(passed / len(schema_cases) * 100, 1), 'details': details}

        # 3) Knockout rules
        st = fake_state()
        st.final_score = 20
        st.evaluations = [
            {"question_id": 1, "score": 10, "confidence": 0.4, "insufficient_evidence": True, "evidence": ["vague"], "feedback": "thin", "strengths": [], "improvements": []},
            {"question_id": 2, "score": 10, "confidence": 0.4, "insufficient_evidence": True, "evidence": ["vague"], "feedback": "thin", "strengths": [], "improvements": []},
        ]
        st.answers = [{"question_id": 1, "answer": "idk"}, {"question_id": 2, "answer": "idk"}]
        ko = evaluate_knockouts(st, {"scoring": {"recommendation_bands": {"strong_pass": 75, "pass": 55, "borderline": 40}}, "knockout_rules": [{"id": "min_overall", "type": "min_overall_score", "value": 40, "action": "flag"}]})
        results['knockout_rules'] = {'triggered': ko['knockout_triggered'], 'recommendation': ko['recommendation'], 'has_reasons': len(ko['knockout_reasons']) > 0, 'has_quality_signals': ko['quality']['insufficient_evidence_count'] == 2}

        # 4) PII deletion
        s2 = create_session()
        sid2 = s2['session_id']; tok2 = s2['session_token']
        client.post(f'/api/interview/{sid2}/answer?token={tok2}', json={'answer': 'My email is x@y.com'})
        d = client.delete(f'/api/interview/{sid2}/pii?token={tok2}')
        sget = client.get(f'/api/interview/{sid2}', headers=admin_h).json()
        results['pii_deletion'] = {'endpoint_status': d.status_code, 'deleted_at_set': sget.get('deleted_at') is not None, 'answers_redacted': all(a.get('answer') == '[deleted]' for a in sget.get('answers', [])), 'candidate_name_cleared': sget.get('candidate_name') is None}

        # 5) PDF export
        client.post(f'/api/interview/{sid2}/answer?token={tok2}', json={'answer': 'second'})
        async def fake_eval(self, state, concurrency=3, session_id=None):
            state.evaluations = [
                {"question_id": 1, "score": 20, "confidence": 0.7, "insufficient_evidence": False, "evidence": ["ok"], "feedback": "ok", "strengths": [], "improvements": []},
                {"question_id": 2, "score": 20, "confidence": 0.7, "insufficient_evidence": False, "evidence": ["ok"], "feedback": "ok", "strengths": [], "improvements": []},
            ]
            state.final_score = 40
            state.report_status = 'ready'
            from interview.scoring import evaluate_knockouts as ek
            state.report_summary = {"evaluations": state.evaluations, "final_score": 40, "strengths": [], "improvements": [], **ek(state, {})}
            return state.report_summary
        InterviewController.evaluate_interview = fake_eval
        client.post(f'/api/interview/{sid2}/report?token={tok2}')
        pdf = client.get(f'/api/interview/{sid2}/report.pdf?token={tok2}')
        results['pdf_export'] = {'status': pdf.status_code, 'is_pdf': pdf.content.startswith(b'%PDF'), 'bytes': len(pdf.content)}

        # 6) Observability
        m = client.get('/api/admin/observability/summary', headers=admin_h)
        mj = m.json() if m.status_code == 200 else {}
        results['observability'] = {'summary_status': m.status_code, 'has_latency_ms': 'latency_ms' in mj, 'has_ttft_ms': 'ttft_ms' in mj, 'has_by_component': 'by_component' in mj}

        # 7) Local validation latency micro-benchmark (no LLM)
        timings = []
        for _ in range(30):
            t0 = time.perf_counter()
            validate_evaluation_schema({'score': 5, 'confidence': 0.8, 'insufficient_evidence': False, 'evidence': ['x'], 'feedback': 'ok', 'strengths': ['s'], 'improvements': ['i']}, 10)
            evaluate_knockouts(st, {"scoring": {"recommendation_bands": {"strong_pass": 75, "pass": 55, "borderline": 40}}, "knockout_rules": [{"id": "min_overall", "type": "min_overall_score", "value": 40, "action": "flag"}]})
            timings.append((time.perf_counter() - t0) * 1000)
        results['local_validation_latency_ms'] = {'samples': len(timings), 'avg': round(statistics.mean(timings), 4), 'p95': round(sorted(timings)[max(0, int(len(timings) * 0.95) - 1)], 4), 'max': round(max(timings), 4)}

        print(json.dumps(results, indent=2))
    finally:
        InterviewController.create_interview = orig


if __name__ == '__main__':
    main()
