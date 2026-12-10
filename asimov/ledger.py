"""
Code for the project ledger.
"""

import yaml

import copy
import collections.abc
import contextlib
import dataclasses
import datetime
import json
import os
import shutil
import functools
from functools import reduce

import asimov
import asimov.database
from asimov import ledger_merge
from asimov import config, logger as _asimov_logger
from asimov.audit import PROJECT, AuditRecord, changes, covered, filter_records, new_record, timestamp_for
from asimov.context import get_active_context
from asimov.analysis import ProjectAnalysis, SubjectAnalysis
from asimov.event import Event, Production, Subject, report_unloaded
from asimov.utils import update, diff_dict, set_directory
from filelock import FileLock

logger = _asimov_logger.getChild("ledger")


class _DiscardDryRun(Exception):
    """Raised at the end of a dry run to roll its transaction back."""


def _in_own_context(method):
    """
    Run a ledger method which builds events in the ledger's own project.

    Building an ``Event`` makes directories and finds repositories relative
    to the project, so a ledger which belongs to a ``ProjectContext`` does
    that work with the context active, whichever project (if any) the
    caller has active. A ledger with no context uses whatever is active.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        context = self._context
        if context is None or get_active_context() is context:
            return method(self, *args, **kwargs)
        with context.activate():
            return method(self, *args, **kwargs)

    return wrapper


class SubjectNotFoundError(ValueError):
    """The ledger has no subject with the name asked for."""

    def __init__(self, name):
        self.name = name
        super().__init__(f"Event '{name}' not found in ledger")


class Ledger:
    #: The ``ProjectContext`` this ledger belongs to, if it was opened by one.
    _context = None

    # Changes noted in the current transaction, and the targets its explicit
    # audit records describe (see _note_change).
    _change_depth = 0
    _noted_changes = None
    _explicit_targets = None

    @contextlib.contextmanager
    def _change_scope(self):
        """
        Record the changes made in the block when it ends, if it succeeds.

        Every write to an event or analysis is noted (#143). When the
        outermost block ends, a ``change`` record is written for each, unless
        an explicit record made in the block (applying a blueprint, a review,
        ...) already describes it. A block which raises records nothing.
        """
        self._change_depth += 1
        if self._change_depth == 1:
            self._noted_changes, self._explicit_targets = [], set()
        try:
            yield
            if self._change_depth == 1:
                noted, explicit = self._noted_changes, self._explicit_targets
                self._noted_changes = []
                for record in noted:
                    if not covered(record.target, explicit):
                        self.append_audit(record)
        finally:
            self._change_depth -= 1
            if self._change_depth == 0:
                self._noted_changes, self._explicit_targets = None, None

    def _note_explicit(self, record):
        """Remember that the current transaction has its own record of a target."""
        if self._explicit_targets is not None and record.action != "change":
            self._explicit_targets.add(record.target)

    def _note_change(self, kind, target, before=None, after=None, outcome="changed"):
        """
        Note a write to the ledger, for the audit trail.

        Parameters
        ----------
        kind : str
            ``"event"`` or ``"analysis"``.
        target : str
            ``"subject"``, ``"subject/analysis"`` or ``"@project/analysis"``.
        before, after : dict, optional
            The stored document before and after, to say what changed. A
            change which changes nothing isn't recorded.
        outcome : str
            ``"changed"`` or ``"deleted"``.
        """
        from asimov.preview import is_dry_run

        if is_dry_run():
            return
        content = None
        if outcome == "changed":
            content = {"changes": changes(before, after)}
            if not content["changes"]:
                return
        record = new_record("change", kind, target, content=content, outcome=outcome)
        if self._noted_changes is not None:
            self._noted_changes.append(record)
        else:
            self.append_audit(record)

    def delete_analysis(self, subject, name):
        """
        Remove one analysis of a subject from the ledger.

        Parameters
        ----------
        subject : str
            The name of the subject.
        name : str
            The name of the analysis.
        """
        raise NotImplementedError

    def delete_project_analysis(self, name):
        """
        Remove one project analysis from the ledger.

        Parameters
        ----------
        name : str
            The name of the project analysis.
        """
        raise NotImplementedError

    @contextlib.contextmanager
    def transaction(self):
        """
        Make the writes in the block atomic (a no-op unless overridden).

        A ledger which persists everything in ``save()`` needs nothing here:
        a caller which doesn't call ``save()`` after a failure has already
        written nothing.
        """
        yield self

    @contextlib.contextmanager
    def batch_saves(self):
        """Coalesce writes made inside the block (a no-op unless overridden)."""
        yield self

    @contextlib.contextmanager
    def dry_run(self):
        """
        Keep nothing which is written in the block.

        The block runs as it normally would, including reading what it has
        just written, but when it ends the ledger is as it was before. Used to
        preview a change (see :mod:`asimov.preview`).

        Raises
        ------
        NotImplementedError
            If this ledger cannot discard writes, in which case the block is
            not run.
        """
        raise NotImplementedError(f"{type(self).__name__} cannot make a dry run")
        yield  # pragma: no cover

    def append_audit(self, record):
        """
        Add a record to the project's audit log.

        The log is append-only: there is no way to change or remove a record.
        Call this inside :meth:`transaction`, with the change it describes.

        Parameters
        ----------
        record : asimov.audit.AuditRecord

        Returns
        -------
        asimov.audit.AuditRecord
            The record as stored, with its ``id`` where that is known.
        """
        raise NotImplementedError

    def audit_log(
        self, target=None, principal=None, kind=None, action=None, since=None, until=None, limit=None
    ):
        """
        Read the project's audit log, oldest first.

        Parameters
        ----------
        target, principal, kind, action, since, until
            See :func:`asimov.audit.filter_records`.
        limit : int, optional
            Return only the most recent ``limit`` records.

        Returns
        -------
        list of asimov.audit.AuditRecord
        """
        raise NotImplementedError

    @staticmethod
    def _audit_bound(moment):
        """A ``since``/``until`` as the text records are stamped with."""
        return timestamp_for(moment) if isinstance(moment, datetime.datetime) else moment

    def _invalidate_events_cache(self):
        """
        Drop the cached ``events``/``get_event()`` result.

        Every write path that can change which events exist, or what a
        production's dependency graph looks like, must call this. Without
        it, events/productions read once stay stale for the lifetime of
        this ledger instance - including within a single `with project:`
        block, where a just-added event wouldn't show up in `get_event()`
        until the process reloaded the ledger from scratch.
        """
        self._events_cache = None

    def _invalidate_project_analyses_cache(self):
        """Drop the cached ``project_analyses`` result. See _invalidate_events_cache."""
        self._project_analyses_cache = None

    def refresh(self):
        """
        Forget what was read, so that what another process has changed since is
        seen. (A ledger which keeps its data in memory reads it again.)
        """
        self._invalidate_events_cache()
        self._invalidate_project_analyses_cache()

    #: Ledger-wide settings which act as project-level defaults for events.
    _DEFAULT_KEYS = ("data", "priors", "quality", "likelihood", "scheduler", "waveform")

    @classmethod
    def _defaults_from(cls, data):
        """Pick the project-level defaults out of a ledger-wide config dict."""
        return {key: data[key] for key in cls._DEFAULT_KEYS if key in data}

    def get_defaults(self):
        """
        Gather project-level defaults from the ledger.

        At present data, quality, priors, and likelihood settings can all be set at a project level as defaults.
        """
        return self._defaults_from(self.data)

    @classmethod
    def create(cls, name=None, engine=None, location=None):
        """
        Create a ledger.

        Parameters
        ----------
        name : str, optional
            Project name (for YAML ledgers).
        engine : str, optional
            Ledger engine ('yamlfile', 'tinydb', 'sqlalchemy', 'sqlite', 'postgresql').
            If not provided, uses config value.
        location : str, optional
            Ledger file location.

        Returns
        -------
        Ledger
            The created ledger instance.
        """
        if not engine:
            engine = config.get("ledger", "engine")

        if engine == "yamlfile":
            if name is None:
                name = config.get("project", "name", fallback=None)
            if name is None:
                raise ValueError("Project name is required when creating a YAML ledger")
            YAMLLedger.create(location=location, name=name)
            return YAMLLedger(location=location)

        elif engine in {"tinydb", "mongodb", "sqlalchemy", "sqlite", "postgresql", "mysql"}:
            database_url = None
            if location:
                database_url = (
                    location if "://" in location
                    else f"sqlite:///{os.path.abspath(location)}"
                )
            return DatabaseLedger.create(name=name, engine=engine, location=database_url)

        raise ValueError(f"Unsupported ledger engine: {engine}")


def _own_settings(defaults, merged, explicit):
    """
    The settings in ``merged`` which are not simply inherited from ``defaults``.

    Those in ``explicit`` were set by the event itself, so are kept.
    """
    own = {}
    for key, value in merged.items():
        default = defaults.get(key) if isinstance(defaults, collections.abc.Mapping) else None
        if key in explicit:
            if (
                isinstance(value, collections.abc.Mapping)
                and isinstance(explicit[key], collections.abc.Mapping)
                and isinstance(default, collections.abc.Mapping)
            ):
                own[key] = _own_settings(default, value, explicit[key])
            else:
                own[key] = value
        elif key in (defaults or {}):
            if isinstance(value, collections.abc.Mapping) and isinstance(default, collections.abc.Mapping):
                nested = _own_settings(default, value, {})
                if nested:
                    own[key] = nested
            elif value != default:
                own[key] = value
        else:
            own[key] = value
    return own


class YAMLLedger(Ledger):
    def __init__(self, location=None):
        if not location:
            location = os.path.join(".asimov", "ledger.yml")
        self.location = os.path.abspath(location)
        lock_timeout = int(os.getenv("ASIMOV_LEDGER_FILELOCK_TIMEOUT", "60"))
        self.lock = FileLock(f"{self.location}.lock", timeout=lock_timeout)
        self._read()
        self._batch_depth = 0
        self._batch_dirty = False

    def _read(self):
        """Read the ledger from its file."""
        with open(self.location, "r") as ledger_file:
            text = ledger_file.read()
        self.data = self._parse(text, with_defaults=True)
        self._remember(on_disk=text, own=text, own_has_defaults=True)
        # What the events set themselves, and the defaults they were read with:
        # save() stores only the former, so defaults never end up in an event.
        raw = yaml.safe_load(text)
        self._explicit = {ev["name"]: ev for ev in raw.get("events", [])}
        self._read_defaults = copy.deepcopy(self._defaults_from(raw))

        self.events = {ev["name"]: ev for ev in self.data["events"]}
        self._events_cache = None
        self._project_analyses_cache = None
        self.data.pop("events")

    def _parse(self, text, with_defaults):
        """
        The contents of a ledger file, by default with the project's defaults
        merged into each event, which is how a ledger holds what it has read.
        """
        data = yaml.safe_load(text)
        if with_defaults:
            data["events"] = [
                update(self._defaults_from(data), event, inplace=False)
                for event in data["events"]
            ]
        return data

    def _remember(self, on_disk, own, own_has_defaults, merged=False):
        """
        Note what the file holds, and what this ledger held when last it was
        read or written. :meth:`save` compares against both.
        """
        self._on_disk = on_disk
        self._own = (own, own_has_defaults)
        # Once the file has something which this ledger doesn't, every write
        # has to be combined with it.
        self._behind_file = merged

    def _combine(self, on_disk, own):
        """
        The text to write when the file is not simply what this ledger holds:
        what this ledger has changed, applied to what the file holds.
        """
        merged, conflicts = ledger_merge.merge(
            base=self._parse(*self._own),
            mine=yaml.safe_load(own),
            theirs=self._parse(on_disk, with_defaults=True),
        )
        if conflicts:
            logger.error(
                "The ledger was changed by another process at the same time as "
                "by this one. Please check these, where this process's values "
                "were kept, except that anything removed stays removed: %s",
                ", ".join(conflicts),
            )
        return yaml.dump(merged, default_flow_style=False)

    def refresh(self):
        """
        Read the ledger again from its file, so that what another process has
        changed since it was read is seen. Anything not yet saved is lost.
        """
        self._read()

    def __getstate__(self):
        """
        Custom pickle support to exclude the FileLock object.
        FileLock contains thread-local state that cannot be pickled.
        """
        state = self.__dict__.copy()
        # Remove the unpicklable FileLock object
        state.pop('lock', None)
        # A ledger is pickled without the project context it belongs to.
        state.pop('_context', None)
        return state

    def __setstate__(self, state):
        """
        Custom unpickle support to recreate the FileLock object.
        """
        self.__dict__.update(state)
        # Recreate the FileLock with the same configuration
        lock_timeout = int(os.getenv("ASIMOV_LEDGER_FILELOCK_TIMEOUT", "60"))
        self.lock = FileLock(f"{self.location}.lock", timeout=lock_timeout)

    @classmethod
    def create(cls, name, location=None):
        if not location:
            location = os.path.join(".asimov", "ledger.yml")
        data = {}
        data["asimov"] = {}
        data["asimov"]["version"] = asimov.__version__
        data["events"] = []
        data["project analyses"] = []
        data["project"] = {}
        data["project"]["name"] = name
        with open(location, "w") as ledger_file:
            ledger_file.write(yaml.dump(data, default_flow_style=False))

    def update_event(self, event):
        """
        Update an event in the ledger with a changed event object.
        """
        before = copy.deepcopy(self.events.get(event.name))
        self.events[event.name] = self._own_event_dict(event)
        self._note_change("event", event.name, before, self.events[event.name])
        self._invalidate_events_cache()
        self.save()

    def update_analysis_in_project_analysis(self, analysis):
        """
        Function to update an analysis contained in the project analyses
        """
        for i in range(len(self.data["project analyses"])):
            if self.data["project analyses"][i]["name"] == analysis.name:
                dict_to_save = analysis.to_dict().copy()
                dict_to_save["status"] = analysis.status
                before = copy.deepcopy(self.data["project analyses"][i])
                self.data["project analyses"][i] = dict_to_save
                self._note_change("analysis", f"{PROJECT}/{analysis.name}", before, dict_to_save)
        self._invalidate_project_analyses_cache()
        self.save()

    def delete_analysis(self, subject, name):
        """
        Remove one analysis of a subject from the ledger.

        It is kept under ``trash``, as a deleted event is.
        """
        entry = self.events[subject]
        kept, removed = [], None
        for production in entry.get("productions", []):
            if name in production and removed is None:
                removed = production
            else:
                kept.append(production)
        if removed is None:
            raise ValueError(f"'{name}' is not an analysis of '{subject}'")
        entry["productions"] = kept
        trash = self.data.setdefault("trash", {}).setdefault("analyses", {})
        trash[f"{subject}/{name}"] = removed[name]
        self._note_change("analysis", f"{subject}/{name}", outcome="deleted")
        self._invalidate_events_cache()
        self.save()

    def delete_project_analysis(self, name):
        """
        Remove one project analysis from the ledger (keeping it under ``trash``).
        """
        analyses = self.data.get("project analyses", [])
        found = [a for a in analyses if a.get("name") == name]
        if not found:
            raise ValueError(f"'{name}' is not a project analysis")
        self.data["project analyses"] = [a for a in analyses if a.get("name") != name]
        self.data.setdefault("trash", {}).setdefault("project analyses", {})[name] = found[0]
        self._note_change("analysis", f"{PROJECT}/{name}", outcome="deleted")
        self._invalidate_project_analyses_cache()
        self.save()

    def delete_event(self, event_name):
        """
        Remove an event from the ledger.

        Parameters
        ----------
        event_name : str
           The name of the event to remove from the ledger.
        """
        event = self.events.pop(event_name)
        if "trash" not in self.data:
            self.data["trash"] = {}
        if "events" not in self.data["trash"]:
            self.data["trash"]["events"] = {}
        self.data["trash"]["events"][event_name] = event
        self._note_change("event", event_name, outcome="deleted")
        self._invalidate_events_cache()
        self.save()

    @contextlib.contextmanager
    def batch_saves(self):
        """
        Defer writing the ledger to disk until the block exits.

        Every ``update_event`` rewrites the whole ledger, so a loop over N
        events costs O(N^2). Inside this context the writes are coalesced into
        a single one (which still happens if the block raises).
        """
        self._batch_depth += 1
        try:
            yield self
        finally:
            self._batch_depth -= 1
            if self._batch_depth == 0 and self._batch_dirty:
                self._batch_dirty = False
                self.save()

    # Audit records made inside a transaction wait here, and are written when
    # the outermost transaction succeeds, so a change which is abandoned
    # leaves no record that it was made.
    _transaction_depth = 0
    _pending_audit = None
    _discard_writes = False

    @contextlib.contextmanager
    def dry_run(self):
        """
        Keep nothing which is written in the block.

        :meth:`save` writes nothing while the block runs, and what the ledger
        held beforehand is put back when it ends.
        """
        saved = copy.deepcopy((self.data, self.events))
        pending = self._pending_audit
        self._discard_writes = True
        try:
            yield self
        finally:
            self._discard_writes = False
            self.data, self.events = saved
            self._pending_audit = pending
            self._invalidate_events_cache()
            self._invalidate_project_analyses_cache()

    @contextlib.contextmanager
    def transaction(self):
        """
        Make the audit records written in the block follow the block's fate.

        The ledger itself is only written by :meth:`save`, so a block which
        raises writes nothing of it. Its audit records are kept back until
        the outermost block ends, and written then if it succeeded.
        """
        self._transaction_depth += 1
        try:
            with self._change_scope():
                yield self
        except BaseException:
            if self._transaction_depth == 1:
                self._pending_audit = None
            raise
        else:
            if self._transaction_depth == 1 and self._pending_audit:
                pending, self._pending_audit = self._pending_audit, None
                self._write_audit(pending)
        finally:
            self._transaction_depth -= 1

    @property
    def _audit_path(self):
        return os.path.join(os.path.dirname(self.location), "audit.jsonl")

    def _write_audit(self, records):
        """Append records to the audit file, returning the id of the first."""
        with self.lock:
            first = len(self._read_audit_file()) + 1
            with open(self._audit_path, "a") as audit_file:
                for record in records:
                    data = record.to_dict()
                    data.pop("id", None)
                    audit_file.write(json.dumps(data, default=str) + "\n")
                audit_file.flush()
                os.fsync(audit_file.fileno())
        return first

    def _read_audit_file(self):
        """The records in the audit file, numbered by their line."""
        if not os.path.exists(self._audit_path):
            return []
        records = []
        with open(self._audit_path, "r") as audit_file:
            for number, line in enumerate(audit_file, start=1):
                if not line.strip():
                    continue
                try:
                    records.append(AuditRecord.from_dict({**json.loads(line), "id": number}))
                except (ValueError, TypeError) as error:
                    logger.warning("Skipping unreadable audit record %s: %s", number, error)
        return records

    def append_audit(self, record):
        self._note_explicit(record)
        if self._transaction_depth:
            if self._pending_audit is None:
                self._pending_audit = []
            self._pending_audit.append(record)
            return record
        first = self._write_audit([record])
        return dataclasses.replace(record, id=first)

    def audit_log(
        self, target=None, principal=None, kind=None, action=None, since=None, until=None, limit=None
    ):
        records = self._read_audit_file() + list(self._pending_audit or [])
        matching = list(
            filter_records(
                records,
                target=target,
                principal=principal,
                kind=kind,
                action=action,
                since=self._audit_bound(since),
                until=self._audit_bound(until),
            )
        )
        return matching if limit is None else matching[-limit:]

    def save(self):
        """
        Update the ledger YAML file with the data from the various events.

        Notes
        -----
        The save function checks the difference between the default values for each production and event
        before saving them, in order to attempt to reduce the duplication within the ledger.


        """
        if self._discard_writes:
            return
        if getattr(self, "_batch_depth", 0):
            self._batch_dirty = True
            return
        with self.lock:  # Acquire exclusive lock for thread-safe saving
            self.data["events"] = list(self.events.values())
            own = yaml.dump(self.data, default_flow_style=False)
            # An absolute location needs no help finding its way; a relative
            # one is relative to the project, wherever the process now is.
            with (
                contextlib.nullcontext()
                if os.path.isabs(self.location)
                else set_directory(config.get("project", "root"))
            ):
                with open(self.location, "r") as ledger_file:
                    on_disk = ledger_file.read()
                merged = self._behind_file or on_disk != self._on_disk
                output = self._combine(on_disk, own) if merged else own
                output = self._without_inherited(output)
                # First produce a backup of the ledger
                shutil.copy(self.location, self.location + ".bak")
                with open(self.location + "_tmp", "w") as ledger_file:
                    ledger_file.write(output)
                    ledger_file.flush()
                    # os.fsync(ledger_file.fileno())
                os.replace(self.location + "_tmp", self.location)
            self._remember(output, own, own_has_defaults=False, merged=merged)

    def _without_inherited(self, text):
        """
        The ledger text with each event reduced to what it sets itself.

        Events are held with the project's defaults merged in underneath, so
        writing them as they are would copy the defaults into every event, and
        a later change to a default would no longer reach it (asimov#327).
        Anything the event had in the file already is kept, even where it
        happens to equal the default.
        """
        data = yaml.safe_load(text)
        defaults = self._read_defaults
        data["events"] = [
            _own_settings(defaults, event, self._explicit.get(event.get("name"), {}))
            for event in data.get("events", [])
        ]
        self._explicit = {ev["name"]: ev for ev in data["events"]}
        return yaml.dump(data, default_flow_style=False)

    def _own_event_dict(self, event):
        """
        What an event sets itself, to be stored in the ledger.

        An event is read with the project's defaults merged in underneath. Storing
        them too would make them look like settings of the event, so a later change to
        a default would no longer reach it, as the database ledger does not
        either (asimov#327).
        """
        return diff_dict(self.get_defaults(), event.to_dict())

    def add_subject(self, subject):
        """Add a new subject to the ledger."""
        if "events" not in self.data:
            self.data["events"] = []

        self.events[subject.name] = self._own_event_dict(subject)
        self._invalidate_events_cache()
        self.save()

    def add_event(self, event):
        self.add_subject(subject=event)

    def add_analysis(self, analysis, event=None):
        """
        Add an analysis to the ledger.

        This method can accept any of the forms of analysis supported by asimov, and
        will determine the correct way to add them to the ledger.

        Parameters
        ----------
        analysis : `asimov.Analysis`
           The analysis to be added to the ledger.
        event : str, optional
           The name of the event which the analysis should be added to.
           This is not required for project analyses.

        Examples
        --------
        """
        if isinstance(analysis, ProjectAnalysis):
            # Ensure "project analyses" key exists for old ledgers
            if "project analyses" not in self.data:
                self.data["project analyses"] = []
            names = [ana["name"] for ana in self.data["project analyses"]]
            if analysis.name not in names:
                self.data["project analyses"].append(analysis.to_dict())
            else:
                raise ValueError(
                    "An analysis with that name already exists in the ledger."
                )
            self._invalidate_project_analyses_cache()
        else:
            event.add_production(analysis)
            self.events[event.name] = self._own_event_dict(event)
            self._invalidate_events_cache()
        self.save()

    def add_production(self, event, production):
        self.add_analysis(analysis=production, event=event)

    @property
    @_in_own_context
    def project_analyses(self):
        if self._project_analyses_cache is None:
            self._project_analyses_cache = [
                ProjectAnalysis.from_dict(analysis, ledger=self)
                for analysis in self.data.get("project analyses", [])
            ]
        return self._project_analyses_cache

    @property
    @_in_own_context
    def _all_events(self):
        if self._events_cache is None:
            self._events_cache = [
                Event(**self.events[name], ledger=self) for name in self.events.keys()
            ]
        return self._events_cache

    def subject_names(self):
        """
        The names of the subjects of this project, without building them.
        """
        return sorted(self.events)

    @_in_own_context
    def get_subject(self, subject=None):
        if subject:
            kwargs = self.events[subject]
            kwargs.pop("ledger", None)
            return [Subject(**kwargs, ledger=self)]
        else:
            return self._all_events

    def get_event(self, event=None):
        return self.get_subject(subject=event)

    def get_productions(self, event=None, filters=None):
        """Get a list of productions either for a single event or for all events.

        Parameters
        ----------
        event : str
           The name of the event to pull productions from.
           Optional; if no event is specified then all of the productions are
           returned.

        filters : dict
           A dictionary of parameters to filter on.

        Examples
        --------
        FIXME: Add docs.

        """

        productions = [
            production
            for event_i in self.get_event(event)
            for production in event_i.productions
        ]

        def apply_filter(productions, parameter, value):
            productions = filter(
                lambda x: (
                    x.meta[parameter] == value
                    if (parameter in x.meta)
                    else (
                        getattr(x, parameter) == value
                        if hasattr(x, parameter)
                        else False
                    )
                ),
                productions,
            )
            return productions

        if filters:
            for parameter, value in filters.items():
                productions = apply_filter(productions, parameter, value)
        return list(productions)


class DatabaseLedger(Ledger):
    """
    Use a database to store the ledger with transaction support.

    This ledger implementation provides:
    - ACID transactions for data integrity
    - Thread-safe operations
    - Advanced querying capabilities
    - Support for concurrent access
    """

    def __init__(self, engine=None, location=None):
        """
        Initialize the database ledger.

        Parameters
        ----------
        engine : str, optional
            Database engine ('tinydb', 'sqlalchemy', 'mongodb').
            Defaults to the value in the config.
        location : str, optional
            Explicit database location/URL, overriding the config. Lets a
            caller select a specific project's database without mutating
            the process-wide config (e.g. when multiple projects are in
            play in the same process).
        """
        if engine is None:
            engine = config.get("ledger", "engine")

        if engine == "tinydb":
            # `location` may arrive as a bare path (direct construction) or
            # as a `sqlite:///`-prefixed URL (Ledger.create()'s dispatcher
            # URL-ifies bare paths for every non-yaml engine, tinydb
            # included, since that's what AsimovSQLDatabase needs). TinyDB
            # itself just wants a plain path either way.
            tinydb_path = location
            if tinydb_path and tinydb_path.startswith("sqlite:///"):
                tinydb_path = tinydb_path[len("sqlite:///"):]
            self.db = asimov.database.AsimovTinyDatabase(database_path=tinydb_path)
        elif engine in {"sqlalchemy", "sqlite", "postgresql", "mysql"}:
            self.db = asimov.database.AsimovSQLDatabase(database_url=location)
        else:
            # Default to SQL database
            self.db = asimov.database.AsimovSQLDatabase(database_url=location)

        self._events_cache = None
        self._project_analyses_cache = None
        self._data_cache = None
        self._data_cache_baseline = None

    def _discard_cached_state(self):
        """Forget everything read from the database, so the next read is fresh."""
        self._invalidate_events_cache()
        self._invalidate_project_analyses_cache()
        self._data_cache = None
        self._data_cache_baseline = None

    @contextlib.contextmanager
    def transaction(self):
        """
        Run the block in one database transaction.

        Everything written in the block is committed when it ends, or none
        of it if it raises. The writes are made with ``add_event()``,
        ``update_event()`` and the like as usual; they just aren't committed
        one by one.

        After a rollback the ledger's caches are dropped, since they hold
        what the failed block wrote. Events and analyses which the caller
        already holds are not touched, and should be discarded with it.
        """
        try:
            with self.db.transaction(), self._change_scope():
                yield self
        except BaseException:
            self._discard_cached_state()
            raise

    def close(self):
        """Release the database connections held by this ledger."""
        close = getattr(self.db, "close", None)
        if close is not None:
            close()

    def __deepcopy__(self, memo):
        # Ledgers are shared singletons; deep-copying one would try to duplicate
        # the underlying database engine (which contains unpicklable module state).
        memo[id(self)] = self
        return self

    @property
    def data(self):
        """
        The ledger-wide configuration dict (compatible with YAMLLedger.data).

        Loaded from the database on first access and cached, so callers
        that do ``update(ledger.data, document)`` followed by
        ``ledger.save()`` (as ``kind: configuration`` blueprints do) mutate
        and persist the same object rather than a throwaway copy. The
        cache can go stale relative to what another process has since
        persisted; ``save()`` merges rather than overwrites for exactly
        that reason, and refreshes this cache to the merged result.

        A deep copy of what's actually persisted (before the ``project``/
        ``pipelines`` defaults below are substituted in) is kept as
        ``_data_cache_baseline``, so ``save()`` can diff against it and
        merge only what this process actually changed rather than merging
        the whole (possibly stale, possibly default-padded) snapshot back
        in - the defaults are a caller convenience, not something that
        was ever really persisted.
        """
        if self._data_cache is None:
            persisted = self.db.get_config() or {}
            self._data_cache_baseline = copy.deepcopy(persisted)
            self._data_cache = persisted or {"project": {}, "pipelines": {}}
        return self._data_cache

    @classmethod
    def create(cls, name=None, engine=None, location=None):
        """
        Create a new database ledger.

        Parameters
        ----------
        name : str, optional
            Project name. Seeded into ``ledger.data["project"]["name"]``,
            matching what YAMLLedger.create() does - several read paths
            (`asimov monitor`, `asimov report`) expect it to be there from
            project creation onward, not only once a `kind: configuration`
            blueprint happens to set it.
        engine : str, optional
            Database engine to use.
        location : str, optional
            Explicit database URL, overriding the config. See
            ``DatabaseLedger.__init__``.

        Returns
        -------
        DatabaseLedger
            Initialized ledger instance.
        """
        ledger = cls(engine=engine, location=location)
        # Make the tables in the database just opened. ``_create()`` is a
        # classmethod which opens a database of its own, at the configured
        # default location rather than this one.
        create_tables = getattr(ledger.db, "create_tables", None)
        if create_tables is not None:
            create_tables()
        else:
            ledger.db._create()
        if name is not None:
            ledger.data["project"]["name"] = name
            ledger.save()
        return ledger

    def _insert(self, payload):
        """
        Store the payload in the correct database table.

        Parameters
        ----------
        payload : Event or Production or ProjectAnalysis
            The object to insert.

        Returns
        -------
        int
            The ID of the inserted record.
        """
        from asimov.analysis import ProjectAnalysis, SimpleAnalysis

        if isinstance(payload, Event):
            data = payload.to_dict(productions=False)
            if isinstance(self.db, asimov.database.AsimovSQLDatabase):
                data = self._prepare_sql_event_data(data)
            id_number = self.db.insert("event", data)
        elif isinstance(payload, SimpleAnalysis):  # (of any type: Production is one)
            data = payload.to_dict(event=False)
            if isinstance(self.db, asimov.database.AsimovSQLDatabase):
                if "event" not in data and hasattr(payload, "event"):
                    data["event"] = payload.event.name
                data = self._prepare_sql_production_data(data)
            id_number = self.db.insert("production", data)
        elif isinstance(payload, ProjectAnalysis):
            data = payload.to_dict()
            if isinstance(self.db, asimov.database.AsimovSQLDatabase):
                data = self._prepare_sql_project_analysis_data(data)
            id_number = self.db.insert("project_analysis", data)
        else:
            raise ValueError(f"Unknown payload type: {type(payload)}")

        # Cheap and conservative: any insert could change what events() or
        # project_analyses() should return, so drop both caches rather than
        # trying to reason about which one this particular payload affects.
        self._invalidate_events_cache()
        self._invalidate_project_analyses_cache()

        return id_number

    @staticmethod
    def _normalize_nested_analysis_dict(data):
        if (
            isinstance(data, dict)
            and len(data) == 1
            and isinstance(next(iter(data.values())), dict)
        ):
            name, payload = next(iter(data.items()))
            normalized = dict(payload)
            normalized.setdefault("name", name)
            return normalized
        return dict(data)

    # Keys that are Python objects and must not be written to the database as JSON.
    _DB_EXCLUDED_META_KEYS = {"ledger", "pipelines"}

    @classmethod
    def _prepare_sql_event_data(cls, data):
        data = dict(data)
        meta = {}
        if isinstance(data.get("meta"), dict):
            for k, v in data["meta"].items():
                if k not in cls._DB_EXCLUDED_META_KEYS:
                    meta[k] = v
        for key, value in data.items():
            if key not in {"name", "repository", "working_directory", "working directory",
                           "meta", "productions"} | cls._DB_EXCLUDED_META_KEYS:
                meta[key] = value
        return {
            "name": data.get("name"),
            "repository": data.get("repository"),
            "working_directory": data.get("working_directory", data.get("working directory")),
            "meta": meta,
        }

    @classmethod
    def _prepare_sql_production_data(cls, data):
        data = cls._normalize_nested_analysis_dict(data)
        meta = {}
        if isinstance(data.get("meta"), dict):
            for k, v in data["meta"].items():
                if k not in cls._DB_EXCLUDED_META_KEYS:
                    meta[k] = v
        for key, value in data.items():
            if key not in {"name", "event", "event_name", "pipeline", "status", "comment",
                           "meta"} | cls._DB_EXCLUDED_META_KEYS:
                meta[key] = value
        return {
            "name": data.get("name"),
            "event_name": data.get("event_name", data.get("event")),
            "pipeline": data.get("pipeline"),
            "status": data.get("status"),
            "comment": data.get("comment"),
            "meta": meta,
        }

    @classmethod
    def _prepare_sql_project_analysis_data(cls, data):
        data = cls._normalize_nested_analysis_dict(data)
        meta = {}
        if isinstance(data.get("meta"), dict):
            for k, v in data["meta"].items():
                if k not in cls._DB_EXCLUDED_META_KEYS:
                    meta[k] = v
        for key, value in data.items():
            if key not in {"name", "pipeline", "status", "comment",
                           "meta"} | cls._DB_EXCLUDED_META_KEYS:
                meta[key] = value
        return {
            "name": data.get("name"),
            "pipeline": data.get("pipeline"),
            "status": data.get("status"),
            "comment": data.get("comment"),
            "meta": meta,
        }

    @property
    @_in_own_context
    def events(self):
        """
        Return all of the events in the ledger.

        Cached: reconstructing every event (each with its own productions,
        dependency graph, and pipeline objects) is expensive, and this
        property gets read repeatedly within a single command (e.g. the
        monitor loop, report generation). Invalidated by any write via
        _insert/update_event/delete_event.

        Returns
        -------
        list of Event
            All events.
        """
        if self._events_cache is None:
            self._events_cache = [
                self._event_from_dict(event_dict) for event_dict in self.db.query("event")
            ]
        return self._events_cache

    @_in_own_context
    def _event_from_dict(self, event_dict):
        kwargs = update(self.get_defaults(), dict(event_dict), inplace=False)
        kwargs.pop("ledger", None)
        event = Event(**kwargs, ledger=self)

        # Load productions from the separate productions table.
        for prod_dict in self.db.query("production", "event_name", event.name):
            ledger_backup = event.meta.pop("ledger", None)
            try:
                stored_meta = prod_dict.get("meta") or {}
                if "analyses" in stored_meta or "analyses" in prod_dict:
                    # An analysis with an ``analyses:`` filter combines other
                    # analyses of the subject: rebuild it as a SubjectAnalysis,
                    # as Event does for the YAML ledger, otherwise it silently
                    # loses its filter and combines nothing.
                    flat = {k: v for k, v in prod_dict.items() if k != "meta"}
                    flat.update(stored_meta)
                    flat.pop("event_name", None)
                    production = SubjectAnalysis.from_dict(flat, subject=event)
                else:
                    production = Production.from_dict(prod_dict, event, ledger=self)
                if production.name not in [p.name for p in event.productions]:
                    event.add_production(production)
            except Exception as e:
                # Saving the subject leaves its row alone, so only the name is
                # needed.
                event.unloaded[prod_dict.get("name")] = None
                report_unloaded(logger, event.name, prod_dict.get("name"), e)
            finally:
                if ledger_backup is not None:
                    event.meta["ledger"] = ledger_backup

        event.update_graph()
        return event

    @property
    @_in_own_context
    def project_analyses(self):
        """
        Return all project analyses in the ledger.

        Cached; see the `events` property docstring for why. Invalidated
        by any write via _insert/update_analysis_in_project_analysis.

        Returns
        -------
        list of ProjectAnalysis
            All project analyses.
        """
        from asimov.analysis import ProjectAnalysis

        if self._project_analyses_cache is None:
            self._project_analyses_cache = [
                ProjectAnalysis.from_dict(analysis, ledger=self)
                for analysis in self.db.query("project_analysis")
            ]
        return self._project_analyses_cache

    def subject_names(self):
        """
        The names of the subjects of this project, without building them.
        """
        return sorted(event_dict["name"] for event_dict in self.db.query("event"))

    @_in_own_context
    def get_subject(self, subject=None):
        """
        Find a specific subject in the ledger and return it.

        If no subject name is given, all subjects are returned instead.

        Parameters
        ----------
        subject : str, optional
            Subject name. If None, returns all subjects.

        Returns
        -------
        list of Event
            The requested subject(s), as a one-element list when ``subject``
            is given (matching the list-returning convention used
            throughout the codebase, e.g. ``ledger.get_event(name)[0]``).
        """
        if subject:
            event_dicts = self.db.query("event", "name", subject)
            if not event_dicts:
                raise SubjectNotFoundError(subject)
            return [self._event_from_dict(event_dicts[0])]
        else:
            return self.events

    def get_event(self, event=None):
        """
        Find a specific event in the ledger and return it.

        Parameters
        ----------
        event : str, optional
            Event name. If None, returns all events.

        Returns
        -------
        Event or list of Event
            The requested event(s).
        """
        return self.get_subject(subject=event)

    def get_productions(self, event=None, filters=None):
        """
        Get productions, optionally filtered.

        Parameters
        ----------
        event : str, optional
            Event name to filter by.
        filters : dict, optional
            Additional filters (e.g., {'status': 'ready', 'pipeline': 'bilby'}).

        Returns
        -------
        list of Production
            Matching productions.

        Examples
        --------
        >>> ledger.get_productions(event='GW150914')
        >>> ledger.get_productions(event='GW150914', filters={'status': 'ready'})
        >>> ledger.get_productions(filters={'pipeline': 'bilby', 'status': 'finished'})
        """
        # Build combined filters
        query_filters = {}
        if event:
            query_filters["event"] = event
        if filters:
            query_filters.update(filters)

        # Query the database
        if isinstance(self.db, asimov.database.AsimovSQLDatabase):
            # Use advanced query capabilities
            production_models = self.db.query_productions(query_filters)
            production_dicts = [p.to_dict() for p in production_models]
        else:
            # Fallback for TinyDB
            if event:
                production_dicts = self.db.query("production", "event", event)
            else:
                production_dicts = self.db.query("production")

            # Apply additional filters manually for TinyDB
            if filters:
                def matches_filters(prod_dict):
                    for key, value in filters.items():
                        if prod_dict.get(key) != value:
                            return False
                    return True

                production_dicts = [p for p in production_dicts if matches_filters(p)]

        # Get the parent event
        if event:
            event_obj = self.get_event(event)[0]
        else:
            event_obj = None

        # Convert to Production objects
        productions = []
        for prod_dict in production_dicts:
            production_event = event_obj
            if production_event is None and "event" in prod_dict:
                production_event = self.get_event(prod_dict["event"])[0]
            productions.append(Production.from_dict(prod_dict, production_event, ledger=self))

        return productions

    def add_event(self, event):
        """
        Add an event to the ledger.

        Parameters
        ----------
        event : Event
            The event to add.
        """
        self._insert(event)

    def add_subject(self, subject):
        """
        Add a subject (event) to the ledger.

        Parameters
        ----------
        subject : Event
            The subject to add.
        """
        self.add_event(subject)

    def add_production(self, event, production):
        """
        Add a production to an event.

        Parameters
        ----------
        event : Event
            The parent event.
        production : Production
            The production to add.
        """
        self.add_analysis(analysis=production, event=event)

    def add_analysis(self, analysis, event=None):
        """
        Add an analysis to the ledger.

        Parameters
        ----------
        analysis : Production or ProjectAnalysis
            The analysis to add.
        event : Event, optional
            Parent event (required for Productions).
        """
        from asimov.analysis import ProjectAnalysis

        # Names must be unique, as they are for the YAML ledger. The database
        # has no uniqueness constraint, so without this check an analysis which
        # already exists is silently inserted a second time: the load-time
        # de-duplication then hides the new row, and the apply reports success.
        if isinstance(analysis, ProjectAnalysis):
            if self.db.name_exists("project_analysis", analysis.name):
                raise ValueError(
                    "An analysis with that name already exists in the ledger."
                )
            self._insert(analysis)
        else:
            # It's a Production
            if event is None:
                raise ValueError("Event is required for Production analyses")
            if self.db.name_exists("production", analysis.name, event_name=event.name):
                raise ValueError(
                    f"A production with this name already exists for {event.name}. "
                    "New productions must have unique names."
                )
            # Set the event reference
            analysis.event = event
            self._insert(analysis)

    def _stored(self, name, event_data):
        """What the database holds for an event, in the shape update_event writes."""
        rows = self.db.query_events({"name": name})
        if not rows:
            return None
        analyses = {}
        for row in self.db.query_productions({"event_name": name}):
            analyses[getattr(row, "name", None)] = row
        subject = {k: getattr(rows[0], k, None) for k in event_data}
        return {"subject": subject, "analyses": analyses}

    def update_event(self, event):
        """
        Update an event in the ledger, inserting it if it does not exist yet.

        Parameters
        ----------
        event : Event
            The event to update.
        """
        if isinstance(self.db, asimov.database.AsimovSQLDatabase):
            # Events are read with the project's defaults merged in underneath.
            # Store only what the event sets itself, so that it keeps following
            # the project's defaults when they change, as in the YAML ledger.
            own = diff_dict(self.get_defaults(), event.to_dict(productions=False))
            event_data = self._prepare_sql_event_data(own)
            before = self._stored(event.name, event_data)
            try:
                self.db.update_event(event.name, event_data)
            except ValueError:
                self.db.insert_event(event_data)

            updates = []
            for production in event.productions:
                prod_data = self._prepare_sql_production_data(
                    production.to_dict(event=False)
                )
                prod_data["event_name"] = event.name
                updates.append(prod_data)
            # One session and one query for the whole event, rather than a
            # transaction per production.
            for prod_data in self.db.update_productions(event.name, updates):
                self.db.insert_production(prod_data)
            after = {"subject": event_data, "analyses": {p.get("name"): p for p in updates}}
            if before is not None:
                rows = before["analyses"]
                before["analyses"] = {
                    name: {k: getattr(rows[name], k, None) for k in data}
                    for name, data in after["analyses"].items() if name in rows
                }
            self._note_change("event", event.name, before, after)
        else:
            raise NotImplementedError("Update not implemented for TinyDB backend")
        self._invalidate_events_cache()

    def update_analysis_in_project_analysis(self, analysis):
        """
        Update a project analysis in the ledger.

        Parameters
        ----------
        analysis : ProjectAnalysis
            The analysis to update.
        """
        if isinstance(self.db, asimov.database.AsimovSQLDatabase):
            data = self._prepare_sql_project_analysis_data(analysis.to_dict())
            data["status"] = analysis.status
            rows = self.db.query_project_analyses({"name": analysis.name})
            before = {k: getattr(rows[0], k, None) for k in data} if rows else None
            try:
                self.db.update_project_analysis(analysis.name, data)
            except ValueError:
                self.db.insert_project_analysis(data)
            self._note_change("analysis", f"{PROJECT}/{analysis.name}", before, data)
        else:
            raise NotImplementedError("Update not implemented for TinyDB backend")
        self._invalidate_project_analyses_cache()

    def delete_analysis(self, subject, name):
        """
        Delete one analysis of a subject from the database.
        """
        if isinstance(self.db, asimov.database.AsimovSQLDatabase):
            self.db.delete_production(subject, name)
            self._note_change("analysis", f"{subject}/{name}", outcome="deleted")
        else:
            raise NotImplementedError("Delete not implemented for TinyDB backend")
        self._invalidate_events_cache()

    def delete_project_analysis(self, name):
        """
        Delete one project analysis from the database.
        """
        if isinstance(self.db, asimov.database.AsimovSQLDatabase):
            self.db.delete_project_analysis(name)
            self._note_change("analysis", f"{PROJECT}/{name}", outcome="deleted")
        else:
            raise NotImplementedError("Delete not implemented for TinyDB backend")
        self._invalidate_project_analyses_cache()

    def delete_event(self, event_name):
        """
        Delete an event from the ledger.

        Parameters
        ----------
        event_name : str
            The name of the event to delete.
        """
        if isinstance(self.db, asimov.database.AsimovSQLDatabase):
            self.db.delete_event(event_name)
            self._note_change("event", event_name, outcome="deleted")
        else:
            raise NotImplementedError("Delete not implemented for TinyDB backend")
        self._invalidate_events_cache()

    @contextlib.contextmanager
    def dry_run(self):
        """
        Keep nothing which is written in the block.

        The block runs in a database transaction which is rolled back when it
        ends, and the ledger's caches are dropped.

        Raises
        ------
        NotImplementedError
            For a database which has no transactions (TinyDB), where the writes
            could not be taken back.
        """
        if not isinstance(self.db, asimov.database.AsimovSQLDatabase):
            raise NotImplementedError(
                "A dry run needs a database ledger with transactions; "
                f"this one uses {type(self.db).__name__}"
            )
        try:
            with self.transaction():
                yield self
                raise _DiscardDryRun()
        except _DiscardDryRun:
            pass

    def append_audit(self, record):
        self._note_explicit(record)
        data = record.to_dict()
        data.pop("id", None)
        if isinstance(self.db, asimov.database.AsimovSQLDatabase):
            new_id = self.db.insert_audit(data)
        else:
            new_id = self.db.insert("audit_log", data)
        return dataclasses.replace(record, id=new_id)

    def audit_log(
        self, target=None, principal=None, kind=None, action=None, since=None, until=None, limit=None
    ):
        since, until = self._audit_bound(since), self._audit_bound(until)
        if isinstance(self.db, asimov.database.AsimovSQLDatabase):
            rows = self.db.query_audit(
                target=target,
                principal=principal,
                kind=kind,
                action=action,
                since=since,
                until=until,
                limit=limit,
            )
            return [AuditRecord.from_dict(row) for row in rows]

        records = [
            AuditRecord.from_dict({**row, "id": row.doc_id})
            for row in self.db.query("audit_log")
        ]
        matching = list(
            filter_records(
                records,
                target=target,
                principal=principal,
                kind=kind,
                action=action,
                since=since,
                until=until,
            )
        )
        return matching if limit is None else matching[-limit:]

    def save(self):
        """
        Save changes to the ledger.

        Event/production/project-analysis writes are committed immediately
        in their own transactions, so this only needs to flush the
        ledger-wide configuration dict (``self.data``) — the one thing a
        caller can mutate in memory (via ``update(ledger.data, ...)``)
        without going through a dedicated write method.

        Merges into the currently-persisted config rather than overwriting
        it wholesale: this ledger instance may be long-lived (e.g. the
        `asimov monitor` loop, which calls save() after every analysis it
        touches) and its cached ``self.data`` can be stale relative to
        config another process wrote in the meantime. An overwrite would
        silently erase that; a merge only risks a conflict on keys this
        instance itself changed.

        Only the delta between ``self.data`` and ``_data_cache_baseline``
        (the snapshot as it was when last loaded/merged) is sent to
        ``merge_config()`` - not the whole cache. Sending the whole cache
        would re-merge every key this process loaded but never touched,
        clobbering concurrent changes to those keys back to the stale
        values this process happened to see at load time. After merging,
        both the cache and the baseline are refreshed to the true
        persisted state, so repeated save() calls in the same long-lived
        process keep diffing against a fresh baseline instead of drifting
        further out of date.
        """
        if self._data_cache is not None:
            # ``self.data`` may already have been mutated in place, so the
            # defaults as last loaded come from the baseline snapshot.
            defaults_before = self._defaults_from(self._data_cache_baseline or {})
            delta = diff_dict(self._data_cache_baseline, self._data_cache)
            if not delta:
                # Nothing of ours to write. Re-reading and deep-copying the
                # whole config here made every save in a long-lived process
                # (``asimov monitor`` saves after each analysis) cost ~0.1s on
                # large projects. Any change in another process is picked up
                # by the next save which has something to merge.
                return
            self._data_cache = self.db.merge_config(delta)
            self._data_cache_baseline = copy.deepcopy(self._data_cache)
            # Events are built with the project defaults merged in underneath
            # them (see _event_from_dict), so cached events are stale once the
            # defaults change, whether this process changed them or the merge
            # above has just pulled in another process's change.
            if self.get_defaults() != defaults_before:
                self._invalidate_events_cache()
