"""2026-12 (B): Senior High School strand list and the "Others" rule."""
import pytest
from flask import render_template

from website.strands import OTHERS, STRANDS, resolve_strand, strand_choice


def test_predefined_strands_resolve_case_insensitively():
    assert resolve_strand('STEM') == ('STEM', None)
    assert resolve_strand(' humss ') == ('HUMSS', None)
    assert resolve_strand('sports') == ('SPORTS', None)


def test_others_stores_the_typed_strand_not_the_word_others():
    assert resolve_strand('OTHERS', '  Home   Economics ') == ('Home Economics', None)
    assert resolve_strand('others', 'Maritime (Pre-Baccalaureate)') == ('Maritime (Pre-Baccalaureate)', None)
    assert resolve_strand(OTHERS, 'stem') == ('STEM', None)          # typed a listed strand


@pytest.mark.parametrize('text', ['', '   ', None, '!!!', '---', '...  ,'])
def test_others_rejects_empty_and_symbol_only_text(text):
    value, err = resolve_strand('OTHERS', text)
    assert value is None and err


def test_others_length_limit():
    assert resolve_strand('OTHERS', 'x' * 100)[1] is None
    value, err = resolve_strand('OTHERS', 'x' * 101)
    assert value is None and 'too long' in err


@pytest.mark.parametrize('text', ['<script>alert(1)</script>', 'Home <b>Ec</b>', 'a"b', 'x;DROP TABLE'])
def test_others_rejects_markup_characters(text):
    assert resolve_strand('OTHERS', text)[0] is None


def test_missing_or_unknown_selection():
    assert resolve_strand('')[0] is None and resolve_strand(None)[0] is None
    assert resolve_strand('Home Economics')[0] is None          # free text without choosing Others


def test_strand_choice_prefill():
    assert strand_choice('stem') == ('STEM', '')
    assert strand_choice('Home Economics') == (OTHERS, 'Home Economics')
    assert strand_choice(None) == ('', '')


def test_strand_partial_renders_list_and_prefill(app):
    with app.test_request_context():
        html = render_template('_strand_field.html', strand_value='Home Economics')
        assert all('value="%s"' % code in html for code, _ in STRANDS)
        assert 'value="OTHERS" selected' in html and 'value="Home Economics"' in html and 'required' in html
        html = render_template('_strand_field.html', strand_value='abm')
        assert 'value="ABM" selected' in html and 'strand-other-wrap mt-2 hidden' in html
