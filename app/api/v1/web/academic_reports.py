from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import Numeric, case, cast, func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.deps import get_current_user, require_coordinator
from app.core.academic_scope import (
    leave_scope_predicate,
    offering_scope_predicate,
    section_scope_predicate,
)
from app.core.database import get_session
from app.models.academic import (
    CourseOffering,
    Section,
    StudentSubjectMap,
    Subject,
)
from app.models.attendance import (
    AttendanceRecord,
    AttendanceSession,
    AttendanceStatus,
    CorrectionRequest,
    CorrectionStatus,
    LeaveRequest,
    LeaveStatus,
    SessionStatus,
)
from app.models.user import RoleEnum, StudentProfile, User
from app.schemas.role_dashboard import (
    AcademicScopeSummaryResponse,
    AtRiskStudentResponse,
    PaginatedAtRiskStudentsResponse,
)

router = APIRouter()


def _scope_label(user: User) -> str:
    roles = sorted({getattr(a.role, "value", str(a.role)) for a in user.role_assignments or []})
    return " / ".join(roles) + " academic scope"


@router.get("/dashboard/summary", response_model=AcademicScopeSummaryResponse)
async def get_academic_scope_summary(
    _coordinator_id: int = Depends(require_coordinator),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
):
    """Return HOD/Coordinator dashboard counts restricted to assigned sections."""
    offering_scope = offering_scope_predicate(current_user)
    section_scope = section_scope_predicate(current_user)
    if offering_scope is None:
        scoped_offerings = select(CourseOffering.id)
    else:
        scoped_offerings = select(CourseOffering.id).where(offering_scope)

    if section_scope is None:
        scoped_sections = select(Section.id)
    else:
        scoped_sections = select(Section.id).where(section_scope)

    students_stmt = (
        select(func.count(func.distinct(StudentSubjectMap.student_id)))
        .join(User, User.id == StudentSubjectMap.student_id)
        .where(
            StudentSubjectMap.course_offering_id.in_(scoped_offerings),
            User.is_active.is_(True),
        )
    )
    faculty_stmt = select(func.count(func.distinct(CourseOffering.teacher_id))).where(
        CourseOffering.id.in_(scoped_offerings), CourseOffering.teacher_id.is_not(None)
    )
    offerings_stmt = select(func.count(CourseOffering.id)).where(
        CourseOffering.id.in_(scoped_offerings)
    )
    sections_stmt = select(func.count(Section.id)).where(Section.id.in_(scoped_sections))
    sessions_stmt = select(func.count(AttendanceSession.id)).where(
        AttendanceSession.course_offering_id.in_(scoped_offerings),
        AttendanceSession.date == date.today(),
        AttendanceSession.is_held.is_(True),
    )
    corrections_stmt = (
        select(func.count(CorrectionRequest.id))
        .join(AttendanceRecord, AttendanceRecord.id == CorrectionRequest.attendance_record_id)
        .where(
            CorrectionRequest.status == CorrectionStatus.PENDING,
            AttendanceRecord.course_offering_id.in_(scoped_offerings),
        )
    )
    leave_scope = leave_scope_predicate(current_user)
    leaves_stmt = select(func.count(LeaveRequest.id)).where(
        LeaveRequest.status == LeaveStatus.PENDING
    )
    if leave_scope is not None:
        leaves_stmt = leaves_stmt.where(leave_scope)

    active_students = int((await db.exec(students_stmt)).one() or 0)
    faculty_count = int((await db.exec(faculty_stmt)).one() or 0)
    course_offerings = int((await db.exec(offerings_stmt)).one() or 0)
    sessions_today = int((await db.exec(sessions_stmt)).one() or 0)
    pending_corrections = int((await db.exec(corrections_stmt)).one() or 0)
    pending_leaves = int((await db.exec(leaves_stmt)).one() or 0)

    return AcademicScopeSummaryResponse(
        scope_label=_scope_label(current_user),
        active_students=active_students,
        faculty_count=faculty_count,
        course_offerings=course_offerings,
        sessions_today=sessions_today,
        pending_corrections=pending_corrections,
        pending_leaves=pending_leaves,
    )


@router.get("/attendance/at-risk", response_model=PaginatedAtRiskStudentsResponse)
async def get_at_risk_students(
    threshold: float = Query(default=75.0, gt=0, le=100),
    term_id: Optional[int] = Query(default=None, gt=0),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=25, ge=1, le=100),
    _coordinator_id: int = Depends(require_coordinator),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
):
    """List scoped students below the attendance threshold, weighted by held periods."""
    offering_scope = offering_scope_predicate(current_user)
    scoped_offerings = select(CourseOffering.id)
    if offering_scope is not None:
        scoped_offerings = scoped_offerings.where(offering_scope)
    if term_id is not None:
        scoped_offerings = scoped_offerings.where(CourseOffering.term_id == term_id)

    held_by_offering = (
        select(
            AttendanceSession.course_offering_id.label("offering_id"),
            func.sum(func.coalesce(AttendanceSession.duration_periods, 1)).label("total_held"),
        )
        .where(
            AttendanceSession.course_offering_id.in_(scoped_offerings),
            AttendanceSession.is_held.is_(True),
            AttendanceSession.status == SessionStatus.SUBMITTED,
        )
        .group_by(AttendanceSession.course_offering_id)
        .subquery()
    )
    attended_by_student = (
        select(
            AttendanceRecord.course_offering_id.label("offering_id"),
            AttendanceRecord.student_id.label("student_id"),
            func.sum(
                case(
                    (AttendanceRecord.status == AttendanceStatus.PRESENT,
                     func.coalesce(AttendanceSession.duration_periods, 1)),
                    else_=0,
                )
            ).label("total_attended"),
        )
        .join(AttendanceSession, AttendanceSession.id == AttendanceRecord.session_id)
        .where(
            AttendanceRecord.course_offering_id.in_(scoped_offerings),
            AttendanceSession.is_held.is_(True),
            AttendanceSession.status == SessionStatus.SUBMITTED,
        )
        .group_by(AttendanceRecord.course_offering_id, AttendanceRecord.student_id)
        .subquery()
    )

    total_held = func.coalesce(held_by_offering.c.total_held, 0)
    total_attended = func.coalesce(attended_by_student.c.total_attended, 0)
    percentage = func.round(
        cast(total_attended * 100, Numeric(12, 3)) /
        func.nullif(cast(total_held, Numeric(12, 3)), 0),
        1,
    )
    statement = (
        select(
            User.id.label("student_id"),
            User.full_name,
            StudentProfile.roll_number,
            CourseOffering.id.label("course_offering_id"),
            Subject.course_code,
            Subject.name.label("course_name"),
            Section.name.label("section_name"),
            total_held.label("total_held"),
            total_attended.label("total_attended"),
            percentage.label("attendance_percentage"),
        )
        .join(StudentProfile, StudentProfile.user_id == User.id)
        .join(StudentSubjectMap, StudentSubjectMap.student_id == User.id)
        .join(CourseOffering, CourseOffering.id == StudentSubjectMap.course_offering_id)
        .join(Subject, Subject.id == CourseOffering.subject_id)
        .join(Section, Section.id == CourseOffering.section_id)
        .outerjoin(held_by_offering, held_by_offering.c.offering_id == CourseOffering.id)
        .outerjoin(
            attended_by_student,
            (attended_by_student.c.offering_id == CourseOffering.id)
            & (attended_by_student.c.student_id == User.id),
        )
        .where(
            CourseOffering.id.in_(scoped_offerings),
            User.is_active.is_(True),
            total_held > 0,
            percentage < threshold,
        )
        .distinct()
    )
    count_stmt = select(func.count()).select_from(statement.order_by(None).subquery())
    total = int((await db.exec(count_stmt)).one() or 0)
    rows = (await db.exec(
        statement.order_by(percentage.asc(), StudentProfile.roll_number.asc())
        .offset((page - 1) * size)
        .limit(size)
    )).all()
    items = [
        AtRiskStudentResponse(
            student_id=row.student_id,
            full_name=row.full_name,
            roll_number=row.roll_number,
            course_offering_id=row.course_offering_id,
            course_code=row.course_code,
            course_name=row.course_name,
            section_name=row.section_name,
            total_held=int(row.total_held),
            total_attended=int(row.total_attended),
            attendance_percentage=float(row.attendance_percentage),
        )
        for row in rows
    ]
    return PaginatedAtRiskStudentsResponse(
        items=items, total=total, page=page, size=size, threshold=threshold
    )
