"""The suite-wide guard in conftest.py: a test that reaches for a real
database, mail server or the network fails as in an outage, and the reach is
recorded so the run fails. Loopback stays open. The network_attempts fixture
drops what these tests add, so they don't fail the run themselves."""

import os
import socket
import subprocess
import sys

import mysql.connector
import mysql.connector.pooling
import pytest
import smtplib


def _kinds(attempts, start):
    return [a[0] for a in attempts[start:]]


def test_a_database_connect_fails_like_an_outage_and_is_recorded(network_attempts):
    start = len(network_attempts)
    with pytest.raises(mysql.connector.errors.InterfaceError):
        mysql.connector.connect(host='example.invalid', user='nobody', password='never-a-secret')
    assert _kinds(network_attempts, start) == ['mysql.connect']
    kind, test, frames, _thread = network_attempts[-1]
    assert 'test_a_database_connect_fails' in test and 'test_network_guard.py:' in frames
    # File, line and function only: not even the literals on the line above.
    record = kind + test + frames
    assert 'example.invalid' not in record and 'never-a-secret' not in record


def test_a_pool_build_fails_and_is_recorded(network_attempts):
    start = len(network_attempts)
    with pytest.raises(mysql.connector.errors.InterfaceError):
        mysql.connector.pooling.MySQLConnectionPool(pool_name='t', pool_size=1, host='example.invalid')
    assert _kinds(network_attempts, start) == ['mysql.pool']


def test_a_pool_on_this_machine_lends_its_connections(network_attempts, monkeypatch):
    # The connector checks every pool it lends a connection from against its
    # own MySQLConnectionPool name, which the guard took over. No server
    # here: the pool starts empty and lends an unconnected connection.
    pooling = mysql.connector.pooling
    monkeypatch.setattr(pooling.MySQLConnectionPool, 'add_connection', lambda self, cnx=None: None)
    start = len(network_attempts)
    pool = pooling.MySQLConnectionPool(pool_name='t', pool_size=1, host='127.0.0.1')
    assert pooling.PooledMySQLConnection(pool, pooling.MySQLConnection())
    assert _kinds(network_attempts, start) == []


def test_a_mysql_on_this_machine_reaches_the_real_driver(network_attempts):
    # The throwaway MySQL runs on 127.0.0.1. Here nothing listens on the
    # port, so the real driver itself fails, and nothing is recorded.
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    start = len(network_attempts)
    with pytest.raises(mysql.connector.Error):
        mysql.connector.connect(host='127.0.0.1', port=port, user='nobody', connection_timeout=1)
    assert _kinds(network_attempts, start) == []


def test_mail_fails_and_is_recorded(network_attempts):
    start = len(network_attempts)
    with pytest.raises(OSError):
        smtplib.SMTP('smtp.example.invalid', 587)
    assert _kinds(network_attempts, start) == ['smtp']
    assert 'smtp.example.invalid' not in ''.join(map(str, network_attempts[-1]))


def test_a_socket_off_this_machine_is_refused_and_recorded(network_attempts):
    start = len(network_attempts)
    with socket.socket() as sock:
        with pytest.raises(OSError):
            sock.connect(('192.0.2.1', 3306))   # TEST-NET-1: never routed
        assert sock.connect_ex(('192.0.2.1', 3306)) != 0
    assert _kinds(network_attempts, start) == ['socket', 'socket']


def test_a_name_that_only_looks_local_is_refused(network_attempts):
    start = len(network_attempts)
    with socket.socket() as sock:
        with pytest.raises(OSError):
            sock.connect(('127.0.0.1.example.invalid', 80))
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo('127.0.0.1.example.invalid', 80)
    assert _kinds(network_attempts, start) == ['socket', 'dns']


def test_every_kind_of_lookup_is_refused_and_recorded(network_attempts):
    start = len(network_attempts)
    for lookup in (lambda: socket.gethostbyname('db.example.invalid'),
                   lambda: socket.gethostbyname_ex('db.example.invalid'),
                   lambda: socket.gethostbyaddr('192.0.2.1'),
                   lambda: socket.getnameinfo(('192.0.2.1', 80), 0)):
        with pytest.raises(OSError):
            lookup()
    assert _kinds(network_attempts, start) == ['dns'] * 4


def test_loopback_stays_open(network_attempts):
    start = len(network_attempts)
    with socket.socket() as server:
        server.bind(('127.0.0.1', 0))
        server.listen()
        with socket.create_connection(server.getsockname(), timeout=2):
            pass
    assert socket.getaddrinfo('localhost', 80) and socket.getaddrinfo('::ffff:127.0.0.1', 80)
    assert socket.gethostbyname('localhost') == '127.0.0.1'
    numeric = socket.NI_NUMERICHOST | socket.NI_NUMERICSERV
    assert socket.getnameinfo(('127.0.0.1', 80), numeric) == ('127.0.0.1', '80')
    assert _kinds(network_attempts, start) == []


def test_a_reach_from_one_of_several_workers_fails_the_run_too(tmp_path):
    # CI runs the suite with -n 4. Only the main process's exit code counts
    # there: without conftest.py's hand-over this run would pass.
    pytest.importorskip('xdist')
    (tmp_path / 'pytest.ini').write_text('[pytest]\n')
    (tmp_path / 'test_reach.py').write_text(
        "import socket\n\n\ndef test_reach():\n    try:\n"
        "        socket.create_connection(('192.0.2.1', 80), timeout=1)\n    except OSError:\n        pass\n")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    own = {k: v for k, v in os.environ.items() if not k.startswith(('PYTEST_', 'COV_'))}     # not this run's own settings
    run = subprocess.run([sys.executable, '-m', 'pytest', '-n', '2', '-p', 'conftest', '-p', 'no:cacheprovider', str(tmp_path)],
                         cwd=tmp_path, env={**own, 'PYTHONPATH': os.pathsep.join([root, os.environ.get('PYTHONPATH', '')])},
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 1 and '1 passed' in run.stdout and ' in test_reach.py::test_reach' in run.stdout, run.stdout + run.stderr
