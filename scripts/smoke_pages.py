"""Render smoke test: logs in as each role and GETs the key pages.

Uses throwaway accounts in the current database, then removes them.

    py scripts/smoke_pages.py
"""

import os
import sys
import traceback
from datetime import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from dotenv import load_dotenv

load_dotenv(os.path.join(ROOT, ".env"))

from main import app
from website import db
from website.models import (
    User, Subject, Section, FacultyAssignment, Course, TeachingLoad, Program, SystemSetting,
)

app.config["WTF_CSRF_ENABLED"] = False
app.config["TESTING"] = True
PASSWORD = "Phase3-Test-Passw0rd!"

ACCOUNTS = [
    ("sm_dean", "dean", "faculty", "Smoke Dean", "CCBA"),
    ("sm_teacher", "faculty", "faculty", "Smoke Teacher", "CCBA"),
    ("sm_admin", "admin", "admission", "Smoke Admin", None),        # 2026-12-H (CR-5): the administrator works in both portals
    ("sm_super", "superadmin", "admission", "Smoke Superadmin", None),
]

PAGES = {
    "sm_teacher": [
        "/faculty/dashboard",
        "/faculty/grades/dashboard",
        "/faculty/grades/manage_classes",
        "/faculty/grades/grade_management",
        "/faculty/my-schedule",
        "/faculty/notifications",
        "/faculty/my-analytics",
    ],
    "sm_dean": [
        "/faculty/dashboard",
        "/faculty/manage-programs",
        "/faculty/analytics",
        "/faculty/room-schedule",
        "/faculty/section-schedule-hub",
        "/faculty/grade-submission",
        "/faculty/grading-formula",
        "/faculty/grading-admin/dashboard",
        "/faculty/grading-admin/student_records",
    ],
    "sm_admin": [
        "/faculty/dashboard",
        "/faculty/approvals",
        "/faculty/users",
        "/faculty/system-settings",
        "/faculty/manage-rooms",
        "/faculty/grade-submission",
        "/faculty/grading-formula",
        "/faculty/grading-admin/dashboard",
    ],
    "sm_super": [
        "/faculty/grading-admin/maintenance",
        "/faculty/grading-admin/dashboard",
    ],
}

# Phase 2: grading-admin screens that were folded into the dean UI must 302 to
# their canonical replacement instead of rendering a second copy.
REDIRECTS = {
    "sm_admin": [
        ("/faculty/grading-admin/faculty_records", "/faculty/users"),
        ("/faculty/grading-admin/add_faculty", "/faculty/users"),
        ("/faculty/grading-admin/approvals", "/faculty/approvals"),
        ("/faculty/grading-admin/programs", "/faculty/manage-programs"),
        ("/faculty/grading-admin/programs/add", "/faculty/manage-programs"),
        # The academic term has one screen: /faculty/system-settings.
        ("/faculty/grading-admin/settings", "/faculty/system-settings"),
    ],
}

failures = []


def check(label, ok, detail=""):
    print(f"  [{'ok  ' if ok else 'FAIL'}] {label}" + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        failures.append(label)


TERM_END_KEYS = ('school_year_end', 'semester_end_date')


def set_term_end(value):
    """Temporarily force the active term's end dates; returns the old values."""
    with app.app_context():
        saved = {}
        for key in TERM_END_KEYS:
            row = SystemSetting.query.filter_by(key=key).first()
            saved[key] = row.value if row else None
            if row:
                row.value = value
            else:
                db.session.add(SystemSetting(key=key, value=value))
        db.session.commit()
    return saved


def restore_term_end(saved):
    with app.app_context():
        for key, value in saved.items():
            row = SystemSetting.query.filter_by(key=key).first()
            if value is None:
                if row:
                    db.session.delete(row)
            elif row:
                row.value = value
            else:
                db.session.add(SystemSetting(key=key, value=value))
        db.session.commit()


def seed():
    with app.app_context():
        for username, *_ in ACCOUNTS:
            existing = User.query.filter_by(username=username).first()
            if existing:
                db.session.delete(existing)
        db.session.commit()
        for username, role, system, full_name, dept in ACCOUNTS:
            u = User(username=username, email=f"{username}@test.local", full_name=full_name,
                     role=role, status="active", system=system, department=dept)
            u.set_password(PASSWORD)
            db.session.add(u)
        db.session.commit()


SMOKE_PROGRAM = "smoke_prog"


def ensure_smoke_program():
    """Phase 9: the checks need one program with a subject, a matching scheduling course
    and a section. Use what the database has; otherwise create throwaway rows (removed
    by cleanup) so the script gives the same answer on any database."""
    course = (Course.query.join(Subject, Subject.subject_code == Course.course_code).first())
    if course and Section.query.filter_by(program_id=course.program_id).first():
        return course.program_id
    if not db.session.get(Program, SMOKE_PROGRAM):
        db.session.add(Program(id=SMOKE_PROGRAM, title="Smoke Test Program", program_code="SMK"))
        db.session.flush()
    sem_row = SystemSetting.query.filter_by(key='current_semester').first()
    semester = int(sem_row.value) if sem_row and str(sem_row.value).strip().isdigit() else 1
    year_row = SystemSetting.query.filter_by(key='school_year').first()
    db.session.add(Subject(subject_code="SMK101", subject_title="Smoke Subject", program_id=SMOKE_PROGRAM,
                           units=3, semester=semester, year_level=1))
    db.session.add(Course(course_code="SMK101", course_description="Smoke Subject", units=3, year=1,
                          semester=semester, program_id=SMOKE_PROGRAM))
    db.session.add(Section(program_id=SMOKE_PROGRAM, year_level="1st Year", name="1A", section_letter="A",
                           max_students=40, is_active=True, semester=semester,
                           school_year=year_row.value.strip() if year_row and year_row.value else None))
    db.session.commit()
    return SMOKE_PROGRAM


def cleanup():
    with app.app_context():
        for username, *_ in ACCOUNTS:
            u = User.query.filter_by(username=username).first()
            if u:
                db.session.delete(u)
        # Anything the functional checks created, in case they aborted early.
        for u in User.query.filter(User.username.like("sm\\_%")).all():
            FacultyAssignment.query.filter_by(faculty_id=u.id).delete()
            db.session.delete(u)
        db.session.commit()
        # Phase 9: the throwaway program of ensure_smoke_program()
        if db.session.get(Program, SMOKE_PROGRAM):
            sec_ids = [x.id for x in Section.query.filter_by(program_id=SMOKE_PROGRAM).all()]
            if sec_ids:
                FacultyAssignment.query.filter(FacultyAssignment.section_id.in_(sec_ids)).delete(synchronize_session=False)
            TeachingLoad.query.filter(TeachingLoad.course_code == "SMK101").delete(synchronize_session=False)
            Section.query.filter_by(program_id=SMOKE_PROGRAM).delete(synchronize_session=False)
            Course.query.filter_by(program_id=SMOKE_PROGRAM).delete(synchronize_session=False)
            Subject.query.filter_by(program_id=SMOKE_PROGRAM).delete(synchronize_session=False)
            db.session.delete(db.session.get(Program, SMOKE_PROGRAM))
            db.session.commit()


def phase2_checks():
    """Assertions for the collapsed admin UI."""
    print("== phase 2: one screen per function ==")
    with app.app_context():
        teacher_id = User.query.filter_by(username="sm_teacher").first().id
        # Phase 9: use a program that exists in this database (was hard-coded "bscs").
        program_id = ensure_smoke_program()

    # Assign Loads is gone: grading classes come from the section schedule.
    with app.test_client() as client:
        client.post("/admin-load/login", data={"email": "sm_admin", "password": PASSWORD},
                    follow_redirects=True)
        resp = client.get("/faculty/users")
        check("/faculty/users no longer links to Assign Loads",
              resp.status_code == 200 and b"Assign Loads" not in resp.data, f"got {resp.status_code}")

        resp = client.get(f"/faculty/grading-admin/faculty/{teacher_id}/assign", follow_redirects=False)
        check("old assign-loads URL redirects to the schedule hub",
              resp.status_code == 302 and "/faculty/section-schedule-hub" in resp.headers.get("Location", ""),
              f"got {resp.status_code} -> {resp.headers.get('Location', '')}")

        if program_id is None:
            print("  [skip] program subjects screen: this database has no program")
        else:
            resp = client.get(f"/faculty/grading-admin/programs/{program_id}")
            check("program subjects screen renders", resp.status_code == 200, f"got {resp.status_code}")

        resp = client.get("/faculty/manage-programs")
        check("manage-programs renders the registrar curriculum read-only",
              resp.status_code == 200 and b"read-only copy" in resp.data, f"got {resp.status_code}")
        check("faculty cannot add or import curricula",
              b"Add New Program" not in resp.data and b"Import Curriculum" not in resp.data,
              "an authoring form was rendered")

        # Curriculum authoring lives in /admin/curriculum only.
        check("force delete hidden from a dean",
              b"Force Delete" not in resp.data, "button was rendered")

        # The sidebar must not list the screens that were folded away.
        for stale in (b"Grading Faculty", b"Grading Programs"):
            check(f"sidebar has no '{stale.decode()}' entry", stale not in resp.data, "entry still present")

    with app.test_client() as client:
        client.post("/admin-load/login", data={"email": "sm_super", "password": PASSWORD},
                    follow_redirects=True)
        resp = client.get("/faculty/manage-programs")
        check("superadmin also gets the read-only curriculum view",
              resp.status_code == 200 and b"Force Delete" not in resp.data, f"got {resp.status_code}")
        check("grading-admin approvals entry gone from sidebar",
              b"grading-admin/approvals" not in resp.data, "stale link still present")

    # The merged approval action must clear both gates (status + edit rights).
    with app.app_context():
        pending = User(username="sm_pending", email="sm_pending@test.local",
                       full_name="Smoke Pending", role="faculty", status="pending",
                       system="faculty", can_edit=False)
        pending.set_password(PASSWORD)
        db.session.add(pending)
        db.session.commit()
        pending_id = pending.id

    with app.test_client() as client:
        client.post("/admin-load/login", data={"email": "sm_admin", "password": PASSWORD},
                    follow_redirects=True)
        resp = client.get("/faculty/approvals")
        check("pending account appears in the queue",
              resp.status_code == 200 and b"Smoke Pending" in resp.data, f"got {resp.status_code}")
        client.post(f"/faculty/approve/{pending_id}", follow_redirects=True)

    with app.app_context():
        approved = User.query.get(pending_id)
        check("approve clears status and grants edit rights",
              approved is not None and approved.status == "active" and approved.can_edit is True,
              f"status={getattr(approved, 'status', None)} can_edit={getattr(approved, 'can_edit', None)}")
        db.session.delete(approved)
        db.session.commit()

    # 2026-12-H (CR-5): an account with classes or grades is never deleted (that also deleted the grades); it is
    # deactivated instead. An account without any history can be deleted.
    with app.app_context():
        victim = User(username="sm_victim", email="sm_victim@test.local",
                      full_name="Smoke Victim", role="faculty", status="active",
                      system="faculty")
        victim.set_password(PASSWORD)
        db.session.add(victim)
        db.session.commit()
        subject = Subject.query.first()
        section = Section.query.first()
        if subject and section:
            db.session.add(FacultyAssignment(
                faculty_id=victim.id, subject_id=subject.id, section_id=section.id))
            db.session.commit()
        victim_id = victim.id
        has_assignment = FacultyAssignment.query.filter_by(faculty_id=victim_id).count() > 0

    with app.test_client() as client:
        client.post("/admin-load/login", data={"email": "sm_admin", "password": PASSWORD},
                    follow_redirects=True)
        resp = client.post(f"/faculty/user/delete/{victim_id}", follow_redirects=True)
        check("delete answers with a page", resp.status_code == 200, f"got {resp.status_code}")
        with app.app_context():
            kept = User.query.get(victim_id) is not None
            classes = FacultyAssignment.query.filter_by(faculty_id=victim_id).count()
        check("an account with classes is kept, with its classes",
              (kept and classes > 0) if has_assignment else not kept, f"kept={kept} classes={classes}")
        client.post(f"/faculty/user/{victim_id}/deactivate", data={"reason": "smoke test"}, follow_redirects=True)
        with app.app_context():
            u = User.query.get(victim_id)
            check("it can be deactivated instead", u is None or u.status == "inactive", getattr(u, "status", ""))
            FacultyAssignment.query.filter_by(faculty_id=victim_id).delete()
            if u is not None:
                db.session.delete(u)
            db.session.commit()

    print()


def academic_term_checks():
    """The term settings screen must be one clear, validated form."""
    print("== academic term settings ==")
    keys = ('school_year', 'current_semester', 'school_year_start',
            'school_year_end', 'semester_start_date', 'semester_end_date')
    with app.app_context():
        before = {
            key: (SystemSetting.query.filter_by(key=key).first().value
                  if SystemSetting.query.filter_by(key=key).first() else None)
            for key in keys
        }

    with app.test_client() as client:
        client.post("/admin-load/login", data={"email": "sm_admin", "password": PASSWORD},
                    follow_redirects=True)

        body = client.get("/faculty/system-settings").data
        check("the page shows the current term", b"Current academic term" in body)
        check("there is one save button for the term",
              body.count(b'name="submit_switch"') == 1,
              f"{body.count(b'name=\"submit_switch\"')} buttons")
        check("a new year is optional in the same form",
              b"Create a new school year (optional)" in body)
        check("semester dates are edited on the page", b'name="sem_start_date"' in body)
        check("the scheduling lock is explained",
              b"Scheduling is locked" in body or b"Scheduling is open" in body)

        # A semester that ends before it starts must be rejected without saving.
        same_day = before['school_year_start'] or '2026-08-07'
        body = client.post("/faculty/system-settings", data={
            "select_year": before['school_year'] or '',
            "new_year": "",
            "current_semester": before['current_semester'] or '1',
            "active_start_date": before['school_year_start'] or same_day,
            "active_end_date": before['school_year_end'] or same_day,
            "sem_start_date": same_day,
            "sem_end_date": same_day,
        }).data
        check("an invalid date range is rejected",
              b"must fall inside" in body or b"after its start date" in body)

    with app.app_context():
        after = {
            key: (SystemSetting.query.filter_by(key=key).first().value
                  if SystemSetting.query.filter_by(key=key).first() else None)
            for key in keys
        }
    check("a rejected save leaves the term alone", before == after,
          f"{before} -> {after}")
    print()


def term_lock_checks():
    """Once the active term has ended, scheduling must be read-only."""
    print("== term lock ==")
    from datetime import time as dtime
    with app.app_context():
        from website.faculty.models import Room
        program = Program.query.first()
        teacher = User.query.filter_by(username="sm_teacher").first()
        course = (Course.query.filter_by(program_id=program.program_id, semester=1).first()
                  if program else None)
        room = Room.query.order_by(Room.room_name).first()
        sy = SystemSetting.query.filter_by(key="school_year").first()
        school_year = sy.value.strip() if sy and sy.value else None
        if not (program and teacher and course and room and school_year):
            print("   (no program/teacher/course/room/school year fixture, skipping)")
            return
        program_id = program.program_id
        course_id = course.id
        lesson_code = course.course_code
        lesson_desc = course.course_description
        teacher_id = teacher.id
        rname = room.room_name
        section_name = f"{course.year}Z"
        full_section = f"{program.program_code} {section_name}"

    url = f"/faculty/section-grid/prog{program_id}/sec{section_name}/sem1"

    def purge():
        with app.app_context():
            TeachingLoad.query.filter_by(section=full_section).delete()
            db.session.commit()

    purge()
    saved = set_term_end('2000-01-01')
    try:
        with app.test_client() as client:
            client.post("/admin-load/login", data={"email": "sm_admin", "password": PASSWORD},
                        follow_redirects=True)

            body = client.get(url).data
            check("an ended term locks the schedule grid", b"Scheduling is locked" in body)
            check("the lock points at System Settings", b"System Settings" in body)

            body = client.post(url, data={
                "add_schedule_submit": "1", "day": "Monday",
                "course": str(course_id), "faculty": str(teacher_id),
                "time_start": "08:00", "time_end": "09:00", "room": rname,
            }, follow_redirects=True).data
            check("adding a class after the term ended is refused", b"has ended" in body)
            with app.app_context():
                rows = TeachingLoad.query.filter_by(section=full_section).count()
            check("no class was created", rows == 0, f"{rows} rows")

            # Publishing drafts is also a schedule write.
            with app.app_context():
                db.session.add(TeachingLoad(
                    course_code=lesson_code, course_description=lesson_desc,
                    section=full_section, day="Monday",
                    time_start=dtime(8, 0), time_end=dtime(9, 0),
                    room=rname, school_year=school_year, is_published=False,
                    user_id=teacher_id))
                db.session.commit()
            body = client.post(
                f"/faculty/section-grid/publish/{program_id}/sec{section_name}/sem1",
                follow_redirects=True).data
            check("publishing drafts after the term ended is refused", b"has ended" in body)
            with app.app_context():
                draft = TeachingLoad.query.filter_by(section=full_section).first()
                still_draft = draft is not None and not draft.is_published
            check("the draft stays unpublished", still_draft)
    finally:
        purge()
        restore_term_end(saved)
    print()


def scheduling_checks():
    """The section grid must stay a usable hourly grid and reject clashes.

    Runs against a throwaway section ("<year>Z") and removes every row it
    creates, so the live schedule is untouched.
    """
    print("== section scheduling ==")
    from datetime import time as dtime

    with app.app_context():
        from website.faculty.models import Program, Course, TeachingLoad, Room, SystemSetting
        program = Program.query.first()
        teacher = User.query.filter_by(username="sm_teacher").first()
        if not program or not teacher:
            print("   (no program/teacher fixture, skipping)")
            return
        program_id = program.program_id
        course = Course.query.filter_by(program_id=program_id, semester=1).first()
        room = Room.query.order_by(Room.room_name).first()
        sy = SystemSetting.query.filter_by(key="school_year").first()
        school_year = sy.value.strip() if sy and sy.value else None
        year = course.year if course else 1
        course_id = course.id if course else None
        teacher_id = teacher.id
        rname = room.room_name if room else None
        syv = school_year
        section_name = f"{year}Z"
        full_section = f"{program.program_code} {section_name}"

    url = f"/faculty/section-grid/prog{program_id}/sec{section_name}/sem1"

    # Scheduling writes are refused once the term ends; the grid checks below
    # need an open term so they can exercise the real add/edit paths.
    saved_term_end = set_term_end('2099-12-31')

    def purge():
        with app.app_context():
            from website.faculty.models import TeachingLoad
            TeachingLoad.query.filter_by(section=full_section).delete()
            db.session.commit()

    purge()
    try:
        with app.test_client() as client:
            client.post("/admin-load/login", data={"email": "sm_admin", "password": PASSWORD},
                        follow_redirects=True)
            resp = client.get(url)
            body = resp.data
            check("section grid renders", resp.status_code == 200, f"got {resp.status_code}")
            rows = body.count(b"whitespace-nowrap text-xs font-medium")
            # A single long class must not collapse the day into one row.
            check("empty grid keeps hourly rows", rows >= 10, f"{rows} rows")
            check("'Add Time Row' control is gone", b"Add Time Row" not in body)
            check("empty cells open the add modal", b"openAddModal(" in body)
            check("availability URL resolves", b"/faculty/api/check-availability" in body)
            check("edit modal still lets you change the day", b'id="edit_day"' in body)
            check("add modal takes the day from the clicked cell",
                  b'name="day" id="add_day"' in body
                  and b'id="add_day" class="w-full' not in body)
            check("start/end times are dropdowns",
                  b'id="add_start" name="time_start"' in body
                  and b'id="edit_start" name="time_start"' in body)
            check("no native time spinners remain", b'type="time"' not in body)
            check("quick length buttons are present",
                  b"setDuration(false, 90)" in body and b"setDuration(true, 90)" in body)
            check("time dropdowns cover the school day",
                  body.count(b'<option value="07:00">') >= 4,
                  f"{body.count(b'<option value="07:00">')} options")
            # hidden_tag() would render schedule_id a second time, and browsers
            # submit the first (empty) value, so the edit was rejected.
            id_inputs = body.count(b'name="schedule_id"')
            check("edit form renders exactly one schedule_id input",
                  id_inputs == 1, f"{id_inputs} inputs")

            if not (course and room and school_year):
                print("   (no course/room/school year fixture, skipping the conflict checks)")
                return

            # A class keeps its own frame: 07:00-10:00 is one row and one card,
            # not three hourly rows. A class straight after it keeps its own row
            # too (back-to-back classes must not be merged).
            with app.app_context():
                from website.faculty.models import TeachingLoad
                for start_h, end_h in ((7, 10), (10, 13)):
                    db.session.add(TeachingLoad(
                        course_code=course.course_code, course_description=course.course_description,
                        section=full_section, day="Wednesday",
                        time_start=dtime(start_h, 0), time_end=dtime(end_h, 0),
                        room=room.room_name, school_year=school_year,
                        is_published=False, user_id=teacher.id))
                db.session.commit()
            body = client.get(url).data
            check("a 7:00-10:00 class is a single fixed-frame row",
                  b"7:00 - 10:00 AM" in body)
            check("a back-to-back class keeps its own row",
                  b"10:00 AM - 1:00 PM" in body)
            check("both back-to-back cards are drawn",
                  body.count(b"data-schedule-id=") == 2,
                  f"{body.count(b'data-schedule-id=')} cards")
            purge()

            # Overlapping classes on different days still need both cards.
            with app.app_context():
                from website.faculty.models import TeachingLoad
                for day, start_h, end_h in (("Monday", 8, 10), ("Tuesday", 9, 11)):
                    db.session.add(TeachingLoad(
                        course_code=course.course_code, course_description=course.course_description,
                        section=full_section, day=day,
                        time_start=dtime(start_h, 0), time_end=dtime(end_h, 0),
                        room=room.room_name, school_year=school_year,
                        is_published=False, user_id=teacher.id))
                db.session.commit()
            body = client.get(url).data
            check("overlapping classes on different days both render",
                  body.count(b"data-schedule-id=") == 2,
                  f"{body.count(b'data-schedule-id=')} cards")
            check("the overlap adds the needed row cuts",
                  b"8:00 - 9:00 AM" in body and b"9:00 - 10:00 AM" in body)
            purge()

            # A class that runs to the bottom of the day must not leave the grid
            # as a single row; there is always one free row underneath it.
            with app.app_context():
                from website.faculty.models import TeachingLoad
                db.session.add(TeachingLoad(
                    course_code=course.course_code, course_description=course.course_description,
                    section=full_section, day="Thursday",
                    time_start=dtime(7, 0), time_end=dtime(22, 0),
                    room=room.room_name, school_year=school_year,
                    is_published=False, user_id=teacher.id))
                db.session.commit()
            body = client.get(url).data
            check("a full-day class is one row",
                  b"7:00 AM - 10:00 PM" in body)
            check("a free row is kept below it", b"10:00 - 11:00 PM" in body)
            row_cells = body.count(b"whitespace-nowrap text-xs font-medium")
            check("the grid is not collapsed to one row", row_cells >= 2,
                  f"{row_cells} rows")
            purge()

            with app.app_context():
                from website.faculty.models import TeachingLoad
                db.session.add(TeachingLoad(
                    course_code=course.course_code, course_description=course.course_description,
                    section=full_section, day="Saturday",
                    time_start=dtime(8, 0), time_end=dtime(9, 0),
                    room=room.room_name, school_year=school_year,
                    is_published=False, user_id=teacher.id))
                db.session.commit()

            def add(day, start, end):
                return client.post(url, data={
                    "add_schedule_submit": "1", "day": day,
                    "course": str(course.id), "faculty": str(teacher.id),
                    "time_start": start, "time_end": end, "room": room.room_name,
                }, follow_redirects=True).data

            body = add("Saturday", "08:30", "09:30")
            check("busy teacher blocks the add", b"is busy at that time" in body)
            with app.app_context():
                from website.faculty.models import TeachingLoad
                rows_after_clash = TeachingLoad.query.filter_by(section=full_section).count()
            check("the clash created no row", rows_after_clash == 1, f"{rows_after_clash} rows")

            body = add("Saturday", "10:00", "09:00")
            check("end before start is rejected", b"end time must be after the start time" in body)

            body = add("Saturday", "10:00", "11:00")
            check("free slot is accepted", b"Class added as DRAFT" in body)

            with app.app_context():
                from website.faculty.models import TeachingLoad
                created = TeachingLoad.query.filter_by(
                    section=full_section, day="Saturday").count()
                fixture_id = TeachingLoad.query.filter_by(
                    section=full_section, day="Saturday",
                    time_start=dtime(8, 0)).first().id
            check("fixture + accepted class are both stored", created == 2, f"{created} rows")

            # Round-trip an edit: same teacher/room, moved to a free slot.
            # Find a day where neither the room nor the teacher is taken, so the
            # assertion does not depend on the live timetable.
            from sqlalchemy import or_
            with app.app_context():
                from website.faculty.models import TeachingLoad, Course as C
                target = None
                for candidate in ("Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"):
                    clash = (TeachingLoad.query
                             .join(C, TeachingLoad.course_code == C.course_code)
                             .filter(C.semester == 1,
                                     TeachingLoad.school_year == syv,
                                     TeachingLoad.id != fixture_id,
                                     TeachingLoad.day == candidate,
                                     TeachingLoad.time_start < dtime(14, 0),
                                     TeachingLoad.time_end > dtime(13, 0),
                                     or_(TeachingLoad.room == rname,
                                         TeachingLoad.user_id == teacher_id))
                             .first())
                    if not clash:
                        target = candidate
                        break
            check("a free day was found for the edit", target is not None)

            body = client.post(url, data={
                "update_schedule_submit": "1", "schedule_id": str(fixture_id),
                "day": target or "Saturday", "course": str(course_id),
                "faculty": str(teacher_id),
                "time_start": "13:00", "time_end": "14:00", "room": rname,
            }, follow_redirects=True).data
            check("editing a class is accepted", b"Schedule updated." in body)
            with app.app_context():
                from website.faculty.models import TeachingLoad
                edited = db.session.get(TeachingLoad, fixture_id)
                moved = (edited is not None and edited.day == (target or "Saturday")
                         and edited.time_start == dtime(13, 0)
                         and edited.time_end == dtime(14, 0))
            check("the edit is persisted", moved)

            # The edited row must now block its own slot.
            body = client.post(url, data={
                "update_schedule_submit": "1", "schedule_id": str(fixture_id),
                "day": target or "Saturday", "course": str(course_id),
                "faculty": str(teacher_id),
                "time_start": "13:30", "time_end": "14:30", "room": rname,
            }, follow_redirects=True).data
            check("a clash on edit is still rejected",
                  b"already has a class at that time" in body or b"is busy at that time" in body)
    finally:
        purge()
        restore_term_end(saved_term_end)
        print()


def dark_mode_checks():
    """The grading screens must carry dark: variants, not just light colours."""
    print("== dark mode ==")
    pages = {
        "sm_teacher": [
            "/faculty/grades/dashboard",
            "/faculty/grades/manage_classes",
            "/faculty/grades/grade_management",
        ],
        "sm_dean": [
            "/faculty/grading-admin/dashboard",
            "/faculty/grading-admin/student_records",
        ],
    }
    for username, urls in pages.items():
        with app.test_client() as client:
            client.post("/admin-load/login", data={"email": username, "password": PASSWORD},
                        follow_redirects=True)
            for url in urls:
                body = client.get(url).data
                name = url.rsplit("/", 1)[-1]
                check(f"{name} has dark: variants", b"dark:bg-" in body and b"dark:text-" in body)
                check(f"{name} themes its card borders", b"dark:border-" in body)
    with app.test_client() as client:
        client.post("/admin-load/login", data={"email": "sm_teacher", "password": PASSWORD},
                    follow_redirects=True)
        body = client.get("/faculty/grades/grade_management").data
        check("the class record table has dark overrides",
              b".dark .sticky-col" in body and b".dark .grade-table" in body)
    print()


def grading_schedule_checks():
    """Grading classes must come from the section schedule, not a manual list."""
    print("== grading follows the schedule ==")
    with app.app_context():
        ensure_smoke_program()
        teacher_id = User.query.filter_by(username="sm_teacher").first().id
        year_row = SystemSetting.query.filter_by(key='school_year').first()
        sem_row = SystemSetting.query.filter_by(key='current_semester').first()
        school_year = year_row.value.strip() if year_row and year_row.value else "2026-2027"
        semester = int(sem_row.value) if sem_row and str(sem_row.value).strip().isdigit() else 1

        course = (
            Course.query.join(Subject, Subject.subject_code == Course.course_code)
            .filter(Course.semester == semester).first()
        )
        subject = Subject.query.filter_by(subject_code=course.course_code).first() if course else None
        section = Section.query.filter_by(program_id=course.program_id).first() if course else None
        program = Program.query.get(course.program_id) if course else None
        if not subject or not section or not program:
            check("a scheduled course can be resolved to a grading subject", False)
            return

        subject_id = subject.id
        subject_code = subject.subject_code
        section_id = section.id
        label = f"{program.program_code} {section.name}"
        course_description = course.course_description

        # Start clean: no manual assignment exists before the first page view.
        TeachingLoad.query.filter_by(
            user_id=teacher_id, course_code=subject_code, section=label
        ).delete()
        FacultyAssignment.query.filter_by(
            faculty_id=teacher_id, subject_id=subject_id, section_id=section_id
        ).delete()
        db.session.commit()

        db.session.add(TeachingLoad(
            user_id=teacher_id, course_code=subject_code,
            course_description=course_description, section=label,
            day="Monday", time_start=time(6, 0), time_end=time(7, 0),
            room="Room 1", school_year=school_year, is_published=True,
        ))
        db.session.commit()

    try:
        with app.test_client() as client:
            client.post("/admin-load/login", data={"email": "sm_teacher", "password": PASSWORD},
                        follow_redirects=True)
            code = subject_code.encode()
            body = client.get("/faculty/grades/manage_classes").data
            check("my classes lists the scheduled class", code in body)

            with app.app_context():
                assignment = FacultyAssignment.query.filter_by(
                    faculty_id=teacher_id, subject_id=subject_id, section_id=section_id
                ).first()
                assignment_id = assignment.id if assignment else None
            check("the grading record is created from the schedule", assignment_id is not None)

            body = client.get("/faculty/grades/grade_management").data
            check("grade management offers the scheduled class", code in body)

            if assignment_id:
                body = client.get(f"/faculty/grades/grade_management?assignment_id={assignment_id}").data
                check("the scheduled class opens its record", b"STUDENT NAME" in body)

                with app.app_context():
                    load = TeachingLoad.query.filter_by(
                        user_id=teacher_id, course_code=subject_code, section=label
                    ).first()
                    load.is_published = False
                    db.session.commit()

                body = client.get("/faculty/grades/manage_classes").data
                check("an unpublished class leaves the grading list", code not in body)

                body = client.get(f"/faculty/grades/grade_management?assignment_id={assignment_id}").data
                check("a stale class URL is not served", b"STUDENT NAME" not in body)
    finally:
        with app.app_context():
            TeachingLoad.query.filter_by(
                user_id=teacher_id, course_code=subject_code, section=label
            ).delete()
            FacultyAssignment.query.filter_by(
                faculty_id=teacher_id, subject_id=subject_id, section_id=section_id
            ).delete()
            db.session.commit()
    print()


# 2026-12 enrollment flow update: the new / changed admission pages, per role
ENROLLMENT_FLOW_PAGES = {
    "admin": ["/admin/section-tools/arrange", "/admin/manage-academic-term", "/admin/enrollment-checkin/requirements",
              "/admin/enrollment-checkin/approvals", "/admin/applications/enrolling?needs_section=1",
              "/admin/applications/eligible", "/admin/manage-sections"],
    "registrar": ["/admin/section-tools/arrange", "/admin/enrollment-checkin/approvals?include_eligible=1",
                  "/admin/enrollment-checkin/"],
    "accounting": ["/admin/enrollment-checkin/approvals", "/admin/enrollment-checkin/approvals?include_eligible=1"],
    "student": ["/application-status", "/student/clearance", "/my-grades", "/my-statement", "/my-payment-history",
                "/student/resources", "/student/messenger", "/change-password"],
}


def enrollment_flow_checks():
    """Renders every new / changed page of the 2026-12 enrollment flow update (no data is changed).
    Staff pages use a session for the role; the student pages use the most recent student account."""
    print("== 2026-12 enrollment flow pages ==")
    with app.app_context():
        row = db.session.execute(db.text(
            "SELECT student_user_id FROM applicants WHERE student_user_id IS NOT NULL ORDER BY applicant_id DESC LIMIT 1")).first()
    for who, pages in ENROLLMENT_FLOW_PAGES.items():
        with app.test_client() as client:
            with client.session_transaction() as s:
                s.clear()
                if who == "student":
                    if not row:
                        print("   (skip) no student account in this database")
                        continue
                    s["student_id"] = row[0]
                else:
                    s.update(user_role=who, user_name="Smoke " + who, user_id=0, can_edit_student=True)
            for page in pages:
                try:
                    resp = client.get(page, follow_redirects=False)
                    ok = resp.status_code in (200, 302)
                    if ok and resp.status_code == 200 and who == "student":
                        ok = b'data-student-sidebar="1"' in resp.data and b'id="ssb-clearance"' in resp.data
                    check(f"{who}: GET {page}", ok, f"got {resp.status_code}")
                except Exception as exc:
                    check(f"{who}: GET {page}", False, f"{type(exc).__name__}: {exc}")
                    traceback.print_exc(limit=3)
    print()


# 2026-12-C: pages added or changed by round C (tuition per unit, voucher, checklist, prints)
ROUND_C_PAGES = {
    "accounting": ["/accounting/enrollment-finance/tuition-per-unit", "/cashier/batch-assessment",
                   "/return-voucher", "/admin/enrollment-checkin/approvals?approval_status="],
    "admin": ["/accounting/enrollment-finance/tuition-per-unit"],
    "cashier": ["/accounting/enrollment-finance/tuition-per-unit", "/return-voucher",
                "/admin/enrollment-checkin/approvals?approval_status="],
    "osa": ["/admin/enrollment-checkin/approvals?approval_status="],
    "guidance": ["/admin/enrollment-checkin/approvals?approval_status="],
    "secretary": ["/admin/enrollment-checkin/approvals?approval_status="],
}


def round_c_checks():
    """Renders the round C pages for each role, plus the receipt, Reg Form, masterlist and enrollment
    review of whatever data the database holds (read-only: nothing is changed)."""
    print("== 2026-12-C pages ==")
    with app.app_context():
        q = lambda sql: db.session.execute(db.text(sql)).first()
        pay = q("SELECT id FROM payments ORDER BY id DESC LIMIT 1")
        form = q("SELECT id FROM registration_forms ORDER BY id DESC LIMIT 1")
        sec = q("SELECT id FROM sections ORDER BY id LIMIT 1")
        enr = q("SELECT applicant_id FROM applicants WHERE application_status IN ('Enrolling','Enrolled') ORDER BY applicant_id DESC LIMIT 1")
        elig = q("SELECT applicant_id, student_user_id FROM applicants WHERE application_status IN "
                 "('Passed','Enrolling','Eligible for Enrollment') AND student_user_id IS NOT NULL ORDER BY applicant_id DESC LIMIT 1")
    pages = {k: list(v) for k, v in ROUND_C_PAGES.items()}
    if pay:
        pages["cashier"] += ["/cashier/print-receipt/%d" % pay[0], "/accounting/enrollment-finance/receipts/%d" % pay[0]]
    if form:
        pages.setdefault("registrar", []).append("/admin/registration/forms/%d/print" % form[0])
    if sec:
        pages.setdefault("secretary", []).append("/admin/sections/%d/masterlist" % sec[0])
    if enr:
        pages.setdefault("registrar", []).append("/admin/enrollment-review/%d" % enr[0])
    for who, urls in pages.items():
        with app.test_client() as client:
            with client.session_transaction() as s:
                s.clear()
                s.update(user_role=who, user_name="Smoke " + who, user_id=0, can_edit_student=True)
            for page in urls:
                try:
                    resp = client.get(page, follow_redirects=False)
                    check(f"{who}: GET {page}", resp.status_code in (200, 302), f"got {resp.status_code}")
                except Exception as exc:
                    check(f"{who}: GET {page}", False, f"{type(exc).__name__}: {exc}")
                    traceback.print_exc(limit=3)
    if elig:
        with app.test_client() as client:
            with client.session_transaction() as s:
                s.clear()
                s["student_id"] = elig[1]
            for page in ("/enrollment-form/%d" % elig[0], "/edit-application/%d" % elig[0], "/student/clearance"):
                resp = client.get(page, follow_redirects=False)
                check(f"student: GET {page}", resp.status_code in (200, 302), f"got {resp.status_code}")
    print()


def main():
    seed()
    try:
        for username, pages in PAGES.items():
            print(f"== {username} ==")
            with app.test_client() as client:
                r = client.post("/admin-load/login", data={"email": username, "password": PASSWORD},
                                follow_redirects=True)
                check(f"{username} logged in", r.status_code == 200, f"got {r.status_code}")
                for page in pages:
                    try:
                        resp = client.get(page, follow_redirects=False)
                        ok = resp.status_code in (200, 302)
                        check(f"GET {page}", ok, f"got {resp.status_code}")
                    except Exception as exc:
                        check(f"GET {page}", False, f"{type(exc).__name__}: {exc}")
                        traceback.print_exc(limit=3)

                for source, target in REDIRECTS.get(username, []):
                    resp = client.get(source, follow_redirects=False)
                    location = resp.headers.get("Location", "")
                    check(f"GET {source} -> {target}",
                          resp.status_code == 302 and target in location,
                          f"got {resp.status_code} -> {location}")
            print()

        phase2_checks()
        academic_term_checks()
        term_lock_checks()
        scheduling_checks()
        dark_mode_checks()
        grading_schedule_checks()
        enrollment_flow_checks()
        round_c_checks()
    finally:
        cleanup()

    if failures:
        print(f"FAILURES ({len(failures)}):")
        for f in failures:
            print("   ", f)
        return 1
    print("All pages rendered.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
