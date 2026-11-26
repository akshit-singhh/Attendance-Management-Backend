from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlmodel import select

from app.api.v1.web.leaves import list_leave_requests
from app.api.v1.web.academic_reports import get_academic_scope_summary, get_at_risk_students
from app.core.academic_scope import offering_scope_predicate, section_scope_predicate
from app.models.academic import CourseOffering, Section
from app.models.attendance import LeaveRequest, LeaveStatus, LeaveType
from app.models.user import RoleAssignment, RoleEnum, ScopeTypeEnum, User


class QueryResult:
    def __init__(self, *, one=None, all=None):
        self._one = one
        self._all = all or []

    def one(self):
        return self._one

    def all(self):
        return self._all


def scoped_user(role: RoleEnum, scope_type: ScopeTypeEnum, scope_id: int) -> User:
    return User(
        id=7,
        email="reviewer@example.edu",
        hashed_password="unused",
        full_name="Academic Reviewer",
        role_assignments=[RoleAssignment(
            user_id=7,
            role=role,
            scope_type=scope_type,
            scope_id=scope_id,
        )],
    )


def compile_sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_hod_offering_scope_is_limited_to_department():
    user = scoped_user(RoleEnum.HOD, ScopeTypeEnum.DEPARTMENT, 42)
    sql = compile_sql(select(CourseOffering.id).where(offering_scope_predicate(user)))
    assert "department_id = 42" in sql
    assert "courseoffering.section_id IN" in sql


def test_coordinator_section_scope_does_not_expand_to_other_sections():
    user = scoped_user(RoleEnum.COORDINATOR, ScopeTypeEnum.SECTION, 17)
    sql = compile_sql(select(CourseOffering.id).where(offering_scope_predicate(user)))
    assert "courseoffering.section_id = 17" in sql


def test_unscoped_non_admin_fails_closed():
    user = scoped_user(RoleEnum.COORDINATOR, ScopeTypeEnum.SECTION, 0)
    sql = compile_sql(select(Section.id).where(section_scope_predicate(user)))
    assert "WHERE false" in sql


@pytest.mark.anyio
async def test_leave_queue_returns_student_fields_and_applies_section_scope():
    leave = LeaveRequest(
        id=12,
        student_id=91,
        leave_type=LeaveType.MEDICAL,
        start_date=date(2026, 11, 20),
        end_date=date(2026, 11, 21),
        reason="Medical appointment",
        document_url="/uploads/medical_certificates/12.pdf",
        status=LeaveStatus.PENDING,
        applied_on=datetime(2026, 11, 19, 10, 0),
    )
    db = SimpleNamespace(exec=AsyncMock(side_effect=[
        QueryResult(one=1),
        QueryResult(all=[(leave, "Student One", "235CS001")]),
    ]))

    response = await list_leave_requests(
        status_filter="PENDING",
        page=1,
        size=25,
        _coordinator_id=7,
        current_user=scoped_user(RoleEnum.COORDINATOR, ScopeTypeEnum.SECTION, 17),
        db=db,
    )

    assert response.total == 1
    assert response.items[0].student_name == "Student One"
    assert response.items[0].roll_number == "235CS001"
    assert response.items[0].status == "PENDING"
    count_sql = compile_sql(db.exec.await_args_list[0].args[0])
    assert "courseoffering.section_id = 17" in count_sql


@pytest.mark.anyio
async def test_at_risk_report_is_paginated_and_scoped():
    db = SimpleNamespace(exec=AsyncMock(side_effect=[
        QueryResult(one=1),
        QueryResult(all=[SimpleNamespace(
            student_id=91,
            full_name="Student One",
            roll_number="235CS001",
            course_offering_id=23,
            course_code="CS101",
            course_name="Computer Science",
            section_name="A",
            total_held=12,
            total_attended=7,
            attendance_percentage=58.3,
        )]),
    ]))

    response = await get_at_risk_students(
        threshold=75.0,
        term_id=None,
        page=1,
        size=25,
        _coordinator_id=7,
        current_user=scoped_user(RoleEnum.COORDINATOR, ScopeTypeEnum.SECTION, 17),
        db=db,
    )

    assert response.total == 1
    assert response.items[0].attendance_percentage == 58.3
    assert response.items[0].total_held == 12
    sql = compile_sql(db.exec.await_args_list[1].args[0])
    assert "courseoffering.section_id = 17" in sql


@pytest.mark.anyio
async def test_dashboard_summary_queries_are_limited_to_assigned_section():
    db = SimpleNamespace(exec=AsyncMock(side_effect=[
        QueryResult(one=18), QueryResult(one=3), QueryResult(one=4),
        QueryResult(one=2), QueryResult(one=1), QueryResult(one=5),
    ]))

    response = await get_academic_scope_summary(
        _coordinator_id=7,
        current_user=scoped_user(RoleEnum.COORDINATOR, ScopeTypeEnum.SECTION, 17),
        db=db,
    )

    assert response.active_students == 18
    assert response.course_offerings == 4
    assert response.pending_leaves == 5
    assert db.exec.await_count == 6
    assert all(" = 17" in compile_sql(call.args[0]) for call in db.exec.await_args_list)
