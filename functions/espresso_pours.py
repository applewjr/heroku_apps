"""Which shot each pour off the espresso scale belongs to. No database or Flask
in here: routes/espresso.py reads both and saves the pairs.

Nobody has to match anything. Two rules, and where neither is sure the pour
waits without a shot:

1. A shot timed on the page is stamped with the moment Machine off was tapped,
   and its pour ends within seconds of that.
2. A shot typed in later has a rough time at best. It gets the only pour in
   the half hour before it, if the grams agree. With several of both, the
   first shot gets the first pour and so on, but only if there are as many of
   one as of the other, and every pair's grams agree (James, 2026-12-30).

Rule 1 goes first, for every shot, so rule 2 only sees what's left. A pour
that rule 1 couldn't settle, since two timed shots could have it or its shot
could have two, isn't settled by rule 2 either.
"""

from datetime import timedelta

# Seconds from Machine off to the last drops. On the first 5 shots they landed
# 0.1 to 1.9 after it (2027-01-01), so this has room.
SOONEST, LATEST = timedelta(seconds=-5), timedelta(seconds=20)
TYPED_WITHIN = timedelta(minutes=30)
MINUTE = timedelta(minutes=1)
GRAMS_AGREE = 1.0


def _ends_with(pour, shot):
    """Does this pour end when this shot's machine went off?"""
    return shot['total_s'] is not None and SOONEST <= pour['ended_at'] - shot['pulled_at'] <= LATEST


def _typed_in(shot):
    """Was this shot typed in later? The log doesn't say, but the timer always
    gives a total, and a time typed on a phone is a whole minute. One in 60
    timed shots stops on the minute too. That only matters if its own pour is
    missing, and then the grams still have to agree."""
    return shot['total_s'] is None or shot['pulled_at'].second == 0


def _just_before(pour, shot):
    """Is this pour in the half hour before the shot's time? 8:10 is any
    moment in that minute, so a pour that ended at 8:10:25 counts."""
    at = shot['pulled_at']
    return at - TYPED_WITHIN <= pour['ended_at'] < (at if at.second else at + MINUTE)


def _timed_pairs(pours, shots):
    for shot in shots:
        near = [p for p in pours if _ends_with(p, shot)]
        if len(near) == 1 and sum(_ends_with(near[0], s) for s in shots) == 1:
            yield near[0], shot


def _sittings(pours, shots):
    """[(pours, shots)]: typed shots that could have the same pours go
    together, with all of those pours."""
    found = []
    for shot in shots:
        near = [p for p in pours if _just_before(p, shot)]
        if found and any(p in found[-1][0] for p in near):
            found[-1][0].extend(p for p in near if p not in found[-1][0])
            found[-1][1].append(shot)
        elif near:
            found.append((near, [shot]))
    return found


def match(pours, shots):
    """[(pour id, shot id)] for the pours that have no shot yet and the shots
    that have no pour, both oldest first."""
    pairs = list(_timed_pairs(pours, shots))
    pours = [p for p in pours if all(p is not pour for pour, _ in pairs)]
    unsure = [p['id'] for p in pours if any(_ends_with(p, s) for s in shots)]
    shots = [s for s in shots if _typed_in(s) and all(s is not shot for _, shot in pairs)]
    for some_pours, some_shots in _sittings(pours, shots):
        both = list(zip(some_pours, some_shots))
        if len(some_pours) == len(some_shots) and all(
                _just_before(p, s) and p['id'] not in unsure and round(abs(p['out_g'] - s['out_g']), 1) <= GRAMS_AGREE
                for p, s in both):
            pairs += both
    return [(pour['id'], shot['id']) for pour, shot in pairs]
