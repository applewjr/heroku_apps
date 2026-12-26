"""The note of a Google Calendar event (its "description"), as lines for Pulse.

Google has it as HTML when it was written on its page, and as plain text with
line breaks when an app or an invitation made it. Anyone who invites James can
write one, so what comes out is words only, never HTML, and a link always
shows the whole address it goes to.
"""

import re
from html.parser import HTMLParser

MOST = 50               # lines of one event. The rest is only counted

# What starts a new line, and ends the one before.
_BREAKS = {'br', 'p', 'div', 'li', 'ul', 'ol', 'tr', 'table', 'hr', 'pre', 'blockquote',
           'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
_LISTS, _CELLS, _UNSEEN = {'ul', 'ol'}, {'td', 'th'}, {'script', 'style'}
# "Sam <sam@example.com>" and "<https://example.com>" in a plain text one: words, not HTML.
_NOT_A_TAG = re.compile(r'<(?:https?:|mailto:|[^\s<>]+@)[^<>]*>', re.I)


def lines_of(note):
    """[(level, words)], in order. level: how many lists it's in, so a line
    goes under the last one before it with a lower level."""
    note = str(note or '')
    try:
        reader = _Reader()
        # html.parser stops with an error at some "<![", so that one is words.
        words = _NOT_A_TAG.sub(lambda m: ' ' + m[0][1:-1].replace('&', '&amp;') + ' ', note.replace('<![', '&lt;!['))
        # So is a "<" without a ">" after it. Some versions of html.parser drop all from there on.
        tags, end, rest = words.rpartition('>')
        reader.feed(tags + end + rest.replace('<', '&lt;'))
        reader.close()
        reader.end_link()       # one that was never closed
        reader.end_line()
        lines = reader.lines
    except Exception:       # should it stop at anything else: the words are still there
        lines = [(0, words) for words in map(_tidy, re.sub(r'<[^>]*>', ' ', note).split('\n')) if words]
    if len(lines) > MOST:
        lines = lines[:MOST] + [(0, f'and {len(lines) - MOST} more in Google Calendar')]
    return lines


def _tidy(words):
    return ' '.join(words.split())


class _Reader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lines, self.level = [], 0
        self.cells = ['']           # the words of the line being read. More than one: a table's row
        self.in_row = False
        self.link = None            # [where it goes, its words so far]
        self.unseen = False

    def end_line(self):
        words = ' - '.join(filter(None, map(_tidy, self.cells)))
        if words:
            self.lines.append((self.level, words))
        self.cells = ['']

    def _break(self, tag):
        if self.in_row and tag != 'tr':
            self.cells[-1] += ' '
        else:
            self.end_line()

    def handle_starttag(self, tag, attrs):
        if tag in _BREAKS:
            self._break(tag)
        if tag in _LISTS:
            self.level += 1
        elif tag == 'tr':
            self.in_row = True
        elif tag in _CELLS:
            self.cells.append('')
        elif tag == 'a':
            if self.link:       # a link can't be in a link: the one before wasn't closed
                self.end_link()
                self.cells[-1] += ' '
            self.link = [''.join(str(dict(attrs).get('href') or '').split()), '']
        elif tag in _UNSEEN:
            self.unseen = True

    def handle_endtag(self, tag):
        if tag in _BREAKS:
            self._break(tag)
        if tag in _LISTS:
            self.level = max(0, self.level - 1)
        elif tag == 'tr':
            self.in_row = False
        elif tag == 'a':
            self.end_link()
        elif tag in _UNSEEN:
            self.unseen = False

    def end_link(self):
        if not self.link:
            return
        (address, words), self.link = self.link, None
        if not re.match(r'https?://', address, re.I) or address in words:
            return
        short = words.strip()
        if short and short.rstrip('/') == address.split('://', 1)[1].rstrip('/') and self.cells[-1].endswith(words):
            self.cells[-1] = self.cells[-1][:-len(words)]       # "example.com": the address says it already
        self.cells[-1] += f' {address}'

    def handle_data(self, data):
        if self.unseen:
            return
        if self.link:
            self.link[1] += data
        for n, words in enumerate(data.split('\n')):
            if n:
                self._break('br')
            self.cells[-1] += words
