"""Shared pytest fixtures.

Living at the repo root so the app's top-level modules (``app``, ``data``,
``functions`` ...) are importable from the test files.
"""

import errno
import ipaddress
import os
import queue
import smtplib
import socket
import threading
import traceback

import mysql.connector
import mysql.connector.pooling
import pytest


# --- The guard: no test reaches a real database, mail server or the network.
#
# ``secret_pass.py`` points at the production JawsDB, so a local run carries
# its credentials. The per-module fixtures below each swap one module's
# db_cursor, which stops covering code the moment it moves to a shared module
# (it happened in October, with crowd.py). These patches sit under every
# module instead, set at import, before any app module connects: a MySQL
# connect or pool build to a host off this machine, an SMTP session, a name
# lookup, or a TCP connect to anywhere but this machine fails as in an
# outage, and is recorded. (Not covered: UDP sends and asyncio's own
# connects; the app uses neither.) App code swallows errors on its
# best-effort paths, so the record is what makes a leak visible: any attempt
# fails the run (pytest_sessionfinish). Loopback addresses and Unix sockets
# stay open, for local servers and the throwaway MySQL on 127.0.0.1. The
# record holds file, line and function names only, never a source line, so
# never a host or credentials. A test that patches one of these names itself
# gets the guarded version back when it ends.

NETWORK_ATTEMPTS = []   # (kind, test, frames, thread id)
_ATTEMPTS_LOCK = threading.Lock()


def _record(kind):
    frames = traceback.extract_stack(limit=12)[-8:-2]   # not the guard's frames
    with _ATTEMPTS_LOCK:
        NETWORK_ATTEMPTS.append((kind, os.environ.get('PYTEST_CURRENT_TEST', '?'),
                                 ''.join(f'  {f.filename}:{f.lineno} in {f.name}\n' for f in frames),
                                 threading.get_ident()))


def _is_loopback(host):
    """A numeric loopback address (IPv4, IPv6, or IPv4 inside IPv6), or
    localhost, read as 127.0.0.1. Never judged by how a name looks:
    127.0.0.1.example is a name like any other, resolved by public DNS."""
    if isinstance(host, bytes):
        host = host.decode('ascii', 'replace')
    if not isinstance(host, str):
        return False
    if host == 'localhost':
        host = '127.0.0.1'
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


_real_mysql_connect = mysql.connector.connect
_RealPool = mysql.connector.pooling.MySQLConnectionPool


def _guarded_mysql_connect(*args, **kwargs):
    if _is_loopback(kwargs.get('host')):
        return _real_mysql_connect(*args, **kwargs)
    _record('mysql.connect')
    raise mysql.connector.errors.InterfaceError('tests never reach a real database')


class _GuardedPool(_RealPool):
    # A subclass, not a stand-in: the connector checks every pool it lends a
    # connection from against this name (PooledMySQLConnection).
    def __init__(self, *args, **kwargs):
        if not _is_loopback(kwargs.get('host')):
            _record('mysql.pool')
            raise mysql.connector.errors.InterfaceError('tests never reach a real database')
        super().__init__(*args, **kwargs)


class _BlockedSMTP:
    def __init__(self, *args, **kwargs):
        _record('smtp')
        raise OSError('tests never send mail')


_AF_UNIX = getattr(socket, 'AF_UNIX', None)


def _local(sock, address):
    """A Unix socket (a file on this machine) or a loopback address."""
    if _AF_UNIX is not None and sock.family == _AF_UNIX:
        return True
    return isinstance(address, tuple) and _is_loopback(address[0])


_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _guarded_connect(self, address):
    if _local(self, address):
        return _real_connect(self, address)
    _record('socket')
    raise OSError('tests never reach the network')


def _guarded_connect_ex(self, address):
    if _local(self, address):
        return _real_connect_ex(self, address)
    _record('socket')
    return errno.ENETUNREACH


def _guarded_lookup(real, host_of):
    """A name or address lookup that only resolves loopback, or no host at
    all (None or '' asks for a local address to listen on)."""
    def lookup(*args, **kwargs):
        host = host_of(args, kwargs)
        if host in (None, '', b'') or _is_loopback(host):
            return real(*args, **kwargs)
        _record('dns')
        raise socket.gaierror(socket.EAI_NONAME, 'tests never look up a name')
    return lookup


def _first(args, kwargs):
    return kwargs.get('host', args[0] if args else None)


def _sockaddr_host(args, kwargs):
    return args[0][0] if args and isinstance(args[0], tuple) and args[0] else None


mysql.connector.connect = _guarded_mysql_connect
mysql.connector.pooling.MySQLConnectionPool = _GuardedPool
smtplib.SMTP = smtplib.SMTP_SSL = _BlockedSMTP
socket.socket.connect = _guarded_connect
socket.socket.connect_ex = _guarded_connect_ex
for _name in ('getaddrinfo', 'gethostbyname', 'gethostbyname_ex', 'gethostbyaddr'):
    setattr(socket, _name, _guarded_lookup(getattr(socket, _name), _first))
socket.getnameinfo = _guarded_lookup(socket.getnameinfo, _sockaddr_host)


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


BROWSER_TESTS = _norm(os.path.join(os.path.dirname(__file__), 'tests', 'browser'))


def pytest_ignore_collect(collection_path, config):
    """tests/browser runs only when named (`pytest tests/browser`): it drives
    a real Chrome and takes minutes, so a plain `pytest`, CI's pytest job and
    the quick local run leave it out. CI runs it in its own job."""
    if _norm(collection_path) != BROWSER_TESTS:
        return None
    named = any(_norm(arg.split('::')[0]).startswith(BROWSER_TESTS) for arg in config.args)
    return None if named else True


@pytest.hookimpl(optionalhook=True)      # only there with pytest-xdist
def pytest_testnodedown(node, error):
    """With -n each worker keeps a record of its own and only the main
    process's exit code counts, so a worker hands its record over as it ends."""
    NETWORK_ATTEMPTS.extend(getattr(node, 'workeroutput', {}).get('network_attempts', ()))


def pytest_sessionfinish(session, exitstatus):
    if hasattr(session.config, 'workeroutput'):      # a worker of pytest-xdist
        session.config.workeroutput['network_attempts'] = NETWORK_ATTEMPTS
    # Only a clean run turns red: an interrupted run, a usage error or no
    # tests collected keep their own exit codes.
    if NETWORK_ATTEMPTS and exitstatus == 0:
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    if not NETWORK_ATTEMPTS:
        return
    terminalreporter.section(
        f'{len(NETWORK_ATTEMPTS)} reach(es) for a real database, mail server or the network', red=True)
    for kind, test, frames, _thread in NETWORK_ATTEMPTS:
        terminalreporter.write_line(f'{kind} in {test}')
        terminalreporter.write_line(frames)


@pytest.fixture
def network_attempts():
    """The guard's record, for the guard's own tests: what the test's own
    thread adds is dropped when it ends, so those don't fail the run. A leak
    from another thread meanwhile (an earlier test's background work) stays
    in the record and still does."""
    start, me = len(NETWORK_ATTEMPTS), threading.get_ident()
    yield NETWORK_ATTEMPTS
    with _ATTEMPTS_LOCK:
        NETWORK_ATTEMPTS[start:] = [a for a in NETWORK_ATTEMPTS[start:] if a[3] != me]


@pytest.fixture(autouse=True)
def no_write_behind(monkeypatch):
    """Keep the write-behind drain off, for every test in the suite.

    ``secret_pass.py`` points at the production JawsDB, so a drain thread
    started during a test writes real rows to the live ``app_visits`` - and
    the routes that call ``log_page_visit`` are exactly the ones the smoke
    tests GET. Swapping the queue as well as stubbing the starter means each
    test also sees an empty queue it can assert against.
    """
    import extensions

    monkeypatch.setattr(extensions, "_ensure_drain", lambda: None)
    monkeypatch.setattr(extensions, "_log_queue",
                        queue.Queue(maxsize=extensions._LOG_QUEUE_MAX))


@pytest.fixture(autouse=True)
def no_board_reads(monkeypatch):
    """Start every test with an empty blossom_boards and smush_boards, and no
    board memo.

    /blossom's and /smush's GETs read today's board from those tables (the
    "today's board" sections of routes/blossom.py and routes/smush.py).
    ``secret_pass.py`` points at the production JawsDB, so the smoke tests
    that GET those pages would read it. tests/test_blossom_boards.py and
    tests/test_smush_boards.py put tables of their own in place of these.
    Their admin pages' Served Words tab reads the latest approvals from the
    same tables (recent_approvals): none here either.
    """
    import routes.blossom as blossom
    import routes.smush as smush

    for module in (blossom, smush):
        monkeypatch.setattr(module, "rows_logged_between", lambda first, last: [])
        monkeypatch.setattr(module, "recent_approvals", lambda days=3: [])
        module._board.forget()


@pytest.fixture(autouse=True)
def no_ribbit_db(monkeypatch):
    """Keep /ribbit off the database, for every test.

    Its GET reads today's boards from ribbit_boards (routes/ribbit.py
    page_offers): ``secret_pass.py`` points at the production JawsDB. Every
    cursor in routes/ribbit.py fails here, as in an outage (the page fails
    safe), and its memos start empty. tests/test_ribbit_boards.py puts a
    table of its own in place.
    """
    import routes.ribbit as ribbit

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(ribbit, "db_cursor", down)
    ribbit._offers.forget()
    ribbit._hints.forget()


@pytest.fixture(autouse=True)
def no_circuits_db(monkeypatch):
    """Keep /circuits off the database, for every test.

    Its solves read James's added pairs and answers, and today's boards come
    from circuits_boards: ``secret_pass.py`` points at the production JawsDB.
    Every cursor in routes/circuits.py fails here, as in an outage (the page
    fails safe), and its memos start empty. tests/test_circuits_boards.py
    puts tables of its own in place of these.
    """
    import routes.circuits as circuits

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(circuits, "db_cursor", down)
    circuits._boards.forget()
    circuits._approved.forget()
    monkeypatch.setattr(circuits, "_extra", {"value": None, "expires": 0.0, "gen": 0})
    monkeypatch.setattr(circuits, "_verdicts", {})


@pytest.fixture(scope="session")
def typeshift_index():
    """/typeshift's index of the plain word list, built once a session."""
    from data import words
    from functions import typeshift as ts
    return ts.Index.build(words)


@pytest.fixture(autouse=True)
def no_typeshift_db(monkeypatch, typeshift_index):
    """Keep /typeshift off the database, for every test.

    Its solves read Typeshift's word corrections and its word reports vote
    (both through crowd.py), and today's boards come from typeshift_boards:
    ``secret_pass.py`` points at the production JawsDB. Every cursor in
    routes/typeshift.py and crowd.py fails here, as in an outage (the page
    fails safe), the word list is the plain one with no corrections to read,
    and the boards memo starts empty. A test's own fixture can still put a
    fake in either place (tests/test_typeshift_boards.py,
    tests/test_typeshift_crowd.py and the other crowd games' tests do).
    """
    import crowd
    import routes.typeshift as typeshift

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(typeshift, "db_cursor", down)
    monkeypatch.setattr(crowd, "db_cursor", down)
    typeshift._boards.forget()
    monkeypatch.setattr(typeshift, "_index", {"value": typeshift_index, "expires": float("inf")})


@pytest.fixture(autouse=True)
def no_misc_db(monkeypatch):
    """Keep routes/misc.py off the database, for every test.

    /jj_admin reads James's layout of it from admin_settings, and the
    feedback form writes there too: ``secret_pass.py`` points at the
    production JawsDB. Every cursor in routes/misc.py fails here, as in an
    outage (the hub shows its built-in layout). tests/test_admin_layout.py
    puts a fake table of its own in place. The home page's popular solvers
    start with an empty memo, and no read thread is ever started (tests/
    test_home_popular.py runs the read itself).
    """
    import routes.misc as misc

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(misc, "db_cursor", down)
    monkeypatch.setattr(misc, "_spawn", lambda target: None)
    monkeypatch.setattr(misc, "_popular", {"paths": [], "expires": 0.0, "reading": False})


@pytest.fixture(autouse=True)
def no_four_by_three_db(monkeypatch):
    """Keep /4x3 off the database, for every test.

    Today's boards, players' marks and James's answers come from
    four_by_three_boards, and the solver's weights are fit on his answers:
    ``secret_pass.py`` points at the production JawsDB. Every cursor in
    routes/four_by_three.py fails here, as in an outage (the page fails
    safe), the memos start empty, and the weights are the defaults, as if
    already read. tests/test_four_by_three_boards.py puts tables of its own
    in place of these.
    """
    import routes.four_by_three as fbt_route
    from functions import four_by_three as fbt

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(fbt_route, "db_cursor", down)
    fbt_route._forget_boards()
    monkeypatch.setattr(fbt_route, "_tuning", {"value": (fbt.DEFAULT_WEIGHTS, 0), "expires": float("inf")})


@pytest.fixture(autouse=True)
def no_connections_db(monkeypatch):
    """Keep /connections off the database, for every test, as
    no_four_by_three_db does for /4x3: every cursor in routes/connections.py
    fails here, as in an outage (the page fails safe), and its memos start
    empty. tests/test_connections_boards.py puts tables of its own in place
    of these.
    """
    import routes.connections as con_route

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(con_route, "db_cursor", down)
    con_route._forget_boards()


@pytest.fixture(autouse=True)
def no_strands_db(monkeypatch):
    """Keep /strands off the database, for every test, as no_connections_db
    does for /connections: every cursor in routes/strands.py fails here, as
    in an outage (the page fails safe), and its memos start empty, solves
    included. tests/test_strands_boards.py puts tables of its own in place
    of these.
    """
    from collections import OrderedDict

    import routes.strands as str_route

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(str_route, "db_cursor", down)
    str_route._boards.forget()
    str_route._answers.forget()
    str_route._approved.forget()
    monkeypatch.setattr(str_route, "_solves", OrderedDict())


@pytest.fixture(autouse=True)
def no_waffle_db(monkeypatch):
    """Keep /waffle off the database, for every test, as no_strands_db does
    for /strands: every cursor in routes/waffle.py fails here, as in an
    outage (the page fails safe), and its memos start empty, solves
    included. tests/test_waffle_boards.py puts tables of its own in place of
    these.
    """
    from collections import OrderedDict

    import routes.waffle as waf_route

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(waf_route, "db_cursor", down)
    waf_route._boards.forget()
    waf_route._answers.forget()
    monkeypatch.setattr(waf_route, "_solves", OrderedDict())


@pytest.fixture(autouse=True)
def no_four_by_six_db(monkeypatch):
    """Keep /4x6's today's boards off the database, for every test.

    Boards are logged to and read from four_by_six_boards, and
    ``secret_pass.py`` points at the production JawsDB. Every cursor in
    routes/four_by_six.py fails here, as in an outage (the page fails safe),
    and its memo starts empty. tests/test_four_by_six_boards.py puts a table
    of its own in place of these.
    """
    import routes.four_by_six as fbs_route

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(fbs_route, "db_cursor", down)
    fbs_route._boards.forget()


@pytest.fixture(autouse=True)
def no_firsts_db(monkeypatch):
    """Keep /firsts' today's boards and answers off the database, for every
    test, as no_four_by_six_db does for /4x6: every cursor in routes/firsts.py
    fails here, and its memos start empty. tests/test_firsts_boards.py puts
    a table of its own in place of these.
    """
    import routes.firsts as firsts_route

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(firsts_route, "db_cursor", down)
    firsts_route._boards.forget()
    firsts_route._answers.forget()
    firsts_route._approved.forget()
    firsts_route._solve_memo.clear()


@pytest.fixture(scope="session")
def cube_clear_lexicon():
    """/cube_clear's word list (the plain one), built once a session."""
    from data import words
    from functions import cube_clear as cc
    return cc.Lexicon.build(words)


@pytest.fixture(autouse=True)
def no_cube_clear_db(monkeypatch, cube_clear_lexicon):
    """Keep /cube_clear off the database, for every test, as no_typeshift_db
    does for /typeshift: every cursor in routes/cube_clear.py fails here, the
    word list is the plain one with no corrections to read, and the boards
    memo and the plan memo start empty. Solves search for a short time only.
    tests/test_cube_clear_boards.py puts tables of its own in place of these.
    """
    from collections import OrderedDict

    import routes.cube_clear as cube_clear

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(cube_clear, "db_cursor", down)
    cube_clear._boards.forget()
    monkeypatch.setattr(cube_clear, "_plans", OrderedDict())
    monkeypatch.setattr(cube_clear, "_lexicon", {"value": cube_clear_lexicon, "expires": float("inf")})
    monkeypatch.setattr(cube_clear, "SOLVE_SECONDS", 0.5)
    monkeypatch.setattr(cube_clear, "ADMIN_SOLVE_SECONDS", 0.5)


@pytest.fixture(scope="session")
def spelltower_lexicon():
    """/spelltower's word list (the plain one), built once a session."""
    from data import word_pop, words
    from functions import spelltower as st
    return st.Lexicon.build(words, word_pop)


@pytest.fixture(autouse=True)
def no_spelltower_db(monkeypatch, spelltower_lexicon):
    """Keep /spelltower off the database, for every test, as no_cube_clear_db
    does for /cube_clear: every cursor in routes/spelltower.py fails here, the
    word list is the plain one with no corrections to read, and its memos
    start empty. Solves search for a short time only.
    tests/test_spelltower_boards.py puts tables of its own in place of these.
    """
    from collections import OrderedDict

    import routes.spelltower as spelltower

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(spelltower, "db_cursor", down)
    spelltower._boards.forget()
    monkeypatch.setattr(spelltower, "_plans", OrderedDict())
    monkeypatch.setattr(spelltower, "_known", OrderedDict())
    monkeypatch.setattr(spelltower, "_lexicon", {"value": spelltower_lexicon, "expires": float("inf")})
    monkeypatch.setattr(spelltower, "SOLVE_SECONDS", 0.2)
    monkeypatch.setattr(spelltower, "ADMIN_SOLVE_SECONDS", 0.2)


@pytest.fixture(scope="session")
def bongo_lexicon():
    """/bongo's word list (the plain one), built once a session."""
    import routes.bongo as bongo
    return bongo._build_lexicon(set(), set())


@pytest.fixture(autouse=True)
def no_bongo_db(monkeypatch, bongo_lexicon):
    """Keep /bongo off the database, for every test, as no_cube_clear_db does
    for /cube_clear: every cursor in routes/bongo.py fails here, the word
    list is the plain one with no corrections to read, and its memos start
    empty. Solves search for a short time only. tests/test_bongo_boards.py
    puts tables of its own in place of these."""
    from collections import OrderedDict

    import routes.bongo as bongo

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(bongo, "db_cursor", down)
    bongo._boards.forget()
    monkeypatch.setattr(bongo, "_plans", OrderedDict())
    monkeypatch.setattr(bongo, "_lexicon", {"value": bongo_lexicon, "expires": float("inf")})
    monkeypatch.setattr(bongo, "SOLVE_SECONDS", 0.5)
    monkeypatch.setattr(bongo, "ADMIN_SOLVE_SECONDS", 0.5)


@pytest.fixture(scope="session")
def weaver_lexicon():
    """/weaver's word list (the plain file, no corrections), built once a
    session."""
    import routes.weaver as weaver
    return weaver._build_lexicon(set(), set())


@pytest.fixture(autouse=True)
def no_weaver_db(monkeypatch, weaver_lexicon):
    """Keep /weaver off the database, for every test, as no_cube_clear_db
    does for /cube_clear: every cursor in routes/weaver.py fails here, the
    word list is the plain file with no corrections to read, and the boards
    memo and the solve memo start empty. tests/test_weaver_boards.py puts
    tables of its own in place of these.
    """
    from collections import OrderedDict

    import routes.weaver as weaver

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(weaver, "db_cursor", down)
    weaver._boards.forget()
    monkeypatch.setattr(weaver, "_solves", OrderedDict())
    monkeypatch.setattr(weaver, "_lexicon", {"value": weaver_lexicon, "expires": float("inf")})


@pytest.fixture(autouse=True)
def no_semantle_db(monkeypatch):
    """Keep /semantle off the database, for every test, as no_cube_clear_db
    does for /cube_clear: every cursor in routes/semantle.py fails here, no
    words are removed, and the day's word memo starts empty.
    tests/test_semantle_boards.py puts a table of its own in place of these.
    """
    import routes.semantle as semantle_route

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(semantle_route, "db_cursor", down)
    semantle_route._words.forget()
    monkeypatch.setattr(semantle_route, "_corrections", {"value": frozenset(), "expires": float("inf")})


@pytest.fixture(autouse=True)
def no_contexto_db(monkeypatch):
    """Keep /contexto off the database, for every test, as no_semantle_db
    does for /semantle. tests/test_contexto_boards.py puts a table of its own
    in place of these.
    """
    import routes.contexto as contexto_route

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(contexto_route, "db_cursor", down)
    contexto_route._words.forget()
    monkeypatch.setattr(contexto_route, "_corrections", {"value": frozenset(), "expires": float("inf")})


@pytest.fixture(autouse=True)
def no_doghorse_db(monkeypatch):
    """Keep /doghorse off the database, for every test, as no_semantle_db
    does for /semantle: every cursor in routes/doghorse.py fails here (the
    page fails safe) and the puzzle memo starts empty.
    tests/test_doghorse.py puts a table of its own in place of these.
    """
    import routes.doghorse as doghorse_route

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(doghorse_route, "db_cursor", down)
    monkeypatch.setattr(doghorse_route, "_puzzle_cache", {})
    monkeypatch.setattr(doghorse_route, "_first", {"value": None, "expires": 0.0})


@pytest.fixture(autouse=True)
def no_pulse_db(monkeypatch):
    """Keep Pulse off the database, for every test: it holds James's own task
    list, and ``secret_pass.py`` points at the production JawsDB. Every cursor
    in functions/pulse_store.py fails here, as in an outage, and nothing is in
    memory. tests/test_pulse.py puts a database of its own in place of it.
    """
    from functions import pulse_store

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(pulse_store, "db_cursor", down)
    for store in (pulse_store.REAL, pulse_store.PRACTICE):
        store.forget()


@pytest.fixture(autouse=True)
def no_espresso_db(monkeypatch):
    """Keep the espresso pages off the database, for every test: they read
    and write the shot log, and ``secret_pass.py`` points at the production
    JawsDB. tests/test_espresso.py puts tables of its own in place of it.
    """
    import routes.espresso as espresso_route

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(espresso_route, "db_cursor", down)


@pytest.fixture(autouse=True)
def no_chainle_best_db(monkeypatch):
    """Keep /chainle's confirmed words off the database, for every test.

    Every solve looks up its round in the memo of chainle_best, and
    ``secret_pass.py`` points at the production JawsDB. The memo starts
    read and empty here. tests/test_chainle_best.py fills it, or lets it
    read a table of its own. Today's sets start unread.
    """
    import routes.chainle as chainle

    monkeypatch.setattr(chainle, "_best", {"value": {}, "expires": float("inf"), "gen": 0, "reads": 0, "read": 0})
    chainle._sets.forget()


@pytest.fixture(autouse=True)
def no_gtp_boards_db(monkeypatch):
    """Keep /guess_the_phrase's today's board off the database, for every
    test.

    Boards are logged to and read from gtp_boards, and ``secret_pass.py``
    points at the production JawsDB. Every cursor in
    routes/guess_the_phrase.py fails here, as in an outage (the page fails
    safe), and its memo starts empty. tests/test_gtp_boards.py puts a table
    of its own in place of these.
    """
    import routes.guess_the_phrase as gtp

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(gtp, "db_cursor", down)
    gtp._board.forget()


@pytest.fixture(autouse=True)
def no_wordiply_db(monkeypatch):
    """Keep /wordiply off the database, for every test.

    Starters are logged to and read from wordiply_boards, every search reads
    Wordiply's word corrections (through crowd.py), and ``secret_pass.py``
    points at the production JawsDB. Every cursor in routes/wordiply.py fails
    here, as in an outage (the page fails safe), its starter memo starts
    empty, and there are no corrections to read. tests/test_wordiply_boards.py
    and tests/test_wordiply_crowd.py put tables of their own in place of
    these.
    """
    import routes.wordiply as wordiply

    def down():
        raise RuntimeError("no database in tests")

    monkeypatch.setattr(wordiply, "db_cursor", down)
    wordiply._starters.forget()
    monkeypatch.setattr(wordiply, "_corrections", {"value": (frozenset(), frozenset()), "expires": float("inf")})


@pytest.fixture(autouse=True)
def no_ice_builds(monkeypatch):
    """Never really build an ICE COLD table in a test, for every test.

    A full-board build takes a minute and ~110 MB, and its pool reads ✗
    counts from smush_word_votes - the production JawsDB, through
    ``secret_pass.py``. Any read of a day's board can start one
    (routes/smush.py _prewarm_ice), so today's boards' cache here keeps its
    build threads in a list instead of running them, its sweeper never
    starts, and its caches start empty. tests/test_smush_ice.py runs the
    builds it needs by hand.
    """
    import routes.smush_ice as smush_ice
    from functions import smush_ice_cold as ice

    builds = []
    monkeypatch.setattr(smush_ice, "TODAY_TABLES",
                        smush_ice.today_tables(spawn=builds.append, may_start=None,
                                               must_shed=None, may_refresh=None))
    monkeypatch.setattr(smush_ice, "EXACT", ice.ExactCache())
    monkeypatch.setattr(smush_ice, "SIMS", ice.ExactCache())
    monkeypatch.setattr(smush_ice, "SWEEPER", ice.IdleSweeper(
        lambda: (smush_ice.TODAY_TABLES, smush_ice.EXACT), start=lambda loop: None))
    monkeypatch.setattr(smush_ice, "_vote_counts", {})
    monkeypatch.setattr(smush_ice, "_board_results", {})
    monkeypatch.setattr(smush_ice, "_openings", type(smush_ice._openings)())
    monkeypatch.setattr(smush_ice, "_built", {})
    return builds


@pytest.fixture(scope="session")
def flask_app():
    # Importing app.py wires the blueprints, SSLify and ProxyFix.
    from app import app
    from extensions import limiter

    app.config.update(TESTING=True)
    limiter.enabled = False  # don't let rate limits make the suite flaky
    return app


@pytest.fixture
def client(flask_app):
    c = flask_app.test_client()
    # Heroku's router sets X-Forwarded-Proto; mimic it so Flask-SSLify doesn't
    # 301-redirect every test request to https.
    c.environ_base["HTTP_X_FORWARDED_PROTO"] = "https"
    return c


@pytest.fixture(autouse=True)
def no_calendar(monkeypatch):
    """Pulse has no Google Calendar in a test, whatever this machine's settings
    say. A test that wants one sets it up itself."""
    import config

    monkeypatch.setattr(config, 'GCAL_KEY_JSON', None)
    monkeypatch.setattr(config, 'GCAL_CALENDARS', None)


@pytest.fixture(autouse=True)
def no_sign_in_code(monkeypatch):
    """Nor a key for Pulse's sign-in code."""
    import config

    monkeypatch.setattr(config, 'PULSE_CODE_KEY', None)
