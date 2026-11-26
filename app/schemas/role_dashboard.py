from datetime import date, datetime
from typing import List, Optional

from pydantic import BaseModel, ConfigDict


class AcademicScopeSummaryResponse(BaseModel):
    scope_label: str
    active_students: int
    faculty_count: int
    course_offerings: int
    sessions_today: int
    pending_corrections: int
    pending_leaves: int


class AtRiskStudentResponse(BaseModel):
    student_id: int
    full_name: str
    roll_number: str
    course_offering_id: int
    course_code: str
    course_name: str
    section_name: str
    total_held: int
    total_attended: int
    attendance_percentage: float


class PaginatedAtRiskStudentsResponse(BaseModel):
    items: List[AtRiskStudentResponse]
    total: int
    page: int
    size: int
    threshold: float


class LeaveQueueItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    student_id: int
    student_name: str
    roll_number: Optional[str] = None
    leave_type: str
    start_date: date
    end_date: date
    reason: str
    document_url: str
    status: str
    applied_on: datetime


class PaginatedLeaveQueueResponse(BaseModel):
    items: List[LeaveQueueItemResponse]
    total: int
    page: int
    size: int
