import logging
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks, Query
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel import select
from sqlalchemy import func

from app.core.academic_scope import leave_scope_predicate
from app.core.database import get_session
from app.api.deps import get_current_user, require_coordinator
from app.models.user import User, RoleEnum, StudentProfile
from app.models.attendance import (
    LeaveRequest,
    LeaveStatus,
    AttendanceRecord,
    AttendanceAuditLog,
    AttendanceStatus
)
from app.api.v1.notifications import notify_users
from app.schemas.role_dashboard import LeaveQueueItemResponse, PaginatedLeaveQueueResponse

logger = logging.getLogger("attendance.notifications")

router = APIRouter()


@router.get("", response_model=PaginatedLeaveQueueResponse, tags=["HOD/Coordinator - Leaves Queue"])
async def list_leave_requests(
    status_filter: str = Query(default="PENDING", alias="status", pattern="^(PENDING|APPROVED|REJECTED|ALL)$"),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=25, ge=1, le=100),
    _coordinator_id: int = Depends(require_coordinator),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
):
    """List leave applications for students in the reviewer's academic scope."""
    stmt = (
        select(LeaveRequest, User.full_name, StudentProfile.roll_number)
        .join(User, User.id == LeaveRequest.student_id)
        .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
    )
    count_stmt = select(func.count(LeaveRequest.id))
    scope = leave_scope_predicate(current_user)
    if scope is not None:
        stmt = stmt.where(scope)
        count_stmt = count_stmt.where(scope)
    normalized_status = status_filter.upper()
    if normalized_status != "ALL":
        stmt = stmt.where(LeaveRequest.status == LeaveStatus(normalized_status))
        count_stmt = count_stmt.where(LeaveRequest.status == LeaveStatus(normalized_status))

    total = int((await db.exec(count_stmt)).one() or 0)
    rows = (await db.exec(
        stmt.order_by(LeaveRequest.applied_on.desc())
        .offset((page - 1) * size)
        .limit(size)
    )).all()
    items = []
    for leave, student_name, roll_number in rows:
        items.append(LeaveQueueItemResponse(
            id=leave.id,
            student_id=leave.student_id,
            student_name=student_name or "Student",
            roll_number=roll_number,
            leave_type=getattr(leave.leave_type, "value", str(leave.leave_type)),
            start_date=leave.start_date,
            end_date=leave.end_date,
            reason=leave.reason,
            document_url=leave.document_url,
            status=getattr(leave.status, "value", str(leave.status)),
            applied_on=leave.applied_on,
        ))
    return PaginatedLeaveQueueResponse(items=items, total=total, page=page, size=size)


async def _ensure_leave_in_scope(leave_id: int, user: User, db: AsyncSession) -> LeaveRequest:
    scope = leave_scope_predicate(user)
    stmt = select(LeaveRequest).where(LeaveRequest.id == leave_id)
    if scope is not None:
        stmt = stmt.where(scope)
    leave = (await db.exec(stmt)).first()
    if not leave:
        raise HTTPException(status_code=404, detail="Leave request not found in your academic scope.")
    return leave

@router.post("/{leave_id}/approve", status_code=status.HTTP_200_OK, tags=["HOD - Leaves Queue"])
async def approve_leave_transaction(
    leave_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session)
):
    """Massive database transaction to approve a leave, rewrite history, and log audits."""
    
    # 1. Authorize any valid assigned review role, independent of assignment order.
    user_roles = {assignment.role for assignment in current_user.role_assignments}
    if not (user_roles & {RoleEnum.COORDINATOR, RoleEnum.HOD, RoleEnum.ADMIN}):
        raise HTTPException(status_code=403, detail="Not authorized to approve leaves.")
        
    # 2. Lock the Request
    leave = await _ensure_leave_in_scope(leave_id, current_user, db)
    if not leave or leave.status != LeaveStatus.PENDING:
        raise HTTPException(status_code=404, detail="Pending leave request not found.")
        
    # 3. Update Request Status
    leave.status = LeaveStatus.APPROVED
    leave.reviewed_by_id = current_user.id
    db.add(leave)
    
    # 4. Fetch Historical Absences
    absences_stmt = select(AttendanceRecord).where(
        (AttendanceRecord.student_id == leave.student_id) &
        (AttendanceRecord.date >= leave.start_date) &
        (AttendanceRecord.date <= leave.end_date) &
        (AttendanceRecord.status == AttendanceStatus.ABSENT)
    )
    absences = (await db.exec(absences_stmt)).all()
    
    # 5. The Audit Loop
    for record in absences:
        audit_log = AttendanceAuditLog(
            attendance_record_id=record.id,
            changed_by_id=current_user.id,
            previous_status=record.status,
            new_status=AttendanceStatus.LEAVE,
            reason=f"Approved Medical Leave Request #{leave.id}"
        )
        db.add(audit_log)
        
        record.status = AttendanceStatus.LEAVE
        record.is_overridden = True
        db.add(record)
        
    # 6. Commit the entire transaction atomically
    await db.commit()
    
    # 7. Notify student of approval
    try:
        start_str = leave.start_date.strftime("%d %b %Y") if hasattr(leave.start_date, "strftime") else str(leave.start_date)
        end_str = leave.end_date.strftime("%d %b %Y") if hasattr(leave.end_date, "strftime") else str(leave.end_date)
        await notify_users(
            db=db,
            background_tasks=background_tasks,
            sender_id=current_user.id,
            user_ids=[leave.student_id],
            title="Leave Request Approved",
            message=f"Your leave request from {start_str} to {end_str} has been approved.",
            notification_type="LEAVE_UPDATE",
            priority="NORMAL"
        )
    except Exception:
        logger.exception("Failed to dispatch leave approval notification")
    
    return {
        "status": "success", 
        "message": f"Leave approved. {len(absences)} absence(s) automatically converted to leave.",
        "records_updated": len(absences)
    }


@router.post("/{leave_id}/reject", status_code=status.HTTP_200_OK, tags=["HOD - Leaves Queue"])
async def reject_leave_transaction(
    leave_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session)
):
    """Reject a pending leave request and notify student."""
    user_roles = {assignment.role for assignment in current_user.role_assignments}
    if not (user_roles & {RoleEnum.COORDINATOR, RoleEnum.HOD, RoleEnum.ADMIN}):
        raise HTTPException(status_code=403, detail="Not authorized to reject leaves.")

    leave = await _ensure_leave_in_scope(leave_id, current_user, db)
    if not leave or leave.status != LeaveStatus.PENDING:
        raise HTTPException(status_code=404, detail="Pending leave request not found.")

    leave.status = LeaveStatus.REJECTED
    leave.reviewed_by_id = current_user.id
    db.add(leave)
    await db.commit()

    try:
        start_str = leave.start_date.strftime("%d %b %Y") if hasattr(leave.start_date, "strftime") else str(leave.start_date)
        end_str = leave.end_date.strftime("%d %b %Y") if hasattr(leave.end_date, "strftime") else str(leave.end_date)
        await notify_users(
            db=db,
            background_tasks=background_tasks,
            sender_id=current_user.id,
            user_ids=[leave.student_id],
            title="Leave Request Rejected",
            message=f"Your leave request from {start_str} to {end_str} has been rejected.",
            notification_type="LEAVE_UPDATE",
            priority="NORMAL"
        )
    except Exception:
        logger.exception("Failed to dispatch leave rejection notification")

    return {
        "status": "success",
        "message": "Leave request rejected."
    }
