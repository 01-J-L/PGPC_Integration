"""The college's official REG. FORM (Certificate of Registration), round 3.

Source: "REG. FORM BY PROGRAM" workbooks supplied by the Registrar (BSCS, BSCRIM,
BPA, BSMA; every program and year uses the same sheet). What the sheet fixes:

* paper 8.5 x 13 in ("long bond", Excel paper size 14), portrait;
* two copies on one sheet, cut along a dashed line: "Student's Copy" on top,
  "Registrar's Copy" below;
* header: blue band, PGPC seal (left), Bayan ng Padre Garcia seal (right),
  "Republic of the Philippines / PADRE GARCIA POLYTECHNIC COLLEGE (PGPC) / address /
  e-mail / telephone", a blue rule, "CERTIFICATE OF REGISTRATION", RESIDENT or
  NON-RESIDENT under it, and on the right the number and the copy label;
* Student No., Name, Course | Year & Section | Date, A.Y., Level ("First Year-2nd sem");
* one table: Code | Description | Units beside Assessment Fees | Amount, closed by
  TOTAL (units) and Total Assessment Fees;
* right column: Student's Signature, Assessed by (Accounting Dept.), Verified by
  (College Dean), Enrolled by (College Registrar);
* the prerequisite NOTE;
* back page: PAYMENT / TEST PERMIT (Term, Official Receipt No., Amount, Date Paid,
  Received by, Proctor's Initial) twice.

Everything here is plain data so it can be tested without a database.
"""
from decimal import Decimal

HEADER_LINES = ('Republic of the Philippines', 'PADRE GARCIA POLYTECHNIC COLLEGE (PGPC)',
                'Brgy. Castillo, Padre Garcia, Batangas 4224', 'padregarciapolytechniccollege@gmail.com',
                '(043) 233-2055')
TITLE = 'CERTIFICATE OF REGISTRATION'
COPIES = ("Student's Copy", "Registrar's Copy")
SIGNATURES = (("Student's Signature", None), ('Assessed by:', 'Accounting Dept.'),
              ('Verified by:', 'College Dean'), ('Enrolled by:', 'College Registrar'))
NOTE = 'NOTE: Subject taken without passing the prescribed pre-requisite subjects will not be given credit.'
PERMIT_TERMS = ('INITIAL PAYMENT', 'PRELIM', 'MIDTERM', 'FINAL TERM')
PERMIT_COLUMNS = ('TERM', 'OFFICIAL RECEIPT NO.', 'AMOUNT', 'DATE PAID', 'RECEIVED BY:', "PROCTOR'S INITIAL")

YEAR_WORDS = {1: 'First Year', 2: 'Second Year', 3: 'Third Year', 4: 'Fourth Year', 5: 'Fifth Year'}
SEM_WORDS = {1: '1st sem', 2: '2nd sem', 3: 'Summer'}


def level_text(year_level, semester):
    """'First Year-2nd sem' as on the official sheet."""
    return '%s-%s' % (YEAR_WORDS.get(year_level, ''), SEM_WORDS.get(semester, '')) if year_level else ''


def course_name(program):
    """The full degree name ('BACHELOR OF SCIENCE IN COMPUTER SCIENCE') when the program has one."""
    names = [getattr(program, 'program_name', None), getattr(program, 'title', None)]
    full = next((n for n in names if n and n.strip().upper().startswith('BACHELOR')), None)
    return (full or next((n for n in names if n), '') or '').strip().upper()


def residency_label(residency):
    return 'RESIDENT' if residency == 'resident' else 'NON-RESIDENT'


def _is_tuition(description):
    # the same rule as finance.service.is_tuition (kept here so this module stays DB-free)
    return 'tuition' in (description or '').lower()


def fee_rows(items):
    """[(description, amount)] in the sheet's order: the fees from the smallest amount up
    (equal amounts keep Accounting's order), the Tuition Fee last. Returns (rows, total)."""
    rows = [(d, Decimal(str(a or 0)).quantize(Decimal('0.01'))) for d, a in items]
    ordered = sorted(enumerate(rows), key=lambda t: (_is_tuition(t[1][0]), t[1][1], t[0]))
    out = [r for _, r in ordered]
    return out, sum((a for _, a in out), Decimal('0.00'))


def fee_breakdown(items):
    """2026-12: the Reg. Form's assessment block, split the way the Statement of Account is.

        Tuition                 (each Tuition Fee charge, separately identifiable)
        Other Assessment Fees   (every other fee, its own description and amount)
        Other Charges           = SUM(other assessment fees)
        Total Assessment        = Tuition + Other Charges

    `items` is [(description, amount)] of the official assessment (or, before it exists, of
    Accounting's matching fee rules). Fees keep the sheet's order (smallest first). Pure."""
    rows, total = fee_rows(items)
    tuition_rows = [r for r in rows if _is_tuition(r[0])]
    other_rows = [r for r in rows if not _is_tuition(r[0])]
    tuition = sum((a for _, a in tuition_rows), Decimal('0.00'))
    other = sum((a for _, a in other_rows), Decimal('0.00'))
    assert tuition + other == total            # one set of charges, split - never added twice
    return {'tuition': tuition, 'tuition_rows': tuition_rows, 'other_rows': other_rows,
            'other_charges': other, 'total': total}


def student_number(applicant):
    return (getattr(applicant, 'old_student_id', None) or getattr(applicant, 'control_number', None) or '').strip()


def full_name(applicant):
    last = (applicant.last_name or '').strip().upper()
    first = (applicant.first_name or '').strip().upper()
    middle = (getattr(applicant, 'middle_name', None) or '').strip().upper()
    return ('%s, %s %s' % (last, first, middle)).strip().rstrip(',')
