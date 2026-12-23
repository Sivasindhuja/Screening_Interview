from dataclasses import dataclass, field
from typing import Any


@dataclass
class InterviewState:
    resume: str
    job_description: str

    questions: list = field(default_factory=list)

    current_question_index: int = 0

    answers: list = field(default_factory=list)

    evaluations: list = field(default_factory=list)

    final_score: float | None = None

    report_status: str = "idle"
    report_error: str | None = None

    # metadata (demo/no-auth scope)
    access_token: str | None = None
    created_at: float | None = None
    updated_at: float | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    invite_id: str | None = None
    role_id: str | None = None
    role_name: str | None = None
    candidate_name: str | None = None
    candidate_email: str | None = None
    owner_user_id: str | None = None
    rubric: dict | None = None
    report_summary: dict | None = None
    consent_recorded_at: float | None = None
    deleted_at: float | None = None
    retention_days: int | None = None


    def get_current_question(self):
        if self.current_question_index >= len(self.questions):
            return None

        return self.questions[
            self.current_question_index
        ]


    def add_answer(self, answer: str):

        current_question = (
            self.get_current_question()
        )

        if current_question is None:
            return

        self.answers.append(
            {
                "question_id": int(current_question["id"]),
                "answer": answer,
            }
        )


    def add_evaluation(self, evaluation: dict):

        self.evaluations.append(
            evaluation
        )


    def move_to_next_question(self):

        self.current_question_index += 1


    def is_interview_complete(self):
        if not self.questions:
            return False
        return (
            self.current_question_index >= len(self.questions)
            or len(self.answers) >= len(self.questions)
        )