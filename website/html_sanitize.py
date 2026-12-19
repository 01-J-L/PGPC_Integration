"""Security review 2026-12-18 (H-2): safe output of staff-edited rich text.

Some CMS fields (the status messages on the student's application page) are written by
staff and were printed with ``|safe``, so any staff account (or a stolen one) could put
<script> on pages that every student sees. ``clean_html`` keeps simple formatting and drops
everything else, and it uses only the standard library (no new dependency):

* allowed tags: b, strong, i, em, u, br, p, ul, ol, li, span, a, small, h4-h6
* allowed attributes: ``href`` on <a> (http, https, mailto, tel or a site path only) and
  ``class`` on any allowed tag; every ``on...`` handler and ``style`` is dropped
* text and attribute values are escaped again; a disallowed tag is removed but its
  text is kept, and <script>/<style> are removed together with their content

``highlight`` renders the home-page slider title with its highlighted phrase without
trusting either value as HTML.
"""
from html import escape
from html.parser import HTMLParser

from markupsafe import Markup

ALLOWED_TAGS = {'b', 'strong', 'i', 'em', 'u', 'br', 'p', 'ul', 'ol', 'li', 'span', 'a', 'small',
                'h4', 'h5', 'h6'}
VOID_TAGS = {'br'}
DROP_WITH_CONTENT = {'script', 'style', 'iframe', 'object', 'embed', 'template', 'noscript', 'svg', 'math'}
SAFE_URL_PREFIXES = ('http://', 'https://', 'mailto:', 'tel:', '/', '#')


def _safe_href(value):
    v = (value or '').strip()
    # control characters and spaces can hide a "javascript:" scheme from a naive check
    compact = ''.join(ch for ch in v if ch > ' ').lower()
    if compact.startswith('//'):
        return None                      # protocol-relative URL to another host
    if compact.startswith(SAFE_URL_PREFIXES):
        return v
    return None


class _Cleaner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.open = []
        self.skip = 0                    # depth inside a DROP_WITH_CONTENT element

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in DROP_WITH_CONTENT:
            self.skip += 1
            return
        if self.skip or tag not in ALLOWED_TAGS:
            return
        kept = []
        for name, value in attrs:
            name = (name or '').lower()
            if name == 'class' and value:
                kept.append(' class="%s"' % escape(value, quote=True))
            elif name == 'href' and tag == 'a':
                href = _safe_href(value)
                if href is not None:
                    kept.append(' href="%s"' % escape(href, quote=True))
        if tag == 'a':
            kept.append(' rel="noopener noreferrer"')
        self.out.append('<%s%s>' % (tag, ''.join(kept)))
        if tag not in VOID_TAGS:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() in self.open and tag.lower() not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in DROP_WITH_CONTENT:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag not in ALLOWED_TAGS or tag in VOID_TAGS or tag not in self.open:
            return
        # close anything left open inside it, so the output is always well nested
        while self.open:
            t = self.open.pop()
            self.out.append('</%s>' % t)
            if t == tag:
                break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(escape(data, quote=False))

    def result(self):
        while self.open:
            self.out.append('</%s>' % self.open.pop())
        return ''.join(self.out)


def clean_html(value):
    """Jinja filter: staff rich text -> Markup with only the allowed formatting."""
    if value is None:
        return Markup('')
    p = _Cleaner()
    try:
        p.feed(str(value))
        p.close()
    except Exception:                    # pragma: no cover - never fail a page; show plain text
        return Markup(escape(str(value)))
    return Markup(p.result())


def highlight(title, phrase, css_class='highlight'):
    """The slider title with `phrase` wrapped in <span class="highlight">; both escaped."""
    title = '' if title is None else str(title)
    phrase = '' if phrase is None else str(phrase)
    if not phrase or phrase not in title:
        return Markup(escape(title))
    span = '<span class="%s">%s</span>' % (escape(css_class, quote=True), escape(phrase))
    return Markup(span.join(escape(part) for part in title.split(phrase)))


def init_app(app):
    app.jinja_env.filters['clean_html'] = clean_html
    app.jinja_env.filters['highlight'] = highlight
