"""
Python data analytics module for SmartQuiz Analytics AI.
Uses Pandas and NumPy for performance calculations and recommendations.
"""
from typing import List, Dict, Any, Optional
from sqlalchemy.orm import Session
from sqlalchemy import func, Integer
import pandas as pd
import numpy as np
from .models import (
    User, Quiz, Question, Option, QuizAttempt, StudentResponse,
    Subject, Topic, AttemptStatus
)


# ─────────────────────────────────────────────────────────────────────────────
# Core dataframe helpers
# ─────────────────────────────────────────────────────────────────────────────

def get_student_attempts_df(db: Session, student_id: int) -> pd.DataFrame:
    attempts = (
        db.query(
            QuizAttempt.id,
            QuizAttempt.quiz_id,
            QuizAttempt.score,
            QuizAttempt.percentage,
            QuizAttempt.time_taken_seconds,
            QuizAttempt.submitted_at,
            QuizAttempt.status,
            Quiz.title.label("quiz_title"),
            Subject.name.label("subject"),
            Quiz.difficulty,
            Quiz.total_marks,
        )
        .join(Quiz, QuizAttempt.quiz_id == Quiz.id)
        .join(Subject, Quiz.subject_id == Subject.id)
        .filter(
            QuizAttempt.student_id == student_id,
            QuizAttempt.status == AttemptStatus.SUBMITTED,
        )
        .all()
    )
    if not attempts:
        return pd.DataFrame()
    return pd.DataFrame([dict(a._mapping) for a in attempts])


def calculate_score_stats(df: pd.DataFrame) -> Dict[str, Any]:
    if df.empty:
        return {
            "total_attempts": 0,
            "average_score": 0.0,
            "highest_score": 0.0,
            "lowest_score": 0.0,
            "overall_accuracy": 0.0,
        }
    return {
        "total_attempts": int(len(df)),
        "average_score": round(float(df["percentage"].mean()), 2),
        "highest_score": round(float(df["percentage"].max()), 2),
        "lowest_score": round(float(df["percentage"].min()), 2),
        "overall_accuracy": round(float(df["percentage"].mean()), 2),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Subject / topic / progress
# ─────────────────────────────────────────────────────────────────────────────

def subject_wise_performance(db: Session, student_id: int) -> List[Dict]:
    df = get_student_attempts_df(db, student_id)
    if df.empty:
        return []
    grouped = df.groupby("subject").agg(
        attempts=("id", "count"),
        average_score=("percentage", "mean"),
        accuracy=("percentage", "mean"),
    ).reset_index()
    return [
        {
            "subject": row["subject"],
            "attempts": int(row["attempts"]),
            "average_score": round(float(row["average_score"]), 2),
            "accuracy": round(float(row["accuracy"]), 2),
        }
        for _, row in grouped.iterrows()
    ]


def topic_wise_performance(db: Session, student_id: int) -> List[Dict]:
    rows = (
        db.query(
            Topic.name.label("topic"),
            Subject.name.label("subject"),
            StudentResponse.is_correct,
            Question.id,
        )
        .join(StudentResponse, StudentResponse.question_id == Question.id)
        .join(QuizAttempt, StudentResponse.attempt_id == QuizAttempt.id)
        .outerjoin(Topic, Question.topic_id == Topic.id)
        .outerjoin(Subject, Topic.subject_id == Subject.id)
        .filter(
            QuizAttempt.student_id == student_id,
            QuizAttempt.status == AttemptStatus.SUBMITTED,
        )
        .all()
    )
    if not rows:
        return []
    df = pd.DataFrame([dict(r._mapping) for r in rows])
    df["topic"] = df["topic"].fillna("General")
    df["subject"] = df["subject"].fillna("General")
    grouped = df.groupby(["topic", "subject"]).agg(
        correct=("is_correct", "sum"),
        total=("is_correct", "count"),
    ).reset_index()
    grouped["accuracy"] = (grouped["correct"] / grouped["total"] * 100).round(2)
    return [
        {
            "topic": row["topic"],
            "subject": row["subject"],
            "correct": int(row["correct"]),
            "total": int(row["total"]),
            "accuracy": float(row["accuracy"]),
        }
        for _, row in grouped.iterrows()
    ]


def progress_over_time(db: Session, student_id: int) -> List[Dict]:
    df = get_student_attempts_df(db, student_id)
    if df.empty:
        return []
    df = df.sort_values("submitted_at")
    return [
        {
            "date": row["submitted_at"].isoformat() if row["submitted_at"] else None,
            "quiz": row["quiz_title"],
            "percentage": round(float(row["percentage"]), 2),
            "subject": row["subject"],
        }
        for _, row in df.iterrows()
    ]


# ─────────────────────────────────────────────────────────────────────────────
# Personalised recommendations
# ─────────────────────────────────────────────────────────────────────────────

def generate_recommendations(db: Session, student_id: int) -> List[str]:
    recommendations: List[str] = []
    subject_perf = subject_wise_performance(db, student_id)
    topic_perf = topic_wise_performance(db, student_id)
    df = get_student_attempts_df(db, student_id)

    if df.empty:
        recommendations.append("Take your first quiz to unlock personalized recommendations.")
        return recommendations

    for s in [s for s in subject_perf if s["average_score"] >= 80][:2]:
        recommendations.append(
            f"Your {s['subject']} performance is strong (avg {s['average_score']}%). Keep it up!"
        )
    for s in [s for s in subject_perf if s["average_score"] < 60][:2]:
        recommendations.append(
            f"Practice more {s['subject']} quizzes to improve (currently {s['average_score']}%)."
        )
    weak_topics = sorted(
        [t for t in topic_perf if t["accuracy"] < 50 and t["total"] >= 2],
        key=lambda x: x["accuracy"],
    )
    for t in weak_topics[:3]:
        recommendations.append(
            f"Practice {t['topic']} in {t['subject']} — accuracy is only {t['accuracy']}%."
        )
    if len(df) >= 2:
        recent = df.sort_values("submitted_at").tail(2)
        diff = round(float(recent.iloc[1]["percentage"]) - float(recent.iloc[0]["percentage"]), 1)
        if diff > 5:
            recommendations.append(
                f"Your accuracy improved by {diff} points compared with your previous quiz."
            )
        elif diff < -5:
            recommendations.append(
                f"Your recent score dropped by {abs(diff)} points. Review the topics you missed."
            )
    avg = float(df["percentage"].mean())
    if avg >= 85:
        recommendations.append("Try a harder quiz to challenge yourself further.")
    elif avg < 50:
        recommendations.append("Start with easy-level quizzes to build a solid foundation.")

    if not recommendations:
        recommendations.append("Keep practicing regularly to improve your performance.")
    return recommendations[:6]


# ─────────────────────────────────────────────────────────────────────────────
# Score distribution / class analytics
# ─────────────────────────────────────────────────────────────────────────────

def score_distribution(db: Session, student_id: Optional[int] = None, quiz_id: Optional[int] = None) -> Dict:
    q = db.query(QuizAttempt.percentage).filter(QuizAttempt.status == AttemptStatus.SUBMITTED)
    if student_id:
        q = q.filter(QuizAttempt.student_id == student_id)
    if quiz_id:
        q = q.filter(QuizAttempt.quiz_id == quiz_id)
    scores = [r[0] for r in q.all()]
    if not scores:
        return {"0-20": 0, "21-40": 0, "41-60": 0, "61-80": 0, "81-100": 0}
    bins: Dict[str, int] = {"0-20": 0, "21-40": 0, "41-60": 0, "61-80": 0, "81-100": 0}
    for s in scores:
        if s <= 20:
            bins["0-20"] += 1
        elif s <= 40:
            bins["21-40"] += 1
        elif s <= 60:
            bins["41-60"] += 1
        elif s <= 80:
            bins["61-80"] += 1
        else:
            bins["81-100"] += 1
    return bins


def class_average_for_quiz(db: Session, quiz_id: int) -> Dict:
    attempts = db.query(QuizAttempt).filter(
        QuizAttempt.quiz_id == quiz_id,
        QuizAttempt.status == AttemptStatus.SUBMITTED,
    ).all()
    if not attempts:
        return {"average": 0, "count": 0, "highest": 0, "lowest": 0}
    scores = [a.percentage for a in attempts]
    return {
        "average": round(float(np.mean(scores)), 2),
        "count": len(scores),
        "highest": round(float(np.max(scores)), 2),
        "lowest": round(float(np.min(scores)), 2),
    }


def identify_weak_topics_class(db: Session, quiz_id: int) -> List[Dict]:
    responses = (
        db.query(StudentResponse, Question, Topic)
        .join(QuizAttempt)
        .join(Question)
        .outerjoin(Topic, Question.topic_id == Topic.id)
        .filter(QuizAttempt.quiz_id == quiz_id, QuizAttempt.status == AttemptStatus.SUBMITTED)
        .all()
    )
    if not responses:
        return []
    data = [
        {"topic": topic.name if topic else "General", "is_correct": resp.is_correct}
        for resp, q, topic in responses
    ]
    df = pd.DataFrame(data)
    grouped = df.groupby("topic").agg(
        correct=("is_correct", "sum"), total=("is_correct", "count")
    ).reset_index()
    grouped["accuracy"] = (grouped["correct"] / grouped["total"] * 100).round(2)
    weak = grouped[grouped["accuracy"] < 60].sort_values("accuracy")
    return [
        {"topic": row["topic"], "accuracy": float(row["accuracy"]), "total": int(row["total"])}
        for _, row in weak.iterrows()
    ]


# ─────────────────────────────────────────────────────────────────────────────
# Performance classification (5-tier per spec)
# ─────────────────────────────────────────────────────────────────────────────

def get_performance_classification(percentage: float) -> str:
    if percentage >= 90:
        return "Excellent"
    elif percentage >= 75:
        return "Very Good"
    elif percentage >= 60:
        return "Good"
    elif percentage >= 40:
        return "Needs Improvement"
    else:
        return "Poor"


# ─────────────────────────────────────────────────────────────────────────────
# Per-attempt difficulty-wise analysis + AI feedback
# ─────────────────────────────────────────────────────────────────────────────

def attempt_analysis(db: Session, attempt_id: int) -> Dict[str, Any]:
    """Difficulty-wise breakdown + topic-level strengths/weak areas + AI feedback
    computed entirely from the student's real responses for a single attempt."""
    attempt = db.query(QuizAttempt).filter(QuizAttempt.id == attempt_id).first()
    if not attempt:
        return {}
    quiz = attempt.quiz
    questions = sorted(quiz.questions, key=lambda x: x.order)
    resp_by_q = {r.question_id: r for r in attempt.responses}

    # Difficulty-wise breakdown
    dw: Dict[str, Dict[str, int]] = {
        d: {"correct": 0, "incorrect": 0, "unattempted": 0, "total": 0}
        for d in ("easy", "medium", "hard")
    }
    # Topic-wise accuracy
    topic_stats: Dict[str, Dict[str, int]] = {}

    for q in questions:
        diff = (q.difficulty or "medium").lower()
        if diff not in dw:
            diff = "medium"
        r = resp_by_q.get(q.id)
        dw[diff]["total"] += 1
        if r is None or r.selected_option_id is None:
            dw[diff]["unattempted"] += 1
        elif r.is_correct:
            dw[diff]["correct"] += 1
        else:
            dw[diff]["incorrect"] += 1

        tname = q.topic.name if q.topic else "General"
        ts = topic_stats.setdefault(tname, {"correct": 0, "total": 0})
        ts["total"] += 1
        if r is not None and r.selected_option_id is not None and r.is_correct:
            ts["correct"] += 1

    topic_wise = [
        {
            "topic": k,
            "correct": v["correct"],
            "total": v["total"],
            "accuracy": round(v["correct"] / v["total"] * 100, 2) if v["total"] else 0.0,
        }
        for k, v in topic_stats.items()
    ]

    # Strengths = topics with ≥ 67 % accuracy; weak areas = < 50 %
    strengths = [t["topic"] for t in topic_wise if t["total"] >= 1 and t["accuracy"] >= 67]
    weak_areas = [t["topic"] for t in topic_wise if t["total"] >= 1 and t["accuracy"] < 50]

    # AI recommendations from real data
    recs: List[str] = []
    for w in weak_areas[:4]:
        recs.append(f"Revise {w} concepts and practice more problems on this topic.")
    for d in ("easy", "medium", "hard"):
        s = dw[d]
        if s["total"] and s["correct"] / s["total"] < 0.5:
            recs.append(
                f"Work on {d}-level questions — only {s['correct']}/{s['total']} correct."
            )
    if not recs:
        recs.append(
            "Great performance! Try a harder difficulty or more questions to push further."
        )
    recs.append("Retake this quiz after revision to track your improvement.")

    feedback = {
        "strengths": strengths[:5],
        "weak_areas": weak_areas[:5],
        "recommendations": recs[:6],
    }
    return {
        "difficulty_wise": dw,
        "topic_wise": topic_wise,
        "feedback": feedback,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Subject-scoped marks summary
# ─────────────────────────────────────────────────────────────────────────────

def subject_marks_summary(db: Session, student_id: int, subject_ids: List[int]) -> Dict[str, Any]:
    """Marks & average for a student scoped to a list of subjects."""
    if not subject_ids:
        return {
            "total_marks_obtained": 0.0, "total_marks_possible": 0.0,
            "average_percentage": 0.0, "attempts": 0, "by_subject": [],
        }
    subjects = db.query(Subject).filter(Subject.id.in_(subject_ids)).order_by(Subject.name).all()
    subject_name = {s.id: s.name for s in subjects}

    rows = (
        db.query(
            Subject.id.label("subject_id"),
            Subject.name.label("subject"),
            QuizAttempt.score.label("score"),
            QuizAttempt.percentage.label("percentage"),
            Quiz.total_marks.label("total_marks"),
        )
        .join(Quiz, QuizAttempt.quiz_id == Quiz.id)
        .join(Subject, Quiz.subject_id == Subject.id)
        .filter(
            QuizAttempt.student_id == student_id,
            QuizAttempt.status == AttemptStatus.SUBMITTED,
            Subject.id.in_(subject_ids),
        )
        .all()
    )

    by_subject: Dict[int, Dict[str, Any]] = {
        sid: {"subject": name, "attempts": 0, "marks_obtained": 0.0,
              "total_marks": 0.0, "percentages": []}
        for sid, name in subject_name.items()
    }
    total_obtained = 0.0
    total_possible = 0.0
    percentages: List[float] = []

    for r in rows:
        d = dict(r._mapping)
        sid = d["subject_id"]
        if sid in by_subject:
            bs = by_subject[sid]
            bs["attempts"] += 1
            bs["marks_obtained"] += float(d["score"] or 0)
            bs["total_marks"] += float(d["total_marks"] or 0)
            bs["percentages"].append(float(d["percentage"] or 0))
        total_obtained += float(d["score"] or 0)
        total_possible += float(d["total_marks"] or 0)
        percentages.append(float(d["percentage"] or 0))

    by_subject_list = []
    for sid, bs in by_subject.items():
        avg = round(sum(bs["percentages"]) / len(bs["percentages"]), 2) if bs["percentages"] else 0.0
        by_subject_list.append({
            "subject": bs["subject"],
            "attempts": bs["attempts"],
            "marks_obtained": round(bs["marks_obtained"], 2),
            "total_marks": round(bs["total_marks"], 2),
            "average": avg,
        })

    return {
        "total_marks_obtained": round(total_obtained, 2),
        "total_marks_possible": round(total_possible, 2),
        "average_percentage": round(sum(percentages) / len(percentages), 2) if percentages else 0.0,
        "attempts": len(percentages),
        "by_subject": by_subject_list,
    }
