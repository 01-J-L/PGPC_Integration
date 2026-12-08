"""CR-5: the permission map covers every faculty route and says exactly what the table says."""
import types

import pytest

from website.faculty import permissions as P


def test_every_faculty_endpoint_is_in_the_map(app):
    names = {r.endpoint.split('.', 1)[1] for r in app.url_map.iter_rules() if r.endpoint.startswith('faculty_main.')}
    assert names - set(P.ENDPOINTS) - set(P.PUBLIC_ENDPOINTS) == set()
    assert set(P.ENDPOINTS) - names == set()
    assert set(P.ENDPOINTS.values()) <= set(P.CAN)


def user(role, department=None, code=None):
    return types.SimpleNamespace(is_authenticated=True, role=role, department=department,
                                 program=types.SimpleNamespace(program_code=code) if code else None)


TABLE = {  # capability: (admin, dean, chair, teacher)
    'users.manage': (1, 0, 0, 0), 'terms.manage': (1, 0, 0, 0), 'terms.view': (1, 1, 1, 1),
    'window.manage': (1, 0, 0, 0), 'window.view': (1, 1, 1, 1), 'formula.manage': (1, 0, 0, 0), 'formula.view': (1, 1, 1, 1),
    'schedule.manage': (1, 1, 1, 0), 'records.view': (1, 1, 1, 0), 'grades.encode': (0, 1, 1, 1)}


@pytest.mark.parametrize('cap', TABLE)
def test_role_table(cap):
    got = tuple(int(P.can(cap, user(r))) for r in ('admin', 'dean', 'program_chair', 'faculty'))
    assert got == TABLE[cap]


def test_enrollment_roles_have_nothing():
    for role in ('registrar', 'cashier', 'accounting', 'osa', 'guidance', 'secretary', 'president', 'student', '', None):
        assert not any(P.can(c, user(role)) for c in P.CAN), role


def test_scope():
    assert P.program_scope(user('admin')) is None
    assert P.program_scope(user('dean', 'CCBA')) == {'BSCS', 'BSMA', 'BPA'}
    assert P.program_scope(user('dean', 'COC')) == {'BSCRIM'}
    assert P.program_scope(user('dean')) == set()                 # never "everything"
    assert P.program_scope(user('program_chair', code='BSCS')) == {'BSCS'}
    assert P.program_scope(user('program_chair')) == set()
    assert P.program_scope(user('faculty', code='BSCS')) == set()


def test_label_scope_does_not_match_a_prefix():
    chair = user('program_chair', code='BSC')
    assert P.label_in_scope('BSC 1A', chair)
    assert not P.label_in_scope('BSCS 1A', chair)
    assert not P.label_in_scope('', chair)
