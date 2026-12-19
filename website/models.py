# website/models.py
#
# Single source of truth for ALL database tables used by the combined
# Admission + Faculty + Grading system. Run db.create_all() on a fresh
# database to create the entire schema.
#
# NOTE: The faculty blueprints re-export these models from
# website.faculty.models for backwards compatibility.

import sqlalchemy as _sa
from website import db, login_manager
from sqlalchemy.dialects import mysql as _mysql

# Uploaded documents/photos: uploads are capped at 5 MB, plain BLOB holds only
# 64 KB on MySQL/MariaDB (P1-12, migration 0002), so use MEDIUMBLOB (16 MB).
# 2026-11 audit (round 2, 2.1): Applicant BLOBs are deferred - list pages loaded every
# student's documents and photo (MBs per row) although they only show names.
import sqlalchemy.orm as _sa_orm  # noqa: E402
_DOC_BLOB = db.LargeBinary().with_variant(_mysql.MEDIUMBLOB(), 'mysql', 'mariadb')
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, timedelta
import random
import secrets
import hmac
import hashlib
from itsdangerous import URLSafeTimedSerializer as Serializer
from flask import current_app


# =========================================================
# ACADEMIC TERMS / SCHOOL YEAR
# =========================================================

class AcademicTerm(db.Model):
    __tablename__ = 'academic_terms'

    id = db.Column(db.Integer, primary_key=True)
    year_name = db.Column(db.String(50), nullable=False)
    semester = db.Column(db.String(50), nullable=False)
    is_active = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    max_units = db.Column(db.Integer, default=26)

    __table_args__ = (
        db.UniqueConstraint('year_name', 'semester', name='unique_term'),
    )

    def __repr__(self):
        return f'<AcademicTerm {self.year_name} - {self.semester}>'


class AdmissionStep(db.Model):
    __tablename__ = 'admission_steps'

    id = db.Column(db.Integer, primary_key=True)
    step_number = db.Column(db.Integer, nullable=False)
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text)
    icon_class = db.Column(db.String(50), default='ri-number-1')
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())


class StudentEnrollmentRecord(db.Model):
    __tablename__ = 'student_enrollment_records'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id'), nullable=False)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id'), nullable=False)
    year_level = db.Column(db.String(50))
    enrollment_semester = db.Column(db.String(50))
    enrollment_status = db.Column(db.String(50), default='Enrolling')
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp())
    is_approved_by_president = db.Column(db.Boolean, default=False)
    president_approval_date = db.Column(db.DateTime)
    is_approved_by_accounting = db.Column(db.Boolean, default=False)
    accounting_approval_date = db.Column(db.DateTime)
    is_approved_by_dean = db.Column(db.Boolean, default=False)
    dean_approval_date = db.Column(db.DateTime)

    __table_args__ = (
        db.UniqueConstraint('student_user_id', 'academic_term_id', name='unique_enrollment'),
    )


# =========================================================
# CURRICULUM / PROGRAMS / SUBJECTS
# =========================================================

class Program(db.Model):
    __tablename__ = 'programs'

    id = db.Column('program_id', db.String(50), primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    hero_image_filename = db.Column(db.String(255))
    description = db.Column(db.Text)
    admission_link_endpoint = db.Column(db.String(255), default='views.existing_or_not')
    total_units = db.Column(db.Integer, default=0)
    max_units = db.Column(db.Integer, default=26)
    program_code = db.Column(db.String(20))
    program_name = db.Column(db.String(200))

    courses = db.relationship('Course', backref='program', lazy='dynamic')
    subjects = db.relationship('Subject', backref='program', lazy=True)

    @property
    def code(self):
        return self.program_code

    @property
    def program_id(self):
        return self.id

    @property
    def name(self):
        return self.program_name

    def __repr__(self):
        return f'<Program {self.program_code}>'


@_sa.event.listens_for(Program, 'before_insert')
def _program_assign_id(mapper, connection, target):
    if not target.id:
        target.id = (target.program_code or '').lower()
    if not target.title:
        target.title = target.program_name or ''


class Course(db.Model):
    __tablename__ = 'courses'

    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id'), nullable=False)
    course_code = db.Column(db.String(20), nullable=False)
    course_description = db.Column(db.String(200), nullable=False)
    units = db.Column(db.Integer, nullable=False)
    year = db.Column(db.Integer, nullable=False)
    semester = db.Column(db.Integer, nullable=False)

    def __repr__(self):
        return f'<Course {self.course_code}>'


class Section(db.Model):
    __tablename__ = 'sections'

    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id'), nullable=False)
    year_level = db.Column(db.String(20), nullable=False)
    name = db.Column('section_name', db.String(50), nullable=False)
    section_letter = db.Column(db.String(5), nullable=False)
    max_students = db.Column(db.Integer, default=60)
    current_students = db.Column(db.Integer, default=0)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp())
    semester = db.Column(db.Integer)
    school_year = db.Column(db.String(9), index=True)

    __table_args__ = (
        db.UniqueConstraint('program_id', 'year_level', 'section_name'),
    )

    program = db.relationship('Program', backref=db.backref('sections', cascade="all, delete-orphan"))
    applicants = db.relationship('Applicant', backref=db.backref('section', lazy='joined'), lazy='dynamic')

    def __repr__(self):
        return f'<Section {self.program.program_code} {self.name}>'


subject_prerequisites = db.Table(
    'subject_prerequisites',
    db.Column('subject_id', db.Integer, db.ForeignKey('subjects.id'), primary_key=True),
    db.Column('prerequisite_id', db.Integer, db.ForeignKey('subjects.id'), primary_key=True)
)


class Subject(db.Model):
    __tablename__ = 'subjects'

    id = db.Column(db.Integer, primary_key=True)
    subject_code = db.Column(db.String(20), nullable=False, unique=True)
    subject_title = db.Column(db.String(255), nullable=False)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id'), nullable=False)
    units = db.Column(db.Numeric(3, 1), default=3.0)
    semester = db.Column(db.Integer)
    prerequisite_subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'))
    year_level = db.Column(db.Integer)

    prerequisites = db.relationship(
        'Subject',
        secondary=subject_prerequisites,
        primaryjoin=(subject_prerequisites.c.subject_id == id),
        secondaryjoin=(subject_prerequisites.c.prerequisite_id == id),
        backref=db.backref('required_for', lazy='dynamic'),
        lazy='dynamic'
    )

    @property
    def code(self):
        return self.subject_code

    @property
    def description(self):
        return self.subject_title

    @property
    def year(self):
        return self.year_level


class Prerequisite(db.Model):
    __tablename__ = 'prerequisites'

    id = db.Column(db.Integer, primary_key=True)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    prerequisite_subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)

    __table_args__ = (
        db.UniqueConstraint('subject_id', 'prerequisite_subject_id'),
    )


# =========================================================
# CURRICULUM MANAGEMENT (Phase 2)
# ---------------------------------------------------------
# A curriculum version is one plan of study of one program (e.g. "BSCS
# Curriculum 2026" for the cohort entering AY 2026-2027). Several versions
# of the same program can be active at once because each cohort keeps the
# plan it entered with. Subjects inside a version are version-scoped, so the
# same code (GE105) can appear in every program and every version without
# touching the legacy `subjects` table (whose subject_code is globally
# UNIQUE and is used by grading). `subject_id` links a curriculum subject to
# the legacy subject with the same code in the same program, when one exists.
# =========================================================

CURRICULUM_STATUSES = ('draft', 'active', 'archived')
# Same storage options as full.sql so FOREIGN KEYs to programs / student_users match.
_INNODB = {'mysql_engine': 'InnoDB', 'mysql_charset': 'utf8mb4', 'mysql_collate': 'utf8mb4_unicode_ci'}
SEMESTER_LABELS = {1: '1st Semester', 2: '2nd Semester', 3: 'Summer'}
YEAR_LABELS = {1: '1st Year', 2: '2nd Year', 3: '3rd Year', 4: '4th Year', 5: '5th Year'}


class CurriculumVersion(db.Model):
    __tablename__ = 'curriculum_versions'

    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id', ondelete='RESTRICT'), nullable=False, index=True)
    name = db.Column(db.String(150), nullable=False)
    # Academic year the cohort using this plan entered (e.g. '2026-2027').
    effective_academic_year = db.Column(db.String(20), nullable=False)
    description = db.Column(db.Text)
    status = db.Column(db.String(20), nullable=False, default='draft', server_default='draft')
    # The program's preferred plan. NOT assigned automatically: every student must be
    # given a curriculum explicitly before a registration form can be prepared.
    is_default_for_new = db.Column(db.Boolean, nullable=False, default=False, server_default=_sa.text('0'))
    max_year_level = db.Column(db.Integer, nullable=False, default=4, server_default=_sa.text('4'))
    source_reference = db.Column(db.String(255))
    created_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp())
    activated_by = db.Column(db.String(150))
    activated_at = db.Column(db.DateTime)
    activation_note = db.Column(db.Text)

    program = db.relationship('Program', backref=db.backref('curriculum_versions', lazy='dynamic', passive_deletes='all'))
    subjects = db.relationship('CurriculumSubject', backref='version', lazy='dynamic',
                               order_by='(CurriculumSubject.year_level, CurriculumSubject.semester, CurriculumSubject.sort_order, CurriculumSubject.id)',
                               passive_deletes='all')

    __table_args__ = (
        db.UniqueConstraint('program_id', 'name', name='uq_curriculum_version_name'),
        _INNODB,
    )

    def __repr__(self):
        return f'<CurriculumVersion {self.program_id} {self.name} ({self.status})>'


class CurriculumSubject(db.Model):
    __tablename__ = 'curriculum_subjects'

    id = db.Column(db.Integer, primary_key=True)
    curriculum_version_id = db.Column(db.Integer, db.ForeignKey('curriculum_versions.id', ondelete='RESTRICT'), nullable=False, index=True)
    year_level = db.Column(db.Integer, nullable=False)
    semester = db.Column(db.Integer, nullable=False)      # 1, 2, 3 (= Summer)
    subject_code = db.Column(db.String(30), nullable=False)  # as written officially, e.g. "GE 105"
    code_key = db.Column(db.String(30), nullable=False)      # upper-case, no spaces, e.g. "GE105"
    description = db.Column(db.String(500), nullable=False)
    units = db.Column(db.Numeric(4, 1), nullable=False)
    sort_order = db.Column(db.Integer, nullable=False, default=0, server_default=_sa.text('0'))
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id', ondelete='RESTRICT'), index=True)
    notes = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp())

    legacy_subject = db.relationship('Subject')
    prerequisites = db.relationship('CurriculumPrerequisite', backref='subject', lazy='select',
                                    foreign_keys='CurriculumPrerequisite.curriculum_subject_id',
                                    order_by='CurriculumPrerequisite.id', passive_deletes='all')

    __table_args__ = (
        db.UniqueConstraint('curriculum_version_id', 'code_key', name='uq_curriculum_subject_code'),
        db.CheckConstraint('semester IN (1, 2, 3)', name='ck_curriculum_subject_semester'),
        db.CheckConstraint('year_level BETWEEN 1 AND 5', name='ck_curriculum_subject_year'),
        db.CheckConstraint('units >= 0', name='ck_curriculum_subject_units'),
        _INNODB,
    )

    @property
    def term_key(self):
        return (self.year_level, self.semester)

    def __repr__(self):
        return f'<CurriculumSubject {self.subject_code} Y{self.year_level}S{self.semester}>'


class CurriculumPrerequisite(db.Model):
    """One requirement of a curriculum subject.

    kind = 'subject'  -> prerequisite_subject_id must be passed first
    kind = 'standing' -> min_year_level reached (e.g. "4th Year Standing")
    kind = 'units'    -> min_units earned (e.g. "Completed 110 Academic units")
    kind = 'other'    -> free text kept from the plan for the registrar to apply
    """
    __tablename__ = 'curriculum_prerequisites'

    id = db.Column(db.Integer, primary_key=True)
    curriculum_subject_id = db.Column(db.Integer, db.ForeignKey('curriculum_subjects.id', ondelete='RESTRICT'), nullable=False, index=True)
    kind = db.Column(db.String(20), nullable=False, default='subject', server_default='subject')
    prerequisite_subject_id = db.Column(db.Integer, db.ForeignKey('curriculum_subjects.id', ondelete='RESTRICT'), index=True)
    min_year_level = db.Column(db.Integer)
    min_units = db.Column(db.Numeric(5, 1))
    requirement_text = db.Column(db.String(255))

    prerequisite = db.relationship('CurriculumSubject', foreign_keys=[prerequisite_subject_id])

    __table_args__ = (
        db.UniqueConstraint('curriculum_subject_id', 'prerequisite_subject_id', name='uq_curriculum_prereq_pair'),
        _INNODB,
    )

    def label(self):
        if self.kind == 'subject' and self.prerequisite is not None:
            return self.prerequisite.subject_code
        if self.kind == 'standing' and self.min_year_level:
            return f"{YEAR_LABELS.get(self.min_year_level, str(self.min_year_level))} standing"
        if self.kind == 'units' and self.min_units is not None:
            u = self.min_units
            return f"{int(u) if u == int(u) else u} units completed"
        return self.requirement_text or ''


class StudentCurriculum(db.Model):
    """Which curriculum version a student follows (history kept: ended_at)."""
    __tablename__ = 'student_curricula'
    __table_args__ = (_INNODB,)

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False, index=True)
    curriculum_version_id = db.Column(db.Integer, db.ForeignKey('curriculum_versions.id', ondelete='RESTRICT'), nullable=False, index=True)
    assigned_by = db.Column(db.String(150))
    assigned_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    ended_at = db.Column(db.DateTime)
    reason = db.Column(db.String(255))

    version = db.relationship('CurriculumVersion')


class SectionCurriculum(db.Model):
    """Which curriculum version a section is scheduled under.

    A program can have several active versions (new freshmen follow the new
    plan, older batches keep theirs). Sections therefore record the version
    their subjects are taken from so the scheduling screens can list the right
    subjects. Rows are created/updated from the section schedule page.
    """
    __tablename__ = 'section_curricula'
    __table_args__ = (_INNODB,)

    section_id = db.Column(db.Integer, db.ForeignKey('sections.id', ondelete='CASCADE'), primary_key=True)
    curriculum_version_id = db.Column(db.Integer, db.ForeignKey('curriculum_versions.id', ondelete='RESTRICT'), nullable=False, index=True)
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp())

    version = db.relationship('CurriculumVersion')
    section = db.relationship('Section')


class CurriculumImportBatch(db.Model):
    """A parsed reference file waiting for (or finished with) registrar review."""
    __tablename__ = 'curriculum_import_batches'
    __table_args__ = (_INNODB,)

    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id', ondelete='RESTRICT'), nullable=False, index=True)
    source_filename = db.Column(db.String(255), nullable=False)
    source_kind = db.Column(db.String(20), nullable=False)        # 'plan_of_study' | 'registration_form'
    source_sha256 = db.Column(db.String(64), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='pending_review', server_default='pending_review')
    target_version_id = db.Column(db.Integer, db.ForeignKey('curriculum_versions.id', ondelete='RESTRICT'))
    payload = db.Column(db.Text().with_variant(_mysql.MEDIUMTEXT(), 'mysql', 'mariadb'), nullable=False)  # JSON rows + issues
    summary = db.Column(db.String(500))
    uploaded_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    decided_by = db.Column(db.String(150))
    decided_at = db.Column(db.DateTime)

    program = db.relationship('Program')
    target_version = db.relationship('CurriculumVersion')


class CurriculumAuditLog(db.Model):
    __tablename__ = 'curriculum_audit_log'
    __table_args__ = (_INNODB,)

    id = db.Column(db.Integer, primary_key=True)
    curriculum_version_id = db.Column(db.Integer, index=True)   # no FK: the log outlives anything
    entity = db.Column(db.String(30), nullable=False)
    entity_id = db.Column(db.Integer)
    action = db.Column(db.String(30), nullable=False)
    details = db.Column(db.Text)
    performed_by = db.Column(db.String(150))
    performed_role = db.Column(db.String(30))
    performed_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), index=True)


CURRICULUM_TABLES = ['curriculum_versions', 'curriculum_subjects', 'curriculum_prerequisites',
                     'student_curricula', 'curriculum_import_batches', 'curriculum_audit_log']


# =========================================================
# REGISTRATION FORMS / REGFORM (Phase 3)
# ---------------------------------------------------------
# One registration form per student per academic term. Lines are SNAPSHOTS
# (code, description, units, schedule) of the curriculum subject at the time
# they were added, so later curriculum edits never change a past REGFORM.
# =========================================================

REGFORM_STATUSES = ('draft', 'finalized', 'cancelled')
REGFORM_CLASSIFICATIONS = ('Regular', 'Irregular')


class RegistrationForm(db.Model):
    __tablename__ = 'registration_forms'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False, index=True)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='RESTRICT'), nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    curriculum_version_id = db.Column(db.Integer, db.ForeignKey('curriculum_versions.id', ondelete='RESTRICT'), nullable=False, index=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id', ondelete='RESTRICT'), nullable=False)
    year_level = db.Column(db.Integer, nullable=False)
    semester = db.Column(db.Integer, nullable=False)
    classification = db.Column(db.String(20), nullable=False, default='Regular', server_default='Regular')
    classification_reason = db.Column(db.String(255))
    status = db.Column(db.String(20), nullable=False, default='draft', server_default='draft')
    section_id = db.Column(db.Integer, db.ForeignKey('sections.id', ondelete='RESTRICT'))   # block / home section
    max_units = db.Column(db.Numeric(5, 1), nullable=False)
    total_units = db.Column(db.Numeric(5, 1), nullable=False, default=0, server_default=_sa.text('0'))
    control_number = db.Column(db.String(30))          # filled in Phase 6
    notes = db.Column(db.String(500))
    created_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp())
    finalized_by = db.Column(db.String(150))
    finalized_at = db.Column(db.DateTime)

    term = db.relationship('AcademicTerm')
    curriculum = db.relationship('CurriculumVersion')
    program = db.relationship('Program')
    section = db.relationship('Section')
    applicant = db.relationship('Applicant')
    lines = db.relationship('RegistrationFormSubject', backref='form', lazy='select', passive_deletes='all',
                            order_by='(RegistrationFormSubject.year_level, RegistrationFormSubject.semester, RegistrationFormSubject.id)')

    __table_args__ = (
        db.UniqueConstraint('student_user_id', 'academic_term_id', name='uq_regform_student_term'),
        db.CheckConstraint('semester IN (1, 2, 3)', name='ck_regform_semester'),
        _INNODB,
    )


class RegistrationFormSubject(db.Model):
    __tablename__ = 'registration_form_subjects'

    id = db.Column(db.Integer, primary_key=True)
    registration_form_id = db.Column(db.Integer, db.ForeignKey('registration_forms.id', ondelete='RESTRICT'), nullable=False, index=True)
    curriculum_subject_id = db.Column(db.Integer, db.ForeignKey('curriculum_subjects.id', ondelete='RESTRICT'), nullable=False, index=True)
    subject_code = db.Column(db.String(30), nullable=False)
    code_key = db.Column(db.String(30), nullable=False)
    description = db.Column(db.String(500), nullable=False)
    units = db.Column(db.Numeric(4, 1), nullable=False)
    year_level = db.Column(db.Integer, nullable=False)     # term of the subject in the curriculum
    semester = db.Column(db.Integer, nullable=False)
    section_id = db.Column(db.Integer, db.ForeignKey('sections.id', ondelete='RESTRICT'), index=True)
    schedule_text = db.Column(db.String(500))            # snapshot of the class schedule
    source = db.Column(db.String(20), nullable=False, default='curriculum', server_default='curriculum')  # curriculum | added | back_subject
    remarks = db.Column(db.String(255))
    added_by = db.Column(db.String(150))
    added_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())

    curriculum_subject = db.relationship('CurriculumSubject')
    section = db.relationship('Section')

    __table_args__ = (
        db.UniqueConstraint('registration_form_id', 'code_key', name='uq_regform_line_code'),
        _INNODB,
    )


class RegistrationFormChange(db.Model):
    """Every registrar change to a REGFORM, with the previous and new values."""
    __tablename__ = 'registration_form_changes'

    id = db.Column(db.Integer, primary_key=True)
    registration_form_id = db.Column(db.Integer, nullable=False, index=True)   # no FK: log outlives anything
    action = db.Column(db.String(30), nullable=False)
    subject_code = db.Column(db.String(30))
    details = db.Column(db.Text)
    performed_by = db.Column(db.String(150))
    performed_role = db.Column(db.String(30))
    performed_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


REGISTRATION_TABLES = ['registration_forms', 'registration_form_subjects', 'registration_form_changes']


# =========================================================
# ENROLLMENT FINANCE (Phase 4)
# ---------------------------------------------------------
# The existing ledger stays the source of truth: `assessments` (charges) and
# `payments` (money in, including 'Discount' / 'Voucher' credits). These
# tables only ADD what was missing: which charges belong to which term's
# registration form, payment verification, reversals instead of deletes,
# double-submit protection and an audit trail.
# =========================================================

class EnrollmentAssessment(db.Model):
    __tablename__ = 'enrollment_assessments'

    id = db.Column(db.Integer, primary_key=True)
    registration_form_id = db.Column(db.Integer, db.ForeignKey('registration_forms.id', ondelete='RESTRICT'), nullable=False, unique=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False, index=True)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='RESTRICT'), nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    residency = db.Column(db.String(20), nullable=False)          # resident | non_resident (same rule as batch fees)
    total_units = db.Column(db.Numeric(5, 1), nullable=False)
    total_assessment = db.Column(db.Numeric(12, 2), nullable=False)
    generated_by = db.Column(db.String(150))
    generated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    regenerated_at = db.Column(db.DateTime)
    notes = db.Column(db.String(500))

    registration_form = db.relationship('RegistrationForm', backref=db.backref('assessment', uselist=False))
    items = db.relationship('EnrollmentAssessmentItem', backref='enrollment_assessment', lazy='select', passive_deletes='all')

    __table_args__ = (
        db.UniqueConstraint('student_user_id', 'academic_term_id', name='uq_enrollment_assessment_term'),
        _INNODB,
    )


class EnrollmentAssessmentItem(db.Model):
    __tablename__ = 'enrollment_assessment_items'

    id = db.Column(db.Integer, primary_key=True)
    enrollment_assessment_id = db.Column(db.Integer, db.ForeignKey('enrollment_assessments.id', ondelete='RESTRICT'), nullable=False, index=True)
    assessment_id = db.Column(db.Integer, db.ForeignKey('assessments.id', ondelete='RESTRICT'), nullable=False, unique=True)
    batch_id = db.Column(db.Integer, index=True)
    description = db.Column(db.String(255), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    adopted = db.Column(db.Boolean, nullable=False, default=False, server_default=_sa.text('0'))  # charge already existed
    # 2026-12-C (CR-1): the unit-based Tuition Fee keeps how it was computed, so the receipt /
    # SOA can show "N units x rate" later even when Accounting changes the rate. NULL on every
    # other charge and on tuition charges made by the old flat fee rules.
    units = db.Column(db.Numeric(5, 1))
    rate_per_unit = db.Column(db.Numeric(12, 2))
    residency = db.Column(db.String(20))
    tuition_rate_id = db.Column(db.Integer, index=True)

    __table_args__ = (_INNODB,)


class TuitionUnitRate(db.Model):
    """2026-12-C (CR-1): Accounting's tuition rate per unit. Tuition = units on the Reg Form x rate.

    NULL academic_year / semester / program_id means "all". The most specific ACTIVE rate for the
    student's residency wins (finance.service.tuition_rate_for). At most one ACTIVE rate per
    combination: `active_key` is filled only while the row is active and is UNIQUE."""
    __tablename__ = 'tuition_unit_rates'

    id = db.Column(db.Integer, primary_key=True)
    academic_year = db.Column(db.String(50))
    semester = db.Column(db.String(50))
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id', ondelete='RESTRICT'), index=True)
    residency = db.Column(db.Enum('resident', 'non_resident', name='tuition_residency'), nullable=False)
    rate_per_unit = db.Column(db.Numeric(12, 2), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default=_sa.text('1'))
    created_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)
    active_key = db.Column(db.String(200), _sa.Computed(
        "CASE WHEN is_active = 1 THEN CONCAT(COALESCE(academic_year, '*'), '|', COALESCE(semester, '*'), '|', "
        "COALESCE(program_id, '*'), '|', residency) ELSE NULL END", persisted=True), unique=True)

    program = db.relationship('Program')

    __table_args__ = (
        db.CheckConstraint('rate_per_unit > 0', name='ck_tuition_rate_positive'),
        _INNODB,
    )


class PaymentVerification(db.Model):
    __tablename__ = 'payment_verifications'

    id = db.Column(db.Integer, primary_key=True)
    payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='RESTRICT'), nullable=False, unique=True)
    status = db.Column(db.String(20), nullable=False, default='verified', server_default='verified')
    verified_by = db.Column(db.String(150), nullable=False)
    verified_role = db.Column(db.String(30))
    verified_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    notes = db.Column(db.String(255))

    __table_args__ = (_INNODB,)


class PaymentReversal(db.Model):
    """A payment is never deleted: a reversal adds an equal negative payment
    row (method 'Reversal') and links the two here."""
    __tablename__ = 'payment_reversals'

    id = db.Column(db.Integer, primary_key=True)
    payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='RESTRICT'), nullable=False, unique=True)
    reversal_payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='RESTRICT'), nullable=False, unique=True)
    reason = db.Column(db.String(255), nullable=False)
    reversed_by = db.Column(db.String(150), nullable=False)
    reversed_role = db.Column(db.String(30))
    reversed_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


class PaymentSubmission(db.Model):
    """One row per payment form submission token: a double click or a browser
    re-submit of the same form can never record the payment twice."""
    __tablename__ = 'payment_submissions'

    token = db.Column(db.String(64), primary_key=True)
    payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='RESTRICT'))
    submitted_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


class FinanceAuditLog(db.Model):
    __tablename__ = 'finance_audit_log'

    id = db.Column(db.Integer, primary_key=True)
    action = db.Column(db.String(40), nullable=False)
    applicant_id = db.Column(db.Integer, index=True)
    payment_id = db.Column(db.Integer, index=True)
    enrollment_assessment_id = db.Column(db.Integer, index=True)
    details = db.Column(db.Text)
    performed_by = db.Column(db.String(150))
    performed_role = db.Column(db.String(30))
    performed_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), index=True)

    __table_args__ = (_INNODB,)


FINANCE_TABLES = ['enrollment_assessments', 'enrollment_assessment_items', 'payment_verifications',
                  'payment_reversals', 'payment_submissions', 'finance_audit_log']


# =========================================================
# PHASE 5: APPROVAL CHECKLIST AND CHECK-IN
# =========================================================

class EnrollmentChecklistRequirement(db.Model):
    """One line of the enrollment approval checklist (configurable by an administrator).

    kind: 'regform' (met when the term's registration form is finalized),
          'payment' (met when the Phase 4 enrollment payment policy is met),
          'manual'  (met when an authorised office approves it for the student and term).
    """
    __tablename__ = 'enrollment_checklist_requirements'

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(40), nullable=False, unique=True)
    label = db.Column(db.String(150), nullable=False)
    description = db.Column(db.String(500))
    kind = db.Column(db.String(20), nullable=False, default='manual', server_default='manual')
    approver_roles = db.Column(db.String(200), nullable=False, default='registrar,admin', server_default='registrar,admin')
    applies_to = db.Column(db.String(20), nullable=False, default='all', server_default='all')     # all / new / existing
    is_required = db.Column(db.Boolean, nullable=False, default=True, server_default=_sa.text('1'))
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default=_sa.text('1'))
    sort_order = db.Column(db.Integer, nullable=False, default=100, server_default=_sa.text('100'))
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp())

    __table_args__ = (_INNODB,)

    @property
    def roles(self):
        # 2026-12 (G): compared lower-case, so 'Accounting' in the data still matches the session role
        return [r.strip().lower() for r in (self.approver_roles or '').split(',') if r.strip()]


class EnrollmentChecklistItem(db.Model):
    """The current state of a manual checklist line for one student and term (history is in the audit log)."""
    __tablename__ = 'enrollment_checklist_items'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    requirement_id = db.Column(db.Integer, db.ForeignKey('enrollment_checklist_requirements.id', ondelete='RESTRICT'), nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default='approved', server_default='approved')   # approved / revoked
    notes = db.Column(db.String(500))
    approved_by = db.Column(db.String(150))
    approved_role = db.Column(db.String(30))
    approved_at = db.Column(db.DateTime)
    revoked_by = db.Column(db.String(150))
    revoked_at = db.Column(db.DateTime)
    revoke_reason = db.Column(db.String(500))

    requirement = db.relationship('EnrollmentChecklistRequirement')

    __table_args__ = (db.UniqueConstraint('student_user_id', 'academic_term_id', 'requirement_id', name='uq_checklist_item'), _INNODB)


class EnrollmentCheckin(db.Model):
    """Final registrar check-in of a student for a term. Undoing keeps the row (active becomes NULL)."""
    __tablename__ = 'enrollment_checkins'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='RESTRICT'), nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    registration_form_id = db.Column(db.Integer, db.ForeignKey('registration_forms.id', ondelete='RESTRICT'), index=True)
    active = db.Column(db.Boolean)                # 1 while in force, NULL once undone (lets the unique key keep one active row)
    checklist_snapshot = db.Column(db.Text)       # JSON: every checklist line as it stood at check-in
    checked_in_by = db.Column(db.String(150), nullable=False)
    checked_in_role = db.Column(db.String(30), nullable=False)
    checked_in_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    undone_by = db.Column(db.String(150))
    undone_role = db.Column(db.String(30))
    undone_at = db.Column(db.DateTime)
    undo_reason = db.Column(db.String(500))

    __table_args__ = (db.UniqueConstraint('student_user_id', 'academic_term_id', 'active', name='uq_checkin_active'), _INNODB)


class EnrollmentAuditLog(db.Model):
    __tablename__ = 'enrollment_audit_log'

    id = db.Column(db.Integer, primary_key=True)
    action = db.Column(db.String(40), nullable=False)
    student_user_id = db.Column(db.Integer, index=True)
    applicant_id = db.Column(db.Integer, index=True)
    academic_term_id = db.Column(db.Integer, index=True)
    details = db.Column(db.Text)
    performed_by = db.Column(db.String(150))
    performed_role = db.Column(db.String(30))
    performed_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), index=True)

    __table_args__ = (_INNODB,)


CHECKIN_TABLES = ['enrollment_checklist_requirements', 'enrollment_checklist_items', 'enrollment_checkins',
                  'enrollment_audit_log']


class EnrollmentOverride(db.Model):
    """2026-12: a Registrar enrolled (checked in) a student although some approval lines of the
    checklist were still incomplete. One row per such check-in. The checklist rows themselves
    are NOT changed (incomplete approvals stay incomplete); this row is the authorization:
    who (account id, name, role), when, why, and which lines were incomplete."""
    __tablename__ = 'enrollment_overrides'

    id = db.Column(db.Integer, primary_key=True)
    checkin_id = db.Column(db.Integer, db.ForeignKey('enrollment_checkins.id', ondelete='RESTRICT'), nullable=False, unique=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False, index=True)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='RESTRICT'), nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    registrar_user_id = db.Column(db.Integer, index=True)          # users.id of the signed-in registrar
    registrar_name = db.Column(db.String(150), nullable=False)
    registrar_role = db.Column(db.String(30), nullable=False)
    reason = db.Column(db.String(1000), nullable=False)
    incomplete_items = db.Column(db.Text, nullable=False)          # JSON: code, label, status, detail of each line
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


OVERRIDE_TABLES = ['enrollment_overrides']


class EnrollmentReturn(db.Model):
    """2026-12 (D): the Registrar returned (rejected) a submitted enrollment. The student goes back
    to 'Eligible for Enrollment' and sees `reason` on the status page while the term is active.
    One row per return; rows are history and are never deleted."""
    __tablename__ = 'enrollment_returns'

    id = db.Column(db.Integer, primary_key=True)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='RESTRICT'), nullable=False, index=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    reason = db.Column(db.String(1000), nullable=False)
    program_choice = db.Column(db.String(255))            # what was submitted (kept on the application too)
    year_level = db.Column(db.String(50))
    section_id = db.Column(db.Integer)
    regform_reopened = db.Column(db.Boolean, nullable=False, default=False, server_default=_sa.text('0'))
    returned_by = db.Column(db.String(150), nullable=False)
    returned_role = db.Column(db.String(30), nullable=False)
    returned_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


class SectionAssignmentBatch(db.Model):
    """2026-12 (F): one Shuffle / Rank-by-grade run of Sections -> Arrange Students.
    Never deleted; an undo marks it undone (stack order per program / year / term)."""
    __tablename__ = 'section_assignment_batches'

    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id', ondelete='RESTRICT'), nullable=False)
    year_level = db.Column(db.Integer, nullable=False)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False)
    method = db.Column(db.String(20), nullable=False)          # shuffle / grade_desc
    target = db.Column(db.String(20), nullable=False, default='even', server_default='even')   # even / fill
    seed = db.Column(db.BigInteger)
    created_by = db.Column(db.String(150), nullable=False)
    created_role = db.Column(db.String(30), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    undone_by = db.Column(db.String(150))
    undone_at = db.Column(db.DateTime)

    items = db.relationship('SectionAssignmentBatchItem', backref='batch', lazy='select', order_by='SectionAssignmentBatchItem.id')

    __table_args__ = (db.Index('ix_sab_scope', 'program_id', 'year_level', 'academic_term_id'), _INNODB)


class SectionAssignmentBatchItem(db.Model):
    __tablename__ = 'section_assignment_batch_items'

    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(db.Integer, db.ForeignKey('section_assignment_batches.id', ondelete='RESTRICT'), nullable=False, index=True)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='RESTRICT'), nullable=False, index=True)
    old_section_id = db.Column(db.Integer)
    new_section_id = db.Column(db.Integer, nullable=False)

    __table_args__ = (_INNODB,)


class SectionAssignmentSnapshot(db.Model):
    """2026-12-H (CR-3): what one arrangement changed besides the section (JSON: is_section_permanent, the registration
    form's home section and its lines, before and after), so Undo restores all of it exactly."""
    __tablename__ = 'section_assignment_snapshots'

    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(db.Integer, db.ForeignKey('section_assignment_batches.id', ondelete='RESTRICT'), nullable=False)
    applicant_id = db.Column(db.Integer, nullable=False, index=True)
    data = db.Column(db.Text, nullable=False)

    __table_args__ = (db.UniqueConstraint('batch_id', 'applicant_id', name='uq_section_batch_snapshot'), _INNODB)


class DownPaymentRequirement(db.Model):
    """2026-12: the enrollment down payment Accounting requires for an academic term.

    scope 'term' (every student of the term), 'program' (students of one program) or
    'student' (one enrollment). The most specific active row applies. scope_key keeps one
    active-or-not row per term and target (unique), so a requirement is edited, never
    duplicated. Changes after a student of the target already paid need a reason (audited)."""
    __tablename__ = 'down_payment_requirements'

    id = db.Column(db.Integer, primary_key=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    scope = db.Column(db.String(10), nullable=False)                   # term / program / student
    scope_key = db.Column(db.String(80), nullable=False)               # 'term' | 'program:<id>' | 'student:<id>'
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id', ondelete='RESTRICT'), index=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), index=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default=db.text('1'))
    notes = db.Column(db.String(255))
    created_by = db.Column(db.String(150), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)

    __table_args__ = (db.UniqueConstraint('academic_term_id', 'scope_key', name='uq_dp_requirement_target'), _INNODB)


class DownPaymentRule(db.Model):
    """2026-12: the minimum enrollment down payment Accounting sets on the Assessments page.

    A student who is still enrolling must pay at least this amount before the Registrar can
    check them in (no separate verification). Targeted like a fee rule - academic year,
    semester, program (course) and year level; a blank/'All' field matches everything.
    The most specific active rule applies to an enrollment."""
    __tablename__ = 'down_payment_rules'

    id = db.Column(db.Integer, primary_key=True)
    target_year = db.Column(db.String(50), nullable=False, default='All', server_default='All')
    semester = db.Column(db.String(50), nullable=False, default='All', server_default='All')
    course = db.Column(db.String(255), nullable=False, default='All', server_default='All')
    year_level = db.Column(db.String(50), nullable=False, default='All', server_default='All')
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default=db.text('1'))
    created_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)

    __table_args__ = (_INNODB,)


class FinancialException(db.Model):
    """2026-12: an authorized financial exception for one student's enrollment (term).

    deferred_payment / payment_arrangement: the enrollment payment requirement is deferred;
    NOT a payment, the balance is unchanged. waiver: part of a charge is waived through a
    'Waiver' credit row (not a payment, not a collection). adjustment: a charge amount was
    corrected (finance.adjust_charge). Never deleted; cancelled with a reason."""
    __tablename__ = 'financial_exceptions'

    id = db.Column(db.Integer, primary_key=True)
    exception_type = db.Column(db.String(30), nullable=False, index=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False, index=True)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='RESTRICT'), nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    enrollment_assessment_id = db.Column(db.Integer, db.ForeignKey('enrollment_assessments.id', ondelete='RESTRICT'))
    assessment_id = db.Column(db.Integer, db.ForeignKey('assessments.id', ondelete='RESTRICT'))      # the charge, if any
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    reason = db.Column(db.String(1000), nullable=False)
    period_start = db.Column(db.Date)
    period_end = db.Column(db.Date)
    status = db.Column(db.String(20), nullable=False, default='active', server_default='active', index=True)
    authorized_by = db.Column(db.String(150), nullable=False)
    authorized_role = db.Column(db.String(30), nullable=False)
    authorized_user_id = db.Column(db.Integer)
    approved_at = db.Column(db.DateTime, nullable=False)
    credit_payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='RESTRICT'))    # waiver credit row
    override_id = db.Column(db.Integer, db.ForeignKey('enrollment_overrides.id', ondelete='RESTRICT'))
    closed_by = db.Column(db.String(150))
    closed_at = db.Column(db.DateTime)
    close_reason = db.Column(db.String(500))

    __table_args__ = (_INNODB,)


class CashReconciliation(db.Model):
    """2026-12: a cashier's end-of-day count compared with the recorded collections."""
    __tablename__ = 'cash_reconciliations'

    id = db.Column(db.Integer, primary_key=True)
    collection_date = db.Column(db.Date, nullable=False, index=True)
    cashier_username = db.Column(db.String(150), nullable=False)
    expected_cash = db.Column(db.Numeric(12, 2), nullable=False)
    counted_cash = db.Column(db.Numeric(12, 2), nullable=False)
    variance = db.Column(db.Numeric(12, 2), nullable=False)
    expected_total = db.Column(db.Numeric(12, 2), nullable=False)       # every method
    payment_count = db.Column(db.Integer, nullable=False)
    notes = db.Column(db.String(500))
    recorded_by = db.Column(db.String(150), nullable=False)
    recorded_role = db.Column(db.String(30), nullable=False)
    recorded_at = db.Column(db.DateTime, nullable=False)

    __table_args__ = (db.UniqueConstraint('collection_date', 'cashier_username', name='uq_reconciliation_day_cashier'), _INNODB)


FINANCE_2026_12_TABLES = ['down_payment_rules', 'down_payment_requirements', 'financial_exceptions',
                          'cash_reconciliations']


# =========================================================
# PHASE 6: PGPC-YY-NNNN ENROLLMENT CONTROL NUMBERS
# =========================================================

class ControlNumberSequence(db.Model):
    """One counter per prefix and school-year code (e.g. PGPC / 26). Locked with
    SELECT ... FOR UPDATE while a number is issued, so numbers are never shared."""
    __tablename__ = 'control_number_sequences'

    id = db.Column(db.Integer, primary_key=True)
    prefix = db.Column(db.String(10), nullable=False, default='PGPC', server_default='PGPC')
    year_code = db.Column(db.String(2), nullable=False)            # '26' for 2026-2027
    school_year = db.Column(db.String(9))                          # '2026-2027' (for display)
    last_number = db.Column(db.Integer, nullable=False, default=0, server_default=_sa.text('0'))
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp())

    __table_args__ = (db.UniqueConstraint('prefix', 'year_code', name='uq_control_sequence'), _INNODB)


class ControlNumber(db.Model):
    """Register of every control number issued. Rows are never deleted or reused:
    one number per student and term, kept even if the check-in is undone."""
    __tablename__ = 'control_numbers'

    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.String(30), nullable=False, unique=True)
    sequence_id = db.Column(db.Integer, db.ForeignKey('control_number_sequences.id', ondelete='RESTRICT'), nullable=False, index=True)
    seq = db.Column(db.Integer, nullable=False)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='RESTRICT'), nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    registration_form_id = db.Column(db.Integer, db.ForeignKey('registration_forms.id', ondelete='RESTRICT'), index=True)
    issued_by = db.Column(db.String(150), nullable=False)
    issued_role = db.Column(db.String(30))
    issued_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    source = db.Column(db.String(20), nullable=False, default='check_in', server_default='check_in')   # check_in / backfill

    __table_args__ = (db.UniqueConstraint('student_user_id', 'academic_term_id', name='uq_control_number_term'),
                      db.UniqueConstraint('sequence_id', 'seq', name='uq_control_number_seq'), _INNODB)


CONTROL_TABLES = ['control_number_sequences', 'control_numbers']


# =========================================================
# PHASE 7: GRADE VISIBILITY (release per term / program, holds)
# =========================================================

class GradeRelease(db.Model):
    """Whether students may see the registrar's grades (student_grades) of a term.

    program_key '' = every program; a program id = an override for that program.
    Terms are keyed by the same strings student_grades uses (academic_year, semester)."""
    __tablename__ = 'grade_releases'

    id = db.Column(db.Integer, primary_key=True)
    academic_year = db.Column(db.String(20), nullable=False)
    semester = db.Column(db.String(50), nullable=False)
    program_key = db.Column(db.String(50), nullable=False, default='', server_default='')
    is_released = db.Column(db.Boolean, nullable=False, default=False, server_default=_sa.text('0'))
    released_by = db.Column(db.String(150))
    released_at = db.Column(db.DateTime)
    withheld_by = db.Column(db.String(150))
    withheld_at = db.Column(db.DateTime)
    reason = db.Column(db.String(500))
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp())

    __table_args__ = (db.UniqueConstraint('academic_year', 'semester', 'program_key', name='uq_grade_release'), _INNODB)


class GradeHold(db.Model):
    """A registrar hold on one student's grades (one term, or every term when academic_year is '').
    Lifting keeps the row."""
    __tablename__ = 'grade_holds'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False, index=True)
    academic_year = db.Column(db.String(20), nullable=False, default='', server_default='')
    semester = db.Column(db.String(50), nullable=False, default='', server_default='')
    reason = db.Column(db.String(500), nullable=False)
    placed_by = db.Column(db.String(150), nullable=False)
    placed_role = db.Column(db.String(30))
    placed_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    lifted_by = db.Column(db.String(150))
    lifted_at = db.Column(db.DateTime)
    lift_reason = db.Column(db.String(500))

    __table_args__ = (_INNODB,)


GRADE_TABLES = ['grade_releases', 'grade_holds']


# =========================================================
# PHASE 8: SECTION ARCHIVING (instead of deleting sections that have history)
# =========================================================

class SectionArchive(db.Model):
    """Archive state of a section. Archiving sets sections.is_active = 0 (hidden from
    new enrollment and section pickers) and remembers who, when and why; restoring
    puts back the previous is_active. One row per section; history is in the audit log."""
    __tablename__ = 'section_archives'

    id = db.Column(db.Integer, primary_key=True)
    section_id = db.Column(db.Integer, db.ForeignKey('sections.id', ondelete='RESTRICT'), nullable=False, unique=True)
    is_archived = db.Column(db.Boolean, nullable=False, default=True, server_default=_sa.text('1'))
    was_active = db.Column(db.Boolean)
    reason = db.Column(db.String(500), nullable=False)
    archived_by = db.Column(db.String(150), nullable=False)
    archived_role = db.Column(db.String(30))
    archived_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    restored_by = db.Column(db.String(150))
    restored_at = db.Column(db.DateTime)
    restore_reason = db.Column(db.String(500))

    __table_args__ = (_INNODB,)


SECTION_TABLES = ['section_archives']


# =========================================================
# ENROLLMENT DOWN PAYMENTS (paid before the term's fees exist)
# =========================================================

class DownPayment(db.Model):
    """A payment taken before enrollment, not yet on a charge (payments.assessment_id NULL).

    It counts toward the enrollment payment policy and the term balance at once, and is
    applied to the student's Tuition Fee charge as soon as that charge exists (form
    finalized) and at the latest at check-in: the payment row then points to the charge
    (same amount, same receipt, verification kept). status: held / applied / reversed."""
    __tablename__ = 'down_payments'

    id = db.Column(db.Integer, primary_key=True)
    payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='RESTRICT'), nullable=False, unique=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False, index=True)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='RESTRICT'), nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='held', server_default='held')
    applied_assessment_id = db.Column(db.Integer, db.ForeignKey('assessments.id', ondelete='RESTRICT'))
    applied_by = db.Column(db.String(150))
    applied_at = db.Column(db.DateTime)
    created_by = db.Column(db.String(150), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


DOWN_PAYMENT_TABLES = ['down_payments']


class DownPaymentGuard(db.Model):
    """2026-11 audit (2.1): at most ONE valid enrollment down payment per student and term,
    enforced by the primary key. The row is removed when that down payment is reversed
    (the down_payments / payments rows themselves are never deleted)."""
    __tablename__ = 'down_payment_guards'

    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='CASCADE'), primary_key=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='CASCADE'), primary_key=True)
    payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='CASCADE'), nullable=False, unique=True)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


class PaymentRevision(db.Model):
    """2026-11 audit (2.2): a corrected payment amount. The original payment is kept, a
    contra entry reverses it (payment_reversals) and the corrected amount is a new payment.
    This row ties the three together with the previous/revised amount, reason, user, time."""
    __tablename__ = 'payment_revisions'

    id = db.Column(db.Integer, primary_key=True)
    original_payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='RESTRICT'), nullable=False, unique=True)
    reversal_payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='RESTRICT'), nullable=False, unique=True)
    new_payment_id = db.Column(db.Integer, db.ForeignKey('payments.id', ondelete='RESTRICT'), nullable=False, unique=True)
    previous_amount = db.Column(db.Numeric(12, 2), nullable=False)
    revised_amount = db.Column(db.Numeric(12, 2), nullable=False)
    reason = db.Column(db.String(255), nullable=False)
    revised_by = db.Column(db.String(150), nullable=False)
    revised_role = db.Column(db.String(30))
    revised_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


class FormDraft(db.Model):
    """2026-11 audit (6.1): server-side autosave of a student's admission/enrollment form.
    One draft per student account and form; deleted when the form is submitted."""
    __tablename__ = 'form_drafts'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='CASCADE'), nullable=False)
    form_key = db.Column(db.String(40), nullable=False)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='CASCADE'), nullable=True)
    data = db.Column(db.Text, nullable=False)
    revision = db.Column(db.Integer, nullable=False, default=1, server_default=_sa.text('1'))
    updated_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (db.UniqueConstraint('student_user_id', 'form_key', name='uq_form_draft'), _INNODB)


class DocumentHistory(db.Model):
    """2026-11 audit (5): the previous file of a student document column, kept when the
    document is replaced (the applicants row only holds the current file)."""
    __tablename__ = 'document_history'

    id = db.Column(db.Integer, primary_key=True)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='CASCADE'), nullable=False, index=True)
    column_prefix = db.Column(db.String(60), nullable=False)
    file_data = db.Column(db.LargeBinary(length=16777215), nullable=False)
    filename = db.Column(db.String(255))
    mimetype = db.Column(db.String(100))
    replaced_by = db.Column(db.String(150), nullable=False)
    replaced_role = db.Column(db.String(30))
    replaced_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


AUDIT_2026_TABLES = ['down_payment_guards', 'payment_revisions', 'form_drafts', 'document_history']


# =========================================================
# FEE DESCRIPTIONS (the dropdown of the batch assessment form)
# =========================================================

class FeeDescription(db.Model):
    """Names Accounting allows for fee rules ("Tuition Fee", "Laboratory Fee", ...).
    Hidden names stay for history; existing rules and charges are never renamed.

    2026-12: `amount` is the fee's saved amount, used to fill in (and pre-fill) the Amount
    field of the batch assessment form. It is editable by Accounting and never rewrites a
    fee rule or an official charge by itself - each rule still has its own amount."""
    __tablename__ = 'fee_descriptions'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False, unique=True)
    amount = db.Column(db.Numeric(12, 2), nullable=False, default=0, server_default=_sa.text('0'))
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default=_sa.text('1'))
    created_by = db.Column(db.String(150), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)

    __table_args__ = (_INNODB,)


FEE_DESCRIPTION_TABLES = ['fee_descriptions']


class ProgramObjective(db.Model):
    __tablename__ = 'program_objectives'

    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id'), nullable=False)
    objective_text = db.Column(db.Text, nullable=False)


class ProgramCareer(db.Model):
    __tablename__ = 'program_careers'

    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id'), nullable=False)
    career_text = db.Column(db.String(255), nullable=False)


class ProgramCourse(db.Model):
    __tablename__ = 'program_courses'

    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id'), nullable=False)
    course_code = db.Column(db.String(50))
    course_name = db.Column(db.String(255), nullable=False)
    course_description = db.Column(db.Text)


# =========================================================
# USERS (faculty, system/staff, student)
# =========================================================

class User(UserMixin, db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), index=True, unique=True, nullable=True)
    email = db.Column(db.String(120), index=True, unique=True, nullable=False)
    password_hash = db.Column(db.String(256))
    role = db.Column(db.String(20), nullable=False, default='faculty')
    status = db.Column(db.String(20), nullable=False, default='pending')
    full_name = db.Column(db.String(150), nullable=False)
    contact_number = db.Column(db.String(20))
    department = db.Column(db.String(100))

    # Identity is unified here: deans/teachers and admission staff all live in
    # `users`.  `system` says which portal an account belongs to ('faculty' or
    # 'admission'); the two login pages stay separate.  The deans also run the
    # grading screens, so there is no separate grading administrator.
    system = db.Column(db.String(20), nullable=False, default='faculty')
    can_edit = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    # Legacy credential kept when a merged account had a different password in
    # the old system_users table, so both existing passwords keep working.
    password_hash_alt = db.Column(db.String(256))

    baccalaureate_degree = db.Column(db.String(150))
    baccalaureate_year_grad = db.Column(db.Integer)
    highest_edu_attainment = db.Column(db.String(150))
    highest_edu_year_grad = db.Column(db.String(20))
    industry_experience = db.Column(db.Text)
    is_licensed = db.Column(db.Boolean, default=False)
    major = db.Column(db.String(100))
    subjects_taught = db.Column(db.Text)

    otp = db.Column(db.String(6))
    otp_expiration = db.Column(db.DateTime)
    hourly_rate = db.Column(db.Float, default=0.0)

    expertise_type = db.Column(db.String(10))
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id'))

    program = db.relationship('Program', backref='major_faculty')
    teaching_loads = db.relationship('TeachingLoad', backref='teacher', lazy='dynamic', cascade="all, delete-orphan")

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
        self.password_hash_alt = None

    def check_password(self, password):
        for stored in (self.password_hash, self.password_hash_alt):
            if not stored:
                continue
            try:
                if check_password_hash(stored, password):
                    return True
            except (ValueError, TypeError):
                continue
        return False

    @property
    def name(self):
        # Templates written against the old SystemUser model read ``.name``.
        return self.full_name

    @property
    def is_approved(self):
        return True

    # Round 4: account states that may NOT sign in (self-registered, e-mail not yet
    # verified, or verified but still waiting for the dean's approval).
    # 2026-12-H (CR-5): 'inactive' = deactivated by the administrator (records stay, no sign-in)
    UNAPPROVED_STATUSES = ('unverified', 'pending', 'inactive')

    @property
    def may_sign_in(self):
        return (self.status or '').strip().lower() not in self.UNAPPROVED_STATUSES

    def generate_otp(self):
        # Round 4: cryptographic randomness (random.randint is predictable)
        self.otp = f'{secrets.randbelow(900000) + 100000}'
        self.otp_expiration = datetime.utcnow() + timedelta(minutes=10)
        return self.otp

    def verify_otp(self, user_otp):
        if (self.otp and self.otp_expiration and self.otp_expiration > datetime.utcnow()
                and hmac.compare_digest(str(self.otp), str(user_otp or '').strip())):
            self.otp = None
            self.otp_expiration = None
            return True
        return False

    def get_id(self):
        # Security review 2026-12-18 (L-2): the id Flask-Login keeps in the session and in the
        # 14-day "remember me" cookie carries a password fingerprint, so changing or resetting
        # the password signs out every copy of an old cookie.
        return '%s:%s' % (self.id, self._password_fingerprint())

    def _password_fingerprint(self):
        # Changes whenever the password changes, so a reset link works only once.
        return hashlib.sha256((self.password_hash or '').encode('utf-8')).hexdigest()[:16]

    def get_reset_password_token(self, expires_sec=1800):
        s = Serializer(current_app.config['SECRET_KEY'])
        return s.dumps({'user_id': self.id, 'pw': self._password_fingerprint()})

    @staticmethod
    def verify_reset_password_token(token, expires_sec=1800):
        s = Serializer(current_app.config['SECRET_KEY'])
        try:
            data = s.loads(token, max_age=expires_sec)
        except Exception:
            return None
        user = User.query.get(data.get('user_id'))
        if user is None or not hmac.compare_digest(str(data.get('pw', '')), user._password_fingerprint()):
            return None          # already used (password changed since) or a pre-round-4 token
        return user

    def __repr__(self):
        return f'<User {self.full_name}>'


@login_manager.user_loader
def load_user(user_id):
    # Single identity table: no more "users first, then system_users" fallback,
    # which used to resolve system_users.id=1 to users.id=1 (the wrong person).
    # Security review 2026-12-18 (L-2): "<id>:<password fingerprint>". A bare "<id>" can only come from
    # a session issued before this change (at most 12 h old): remember-me cookies of that time are
    # no longer read at all, because the cookie was renamed (security.REMEMBER_COOKIE_NAME).
    raw = str(user_id or '')
    uid, _, fingerprint = raw.partition(':')
    try:
        user = User.query.get(int(uid))
    except (TypeError, ValueError):
        return None
    if user is not None and fingerprint and not hmac.compare_digest(fingerprint, user._password_fingerprint()):
        return None          # the password changed since this session / cookie was issued
    # Round 4: an account that is not (or no longer) approved is signed out on its next request
    if user is not None and not user.may_sign_in:
        return None
    return user


class SystemUser(UserMixin, db.Model):
    """Deprecated: accounts now live in `users`.

    Kept only so the pre-migration `system_users` table still maps during a
    rollback. Nothing in the app should create or query this model any more.
    """

    __tablename__ = 'system_users'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    password = db.Column('password', db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)
    full_name = db.Column(db.String(100))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    can_edit = db.Column(db.Boolean, default=True)
    department = db.Column(db.String(100))
    email = db.Column(db.String(100))
    system = db.Column(db.String(20), default='admission')

    @property
    def name(self):
        return self.full_name

    @property
    def is_approved(self):
        return True

    def set_password(self, password):
        from werkzeug.security import generate_password_hash
        self.password = generate_password_hash(password)

    def check_password(self, password):
        from werkzeug.security import check_password_hash
        if not self.password:
            return False
        try:
            return check_password_hash(self.password, password)
        except Exception:
            return False


class StudentUser(db.Model):
    __tablename__ = 'student_users'

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    otp_code = db.Column(db.String(10))
    otp_expiry = db.Column(db.DateTime)
    is_verified = db.Column(db.Boolean, default=False, nullable=False)
    student_type = db.Column(db.String(10), default='new', nullable=False)
    old_student_id = db.Column(db.String(255))
    reset_token = db.Column(db.String(128))
    reset_token_expiry = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), nullable=False)
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp(), nullable=False)


class Applicant(db.Model):
    __tablename__ = 'applicants'

    applicant_id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id'), nullable=False)
    program_choice = db.Column(db.String(255))
    last_name = db.Column(db.String(100), nullable=False)
    first_name = db.Column(db.String(100), nullable=False)
    middle_name = db.Column(db.String(100))
    date_of_birth = db.Column(db.Date, nullable=False)
    place_of_birth = db.Column(db.Text)
    sex = db.Column(db.String(20), nullable=False)
    civil_status = db.Column(db.String(50), nullable=False)
    religion = db.Column(db.String(100), nullable=False)
    citizenship = db.Column(db.String(100), nullable=False)
    mobile_number = db.Column(db.String(30), nullable=False)
    email_address = db.Column(db.String(255), nullable=False)
    permanent_address_street_barangay = db.Column(db.Text)
    permanent_address_city_municipality = db.Column(db.String(100), nullable=False)
    permanent_address_province = db.Column(db.String(100), nullable=False)
    permanent_address_postal_code = db.Column(db.String(20), nullable=False)
    cultural_minority_group = db.Column(db.Text)
    physical_disability = db.Column(db.Text)
    control_number = db.Column(db.String(50), unique=True)
    permit_control_no = db.Column(db.String(50), unique=True)
    old_student_id = db.Column(db.String(255))
    permit_exam_date = db.Column(db.Date)
    permit_exam_time = db.Column(db.String(100))
    permit_testing_room = db.Column(db.String(100))
    date_of_application = db.Column(db.Date, nullable=False)
    academic_year = db.Column(db.String(20), nullable=False)
    average_family_income = db.Column(db.String(100), nullable=False)
    father_name = db.Column(db.String(255))
    father_occupation = db.Column(db.String(100))
    father_company_address = db.Column(db.Text)
    father_contact_number = db.Column(db.String(30))
    mother_maiden_name = db.Column(db.String(255))
    mother_occupation = db.Column(db.String(100))
    mother_company_address = db.Column(db.Text)
    mother_contact_number = db.Column(db.String(30))
    guardian_name = db.Column(db.String(255), nullable=False)
    guardian_occupation = db.Column(db.String(100), nullable=False)
    guardian_company_address = db.Column(db.Text)
    guardian_contact_number = db.Column(db.String(30), nullable=False)
    senior_high_school = db.Column(db.Text)
    senior_high_school_address = db.Column(db.Text)
    senior_high_school_track_strand = db.Column(db.String(100), nullable=False)
    senior_high_school_year_from = db.Column(db.String(10), nullable=False)
    senior_high_school_year_to = db.Column(db.String(10), nullable=False)
    tertiary_school = db.Column(db.Text)
    tertiary_school_address = db.Column(db.Text)
    tertiary_course = db.Column(db.Text)
    tertiary_year_from = db.Column(db.String(10))
    tertiary_year_to = db.Column(db.String(10))
    photo = _sa_orm.deferred(db.Column(_DOC_BLOB))
    photo_mimetype = db.Column(db.String(100))
    shs_diploma_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    shs_diploma_filename = db.Column(db.String(255))
    shs_diploma_mimetype = db.Column(db.String(100))
    shs_card_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    shs_card_filename = db.Column(db.String(255))
    shs_card_mimetype = db.Column(db.String(100))
    birth_certificate_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    birth_certificate_filename = db.Column(db.String(255))
    birth_certificate_mimetype = db.Column(db.String(100))
    application_status = db.Column(db.String(50), default='Pending', nullable=False)
    original_enrollment_status = db.Column(db.String(50))
    original_academic_term = db.Column(db.String(100))
    exam_status = db.Column(db.String(50))
    admin_notes = db.Column(db.Text)
    agreements = db.Column(db.String(10), nullable=False)
    final_submission_date = db.Column(db.Date, nullable=False)
    submitted_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), nullable=False)
    decision_date = db.Column(db.DateTime)
    last_updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp(), nullable=False)
    enrollment_year_level = db.Column(db.String(20))
    enrollment_semester = db.Column(db.String(20))
    enrollment_student_type = db.Column(db.String(20))
    inventory_gender = db.Column(db.String(255))
    inventory_age = db.Column(db.String(50))
    inventory_religion = db.Column(db.String(255))
    inventory_complete_address = db.Column(db.Text)
    inventory_mobile_number = db.Column(db.String(255))
    inventory_facebook_account = db.Column(db.Text)
    inventory_interest_hobbies = db.Column(db.Text)
    inventory_health_condition = db.Column(db.Text)
    inventory_pre_elementary_school = db.Column(db.Text)
    inventory_pre_elementary_dates = db.Column(db.String(255))
    inventory_pre_elementary_awards = db.Column(db.Text)
    inventory_elementary_school = db.Column(db.Text)
    inventory_elementary_dates = db.Column(db.String(255))
    inventory_elementary_awards = db.Column(db.Text)
    inventory_secondary_school = db.Column(db.Text)
    inventory_secondary_dates = db.Column(db.String(255))
    inventory_secondary_awards = db.Column(db.Text)
    inventory_vocational_school = db.Column(db.Text)
    inventory_vocational_dates = db.Column(db.String(255))
    inventory_vocational_awards = db.Column(db.Text)
    inventory_father_name = db.Column(db.String(255))
    inventory_father_age = db.Column(db.String(50))
    inventory_father_status = db.Column(db.String(255))
    inventory_father_education = db.Column(db.Text)
    inventory_father_occupation = db.Column(db.Text)
    inventory_father_contact = db.Column(db.String(255))
    inventory_mother_name = db.Column(db.String(255))
    inventory_mother_age = db.Column(db.String(50))
    inventory_mother_status = db.Column(db.String(255))
    inventory_mother_education = db.Column(db.Text)
    inventory_mother_occupation = db.Column(db.Text)
    inventory_mother_contact = db.Column(db.String(255))
    inventory_parents_marital_status = db.Column(db.String(255))
    inventory_number_of_children = db.Column(db.String(50))
    inventory_number_of_brothers = db.Column(db.String(50))
    inventory_number_of_sisters = db.Column(db.String(50))
    inventory_guardian_name = db.Column(db.String(255))
    inventory_guardian_relationship = db.Column(db.Text)
    inventory_guardian_contact = db.Column(db.String(255))
    inventory_family_income = db.Column(db.String(255))
    inventory_favorite_colors = db.Column(db.Text)
    inventory_favorite_sports = db.Column(db.Text)
    inventory_favorite_foods = db.Column(db.Text)
    inventory_family_description = db.Column(db.Text)
    inventory_emergency_contact_name = db.Column(db.String(255))
    inventory_emergency_contact_number = db.Column(db.String(255))
    inventory_emergency_contact_relationship = db.Column(db.String(255))
    enrollment_good_moral_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    enrollment_good_moral_filename = db.Column(db.String(255))
    enrollment_good_moral_mimetype = db.Column(db.String(100))
    enrollment_psa_birth_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    enrollment_psa_birth_filename = db.Column(db.String(255))
    enrollment_psa_birth_mimetype = db.Column(db.String(100))
    enrollment_photos_2x2_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    enrollment_photos_2x2_filename = db.Column(db.String(255))
    enrollment_photos_2x2_mimetype = db.Column(db.String(100))
    enrollment_entrance_fee_proof_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    enrollment_entrance_fee_proof_filename = db.Column(db.String(255))
    enrollment_entrance_fee_proof_mimetype = db.Column(db.String(100))
    enrollment_voters_id_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    enrollment_voters_id_filename = db.Column(db.String(255))
    enrollment_voters_id_mimetype = db.Column(db.String(100))
    enrollment_cbs_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    enrollment_cbs_filename = db.Column(db.String(255))
    enrollment_cbs_mimetype = db.Column(db.String(100))
    enrollment_brgy_cert_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    enrollment_brgy_cert_filename = db.Column(db.String(255))
    enrollment_brgy_cert_mimetype = db.Column(db.String(100))
    # NOTE (P1-03): the columns enrollment_shs_card_{file,filename,mimetype} and
    # enrollment_shs_diploma_{file,filename,mimetype} exist in the database
    # (full.sql / migration 0001) but are intentionally NOT mapped here. They are
    # read and written only by raw SQL in auth.py. Mapping them would make every
    # Applicant ORM query fail on a database where `scripts/migrate.py apply`
    # has not been run yet (deferred() does not cover Query.count()).
    is_approved_by_president = db.Column(db.Boolean, default=False, nullable=False)
    president_approval_date = db.Column(db.DateTime)
    is_approved_by_accounting = db.Column(db.Boolean, default=False, nullable=False)
    accounting_approval_date = db.Column(db.DateTime)
    is_approved_by_dean = db.Column(db.Boolean, default=False, nullable=False)
    dean_approval_date = db.Column(db.DateTime)
    section_id = db.Column(db.Integer, db.ForeignKey('sections.id'))
    pwd_id_file = _sa_orm.deferred(db.Column(_DOC_BLOB))
    pwd_id_filename = db.Column(db.String(255))
    pwd_id_mimetype = db.Column(db.String(100))
    is_section_permanent = db.Column(db.Boolean, default=False)
    organization = db.Column(db.String(100))

    @property
    def student_number(self):
        return self.old_student_id

    @property
    def id(self):
        return self.applicant_id

    @property
    def name(self):
        if self.middle_name and self.middle_name.strip():
            return f"{self.last_name}, {self.first_name} {self.middle_name[0]}."
        return f"{self.last_name}, {self.first_name}"

    def calculate_gwa(self, year, semester):
        grades = [g for g in self.grades if g.subject.year_level == year and g.subject.semester == semester]
        total_points, total_units = 0, 0
        for g in grades:
            if g.final_grade_point:
                point = g.final_grade_point
                if point <= 3.0:
                    total_points += point * float(g.subject.units)
                    total_units += float(g.subject.units)
        return round(total_points / total_units, 2) if total_units > 0 else 0.00


class ApplicationMessage(db.Model):
    __tablename__ = 'application_messages'

    id = db.Column(db.Integer, primary_key=True)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id'), nullable=False)
    sender_type = db.Column(db.String(20), nullable=False)
    sender_name = db.Column(db.String(255))
    admin_role = db.Column(db.String(20))
    message_text = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    # migration 0013: who sent it, 15-minute edit and soft delete (website/messaging.py)
    sender_user_id = db.Column(db.Integer)          # student_users.id or system_users.id, by sender_type
    edited_at = db.Column(db.DateTime)
    deleted_at = db.Column(db.DateTime)
    deleted_by = db.Column(db.String(150))


class StudentGrade(db.Model):
    __tablename__ = 'student_grades'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    grade = db.Column(db.Numeric(4, 2))
    remarks = db.Column(db.String(20), nullable=False)
    academic_year = db.Column(db.String(20), nullable=False)
    semester = db.Column(db.String(50), nullable=False)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), nullable=False)
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp(), nullable=False)
    percentage = db.Column(db.Integer)

    __table_args__ = (
        db.UniqueConstraint('student_user_id', 'subject_id', 'academic_year', 'semester', name='uq_student_grades'),
    )


class SystemSetting(db.Model):
    __tablename__ = 'system_settings'

    key = db.Column('setting_key', db.String(50), primary_key=True)
    value = db.Column('setting_value', db.String(255), nullable=False)

    def __repr__(self):
        return f'<SystemSetting {self.key}={self.value}>'


class AuthThrottle(db.Model):
    """Round 4: failed sign-in / OTP / e-mail counters (website/security.py).
    The key is a hash; no e-mail address or username is stored here."""
    __tablename__ = 'auth_throttle'

    throttle_key = db.Column(db.String(64), primary_key=True)
    failures = db.Column(db.Integer, nullable=False, default=0, server_default=_sa.text('0'))
    window_started = db.Column(db.DateTime, nullable=False, server_default=_sa.func.now())
    locked_until = db.Column(db.DateTime)


class GradingSettings(db.Model):
    __tablename__ = 'grading_settings'

    id = db.Column(db.Integer, primary_key=True)
    active_school_year = db.Column(db.String(20), nullable=False, default='2024-2025')
    active_semester = db.Column(db.String(20), nullable=False, default='1st Semester')


# =========================================================
# TEACHING / SCHEDULING (FACULTY SYSTEM)
# =========================================================

class TeachingLoad(db.Model):
    __tablename__ = 'teaching_loads'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    course_code = db.Column(db.String(20), nullable=False)
    course_description = db.Column(db.String(200))
    section = db.Column(db.String(20), nullable=False)
    day = db.Column(db.String(20), nullable=False)
    time_start = db.Column(db.Time, nullable=False)
    time_end = db.Column(db.Time, nullable=False)
    room = db.Column(db.String(20))
    school_year = db.Column(db.String(9), index=True)
    is_published = db.Column(db.Boolean, default=True, nullable=False)

    def to_dict(self):
        return {
            'id': self.id,
            'user_id': self.user_id,
            'course_code': self.course_code,
            'course_description': self.course_description,
            'section': self.section,
            'day': self.day,
            'time_start': self.time_start.strftime('%H:%M:%S'),
            'time_end': self.time_end.strftime('%H:%M:%S'),
            'room': self.room,
            'teacher': {'full_name': self.teacher.full_name}
        }

    def __repr__(self):
        return f'<TeachingLoad {self.course_code} - {self.section}>'


class TeachingLoadTerm(db.Model):
    """Term (and curriculum) a teaching load was scheduled for.

    `teaching_loads` predates versioned curricula and has no semester column;
    its semester used to be inferred from the `courses` row of the subject.
    New-curriculum subjects do not always exist in `courses` (or are placed in
    a different term there), so each load scheduled through the section
    schedule page records its term here. Legacy loads have no row and keep
    falling back to their course row.
    """
    __tablename__ = 'teaching_load_terms'
    __table_args__ = (_INNODB,)

    teaching_load_id = db.Column(db.Integer, db.ForeignKey('teaching_loads.id', ondelete='CASCADE'), primary_key=True)
    semester = db.Column(db.Integer, nullable=False, index=True)
    curriculum_version_id = db.Column(db.Integer, db.ForeignKey('curriculum_versions.id', ondelete='SET NULL'), index=True)

    version = db.relationship('CurriculumVersion')
    load = db.relationship('TeachingLoad')


class DeanProgram(db.Model):
    """The programs a dean holds (set in User Management). A dean sees and manages only these programs.

    A dean without rows here falls back to the fixed department list (permissions.DEPARTMENT_PROGRAMS).
    """
    __tablename__ = 'dean_programs'
    __table_args__ = (_INNODB,)

    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id', ondelete='CASCADE'), primary_key=True,
                           index=True)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())

    program = db.relationship('Program')


class AutoScheduleFixedDay(db.Model):
    """Automatic Assign: the day a subject is always scheduled on in a program (e.g. NSTP 2 on Saturday), as chosen
    in the wizard. One row per program and subject; a section's manual schedule is never changed by it."""
    __tablename__ = 'auto_schedule_fixed_days'
    __table_args__ = (_INNODB,)

    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id', ondelete='CASCADE'), primary_key=True)
    code_key = db.Column(db.String(30), primary_key=True)           # normalized subject code, e.g. "NSTP2"
    day = db.Column(db.String(10), nullable=False)
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)


class AutoScheduleRun(db.Model):
    """One saved Automatic Assign of a section: the wizard's settings (to run it again) and who saved it when.
    `undone_at` is set when "Undo last Automatic Assign" removed its drafts."""
    __tablename__ = 'auto_schedule_runs'
    __table_args__ = (db.Index('ix_auto_schedule_runs_section', 'section', 'school_year', 'semester'), _INNODB)

    id = db.Column(db.Integer, primary_key=True)
    program_id = db.Column(db.String(50), db.ForeignKey('programs.program_id', ondelete='CASCADE'), nullable=False)
    section = db.Column(db.String(20), nullable=False)               # the schedule label, e.g. "BSCS 1A"
    school_year = db.Column(db.String(9), nullable=False)
    semester = db.Column(db.Integer, nullable=False)
    settings = db.Column(db.Text, nullable=False)                    # JSON of the wizard (no placements)
    created_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, nullable=False)
    undone_at = db.Column(db.DateTime)
    undone_by = db.Column(db.String(150))


class AutoScheduleRunLoad(db.Model):
    """The classes an Automatic Assign run created. A class deleted by hand drops out of its run."""
    __tablename__ = 'auto_schedule_run_loads'
    __table_args__ = (_INNODB,)

    run_id = db.Column(db.Integer, db.ForeignKey('auto_schedule_runs.id', ondelete='CASCADE'), primary_key=True)
    teaching_load_id = db.Column(db.Integer, db.ForeignKey('teaching_loads.id', ondelete='CASCADE'), primary_key=True,
                                 index=True)


class FacultyDuty(db.Model):
    """What a teacher's load sheet holds besides classes: the weekly consultation hour, the advising class,
    and assignments such as "OIC Program Chair - BSMA" (units, but no section, subject or room).
    `teaching_loads` has no place for these; one row per item and term."""
    __tablename__ = 'faculty_duties'
    __table_args__ = (_INNODB,)

    CONSULTATION, ADVISING, ASSIGNMENT = 'consultation', 'advising', 'assignment'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    school_year = db.Column(db.String(9), nullable=False)
    semester = db.Column(db.Integer, nullable=False)
    kind = db.Column(db.String(20), nullable=False)
    title = db.Column(db.String(200))
    days = db.Column(db.String(60))                   # "Monday" or "Thursday/Friday"; empty when the sheet gives none
    time_start = db.Column(db.Time)
    time_end = db.Column(db.Time)
    section = db.Column(db.String(50))
    units = db.Column(db.Numeric(4, 1))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())

    teacher = db.relationship('User')


class Announcement(db.Model):
    __tablename__ = 'announcements'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    content = db.Column(db.Text, nullable=False)
    read_more_link = db.Column(db.String(500))
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), nullable=False)
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp(), nullable=False)
    image_filename = db.Column(db.String(255))
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    timestamp = db.Column(db.DateTime)
    # migration 0013 (website/announcements.py)
    category = db.Column(db.String(50))
    is_important = db.Column(db.Boolean, nullable=False, default=False, server_default=_sa.text('0'))

    def __repr__(self):
        return f'<Announcement {self.title}>'


class TimeSlot(db.Model):
    __tablename__ = 'time_slots'

    id = db.Column(db.Integer, primary_key=True)
    start_time = db.Column(db.Time, nullable=False, unique=True)
    end_time = db.Column(db.Time, nullable=False, unique=True)
    is_default = db.Column(db.Boolean, default=False, nullable=False)

    def __init__(self, start_time, end_time, is_default=False):
        self.start_time = start_time
        self.end_time = end_time
        self.is_default = is_default

    def to_string(self):
        return f"{self.start_time.strftime('%I:%M %p').lstrip('0')}-{self.end_time.strftime('%I:%M %p').lstrip('0')}"

    def __repr__(self):
        return f'<TimeSlot {self.to_string()}>'


class SubstitutionRequest(db.Model):
    __tablename__ = 'substitution_requests'

    id = db.Column(db.Integer, primary_key=True)
    teaching_load_id = db.Column(db.Integer, db.ForeignKey('teaching_loads.id'), nullable=False)
    original_teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    substitute_teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    date_of_absence = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(50), default='pending', nullable=False)
    reason = db.Column(db.Text)
    proof_file = db.Column(db.String(255))
    timestamp = db.Column(db.DateTime, index=True, default=datetime.utcnow)

    teaching_load = db.relationship('TeachingLoad', foreign_keys=[teaching_load_id], backref=db.backref('substitution_requests', cascade="all, delete-orphan"))
    original_teacher = db.relationship('User', foreign_keys=[original_teacher_id])
    substitute_teacher = db.relationship('User', foreign_keys=[substitute_teacher_id])

    def __repr__(self):
        return f'<SubstitutionRequest for {self.teaching_load.course_code} on {self.date_of_absence}>'


class Notification(db.Model):
    __tablename__ = 'notifications'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    substitution_request_id = db.Column(db.Integer, db.ForeignKey('substitution_requests.id'))
    message = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False, nullable=False)
    timestamp = db.Column(db.DateTime, index=True, default=datetime.utcnow)

    user = db.relationship('User', backref='notifications')
    substitution_request = db.relationship('SubstitutionRequest', backref=db.backref('notifications', cascade="all, delete-orphan"))

    def __repr__(self):
        return f'<Notification for {self.user.full_name}>'


class Room(db.Model):
    __tablename__ = 'room'

    id = db.Column(db.Integer, primary_key=True)
    room_name = db.Column(db.String(50), unique=True, nullable=False)

    def __repr__(self):
        return f'<Room {self.room_name}>'


# =========================================================
# ASSESSMENTS / ACCOUNTING / PAYMENTS
# =========================================================

class Assessment(db.Model):
    __tablename__ = 'assessments'

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id'), nullable=False)
    description = db.Column(db.String(255), nullable=False)
    total_amount = db.Column(db.Numeric(10, 2), nullable=False)
    amount_paid = db.Column(db.Numeric(10, 2), default=0.00)
    balance = db.Column(db.Numeric(10, 2), nullable=False)
    status = db.Column(db.String(20), default='unpaid')
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    batch_id = db.Column(db.Integer)


class BatchAssessmentLog(db.Model):
    __tablename__ = 'batch_assessments_log'

    id = db.Column(db.Integer, primary_key=True)
    description = db.Column(db.String(255))
    amount = db.Column(db.Numeric(10, 2))
    target_year = db.Column(db.String(50))
    semester = db.Column(db.String(50))
    course = db.Column(db.String(100))
    year_level = db.Column(db.String(50))
    scope = db.Column(db.String(50))
    student_count = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp(), onupdate=db.func.current_timestamp())


class ChartOfAccount(db.Model):
    __tablename__ = 'chart_of_accounts'

    id = db.Column(db.Integer, primary_key=True)
    account_code = db.Column(db.String(20), nullable=False)
    account_name = db.Column(db.String(200), nullable=False)
    type = db.Column(db.String(30), nullable=False)
    is_active = db.Column(db.Boolean, default=True)


class Payment(db.Model):
    __tablename__ = 'payments'

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id'), nullable=False)
    assessment_id = db.Column(db.Integer, db.ForeignKey('assessments.id'))
    amount_paid = db.Column(db.Numeric(10, 2), nullable=False)
    payment_date = db.Column(db.Date, nullable=False)
    payment_method = db.Column(db.String(50), default='Cash')
    remark = db.Column(db.String(100))
    receipt_number = db.Column(db.String(50))
    cashier_username = db.Column(db.String(100))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())


class OrganizationDiscount(db.Model):
    __tablename__ = 'organization_discounts'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    discount_amount = db.Column(db.Numeric(10, 2), nullable=False, default=0.00)


class StudentDiscountApplied(db.Model):
    __tablename__ = 'student_discounts_applied'

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id'), nullable=False)
    org_discount_id = db.Column(db.Integer, db.ForeignKey('organization_discounts.id'), nullable=False)
    date_applied = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    applied_by = db.Column(db.String(100))


class VoucherReturn(db.Model):
    __tablename__ = 'voucher_returns'

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id'), nullable=False)
    school_year = db.Column(db.String(50))
    semester = db.Column(db.String(50))
    returned_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    returned_by = db.Column(db.String(100))
    amount = db.Column(db.Numeric(10, 2), default=0.00)


class FacultyAvailability(db.Model):
    """When a teacher can teach in a term (2026-12, migration 0049): one row per free window of a day. Set by the
    administrator, a dean or a program chair (website/faculty/availability.py). A teacher with no row for the term is
    available at any time, as before; with rows, a class may be placed only inside one of the windows."""
    __tablename__ = 'faculty_availability'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    school_year = db.Column(db.String(20), nullable=False)
    semester = db.Column(db.Integer, nullable=False)                 # 1, 2 or 3 (summer), as the schedule grid
    day = db.Column(db.String(10), nullable=False)                   # 'Monday' ... 'Saturday', as teaching_loads.day
    time_start = db.Column(db.Time, nullable=False)
    time_end = db.Column(db.Time, nullable=False)
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)

    __table_args__ = (db.Index('ix_faculty_availability_term', 'school_year', 'semester', 'user_id'), _INNODB)


class VoucherNumber(db.Model):
    """The number of a student's printed Garciano voucher for one term (2026-12, migration 0048).

    Keyed like voucher_returns (student, school_year, semester), but kept apart from it: a
    voucher_returns row means "returned" (the Voucher Passed badge, apply_voucher's one-per-term
    check), while OSA assigns the number BEFORE the voucher is returned. OSA (role osa) assigns /
    edits the number; Accounting or the cashier verifies the number on the printed voucher against
    it. No amount is stored here: OSA never sees peso values."""
    __tablename__ = 'voucher_numbers'

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id'), nullable=False)
    school_year = db.Column(db.String(50), nullable=False)
    semester = db.Column(db.String(50), nullable=False)
    voucher_number = db.Column(db.String(60), nullable=False)
    assigned_by = db.Column(db.String(150))
    assigned_role = db.Column(db.String(30))
    assigned_at = db.Column(db.DateTime)
    verified_by = db.Column(db.String(150))
    verified_role = db.Column(db.String(30))
    verified_at = db.Column(db.DateTime)

    __table_args__ = (
        db.UniqueConstraint('student_id', 'school_year', 'semester', name='uq_voucher_number_student_term'),
        db.UniqueConstraint('school_year', 'semester', 'voucher_number', name='uq_voucher_number_term_number'),
        _INNODB,
    )


class JournalEntry(db.Model):
    __tablename__ = 'journal_entries'

    id = db.Column(db.Integer, primary_key=True)
    entry_date = db.Column(db.Date, nullable=False)
    description = db.Column(db.Text)
    reference_number = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    created_by = db.Column(db.Integer)


class JournalLine(db.Model):
    __tablename__ = 'journal_lines'

    id = db.Column(db.Integer, primary_key=True)
    journal_entry_id = db.Column(db.Integer, db.ForeignKey('journal_entries.id'), nullable=False)
    account_id = db.Column(db.Integer, db.ForeignKey('chart_of_accounts.id'), nullable=False)
    debit = db.Column(db.Numeric(15, 2), default=0.00)
    credit = db.Column(db.Numeric(15, 2), default=0.00)


class StudentAssessment(db.Model):
    __tablename__ = 'student_assessments'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id'), nullable=False)
    description = db.Column(db.String(200), nullable=False)
    total_amount = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    amount_paid = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    balance = db.Column(db.Numeric(12, 2), nullable=False, default=0.00)
    status = db.Column(db.String(20), default='unpaid')
    academic_year = db.Column(db.String(20))
    semester = db.Column(db.String(20))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())


class StudentPayment(db.Model):
    __tablename__ = 'student_payments'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id'), nullable=False)
    assessment_id = db.Column(db.Integer, db.ForeignKey('student_assessments.id'))
    receipt_number = db.Column(db.String(60), unique=True, nullable=False)
    amount_paid = db.Column(db.Numeric(12, 2), nullable=False)
    payment_date = db.Column(db.Date, nullable=False)
    payment_method = db.Column(db.String(50))
    remark = db.Column(db.String(100))
    cashier_username = db.Column(db.String(80))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())


class FacultyAssignment(db.Model):
    __tablename__ = 'faculty_assignments'

    id = db.Column(db.Integer, primary_key=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    section_id = db.Column(db.Integer, db.ForeignKey('sections.id'), nullable=False)

    p_max_q1 = db.Column(db.Integer, default=10); p_max_q2 = db.Column(db.Integer, default=10); p_max_q3 = db.Column(db.Integer, default=0)
    p_max_q4 = db.Column(db.Integer, default=0); p_max_q5 = db.Column(db.Integer, default=0)
    p_max_r = db.Column(db.Integer, default=100)
    p_max_act1 = db.Column(db.Integer, default=50); p_max_act2 = db.Column(db.Integer, default=50); p_max_act3 = db.Column(db.Integer, default=50)
    p_max_act4 = db.Column(db.Integer, default=0); p_max_act5 = db.Column(db.Integer, default=0)
    p_max_exam = db.Column(db.Integer, default=100)
    m_max_q1 = db.Column(db.Integer, default=10); m_max_q2 = db.Column(db.Integer, default=0); m_max_q3 = db.Column(db.Integer, default=0)
    m_max_q4 = db.Column(db.Integer, default=0); m_max_q5 = db.Column(db.Integer, default=0)
    m_max_r = db.Column(db.Integer, default=100)
    m_max_act1 = db.Column(db.Integer, default=50); m_max_act2 = db.Column(db.Integer, default=0); m_max_act3 = db.Column(db.Integer, default=0)
    m_max_act4 = db.Column(db.Integer, default=0); m_max_act5 = db.Column(db.Integer, default=0)
    m_max_exam = db.Column(db.Integer, default=100)
    f_max_q1 = db.Column(db.Integer, default=10); f_max_q2 = db.Column(db.Integer, default=0); f_max_q3 = db.Column(db.Integer, default=0)
    f_max_q4 = db.Column(db.Integer, default=0); f_max_q5 = db.Column(db.Integer, default=0)
    f_max_r = db.Column(db.Integer, default=100)
    f_max_act1 = db.Column(db.Integer, default=50); f_max_act2 = db.Column(db.Integer, default=50); f_max_act3 = db.Column(db.Integer, default=50)
    f_max_act4 = db.Column(db.Integer, default=0); f_max_act5 = db.Column(db.Integer, default=0)
    f_max_exam = db.Column(db.Integer, default=100)

    faculty = db.relationship('User', backref='assignments')
    subject = db.relationship('Subject', backref='assignments')
    section = db.relationship('Section', backref='assignments')

    @property
    def p_total_max_q(self): return (self.p_max_q1 or 0) + (self.p_max_q2 or 0) + (self.p_max_q3 or 0) + (self.p_max_q4 or 0) + (self.p_max_q5 or 0)
    @property
    def p_total_max_a(self): return (self.p_max_act1 or 0) + (self.p_max_act2 or 0) + (self.p_max_act3 or 0) + (self.p_max_act4 or 0) + (self.p_max_act5 or 0)
    @property
    def m_total_max_q(self): return (self.m_max_q1 or 0) + (self.m_max_q2 or 0) + (self.m_max_q3 or 0) + (self.m_max_q4 or 0) + (self.m_max_q5 or 0)
    @property
    def m_total_max_a(self): return (self.m_max_act1 or 0) + (self.m_max_act2 or 0) + (self.m_max_act3 or 0) + (self.m_max_act4 or 0) + (self.m_max_act5 or 0)
    @property
    def f_total_max_q(self): return (self.f_max_q1 or 0) + (self.f_max_q2 or 0) + (self.f_max_q3 or 0) + (self.f_max_q4 or 0) + (self.f_max_q5 or 0)
    @property
    def f_total_max_a(self): return (self.f_max_act1 or 0) + (self.f_max_act2 or 0) + (self.f_max_act3 or 0) + (self.f_max_act4 or 0) + (self.f_max_act5 or 0)


class Grade(db.Model):
    __tablename__ = 'grades'

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    faculty_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)

    p_q1 = db.Column(db.Float, default=0); p_q2 = db.Column(db.Float, default=0); p_q3 = db.Column(db.Float, default=0)
    p_q4 = db.Column(db.Float, default=0); p_q5 = db.Column(db.Float, default=0)
    p_act1 = db.Column(db.Float, default=0); p_act2 = db.Column(db.Float, default=0); p_act3 = db.Column(db.Float, default=0)
    p_act4 = db.Column(db.Float, default=0); p_act5 = db.Column(db.Float, default=0)
    p_recit = db.Column(db.Float, default=0); p_exam = db.Column(db.Float, default=0)
    m_q1 = db.Column(db.Float, default=0); m_q2 = db.Column(db.Float, default=0); m_q3 = db.Column(db.Float, default=0)
    m_q4 = db.Column(db.Float, default=0); m_q5 = db.Column(db.Float, default=0)
    m_act1 = db.Column(db.Float, default=0); m_act2 = db.Column(db.Float, default=0); m_act3 = db.Column(db.Float, default=0)
    m_act4 = db.Column(db.Float, default=0); m_act5 = db.Column(db.Float, default=0)
    m_recit = db.Column(db.Float, default=0); m_exam = db.Column(db.Float, default=0)
    f_q1 = db.Column(db.Float, default=0); f_q2 = db.Column(db.Float, default=0); f_q3 = db.Column(db.Float, default=0)
    f_q4 = db.Column(db.Float, default=0); f_q5 = db.Column(db.Float, default=0)
    f_act1 = db.Column(db.Float, default=0); f_act2 = db.Column(db.Float, default=0); f_act3 = db.Column(db.Float, default=0)
    f_act4 = db.Column(db.Float, default=0); f_act5 = db.Column(db.Float, default=0)
    f_recit = db.Column(db.Float, default=0); f_exam = db.Column(db.Float, default=0)

    prelim_grade = db.Column(db.Float)
    midterm_grade = db.Column(db.Float)
    midterm_standing = db.Column(db.Float)
    final_term_grade = db.Column(db.Float)
    final_grade = db.Column(db.Float)
    final_grade_point = db.Column(db.Float)

    student = db.relationship('Applicant', backref=db.backref('grades', lazy=True))
    subject = db.relationship('Subject', backref=db.backref('grades', lazy=True))
    faculty = db.relationship('User', backref=db.backref('grades', lazy=True))

    @property
    def p_quiz_total(self): return (self.p_q1 or 0) + (self.p_q2 or 0) + (self.p_q3 or 0) + (self.p_q4 or 0) + (self.p_q5 or 0)
    @property
    def p_act_total(self): return (self.p_act1 or 0) + (self.p_act2 or 0) + (self.p_act3 or 0) + (self.p_act4 or 0) + (self.p_act5 or 0)
    @property
    def m_quiz_total(self): return (self.m_q1 or 0) + (self.m_q2 or 0) + (self.m_q3 or 0) + (self.m_q4 or 0) + (self.m_q5 or 0)
    @property
    def m_act_total(self): return (self.m_act1 or 0) + (self.m_act2 or 0) + (self.m_act3 or 0) + (self.m_act4 or 0) + (self.m_act5 or 0)
    @property
    def f_quiz_total(self): return (self.f_q1 or 0) + (self.f_q2 or 0) + (self.f_q3 or 0) + (self.f_q4 or 0) + (self.f_q5 or 0)
    @property
    def f_act_total(self): return (self.f_act1 or 0) + (self.f_act2 or 0) + (self.f_act3 or 0) + (self.f_act4 or 0) + (self.f_act5 or 0)
    @property
    def remarks(self):
        if self.final_grade_point is None:
            return "Pending"
        return "Passed" if self.final_grade_point <= 3.0 else "Failed"


# =========================================================
# WEBSITE CONTENT
# =========================================================

class PageContent(db.Model):
    __tablename__ = 'page_content'

    content_key = db.Column(db.String(50), primary_key=True)
    content_value = db.Column(db.Text)


class HeroSlide(db.Model):
    __tablename__ = 'hero_slides'

    id = db.Column(db.Integer, primary_key=True)
    image_filename = db.Column(db.String(255))
    intro_text = db.Column(db.String(255))
    title_text = db.Column(db.String(255))
    highlight_text = db.Column(db.String(255))
    button_text = db.Column(db.String(50), default='Learn More')
    button_link = db.Column(db.String(255), default='#')
    sort_order = db.Column(db.Integer, default=0)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())


class NewsArticle(db.Model):
    __tablename__ = 'news_articles'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    publish_date = db.Column(db.Date)
    image_filename = db.Column(db.String(255))
    description = db.Column(db.Text)
    read_more_link = db.Column(db.String(255))


class FacultyMember(db.Model):
    __tablename__ = 'faculty'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(255), nullable=False)
    image_filename = db.Column(db.String(255))
    category = db.Column(db.String(20), nullable=False)


class FAQ(db.Model):
    __tablename__ = 'faqs'

    id = db.Column(db.Integer, primary_key=True)
    question = db.Column(db.Text, nullable=False)
    answer = db.Column(db.Text, nullable=False)
    sort_order = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())


class StatusRequirement(db.Model):
    __tablename__ = 'status_requirements'

    id = db.Column(db.Integer, primary_key=True)
    status_key = db.Column(db.String(50), nullable=False)
    requirement_text = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())


class StatusUpload(db.Model):
    __tablename__ = 'status_uploads'

    id = db.Column(db.Integer, primary_key=True)
    status_key = db.Column(db.String(50), nullable=False)
    program_id = db.Column(db.String(50))
    file_filename = db.Column(db.String(255), nullable=False)
    display_name = db.Column(db.String(255), nullable=False)
    file_type = db.Column(db.String(50))
    uploaded_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())


class SocialMediaLink(db.Model):
    __tablename__ = 'social_media_links'

    id = db.Column(db.Integer, primary_key=True)
    platform_name = db.Column(db.String(50), nullable=False)
    url = db.Column(db.String(255), nullable=False)
    icon_class = db.Column(db.String(50), nullable=False)


class StudentDownload(db.Model):
    __tablename__ = 'student_downloads'

    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(50), nullable=False)
    title = db.Column(db.String(100), nullable=False)
    filename = db.Column(db.String(255), nullable=False)
    uploaded_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    target_program = db.Column(db.String(100), default='All')
    target_year_level = db.Column(db.String(50), default='All')
    target_section = db.Column(db.String(100), default='All')


class ReceiptLayoutSetting(db.Model):
    __tablename__ = 'receipt_layout_settings'

    field_id = db.Column(db.String(50), primary_key=True)
    top_pos = db.Column(db.String(20), default='0%')
    left_pos = db.Column(db.String(20), default='0%')
    font_size = db.Column(db.String(10), default='14px')
    is_visible = db.Column(db.Boolean, default=True)


# =========================================================
# 2026-12-D ADMIN TOOLS (migrations 0024-0028)
# ---------------------------------------------------------
# New tables only: no existing table gains a column (P1-03), so every
# Applicant / RegistrationForm query keeps working on a server where
# `scripts/migrate.py apply` has not been run yet.
# =========================================================

class FormFieldSetting(db.Model):
    """F1: show/hide, required/optional and editable switch of one field, section or upload of a
    student form. A missing row means the built-in default of website/form_settings.py (= the
    behaviour before this round), so the table may be empty and nothing changes."""
    __tablename__ = 'form_field_settings'

    id = db.Column(db.Integer, primary_key=True)
    form_key = db.Column(db.String(30), nullable=False)          # admission | enrollment | uploads
    field_key = db.Column(db.String(80), nullable=False)
    is_visible = db.Column(db.Boolean, nullable=False, default=True, server_default=_sa.text('1'))
    is_required = db.Column(db.Boolean, nullable=False, default=False, server_default=_sa.text('0'))
    is_editable = db.Column(db.Boolean, nullable=False, default=True, server_default=_sa.text('1'))
    sort_order = db.Column(db.Integer, nullable=False, default=0, server_default=_sa.text('0'))
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())

    __table_args__ = (db.UniqueConstraint('form_key', 'field_key', name='uq_form_field'), _INNODB)


class StudentAssistant(db.Model):
    """F8: a Student Assistant (SA) of one academic term. The term's enrollment down payment is
    waived (required amount 0); tuition and other fees are still assessed. Removing the tag sets
    is_active = 0 (the row is history); payments are never touched."""
    __tablename__ = 'student_assistants'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, db.ForeignKey('student_users.id', ondelete='RESTRICT'), nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False, index=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default=_sa.text('1'))
    remarks = db.Column(db.String(255))
    created_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)

    __table_args__ = (db.UniqueConstraint('student_user_id', 'academic_term_id', name='uq_sa_student_term'), _INNODB)


class SaFeeWaiver(db.Model):
    """2026-12-E (CR-3a): one 'Waiver' credit that keeps a Student Assistant from paying one
    miscellaneous (non-tuition) charge of a term. The charge itself is never changed or deleted;
    the credit is a normal payments row (payment_method 'Waiver', remark 'SA - Misc Fee waived').
    Untagging the SA reverses it with a contra entry (status 'reversed'). No foreign keys on the
    ledger tables, so this table never blocks a correction or an archive."""
    __tablename__ = 'sa_fee_waivers'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, nullable=False, index=True)
    student_assistant_id = db.Column(db.Integer)
    assessment_id = db.Column(db.Integer, nullable=False, index=True)
    payment_id = db.Column(db.Integer, nullable=False, unique=True)
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='active', server_default='active')
    source = db.Column(db.String(30), nullable=False, default='auto', server_default='auto')   # auto | accounting_apply
    created_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    reversal_payment_id = db.Column(db.Integer)
    reversed_by = db.Column(db.String(150))
    reversed_at = db.Column(db.DateTime)
    reverse_reason = db.Column(db.String(255))

    __table_args__ = (_INNODB,)


class ApplicantAddress(db.Model):
    """F9: the permanent address picked from the PSGC lists (region / province / city or
    municipality / barangay, names and codes). The text columns of `applicants`
    (permanent_address_*) are still written in their old format; this row only adds the codes."""
    __tablename__ = 'applicant_addresses'

    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='RESTRICT'), primary_key=True,
                             autoincrement=False)
    region_code = db.Column(db.String(12))
    region_name = db.Column(db.String(120))
    province_code = db.Column(db.String(12))
    province_name = db.Column(db.String(120))
    city_code = db.Column(db.String(12))
    city_name = db.Column(db.String(120))
    barangay_code = db.Column(db.String(12))
    barangay_name = db.Column(db.String(120))
    street = db.Column(db.String(255))
    psgc_edition = db.Column(db.String(40))
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


class ReceiptNumberGuard(db.Model):
    """2026-12-E (BUG-E01): one row per O.R. number taken from now on. The PRIMARY KEY makes a second
    cashier entering the same O.R. number at the same moment wait for the first transaction and then
    fail, which the old SELECT-then-INSERT check could not do. Existing payments are not touched (a
    UNIQUE index on payments.receipt_number needs the duplicate audit to be clean first)."""
    __tablename__ = 'receipt_number_guards'

    receipt_number = db.Column(db.String(50), primary_key=True)
    created_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


class ArchivedStudent(db.Model):
    """2026-12-E (delete fix): a student who cannot be hard-deleted because money was received is
    ARCHIVED instead: hidden from the applications lists and unable to log in, while every payment,
    receipt, O.R. number and report stays exactly as it was. Restoring sets restored_at."""
    __tablename__ = 'archived_students'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, nullable=False, index=True)
    applicant_ids = db.Column(db.String(255))
    student_number = db.Column(db.String(255))
    student_name = db.Column(db.String(255))
    reason = db.Column(db.Text, nullable=False)
    archived_by = db.Column(db.String(150))
    archived_role = db.Column(db.String(30))
    archived_at = db.Column(db.DateTime, server_default=db.func.current_timestamp())
    restored_by = db.Column(db.String(150))
    restored_at = db.Column(db.DateTime)
    restore_reason = db.Column(db.String(1000))

    __table_args__ = (_INNODB,)


class DeletedStudentArchive(db.Model):
    """F10: JSON copy of every row of a deleted student, taken in the same transaction as the
    delete, so it can be investigated or restored by hand. No foreign keys: it outlives the rows."""
    __tablename__ = 'deleted_student_archive'

    id = db.Column(db.Integer, primary_key=True)
    student_user_id = db.Column(db.Integer, index=True)
    applicant_ids = db.Column(db.String(255))
    student_number = db.Column(db.String(255))
    student_name = db.Column(db.String(255))
    reason = db.Column(db.String(1000), nullable=False)
    had_payments = db.Column(db.Boolean, nullable=False, default=False, server_default=_sa.text('0'))
    row_counts = db.Column(db.Text)                       # JSON {table: count}
    payload = db.Column(db.Text().with_variant(_mysql.LONGTEXT(), 'mysql', 'mariadb'), nullable=False)
    deleted_by = db.Column(db.String(150), nullable=False)
    deleted_role = db.Column(db.String(30), nullable=False)
    deleted_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


class RegformPostCheckinChange(db.Model):
    """F11: a finalized registration form reopened AFTER the student was checked in. While
    resolved_at is NULL the student is flagged 'REGFORM changed after check-in' for Accounting and
    the Registrar. Re-finalizing re-assesses the term and fills the resolution columns."""
    __tablename__ = 'regform_post_checkin_changes'

    id = db.Column(db.Integer, primary_key=True)
    registration_form_id = db.Column(db.Integer, db.ForeignKey('registration_forms.id', ondelete='RESTRICT'), nullable=False, index=True)
    student_user_id = db.Column(db.Integer, nullable=False, index=True)
    academic_term_id = db.Column(db.Integer, nullable=False, index=True)
    reason = db.Column(db.String(1000), nullable=False)
    units_before = db.Column(db.Numeric(5, 1))
    assessment_before = db.Column(db.Numeric(12, 2))
    reopened_by = db.Column(db.String(150), nullable=False)
    reopened_role = db.Column(db.String(30))
    reopened_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    units_after = db.Column(db.Numeric(5, 1))
    assessment_after = db.Column(db.Numeric(12, 2))
    resolved_by = db.Column(db.String(150))
    resolved_at = db.Column(db.DateTime)

    __table_args__ = (_INNODB,)


ADMIN_TOOLS_TABLES = ['form_field_settings', 'student_assistants', 'applicant_addresses', 'deleted_student_archive',
                      'regform_post_checkin_changes']


# =========================================================
# ROUND 2026-12-H
# =========================================================

class StatusSnapshot(db.Model):
    """CR-4: what a student's record looked like right before staff set 'Dropped' or 'Not Enrolled'
    (website/admin_tools/status_undo.py). Written in the same transaction as the change; one batch_id per
    staff action. Never deleted; an undo fills the undone_* columns."""
    __tablename__ = 'status_snapshots'

    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(db.String(36), nullable=False, index=True)
    applicant_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='CASCADE'), nullable=False, index=True)
    student_user_id = db.Column(db.Integer, index=True)
    new_status = db.Column(db.String(50), nullable=False)               # Dropped / Not Enrolled
    prev_status = db.Column(db.String(50))
    prev_decision_date = db.Column(db.DateTime)
    prev_section_id = db.Column(db.Integer)
    prev_section_permanent = db.Column(db.Boolean)
    prev_original_status = db.Column(db.String(50))
    prev_original_term = db.Column(db.String(100))
    academic_term_id = db.Column(db.Integer, index=True)                # the active term at that moment
    record_term_id = db.Column(db.Integer)                              # the term record below belongs to
    had_term_record = db.Column(db.Boolean, nullable=False, default=False)
    prev_term_record_status = db.Column(db.String(50))
    had_active_checkin = db.Column(db.Boolean, nullable=False, default=False)
    reason = db.Column(db.String(500))
    created_by = db.Column(db.String(150), nullable=False)
    created_role = db.Column(db.String(30))
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())
    undone_by = db.Column(db.String(150))
    undone_at = db.Column(db.DateTime)
    undo_result = db.Column(db.String(50))                              # the status the undo restored

    __table_args__ = (_INNODB,)


class AcademicTermDates(db.Model):
    """CR-7: start and end date of a term. `auto_opened_at` = the timer handled this term already (opened by
    date, or skipped after downtime), so it never opens it a second time."""
    __tablename__ = 'academic_term_dates'

    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    start_date = db.Column(db.Date)
    end_date = db.Column(db.Date)
    auto_opened_at = db.Column(db.DateTime)
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)

    __table_args__ = (_INNODB,)


class GradeTerm(db.Model):
    """CR-6: the academic term (and section) a `grades` row belongs to. The row itself is not altered.
    section_id NULL = an older row whose section is not certain; it shows in every class of that teacher and subject."""
    __tablename__ = 'grade_terms'

    grade_id = db.Column(db.Integer, db.ForeignKey('grades.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False)
    student_id = db.Column(db.Integer, nullable=False, index=True)
    subject_id = db.Column(db.Integer, nullable=False)
    faculty_id = db.Column(db.Integer, nullable=False)
    section_id = db.Column(db.Integer)
    linked_by = db.Column(db.String(150), nullable=False)
    linked_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (db.UniqueConstraint('academic_term_id', 'faculty_id', 'subject_id', 'section_id', 'student_id', name='uq_grade_term_row'),
                      _INNODB)


class ClassTermSetting(db.Model):
    """CR-6: the perfect scores of a class in one term (JSON: p_max_q1 ... f_max_exam)."""
    __tablename__ = 'class_term_settings'

    faculty_assignment_id = db.Column(db.Integer, db.ForeignKey('faculty_assignments.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), primary_key=True, autoincrement=False)
    max_scores = db.Column(db.Text, nullable=False)
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)

    __table_args__ = (_INNODB,)


class GradingFormula(db.Model):
    """CR-8: one version of the grading formula (numbers only, website/grading/formula.py). Never changed or deleted.
    effective_term_id NULL = version 1, the formula that used to be written in the program."""
    __tablename__ = 'grading_formulas'

    id = db.Column(db.Integer, primary_key=True)
    version_no = db.Column(db.Integer, nullable=False, unique=True)
    effective_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'))
    definition = db.Column(db.Text, nullable=False)
    reason = db.Column(db.String(500))
    created_by = db.Column(db.String(150), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (_INNODB,)


class GradeWindow(db.Model):
    """CR-6: the grade submission switch and the deadline (Manila time) of one term."""
    __tablename__ = 'grade_windows'

    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    is_open = db.Column(db.Boolean, nullable=False, default=False, server_default=_sa.text('0'))
    deadline = db.Column(db.DateTime)
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)

    __table_args__ = (_INNODB,)


class GradeExtension(db.Model):
    """CR-6: a later deadline for one teacher."""
    __tablename__ = 'grade_extensions'

    id = db.Column(db.Integer, primary_key=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='CASCADE'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    until = db.Column(db.DateTime, nullable=False)
    reason = db.Column(db.String(500), nullable=False)
    created_by = db.Column(db.String(150), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (db.UniqueConstraint('academic_term_id', 'user_id', name='uq_grade_extension'), _INNODB)


class ClassSubmission(db.Model):
    """CR-6: the submission state of a class in a term: draft / submitted / returned."""
    __tablename__ = 'class_submissions'

    id = db.Column(db.Integer, primary_key=True)
    academic_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False)
    faculty_assignment_id = db.Column(db.Integer, db.ForeignKey('faculty_assignments.id', ondelete='RESTRICT'), nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False)
    submitted_at = db.Column(db.DateTime)
    submitted_by = db.Column(db.String(150))
    on_extension = db.Column(db.Boolean, nullable=False, default=False, server_default=_sa.text('0'))
    formula_id = db.Column(db.Integer, db.ForeignKey('grading_formulas.id', ondelete='RESTRICT'))
    submit_count = db.Column(db.Integer, nullable=False, default=0, server_default=_sa.text('0'))
    returned_at = db.Column(db.DateTime)
    returned_by = db.Column(db.String(150))
    return_reason = db.Column(db.String(500))

    __table_args__ = (db.UniqueConstraint('academic_term_id', 'faculty_assignment_id', name='uq_class_submission'), _INNODB)


# --- 2026-12: Lecture / Laboratory grading sheets (migration 0044) ----------------------------------------------------

class SubjectGradingType(db.Model):
    """Which grading sheet a curriculum subject uses: 'lecture' (Lecture only) or 'lab' (with Laboratory). No row = lecture."""
    __tablename__ = 'subject_grading_types'

    curriculum_subject_id = db.Column(db.Integer, db.ForeignKey('curriculum_subjects.id', ondelete='CASCADE'), primary_key=True,
                                      autoincrement=False)
    grading_type = db.Column(db.String(10), nullable=False, default='lecture', server_default='lecture')
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)

    __table_args__ = (db.CheckConstraint("grading_type IN ('lecture', 'lab')", name='ck_subject_grading_type'), _INNODB)


class GradeLabScore(db.Model):
    """The laboratory scores of one class-record row (`grades` is not changed): Laboratory Exercises 1-3 and the Practical
    Exam of each period. Their perfect scores are in class_term_settings.max_scores (p_max_lab1 ... f_max_prac)."""
    __tablename__ = 'grade_lab_scores'

    grade_id = db.Column(db.Integer, db.ForeignKey('grades.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    p_lab1 = db.Column(db.Float, default=0); p_lab2 = db.Column(db.Float, default=0); p_lab3 = db.Column(db.Float, default=0)
    p_prac = db.Column(db.Float, default=0)
    m_lab1 = db.Column(db.Float, default=0); m_lab2 = db.Column(db.Float, default=0); m_lab3 = db.Column(db.Float, default=0)
    m_prac = db.Column(db.Float, default=0)
    f_lab1 = db.Column(db.Float, default=0); f_lab2 = db.Column(db.Float, default=0); f_lab3 = db.Column(db.Float, default=0)
    f_prac = db.Column(db.Float, default=0)

    __table_args__ = (_INNODB,)


class GradeExtraScore(db.Model):
    """Scores of a class-record row that `grades` has no column for: the 6th Finals activity of GRADING SHEET LECTURE ONLY
    (Book Review + Activity 1-5). Its perfect score is in class_term_settings.max_scores (f_max_act6; default 0)."""
    __tablename__ = 'grade_extra_scores'

    grade_id = db.Column(db.Integer, db.ForeignKey('grades.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    f_act6 = db.Column(db.Float)

    __table_args__ = (_INNODB,)


class SubmissionGradingType(db.Model):
    """The grading sheet (lecture / lab) a class was submitted with: a later change of the subject does not re-type it."""
    __tablename__ = 'submission_grading_types'

    class_submission_id = db.Column(db.Integer, db.ForeignKey('class_submissions.id', ondelete='CASCADE'), primary_key=True,
                                    autoincrement=False)
    grading_type = db.Column(db.String(10), nullable=False)

    __table_args__ = (_INNODB,)


# --- round 2026-12-I -------------------------------------------------------------------------------------------------

class GradeEditAudit(db.Model):
    """3.5a: one row per class-record row an administrator changed from Student Records: who, why, before -> after.
    No foreign keys: the history stays readable whatever happens to the rows it is about. Never changed or deleted."""
    __tablename__ = 'grade_edit_audit'

    id = db.Column(db.Integer, primary_key=True)
    grade_id = db.Column(db.Integer, nullable=False, index=True)
    student_id = db.Column(db.Integer, nullable=False)
    faculty_id = db.Column(db.Integer, nullable=False)
    subject_id = db.Column(db.Integer, nullable=False)
    academic_term_id = db.Column(db.Integer)
    editor_id = db.Column(db.Integer)
    editor_name = db.Column(db.String(150), nullable=False)
    editor_role = db.Column(db.String(30))
    class_status = db.Column(db.String(20))                             # draft / submitted / returned at that moment
    cause = db.Column(db.String(20), nullable=False)                    # 'scores' = this student; 'perfect' = the class's perfect scores
    reason = db.Column(db.String(500), nullable=False)
    before_json = db.Column(db.Text, nullable=False)
    after_json = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (db.Index('ix_grade_edit_audit_student', 'student_id', 'created_at'), _INNODB)


class GradingFormulaOverride(db.Model):
    """3.5b: one version of the grading formula of ONE teacher, from a term onward. definition NULL = the own formula ends and
    the general one applies again. Never changed or deleted; the newest row whose term has come decides."""
    __tablename__ = 'grading_formula_overrides'

    id = db.Column(db.Integer, primary_key=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False, index=True)
    version_no = db.Column(db.Integer, nullable=False)                  # 1, 2, 3 ... of this teacher
    effective_term_id = db.Column(db.Integer, db.ForeignKey('academic_terms.id', ondelete='RESTRICT'), nullable=False)
    definition = db.Column(db.Text)
    reason = db.Column(db.String(500), nullable=False)
    created_by = db.Column(db.String(150), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, server_default=db.func.current_timestamp())

    __table_args__ = (db.UniqueConstraint('faculty_id', 'version_no', name='uq_formula_override'), _INNODB)


class SubmissionFormulaOverride(db.Model):
    """3.5b: the teacher's own formula a class was submitted with (class_submissions.formula_id holds the general one)."""
    __tablename__ = 'submission_formula_overrides'

    class_submission_id = db.Column(db.Integer, db.ForeignKey('class_submissions.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    override_id = db.Column(db.Integer, db.ForeignKey('grading_formula_overrides.id', ondelete='RESTRICT'), nullable=False)

    __table_args__ = (_INNODB,)


class AttendanceSession(db.Model):
    """One meeting of a class on a date (2026-12, migration 0050): a column of the Attendance page. The class is the
    FacultyAssignment Grade Management uses (teacher, subject, section); the term is school_year + semester (1, 2, 3)."""
    __tablename__ = 'attendance_sessions'

    id = db.Column(db.Integer, primary_key=True)
    faculty_assignment_id = db.Column(db.Integer, db.ForeignKey('faculty_assignments.id', ondelete='CASCADE'), nullable=False)
    school_year = db.Column(db.String(20), nullable=False)
    semester = db.Column(db.Integer, nullable=False)
    meeting_date = db.Column(db.Date, nullable=False)
    created_by = db.Column(db.String(150))
    created_at = db.Column(db.DateTime)

    __table_args__ = (db.UniqueConstraint('faculty_assignment_id', 'school_year', 'semester', 'meeting_date',
                                          name='uq_attendance_sessions_class_date'), _INNODB)


class AttendanceMark(db.Model):
    """A student's attendance at one meeting: P(resent), A(bsent), L(ate) or E(xcused). No row = not recorded."""
    __tablename__ = 'attendance_marks'

    session_id = db.Column(db.Integer, db.ForeignKey('attendance_sessions.id', ondelete='CASCADE'), primary_key=True, autoincrement=False)
    student_id = db.Column(db.Integer, db.ForeignKey('applicants.applicant_id', ondelete='CASCADE'), primary_key=True,
                           autoincrement=False, index=True)
    status = db.Column(db.String(1), nullable=False)
    updated_by = db.Column(db.String(150))
    updated_at = db.Column(db.DateTime)

    __table_args__ = (_INNODB,)
