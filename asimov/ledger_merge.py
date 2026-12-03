"""
Combine the changes which two processes have made to a YAML ledger.

A YAML ledger is read once and written whole. A process which saves after
another has written the file therefore applies only what it has itself
changed to what the file now holds.
"""

_MISSING = object()

# The lists whose entries are subjects or analyses, which are matched by name.
# ``*`` stands for any name.
_NAMED_LISTS = (
    ("events",),
    ("events", "*", "productions"),
    ("project analyses",),
)


class LedgerConflictError(RuntimeError):
    """Two processes added different things with the same name."""


def merge(base, mine, theirs):
    """
    Apply the differences between ``base`` and ``mine`` to ``theirs``.

    Parameters
    ----------
    base : dict
        The ledger as this process last saw it.
    mine : dict
        The ledger as this process now has it.
    theirs : dict
        The ledger as the file now has it.

    Returns
    -------
    merged : dict
    conflicts : list of str
        The settings which both changed differently. ``mine`` is kept for
        each, except that something either removed stays removed.

    Raises
    ------
    LedgerConflictError
        If both added a subject or an analysis with the same name, and the two
        differ.
    """
    conflicts = []
    return _merge(base, mine, theirs, (), conflicts), conflicts


def _merge(base, mine, theirs, path, conflicts):
    if mine == base:
        return theirs
    if theirs == base or theirs == mine:
        return mine

    if _is_named_list(path) and isinstance(mine, list) and isinstance(theirs, list):
        named = [_by_name(v) for v in (base, mine, theirs)]
        if None not in named:
            return _merge_named(*named, path, conflicts)

    if isinstance(mine, dict) and isinstance(theirs, dict):
        before = base if isinstance(base, dict) else {}
        merged = {}
        for key in list(theirs) + [k for k in mine if k not in theirs]:
            value = _merge(
                before.get(key, _MISSING),
                mine.get(key, _MISSING),
                theirs.get(key, _MISSING),
                path + (key,),
                conflicts,
            )
            if value is not _MISSING:
                merged[key] = value
        return merged

    conflicts.append(_describe(path))
    return mine


def _merge_named(base, mine, theirs, path, conflicts):
    merged = []
    for name in list(theirs) + [n for n in mine if n not in theirs]:
        before = base.get(name, _MISSING)
        ours = mine.get(name, _MISSING)
        other = theirs.get(name, _MISSING)
        where = path + (name,)
        if before is _MISSING and ours is not _MISSING and other is not _MISSING:
            if ours != other:
                raise LedgerConflictError(
                    f"Another process added {_describe(where)} to the ledger "
                    "while this one was adding it. Nothing was written."
                )
        removed = before is not _MISSING and _MISSING in (ours, other)
        if removed:
            if ours != before and other != before and ours != other:
                conflicts.append(_describe(where))
            continue
        value = _merge(before, ours, other, where, conflicts)
        if value is not _MISSING:
            merged.append(value)
    return merged


def _is_named_list(path):
    return any(
        len(path) == len(pattern)
        and all(p in ("*", part) for p, part in zip(pattern, path))
        for pattern in _NAMED_LISTS
    )


def _by_name(entries):
    """``entries`` keyed by name, or None if they can't be told apart."""
    if entries is _MISSING or entries is None:
        return {}
    named = {}
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        if "name" in entry:
            name = entry["name"]
        elif len(entry) == 1:
            name = next(iter(entry))
        else:
            return None
        if name in named:
            return None
        named[name] = entry
    return named


def _describe(path):
    return "/".join(str(part) for part in path) or "the ledger"
