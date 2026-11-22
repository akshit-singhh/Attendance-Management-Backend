from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel import select, func
from sqlalchemy import case
from typing import List, Optional, Dict

from app.core.database import get_session
from app.api.deps import require_student
from app.models.academic import CourseOffering, Subject, StudentSubjectMap, AcademicTerm, Batch
from app.models.attendance import AttendanceRecord, AttendanceSession, SessionStatus, AttendanceStatus
from app.models.user import User, StudentProfile

router = APIRouter()

# --- REQUEST / RESPONSE SCHEMAS (imported from app.schemas.student) ---
from app.schemas.student import (
    SubjectAttendanceHistory,
    StudentDashboardResponse,
    CalendarClassItem,
    CalendarDayData,
    StudentCalendarResponse,
    StudentClassSessionItem,
    StudentSubjectHistoryResponse,
)

# --- ENDPOINTS ---

@router.get("/dashboard", response_model=StudentDashboardResponse, tags=["Mobile Student API"])
async def get_student_dashboard(
    term_id: Optional[int] = Query(default=None),
    semester_id: Optional[int] = Query(default=None),
    student_id: int = Depends(require_student),
    db: AsyncSession = Depends(get_session)
):
    """Fetches the aggregated attendance breakdown applying the v0.2 calculation rules."""
    target_id = semester_id or term_id
    if not target_id:
        active = (await db.exec(select(AcademicTerm).where(AcademicTerm.is_active == True))).first()
        target_id = active.id if active else 1

    term = await db.get(AcademicTerm, target_id)
    if not term:
        raise HTTPException(status_code=404, detail="Semester not found")

    # Advanced SQL Aggregation: Enforce duration weighting and exclude "class not held" sessions
    statement = (
        select(
            Subject.name.label("subject_name"),
            Subject.course_code,
            Subject.requires_attendance.label("requires_attendance"),
            User.full_name.label("teacher_name"),
            StudentSubjectMap.lab_group.label("lab_group"),
            # Total periods held (Weighting the duration)
            func.sum(
                case(
                    (
                        (AttendanceSession.is_held == True) & 
                        (AttendanceSession.status == SessionStatus.SUBMITTED), 
                        AttendanceSession.duration_periods
                    ),
                    else_=0
                )
            ).label("periods_held"),
            # Total periods attended (Weighting the duration if PRESENT)
            func.sum(
                case(
                    (
                        (AttendanceSession.is_held == True) & 
                        (AttendanceSession.status == SessionStatus.SUBMITTED) & 
                        (AttendanceRecord.status == AttendanceStatus.PRESENT), 
                        AttendanceSession.duration_periods
                    ),
                    else_=0
                )
            ).label("periods_attended")
        )
        .select_from(CourseOffering)
        .join(Subject, CourseOffering.subject_id == Subject.id)
        .join(User, CourseOffering.teacher_id == User.id) # The Teacher
        .join(StudentSubjectMap, StudentSubjectMap.course_offering_id == CourseOffering.id)
        # Outer joins ensure we still return subjects even if 0 classes have been held so far
        .outerjoin(
            AttendanceSession, 
            AttendanceSession.course_offering_id == CourseOffering.id
        )
        .outerjoin(
            AttendanceRecord, 
            (AttendanceRecord.session_id == AttendanceSession.id) & 
            (AttendanceRecord.student_id == student_id)
        )
        .where(StudentSubjectMap.student_id == student_id)
        .where(CourseOffering.term_id == target_id)
        .group_by(Subject.name, Subject.course_code, Subject.requires_attendance, User.full_name, StudentSubjectMap.lab_group)
    )
    
    results = await db.exec(statement)
    
    subjects_history = []
    total_held = 0
    total_attended = 0
    highest_score = 0.0
    highest_subject = "N/A"
    critical_subjects = 0

    # V1 Proposed Minimum Threshold
    WARNING_THRESHOLD = 75.0

    for row in results:
        # Handle SQLAlchemy returning None for sums when no sessions exist yet
        periods_held = int(row.periods_held) if row.periods_held else 0
        periods_attended = int(row.periods_attended) if row.periods_attended else 0
        requires_att = getattr(row, "requires_attendance", True)
        if requires_att is None:
            requires_att = True
        
        if requires_att:
            total_held += periods_held
            total_attended += periods_attended
            
            if periods_held > 0:
                percentage = (periods_attended / periods_held * 100)
                if percentage >= 85:
                    standing = "Excellent"
                elif percentage >= WARNING_THRESHOLD:
                    standing = "Good Standing"
                else:
                    standing = "Low Attendance"
                    critical_subjects += 1
                if percentage >= highest_score:
                    highest_score = percentage
                    highest_subject = f"{row.subject_name} ({percentage:.1f}%)"
            else:
                percentage = 0.0
                standing = "Not Started"
        else:
            percentage = 0.0
            standing = "No Attendance Required"

        subjects_history.append(
            SubjectAttendanceHistory(
                subject_name=row.subject_name,
                course_code=row.course_code,
                teacher_name=row.teacher_name,
                periods_held=periods_held,
                periods_attended=periods_attended,
                percentage=round(percentage, 1),
                standing=standing,
                lab_group=row.lab_group,
                requires_attendance=requires_att
            )
        )

    overall_percentage = (total_attended / total_held * 100) if total_held > 0 else 0.0
    risk_level = f"{critical_subjects} Critical" if critical_subjects > 0 else "Safe"

    # Compute batch progression semester (e.g. "Semester 5 (2026-27 Odd)")
    current_sem_label = term.name
    student_profile = (await db.exec(select(StudentProfile).where(StudentProfile.user_id == student_id))).first()
    if student_profile and student_profile.batch_id:
        batch = await db.get(Batch, student_profile.batch_id)
        if batch and batch.start_year and term.start_date:
            term_year = term.start_date.year
            is_odd = "odd" in term.name.lower() or term.start_date.month >= 6
            diff = term_year - batch.start_year
            if diff >= 0:
                sem_num = (diff * 2 + 1) if is_odd else max(2, (diff - 1) * 2 + 2)
                current_sem_label = f"Semester {sem_num} ({term.name})"

    return StudentDashboardResponse(
        current_semester=current_sem_label,
        overall_percentage=round(overall_percentage, 1),
        highest_score_subject=highest_subject,
        risk_level=risk_level,
        subjects=subjects_history
    )

import calendar as py_calendar
from datetime import date as dt_date, datetime as dt_datetime
from app.models.academic import TimetableEntry, DayOfWeek


@router.get("/calendar", response_model=StudentCalendarResponse, tags=["Mobile Student API"])
async def get_student_calendar(
    month: Optional[str] = Query(default=None),
    student_id: int = Depends(require_student),
    db: AsyncSession = Depends(get_session)
):
    """
    Returns daily class schedule and attendance breakdown for the student for a given month.
    Accurately maps classes to the official timetable and marks attended/missed/scheduled.
    """
    today = dt_date.today()
    target_year = today.year
    target_month = today.month

    if month:
        try:
            parts = month.strip().split("-")
            target_year = int(parts[0])
            target_month = int(parts[1])
        except Exception:
            pass

    max_days = py_calendar.monthrange(target_year, target_month)[1]
    start_of_month = dt_date(target_year, target_month, 1)
    end_of_month = dt_date(target_year, target_month, max_days)
    month_label = start_of_month.strftime("%B %Y")
    month_key = f"{target_year:04d}-{target_month:02d}"

    day_map = {
        0: DayOfWeek.MON,
        1: DayOfWeek.TUE,
        2: DayOfWeek.WED,
        3: DayOfWeek.THU,
        4: DayOfWeek.FRI,
        5: DayOfWeek.SAT,
        6: DayOfWeek.SUN,
    }
    dow_names = {0: "Mon", 1: "Tue", 2: "Wed", 3: "Thu", 4: "Fri", 5: "Sat", 6: "Sun"}

    # Fetch student timetable slots
    tt_stmt = (
        select(TimetableEntry, CourseOffering, Subject, User.full_name.label("teacher_name"))
        .join(CourseOffering, TimetableEntry.course_offering_id == CourseOffering.id)
        .join(Subject, CourseOffering.subject_id == Subject.id)
        .outerjoin(User, CourseOffering.teacher_id == User.id)
        .join(StudentSubjectMap, StudentSubjectMap.course_offering_id == CourseOffering.id)
        .where(StudentSubjectMap.student_id == student_id)
        .order_by(TimetableEntry.start_time)
    )
    tt_results = (await db.exec(tt_stmt)).all()
    day_slots_map: Dict[DayOfWeek, list] = {}
    for row in tt_results:
        dow = row[0].day_of_week
        day_slots_map.setdefault(dow, []).append(row)

    # Fetch attendance records for this month
    rec_stmt = (
        select(AttendanceRecord)
        .where(
            AttendanceRecord.student_id == student_id,
            AttendanceRecord.date >= start_of_month,
            AttendanceRecord.date <= end_of_month
        )
    )
    records = (await db.exec(rec_stmt)).all()
    rec_map = {(r.date, r.course_offering_id): r.status for r in records}

    # Fetch postponed sessions (is_held == False) for courses enrolled by this student
    postponed_stmt = (
        select(AttendanceSession)
        .join(StudentSubjectMap, StudentSubjectMap.course_offering_id == AttendanceSession.course_offering_id)
        .where(
            StudentSubjectMap.student_id == student_id,
            AttendanceSession.date >= start_of_month,
            AttendanceSession.date <= end_of_month,
            AttendanceSession.is_held == False
        )
    )
    postponed_sessions = (await db.exec(postponed_stmt)).all()
    postponed_map = {(s.date, s.course_offering_id): (s.reason_not_held or "Class Postponed") for s in postponed_sessions}

    # Enrolled offerings map: course_offering_id -> (Subject, teacher_name)
    offering_info_stmt = (
        select(CourseOffering.id, Subject, User.full_name.label("teacher_name"))
        .join(Subject, CourseOffering.subject_id == Subject.id)
        .outerjoin(User, CourseOffering.teacher_id == User.id)
        .join(StudentSubjectMap, StudentSubjectMap.course_offering_id == CourseOffering.id)
        .where(StudentSubjectMap.student_id == student_id)
    )
    offering_info_rows = (await db.exec(offering_info_stmt)).all()
    offering_info_map = {row[0]: (row[1], row[2] or "Faculty") for row in offering_info_rows}

    days_dict: Dict[str, CalendarDayData] = {}
    month_attended = 0
    month_missed = 0

    for day_num in range(1, max_days + 1):
        cur_date = dt_date(target_year, target_month, day_num)
        dow = day_map.get(cur_date.weekday())
        day_tt = day_slots_map.get(dow, [])
        day_classes: List[CalendarClassItem] = []
        has_present = False
        has_absent = False
        scheduled_offering_ids = set()

        for tt, off, subj, teacher_name in day_tt:
            scheduled_offering_ids.add(off.id)
            rec_status = rec_map.get((cur_date, off.id))
            if rec_status is not None:
                st_val = rec_status.value if hasattr(rec_status, "value") else str(rec_status)
                if st_val == "PRESENT":
                    has_present = True
                    month_attended += 1
                elif st_val == "ABSENT":
                    has_absent = True
                    month_missed += 1
                status_str = st_val
            elif (cur_date, off.id) in postponed_map:
                status_str = "POSTPONED"
            else:
                if cur_date > today:
                    status_str = "SCHEDULED"
                else:
                    status_str = "NOT_MARKED"

            day_classes.append(
                CalendarClassItem(
                    course_offering_id=off.id,
                    subject_code=subj.course_code,
                    subject_name=subj.name,
                    teacher_name=teacher_name or "Faculty",
                    room=postponed_map.get((cur_date, off.id), tt.room or "TBA") if status_str == "POSTPONED" else (tt.room or "TBA"),
                    start_time=str(tt.start_time),
                    end_time=str(tt.end_time),
                    status=status_str,
                    batch_label=tt.batch_label,
                )
            )

        # Append make-up / extra classes held on this date (conducted outside regular timetable slot)
        day_records = [r for r in records if r.date == cur_date and r.course_offering_id not in scheduled_offering_ids]
        for r in day_records:
            off_info = offering_info_map.get(r.course_offering_id)
            if off_info:
                subj, t_name = off_info
                st_val = r.status.value if hasattr(r.status, "value") else str(r.status)
                if st_val == "PRESENT":
                    has_present = True
                    month_attended += 1
                elif st_val == "ABSENT":
                    has_absent = True
                    month_missed += 1

                day_classes.append(
                    CalendarClassItem(
                        course_offering_id=r.course_offering_id,
                        subject_code=subj.course_code,
                        subject_name=subj.name,
                        teacher_name=t_name,
                        room="Make-up Class",
                        start_time="Extra Class",
                        end_time="",
                        status=st_val,
                        batch_label="Make-up",
                    )
                )

        # Append unscheduled postponed sessions if any
        unscheduled_postponed = [
            (off_id, reason) for (p_date, off_id), reason in postponed_map.items()
            if p_date == cur_date and off_id not in scheduled_offering_ids
        ]
        for off_id, reason in unscheduled_postponed:
            off_info = offering_info_map.get(off_id)
            if off_info:
                subj, t_name = off_info
                is_cancelled = "cancel" in reason.lower()
                status_str = "CANCELLED" if is_cancelled else "POSTPONED"
                start_label = "Cancelled" if is_cancelled else "Postponed"
                day_classes.append(
                    CalendarClassItem(
                        course_offering_id=off_id,
                        subject_code=subj.course_code,
                        subject_name=subj.name,
                        teacher_name=t_name,
                        room=reason,
                        start_time=start_label,
                        end_time="",
                        status=status_str,
                        batch_label=None,
                    )
                )

        dot_status: Optional[str] = None
        if day_classes:
            if has_absent and has_present:
                dot_status = "MIXED"
            elif has_absent:
                dot_status = "ABSENT"
            elif has_present:
                dot_status = "PRESENT"
            elif any(c.status == "POSTPONED" for c in day_classes):
                dot_status = "POSTPONED"

        date_key = cur_date.isoformat()
        days_dict[date_key] = CalendarDayData(
            date=date_key,
            day_name=dow_names.get(cur_date.weekday(), "Mon"),
            day_number=day_num,
            has_classes=len(day_classes) > 0,
            dot_status=dot_status,
            classes=day_classes,
        )

    return StudentCalendarResponse(
        month=month_key,
        month_label=month_label,
        total_attended=month_attended,
        total_missed=month_missed,
        days=days_dict,
    )


@router.get("/subject/{course_code}/history", response_model=StudentSubjectHistoryResponse, tags=["Mobile Student API"])
async def get_student_subject_history(
    course_code: str,
    student_id: int = Depends(require_student),
    db: AsyncSession = Depends(get_session)
):
    """
    Returns complete chronological attendance history of all sessions conducted for a subject.
    Allows students to see every single class session, whether attended or missed, with time and room details.
    """
    stmt = (
        select(CourseOffering, Subject, User.full_name.label("teacher_name"), StudentSubjectMap.lab_group)
        .join(Subject, CourseOffering.subject_id == Subject.id)
        .join(User, CourseOffering.teacher_id == User.id)
        .join(StudentSubjectMap, StudentSubjectMap.course_offering_id == CourseOffering.id)
        .where(StudentSubjectMap.student_id == student_id)
        .where(func.lower(Subject.course_code) == course_code.strip().lower())
    )
    res = (await db.exec(stmt)).all()
    if not res:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Subject '{course_code}' not found or student is not enrolled."
        )

    primary_offering, primary_subj, primary_teacher, lab_group = res[0]
    offering_ids = [r[0].id for r in res]

    tt_entries = (await db.exec(
        select(TimetableEntry).where(TimetableEntry.course_offering_id.in_(offering_ids))
    )).all()
    tt_by_dow = {e.day_of_week: e for e in tt_entries}

    sess_stmt = (
        select(AttendanceSession, User.full_name.label("session_teacher"))
        .outerjoin(User, AttendanceSession.teacher_id == User.id)
        .where(AttendanceSession.course_offering_id.in_(offering_ids))
        .where(AttendanceSession.status == SessionStatus.SUBMITTED)
        .order_by(AttendanceSession.date.desc(), AttendanceSession.id.desc())
    )
    sessions_res = (await db.exec(sess_stmt)).all()

    session_ids = [s[0].id for s in sessions_res]
    rec_by_session = {}
    if session_ids:
        rec_stmt = (
            select(AttendanceRecord).where(
                AttendanceRecord.session_id.in_(session_ids),
                AttendanceRecord.student_id == student_id
            )
        )
        records = (await db.exec(rec_stmt)).all()
        rec_by_session = {r.session_id: r for r in records}

    day_dow_map = {
        0: DayOfWeek.MON, 1: DayOfWeek.TUE, 2: DayOfWeek.WED,
        3: DayOfWeek.THU, 4: DayOfWeek.FRI, 5: DayOfWeek.SAT, 6: DayOfWeek.SUN
    }

    total_held = 0
    total_attended = 0
    sessions_list: List[StudentClassSessionItem] = []

    for s, s_teacher in sessions_res:
        dur = s.duration_periods or 1
        rec = rec_by_session.get(s.id)

        if not s.is_held:
            st = "CANCELLED" if "cancel" in (s.reason_not_held or "").lower() else "POSTPONED"
        elif rec is not None:
            st = rec.status.value if hasattr(rec.status, "value") else str(rec.status)
        else:
            st = "ABSENT"

        if s.is_held:
            total_held += dur
            if st == "PRESENT":
                total_attended += dur

        dt = s.date
        dow = day_dow_map.get(dt.weekday())
        tt = tt_by_dow.get(dow)
        time_disp = None
        room = None
        if tt:
            start_str = tt.start_time.strftime("%I:%M %p") if hasattr(tt.start_time, "strftime") else str(tt.start_time)
            end_str = tt.end_time.strftime("%I:%M %p") if hasattr(tt.end_time, "strftime") else str(tt.end_time)
            time_disp = f"{start_str} - {end_str}"
            room = tt.room

        sessions_list.append(
            StudentClassSessionItem(
                session_id=s.id,
                date=dt.isoformat(),
                day_name=dt.strftime("%A"),
                formatted_date=dt.strftime("%d %b %Y"),
                status=st,
                duration_periods=dur,
                batch_label=s.batch_label,
                teacher_name=s_teacher or primary_teacher,
                room=room or "Classroom",
                time_display=time_disp or (f"{dur} Period" + ("s" if dur > 1 else "")),
                is_held=s.is_held,
                reason_not_held=s.reason_not_held
            )
        )

    requires_att = getattr(primary_subj, "requires_attendance", True)
    if requires_att is None:
        requires_att = True

    pct = round((total_attended / total_held * 100.0), 1) if total_held > 0 else 0.0
    standing = "Not Started"
    if not requires_att:
        standing = "No Attendance Required"
    elif total_held > 0:
        if pct >= 85:
            standing = "Excellent"
        elif pct >= 75.0:
            standing = "Good Standing"
        else:
            standing = "Low Attendance"

    return StudentSubjectHistoryResponse(
        course_code=primary_subj.course_code,
        subject_name=primary_subj.name,
        teacher_name=primary_teacher,
        lab_group=lab_group,
        periods_held=total_held,
        periods_attended=total_attended,
        percentage=pct,
        standing=standing,
        requires_attendance=requires_att,
        sessions=sessions_list
    )

