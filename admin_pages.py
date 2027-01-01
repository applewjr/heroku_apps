"""The admin hub's cards (/jj_admin) and James's layout of them.

James lays the hub out as an outline he edits in a text box on the page:

    # Group
    ## Sub group
    /path            (anything after the path is ignored: the box shows the title there)

The outline is kept in MySQL (admin_settings, name 'hub_layout'; see
mysql_tables/admin_settings.sql). Every card stays reachable whatever the
outline says: a page it leaves out shows under "Unsorted" at the top, so a
new admin page is never lost, and a path that no longer exists is dropped
when the page is drawn. A test fails if a password page isn't a card here.
"""

from typing import NamedTuple

# path -> title. The ETL dashboard's sheets are added from
# etl_dash_queries.yaml (cards()), since they come and go with it.
ADMIN_CARDS = {
    '/pulse': 'Pulse',
    '/blossom_admin': 'Blossom Admin',
    '/smush_admin': 'Smush Admin',
    '/chainle_admin': 'Chainle Admin',
    '/wordiply_admin': 'Wordiply Admin',
    '/semantle_admin': 'Semantle Admin',
    '/contexto_admin': 'Contexto Admin',
    '/4x3_admin': '4x3 Admin',
    '/connections_admin': 'Connections Admin',
    '/strands_admin': 'Strands Admin',
    '/waffle_admin': 'Waffle Admin',
    '/4x6_admin': '4x6 Admin',
    '/ribbit_admin': 'Ribbit Admin',
    '/circuits_admin': 'Circuits Admin',
    '/cube_clear_admin': 'Cube Clear Admin',
    '/spelltower_admin': 'SpellTower Admin',
    '/bongo_admin': 'Bongo Admin',
    '/weaver_admin': 'Weaver Admin',
    '/typeshift_admin': 'Typeshift Admin',
    '/firsts_admin': 'Firsts Admin',
    '/guess_the_phrase_admin': 'Guess The Phrase Admin',
    '/doghorse_admin': 'DogHorse Admin',
    '/doghorse_admin/try': 'DogHorse Test Play',
    '/4x3_admin/board': '4x3 Board Entry',
    '/connections_admin/board': 'Connections Board Entry',
    '/strands_admin/board': 'Strands Board Entry',
    '/waffle_admin/board': 'Waffle Board Entry',
    '/4x6_admin/board': '4x6 Board Entry',
    '/ribbit_admin/board': 'Ribbit Board Entry',
    '/circuits_admin/board': 'Circuits Board Entry',
    '/cube_clear_admin/board': 'Cube Clear Board Entry',
    '/spelltower_admin/board': 'SpellTower Board Entry',
    '/bongo_admin/board': 'Bongo Board Entry',
    '/weaver_admin/board': 'Weaver Board Entry',
    '/typeshift_admin/board': 'Typeshift Board Entry',
    '/firsts_admin/board': 'Firsts Board Entry',
    '/ribbit_dev': 'Ribbit Dev',
    '/espresso': 'Espresso',
    '/espresso/setup': 'Espresso Setup',
    '/espresso/history': 'Espresso History',
}

# The hub as it was laid out before James could change it, and what it falls
# back to when his outline can't be read. {etl} is the dashboard's sheets.
DEFAULT_OUTLINE = """\
# Every day
/pulse
# Word lists and player reports
## Manual
/blossom_admin
/smush_admin
/chainle_admin
/wordiply_admin
/semantle_admin
/contexto_admin
## Text Entry
/4x3_admin
/connections_admin
/strands_admin
/waffle_admin
/4x6_admin
/ribbit_admin
/circuits_admin
/cube_clear_admin
/spelltower_admin
/bongo_admin
/weaver_admin
/typeshift_admin
/firsts_admin
/guess_the_phrase_admin
# ETL dashboard
{etl}
# My games
/doghorse_admin
/doghorse_admin/try
# Board entry
/4x3_admin/board
/connections_admin/board
/strands_admin/board
/waffle_admin/board
/4x6_admin/board
/ribbit_admin/board
/circuits_admin/board
/cube_clear_admin/board
/spelltower_admin/board
/bongo_admin/board
/weaver_admin/board
/typeshift_admin/board
/firsts_admin/board
# Not public yet
/ribbit_dev
# Espresso
/espresso
/espresso/setup
/espresso/history
"""

UNSORTED = 'Unsorted'
OUTLINE_MAX = 10000         # characters; the real outline is about 1,500
NAME_MAX = 60


class Sub(NamedTuple):
    name: str               # '' for the cards straight under the group's heading
    paths: list


class Group(NamedTuple):
    name: str
    subs: list


class OutlineError(ValueError):
    """The outline James typed can't be saved: str() says which lines."""


def cards(etl_rounds):
    """{path: title}: every card, the ETL sheets included. etl_rounds is
    [(round, name)] as the hub's route builds it."""
    return {**ADMIN_CARDS, **{f'/etl_dash/{number}': name for number, name in etl_rounds}}


def default_outline(etl_rounds):
    return DEFAULT_OUTLINE.format(etl='\n'.join(f'/etl_dash/{number}' for number, _ in etl_rounds))


def parse_outline(text, known, strict=False):
    """[Group] from an outline. With strict (a save), any line that isn't a
    heading or a known path, a path twice, or a path before the first
    heading raises OutlineError naming every such line. Without (drawing
    the page), those lines are skipped."""
    if strict and len(text) > OUTLINE_MAX:
        raise OutlineError(f'The outline is over {OUTLINE_MAX:,} characters.')
    groups, seen, problems = [], set(), []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith('#'):
            level = 2 if line.startswith('##') else 1
            name = line.lstrip('#').strip()[:NAME_MAX]
            if not name:
                problems.append(f'line {number}: a heading needs a name')
            elif level == 1:
                groups.append(Group(name, [Sub('', [])]))
            elif not groups:
                problems.append(f'line {number}: a sub group comes after a # group')
            else:
                groups[-1].subs.append(Sub(name, []))
            continue
        path = line.split()[0]
        if not path.startswith('/'):
            problems.append(f'line {number}: start a line with #, ## or a page path')
        elif path not in known:
            problems.append(f'line {number}: no admin page {path}')
        elif path in seen:
            problems.append(f'line {number}: {path} is listed twice')
        elif not groups:
            problems.append(f'line {number}: {path} comes before any # group')
        else:
            seen.add(path)
            groups[-1].subs[-1].paths.append(path)
    if strict and problems:
        raise OutlineError('; '.join(problems[:8]) + (f' (and {len(problems) - 8} more)' if len(problems) > 8 else ''))
    return groups


def layout(text, known):
    """[Group] for the page: James's outline (or the default if empty),
    with any card it leaves out under Unsorted at the top, and no empty
    groups or sub groups."""
    groups = parse_outline(text, known)
    placed = {p for g in groups for s in g.subs for p in s.paths}
    missing = [p for p in known if p not in placed]
    if missing:
        groups.insert(0, Group(UNSORTED, [Sub('', missing)]))
    out = []
    for group in groups:
        subs = [s for s in group.subs if s.paths]
        if subs:
            out.append(Group(group.name, subs))
    return out


def outline_text(groups, known):
    """The outline for the text box: groups as drawn, each path followed by
    its card's title so the box reads easily (the title is ignored on save)."""
    lines = []
    for group in groups:
        lines.append(f'# {group.name}')
        for sub in group.subs:
            if sub.name:
                lines.append(f'## {sub.name}')
            for path in sub.paths:
                lines.append(f'{path:<26} {known[path]}')
        lines.append('')
    return '\n'.join(lines).rstrip() + '\n'
