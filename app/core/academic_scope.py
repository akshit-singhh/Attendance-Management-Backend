"""SQL scope predicates for HOD and Coordinator academic access."""

from sqlalchemy import false, or_
from sqlmodel import select

from app.models.academic import AcademicTerm, Batch, CourseOffering, Programme, Section, StudentSubjectMap
from app.models.attendance import LeaveRequest
from app.models.user import RoleEnum, ScopeTypeEnum, StudentProfile, User


def _value(value) -> str:
    return str(getattr(value, "value", value)).upper()


def section_scope_predicate(user: User, section_column=Section.id):
    """Return a SQL predicate limiting section data to the user's role assignments.

    HOD assignments scope to a department. Coordinator assignments support the
    configured PROGRAM or SECTION scopes. Admin remains university-wide.
    """
    assignments = user.role_assignments or []
    if any(_value(a.role) == RoleEnum.ADMIN.value for a in assignments):
        return None

    conditions = []
    for assignment in assignments:
        role = _value(assignment.role)
        scope_type = _value(assignment.scope_type)
        scope_id = assignment.scope_id
        if not scope_id:
            continue

        if role == RoleEnum.HOD.value and scope_type == ScopeTypeEnum.DEPARTMENT.value:
            allowed_sections = (
                select(Section.id)
                .join(Batch, Section.batch_id == Batch.id)
                .join(Programme, Batch.programme_id == Programme.id)
                .where(Programme.department_id == scope_id)
                .correlate(None)
            )
            conditions.append(section_column.in_(allowed_sections))
        elif role == RoleEnum.COORDINATOR.value and scope_type == ScopeTypeEnum.SECTION.value:
            conditions.append(section_column == scope_id)
        elif role == RoleEnum.COORDINATOR.value and scope_type == ScopeTypeEnum.PROGRAM.value:
            allowed_sections = (
                select(Section.id)
                .join(Batch, Section.batch_id == Batch.id)
                .where(Batch.programme_id == scope_id)
                .correlate(None)
            )
            conditions.append(section_column.in_(allowed_sections))

    return or_(*conditions) if conditions else false()


def offering_scope_predicate(user: User, offering_id_column=CourseOffering.id):
    section_scope = section_scope_predicate(user, CourseOffering.section_id)
    if section_scope is None:
        return None
    return offering_id_column.in_(
        select(CourseOffering.id).where(section_scope).correlate(None)
    )


def batch_scope_predicate(user: User, batch_column=Batch.id):
    assignments = user.role_assignments or []
    if any(_value(a.role) == RoleEnum.ADMIN.value for a in assignments):
        return None
    conditions = []
    for assignment in assignments:
        role = _value(assignment.role)
        scope_type = _value(assignment.scope_type)
        scope_id = assignment.scope_id
        if not scope_id:
            continue
        if role == RoleEnum.HOD.value and scope_type == ScopeTypeEnum.DEPARTMENT.value:
            allowed_batches = (
                select(Batch.id)
                .join(Programme, Batch.programme_id == Programme.id)
                .where(Programme.department_id == scope_id)
                .correlate(None)
            )
            conditions.append(batch_column.in_(allowed_batches))
        elif role == RoleEnum.COORDINATOR.value and scope_type == ScopeTypeEnum.PROGRAM.value:
            conditions.append(batch_column.in_(select(Batch.id).where(Batch.programme_id == scope_id).correlate(None)))
        elif role == RoleEnum.COORDINATOR.value and scope_type == ScopeTypeEnum.SECTION.value:
            conditions.append(batch_column.in_(select(Section.batch_id).where(Section.id == scope_id).correlate(None)))
    return or_(*conditions) if conditions else false()


def programme_scope_predicate(user: User, programme_column=Programme.id):
    assignments = user.role_assignments or []
    if any(_value(a.role) == RoleEnum.ADMIN.value for a in assignments):
        return None
    conditions = []
    for assignment in assignments:
        role = _value(assignment.role)
        scope_type = _value(assignment.scope_type)
        scope_id = assignment.scope_id
        if not scope_id:
            continue
        if role == RoleEnum.HOD.value and scope_type == ScopeTypeEnum.DEPARTMENT.value:
            conditions.append(programme_column.in_(
                select(Programme.id).where(Programme.department_id == scope_id).correlate(None)
            ))
        elif role == RoleEnum.COORDINATOR.value and scope_type == ScopeTypeEnum.PROGRAM.value:
            conditions.append(programme_column == scope_id)
        elif role == RoleEnum.COORDINATOR.value and scope_type == ScopeTypeEnum.SECTION.value:
            allowed_programmes = (
                select(Programme.id)
                .join(Batch, Batch.programme_id == Programme.id)
                .join(Section, Section.batch_id == Batch.id)
                .where(Section.id == scope_id)
                .correlate(None)
            )
            conditions.append(programme_column.in_(allowed_programmes))
    return or_(*conditions) if conditions else false()


def department_scope_predicate(user: User, department_column):
    assignments = user.role_assignments or []
    if any(_value(a.role) == RoleEnum.ADMIN.value for a in assignments):
        return None
    conditions = []
    for assignment in assignments:
        role = _value(assignment.role)
        scope_type = _value(assignment.scope_type)
        scope_id = assignment.scope_id
        if not scope_id:
            continue
        if role == RoleEnum.HOD.value and scope_type == ScopeTypeEnum.DEPARTMENT.value:
            conditions.append(department_column == scope_id)
        elif role == RoleEnum.COORDINATOR.value and scope_type == ScopeTypeEnum.PROGRAM.value:
            conditions.append(department_column.in_(
                select(Programme.department_id).where(Programme.id == scope_id).correlate(None)
            ))
        elif role == RoleEnum.COORDINATOR.value and scope_type == ScopeTypeEnum.SECTION.value:
            conditions.append(department_column.in_(
                select(Programme.department_id)
                .join(Batch, Batch.programme_id == Programme.id)
                .join(Section, Section.batch_id == Batch.id)
                .where(Section.id == scope_id)
                .correlate(None)
            ))
    return or_(*conditions) if conditions else false()


def term_scope_predicate(user: User):
    assignments = user.role_assignments or []
    if any(_value(a.role) == RoleEnum.ADMIN.value for a in assignments):
        return None
    section_scope = section_scope_predicate(user, Section.id)
    batch_scope = batch_scope_predicate(user, Batch.id)
    conditions = []
    if section_scope is not None:
        conditions.append(AcademicTerm.id.in_(
            select(Section.term_id).where(section_scope).correlate(None)
        ))
    if batch_scope is not None:
        conditions.append(AcademicTerm.batch_id.in_(
            select(Batch.id).where(batch_scope).correlate(None)
        ))
    return or_(*conditions) if conditions else false()


def student_scope_predicate(user: User, student_id_column=StudentProfile.user_id):
    """Restrict student/leave data to students within the user's academic scope."""
    assignments = user.role_assignments or []
    if any(_value(a.role) == RoleEnum.ADMIN.value for a in assignments):
        return None

    conditions = []
    for assignment in assignments:
        role = _value(assignment.role)
        scope_type = _value(assignment.scope_type)
        scope_id = assignment.scope_id
        if not scope_id:
            continue

        if role == RoleEnum.HOD.value and scope_type == ScopeTypeEnum.DEPARTMENT.value:
            student_ids = (
                select(StudentProfile.user_id)
                .join(Batch, StudentProfile.batch_id == Batch.id)
                .join(Programme, Batch.programme_id == Programme.id)
                .where(Programme.department_id == scope_id)
                .correlate(None)
            )
            conditions.append(student_id_column.in_(student_ids))
        elif role == RoleEnum.COORDINATOR.value and scope_type == ScopeTypeEnum.PROGRAM.value:
            student_ids = (
                select(StudentProfile.user_id)
                .join(Batch, StudentProfile.batch_id == Batch.id)
                .where(Batch.programme_id == scope_id)
                .correlate(None)
            )
            conditions.append(student_id_column.in_(student_ids))
        elif role == RoleEnum.COORDINATOR.value and scope_type == ScopeTypeEnum.SECTION.value:
            student_ids = (
                select(StudentSubjectMap.student_id)
                .join(CourseOffering, StudentSubjectMap.course_offering_id == CourseOffering.id)
                .where(CourseOffering.section_id == scope_id)
                .correlate(None)
            )
            conditions.append(student_id_column.in_(student_ids))

    return or_(*conditions) if conditions else false()


def leave_scope_predicate(user: User, student_id_column=LeaveRequest.student_id):
    return student_scope_predicate(user, student_id_column)


def user_has_scoped_role(user: User) -> bool:
    return any(
        _value(assignment.role) in {RoleEnum.HOD.value, RoleEnum.COORDINATOR.value, RoleEnum.ADMIN.value}
        for assignment in user.role_assignments or []
    )
