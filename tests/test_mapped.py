"""functions/mapped.py: an .npz's big arrays come back memory-mapped, equal
to what np.load gives, and an array that can't be mapped still loads."""

import os

import numpy as np
import pytest

from functions import mapped


@pytest.fixture
def root(tmp_path, monkeypatch):
    folder = tmp_path / 'cache'
    monkeypatch.setattr(mapped, 'ROOT', str(folder))
    return folder


def _write(path, compressed=True, scale=1):
    arrays = {'big': np.arange(100_000, dtype=np.int32) * scale,
              'words': np.array([b'cat', b'dog', b'emu'], dtype='S3'),
              'small': np.arange(10, dtype=np.int16)}
    (np.savez_compressed if compressed else np.savez)(path, **arrays)
    return arrays


@pytest.mark.parametrize('compressed', [True, False])
def test_big_arrays_are_mapped_and_equal(tmp_path, root, compressed):
    path = str(tmp_path / 'data.npz')
    arrays = _write(path, compressed)
    got = mapped.load_npz(path, min_bytes=1000)
    assert set(got) == set(arrays)
    assert isinstance(got['big'], np.memmap)
    assert not got['big'].flags.writeable
    assert not isinstance(got['small'], np.memmap)
    for name, a in arrays.items():
        assert got[name].dtype == a.dtype
        np.testing.assert_array_equal(got[name], a)


def test_only_the_named_arrays(tmp_path, root):
    path = str(tmp_path / 'data.npz')
    _write(path)
    assert set(mapped.load_npz(path, ['big', 'small'], min_bytes=1000)) == {'big', 'small'}


def test_a_second_load_reuses_the_copy(tmp_path, root):
    path = str(tmp_path / 'data.npz')
    _write(path)
    mapped.load_npz(path, min_bytes=1000)
    (folder,) = os.listdir(root)
    copy = root / folder / 'big.npy'
    before = copy.stat().st_mtime_ns
    mapped.load_npz(path, min_bytes=1000)
    assert copy.stat().st_mtime_ns == before


def test_a_rebuilt_file_is_never_read_from_the_old_copy(tmp_path, root):
    path = str(tmp_path / 'data.npz')
    _write(path)
    first = mapped.load_npz(path, min_bytes=1000)
    old_folder = set(os.listdir(root))
    del first  # let go of the old maps, so Windows can remove the old copy
    st = os.stat(path)
    _write(path, scale=3)
    # Make sure the rebuild changes the key even on a coarse clock.
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
    got = mapped.load_npz(path, min_bytes=1000)
    np.testing.assert_array_equal(got['big'], np.arange(100_000, dtype=np.int32) * 3)
    assert set(os.listdir(root)) != old_folder


def test_an_array_that_cant_be_mapped_still_loads(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / 'data.npz')
    arrays = _write(path)
    # A file where the cache folder should be: makedirs fails.
    blocker = tmp_path / 'not_a_folder'
    blocker.write_text('x')
    monkeypatch.setattr(mapped, 'ROOT', str(blocker))
    got = mapped.load_npz(path, min_bytes=1000)
    assert not isinstance(got['big'], np.memmap)
    np.testing.assert_array_equal(got['big'], arrays['big'])
    assert 'loaded into memory instead' in capsys.readouterr().out
