from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.v1.web.audit import get_attendance_sessions
from app.models.academic import Section, Subject
from app.models.attendance import AttendanceStatus, AttendanceSession, SessionMode, SessionStatus
from app.models.user import RoleAssignment, RoleEnum, ScopeTypeEnum, User


def admin_user():
    return User(
        id=1,
        email="admin@example.edu",
        hashed_password="unused",
        full_name="Admin",
        role_assignments=[RoleAssignment(
            user_id=1,
            role=RoleEnum.ADMIN,
            scope_type=ScopeTypeEnum.UNIVERSITY,
            scope_id=None,
        )],
    )


class QueryResult:
    def __init__(self, *, one=None, all=None):
        self._one = one
        self._all = all or []

    def one(self):
        return self._one

    def all(self):
        return self._all


def sample_session_row():
    session = AttendanceSession(
        id=17,
        session_uuid="session-17",
        course_offering_id=23,
        teacher_id=5,
        date=date(2026, 11, 21),
        duration_periods=1,
        mode=SessionMode.MANUAL,
        status=SessionStatus.SUBMITTED,
        created_at=datetime(2026, 11, 21, 9, 0),
    )
    teacher = User(
        id=5,
        email="teacher@example.edu",
        hashed_password="unused",
        full_name="Teacher Example",
    )
    subject = Subject(id=31, course_code="CS101", name="Computer Science")
    section = Section(id=41, name="A", batch_id=1, term_id=1)
    return session, teacher, subject, section, None


@pytest.mark.anyio
async def test_session_page_aggregates_counts_without_per_session_queries():
    db = SimpleNamespace(
        exec=AsyncMock(
            side_effect=[
                QueryResult(one=1),
                QueryResult(all=[sample_session_row()]),
                QueryResult(all=[(17, 20, 15, 4, 1)]),
                QueryResult(one=(2, 30, 21)),
            ]
        )
    )

    response = await get_attendance_sessions(
        page=1,
        size=50,
        target_date=None,
        teacher_id=None,
        course_offering_id=None,
        search=None,
        admin_id=1,
        current_user=admin_user(),
        db=db,
    )

    assert db.exec.await_count == 4
    assert response.total == 1
    assert len(response.items) == 1
    item = response.items[0]
    assert (item.total_students, item.present_count, item.absent_count, item.leave_count) == (20, 15, 4, 1)
    assert item.attendance_percentage == 75.0
    assert response.summary_today == {
        "sessions_today": 2,
        "students_marked_today": 30,
        "present_today": 21,
        "overall_percentage_today": 70.0,
    }


@pytest.mark.anyio
async def test_empty_session_page_skips_page_aggregate_and_keeps_zero_summary():
    db = SimpleNamespace(
        exec=AsyncMock(
            side_effect=[
                QueryResult(one=0),
                QueryResult(all=[]),
                QueryResult(one=(0, 0, 0)),
            ]
        )
    )

    response = await get_attendance_sessions(
        page=1,
        size=50,
        target_date=None,
        teacher_id=None,
        course_offering_id=None,
        search=None,
        admin_id=1,
        current_user=admin_user(),
        db=db,
    )

    assert db.exec.await_count == 3
    assert response.items == []
    assert response.total == 0
    assert response.summary_today == {
        "sessions_today": 0,
        "students_marked_today": 0,
        "present_today": 0,
        "overall_percentage_today": 0.0,
    }
