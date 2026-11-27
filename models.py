from sqlalchemy import Column, Integer, String, Text, Float, Boolean, DateTime, ForeignKey, Enum as SQLEnum
from sqlalchemy.orm import relationship
from datetime import datetime
import enum
from .database import Base


class UserRole(str, enum.Enum):
    STUDENT = "student"
    TEACHER = "teacher"


class Difficulty(str, enum.Enum):
    BEGINNER = "beginner"
    INTERMEDIATE = "intermediate"
    ADVANCED = "advanced"


class AttemptStatus(str, enum.Enum):
    IN_PROGRESS = "in_progress"
    SUBMITTED = "submitted"
    EXPIRED = "expired"


# ── NEW: Academic year (1st..4th) ──────────────────────────────────────────
class AcademicYear(Base):
    __tablename__ = "academic_years"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50), unique=True, nullable=False)   # "1st Year" … "4th Year"
    value = Column(Integer, unique=True, nullable=False)     # 1 … 4

    subjects = relationship("Subject", back_populates="year")
    students = relationship("User", back_populates="year")


# ── NEW: Department ────────────────────────────────────────────────────────
class Department(Base):
    __tablename__ = "departments"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(150), unique=True, nullable=False)
    description = Column(Text, nullable=True)

    subjects = relationship("Subject", back_populates="department")
    programs = relationship("Program", back_populates="department")
    students = relationship("User", back_populates="department")


# ── NEW: Degree ────────────────────────────────────────────────────────────
class Degree(Base):
    __tablename__ = "degrees"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    level = Column(String(50), nullable=True)

    programs = relationship("Program", back_populates="degree")
    students = relationship("User", back_populates="degree")


# ── NEW: Program (B.Tech CSE, etc.) ───────────────────────────────────────
class Program(Base):
    __tablename__ = "programs"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    department_id = Column(Integer, ForeignKey("departments.id"), nullable=False)
    degree_id = Column(Integer, ForeignKey("degrees.id"), nullable=False)

    department = relationship("Department", back_populates="programs")
    degree = relationship("Degree", back_populates="programs")
    students = relationship("User", back_populates="program")


# ── User (extended) ────────────────────────────────────────────────────────
class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, index=True, nullable=False)
    hashed_password = Column(String(255), nullable=False)
    name = Column(String(150), nullable=False)
    role = Column(SQLEnum(UserRole), nullable=False, default=UserRole.STUDENT)
    created_at = Column(DateTime, default=datetime.utcnow)
    # Academic profile
    department_id = Column(Integer, ForeignKey("departments.id"), nullable=True)
    degree_id = Column(Integer, ForeignKey("degrees.id"), nullable=True)
    program_id = Column(Integer, ForeignKey("programs.id"), nullable=True)
    year_id = Column(Integer, ForeignKey("academic_years.id"), nullable=True)

    department = relationship("Department", back_populates="students")
    degree = relationship("Degree", back_populates="students")
    program = relationship("Program", back_populates="students")
    year = relationship("AcademicYear", back_populates="students")
    quizzes_created = relationship("Quiz", back_populates="creator")
    attempts = relationship("QuizAttempt", back_populates="student")


# ── Subject (extended: department + year) ─────────────────────────────────
class Subject(Base):
    __tablename__ = "subjects"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), unique=True, nullable=False)
    description = Column(Text, nullable=True)
    department_id = Column(Integer, ForeignKey("departments.id"), nullable=True)
    year_id = Column(Integer, ForeignKey("academic_years.id"), nullable=True)

    department = relationship("Department", back_populates="subjects")
    year = relationship("AcademicYear", back_populates="subjects")
    topics = relationship("Topic", back_populates="subject")
    quizzes = relationship("Quiz", back_populates="subject")


class Topic(Base):
    __tablename__ = "topics"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(150), nullable=False)
    subject_id = Column(Integer, ForeignKey("subjects.id"), nullable=False)

    subject = relationship("Subject", back_populates="topics")
    questions = relationship("Question", back_populates="topic")


# ── Quiz (extended: is_bank flag) ─────────────────────────────────────────
class Quiz(Base):
    __tablename__ = "quizzes"
    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    subject_id = Column(Integer, ForeignKey("subjects.id"), nullable=False)
    difficulty = Column(SQLEnum(Difficulty), default=Difficulty.BEGINNER)
    duration_minutes = Column(Integer, default=30)
    total_marks = Column(Integer, default=0)
    is_published = Column(Boolean, default=False)
    show_answers_after = Column(Boolean, default=True)
    attempt_limit = Column(Integer, default=1)
    is_bank = Column(Boolean, default=False)   # True → question bank, hidden from browse
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    available_from = Column(DateTime, nullable=True)
    available_to = Column(DateTime, nullable=True)

    subject = relationship("Subject", back_populates="quizzes")
    creator = relationship("User", back_populates="quizzes_created")
    questions = relationship("Question", back_populates="quiz", cascade="all, delete-orphan")
    attempts = relationship("QuizAttempt", back_populates="quiz")


# ── Question (extended: per-question difficulty) ───────────────────────────
class Question(Base):
    __tablename__ = "questions"
    id = Column(Integer, primary_key=True, index=True)
    quiz_id = Column(Integer, ForeignKey("quizzes.id"), nullable=False)
    text = Column(Text, nullable=False)
    explanation = Column(Text, nullable=True)
    marks = Column(Integer, default=1)
    topic_id = Column(Integer, ForeignKey("topics.id"), nullable=True)
    order = Column(Integer, default=0)
    difficulty = Column(String(20), default="medium")   # easy | medium | hard

    quiz = relationship("Quiz", back_populates="questions")
    topic = relationship("Topic", back_populates="questions")
    options = relationship("Option", back_populates="question", cascade="all, delete-orphan")
    responses = relationship("StudentResponse", back_populates="question")


class Option(Base):
    __tablename__ = "options"
    id = Column(Integer, primary_key=True, index=True)
    question_id = Column(Integer, ForeignKey("questions.id"), nullable=False)
    text = Column(Text, nullable=False)
    is_correct = Column(Boolean, default=False)
    order = Column(Integer, default=0)

    question = relationship("Question", back_populates="options")


class QuizAttempt(Base):
    __tablename__ = "quiz_attempts"
    id = Column(Integer, primary_key=True, index=True)
    quiz_id = Column(Integer, ForeignKey("quizzes.id"), nullable=False)
    student_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    started_at = Column(DateTime, default=datetime.utcnow)
    submitted_at = Column(DateTime, nullable=True)
    score = Column(Float, default=0.0)
    percentage = Column(Float, default=0.0)
    time_taken_seconds = Column(Integer, default=0)
    status = Column(SQLEnum(AttemptStatus), default=AttemptStatus.IN_PROGRESS)

    quiz = relationship("Quiz", back_populates="attempts")
    student = relationship("User", back_populates="attempts")
    responses = relationship("StudentResponse", back_populates="attempt", cascade="all, delete-orphan")


class StudentResponse(Base):
    __tablename__ = "student_responses"
    id = Column(Integer, primary_key=True, index=True)
    attempt_id = Column(Integer, ForeignKey("quiz_attempts.id"), nullable=False)
    question_id = Column(Integer, ForeignKey("questions.id"), nullable=False)
    selected_option_id = Column(Integer, ForeignKey("options.id"), nullable=True)
    is_correct = Column(Boolean, default=False)
    time_spent_seconds = Column(Integer, default=0)
    marked_for_review = Column(Boolean, default=False)

    attempt = relationship("QuizAttempt", back_populates="responses")
    question = relationship("Question", back_populates="responses")
