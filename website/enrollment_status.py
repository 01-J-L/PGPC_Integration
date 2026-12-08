"""Application status rules (2026-11 audit, 3.6).

'Passed' (and the exam statuses around it) belong to the NEW-student admission and
evaluation workflow. An existing (continuing / old) student who qualifies for the term
is 'Eligible for Enrollment'; one who submitted the enrollment form is 'Enrolling';
'Enrolled' is reached only through the registrar check-in.

Pure functions: no database access, so the rules are unit-tested without MySQL.
"""

ELIGIBLE = 'Eligible for Enrollment'

ALL_STATUSES = ('Pending', 'In Review', 'Approved', 'Scheduled', 'Rejected', 'Passed', 'Failed',
                ELIGIBLE, 'Enrolling', 'Dropped', 'Enrolled', 'Not Enrolled')

# Statuses of the new-student admission / entrance-exam workflow.
NEW_STUDENT_ONLY = ('Approved', 'Scheduled', 'Passed', 'Failed')

# 2026-12 (A): the student may still edit the submitted admission form in these statuses.
STUDENT_EDITABLE_STATUSES = ('Pending', 'In Review', 'Approved', 'Scheduled', 'Passed', ELIGIBLE)
# ... and once evaluated (these statuses), the program they were evaluated for is locked.
PROGRAM_LOCKED_STATUSES = ('Approved', 'Scheduled', 'Passed', ELIGIBLE, 'Enrolling', 'Enrolled')


def can_student_edit_application(status):
    """True while the application has not reached 'Enrolling' and is not closed
    (Enrolling, Enrolled, Rejected, Failed, Dropped, Not Enrolled are not editable)."""
    return (status or '').strip() in STUDENT_EDITABLE_STATUSES


def is_program_locked(status):
    """True when the exam / evaluation was done for the program, so the student may no longer change it."""
    return (status or '').strip() in PROGRAM_LOCKED_STATUSES


def is_evaluated(status):
    """Past 'In Review' (the admin view shows a notice when the student edits after this)."""
    return (status or '').strip() not in ('', 'Pending', 'In Review')


def is_existing_student(enrollment_student_type=None, account_student_type=None, old_student_id=None,
                        original_enrollment_status=None):
    """True for a continuing / old student, from whatever the record holds."""
    t = (enrollment_student_type or '').strip().lower()
    if t == 'existing':
        return True
    if t == 'new':
        return False
    if (account_student_type or '').strip().lower() == 'old':
        return True
    return (original_enrollment_status or '') == 'Enrolled'


def initial_status_for_application(is_existing, has_previous_inventory=False):
    """Status of a freshly submitted application form.

    New students start the admission workflow ('Pending'). Existing students skip
    the entrance exam: they are eligible to enroll (never 'Passed'); one whose
    inventory is already on file keeps the previous behaviour of going straight
    to 'Enrolling'."""
    if not is_existing:
        return 'Pending'
    return 'Enrolling' if has_previous_inventory else ELIGIBLE


def check_transition(current, new, is_existing):
    """None when the staff status change is allowed, else the reason it is not."""
    if new not in ALL_STATUSES:
        return 'Invalid status.'
    if new == current:
        return None
    if is_existing and new in NEW_STUDENT_ONLY:
        return ("'%s' is part of the new-student admission workflow. An existing student who may enroll is "
                "'%s'." % (new, ELIGIBLE))
    # 2026-12 (D): 'Enrolling' -> Eligible is the registrar returning a submitted enrollment;
    # it is allowed for new and existing students alike.
    if not is_existing and new == ELIGIBLE and current not in ('Enrolled', 'Dropped', 'Not Enrolled', ELIGIBLE, 'Enrolling'):
        return ("'%s' is for continuing students. A new student becomes 'Passed' after the admission "
                "evaluation." % ELIGIBLE)
    return None
