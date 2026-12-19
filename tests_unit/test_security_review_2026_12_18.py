"""Security review 2026-12-18: unit tests for the new helpers (no database).

H-2  html_sanitize.clean_html / highlight
H-3  student_files.check_upload / send_info / student_may_see
L-7  passwords.password_error
"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from werkzeug.datastructures import FileStorage

from website.html_sanitize import clean_html, highlight
from website import student_files as SF
from website.passwords import password_error


# ---------------------------------------------------------------------------
# H-2: staff rich text
# ---------------------------------------------------------------------------

def test_clean_html_keeps_simple_formatting():
    out = str(clean_html('Hello <b>Juan</b>,<br>please <i>bring</i> <a href="https://pgpc.edu.ph/x">your ID</a>.'))
    assert '<b>Juan</b>' in out and '<br>' in out and '<i>bring</i>' in out
    assert '<a href="https://pgpc.edu.ph/x" rel="noopener noreferrer">your ID</a>' in out


def test_clean_html_removes_script_and_its_content():
    out = str(clean_html('ok<script>alert(1)</script><style>p{}</style>done'))
    assert '<script' not in out and 'alert(1)' not in out and 'p{}' not in out
    assert out == 'okdone'


def test_clean_html_drops_event_handlers_styles_and_unknown_tags():
    out = str(clean_html('<img src=x onerror=alert(1)><p onclick="x()" style="color:red" class="lead">Hi</p>'
                         '<iframe src="https://evil.example"></iframe><svg onload=alert(1)><circle/></svg>'))
    assert '<img' not in out and 'onerror' not in out and 'onclick' not in out and 'style=' not in out
    assert '<iframe' not in out and '<svg' not in out
    assert '<p class="lead">Hi</p>' in out


def test_clean_html_refuses_javascript_and_protocol_relative_links():
    for href in ('javascript:alert(1)', ' JaVaScRiPt:alert(1)', 'java\tscript:alert(1)', 'data:text/html,<b>',
                 '//evil.example/x', 'vbscript:x'):
        out = str(clean_html('<a href="%s">x</a>' % href))
        assert 'href' not in out, href
    assert 'href="/student/resources"' in str(clean_html('<a href="/student/resources">x</a>'))
    assert 'href="mailto:registrar@pgpc.edu.ph"' in str(clean_html('<a href="mailto:registrar@pgpc.edu.ph">x</a>'))


def test_clean_html_escapes_text_and_attribute_breakouts():
    out = str(clean_html('<p class="a&quot; onmouseover=&quot;x">1 &lt; 2 &amp; <b>3</b></p>'))
    assert 'onmouseover="' not in out
    assert '1 &lt; 2 &amp; <b>3</b>' in out


def test_clean_html_closes_unclosed_tags_and_ignores_stray_closers():
    assert str(clean_html('<b>bold <i>both')) == '<b>bold <i>both</i></b>'
    assert str(clean_html('text</div></b>')) == 'text'
    assert str(clean_html(None)) == ''


def test_highlight_escapes_title_and_phrase():
    assert str(highlight('Welcome to PGPC', 'PGPC')) == 'Welcome to <span class="highlight">PGPC</span>'
    out = str(highlight('<script>x</script> PGPC', 'PGPC'))
    assert '<script>' not in out and '&lt;script&gt;' in out and '<span class="highlight">PGPC</span>' in out
    out = str(highlight('A <b> B', '<b>'))
    assert '<span class="highlight">&lt;b&gt;</span>' in out
    assert str(highlight('Plain', 'missing')) == 'Plain'
    assert str(highlight('Plain', None)) == 'Plain'


# ---------------------------------------------------------------------------
# H-3: Downloads files
# ---------------------------------------------------------------------------

def _fs(name, data):
    return FileStorage(stream=io.BytesIO(data), filename=name)


def test_downloads_accept_real_documents():
    assert SF.check_upload(_fs('Handbook.pdf', b'%PDF-1.7\n...')) is None
    assert SF.check_upload(_fs('Fees.xlsx', b'PK\x03\x04' + b'\0' * 30)) is None
    assert SF.check_upload(_fs('Old.doc', SF.OLE + b'\0' * 30)) is None
    assert SF.check_upload(_fs('map.png', b'\x89PNG\r\n\x1a\n' + b'\0' * 10)) is None
    assert SF.check_upload(_fs('pic.webp', b'RIFF\0\0\0\0WEBPVP8 ')) is None


def test_downloads_refuse_pages_scripts_and_programs():
    for name in ('page.html', 'page.htm', 'logo.svg', 'x.js', 'setup.exe', 'run.bat', 'shell.php', 'noext'):
        assert SF.check_upload(_fs(name, b'<html><script>alert(1)</script>')), name


def test_downloads_refuse_content_that_does_not_match_the_extension():
    assert 'does not match' in SF.check_upload(_fs('fake.pdf', b'<html><script>alert(1)</script>'))
    assert 'does not match' in SF.check_upload(_fs('fake.docx', b'%PDF-1.4'))
    assert 'does not match' in SF.check_upload(_fs('fake.webp', b'RIFF\0\0\0\0AVI LIST'))
    assert 'empty' in SF.check_upload(_fs('empty.pdf', b''))


def test_downloads_size_limit():
    big = b'%PDF-' + b'0' * (SF.MAX_BYTES + 1)
    assert 'too large' in SF.check_upload(_fs('big.pdf', big))


def test_send_info_never_returns_html():
    assert SF.send_info('1_a.pdf') == ('application/pdf', True)
    assert SF.send_info('1_a.docx')[1] is False
    assert SF.send_info('1_old_page.html') == ('application/octet-stream', False)   # files uploaded before the fix


def test_student_targeting_rule_matches_the_resources_page():
    row = {'target_program': 'All', 'target_year_level': 'All', 'target_section': 'All'}
    assert SF.student_may_see(row, 'BSCS', '1st Year', None)
    row = {'target_program': 'BSCS', 'target_year_level': '2nd Year', 'target_section': '2A'}
    assert SF.student_may_see(row, 'BSCS', '2nd Year', '2A')
    assert not SF.student_may_see(row, 'BSCS', '2nd Year', '2B')
    assert not SF.student_may_see(row, 'BSMA', '2nd Year', '2A')
    assert not SF.student_may_see(row, 'BSCS', '1st Year', '2A')
    row = {'target_program': 'All', 'target_year_level': 'All', 'target_section': 'Unassigned'}
    assert SF.student_may_see(row, 'BSCS', '1st Year', None)


# ---------------------------------------------------------------------------
# L-7: password rule
# ---------------------------------------------------------------------------

def test_password_rule_refuses_digit_only_repeated_and_common_passwords():
    for p in ('12345678', '01152006', '09171234567', 'aaaaaaaa', 'Password123', 'password', 'QWERTYUIOP',
              'iloveyou143'.replace('143', '') + '1'):
        assert password_error(p), p


def test_password_rule_accepts_ordinary_strong_enough_passwords():
    for p in ('Student123!', 'StaffPass123!', 'probeprobe1', 'NewPass123', 'blue horse 42', 'Xx123456!'):
        assert password_error(p) is None, p
    assert password_error('short') and password_error(None) and password_error('        ')
