from fastapi import FastAPI, Depends, HTTPException, status, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session, joinedload
from typing import List, Optional
from datetime import datetime, timedelta
import csv
import io
import os

from .database import engine, Base, get_db, SessionLocal
from .models import (
    User, Subject, Topic, Quiz, Question, Option, QuizAttempt, StudentResponse,
    Department, Degree, Program, AcademicYear,
    UserRole, AttemptStatus, Difficulty
)
from .schemas import (
    UserCreate, UserLogin, UserOut, Token, QuizCreate, QuizUpdate, QuizOut, QuizDetail,
    QuestionCreate, QuestionOut, OptionOut, AttemptStart, AttemptSubmit, AttemptOut, ResultDetail,
    StudentDashboardStats, AnalyticsOverview,
    SubjectOut, DepartmentOut, DegreeOut, ProgramOut, AcademicYearOut,
    StudentProfileUpdate, StudentProfileOut, GenerateQuizRequest
)
from .auth import (
    get_password_hash, authenticate_user, create_access_token,
    get_current_user, get_current_student, get_current_teacher
)
from . import analytics as analytics_mod

app = FastAPI(title="SmartQuiz Analytics AI", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Create tables
Base.metadata.create_all(bind=engine)

# ---------- AUTH ----------
@app.post("/api/auth/register", response_model=Token)
def register(user_in: UserCreate, db: Session = Depends(get_db)):
    if db.query(User).filter(User.email == user_in.email).first():
        raise HTTPException(status_code=400, detail="Email already registered")
    user = User(
        email=user_in.email,
        hashed_password=get_password_hash(user_in.password),
        name=user_in.name,
        role=user_in.role
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_access_token({"sub": str(user.id)})
    return Token(access_token=token, user=UserOut.model_validate(user))

@app.post("/api/auth/login", response_model=Token)
def login(credentials: UserLogin, db: Session = Depends(get_db)):
    user = authenticate_user(db, credentials.email, credentials.password)
    if not user:
        raise HTTPException(status_code=401, detail="Incorrect email or password")
    token = create_access_token({"sub": str(user.id)})
    return Token(access_token=token, user=UserOut.model_validate(user))

@app.get("/api/auth/me", response_model=UserOut)
def me(current_user: User = Depends(get_current_user)):
    return current_user

# ---------- PUBLIC / STATS ----------
@app.get("/api/stats")
def platform_stats(db: Session = Depends(get_db)):
    return {
        "total_quizzes": db.query(Quiz).filter(Quiz.is_published == True).count(),
        "total_students": db.query(User).filter(User.role == UserRole.STUDENT).count(),
        "total_attempts": db.query(QuizAttempt).filter(QuizAttempt.status == AttemptStatus.SUBMITTED).count(),
        "total_teachers": db.query(User).filter(User.role == UserRole.TEACHER).count()
    }

# ---------- ACADEMIC STRUCTURE ----------
@app.get("/api/departments", response_model=List[DepartmentOut])
def list_departments(db: Session = Depends(get_db)):
    return db.query(Department).order_by(Department.name).all()

@app.get("/api/years", response_model=List[AcademicYearOut])
def list_years(db: Session = Depends(get_db)):
    return db.query(AcademicYear).order_by(AcademicYear.value).all()

@app.get("/api/degrees", response_model=List[DegreeOut])
def list_degrees(db: Session = Depends(get_db)):
    return db.query(Degree).order_by(Degree.id).all()

@app.get("/api/programs", response_model=List[ProgramOut])
def list_programs(department_id: Optional[int] = None, degree_id: Optional[int] = None, db: Session = Depends(get_db)):
    q = db.query(Program)
    if department_id:
        q = q.filter(Program.department_id == department_id)
    if degree_id:
        q = q.filter(Program.degree_id == degree_id)
    return q.order_by(Program.name).all()

@app.get("/api/subjects", response_model=List[SubjectOut])
def list_subjects(department_id: Optional[int] = None, year_id: Optional[int] = None, db: Session = Depends(get_db)):
    q = db.query(Subject)
    if department_id:
        q = q.filter(Subject.department_id == department_id)
    if year_id:
        q = q.filter(Subject.year_id == year_id)
    return q.order_by(Subject.name).all()

# ---------- STUDENT PROFILE (department + academic year) ----------
@app.get("/api/student/profile", response_model=StudentProfileOut)
def get_student_profile(current_user: User = Depends(get_current_student)):
    return StudentProfileOut(
        has_profile=bool(current_user.department_id and current_user.year_id),
        department=current_user.department,
        year=current_user.year,
    )

@app.post("/api/student/profile", response_model=UserOut)
def set_student_profile(
    profile: StudentProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_student)
):
    dept = db.query(Department).filter(Department.id == profile.department_id).first()
    yr = db.query(AcademicYear).filter(AcademicYear.id == profile.year_id).first()
    if not dept or not yr:
        raise HTTPException(400, "Invalid department or academic year")
    current_user.department_id = profile.department_id
    current_user.year_id = profile.year_id
    db.commit()
    db.refresh(current_user)
    return current_user

# ---------- DYNAMIC QUIZ GENERATION ----------
@app.post("/api/quiz/generate", response_model=QuizDetail)
def generate_quiz(
    body: GenerateQuizRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_student)
):
    import random
    subject = db.query(Subject).filter(Subject.id == body.subject_id).first()
    if not subject:
        raise HTTPException(404, "Subject not found")
    diff = (body.difficulty or "medium").lower()
    if diff not in ("easy", "medium", "hard"):
        raise HTTPException(400, "Difficulty must be easy, medium or hard")
    n = body.num_questions
    if n not in (10, 20, 30):
        raise HTTPException(400, "Number of questions must be 10, 20 or 30")

    pool = (
        db.query(Question)
        .join(Quiz, Question.quiz_id == Quiz.id)
        .filter(Quiz.subject_id == subject.id, Question.difficulty == diff)
        .all()
    )
    if len(pool) < n:
        extra = (
            db.query(Question)
            .join(Quiz, Question.quiz_id == Quiz.id)
            .filter(Quiz.subject_id == subject.id, Question.difficulty != diff)
            .all()
        )
        pool = pool + extra
    random.shuffle(pool)
    selected = pool[:n]
    if not selected:
        raise HTTPException(400, "No questions available for this subject. Ask your teacher to add a quiz.")

    diff_map = {"easy": Difficulty.BEGINNER, "medium": Difficulty.INTERMEDIATE, "hard": Difficulty.ADVANCED}
    quiz = Quiz(
        title=f"{subject.name} — {diff.capitalize()} ({len(selected)} Q)",
        description=f"Generated {diff} quiz for {subject.name}.",
        subject_id=subject.id,
        difficulty=diff_map.get(diff, Difficulty.INTERMEDIATE),
        duration_minutes=max(10, len(selected)),
        total_marks=len(selected),
        is_published=True,
        show_answers_after=True,
        attempt_limit=99,
        is_bank=False,
        created_by_id=current_user.id,
    )
    db.add(quiz); db.flush()
    for i, q in enumerate(selected):
        nq = Question(quiz_id=quiz.id, text=q.text, explanation=q.explanation,
                      marks=q.marks, topic_id=q.topic_id, order=i, difficulty=q.difficulty)
        db.add(nq); db.flush()
        for o in sorted(q.options, key=lambda x: x.order):
            db.add(Option(question_id=nq.id, text=o.text, is_correct=o.is_correct, order=o.order))
    db.commit(); db.refresh(quiz)

    detail = QuizDetail.model_validate(quiz)
    detail.subject = quiz.subject
    detail.questions = []
    for q in sorted(quiz.questions, key=lambda x: x.order):
        opts = [OptionOut.model_validate(o) for o in sorted(q.options, key=lambda x: x.order)]
        detail.questions.append(QuestionOut(id=q.id, text=q.text, marks=q.marks, order=q.order,
                                             topic_id=q.topic_id, options=opts))
    return detail

# ---------- STUDENT: AVAILABLE QUIZZES ----------
@app.get("/api/quizzes", response_model=List[QuizOut])
def list_published_quizzes(
    subject_id: Optional[int] = None,
    difficulty: Optional[str] = None,
    search: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    q = db.query(Quiz).options(joinedload(Quiz.subject)).filter(Quiz.is_published == True, Quiz.is_bank == False)
    # Scope quizzes to the student's department + year when profile is set
    if current_user.role == UserRole.STUDENT and current_user.department_id and current_user.year_id:
        my_sids = db.query(Subject.id).filter(
            Subject.department_id == current_user.department_id,
            Subject.year_id == current_user.year_id
        )
        q = q.filter(Quiz.subject_id.in_(my_sids))
    elif current_user.role == UserRole.STUDENT and current_user.department_id:
        dept_sids = db.query(Subject.id).filter(Subject.department_id == current_user.department_id)
        q = q.filter(Quiz.subject_id.in_(dept_sids))
    if subject_id:
        q = q.filter(Quiz.subject_id == subject_id)
    if difficulty:
        q = q.filter(Quiz.difficulty == difficulty)
    if search:
        q = q.filter(Quiz.title.ilike(f"%{search}%"))
    quizzes = q.order_by(Quiz.created_at.desc()).all()
    result = []
    for quiz in quizzes:
        out = QuizOut.model_validate(quiz)
        out.question_count = len(quiz.questions)
        out.subject = quiz.subject
        result.append(out)
    return result

@app.get("/api/quizzes/{quiz_id}", response_model=QuizDetail)
def get_quiz_for_attempt(
    quiz_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_student)
):
    quiz = db.query(Quiz).options(
        joinedload(Quiz.questions).joinedload(Question.options),
        joinedload(Quiz.subject)
    ).filter(Quiz.id == quiz_id, Quiz.is_published == True).first()
    if not quiz:
        raise HTTPException(404, "Quiz not found")
    # Check attempt limit
    prev = db.query(QuizAttempt).filter(
        QuizAttempt.quiz_id == quiz_id,
        QuizAttempt.student_id == current_user.id,
        QuizAttempt.status == AttemptStatus.SUBMITTED
    ).count()
    if prev >= quiz.attempt_limit:
        raise HTTPException(400, "Attempt limit reached for this quiz")
    # Return without correct answers
    detail = QuizDetail.model_validate(quiz)
    detail.subject = quiz.subject
    detail.questions = []
    for q in sorted(quiz.questions, key=lambda x: x.order):
        opts = [OptionOut.model_validate(o) for o in sorted(q.options, key=lambda x: x.order)]
        detail.questions.append(QuestionOut(
            id=q.id, text=q.text, marks=q.marks, order=q.order,
            topic_id=q.topic_id, options=opts
        ))
    return detail

# ---------- ATTEMPTS ----------
@app.post("/api/attempts/start", response_model=AttemptOut)
def start_attempt(
    body: AttemptStart,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_student)
):
    quiz = db.query(Quiz).filter(Quiz.id == body.quiz_id, Quiz.is_published == True).first()
    if not quiz:
        raise HTTPException(404, "Quiz not found")
    # Cancel any in-progress
    existing = db.query(QuizAttempt).filter(
        QuizAttempt.quiz_id == body.quiz_id,
        QuizAttempt.student_id == current_user.id,
        QuizAttempt.status == AttemptStatus.IN_PROGRESS
    ).first()
    if existing:
        return existing
    attempt = QuizAttempt(
        quiz_id=body.quiz_id,
        student_id=current_user.id,
        status=AttemptStatus.IN_PROGRESS
    )
    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    return attempt

@app.post("/api/attempts/{attempt_id}/submit", response_model=ResultDetail)
def submit_attempt(
    attempt_id: int,
    body: AttemptSubmit,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_student)
):
    attempt = db.query(QuizAttempt).options(
        joinedload(QuizAttempt.quiz).joinedload(Quiz.questions).joinedload(Question.options)
    ).filter(QuizAttempt.id == attempt_id, QuizAttempt.student_id == current_user.id).first()
    if not attempt:
        raise HTTPException(404, "Attempt not found")
    if attempt.status != AttemptStatus.IN_PROGRESS:
        raise HTTPException(400, "Attempt already submitted")
    
    quiz = attempt.quiz
    correct_map = {}
    for q in quiz.questions:
        for o in q.options:
            if o.is_correct:
                correct_map[q.id] = o.id
                break
    
    score = 0.0
    correct_count = 0
    incorrect_count = 0
    unanswered = 0
    total_marks = quiz.total_marks or sum(q.marks for q in quiz.questions)
    
    for resp in body.responses:
        is_corr = False
        if resp.selected_option_id and resp.question_id in correct_map:
            is_corr = resp.selected_option_id == correct_map[resp.question_id]
            if is_corr:
                # find marks
                q = next((x for x in quiz.questions if x.id == resp.question_id), None)
                if q:
                    score += q.marks
                    correct_count += 1
            else:
                incorrect_count += 1
        else:
            unanswered += 1
        
        sr = StudentResponse(
            attempt_id=attempt.id,
            question_id=resp.question_id,
            selected_option_id=resp.selected_option_id,
            is_correct=is_corr,
            time_spent_seconds=resp.time_spent_seconds,
            marked_for_review=resp.marked_for_review
        )
        db.add(sr)
    
    percentage = round((score / total_marks * 100) if total_marks else 0, 2)
    time_taken = int((datetime.utcnow() - attempt.started_at).total_seconds())
    
    attempt.score = score
    attempt.percentage = percentage
    attempt.time_taken_seconds = time_taken
    attempt.submitted_at = datetime.utcnow()
    attempt.status = AttemptStatus.SUBMITTED
    db.commit()
    db.refresh(attempt)
    
    classification = analytics_mod.get_performance_classification(percentage)
    
    questions_detail = None
    if quiz.show_answers_after:
        questions_detail = []
        for q in sorted(quiz.questions, key=lambda x: x.order):
            selected = next((r.selected_option_id for r in body.responses if r.question_id == q.id), None)
            questions_detail.append({
                "id": q.id,
                "text": q.text,
                "explanation": q.explanation,
                "marks": q.marks,
                "options": [{"id": o.id, "text": o.text, "is_correct": o.is_correct} for o in q.options],
                "selected_option_id": selected,
                "is_correct": selected == correct_map.get(q.id) if selected else False
            })
    
    analysis = analytics_mod.attempt_analysis(db, attempt.id)
    return ResultDetail(
        attempt=AttemptOut.model_validate(attempt),
        total_questions=len(quiz.questions),
        correct=correct_count,
        incorrect=incorrect_count,
        unanswered=unanswered,
        marks_obtained=score,
        total_marks=total_marks,
        percentage=percentage,
        accuracy=percentage,
        time_taken_seconds=time_taken,
        classification=classification,
        questions=questions_detail,
        difficulty_wise=analysis.get("difficulty_wise"),
        topic_wise=analysis.get("topic_wise"),
        feedback=analysis.get("feedback"),
    )

@app.get("/api/attempts/{attempt_id}/result", response_model=ResultDetail)
def get_result(
    attempt_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    attempt = db.query(QuizAttempt).options(
        joinedload(QuizAttempt.quiz).joinedload(Quiz.questions).joinedload(Question.options),
        joinedload(QuizAttempt.responses)
    ).filter(QuizAttempt.id == attempt_id).first()
    if not attempt:
        raise HTTPException(404, "Not found")
    if current_user.role == UserRole.STUDENT and attempt.student_id != current_user.id:
        raise HTTPException(403, "Forbidden")
    
    quiz = attempt.quiz
    total_marks = quiz.total_marks or sum(q.marks for q in quiz.questions)
    correct = sum(1 for r in attempt.responses if r.is_correct)
    incorrect = sum(1 for r in attempt.responses if r.selected_option_id and not r.is_correct)
    unanswered = len(quiz.questions) - correct - incorrect
    
    questions_detail = None
    if quiz.show_answers_after or current_user.role == UserRole.TEACHER:
        correct_map = {q.id: next((o.id for o in q.options if o.is_correct), None) for q in quiz.questions}
        questions_detail = []
        for q in sorted(quiz.questions, key=lambda x: x.order):
            resp = next((r for r in attempt.responses if r.question_id == q.id), None)
            questions_detail.append({
                "id": q.id,
                "text": q.text,
                "explanation": q.explanation,
                "marks": q.marks,
                "options": [{"id": o.id, "text": o.text, "is_correct": o.is_correct} for o in q.options],
                "selected_option_id": resp.selected_option_id if resp else None,
                "is_correct": resp.is_correct if resp else False
            })
    
    analysis = analytics_mod.attempt_analysis(db, attempt.id)
    return ResultDetail(
        attempt=AttemptOut.model_validate(attempt),
        total_questions=len(quiz.questions),
        correct=correct,
        incorrect=incorrect,
        unanswered=unanswered,
        marks_obtained=attempt.score,
        total_marks=total_marks,
        percentage=attempt.percentage,
        accuracy=attempt.percentage,
        time_taken_seconds=attempt.time_taken_seconds,
        classification=analytics_mod.get_performance_classification(attempt.percentage),
        questions=questions_detail,
        difficulty_wise=analysis.get("difficulty_wise"),
        topic_wise=analysis.get("topic_wise"),
        feedback=analysis.get("feedback"),
    )

# ---------- STUDENT DASHBOARD & ANALYTICS ----------
@app.get("/api/student/dashboard")
def student_dashboard(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_student)
):
    df = analytics_mod.get_student_attempts_df(db, current_user.id)
    stats = analytics_mod.calculate_score_stats(df)
    recent = analytics_mod.progress_over_time(db, current_user.id)[-5:][::-1]

    # Subjects for this student's department + year
    my_subjects = []
    if current_user.department_id and current_user.year_id:
        my_subjects = db.query(Subject).filter(
            Subject.department_id == current_user.department_id,
            Subject.year_id == current_user.year_id,
        ).order_by(Subject.name).all()
    elif current_user.department_id:
        my_subjects = db.query(Subject).filter(
            Subject.department_id == current_user.department_id
        ).order_by(Subject.name).all()
    my_sids = [s.id for s in my_subjects]

    # Available authored quizzes (excluding question banks)
    avail_q = db.query(Quiz).options(joinedload(Quiz.subject)).filter(
        Quiz.is_published == True, Quiz.is_bank == False)
    if my_sids:
        avail_q = avail_q.filter(Quiz.subject_id.in_(my_sids))
    available = avail_q.order_by(Quiz.created_at.desc()).limit(6).all()
    available_out = []
    for q in available:
        o = QuizOut.model_validate(q)
        o.subject = q.subject
        o.question_count = len(q.questions)
        available_out.append(o)

    recs = analytics_mod.generate_recommendations(db, current_user.id)
    marks_summary = analytics_mod.subject_marks_summary(db, current_user.id, my_sids)

    # Best / weakest subject
    sp = analytics_mod.subject_wise_performance(db, current_user.id)
    best_subj = max(sp, key=lambda x: x["average_score"])["subject"] if sp else None
    weak_subj = min(sp, key=lambda x: x["average_score"])["subject"] if sp else None

    profile = {
        "has_profile": bool(current_user.department_id and current_user.year_id),
        "department": {"id": current_user.department.id, "name": current_user.department.name} if current_user.department else None,
        "year": {"id": current_user.year.id, "name": current_user.year.name, "value": current_user.year.value} if current_user.year else None,
    }

    return {
        "welcome": f"Welcome back, {current_user.name}!",
        "profile": profile,
        "stats": stats,
        "marks_summary": marks_summary,
        "subjects": [{"id": s.id, "name": s.name, "description": s.description} for s in my_subjects],
        "best_subject": best_subj,
        "weakest_subject": weak_subj,
        "recent_attempts": recent,
        "available_quizzes": available_out,
        "recommendations": recs,
        "progress_trend": analytics_mod.progress_over_time(db, current_user.id),
    }

@app.get("/api/student/analytics", response_model=AnalyticsOverview)
def student_analytics(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_student)
):
    df = analytics_mod.get_student_attempts_df(db, current_user.id)
    subject_wise = analytics_mod.subject_wise_performance(db, current_user.id)
    if current_user.department_id:
        dept_names = {s.name for s in db.query(Subject).filter(Subject.department_id == current_user.department_id).all()}
        subject_wise = [s for s in subject_wise if s["subject"] in dept_names]
    return AnalyticsOverview(
        score_stats=analytics_mod.calculate_score_stats(df),
        subject_wise=subject_wise,
        topic_wise=analytics_mod.topic_wise_performance(db, current_user.id),
        progress_over_time=analytics_mod.progress_over_time(db, current_user.id),
        recommendations=analytics_mod.generate_recommendations(db, current_user.id),
        score_distribution=analytics_mod.score_distribution(db, student_id=current_user.id),
    )

@app.get("/api/student/history")
def student_history(
    subject_id: Optional[int] = None,
    year_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_student)
):
    q = (
        db.query(QuizAttempt)
        .options(joinedload(QuizAttempt.quiz).joinedload(Quiz.subject))
        .filter(QuizAttempt.student_id == current_user.id, QuizAttempt.status == AttemptStatus.SUBMITTED)
    )
    if subject_id:
        q = q.join(Quiz, QuizAttempt.quiz_id == Quiz.id).filter(Quiz.subject_id == subject_id)
    attempts = q.order_by(QuizAttempt.submitted_at.desc()).all()
    return [
        {
            "id": a.id,
            "quiz_title": a.quiz.title,
            "subject": a.quiz.subject.name if a.quiz.subject else None,
            "subject_id": a.quiz.subject_id,
            "score": a.score,
            "total_marks": a.quiz.total_marks,
            "percentage": a.percentage,
            "time_taken_seconds": a.time_taken_seconds,
            "submitted_at": a.submitted_at.isoformat() if a.submitted_at else None,
            "classification": analytics_mod.get_performance_classification(a.percentage),
        }
        for a in attempts
    ]

# ---------- TEACHER ----------
@app.post("/api/teacher/quizzes", response_model=QuizOut)
def create_quiz(
    body: QuizCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    total_marks = sum(q.marks for q in body.questions)
    quiz = Quiz(
        title=body.title,
        description=body.description,
        subject_id=body.subject_id,
        difficulty=body.difficulty,
        duration_minutes=body.duration_minutes,
        total_marks=total_marks,
        show_answers_after=body.show_answers_after,
        attempt_limit=body.attempt_limit,
        created_by_id=current_user.id,
        is_published=False
    )
    db.add(quiz)
    db.flush()
    for i, q_in in enumerate(body.questions):
        q = Question(
            quiz_id=quiz.id,
            text=q_in.text,
            explanation=q_in.explanation,
            marks=q_in.marks,
            topic_id=q_in.topic_id,
            order=q_in.order or i
        )
        db.add(q)
        db.flush()
        for j, o_in in enumerate(q_in.options):
            o = Option(
                question_id=q.id,
                text=o_in.text,
                is_correct=o_in.is_correct,
                order=o_in.order or j
            )
            db.add(o)
    db.commit()
    db.refresh(quiz)
    return QuizOut.model_validate(quiz)

@app.get("/api/teacher/quizzes", response_model=List[QuizOut])
def teacher_quizzes(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    quizzes = db.query(Quiz).options(joinedload(Quiz.subject)).filter(Quiz.created_by_id == current_user.id).all()
    result = []
    for q in quizzes:
        out = QuizOut.model_validate(q)
        out.subject = q.subject
        out.question_count = len(q.questions)
        result.append(out)
    return result

@app.patch("/api/teacher/quizzes/{quiz_id}", response_model=QuizOut)
def update_quiz(
    quiz_id: int,
    body: QuizUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    quiz = db.query(Quiz).filter(Quiz.id == quiz_id, Quiz.created_by_id == current_user.id).first()
    if not quiz:
        raise HTTPException(404, "Quiz not found")
    for k, v in body.dict(exclude_unset=True).items():
        setattr(quiz, k, v)
    db.commit()
    db.refresh(quiz)
    return QuizOut.model_validate(quiz)

@app.delete("/api/teacher/quizzes/{quiz_id}")
def delete_quiz(
    quiz_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    quiz = db.query(Quiz).filter(Quiz.id == quiz_id, Quiz.created_by_id == current_user.id).first()
    if not quiz:
        raise HTTPException(404, "Not found")
    db.delete(quiz)
    db.commit()
    return {"ok": True}

@app.get("/api/teacher/quizzes/{quiz_id}/results")
def quiz_results(
    quiz_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    quiz = db.query(Quiz).filter(Quiz.id == quiz_id, Quiz.created_by_id == current_user.id).first()
    if not quiz:
        raise HTTPException(404, "Not found")
    attempts = (
        db.query(QuizAttempt)
        .options(joinedload(QuizAttempt.student))
        .filter(QuizAttempt.quiz_id == quiz_id, QuizAttempt.status == AttemptStatus.SUBMITTED)
        .order_by(QuizAttempt.percentage.desc())
        .all()
    )
    class_avg = analytics_mod.class_average_for_quiz(db, quiz_id)
    weak = analytics_mod.identify_weak_topics_class(db, quiz_id)
    return {
        "quiz": QuizOut.model_validate(quiz),
        "attempts": [
            {
                "id": a.id,
                "student_name": a.student.name,
                "student_email": a.student.email,
                "score": a.score,
                "percentage": a.percentage,
                "time_taken_seconds": a.time_taken_seconds,
                "submitted_at": a.submitted_at.isoformat() if a.submitted_at else None
            }
            for a in attempts
        ],
        "class_average": class_avg,
        "weak_topics": weak,
        "score_distribution": analytics_mod.score_distribution(db, quiz_id=quiz_id)
    }

@app.get("/api/teacher/export/{quiz_id}")
def export_csv(
    quiz_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_teacher)
):
    quiz = db.query(Quiz).filter(Quiz.id == quiz_id, Quiz.created_by_id == current_user.id).first()
    if not quiz:
        raise HTTPException(404, "Not found")
    attempts = (
        db.query(QuizAttempt)
        .options(joinedload(QuizAttempt.student))
        .filter(QuizAttempt.quiz_id == quiz_id, QuizAttempt.status == AttemptStatus.SUBMITTED)
        .all()
    )
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Student Name", "Email", "Score", "Percentage", "Time (s)", "Submitted At"])
    for a in attempts:
        writer.writerow([
            a.student.name, a.student.email, a.score, a.percentage,
            a.time_taken_seconds, a.submitted_at.isoformat() if a.submitted_at else ""
        ])
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=quiz_{quiz_id}_results.csv"}
    )

@app.get("/api/teacher/students")
def list_students(db: Session = Depends(get_db), current_user: User = Depends(get_current_teacher)):
    students = db.query(User).filter(User.role == UserRole.STUDENT).all()
    return [{"id": s.id, "name": s.name, "email": s.email} for s in students]

# ---------- SEED ----------
@app.on_event("startup")
def seed_data():
    db = SessionLocal()
    try:
        if db.query(User).count() > 0:
            return
        # Users
        teacher = User(
            email="teacher@smartquiz.ai",
            hashed_password=get_password_hash("teacher123"),
            name="Dr. Sarah Chen",
            role=UserRole.TEACHER
        )
        student = User(
            email="student@smartquiz.ai",
            hashed_password=get_password_hash("student123"),
            name="Alex Rivera",
            role=UserRole.STUDENT
        )
        student2 = User(
            email="student2@smartquiz.ai",
            hashed_password=get_password_hash("student123"),
            name="Jordan Lee",
            role=UserRole.STUDENT
        )
        db.add_all([teacher, student, student2])
        db.flush()
        
        # Departments (8 per spec)
        departments_data = [
            ("Information Technology (IT)", "Web, databases, networks and software"),
            ("Computer Science and Engineering (CSE)", "Core CS: algorithms, data structures and systems"),
            ("Artificial Intelligence and Data Science (AI & DS)", "Machine learning, statistics and AI"),
            ("Electronics and Communication Engineering (ECE)", "Digital electronics and communication"),
            ("Electrical and Electronics Engineering (EEE)", "Electrical machines, circuits and power"),
            ("Mechanical Engineering", "Mechanics, thermal and manufacturing"),
            ("Civil Engineering", "Structures, materials and construction"),
            ("Cyber Security", "Threats, attacks, cryptography and defense"),
        ]
        departments = []
        for name, desc in departments_data:
            d = Department(name=name, description=desc)
            db.add(d); departments.append(d)
        db.flush()

        degrees_data = [("Bachelor's", "Undergraduate"), ("Master's", "Postgraduate")]
        degrees = []
        for name, level in degrees_data:
            dg = Degree(name=name, level=level)
            db.add(dg); degrees.append(dg)
        db.flush()

        # Academic years (1st – 4th)
        years_data = [("1st Year", 1), ("2nd Year", 2), ("3rd Year", 3), ("4th Year", 4)]
        years = []
        for name, val in years_data:
            y = AcademicYear(name=name, value=val)
            db.add(y); years.append(y)
        db.flush()
        yv = {y.value: y for y in years}   # quick lookup by year value

        # Programs
        programs_data = [
            ("B.Tech in Information Technology", 0, 0),
            ("B.Tech in Computer Science and Engineering", 1, 0),
            ("B.Tech in AI & Data Science", 2, 0),
            ("B.Tech in ECE", 3, 0),
            ("B.Tech in EEE", 4, 0),
            ("B.Tech in Mechanical Engineering", 5, 0),
            ("B.Tech in Civil Engineering", 6, 0),
            ("B.Tech in Cyber Security", 7, 0),
            ("M.Tech in Computer Science", 1, 1),
            ("M.Tech in AI & Data Science", 2, 1),
        ]
        programs = []
        for name, di, dgi in programs_data:
            p = Program(name=name, department_id=departments[di].id, degree_id=degrees[dgi].id)
            db.add(p); programs.append(p)
        db.flush()

        # Curriculum: (name, description, dept_idx, year_value)
        # IT dept (idx 0) — matches student demo
        # CSE dept (idx 1)
        # AI & DS dept (idx 2)
        subjects_data = [
            # IT — 1st Year
            ("Problem Solving & Programming", "Introduction to programming with C", 0, 1),
            ("Digital Logic Design", "Boolean algebra and logic circuits", 0, 1),
            ("Mathematics for Computing", "Discrete maths and calculus", 0, 1),
            # IT — 2nd Year
            ("Data Structures and Algorithms", "Arrays, linked lists, trees, sorting and searching", 0, 2),
            ("Database Management Systems", "Relational databases and SQL", 0, 2),
            ("Computer Organization and Architecture", "CPU, memory and instruction sets", 0, 2),
            ("Object-Oriented Programming", "OOP concepts using Java", 0, 2),
            ("Computer Networks", "OSI/TCP-IP, protocols and security", 0, 2),
            # IT — 3rd Year
            ("Operating Systems", "Processes, memory, scheduling and file systems", 0, 3),
            ("Software Engineering", "SDLC, design patterns and testing", 0, 3),
            ("Web Technologies", "HTML, CSS, JavaScript and frameworks", 0, 3),
            # IT — 4th Year
            ("Cloud Computing", "Cloud models, services and deployment", 0, 4),
            ("Artificial Intelligence", "AI concepts, search and agents", 0, 4),
            # CSE — 2nd Year
            ("Python Programming", "Core Python and libraries", 1, 2),
            ("Design and Analysis of Algorithms", "Complexity and algorithm design", 1, 2),
            # AI & DS — 2nd Year
            ("Machine Learning", "Supervised and unsupervised learning", 2, 2),
            ("Statistics and Probability", "Descriptive stats, distributions and testing", 2, 2),
        ]
        subjects = []
        for name, desc, di, yv_val in subjects_data:
            s = Subject(name=name, description=desc,
                        department_id=departments[di].id, year_id=yv[yv_val].id)
            db.add(s); subjects.append(s)
        db.flush()

        # Helper to look up a subject by name
        subj_by_name = {s.name: s for s in subjects}

        # Topics per subject
        topics_map = {
            "Data Structures and Algorithms":    ["Arrays", "Linked Lists", "Stacks & Queues", "Trees", "Sorting", "Searching", "Graphs"],
            "Database Management Systems":        ["SELECT Queries", "Joins", "Aggregations", "Indexes", "Normalization", "Transactions"],
            "Computer Organization and Architecture": ["CPU Architecture", "Memory Hierarchy", "Instruction Sets", "Pipelining", "Cache Memory"],
            "Object-Oriented Programming":        ["Classes & Objects", "Inheritance", "Polymorphism", "Encapsulation", "Exception Handling"],
            "Computer Networks":                  ["OSI Model", "TCP/IP", "Routing", "Protocols", "Network Security"],
            "Operating Systems":                  ["Processes & Threads", "Memory Management", "Scheduling", "File Systems", "Deadlocks"],
            "Python Programming":                 ["Variables & Types", "Control Flow", "Functions", "OOP", "Modules"],
            "Machine Learning":                   ["Supervised Learning", "Unsupervised Learning", "Evaluation Metrics", "Model Training", "Feature Engineering"],
            "Statistics and Probability":         ["Descriptive Stats", "Probability", "Distributions", "Hypothesis Testing", "Regression"],
            "Problem Solving & Programming":      ["Basics", "Loops", "Arrays", "Functions", "Pointers"],
            "Digital Logic Design":               ["Logic Gates", "Boolean Algebra", "Flip-Flops", "Counters", "Number Systems"],
            "Web Technologies":                   ["HTML Basics", "CSS Layout", "JavaScript DOM", "React Basics", "APIs"],
        }
        topic_objs: dict = {}
        for sname, tnames in topics_map.items():
            s = subj_by_name.get(sname)
            if not s:
                continue
            for n in tnames:
                t = Topic(name=n, subject_id=s.id)
                db.add(t)
                topic_objs[(s.id, n)] = t
        db.flush()

        # Question banks: (subject_name, difficulty, topic_name, question_text, explanation, options)
        # options = [(text, is_correct), …]  — first correct option is True
        # We'll create one bank quiz per subject and tag each question easy/medium/hard cyclically
        def _make_bank(subj_name: str, q_list):
            """q_list: list of (topic_name, text, expl, [(opt_text, is_correct)])"""
            s = subj_by_name.get(subj_name)
            if not s:
                return
            bank = Quiz(
                title=f"{subj_name} — Question Bank",
                description=f"Question bank for {subj_name}.",
                subject_id=s.id,
                difficulty=Difficulty.INTERMEDIATE,
                duration_minutes=60,
                total_marks=len(q_list),
                is_published=True,
                show_answers_after=True,
                attempt_limit=99,
                is_bank=True,
                created_by_id=teacher.id,
            )
            db.add(bank); db.flush()
            diffs = ["easy", "medium", "hard"]
            for i, (tname, text, expl, opts) in enumerate(q_list):
                topic = topic_objs.get((s.id, tname))
                qq = Question(quiz_id=bank.id, text=text, explanation=expl, marks=1,
                              topic_id=topic.id if topic else None,
                              order=i, difficulty=diffs[i % 3])
                db.add(qq); db.flush()
                for j, (otext, correct) in enumerate(opts):
                    db.add(Option(question_id=qq.id, text=otext.strip(), is_correct=correct, order=j))

        # ── Data Structures and Algorithms bank (20 questions) ──────────────
        _make_bank("Data Structures and Algorithms", [
            ("Arrays", "What is the time complexity of accessing an array element by index?", None,
             [("O(1)", True), ("O(n)", False), ("O(log n)", False), ("O(n²)", False)]),
            ("Linked Lists", "Which pointer does a singly linked list node contain?", None,
             [("Next only", True), ("Prev only", False), ("Both next and prev", False), ("None", False)]),
            ("Stacks & Queues", "Which data structure uses LIFO?", None,
             [("Stack", True), ("Queue", False), ("Array", False), ("Tree", False)]),
            ("Stacks & Queues", "Which data structure uses FIFO?", None,
             [("Queue", True), ("Stack", False), ("Heap", False), ("Graph", False)]),
            ("Trees", "A tree node with no children is called a...", None,
             [("Leaf", True), ("Root", False), ("Branch", False), ("Parent", False)]),
            ("Sorting", "What is the worst-case time complexity of Bubble Sort?", None,
             [("O(n²)", True), ("O(n log n)", False), ("O(n)", False), ("O(log n)", False)]),
            ("Sorting", "Which sorting algorithm has the best average-case time complexity?", None,
             [("Merge Sort — O(n log n)", True), ("Bubble Sort — O(n²)", False), ("Selection Sort — O(n²)", False), ("Insertion Sort — O(n²)", False)]),
            ("Searching", "Binary search requires the data to be...", None,
             [("Sorted", True), ("Unsorted", False), ("Random", False), ("Hashed", False)]),
            ("Searching", "What is the time complexity of binary search?", None,
             [("O(log n)", True), ("O(n)", False), ("O(1)", False), ("O(n²)", False)]),
            ("Graphs", "Which traversal uses a queue?", None,
             [("BFS", True), ("DFS", False), ("Inorder", False), ("Postorder", False)]),
            ("Arrays", "Which operation is O(n) on an array?", None,
             [("Insert at beginning", True), ("Access by index", False), ("Update by index", False), ("Get length", False)]),
            ("Linked Lists", "Inserting at the head of a linked list is...", None,
             [("O(1)", True), ("O(n)", False), ("O(log n)", False), ("O(n²)", False)]),
            ("Trees", "What is the height of a balanced binary tree with n nodes?", None,
             [("O(log n)", True), ("O(n)", False), ("O(1)", False), ("O(n²)", False)]),
            ("Stacks & Queues", "What does push() do on a stack?", None,
             [("Adds element to top", True), ("Removes element from top", False), ("Peeks at top", False), ("Clears the stack", False)]),
            ("Sorting", "Which sort is best for nearly sorted data?", None,
             [("Insertion Sort", True), ("Quick Sort", False), ("Merge Sort", False), ("Heap Sort", False)]),
            ("Graphs", "Which traversal uses a stack (implicit or explicit)?", None,
             [("DFS", True), ("BFS", False), ("Prim's", False), ("Kruskal's", False)]),
            ("Searching", "Linear search worst-case complexity is?", None,
             [("O(n)", True), ("O(1)", False), ("O(log n)", False), ("O(n²)", False)]),
            ("Trees", "In a BST, where is the smallest element?", None,
             [("Leftmost node", True), ("Rightmost node", False), ("Root", False), ("Any leaf", False)]),
            ("Sorting", "Quick Sort's average case time complexity is?", None,
             [("O(n log n)", True), ("O(n²)", False), ("O(n)", False), ("O(log n)", False)]),
            ("Arrays", "Two-dimensional array element access is?", None,
             [("O(1)", True), ("O(n)", False), ("O(n²)", False), ("O(log n)", False)]),
        ])

        # ── Database Management Systems bank (15 questions) ────────────────
        _make_bank("Database Management Systems", [
            ("SELECT Queries", "Which SQL statement retrieves data?", None,
             [("SELECT", True), ("GET", False), ("FETCH", False), ("QUERY", False)]),
            ("Joins", "Which JOIN returns only matching rows from both tables?", None,
             [("INNER JOIN", True), ("LEFT JOIN", False), ("FULL OUTER JOIN", False), ("CROSS JOIN", False)]),
            ("Joins", "LEFT JOIN returns...", None,
             [("All from left + matching from right", True), ("Only matching rows", False), ("All from both tables", False), ("All from right only", False)]),
            ("Aggregations", "What does COUNT(*) return?", None,
             [("Number of rows", True), ("Sum of values", False), ("Average", False), ("Max value", False)]),
            ("Aggregations", "Which clause filters groups?", None,
             [("HAVING", True), ("WHERE", False), ("GROUP BY", False), ("ORDER BY", False)]),
            ("Indexes", "What is the purpose of an INDEX?", None,
             [("Speed up queries", True), ("Store data", False), ("Enforce uniqueness only", False), ("Back up data", False)]),
            ("Normalization", "What does PRIMARY KEY guarantee?", None,
             [("Uniqueness and NOT NULL", True), ("Null values allowed", False), ("Fast inserts", False), ("Multiple values per row", False)]),
            ("Normalization", "1NF requires...", None,
             [("Atomic column values", True), ("No duplicate rows only", False), ("All columns nullable", False), ("A primary key only", False)]),
            ("Transactions", "What does ACID stand for?", None,
             [("Atomicity, Consistency, Isolation, Durability", True),
              ("Access, Control, Index, Data", False),
              ("Add, Change, Insert, Delete", False),
              ("Aggregate, Commit, Index, Drop", False)]),
            ("Transactions", "Which command undoes a transaction?", None,
             [("ROLLBACK", True), ("COMMIT", False), ("SAVEPOINT", False), ("BEGIN", False)]),
            ("SELECT Queries", "Which clause limits the number of rows returned?", None,
             [("LIMIT", True), ("TOP only", False), ("FILTER", False), ("RESTRICT", False)]),
            ("Aggregations", "Which function finds the maximum value?", None,
             [("MAX()", True), ("TOP()", False), ("HIGHEST()", False), ("PEAK()", False)]),
            ("Joins", "CROSS JOIN produces...", None,
             [("Cartesian product of both tables", True), ("Only matching rows", False), ("All from left", False), ("Null-padded rows", False)]),
            ("Normalization", "Foreign key enforces...", None,
             [("Referential integrity", True), ("Uniqueness", False), ("NOT NULL", False), ("Index creation", False)]),
            ("Indexes", "A clustered index...", None,
             [("Sorts the physical rows of the table", True), ("Is a separate lookup structure", False), ("Can only be on a primary key", False), ("Slows down reads", False)]),
        ])

        # ── Object-Oriented Programming bank (15 questions) ────────────────
        _make_bank("Object-Oriented Programming", [
            ("Classes & Objects", "Which keyword defines a class in Java?", None,
             [("class", True), ("Class", False), ("def", False), ("struct", False)]),
            ("Classes & Objects", "What is an object?", None,
             [("An instance of a class", True), ("A primitive type", False), ("A method", False), ("A package", False)]),
            ("Inheritance", "Which keyword implements inheritance in Java?", None,
             [("extends", True), ("inherits", False), ("implements", False), ("super", False)]),
            ("Inheritance", "What is the JVM?", None,
             [("Java Virtual Machine — executes bytecode", True), ("Java Variable Method", False),
              ("Just Virtual Memory", False), ("Java Verified Module", False)]),
            ("Polymorphism", "What is polymorphism?", None,
             [("Many forms of a method or object", True), ("Multiple inheritance only", False),
              ("Hiding code from the user", False), ("A type of loop", False)]),
            ("Encapsulation", "Which access modifier hides a member from other classes?", None,
             [("private", True), ("public", False), ("protected", False), ("default", False)]),
            ("Encapsulation", "Getters and setters are used for...", None,
             [("Encapsulation of fields", True), ("Inheritance", False), ("Polymorphism", False), ("Exception handling", False)]),
            ("Exception Handling", "Which block always executes in Java try-catch?", None,
             [("finally", True), ("catch", False), ("try", False), ("throw", False)]),
            ("Exception Handling", "What keyword throws an exception manually?", None,
             [("throw", True), ("throws", False), ("raise", False), ("except", False)]),
            ("Classes & Objects", "What does 'this' refer to in an instance method?", None,
             [("The current object", True), ("The parent class", False), ("A static member", False), ("The constructor", False)]),
            ("Inheritance", "What does 'super' refer to in a subclass?", None,
             [("The parent class", True), ("The child class", False), ("Static methods", False), ("The main method", False)]),
            ("Polymorphism", "Method overloading differs from overriding because...", None,
             [("Overloading is at compile time; overriding at runtime", True),
              ("Overloading is at runtime; overriding at compile time", False),
              ("They are the same thing", False),
              ("Overloading requires inheritance", False)]),
            ("Classes & Objects", "Which is NOT a primitive type in Java?", None,
             [("String", True), ("int", False), ("boolean", False), ("double", False)]),
            ("Encapsulation", "An abstract class...", None,
             [("Cannot be instantiated directly", True), ("Can be instantiated normally", False),
              ("Has no methods", False), ("Is the same as an interface", False)]),
            ("Inheritance", "An interface in Java can contain (Java 8+)...", None,
             [("Abstract and default methods", True), ("Only abstract methods", False),
              ("Instance variables", False), ("Constructors", False)]),
        ])

        # ── Computer Networks bank (15 questions) ──────────────────────────
        _make_bank("Computer Networks", [
            ("OSI Model", "How many layers are in the OSI model?", None,
             [("7", True), ("5", False), ("4", False), ("6", False)]),
            ("TCP/IP", "What does IP stand for?", None,
             [("Internet Protocol", True), ("Internal Process", False), ("Internet Provider", False), ("Input Port", False)]),
            ("Protocols", "Which protocol is connection-oriented?", None,
             [("TCP", True), ("UDP", False), ("IP", False), ("ICMP", False)]),
            ("Routing", "Which device forwards packets between networks?", None,
             [("Router", True), ("Hub", False), ("Switch", False), ("Repeater", False)]),
            ("Protocols", "Which port does HTTPS use by default?", None,
             [("443", True), ("80", False), ("21", False), ("22", False)]),
            ("Network Security", "What does a firewall do?", None,
             [("Filters network traffic", True), ("Stores files", False), ("Assigns IP addresses", False), ("Boosts signal", False)]),
            ("OSI Model", "Which OSI layer handles routing?", None,
             [("Network layer (Layer 3)", True), ("Transport layer", False), ("Data link layer", False), ("Application layer", False)]),
            ("TCP/IP", "IPv4 addresses are how many bits?", None,
             [("32 bits", True), ("64 bits", False), ("128 bits", False), ("16 bits", False)]),
            ("Protocols", "UDP is preferred when?", None,
             [("Low latency is more important than reliability", True),
              ("Reliability is critical", False), ("Large file transfers", False), ("Email delivery", False)]),
            ("Routing", "What is the purpose of NAT?", None,
             [("Maps private IPs to a public IP", True), ("Encrypts traffic", False),
              ("Assigns domain names", False), ("Filters packets by port", False)]),
            ("OSI Model", "The Transport layer provides?", None,
             [("End-to-end communication and error recovery", True),
              ("Physical transmission", False), ("Routing", False), ("Encryption only", False)]),
            ("Network Security", "What is a VPN?", None,
             [("An encrypted tunnel over a public network", True), ("A type of router", False),
              ("A firewall product", False), ("A wireless standard", False)]),
            ("Protocols", "DNS resolves...", None,
             [("Domain names to IP addresses", True), ("IP addresses to MAC addresses", False),
              ("Ports to services", False), ("Emails to usernames", False)]),
            ("TCP/IP", "The default subnet mask for a Class C network is?", None,
             [("255.255.255.0", True), ("255.0.0.0", False), ("255.255.0.0", False), ("0.0.0.0", False)]),
            ("Network Security", "A DDoS attack...", None,
             [("Overwhelms a server with traffic from many sources", True),
              ("Steals passwords by phishing", False), ("Encrypts files for ransom", False),
              ("Intercepts data in transit", False)]),
        ])

        # ── Python Programming bank (15 questions) ─────────────────────────
        _make_bank("Python Programming", [
            ("Variables & Types", "What is the output of print(type(5))?", "type() returns the type object",
             [("<class 'int'>", True), ("<class 'str'>", False), ("<class 'float'>", False), ("int", False)]),
            ("Control Flow", "How do you start a for loop in Python?", None,
             [("for x in y:", True), ("for (x in y)", False), ("foreach x in y:", False), ("loop x in y:", False)]),
            ("Functions", "Which keyword defines a function?", None,
             [("def", True), ("func", False), ("function", False), ("define", False)]),
            ("Functions", "What does len() do?", None,
             [("Returns the length of an object", True), ("Returns the type", False), ("Sorts a list", False), ("Converts to string", False)]),
            ("Variables & Types", "Which is a mutable data type?", None,
             [("list", True), ("tuple", False), ("str", False), ("int", False)]),
            ("Control Flow", "Which handles exceptions in Python?", None,
             [("try-except", True), ("do-catch", False), ("if-error", False), ("catch-throw", False)]),
            ("OOP", "What does 'self' represent in a class method?", None,
             [("The instance of the class", True), ("The class itself", False), ("A global variable", False), ("The parent class", False)]),
            ("Modules", "How do you import the math module?", None,
             [("import math", True), ("include math", False), ("using math", False), ("require math", False)]),
            ("Functions", "What is a decorator?", None,
             [("A function that wraps another function", True), ("A type of class", False), ("A built-in type", False), ("A string formatter", False)]),
            ("Functions", "Which keyword creates a generator?", None,
             [("yield", True), ("return", False), ("class", False), ("static", False)]),
            ("Variables & Types", "What is the result of 10 // 3?", None,
             [("3", True), ("3.33", False), ("4", False), ("3.0", False)]),
            ("Control Flow", "What does break do in a loop?", None,
             [("Exits the loop immediately", True), ("Skips to the next iteration", False),
              ("Restarts the loop", False), ("Throws an exception", False)]),
            ("OOP", "Which method is called when an object is created?", None,
             [("__init__", True), ("__new__", False), ("__start__", False), ("__create__", False)]),
            ("Variables & Types", "What does dict.get(k, default) return if k is missing?", None,
             [("default", True), ("KeyError", False), ("None always", False), ("0", False)]),
            ("Functions", "What does *args allow?", None,
             [("Variable positional arguments", True), ("Keyword-only arguments", False),
              ("No arguments", False), ("Default values", False)]),
        ])

        # ── Machine Learning bank (15 questions) ───────────────────────────
        _make_bank("Machine Learning", [
            ("Supervised Learning", "Which is a supervised learning task?", None,
             [("Classification", True), ("Clustering", False), ("Dimensionality reduction", False), ("Association rules", False)]),
            ("Unsupervised Learning", "What does K-means do?", None,
             [("Clusters unlabeled data", True), ("Classifies labeled data", False),
              ("Predicts continuous values", False), ("Trains neural nets", False)]),
            ("Evaluation Metrics", "Which metric measures classification accuracy?", None,
             [("Accuracy", True), ("RMSE", False), ("R²", False), ("Variance", False)]),
            ("Model Training", "What is overfitting?", None,
             [("Good on training data, poor on new data", True), ("Poor everywhere", False),
              ("Too little data", False), ("A loss function", False)]),
            ("Supervised Learning", "Linear Regression is used for?", None,
             [("Predicting continuous values", True), ("Classification", False), ("Clustering", False), ("Dimensionality reduction", False)]),
            ("Feature Engineering", "What is a feature in ML?", None,
             [("An input variable used for prediction", True), ("The output label", False),
              ("A model parameter only", False), ("The training set", False)]),
            ("Evaluation Metrics", "Precision measures?", None,
             [("True positives / (True positives + False positives)", True),
              ("True positives / (True positives + False negatives)", False),
              ("Correct predictions / Total predictions", False),
              ("False positives / Total negatives", False)]),
            ("Model Training", "What is regularization used for?", None,
             [("Reducing overfitting", True), ("Speeding up training", False),
              ("Increasing model complexity", False), ("Normalizing features", False)]),
            ("Unsupervised Learning", "PCA is used for?", None,
             [("Dimensionality reduction", True), ("Classification", False), ("Clustering", False), ("Regression", False)]),
            ("Supervised Learning", "Decision Tree splits on?", None,
             [("Feature that maximises information gain", True), ("Random feature", False),
              ("Least important feature", False), ("The target variable directly", False)]),
            ("Evaluation Metrics", "F1 Score is the...", None,
             [("Harmonic mean of precision and recall", True),
              ("Arithmetic mean of precision and recall", False),
              ("Product of precision and recall", False),
              ("Ratio of correct to wrong predictions", False)]),
            ("Model Training", "Gradient Descent minimises the?", None,
             [("Loss / cost function", True), ("Accuracy metric", False), ("Number of features", False), ("Variance of predictions", False)]),
            ("Feature Engineering", "One-hot encoding is used for?", None,
             [("Categorical features", True), ("Continuous features", False),
              ("Image data", False), ("Time series only", False)]),
            ("Unsupervised Learning", "Hierarchical clustering produces?", None,
             [("A dendrogram", True), ("A scatter plot", False), ("A confusion matrix", False), ("A regression line", False)]),
            ("Supervised Learning", "Random Forest is an ensemble of?", None,
             [("Decision Trees", True), ("SVMs", False), ("Neural Nets", False), ("K-means clusters", False)]),
        ])

        # Assign demo student: IT department, 2nd Year
        student.department_id = departments[0].id   # IT
        student.year_id = yv[2].id                  # 2nd Year
        # student2 left without a profile so the selection flow can be demonstrated

        # Seed two attempts for the demo student so analytics have data
        def _seed_attempt(stu, bank_title, correct_count, seconds=300):
            bank = db.query(Quiz).filter(Quiz.title == bank_title).first()
            if not bank:
                return
            att = QuizAttempt(
                quiz_id=bank.id, student_id=stu.id,
                status=AttemptStatus.SUBMITTED, time_taken_seconds=seconds,
            )
            db.add(att); db.flush()
            qs = sorted(bank.questions, key=lambda x: x.order)
            total_marks = bank.total_marks or len(qs)
            score = 0.0
            for i, qq in enumerate(qs):
                opts = sorted(qq.options, key=lambda x: x.order)
                correct_opt = next((o for o in opts if o.is_correct), None)
                if i < correct_count and correct_opt:
                    sel, is_correct = correct_opt.id, True
                    score += float(qq.marks)
                else:
                    wrong = next((o for o in opts if not o.is_correct), None)
                    sel, is_correct = (wrong.id if wrong else None), False
                db.add(StudentResponse(
                    attempt_id=att.id, question_id=qq.id,
                    selected_option_id=sel, is_correct=is_correct,
                    time_spent_seconds=0, marked_for_review=False,
                ))
            att.score = round(score, 2)
            att.percentage = round((score / total_marks * 100) if total_marks else 0, 2)
            att.submitted_at = datetime.utcnow()

        _seed_attempt(student, "Data Structures and Algorithms — Question Bank", 15, 320)
        _seed_attempt(student, "Database Management Systems — Question Bank", 10, 260)

        db.commit()
        print("Database seeded successfully with sample data.")
    except Exception as e:
        db.rollback()
        print(f"Seed error: {e}")
    finally:
        db.close()

# Serve frontend
_BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
frontend_path = os.environ.get("FRONTEND_PATH", os.path.join(_BASE, "frontend", "public"))
if os.path.isdir(frontend_path):
    app.mount("/", StaticFiles(directory=frontend_path, html=True), name="frontend")
else:
    print(f"[startup] Frontend directory not found at {frontend_path}; API-only mode.")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
