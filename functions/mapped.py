"""Load an .npz's big arrays as read-only memory maps instead of copies.

numpy can map a .npy file (np.load(mmap_mode='r')) but not an array inside an
.npz. Each member of an .npz is itself a .npy file, though, so the big ones
are streamed out once (a few KB at a time) to a `.mapped` folder beside the
.npz (on the dyno, its own disk under /app; gitignored) and mapped from
there. Not the temp folder: on some Linux systems /tmp is tmpfs, which is
RAM, so a copy there would save nothing.

Why: mapped pages are file-backed. The OS keeps them in its page cache and
can drop and re-read them, and they are not the process's own memory, which
is what Heroku's quota counts (RssAnon, see helpers.rss_mb). Read speed is
the same once a page has been touched. Semantle's vectors (functions/
semantle.py) are mapped the same way, from a .npy shipped as is.

The folder is named after the .npz and its size and modification time, so a
rebuilt file is never read from an old copy. Anything that can't be mapped
(a full disk, a read-only temp folder) is loaded the ordinary way instead,
which costs memory, not the page.
"""

import os
import shutil
import tempfile
import zipfile

import numpy as np

# Arrays smaller than this are loaded the ordinary way: a map costs a file
# and a page-rounded mapping, which isn't worth it for a few KB.
MIN_BYTES = 256 * 1024
# Where the copies go; None means a `.mapped` folder beside each .npz.
# Tests point it elsewhere.
ROOT = None


def load_npz(path, names=None, min_bytes=MIN_BYTES):
    """{name: array} for the .npz's arrays (all of them, or those in
    `names`). Arrays of at least min_bytes are read-only np.memmaps."""
    base = os.path.basename(path)
    root = ROOT or os.path.join(os.path.dirname(os.path.abspath(path)), '.mapped')
    out = {}
    # One open file for the folder name and every read, so a build that
    # swaps in a new .npz mid-load (os.replace) can't mix two versions.
    with open(path, 'rb') as f, zipfile.ZipFile(f) as zf:
        st = os.fstat(f.fileno())
        folder = os.path.join(root, f'{base}-{st.st_size}-{st.st_mtime_ns}')
        if names is None:
            names = [n[:-4] for n in zf.namelist() if n.endswith('.npy')]
        for name in names:
            info = zf.getinfo(name + '.npy')
            if info.file_size >= min_bytes:
                try:
                    out[name] = _mapped(zf, info, folder, name)
                    continue
                except Exception as e:
                    print(f'mapped: {base} {name} loaded into memory instead '
                          f'({type(e).__name__}: {e})', flush=True)
            with zf.open(info) as member:
                out[name] = np.lib.format.read_array(member, allow_pickle=False)
    _forget_old(root, base, folder)
    return out


def _mapped(zf, info, folder, name):
    """The member extracted to `folder` (once) and mapped read-only."""
    target = os.path.join(folder, name + '.npy')
    if not (os.path.isfile(target) and os.path.getsize(target) == info.file_size):
        os.makedirs(folder, exist_ok=True)
        # A temp file then a rename, so a crash or a second process never
        # leaves a half-written file under the final name.
        fd, tmp = tempfile.mkstemp(dir=folder, suffix='.part')
        try:
            with os.fdopen(fd, 'wb') as dst, zf.open(info) as src:
                shutil.copyfileobj(src, dst, 1 << 16)
            os.replace(tmp, target)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
    return np.load(target, mmap_mode='r', allow_pickle=False)


def _forget_old(root, base, keep):
    """Remove copies made from an older version of the same .npz. Best
    effort: on Windows a copy still mapped by another process stays."""
    try:
        siblings = os.listdir(root)
    except OSError:
        return
    for entry in siblings:
        path = os.path.join(root, entry)
        if entry.startswith(base + '-') and path != keep:
            shutil.rmtree(path, ignore_errors=True)
