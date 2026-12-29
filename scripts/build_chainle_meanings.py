"""Build Chainle's word meanings: datasets/chainle_meanings.npz.

/chainle shows a short meaning under each answer. The meanings are WordNet
3.0's definitions, one or more per word: functions/chainle_meanings.py picks
the one that fits the round's clues (BANK beside RIVER, or beside MONEY).

Kept, for every word the solver may suggest that WordNet lists:
- up to MAX_SENSES senses, most used first (WordNet's own counts);
- each sense's definition, without its quoted examples and cut to a line;
- the ids of the words in it (definition, synonyms and parent term), which
  is what gets compared with the clues, and whether it's a verb's sense.
Left out: senses that name a person or place (WordNet writes the word with
a capital), and definitions with a word on phrase_blocklist.txt.

The ids are chainle_data.npz's, so rebuild this file after a new one: the
file records the vocabulary it was built on, and the app won't use it with
another. Build-time only. It downloads WordNet (12 MB) once, from the same
place as build_chainle_data.py.

    python scripts/build_chainle_meanings.py
"""

import argparse
import io
import os
import re
import sys
import tarfile
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, os.pardir, 'datasets')
sys.path.insert(0, os.path.join(HERE, os.pardir))
sys.path.insert(0, HERE)

import build_chainle_data as bcd  # noqa: E402  (its WordNet source and download cache)
from functions import chainle, chainle_meanings  # noqa: E402

OUT = 'chainle_meanings.npz'
MAX_SENSES = 5
MAX_CHARS = 90
TOKEN = re.compile(r'[a-z]+')
# Words that say nothing about which sense a definition is.
STOP = frozenset('''a an the of or and to in on at by for from with as is are be been being was were it its
that this these those which who whom whose what when where not no any some such other others one ones into
than then there their them they he she his her you your we our can may might will would do does done used
use using usually especially having has have had made make something someone somebody very more most
etc also between about over under up down out off if but so relating characterized'''.split())


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def short(gloss):
    """A definition cut to a line: no quoted examples, whole clauses while
    they fit in MAX_CHARS, else the first clause cut at a word."""
    text = re.split(r';\s*"|\s*"', gloss.strip(), maxsplit=1)[0].strip(' ;:')
    text = re.sub(r'\s+', ' ', text)
    if len(text) <= MAX_CHARS:
        return text
    kept = ''
    for clause in text.split('; '):
        more = f'{kept}; {clause}' if kept else clause
        if len(more) > MAX_CHARS:
            break
        kept = more
    if kept:
        return kept
    # A bracketed aside is the first thing to go.
    bare = re.sub(r'\s*\([^()]*\)', '', text.split('; ')[0]).strip()
    if 0 < len(bare) <= MAX_CHARS:
        return bare
    return bare[:MAX_CHARS - 3].rsplit(' ', 1)[0].rstrip(' ,(') + '...'


def read_wordnet(raw):
    """({(pos, offset): (words, parents, gloss)}, {lemma: [(pos, offset)]}),
    a lemma's senses most used first across its parts of speech."""
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        files = {os.path.basename(m.name): tar.extractfile(m).read().decode('latin-1')
                 for m in tar.getmembers() if m.isfile() and '/dict/' in m.name}
    synsets = {}
    for pos in ('noun', 'verb', 'adj', 'adv'):
        for line in files[f'data.{pos}'].splitlines():
            if line.startswith('  '):
                continue
            head, _, gloss = line.partition(' | ')
            f = head.split()
            count = int(f[3], 16)
            words = [re.sub(r'\(.*\)$', '', f[4 + 2 * i]) for i in range(count)]
            p = 4 + 2 * count
            pointers = [f[p + 1 + 4 * j:p + 5 + 4 * j] for j in range(int(f[p]))]
            parents = [('noun' if q[2] == 'n' else 'verb', q[1]) for q in pointers if q[0] in ('@', '@i')]
            synsets[(pos, f[0])] = (words, parents, gloss)
    # index.sense: lemma%type:... offset sense_number tag_count
    kinds = {'1': 'noun', '2': 'verb', '3': 'adj', '4': 'adv', '5': 'adj'}
    order = {}
    for line in files['index.sense'].splitlines():
        key, offset, number, tagged = line.split()
        lemma, _, rest = key.partition('%')
        if TOKEN.fullmatch(lemma):
            kind = rest[0]
            order.setdefault(lemma, set()).add((-int(tagged), int(number), '12354'.index(kind), kinds[kind], offset))
    return synsets, {w: [(s[3], s[4]) for s in sorted(rows)] for w, rows in order.items()}


def build(out_dir):
    data = chainle.Data.from_file(os.path.join(DATA, 'chainle_data.npz'))
    synsets, order = read_wordnet(bcd.bpb.fetch(bcd.WORDNET, 'WordNet-3.0.tar.gz'))
    with open(os.path.join(DATA, 'phrase_blocklist.txt'), encoding='utf-8') as fh:
        blocked = {line.strip().lower() for line in fh if line.strip() and not line.startswith('#')}

    answers = set(np.flatnonzero((data.flags & chainle.ANSWER) != 0).tolist())
    # An inflected form (GUESTS, TRANSMITTING) shows its base form's meaning.
    wanted = answers | {b for i in answers for b in data.bases(i)}
    texts, text_no, tokens, number = [], {}, [], {}
    ptr, senses = np.zeros(data.size + 1, dtype=np.uint32), []
    for i in range(data.size):
        word, kept = data.word(i), 0
        for syn in order.get(word, ()) if i in wanted else ():
            words, parents, gloss = synsets[syn]
            if kept == MAX_SENSES:
                break
            if word not in words:           # written with a capital: a name
                continue
            if syn not in number:
                said = short(gloss)
                about = [t for w in words for t in w.lower().split('_')]
                about += [t for p in parents for w in synsets[p][0] for t in w.lower().split('_')]
                about += TOKEN.findall(gloss.lower())
                if not said or blocked & set(about):
                    number[syn] = None
                    continue
                ids = {data.id(t) for t in about if len(t) > 1 and t.isalpha() and t not in STOP}
                if said not in text_no:
                    text_no[said] = len(texts)
                    texts.append(said)
                number[syn] = len(tokens)
                tokens.append((text_no[said], sorted(ids - {-1}), syn[0] == 'verb'))
            if number[syn] is not None:
                senses.append(number[syn])
                kept += 1
        ptr[i + 1] = len(senses)

    blob = [t.encode('utf-8') for t in texts]
    arrays = {
        'vocab_crc': np.array([chainle_meanings.vocab_crc(data)], dtype=np.uint32),
        'ptr': ptr, 'senses': np.array(senses, dtype=np.uint32),
        'text_no': np.array([t for t, _, _ in tokens], dtype=np.uint32),
        'verb': np.array([v for _, _, v in tokens], dtype=bool),
        'text_off': np.cumsum([0] + [len(b) for b in blob], dtype=np.uint32),
        'text_blob': np.frombuffer(b''.join(blob), dtype=np.uint8),
        'tok_ptr': np.cumsum([0] + [len(ids) for _, ids, _ in tokens], dtype=np.uint32),
        'tok_ids': np.array([t for _, ids, _ in tokens for t in ids], dtype=np.uint32),
    }
    path = os.path.join(out_dir, OUT)
    np.savez_compressed(path, **arrays)
    have = sum(1 for i in answers if any(ptr[b + 1] > ptr[b] for b in data.bases(i)))
    log(f'{len(texts)} meanings, {have} of {len(answers)} words have one, '
        f'{sum(a.nbytes for a in arrays.values()) / 1e6:.1f} MB in memory, {os.path.getsize(path) / 1e6:.1f} MB on disk')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--cache', default=os.path.join(tempfile.gettempdir(), 'chainle_data_cache'))
    ap.add_argument('--out', default=DATA)
    args = ap.parse_args()
    os.makedirs(args.cache, exist_ok=True)
    bcd.bpb.CACHE = args.cache
    bcd.bpb.UA = 'jj-apps-chainle-data-build/1.0 (offline dataset build)'
    build(args.out)


if __name__ == '__main__':
    main()
