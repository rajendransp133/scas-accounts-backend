"""Departments, courses, batches, teachers and fee structures for the demo
dataset — built the same way the masters router does (plain inserts, no
HTTP round trip), so the rows are indistinguishable from ones created by hand
through the UI.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from random import Random

from sqlalchemy.orm import Session

from app.core.ids import uid
from app.models import AcademicBatch, Course, Department, Teacher
from app.seed.names import teacher_name
from app.services.fees import bulk_upsert_fee_structures

# Six intake years — every course gets a batch for each, so the roster spans
# a cohort that has already graduated (2020) through one still mid-admission
# (2025).
START_YEARS = (2020, 2021, 2022, 2023, 2024, 2025)

DEPARTMENTS = (
    ("CSE", "Computer Science & Engineering"),
    ("ECE", "Electronics & Communication Engineering"),
    ("MEC", "Mechanical & Civil Engineering"),
    ("COM", "Commerce & Management"),
    ("ARTS", "Arts & Science"),
    ("EDU", "Education"),
)

# (course_code, course_name, level, duration_years, dept_code)
COURSES = (
    # UG — 18
    ("BT-CSE", "B.Tech Computer Science & Engineering", "UG", 4, "CSE"),
    ("BT-IT", "B.Tech Information Technology", "UG", 4, "CSE"),
    ("BT-AIDS", "B.Tech Artificial Intelligence & Data Science", "UG", 4, "CSE"),
    ("BT-CYB", "B.Tech Cyber Security", "UG", 4, "CSE"),
    ("BT-ECE", "B.Tech Electronics & Communication", "UG", 4, "ECE"),
    ("BT-EEE", "B.Tech Electrical & Electronics", "UG", 4, "ECE"),
    ("BT-ETC", "B.Tech Electronics & Telecommunication", "UG", 4, "ECE"),
    ("BT-MEC", "B.Tech Mechanical Engineering", "UG", 4, "MEC"),
    ("BT-CIVIL", "B.Tech Civil Engineering", "UG", 4, "MEC"),
    ("BT-AUTO", "B.Tech Automobile Engineering", "UG", 4, "MEC"),
    ("BCOM-GEN", "B.Com General", "UG", 3, "COM"),
    ("BCOM-CA", "B.Com Computer Applications", "UG", 3, "COM"),
    ("BBA-GEN", "BBA General", "UG", 3, "COM"),
    ("BBA-LOG", "BBA Logistics", "UG", 3, "COM"),
    ("BA-ENG", "BA English Literature", "UG", 3, "ARTS"),
    ("BA-ECO", "BA Economics", "UG", 3, "ARTS"),
    ("BSC-PHY", "B.Sc Physics", "UG", 3, "ARTS"),
    ("BSC-CS", "B.Sc Computer Science", "UG", 3, "ARTS"),
    # PG — 6
    ("MT-CSE", "M.Tech Computer Science", "PG", 2, "CSE"),
    ("MT-VLSI", "M.Tech VLSI Design", "PG", 2, "ECE"),
    ("MCOM-GEN", "M.Com General", "PG", 2, "COM"),
    ("MBA-GEN", "MBA General", "PG", 2, "COM"),
    ("MA-ENG", "MA English", "PG", 2, "ARTS"),
    ("MSC-PHY", "M.Sc Physics", "PG", 2, "ARTS"),
    # B.Ed — 4
    ("BED-GEN", "B.Ed General", "B.Ed", 2, "EDU"),
    ("BED-SCI", "B.Ed Science Education", "B.Ed", 2, "EDU"),
    ("BED-MATH", "B.Ed Mathematics Education", "B.Ed", 2, "EDU"),
    ("BED-ENG", "B.Ed English Education", "B.Ed", 2, "EDU"),
    # NCVERT — 2
    ("NCV-ECCE", "NCVERT Early Childhood Care & Education", "NCVERT", 2, "EDU"),
    ("NCV-VOC", "NCVERT Vocational Teacher Training", "NCVERT", 1, "EDU"),
)

# Base one-time and per-semester amounts by course level. Engineering/science
# courses also carry a lab fee for their first four semesters.
LEVEL_FEES = {
    "UG": {"admission": Decimal("5000"), "tuition": Decimal("20000"), "exam": Decimal("1000")},
    "PG": {"admission": Decimal("8000"), "tuition": Decimal("30000"), "exam": Decimal("1500")},
    "B.Ed": {"admission": Decimal("4000"), "tuition": Decimal("15000"), "exam": Decimal("1000")},
    "NCVERT": {"admission": Decimal("3000"), "tuition": Decimal("10000"), "exam": Decimal("800")},
}
DROPOUT_PROCESSING_FEE = Decimal("2000")
LAB_FEE = Decimal("3000")
LAB_DEPTS = {"CSE", "ECE", "MEC"}
LAB_SEMESTER_CEILING = 4
BATCH_OVERRIDE_BUMP = Decimal("5000")


@dataclass
class SeedMasters:
    departments: dict[str, Department] = field(default_factory=dict)
    courses: dict[str, Course] = field(default_factory=dict)
    teachers_by_dept: dict[str, list[Teacher]] = field(default_factory=dict)
    # course_id -> {start_year: batch}, ordered by start_year for readmit targets
    batches_by_course: dict[str, dict[int, AcademicBatch]] = field(default_factory=dict)


def final_semester(course: Course) -> int:
    return course.duration_years * 2


def _derive_batch_fields(course: Course, start_year: int) -> dict:
    """Mirrors `routers/masters.py::_derive_batch_fields` — batch name and end
    year are always server-derived from the course's duration."""
    end_year = start_year + course.duration_years
    return {
        "start_year": start_year,
        "end_year": end_year,
        "batch_name": f"{start_year}-{end_year}",
    }


def seed_departments(db: Session) -> dict[str, Department]:
    depts: dict[str, Department] = {}
    for code, name in DEPARTMENTS:
        row = Department(id=uid(), code=code, name=name)
        db.add(row)
        depts[code] = row
    db.flush()
    return depts


def seed_teachers(db: Session, depts: dict[str, Department], rng: Random) -> dict[str, list[Teacher]]:
    """Three teachers per department — every admission needs a reference
    teacher, so this needs to be wide enough for a real round-robin spread."""
    by_dept: dict[str, list[Teacher]] = {}
    seen_names: set[str] = set()
    for code, dept in depts.items():
        teachers = []
        for _ in range(3):
            name = teacher_name(rng)
            while name in seen_names:
                name = teacher_name(rng)
            seen_names.add(name)
            row = Teacher(id=uid(), dept_id=dept.id, name=name, phone=f"9{rng.randint(0, 999_999_999):09d}")
            db.add(row)
            teachers.append(row)
        by_dept[code] = teachers
    db.flush()
    return by_dept


def seed_courses(db: Session, depts: dict[str, Department]) -> dict[str, Course]:
    courses: dict[str, Course] = {}
    for code, name, level, duration, dept_code in COURSES:
        row = Course(
            id=uid(),
            dept_id=depts[dept_code].id,
            code=code,
            name=name,
            level=level,
            duration_years=duration,
        )
        db.add(row)
        courses[code] = row
    db.flush()
    return courses


def seed_batches(db: Session, courses: dict[str, Course]) -> dict[str, dict[int, AcademicBatch]]:
    by_course: dict[str, dict[int, AcademicBatch]] = {}
    for course in courses.values():
        year_map: dict[int, AcademicBatch] = {}
        for start_year in START_YEARS:
            row = AcademicBatch(id=uid(), course_id=course.id, **_derive_batch_fields(course, start_year))
            db.add(row)
            year_map[start_year] = row
        by_course[course.id] = year_map
    db.flush()
    return by_course


def seed_fee_structures(
    db: Session,
    courses: dict[str, Course],
    batches_by_course: dict[str, dict[int, AcademicBatch]],
    rng: Random,
) -> None:
    """One-time admission/dropout fees plus a full per-semester tuition (+lab,
    +exam) ladder for every course, with a batch-specific tuition override on
    roughly a third of batches so `resolve_fee_structure`'s override-beats-
    default rule gets exercised across the dataset, not just in one fixture."""
    items: list[dict] = []
    for code, _name, level, duration, dept_code in COURSES:
        course = courses[code]
        fees = LEVEL_FEES[level]
        last_sem = duration * 2

        items.append({
            "course_id": course.id, "applicable_batch_id": None,
            "semester_number": None, "fee_type": "admission", "amount": fees["admission"],
        })
        items.append({
            "course_id": course.id, "applicable_batch_id": None,
            "semester_number": None, "fee_type": "dropout_processing", "amount": DROPOUT_PROCESSING_FEE,
        })
        for sem in range(1, last_sem + 1):
            items.append({
                "course_id": course.id, "applicable_batch_id": None,
                "semester_number": sem, "fee_type": "tuition", "amount": fees["tuition"],
            })
            items.append({
                "course_id": course.id, "applicable_batch_id": None,
                "semester_number": sem, "fee_type": "exam", "amount": fees["exam"],
            })
            if dept_code in LAB_DEPTS and sem <= LAB_SEMESTER_CEILING:
                items.append({
                    "course_id": course.id, "applicable_batch_id": None,
                    "semester_number": sem, "fee_type": "lab", "amount": LAB_FEE,
                })

        for start_year, batch in batches_by_course[course.id].items():
            if rng.random() < 0.3:
                items.append({
                    "course_id": course.id, "applicable_batch_id": batch.id,
                    "semester_number": 1, "fee_type": "tuition",
                    "amount": fees["tuition"] + BATCH_OVERRIDE_BUMP,
                })

    bulk_upsert_fee_structures(db, items)
    db.flush()


def seed_all_masters(db: Session, rng: Random) -> SeedMasters:
    depts = seed_departments(db)
    teachers_by_dept = seed_teachers(db, depts, rng)
    courses = seed_courses(db, depts)
    batches_by_course = seed_batches(db, courses)
    seed_fee_structures(db, courses, batches_by_course, rng)
    return SeedMasters(
        departments=depts,
        courses=courses,
        teachers_by_dept=teachers_by_dept,
        batches_by_course=batches_by_course,
    )
