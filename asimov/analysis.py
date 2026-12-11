"""
Code to handle the various kinds of analysis which asimov can handle.

Asimov defintes three types of analysis, depending on the inputs of the analysis.

Simple analyses
  These analyses operate only on a single event,
  and will generally use a very specific set of configuration settings.
  An example of a simple analysis is a bilby or RIFT parameter estimation analysis,
  as these only require access to the data for a single event.
  Before version 0.4 these were called `Productions`.

Event analyses
  These analyses can access the results of all of the simple analyses which have been
  performed on a single event, or a subset of them.
  An example of an event analysis is the production of mixed posterior samples from multiple
  PE analyses.

Project analyses
  These are the most general type of analysis, and have access to the results of all analyses
  on all events, including event and simple analyses.
  This type of analysis is useful for defining a population analysis or analysing multiple events together, for example.

"""

import os
import html
import urllib.parse
import configparser
import warnings
from copy import deepcopy
import pathlib

from functools import reduce
import operator
from typing import TYPE_CHECKING, Any, Optional, List, cast

from liquid import Liquid

from . import config, logger, LOGGER_LEVEL, set_logger_level
from .context import resolve_path
from .preview import is_dry_run
from .principal import Principal
from .utils import update, diff_dict
from .storage import Store

from .review import Review
from .ini import RunConfiguration

status_map = {
    "cancelled": "light",
    "finished": "success",
    "skipped": "light",
    "uploaded": "success",
    "processing": "primary",
    "running": "primary",
    "stuck": "warning",
    "restart": "secondary",
    "ready": "secondary",
    "wait": "light",
    "stop": "danger",
    "manual": "light",
    "stopped": "light",
}

review_map = {
    "deprecated": "warning",
    "none": "default",
    "approved": "success",
    "rejected": "danger",
    "checked": "info",
}



# Longest subject-joined directory name used as-is; beyond this a short,
# stable name is used instead (a project analysis over e.g. 52 pulsars
# would otherwise exceed the 255-character filename limit).
MAX_SUBJECTS_DIRNAME = 100

#: Metadata a subject keeps for itself: its analyses do not inherit it.
SUBJECT_ONLY_KEYS = ("labels", "manual labels")


def subjects_dirname(subjects):
    """Directory name for a project analysis's subjects: their names joined
    with ``_`` (as before), or, if that is longer than
    ``MAX_SUBJECTS_DIRNAME``, ``"<n>-subjects-<first 12 hex of its sha1>"`` -
    stable for the same subjects in the same order."""
    import hashlib

    joined = "_".join(f"{subject}" for subject in subjects)
    if len(joined) <= MAX_SUBJECTS_DIRNAME:
        return joined
    digest = hashlib.sha1(joined.encode()).hexdigest()[:12]
    return f"{len(list(subjects))}-subjects-{digest}"

# Analyses in these states have not yet used their settings.
UNSTARTED_STATES = {"ready", "wait"}


def _maximum_frequency_from_sample_rate(meta):
    """The maximum frequency for each detector, given only the sample rate."""
    sample_rate = (meta.get("likelihood") or {}).get("sample rate")
    if sample_rate is None or "interferometers" not in meta:
        return None
    # Account for the PSD roll-off with the 0.875 factor
    return {ifo: int(0.875 * sample_rate / 2) for ifo in meta["interferometers"]}


def _derived_maximum_frequency(meta):
    """The maximum frequency asimov gives an analysis which doesn't set one."""
    quality = meta.get("quality") or {}
    if "maximum frequency" in quality:
        return quality["maximum frequency"]
    return _maximum_frequency_from_sample_rate(meta)


# The settings which asimov works out from others, as (section, key, rule).
_DERIVED_SETTINGS = (
    ("likelihood", "maximum frequency", _derived_maximum_frequency),
    (
        "likelihood",
        "minimum frequency",
        lambda meta: (meta.get("quality") or {}).get("minimum frequency"),
    ),
    (
        "waveform",
        "reference frequency",
        lambda meta: (meta.get("likelihood") or {}).get("reference frequency"),
    ),
    ("waveform", "approximant", lambda meta: meta.get("approximant")),
    (
        "waveform",
        "pn amplitude order",
        lambda meta: (meta.get("priors") or {}).get("amplitude order"),
    ),
)


def freeze_derived_maximum_frequency(own, inherited):
    """
    Add to the settings of an analysis, in place, the maximum frequency which
    would be derived for it, so that it is kept if the settings it inherits
    change.
    """
    effective = update(deepcopy(inherited), deepcopy(own))
    if (effective.get("likelihood") or {}).get("maximum frequency") is not None:
        return
    value = _derived_maximum_frequency(effective)
    if value is not None:
        own.setdefault("likelihood", {})["maximum frequency"] = deepcopy(value)


def remove_derived_settings(own, inherited):
    """
    Remove, in place, the settings of an analysis which were worked out from
    other settings.

    A ledger can hold these as though the analysis had set them. One is taken
    to be derived if nothing the analysis inherits sets it, and it has exactly
    the value which would be derived for it.

    Parameters
    ----------
    own : dict
        The settings of the analysis.
    inherited : dict
        The settings it inherits, from the project, pipeline and subject.

    Returns
    -------
    list
        The settings removed, for :func:`restore_derived_settings`.
    """
    effective = update(deepcopy(inherited), deepcopy(own))
    removed = []
    for section, key, rule in _DERIVED_SETTINGS:
        if (inherited.get(section) or {}).get(key) is not None:
            continue
        value = (own.get(section) or {}).get(key)
        if value is not None and value == rule(effective):
            removed.append((section, key, rule))
    for section, key, _ in removed:
        del own[section][key]
        if not own[section]:
            del own[section]
    return removed


def restore_derived_settings(own, inherited, removed):
    """
    Work out again, in place, settings which :func:`remove_derived_settings`
    removed, once the settings they come from have changed.

    A maximum frequency which comes from the sample rate is left out: it is
    worked out when the analysis is loaded. Values copied from other settings
    are stored, as some pipelines read them while they are being constructed,
    which is before that happens.
    """
    effective = update(deepcopy(inherited), deepcopy(own))
    for section, key, rule in removed:
        if key == "maximum frequency" and "maximum frequency" not in (
            effective.get("quality") or {}
        ):
            continue
        if (own.get(section) or {}).get(key) is not None:
            continue
        if (inherited.get(section) or {}).get(key) is not None:
            continue
        value = rule(effective)
        if value is not None:
            own.setdefault(section, {})[key] = deepcopy(value)


def _keep_explicit(dictionary, full, explicit):
    """
    Put into ``dictionary``, in place, each setting named in ``explicit`` which
    ``diff_dict`` removed because it equals a default, taking its current value
    from ``full``.
    """
    if not isinstance(explicit, dict):
        return
    for key, value in explicit.items():
        if key not in full:
            continue
        if isinstance(value, dict) and isinstance(full[key], dict):
            nested = dictionary.get(key)
            if nested is None:
                nested = {}
            if isinstance(nested, dict):
                _keep_explicit(nested, full[key], value)
                if nested:
                    dictionary[key] = nested
        else:
            dictionary[key] = deepcopy(full[key])


class Analysis:
    """
    The base class for all other types of analysis.
    """

    meta: dict[str, Any] = {}
    meta_defaults: dict[str, Any] = {"scheduler": {}, "sampler": {}, "likelihood": {}}

    # These annotations help static analysis without affecting runtime state
    if TYPE_CHECKING:
        event: Any
        subject: Any
        name: str
        pipeline: Any
        comment: Optional[str]
        _needs: List[Any]
        _reviews: Review
        status_str: str
        repository: Any
        ledger: Any
        analyses: List[Any]
        productions: List[Any]
        _analysis_spec: Any

    @property
    def review(self):
        """
        Return the review information attached to the analysis.
        """
        if "review" in self.meta:
            if len(self.meta["review"]) > 0:
                self._reviews = Review.from_dict(self.meta["review"], production=self)
            # Always remove 'review' from meta since we manage it via _reviews
            self.meta.pop("review")
        return self._reviews

    def __eq__(self, other):
        # Analyses get reconstructed fresh from the ledger on essentially
        # every read (see Ledger.events/project_analyses); without this,
        # two independently-constructed objects representing the same
        # underlying analysis are never equal, which silently breaks any
        # code comparing results across two separate ledger reads (e.g.
        # `set(ledger.project_analyses) - {a for a in ledger.project_analyses
        # if ...}` never actually subtracts anything). Names are only
        # unique within their parent event, not globally (see
        # next_available_name), so event identity is part of the key.
        # ProjectAnalysis has no event/subject, so this naturally reduces
        # to a name-only comparison for it via the getattr default.
        if not isinstance(other, Analysis):
            return NotImplemented
        return (
            type(self) is type(other)
            and self.name == other.name
            and getattr(self, "event", None) == getattr(other, "event", None)
        )

    def __hash__(self):
        event = getattr(self, "event", None)
        return hash((type(self), event.name if event is not None else None, self.name))

    def _process_dependencies(self, needs):
        """
        Process the dependencies list for this production.

        The dependencies can be provided either as the name of a production,
        or a query against the analysis's attributes.

        The needs list supports complex dependency specifications:
        - Simple name: "Prod1" matches analysis with name "Prod1"
        - Property query: "waveform.approximant: IMRPhenomXPHM" matches analyses
          with that waveform approximant
        - Negation: "review.status: !approved" matches analyses that are NOT approved
        - Nested lists for AND logic: [["review.status: approved", "waveform.approximant: IMRPhenomXPHM"]]
          matches analyses that satisfy ALL conditions in the nested list
        - Top-level items are OR'd together
        - Optional dependencies: {"optional": true, "pipeline": "bilby"} marks dependency as optional

        Parameters
        ----------
        needs : list
           A list of all the requirements. Can contain strings (OR'd together),
           or lists of strings (AND'd together internally, OR'd with other items),
           or dicts with optional flag

        Returns
        -------
        list
           A list of all the requirements processed for evaluation.
           Each item is either a tuple (attribute, match, negate, optional) for simple filters,
           or a list of tuples for AND groups.
        """
        all_requirements = []
        for need in deepcopy(needs):
            # Check if this is an AND group (list of conditions)
            if isinstance(need, list):
                and_group = []
                for condition in need:
                    and_group.append(self._parse_single_dependency(condition))
                all_requirements.append(and_group)
            else:
                # Single condition
                all_requirements.append(self._parse_single_dependency(need))
        return all_requirements
    
    def _parse_single_dependency(self, need):
        """
        Parse a single dependency specification into (attribute, match, negate, optional) tuple.
        
        Handles multiple formats:
        - String: "waveform.approximant: IMRPhenomXPHM" (with quotes in YAML)
        - Dict (simple): {waveform.approximant: IMRPhenomXPHM} (without quotes in YAML)
        - Dict (optional): {optional: true, pipeline: bilby} (marks dependency as optional)
        
        Parameters
        ----------
        need : str or dict
            A single dependency specification
            
        Returns
        -------
        tuple
            (attribute_list, match_value, is_negated, is_optional)
        """
        negate = False
        optional = False
        
        # Handle dict format (when YAML parses without quotes)
        if isinstance(need, dict):
            # Check for optional flag
            if "optional" in need:
                optional = bool(need.get("optional", False))
                # Remove optional key and process remaining as dependency
                dep_dict = {k: v for k, v in need.items() if k != "optional"}
                if len(dep_dict) == 1:
                    key, value = list(dep_dict.items())[0]
                    key_str = str(key).strip()
                    attribute = key_str.split(".")
                    match_value = str(value).strip()
                    
                    # Check for negation
                    if match_value.startswith("!"):
                        negate = True
                        match_value = match_value[1:].strip()
                        
                    return (attribute, match_value, negate, optional)
                else:
                    raise ValueError(
                        f"Invalid optional dependency format: expected one dependency key "
                        f"plus 'optional', got {list(dep_dict.keys())}: {need}"
                    )
            # Handle simple dict format
            elif len(need) == 1:
                key, value = list(need.items())[0]
                key_str = str(key).strip()
                attribute = key_str.split(".")
                match_value = str(value).strip()
                
                # Check for negation
                if match_value.startswith("!"):
                    negate = True
                    match_value = match_value[1:].strip()
                    
                return (attribute, match_value, negate, optional)
            else:
                raise ValueError(
                    f"Invalid dependency dict format: expected a single key-value pair, "
                    f"got {len(need)} entries: {need}"
                )
        
        # Handle string format (with quotes in YAML)
        try:
            # Handle "attribute: value" format
            parts = need.split(":", 1)
            attribute = parts[0].strip().split(".")
            match_value = parts[1].strip()
            
            # Check for negation
            if match_value.startswith("!"):
                negate = True
                match_value = match_value[1:].strip()
            
            return (attribute, match_value, negate, optional)
        except (IndexError, AttributeError):
            # Plain name without colon
            return (["name"], need, False, optional)

    @property
    def job_id(self):
        """
        Get the ID number of this job as it resides in the scheduler.
        """
        if "scheduler" in self.meta:
            if "job id" in self.meta["scheduler"]:
                return self.meta["scheduler"]["job id"]
            else:
                return None

    @job_id.setter
    def job_id(self, value):
        if "scheduler" not in self.meta:
            self.meta["scheduler"] = {}
        self.meta["scheduler"]["job id"] = value

    def _candidate_analyses(self, conditions):
        """
        The analyses of this subject which could satisfy all of some conditions.

        When one of the conditions is a plain, non-negated name, only the
        analysis with that name can satisfy them all, and it is found by name
        instead of by scanning the subject. Otherwise every analysis is a
        candidate. The conditions must still be applied to the result.

        Parameters
        ----------
        conditions : list
            Parsed ``(attribute, match, negate[, optional])`` tuples which must all hold.
        """
        lookup = getattr(self.event, "analysis_by_name", None)
        if lookup is not None:
            for parsed_dep in conditions:
                attribute, match, negate = parsed_dep[:3]
                if attribute == ["name"] and not negate:
                    found = lookup(match)
                    if found is None:
                        return []
                    if isinstance(found, Analysis):
                        return [found]
                    # Not something this can rely on (e.g. a stand-in for an
                    # event), so scan.
                    break
        return list(self.event.analyses)

    def _is_foreign(self, analysis):
        """Whether an analysis belongs to another subject than this one."""
        from asimov.event import Event

        event = getattr(analysis, "event", None)
        return (
            isinstance(event, Event)
            and event is not getattr(self, "event", None)
            and event.name != getattr(getattr(self, "event", None), "name", None)
        )

    def _qualified_name(self, analysis):
        """
        The name by which this analysis refers to another one.

        A bare name for one in this analysis's own subject, as it always has
        been, and ``subject/name`` for one in another subject.
        """
        if self._is_foreign(analysis):
            return f"{analysis.event.name}/{analysis.name}"
        return analysis.name

    @property
    def dependency_objects(self):
        """
        The analyses which this analysis depends upon, in name order.

        This is the one place which resolves ``needs``; :attr:`dependencies`
        and everything which needs the analyses themselves, rather than their
        names, are built on it.

        The dependency resolution supports complex logic:
        - Top-level items in needs are OR'd together
        - Nested lists represent AND conditions (all must match)
        - Individual filters can be negated with !
        - ``subject/name`` reaches an analysis of another subject

        Returns
        -------
        list
            The analyses, without this one.
        """
        if len(self._needs) == 0:
            return []
        matches = set()
        requirements = self._process_dependencies(deepcopy(self._needs))

        # Each top-level item is OR'd with the others; an AND group is
        # resolved by _requirement_matches.
        for requirement in requirements:
            matches.update(self._requirement_matches(requirement))

        # Exclude self-dependencies. Order the matches deterministically
        # (by name) rather than by the set's own order, which varies between
        # processes because of hash randomisation; callers such as
        # ``_collect_psds`` rely on this order being stable and reproducible.
        named = [(self._qualified_name(analysis), analysis) for analysis in matches]
        named.sort(key=lambda pair: pair[0])
        return [analysis for name, analysis in named if name != self.name]

    @property
    def dependencies(self):
        """
        Return a list of the names of the analyses which this analysis depends upon.

        The name of an analysis in this analysis's own subject is just its
        name. One in another subject is ``subject/name``.

        Returns
        -------
        list
            List of analysis names that this analysis depends on
        """
        return [self._qualified_name(analysis) for analysis in self.dependency_objects]

    @property
    def foreign_dependencies_unfinished(self):
        """
        The dependencies in other subjects which have not finished.

        The dependency graph of an event holds only its own analyses, so it
        cannot hold an analysis back for one in another subject. This does.
        It uses the same test as the graph: an analysis in the ``wait`` state
        does not hold back the ones which need it.

        Returns
        -------
        list of str
            ``subject/name`` of each unfinished dependency in another subject.
        """
        return [
            self._qualified_name(analysis)
            for analysis in self.dependency_objects
            if self._is_foreign(analysis)
            and not analysis.finished
            and str(analysis.status).lower() != "skipped"
            and analysis.status != "wait"
        ]

    @property
    def required_dependencies(self):
        """
        Return a list of required (non-optional) dependencies.
        
        This evaluates the needs specification and returns only dependencies
        that are not marked as optional. If a required dependency is not found
        in the ledger, the analysis should not run.
        
        Returns
        -------
        list
            List of dependency specifications that are required
        """
        if len(self._needs) == 0:
            return []
        
        required_specs = []
        requirements = self._process_dependencies(deepcopy(self._needs))
        
        for requirement in requirements:
            if isinstance(requirement, list):
                # This is an AND group - check if all are optional
                all_optional = all(
                    parsed_dep[3] if len(parsed_dep) == 4 else False
                    for parsed_dep in requirement
                )
                if not all_optional:
                    required_specs.append(requirement)
            else:
                # Single condition - check if optional
                is_optional = requirement[3] if len(requirement) == 4 else False
                if not is_optional:
                    required_specs.append(requirement)
        
        return required_specs
    
    def _requirement_matches(self, requirement):
        """
        Return the analyses in this subject which match one parsed requirement.

        Parameters
        ----------
        requirement : tuple or list
            A single parsed ``needs`` item: either one
            ``(attribute, match, negate[, optional])`` tuple, or a list of
            them (an AND group).

        Returns
        -------
        list
            The matching analyses.
        """
        conditions = requirement if isinstance(requirement, list) else [requirement]
        scoped = self._subject_scoped_candidates(conditions)
        matches = scoped if scoped is not None else self._candidate_analyses(conditions)
        for parsed_dep in conditions:
            attribute, match, negate = parsed_dep[:3]
            matches = [
                analysis
                for analysis in matches
                if analysis.matches_filter(attribute, match, negate)
            ]
        if not matches and scoped is None:
            # A name which is not an analysis of this subject may be
            # ``subject/name``. A literal name always wins, so this is only
            # tried when nothing matched.
            matches = self._qualified_matches(conditions)
        return matches

    def _subject_scoped_candidates(self, conditions):
        """
        The analyses a requirement is matched against when it names a subject.

        The pool is this analysis's own subject unless the requirement has a
        ``subject:`` condition (#231). A subject named without ``!`` or ``*``
        makes the pool that subject; ``*`` or a negation makes it every subject
        of the project. The conditions, ``subject:`` included, are still
        applied to the result, so a negation excludes and several conditions
        narrow.

        Returns
        -------
        list or None
            The candidates, or None if no condition names a subject.
        """
        subjects = [parsed[:3] for parsed in conditions if parsed[0] == ["subject"]]
        if not subjects:
            return None
        event = getattr(self, "event", None)
        if event is None:
            return None
        named = sorted({match for _, match, negate in subjects if not negate and match != "*"})
        if named:
            names = named
        else:
            list_names = getattr(event, "subject_names", None)
            names = list_names() if list_names else [event.name]

        # A plain name still finds its analysis in each subject by name.
        wanted = [
            match
            for attribute, match, negate in (parsed[:3] for parsed in conditions)
            if attribute == ["name"] and not negate
        ]
        candidates = []
        for name in names:
            subject = event if name == event.name else getattr(event, "sibling", lambda _: None)(name)
            if subject is None:
                continue
            if wanted and hasattr(subject, "analysis_by_name"):
                found = subject.analysis_by_name(wanted[0])
                if isinstance(found, Analysis):
                    candidates.append(found)
            else:
                candidates.extend(subject.analyses)
        return candidates

    @staticmethod
    def _qualified_target(conditions):
        """
        The ``(subject, name)`` which a ``subject/name`` condition refers to.

        Only a plain, non-negated name of exactly two non-empty parts counts:
        three parts are reserved for ``project/subject/name`` (#187).

        Returns
        -------
        tuple or None
            ``(subject, name, index)`` with the index of the condition, or None.
        """
        for index, parsed_dep in enumerate(conditions):
            attribute, match, negate = parsed_dep[:3]
            if attribute == ["name"] and not negate and match.count("/") == 1:
                subject, _, name = match.partition("/")
                if subject and name:
                    return subject, name, index
        return None

    def _qualified_matches(self, conditions):
        """
        The analyses of another subject which some conditions, one of which is
        ``subject/name``, refer to. The other conditions still apply.
        """
        target = self._qualified_target(conditions)
        sibling = getattr(getattr(self, "event", None), "sibling", None)
        if target is None or sibling is None:
            return []
        subject, name, index = target
        # The qualified form of a name in this analysis's own subject.
        own = getattr(self.event, "name", None)
        other = self.event if subject == own else sibling(subject)
        found = other.analysis_by_name(name) if other is not None else None
        if not isinstance(found, Analysis):
            return []
        for position, parsed_dep in enumerate(conditions):
            if position == index:
                continue
            attribute, match, negate = parsed_dep[:3]
            if not found.matches_filter(attribute, match, negate):
                return []
        return [found]

    @staticmethod
    def _is_qualified_requirement(requirement):
        """
        Whether a parsed ``needs`` item reaches into subjects by name: it names
        an analysis as ``subject/name`` or has a ``subject:`` condition.
        """
        conditions = requirement if isinstance(requirement, list) else [requirement]
        return Analysis._qualified_target(conditions) is not None or any(
            parsed[0] == ["subject"] for parsed in conditions
        )

    @staticmethod
    def _describe_requirement(requirement):
        """
        Describe a parsed ``needs`` item which matched nothing.

        A plain name which does not exist is reported differently from a
        property filter which matches nothing, because the second is a normal
        state ("nothing matches yet") while the first is usually a typo.
        """
        conditions = requirement if isinstance(requirement, list) else [requirement]
        parts = []
        for parsed_dep in conditions:
            attribute, match, negate = parsed_dep[:3]
            parts.append(f"{'.'.join(attribute)} {'!=' if negate else '='} {match}")
        if len(conditions) == 1 and conditions[0][0] == ["name"] and not conditions[0][2]:
            return f"no analysis is named '{conditions[0][1]}'"
        return "no analysis matches " + " and ".join(parts)

    @property
    def unresolved_needs(self):
        """
        Describe each required ``needs`` entry which currently matches no analysis.

        An entry which matches nothing contributes no dependency, so without
        this check the analysis would be treated as having no dependency on
        it, and would be eligible to run immediately.  Optional entries are
        not reported.

        Returns
        -------
        list of str
            One description per unresolved entry, e.g. ``"no analysis is
            named 'fit-r001'"``; empty if every required entry resolves.
        """
        if getattr(self, "event", None) is None:
            # Project analyses have no parent subject to resolve names in.
            return []
        return [
            self._describe_requirement(requirement)
            for requirement in self.required_dependencies
            if len(self._requirement_matches(requirement)) == 0
        ]

    @property
    def unresolved_qualified_needs(self):
        """
        The ``unresolved_needs`` which name an analysis as ``subject/name``.

        Unlike the others these always hold the analysis back: an entry which
        is not a name in this subject is not one which existing ledgers could
        have relied on being ignored, and starting a job early for want of a
        typo, or of a subject which is not there yet, is the thing to avoid.
        """
        if getattr(self, "event", None) is None:
            return []
        return [
            self._describe_requirement(requirement)
            for requirement in self.required_dependencies
            if self._is_qualified_requirement(requirement)
            and len(self._requirement_matches(requirement)) == 0
        ]

    @property
    def strict_needs(self):
        """
        Whether an unresolved ``needs`` entry should hold this analysis back.

        Set ``strict needs: true`` on an analysis to make it wait, and be
        reported, while any required entry matches no analysis.  The default
        is False, which leaves existing ledgers behaving as before apart from
        a warning.
        """
        return bool(self.meta.get("strict needs", False))

    @property
    def has_required_dependencies_satisfied(self):
        """
        Check if all required dependencies are satisfied.

        A required dependency is satisfied if at least one analysis in the ledger
        matches its specification. Optional dependencies don't affect this check.

        Returns
        -------
        bool
            True if all required dependencies are satisfied (or there are no required deps),
            False if any required dependency has no matches
        """
        return len(self.unresolved_needs) == 0

    @property
    def resolved_dependencies(self):
        """
        Get the list of dependencies that were resolved when this analysis was run.
        
        This is used to track if dependencies have changed since the analysis ran,
        which would make the analysis stale.
        
        Returns
        -------
        list or None
            List of analysis names that were dependencies when this ran, or None if not yet run
        """
        if "resolved_dependencies" in self.meta:
            return self.meta["resolved_dependencies"]
        return None
    
    @resolved_dependencies.setter
    def resolved_dependencies(self, value):
        """
        Store the resolved dependencies for this analysis.
        
        Parameters
        ----------
        value : list
            List of analysis names that are current dependencies
        """
        self.meta["resolved_dependencies"] = value
    
    @property
    def is_stale(self):
        """
        Check if this analysis is stale (dependencies have changed since it was run).
        
        An analysis is considered stale if:
        1. It has been run (has resolved_dependencies)
        2. The current dependencies differ from the resolved dependencies
        
        Returns
        -------
        bool
            True if the analysis is stale, False otherwise
        """
        if self.resolved_dependencies is None:
            # Never run, so not stale
            return False
        
        current_deps = set(self.dependencies)
        resolved_deps = set(self.resolved_dependencies)
        
        return current_deps != resolved_deps
    
    @property
    def is_refreshable(self):
        """
        Check if this analysis should be automatically refreshed when stale.
        
        Returns
        -------
        bool
            True if the analysis is marked as refreshable
        """
        if "refreshable" in self.meta:
            return self.meta["refreshable"]
        return False
    
    @is_refreshable.setter
    def is_refreshable(self, value):
        """
        Mark this analysis as refreshable or not.
        
        Parameters
        ----------
        value : bool
            Whether the analysis should be automatically refreshed
        """
        self.meta["refreshable"] = bool(value)

    @property
    def priors(self):
        if "priors" in self.meta:
            priors = self.meta["priors"]
        else:
            priors = None
        return priors
    
    @priors.setter
    def priors(self, value):
        """
        Set priors with validation.
        
        Parameters
        ----------
        value : dict or PriorDict
            The prior specification
        """
        from asimov.priors import PriorDict
        
        if value is None:
            self.meta["priors"] = None
        elif isinstance(value, PriorDict):
            self.meta["priors"] = value.to_dict()
        elif isinstance(value, dict):
            # Validate using pydantic
            validated = PriorDict.from_dict(value)
            self.meta["priors"] = validated.to_dict()
        else:
            raise TypeError(f"priors must be dict or PriorDict, got {type(value)}")

    @property
    def finished(self):
        finished_states = ["finished", "processing", "uploaded", "complete"]
        return self.status in finished_states

    @property
    def status(self):
        return self.status_str.lower()

    @status.setter
    def status(self, value):
        self.status_str = value.lower()

    def _dependency_analyses(self):
        """
        Resolve this analysis's dependencies into a list of analysis objects.

        Dependencies can be declared through either of two mechanisms used
        across the ``Analysis`` subclasses:

        - The name-based ``needs`` graph (:attr:`dependencies`), matched
          against the analyses belonging to the relevant event(s). This is
          the mechanism used by single-event analyses such as
          :class:`SimpleAnalysis`, and is also supported by
          :class:`ProjectAnalysis` (matched across all of its subjects).
        - The smart dependency spec that :class:`SubjectAnalysis` and
          :class:`ProjectAnalysis` resolve directly into :attr:`analyses`.

        Both mechanisms are combined so that dependency validation works
        regardless of which one a given analysis actually uses; classes
        which use neither (or have no dependencies) simply contribute an
        empty list.

        Note that :class:`ProjectAnalysis` resolves its ``needs`` names by
        querying the ledger for each of its subjects as a side effect of
        reading :attr:`dependencies`, caching the resulting event objects in
        ``self._subject_obs``. That property caches and reuses those events
        itself (querying the ledger for the same subjects more than once is
        not safe - a second, independent reconstruction of an event that
        already has productions can raise
        ``AttributeError: 'Event' object has no attribute 'name'`` deep in
        the reconstruction), so this method doesn't need to re-derive that
        protection; it just reads ``_subject_obs`` directly.

        This method deliberately does *not* cache its own result: unlike the
        event objects above, :attr:`analyses` - the smart-dependency list
        used by :class:`SubjectAnalysis`/:class:`ProjectAnalysis` - is
        mutated in place by ``resolve_analyses()``, which
        ``Event.update_graph()`` can call again on the same instance once
        more productions become available (for example, after the instance
        was constructed before a sibling production it depends on existed
        yet). Caching here would freeze whatever :attr:`analyses` looked
        like at the first call, silently hiding dependencies that are
        resolved later on the same instance.

        Returns
        -------
        list
            A list of :class:`Analysis` objects this analysis depends on.
        """
        by_name = []
        if getattr(self, "event", None) is not None:
            by_name = self.dependency_objects
        else:
            dep_names = set(self.dependencies)
            if dep_names:
                if hasattr(self, "_subject_obs"):
                    pool = [a for event in self._subject_obs for a in event.analyses]
                else:
                    pool = []
                by_name = [a for a in pool if a.name in dep_names]

        combined = list(by_name)
        for analysis in getattr(self, "analyses", None) or []:
            if analysis not in combined:
                combined.append(analysis)

        return combined

    def validate_needs(self):
        """
        Validate that dependency productions will provide all required inputs.

        Checks each data product declared as required by this analysis's
        pipeline against the outputs advertised by every resolved
        dependency (see :meth:`_dependency_analyses`).  Issues a
        :class:`UserWarning` for each requirement that is not satisfied by
        any dependency.

        This method is intended to be called at build or submission time
        so that configuration errors are caught before compute resources
        are consumed.

        Examples
        --------
        >>> analysis.validate_needs()
        UserWarning: Analysis 'my-analysis' requires 'psd' but no dependency provides it
        """
        required = self.pipeline.get_actual_inputs(self)
        dep_analyses = self._dependency_analyses()
        for requirement in required:
            satisfied = any(
                requirement in dep.pipeline.get_actual_outputs(dep)
                for dep in dep_analyses
            )
            if not satisfied:
                warnings.warn(
                    f"Analysis '{self.name}' requires '{requirement}' but no dependency provides it"
                )

    def matches_filter(self, attribute, match, negate=False):
        """
        Checks to see if this analysis matches a given filtering
        criterion.

        A variety of different attributes can be used for filtering.
        The primary attributes are

            - review status

            - processing status

            - pipeline

            - name
            
            - label (with optional comparison operators, e.g. "interesting>=1")

        In addition, any quantity contained in the analysis metadata
        may be used by accessing it in the nested structure of this
        data, with levels of the hierarchy separated with period
        characters.  For example, to access the waveform approximant
        the correct attribute would be `waveform.approximant`.

        Parameters
        ----------
        attribute : list
           The attribute path to be tested (e.g., ["waveform", "approximant"])
        match : str
           The string to be matched against the value of the attribute.
           For labels, can include comparison operators: >=, <=, >, <, ==, !=
        negate : bool, optional
           If True, invert the match result (default: False)

        Returns
        -------
        bool
           Returns True if this analysis matches the query,
           otherwise returns False.
        """
        is_review = False
        is_status = False
        is_name = False
        is_pipeline = False
        is_label = False
        in_meta = False
        is_subject = False

        if attribute == ["subject"]:
            # ``subject`` is reserved (#231): the subject this analysis is in,
            # or ``*`` for any. It used to be looked up in the metadata.
            event = getattr(self, "event", None)
            is_subject = match == "*" or (
                event is not None and getattr(event, "name", None) == match
            )
        elif attribute[0] == "label":
            # Handle label-based dependencies
            # Format: label: interesting>=1
            is_label = self._matches_label(match)
        elif attribute[0] == "review":
            is_review = match.lower() == str(self.review.status).lower()
        elif attribute[0] == "status":
            is_status = match.lower() == self.status.lower()
        elif attribute[0] == "name":
            is_name = match == self.name
        elif attribute[0] == "pipeline":
            # Check pipeline object first; metadata is a fallback only when the
            # object gives no answer (avoids SubjectAnalysis inheriting the event's
            # pipeline meta and incorrectly matching its parent's pipeline name).
            pipeline_obj_checked = False
            if hasattr(self, 'pipeline'):
                if hasattr(self.pipeline, 'name'):
                    is_pipeline = match.lower() == self.pipeline.name.lower()
                    pipeline_obj_checked = True
                elif isinstance(self.pipeline, str):
                    is_pipeline = match.lower() == self.pipeline.lower()
                    pipeline_obj_checked = True
            if not pipeline_obj_checked and 'pipeline' in self.meta:
                is_pipeline = match.lower() == self.meta['pipeline'].lower()
        else:
            own = self.match_attribute(attribute, match)
            if own is not None:
                in_meta = bool(own)
            else:
                try:
                    meta_value = reduce(operator.getitem, attribute, self.meta)
                    in_meta = str(meta_value).lower() == str(match).lower()
                except (KeyError, TypeError, AttributeError):
                    in_meta = False

        result = (
            is_name | in_meta | is_status | is_review | is_pipeline | is_label | is_subject
        )
        
        # Apply negation if requested
        if negate:
            return not result
        return result
    
    def _matches_label(self, spec):
        """
        Check if analysis matches a label specification.
        
        Supports comparison operators for numeric labels:
        - interesting>=1 (label value must be >= 1)
        - priority>5 (label value must be > 5)
        - status==complete (label value must equal "complete")
        - interesting (label must be truthy, any value)
        
        Parameters
        ----------
        spec : str
            Label specification with optional comparison operator
            
        Returns
        -------
        bool
            True if label matches the specification
        """
        import re
        
        # Get labels from metadata
        labels = self.meta.get('labels', {})
        
        # Parse the specification for comparison operators
        # Match patterns like "interesting>=1", "priority>5", "status==complete", "interesting"
        match = re.match(r'^([a-zA-Z_][a-zA-Z0-9_]*)(>=|<=|>|<|==|!=)?(.*)$', spec.strip())
        
        if not match:
            return False
        
        label_name = match.group(1)
        operator = match.group(2)
        threshold = match.group(3).strip() if match.group(3) else None
        
        # Check if label exists
        if label_name not in labels:
            return False
        
        label_value = labels[label_name]
        
        # If no operator specified, just check if label is truthy
        if not operator or not threshold:
            return bool(label_value)
        
        # Try to convert to numeric for comparison
        try:
            label_num = float(label_value) if not isinstance(label_value, bool) else int(label_value)
            threshold_num = float(threshold)
            
            if operator == '>=':
                return label_num >= threshold_num
            elif operator == '<=':
                return label_num <= threshold_num
            elif operator == '>':
                return label_num > threshold_num
            elif operator == '<':
                return label_num < threshold_num
            elif operator == '==':
                return label_num == threshold_num
            elif operator == '!=':
                return label_num != threshold_num
        except (ValueError, TypeError):
            # Fall back to string comparison
            if operator == '==':
                return str(label_value).lower() == threshold.lower()
            elif operator == '!=':
                return str(label_value).lower() != threshold.lower()
        
        return False

    def results(self, filename=None, handle=False, hash=None):
        store = Store(root=resolve_path(config.get("storage", "results_store")))
        if not filename:
            try:
                items = store.manifest.list_resources(self.subject.name, self.name)
                return items
            except KeyError:
                return None
        elif handle:
            return open(
                store.fetch_file(self.subject.name, self.name, filename, hash), "r"
            )
        else:
            return store.fetch_file(self.subject.name, self.name, filename, hash=hash)

    @property
    def requested_by(self):
        """
        Who requested this analysis, or ``None`` if it wasn't recorded.

        Set by asimov when the analysis is applied, to whoever was acting
        then (see :mod:`asimov.principal`), and never from the blueprint.

        Returns
        -------
        asimov.principal.Principal or None
        """
        data = self.meta.get("requested by")
        return None if not data else Principal.from_dict(data)

    @property
    def rundir(self):
        """
        Return the run directory for this analysis.
        """
        if "rundir" in self.meta and self.meta["rundir"] is not None:
            return resolve_path(self.meta["rundir"])
        elif "working directory" in self.subject.meta:
            value = os.path.join(self.subject.meta["working directory"], self.rundir_name())
            self.meta["rundir"] = value
            return resolve_path(self.meta["rundir"])
            # TODO: Make sure this is saved back to the ledger
        else:
            return None

    # The hooks of an analysis type (see asimov.analysis_types, and the "Analysis
    # types" page of the documentation). These are the extension surface: a type
    # overrides them, and everything else in an analysis is private to asimov.

    def rundir_name(self):
        """
        The path of the run directory of this analysis, under the working
        directory of its subject, when it has not been given one.

        The first time the run directory is needed it is worked out from this and
        then kept in the metadata (``rundir``), so a type which changes it changes
        the layout only for the analyses it makes after that.

        Returns
        -------
        str
            The name of the analysis, by default.
        """
        return self.name

    def validate(self):
        """
        The problems with this analysis which a person applying it should fix.

        Called when a blueprint is applied, before anything is stored, and never
        when a ledger is loaded (which must succeed whatever it holds).

        Returns
        -------
        list of str
            A sentence for each problem: empty, by default, for none. Any is
            reason to refuse to apply the analysis.
        """
        return []

    def match_attribute(self, attribute, match):
        """
        Test an attribute which is the type's own, in a filter such as a ``needs:``
        entry or ``asimov analysis`` selection (``round: "<3"``).

        Called for every attribute which asimov has no meaning for itself (not
        ``name``, ``status``, ``review``, ``pipeline``, ``label`` or ``subject``).
        :func:`asimov.analysis_types.compare` does the comparison operators.

        Parameters
        ----------
        attribute : list of str
            The path of the attribute, as split at the dots.
        match : str
            What it is to be matched against.

        Returns
        -------
        bool or None
            Whether this analysis matches, or None if the type has no say, in
            which case the metadata is looked at as it always was.
        """
        return None

    def card_details(self):
        """
        What to show about this analysis, besides what asimov always shows, on
        its card in the report.

        Returns
        -------
        list of tuple
            ``(label, value)`` pairs, as text, in order.
        """
        return []

    @rundir.setter
    def rundir(self, value):
        """
        Set the run directory.
        """
        if "rundir" not in self.meta:
            self.meta["rundir"] = value
        else:
            self.meta["rundir"] = value

    def get_meta(self, key):
        """
        Get the value of a metadata attribute, or return None if it doesn't
        exist.
        """
        if key in self.meta:
            return self.meta[key]
        else:
            return None

    def set_meta(self, key, value):
        """
        Set a metadata attribute which doesn't currently exist.
        """
        if key not in self.meta:
            self.meta[key] = value
            self.event.ledger.update_event(self.event)
        else:
            raise ValueError

    def make_config(self, filename, template_directory=None, dryrun=False):
        """
        Make the configuration file for this production.

        Parameters
        ----------
        filename : str
           The location at which the config file should be saved.
        template_directory : str, optional
           The path to the directory containing the pipeline config templates.
           Defaults to the directory specified in the asimov configuration file.
        """

        pipeline = self.pipeline

        # Derive the expected extension from the pipeline's own config
        # template (if it has one) rather than assuming `.ini`, so the
        # `[templating] directory` override and the default bundled-template
        # lookup agree on what filename to look for.
        if hasattr(pipeline, "config_template"):
            _, template_ext = os.path.splitext(str(pipeline.config_template))
        else:
            template_ext = ""
        if not template_ext:
            template_ext = ".ini"

        if "template" in self.meta:
            # An explicit --template value may already carry its own
            # extension (e.g. `testinggr.ini`); only append the derived
            # extension when the name doesn't already have one.
            template_name = str(self.meta["template"])
            if os.path.splitext(template_name)[1]:
                template = template_name
            else:
                template = f"{template_name}{template_ext}"

        else:
            template = f"{pipeline}{template_ext}"

        try:
            template_directory = config.get("templating", "directory")
            template_file = os.path.join(f"{template_directory}", template)

        except (configparser.NoOptionError, configparser.NoSectionError):
            if hasattr(pipeline, "config_template"):
                template_file = pipeline.config_template
            else:
                try:
                    from importlib.resources import files
                except ImportError:
                    from importlib_resources import files

                template_file = str(files("asimov").joinpath(f"configs/{template}"))

        liq = Liquid(template_file)
        rendered = liq.render(production=self, analysis=self, pipeline=pipeline, config=config)
        with open(filename, "w") as output_file:
            output_file.write(rendered)

    def build_report(self):
        if self.pipeline:
            self.pipeline.build_report()

    def html(self):
        """
        An HTML representation of this production.
        """
        production = self

        card = ""

        card += f"<div class='asimov-analysis asimov-analysis-{self.status}'>"
        
        # Add running indicator for active analyses
        if self.status in ["running", "processing"]:
            card += """<span class="running-indicator"></span>"""
        
        # Add stale indicator if applicable
        if self.is_stale:
            stale_class = "stale-refreshable" if self.is_refreshable else "stale"
            stale_text = "Stale (will refresh)" if self.is_refreshable else "Stale"
            card += f"""<span class="stale-indicator {stale_class}" title="Dependencies have changed since this analysis was run">{stale_text}</span>"""
        
        card += f"<h4>{self.name}"

        if self.comment:
            card += (
                f"""  <small class="asimov-comment text-muted">{self.comment}</small>"""
            )
        card += "</h4>"
        
        if self.status:
            card += f"""<p class="asimov-status">
  <span class="badge badge-pill badge-{status_map[self.status]}">{self.status}</span>
</p>"""

        if self.pipeline:
            card += f"""<p class="asimov-pipeline-name"><strong>Pipeline:</strong> {self.pipeline.name}</p>"""

        # Build collapsible details section
        has_details = bool(
            self.rundir or 
            "approximant" in production.meta or 
            "sampler" in production.meta or
            "quality" in production.meta or
            self.pipeline or
            self.dependencies or
            self.resolved_dependencies or
            (hasattr(self, 'analyses') and self.analyses)
        )
        
        if has_details:
            card += """<a class="toggle-details">▶ Show details</a>"""
            card += """<div class="details-content">"""
            
            # Show source analyses for SubjectAnalysis
            if hasattr(self, 'analyses') and self.analyses:
                if hasattr(self.analyses, "__iter__"):
                    card += """<p class="asimov-source-analyses"><strong>Source Analyses:</strong><br>"""
                    source_analysis_html = []
                    for analysis in self.analyses:
                        status_color = status_map.get(analysis.status, 'secondary')
                        source_analysis_html.append(
                            f"""<span class="badge badge-{status_color}">{analysis.name}</span>"""
                        )
                    card += " ".join(source_analysis_html)
                    card += """</p>"""
            
            # Show dependencies
            if self.dependencies:
                if hasattr(self.dependencies, "__iter__"):
                    card += """<p class="asimov-dependencies"><strong>Current Dependencies:</strong><br>"""
                    card += ", ".join(self.dependencies)
                    card += """</p>"""
            
            # Show resolved dependencies if different from current
            if self.resolved_dependencies and self.resolved_dependencies != self.dependencies:
                if hasattr(self.dependencies, "__iter__"):  
                    card += """<p class="asimov-resolved-dependencies"><strong>Resolved Dependencies (when run):</strong><br>"""
                    card += ", ".join(self.resolved_dependencies)
                    card += """</p>"""
            
            if self.pipeline:
                # self.pipeline.collect_pages()
                card += self.pipeline.html()

            if self.rundir:
                card += f"""<p class="asimov-rundir"><strong>Run directory:</strong><br><code>{production.rundir}</code></p>"""

            if "approximant" in production.meta:
                card += f"""<p class="asimov-attribute"><strong>Waveform approximant:</strong>
   <span class="asimov-approximant">{production.meta['approximant']}</span>
</p>"""

            # Add more metadata if available
            if "sampler" in production.meta and production.meta["sampler"]:
                if isinstance(production.meta["sampler"], dict):
                    for key, value in production.meta["sampler"].items():
                        card += f"""<p class="asimov-attribute"><strong>{key}:</strong> {value}</p>"""
                        
            if "quality" in production.meta:
                card += f"""<p class="asimov-attribute"><strong>Quality:</strong> {production.meta['quality']}</p>"""

            card += """</div>"""
        
        card += """</div>"""

        try:
            if len(self.review) > 0:
                for review in self.review:
                    card += review.html()

        except TypeError:
            # The mocked review object doesn't support len()
            pass
        
        return card

    def to_dict(self, event=True):
        """
        Return this production as a dictionary.

        Parameters
        ----------
        event : bool
           If set to True the output is designed to be included nested within an event.
           The event name is not included in the representation, and the production name is provided as a key.
        """
        dictionary = deepcopy(self.meta)
        if not event:
            dictionary["event"] = self.event.name
            dictionary["name"] = self.name

        if isinstance(self.pipeline, str):
            dictionary["pipeline"] = self.pipeline
        else:
            dictionary["pipeline"] = self.pipeline.name.lower()
        dictionary["comment"] = self.comment

        if self.review:
            dictionary["review"] = self.review.to_dicts()

        dictionary["needs"] = self._needs  # self.dependencies

        if "data" in self.meta:
            dictionary["data"] = self.meta["data"]
        if "likelihood" in self.meta:
            dictionary["likelihood"] = self.meta["likelihood"]
        if "quality" in self.meta:
            dictionary["quality"] = self.meta["quality"]
        if "priors" in self.meta:
            dictionary["priors"] = self.meta["priors"]
        if "waveform" in self.meta:
            dictionary["waveform"] = self.meta["waveform"]
        for key, value in self.meta.items():
            dictionary[key] = value

        dictionary["status"] = self.status
        # dictionary["job id"] = self.job_id

        # Remove duplicates of pipeline defaults
        pipeline_obj = getattr(self, "pipeline", None)
        if (
            hasattr(self, "event")
            and self.event
            and hasattr(self.event, "ledger")
            and self.event.ledger
            and "pipelines" in self.event.ledger.data
            and pipeline_obj is not None
            and hasattr(pipeline_obj, "name")
            and pipeline_obj.name.lower() in self.event.ledger.data["pipelines"]
        ):
            defaults = deepcopy(
                self.event.ledger.data["pipelines"][pipeline_obj.name.lower()]
            )
        else:
            defaults = {}

        # if "postprocessing" in self.event.ledger.data:
        #     defaults["postprocessing"] = deepcopy(
        #         self.event.ledger.data["postprocessing"]
        #     )

        defaults = update(defaults, deepcopy(self.event.meta))
        full = dictionary
        dictionary = diff_dict(defaults, dictionary)
        # What was stored for this analysis stays stored, even where it now
        # equals a default: it was set on the analysis (by ``apply --update``,
        # which pins it), so it must not go back to following the default.
        _keep_explicit(dictionary, full, getattr(self, "_explicit", None))

        # Ensure critical fields are always saved, even if they match defaults
        # This is necessary to support old ledgers and ensure status updates persist
        dictionary["status"] = self.status
        if self.job_id is not None:
            dictionary["job id"] = self.job_id

        if "repository" in self.meta:
            dictionary["repository"] = self.repository.url
        if "ledger" in dictionary:
            dictionary.pop("ledger")
        if "pipelines" in dictionary:
            dictionary.pop("pipelines")
        if "productions" in dictionary:
            dictionary.pop("productions")

        self._omit_derived_maximum_frequency(dictionary)

        if not event:
            output = dictionary
        else:
            output = {self.name: dictionary}
        return output

    def _omit_derived_maximum_frequency(self, dictionary):
        """
        Leave a maximum frequency which was worked out from the sample rate out
        of the stored form of an analysis until it has started, so that it
        follows any change to the sample rate. Once it has started it is kept,
        as a record of what it used.
        """
        derived = getattr(self, "_derived_maximum_frequency", None)
        if derived is None or str(self.status).lower() not in UNSTARTED_STATES:
            return
        likelihood = dictionary.get("likelihood")
        if isinstance(likelihood, dict) and likelihood.get("maximum frequency") == derived:
            # A copy: this may be the section in ``self.meta``
            likelihood = {k: v for k, v in likelihood.items() if k != "maximum frequency"}
            if likelihood:
                dictionary["likelihood"] = likelihood
            else:
                del dictionary["likelihood"]


class SimpleAnalysis(Analysis):
    """
    A single subject, single pipeline analysis.
    """

    def __init__(self, subject, name, pipeline, status=None, comment=None, **kwargs):

        self.ledger = kwargs.get("ledger", None)

        # Where this analysis is in the repository of its subject. (Set before the
        # pipeline is made, which reads it.)
        self.category = config.get("general", "calibration_directory")

        self.event = self.subject = subject
        self.name = name

        if not is_dry_run():
            pathlib.Path(
                resolve_path(
                    os.path.join(config.get("logging", "location"), self.event.name, name)
                )
            ).mkdir(parents=True, exist_ok=True)

        self.logger = logger.getChild("analysis").getChild(
            f"{self.event.name}/{self.name}"
        )
        set_logger_level(self.logger, LOGGER_LEVEL)

        # fh = logging.FileHandler(logfile)
        # formatter = logging.Formatter("%(asctime)s - %(message)s", "%Y-%m-%d %H:%M:%S")
        # fh.setFormatter(formatter)
        # self.logger.addHandler(fh)

        if status:
            self.status_str = status.lower()
        else:
            self.status_str = "none"

        self.meta = deepcopy(self.meta_defaults)
        
        # Initialize review object for this instance
        self._reviews = Review()

        # Start by adding pipeline defaults
        if "pipelines" in self.event.ledger.data:
            if pipeline in self.event.ledger.data["pipelines"]:
                self.meta = update(
                    self.meta, deepcopy(self.event.ledger.data["pipelines"][pipeline])
                )

        if "postprocessing" in self.event.ledger.data:
            self.meta["postprocessing"] = deepcopy(
                self.event.ledger.data["postprocessing"]
            )

        # self.meta["pipeline"] = pipeline

        # Update with the subject defaults
        self.meta = update(self.meta, deepcopy(self.subject.meta))
        if "productions" in self.meta:
            self.meta.pop("productions")
        # The subject's labels are the subject's: they're read as
        # ``analysis.subject.labels``, not mixed into the analysis's own.
        for subject_only in SUBJECT_ONLY_KEYS:
            self.meta.pop(subject_only, None)
        self.meta = update(self.meta, deepcopy(kwargs))
        # What the analysis itself sets, as opposed to what it inherits
        self._explicit = deepcopy(kwargs)

        self.pipeline = pipeline.lower()
        from asimov.pipelines import get_pipeline_class
        self.pipeline = get_pipeline_class(pipeline)(self)

        needs_value = self.meta.pop("needs", None)
        self._needs = cast(List[Any], needs_value) if needs_value is not None else []

        self.comment = comment

        # The hooks of a type, in the order in which they are called. (Only the
        # analyses of a subject have them: a subject analysis or a project analysis
        # is not built from a type.)
        self.set_defaults()
        self.migrate()
        self.after_build()

    def set_defaults(self):
        """
        Hook: add the metadata which this kind of analysis has when it is not given.

        Called when the analysis is built, after its metadata has been put together
        from the defaults of its pipeline and subject and what it says itself. Add
        only what is missing: what is there was given. (``meta_defaults``, a class
        attribute, is the simplest way to have a default, and is already there.)
        """

    def migrate(self):
        """
        Hook: move metadata from where it used to be to where it is now.

        Called after :meth:`set_defaults`, on every build, so it has to cope with
        metadata which is already migrated. Say so (``self.logger.warning``) when
        something deprecated is found.
        """

    def after_build(self):
        """
        Hook: work out anything else which is wanted from the finished metadata.

        Called last, when the analysis is otherwise built (its pipeline too), so it
        can read all of it. Must not raise for what is in a ledger: record a problem
        and say so when the analysis is used, since the whole ledger is built on
        every load.
        """

    def _previous_assets(self):
        assets = {}
        # Resolving ``needs`` is not free, so do it once.
        for dependency in self.dependency_objects:
            if str(dependency.status).lower() == "skipped":
                continue  # it failed for good: whatever it left is not an output
            assets.update(dependency.pipeline.collect_assets())
        return assets

    @classmethod
    def from_dict(cls, parameters, subject=None, ledger=None):
        parameters = deepcopy(parameters)
        # An analysis which has a command and names no pipeline is run by the
        # command pipeline. This is decided here, before the pipeline is looked
        # up for its defaults, its metadata or a ``pipeline:`` filter.
        if "command" in parameters and "pipeline" not in parameters:
            parameters["pipeline"] = "command"
        # Check that pars is a dictionary
        if not {"pipeline", "name"} <= parameters.keys():
            raise ValueError(
                f"Some of the required parameters are missing."
                f"Found {parameters.keys()}"
            )
        if "status" not in parameters:
            parameters["status"] = "ready"
        if "event" in parameters:
            parameters.pop("event")
        pipeline = parameters.pop("pipeline")
        name = parameters.pop("name")
        if "comment" not in parameters:
            parameters["comment"] = None
        if "ledger" in parameters:
            ledger = parameters.pop("ledger")

        return cls(
            name=name, pipeline=pipeline, ledger=ledger, subject=subject, **parameters
        )


class SubjectAnalysis(Analysis):
    """
    A single subject analysis which requires results from multiple pipelines.
    """

    def __init__(self, subject, name, pipeline, status=None, comment=None, **kwargs):
        self.event = self.subject = subject
        self.name = name

        self.category = "subject_analyses"

        self.logger = logger.getChild("event").getChild(f"{self.name}")
        set_logger_level(self.logger, LOGGER_LEVEL)

        if status:
            self.status_str = status.lower()
        else:
            self.status_str = "none"

        self.meta = deepcopy(self.meta_defaults)
        
        # Initialize review object for this instance
        self._reviews = Review()
        
        self.meta = update(self.meta, deepcopy(self.subject.meta))
        # Avoid inheriting full productions/analyses blobs from the subject; they bloat the ledger
        for noisy_key in ["productions", "analyses", *SUBJECT_ONLY_KEYS]:
            if noisy_key in self.meta:
                self.meta.pop(noisy_key)
        self.meta = update(self.meta, deepcopy(kwargs))

        # ``analyses:`` says which analyses this one combines. ``needs:`` is an
        # ordinary dependency: it holds the analysis back until what it names
        # has finished, in this subject or (as ``subject/name``) another, and
        # is not input to it.
        #
        # Before ``needs:`` was a dependency of its own, it was read as the
        # ``analyses:`` spec (and took precedence over it), and an analysis
        # which has no ``analyses:`` still reads it that way.
        if self.meta.get("analyses"):
            self._analysis_spec = self.meta.get("analyses")
            gate = deepcopy(self.meta.get("needs") or [])
        else:
            self._analysis_spec = self.meta.get("needs")
            gate = []
        # Store the analysis spec names for refresh checking (if it's just a list of names).
        # This lets us detect when dependencies have changed without blocking submission.
        self._analysis_spec_names = []
        if self._analysis_spec:
            if isinstance(self._analysis_spec, list):
                for spec_item in self._analysis_spec:
                    if isinstance(spec_item, str):
                        self._analysis_spec_names.append(spec_item)
                    elif isinstance(spec_item, dict) and len(spec_item) == 1:
                        # Single-key dict, add the value if it's a string
                        key, val = list(spec_item.items())[0]
                        if isinstance(val, str):
                            self._analysis_spec_names.append(val)
            elif isinstance(self._analysis_spec, str):
                self._analysis_spec_names.append(self._analysis_spec)
        
        # The analyses it combines do not make it part of the dependency graph,
        # and do not hold it back through it (see ``source_analyses_ready``);
        # only ``needs:`` does.
        self._needs = gate
        
        # Remove needs and analyses from meta to prevent duplication later
        if "needs" in self.meta:
            self.meta.pop("needs")
        if "analyses" in self.meta:
            self.meta.pop("analyses")

        # Initialize analyses lists (will be populated by resolve_analyses)
        self.analyses = []
        self.productions = []

        # Resolve analyses from smart dependencies
        # Note: This may be incomplete if not all analyses are loaded yet.
        # Event.update_graph() will call resolve_analyses() again after all productions are loaded.
        if self._analysis_spec:
            self.resolve_analyses()

        self.pipeline = pipeline.lower()
        from asimov.pipelines import get_pipeline_class
        self.pipeline = get_pipeline_class(pipeline)(self)

        self.comment = comment

    def resolve_analyses(self):
        """
        Resolve analyses from smart dependencies.

        This method evaluates the _analysis_spec (smart dependencies) against
        the current set of analyses in the subject/event and populates self.analyses
        with the matching analyses.

        This can be called multiple times safely:
        - During __init__ (may be incomplete if not all analyses are loaded)
        - After all productions are loaded (via Event.update_graph)
        - When dependencies change

        Returns
        -------
        None
        """
        if not self._analysis_spec:
            return

        requirements = self._process_dependencies(self._analysis_spec)

        # Each requirement is resolved as an entry of ``needs`` is, so a
        # ``subject/name`` reaches another subject. The result is in the order
        # the analyses are found, which is the order of the subject (the sets
        # which this used to go through gave an arbitrary one).
        analyses = []
        seen = set()
        for requirement in requirements:
            for analysis in self._requirement_matches(requirement):
                # Never include self.
                if analysis is not self and analysis not in seen:
                    seen.add(analysis)
                    analyses.append(analysis)
        self.analyses = analyses

    @property
    def is_stale(self):
        """
        Check if this subject analysis is stale.

        ``SubjectAnalysis`` does not participate in the ``_needs``-based
        dependency graph (``self._needs`` is always empty); its upstream
        analyses are instead resolved via the smart ``analyses``/``needs``
        spec into ``self.analyses``. The base ``Analysis.is_stale`` compares
        ``self.dependencies`` (derived from ``_needs``) against
        ``resolved_dependencies``, which would always see an empty set here.
        Compare the resolved analysis names directly instead, matching the
        refresh logic in ``asimov.cli.monitor``.

        Returns
        -------
        bool
            True if the set of resolved analyses has changed since this
            analysis was last run, False otherwise.
        """
        if self.resolved_dependencies is None:
            return False

        current_names = {self._qualified_name(a) for a in self.analyses}
        resolved_names = set(self.resolved_dependencies)

        return current_names != resolved_names

    def source_analyses_ready(self):
        """
        Check if all source analyses are finished and ready for processing.
        
        Returns
        -------
        bool
            True if all source analyses have finished status, False otherwise
        """
        if not hasattr(self, 'analyses') or not self.analyses:
            return False
        
        finished_statuses = {"finished", "uploaded", "processing", "complete"}
        for analysis in self.analyses:
            if analysis.status not in finished_statuses:
                return False
        return True

    def to_dict(self, event=True):
        """
        Return this production as a dictionary.

        Parameters
        ----------
        event : bool
           If set to True the output is designed to be included nested within an event.
           The event name is not included in the representation, and the production name is provided as a key.
        """
        dictionary = {}
        dictionary = update(dictionary, self.meta)

        # Keep resolved_dependencies in serialization for staleness detection
        # This tracks which analyses were actually used when the job was run,
        # allowing the refresh logic to detect when new analyses match the criteria
        # Note: resolved_dependencies is set by PESummary.submit_dag() during submission

        if not event:
            dictionary["event"] = self.event.name
            dictionary["name"] = self.name

        dictionary["status"] = self.status
        if isinstance(self.pipeline, str):
            dictionary["pipeline"] = self.pipeline
        else:
            dictionary["pipeline"] = self.pipeline.name.lower()
        dictionary["comment"] = self.comment

        # Always persist the original analysis specification (smart dependencies)
        # rather than the resolved list of analysis names.
        # This ensures that smart dependencies are re-evaluated on each load,
        # and the ledger doesn't get polluted with resolved names.
        if hasattr(self, "_analysis_spec") and self._analysis_spec:
            dictionary["analyses"] = self._analysis_spec
        elif hasattr(self, "analyses") and self.analyses:
            # Fallback: if no _analysis_spec but we have analyses, save as names
            dictionary["analyses"] = [analysis.name for analysis in self.analyses]

        if self.review:
            dictionary["review"] = self.review.to_dicts()

        dictionary["needs"] = deepcopy(self._needs)  # self.dependencies

        if "quality" in self.meta:
            dictionary["quality"] = self.meta["quality"]
        if "priors" in self.meta:
            dictionary["priors"] = self.meta["priors"]

        # Include remaining meta fields
        for key, value in self.meta.items():
            # Do not allow a meta-level "analyses" entry to overwrite the
            # explicitly constructed analyses list above.
            if key in ["analyses"]:
                continue
            dictionary[key] = value

        # Remove duplicated defaults to keep the ledger minimal, mirroring Analysis.to_dict
        defaults = {}
        pipeline_obj = getattr(self, "pipeline", None)
        if (
            hasattr(self.event, "ledger")
            and self.event.ledger
            and "pipelines" in self.event.ledger.data
            and pipeline_obj is not None
            and hasattr(pipeline_obj, "name")
            and pipeline_obj.name.lower() in self.event.ledger.data["pipelines"]
        ):
            defaults = deepcopy(
                self.event.ledger.data["pipelines"][pipeline_obj.name.lower()]
            )

        # Subject-level defaults
        defaults = update(defaults, deepcopy(self.subject.meta))

        dictionary = diff_dict(defaults, dictionary)

        if "repository" in dictionary:
            dictionary["repository"] = self.repository.url
        if "ledger" in dictionary:
            dictionary.pop("ledger")
        if "pipelines" in dictionary:
            dictionary.pop("pipelines")

        if not event:
            output = dictionary
        else:
            output = {self.name: dictionary}
        return output

    @classmethod
    def from_dict(cls, parameters, subject):
        parameters = deepcopy(parameters)
        # Check that pars is a dictionary
        if not {"pipeline", "name"} <= parameters.keys():
            raise ValueError(
                f"Some of the required parameters are missing."
                f"Found {parameters.keys()}"
            )
        if "status" not in parameters:
            parameters["status"] = "ready"
        if "event" in parameters:
            parameters.pop("event")
        pipeline = parameters.pop("pipeline")
        name = parameters.pop("name")
        if "comment" not in parameters:
            parameters["comment"] = None

        return cls(subject, name, pipeline, **parameters)

    @property
    def rundir(self):
        """
        Return the run directory for this subject analysis.
        """
        if "rundir" in self.meta:
            return resolve_path(self.meta["rundir"])
        elif "working directory" in self.subject.meta:
            value = os.path.join(self.subject.meta["working directory"], self.name)
            self.meta["rundir"] = value
            return resolve_path(self.meta["rundir"])
        else:
            return None

    @rundir.setter
    def rundir(self, value):
        """
        Set the run directory.
        """
        self.meta["rundir"] = value


class ProjectAnalysis(Analysis):
    """
    A multi-subject analysis.
    """

    meta_defaults = {"scheduler": {}, "sampler": {}}

    def __init__(self, name, pipeline, ledger=None, **kwargs):
        """ """
        super().__init__()
        self.name = name
        self.logger = logger.getChild("project analyses").getChild(f"{self.name}")
        set_logger_level(self.logger, LOGGER_LEVEL)
        self.ledger = ledger
        self.category = "project_analyses"

        self._subjects = kwargs["subjects"]

        self._events = self._subjects
        if "analyses" in kwargs.keys():
            self._analysis_spec = kwargs["analyses"]
        else:
            self._analysis_spec = {}

        # Initialize analyses list (will be populated by resolve_analyses)
        self.analyses = []

        # set up the working directory
        if "working_directory" in kwargs:
            self.work_dir = kwargs["working_directory"]
        else:
            subj_string = subjects_dirname(self._subjects)
            self.work_dir = os.path.join("working", "project-analyses", subj_string, f"{self.name}")

        if not is_dry_run():
            os.makedirs(resolve_path(self.work_dir), exist_ok=True)

        self.repository = None

        self._subject_obs = []

        # Resolve analyses from smart dependencies across subjects
        if self._analysis_spec:
            self.resolve_analyses()

        if "status" in kwargs:
            self.status_str = kwargs["status"].lower()
        else:
            self.status_str = "none"
        
        self.pipeline = pipeline  # .lower()
        if isinstance(pipeline, str):
            try:
                from asimov.pipelines import known_pipelines
                self.pipeline = known_pipelines[str(pipeline).lower()](self)
            except KeyError:
                self.logger.warning(f"The pipeline {pipeline} could not be found.")
        
        # Read 'needs' from kwargs before it gets merged into self.meta so we
        # don't accidentally mutate the class-level meta_defaults dict.
        needs_value = kwargs.pop("needs", None)
        self._needs = cast(List[Any], needs_value) if needs_value is not None else []

        if "comment" in kwargs:
            self.comment = kwargs["comment"]
        else:
            self.comment = None

        self.meta = deepcopy(self.meta_defaults)
        
        # Initialize review object for this instance
        self._reviews = Review()

        # Start by adding pipeline defaults
        if "pipelines" in self.ledger.data:
            if pipeline in self.ledger.data["pipelines"]:
                self.meta = update(
                    self.meta, deepcopy(self.ledger.data["pipelines"][pipeline])
                )

        self.meta = update(self.meta, deepcopy(kwargs))
        # Restore 'needs' into self.meta for backward compatibility with callers
        # such as asimov/cli/manage.py that read analysis.meta['needs'].
        self.meta["needs"] = self._needs
        

    def __repr__(self):
        """
        A human-friendly representation of this project analysis.

        Parameters
        ----------
        None
        """
        return f"<Project analysis for {len(self.events)} events and {len(self.analyses)} analyses>"

    @property
    def subjects(self):
        """
        Return a list of subjects for this project analysis.

        Fetching a subject reconstructs a fresh :class:`~asimov.event.Event`
        from the ledger, and doing that twice for an event which already has
        analyses can raise ``AttributeError`` deep inside the second
        reconstruction (see :attr:`dependencies`). They are therefore fetched
        once and cached in :attr:`_subject_obs`.
        """
        if len(self._subject_obs) != len(self._subjects):
            self._subject_obs = [
                self.ledger.get_event(subject)[0] for subject in self._subjects
            ]
        return self._subject_obs

    @property
    def events(self):
        return self.subjects

    def resolve_analyses(self):
        """
        Resolve analyses from smart dependencies across all subjects.

        This method evaluates the _analysis_spec (smart dependencies) against
        the analyses in each subject and populates self.analyses with matches.

        Returns
        -------
        None
        """
        if not self._analysis_spec:
            return

        requirements = self._process_dependencies(self._analysis_spec)
        self.analyses = []

        for subject in self.subjects:
            for requirement in requirements:
                if isinstance(requirement, list):
                    # This is an AND group - all conditions must match
                    and_matches = set(subject.analyses)
                    for parsed_dep in requirement:
                        # Handle both 3-tuple and 4-tuple formats
                        if len(parsed_dep) == 4:
                            attribute, match, negate, optional = parsed_dep
                        else:
                            attribute, match, negate = parsed_dep
                            optional = False
                        filtered_analyses = list(
                            filter(
                                lambda x: x.matches_filter(attribute, match, negate),
                                and_matches,
                            )
                        )
                        and_matches = set(filtered_analyses)
                    # Add all matches from this AND group
                    for analysis in and_matches:
                        if analysis not in self.analyses:
                            self.analyses.append(analysis)
                else:
                    # Single condition
                    # Handle both 3-tuple and 4-tuple formats
                    if len(requirement) == 4:
                        attribute, match, negate, optional = requirement
                    else:
                        attribute, match, negate = requirement
                        optional = False
                    filtered_analyses = list(
                        filter(
                            lambda x: x.matches_filter(attribute, match, negate),
                            subject.analyses,
                        )
                    )
                    # Add all matches from this single condition
                    for analysis in filtered_analyses:
                        if analysis not in self.analyses:
                            self.analyses.append(analysis)

    def source_analyses_ready(self):
        """
        Check whether the analyses this project analysis depends on are finished.

        This is the ``ProjectAnalysis`` counterpart of
        ``SubjectAnalysis.source_analyses_ready()``. A project analysis with no
        ``analyses:`` spec has nothing to wait for and is always ready. When a
        spec is present, the dependencies are re-resolved (they may have been
        created or approved since this object was built), and an empty match
        counts as *not* ready, so an analysis applied before its inputs exist
        is left waiting rather than being submitted and failing.

        Returns
        -------
        bool
            True if there is no ``analyses:`` spec, or if every analysis it
            resolves to has finished; False otherwise.
        """
        if not self._analysis_spec:
            return True

        self.resolve_analyses()
        if not self.analyses:
            return False

        finished_statuses = {"finished", "uploaded", "processing", "complete"}
        return all(analysis.status in finished_statuses for analysis in self.analyses)

    @property
    def is_stale(self):
        """
        Check if this project analysis is stale.

        Unlike ``SubjectAnalysis``, ``ProjectAnalysis`` can resolve its
        upstream dependencies via *either* mechanism: the smart ``analyses``
        spec into ``self.analyses``, or a plain ``needs`` filter into
        ``_needs`` (resolved by this class's own ``dependencies`` override).
        Either can be empty depending on which the blueprint uses, so
        comparing only one against ``resolved_dependencies`` would report a
        production using the other mechanism as permanently stale. Compare
        the union of both against ``resolved_dependencies`` instead.

        Returns
        -------
        bool
            True if the set of resolved analyses has changed since this
            analysis was last run, False otherwise.
        """
        if self.resolved_dependencies is None:
            return False

        current_names = {a.name for a in self.analyses}
        current_names.update(self.dependencies)
        resolved_names = set(self.resolved_dependencies)

        return current_names != resolved_names

    @classmethod
    def from_dict(cls, parameters, ledger=None):
        parameters = deepcopy(parameters)
        # Check that pars is a dictionary
        if not {"pipeline", "name"} <= parameters.keys():
            raise ValueError(
                f"Some of the required parameters are missing. "
                f"Found {parameters.keys()}"
            )
        if "status" not in parameters:
            parameters["status"] = "ready"
        if "event" in parameters:
            parameters.pop("event")
        pipeline = parameters.pop("pipeline")
        name = parameters.pop("name")
        if "comment" not in parameters:
            parameters["comment"] = None

        if "analyses" not in parameters:
            parameters["analyses"] = []

        return cls(name=name, pipeline=pipeline, ledger=ledger, **parameters)

    @property
    def dependencies(self):
        """
        Return a list of analyses which this analysis depends upon.
        
        The dependency resolution supports complex logic:
        - Top-level items in needs are OR'd together
        - Nested lists represent AND conditions (all must match)
        - Individual filters can be negated with !

        Resolving the subjects queries the ledger for each of them, which
        reconstructs a fresh :class:`~asimov.event.Event` every time. Doing
        that twice for an event that already has productions can raise
        ``AttributeError`` deep inside the second reconstruction, so once all
        subjects have been fetched here they're cached in
        :attr:`_subject_obs` and reused on subsequent accesses of this
        property, rather than querying the ledger again.

        Returns
        -------
        list
            List of analysis names that this analysis depends on
        """
        all_matches = []
        if len(self._needs) == 0:
            return []
        else:
            matches = set()
            requirements = self._process_dependencies(deepcopy(self._needs))
            analyses = []
            if len(self._subject_obs) != len(self._subjects):
                self._subject_obs = [
                    self.ledger.get_event(subject)[0] for subject in self._subjects
                ]
            for sub in self._subject_obs:
                for analysis in sub.analyses:
                    analyses.append(analysis)

            for requirement in requirements:
                if isinstance(requirement, list):
                    # This is an AND group - all conditions must match
                    and_matches = set(analyses)
                    for parsed_dep in requirement:
                        # Handle both 3-tuple and 4-tuple formats
                        if len(parsed_dep) == 4:
                            attribute, match, negate, optional = parsed_dep
                        else:
                            attribute, match, negate = parsed_dep
                            optional = False
                        filtered_analyses = list(
                            filter(
                                lambda x: x.matches_filter(attribute, match, negate),
                                and_matches,
                            )
                        )
                        and_matches = set(filtered_analyses)
                    matches = set.union(matches, and_matches)
                else:
                    # Single condition
                    # Handle both 3-tuple and 4-tuple formats
                    if len(requirement) == 4:
                        attribute, match, negate, optional = requirement
                    else:
                        attribute, match, negate = requirement
                        optional = False
                    filtered_analyses = list(
                        filter(
                            lambda x: x.matches_filter(attribute, match, negate),
                            analyses,
                        )
                    )
                    matches = set.union(matches, set(filtered_analyses))
            
            for analysis in matches:
                all_matches.append(analysis.name)

            return all_matches

    def to_dict(self, event=True):
        """
        Return this project production as a dictionary.

        Parameters
        ----------
        event : bool
           If set to True the output is designed to be included nested within an event.
           The event name is not included in the representation, and the production name is provided as a key.
        """
        dictionary = {}
        dictionary = update(dictionary, self.meta)

        dictionary["name"] = self.name
        dictionary["status"] = self.status
        if isinstance(self.pipeline, str):
            dictionary["pipeline"] = self.pipeline
        else:
            dictionary["pipeline"] = self.pipeline.name.lower()
        dictionary["comment"] = self.comment

        if self.review:
            dictionary["review"] = self.review.to_dicts()

        dictionary["needs"] = self.dependencies

        if "quality" in self.meta:
            dictionary["quality"] = self.meta["quality"]
        if "priors" in self.meta:
            dictionary["priors"] = self.meta["priors"]

        for key, value in self.meta.items():
            dictionary[key] = value

        if "repository" in self.meta:
            dictionary["repository"] = self.repository.url
        if "ledger" in dictionary:
            dictionary.pop("ledger")
        if "pipelines" in dictionary:
            dictionary.pop("pipelines")

        dictionary["subjects"] = self._subjects
        dictionary["analyses"] = self._analysis_spec

        # Remove duplicated defaults: pipeline defaults + any project-level defaults
        defaults = {}
        pipeline_obj = getattr(self, "pipeline", None)
        if (
            hasattr(self, "ledger")
            and self.ledger
            and "pipelines" in self.ledger.data
            and pipeline_obj is not None
            and hasattr(pipeline_obj, "name")
            and pipeline_obj.name.lower() in self.ledger.data["pipelines"]
        ):
            defaults = deepcopy(
                self.ledger.data["pipelines"][pipeline_obj.name.lower()]
            )

        # Project-level defaults if present
        if hasattr(self, "ledger") and self.ledger and "project" in self.ledger.data:
            defaults = update(defaults, deepcopy(self.ledger.data["project"]))

        dictionary = diff_dict(defaults, dictionary)

        return dictionary

    @property
    def rundir(self):
        """
        Returns the rundir for this project analysis
        """

        if "rundir" in self.meta:
            return resolve_path(self.meta["rundir"])
        elif self.work_dir:
            self.meta["rundir"] = self.work_dir
            return resolve_path(self.meta["rundir"])
        else:
            return None

    @rundir.setter
    def rundir(self, value):
        """
        Set the run directory.
        """
        if "rundir" not in self.meta:
            self.meta["rundir"] = value
        else:
            self.meta["rundir"] = value

    def html(self):
        """
        Generate HTML card for this project analysis.

        This method creates an HTML representation of the project analysis
        for display in the asimov HTML report. It includes status information,
        subject and analysis counts, and pipeline-specific content.

        Returns
        -------
        str
            HTML string representing this project analysis as a card.
        """
        from asimov.event import status_map

        # Status badge mapping
        status_badge = status_map.get(self.status, "secondary")

        safe_name = html.escape(self.name)
        card = f"""
<div class='project-analysis-card card event-data' id='project-{safe_name}'>
    <div class='card-header'>
        <h3 class='card-title'>{safe_name}</h3>
"""

        if self.comment:
            card += f"        <p class='text-muted'>{html.escape(self.comment)}</p>\n"

        # Status badge
        card += f"""        <span class='badge badge-{status_badge}'>{html.escape(self.status)}</span>
    </div>
    <div class='card-body'>
"""

        # Show pipeline info
        if self.pipeline:
            pipeline_name = self.pipeline.name if hasattr(self.pipeline, 'name') else str(self.pipeline)
            card += f"        <p><strong>Pipeline:</strong> {html.escape(pipeline_name)}</p>\n"

        # Show number of subjects
        if hasattr(self, '_subjects') and self._subjects:
            card += f"        <p><strong>Subjects:</strong> {len(self._subjects)}</p>\n"

        # Show number of analyses
        if hasattr(self, 'analyses') and self.analyses:
            card += f"        <p><strong>Analyses:</strong> {len(self.analyses)}</p>\n"

        # List subjects with links to event cards
        if hasattr(self, '_subjects') and self._subjects:
            card += """        <details>
            <summary>View Subjects</summary>
            <ul>
"""
            for subject in self._subjects:
                subject_name = subject.name if hasattr(subject, 'name') else str(subject)
                safe_subject_name = html.escape(subject_name)
                safe_subject_href = urllib.parse.quote(subject_name, safe="")
                card += f"                <li><a href='#card-{safe_subject_href}'>{safe_subject_name}</a></li>\n"

            card += """            </ul>
        </details>
"""

        # Pipeline-specific content (e.g., plots for CatalogPlotter)
        if self.pipeline and hasattr(self.pipeline, 'html'):
            try:
                pipeline_html = self.pipeline.html()
                card += pipeline_html
            except Exception as e:
                # Log but don't fail if pipeline HTML generation has issues
                import logging
                logger = logging.getLogger(__name__)
                logger.warning(f"Failed to generate pipeline HTML for {self.name}: {e}")

        card += """    </div>
</div>
"""

        return card


class GravitationalWaveTransient(SimpleAnalysis):
    """
    A single subject, single pipeline analysis for a gravitational wave transient.
    """

    def __init__(self, subject, name, pipeline, **kwargs):
        """
        A specific analysis on a GW transient event.

        Parameters
        ----------
        subject : `asimov.event`
            The event this analysis is running on.
        name : str
            The name of this analysis.
        status : str
            The status of this analysis.
        pipeline : str
            This analysis's pipeline.
        comment : str
            A comment on this analysis.
        """

        # Capture whether PSDs were set directly on this analysis, before
        # `SimpleAnalysis.__init__` merges the event's meta into `self.meta`
        # (`self.meta = update(self.meta, deepcopy(self.subject.meta))`) --
        # after that merge `"psds" in self.meta` is true for every analysis
        # of an event with a `psds:` block, whether or not the analysis set
        # one itself. We keep the raw kwarg value too, rather than reading
        # it back out of `self.meta`, because `update()` deep-merges nested
        # dicts: an analysis-level `psds: {H1: a}` merged onto an
        # event-level `{H1: x, L1: y}` would otherwise become
        # `{H1: a, L1: y}`, mixing PSD sources across detectors (#153).
        #
        # Note: `SimpleAnalysis.to_dict()` diffs the analysis meta against
        # the event meta and drops anything that matches, so an
        # analysis-level value that happens to be *identical* to the
        # event's is not saved separately. After a save/reload of the
        # ledger such an analysis would read back as "not set on the
        # analysis" (i.e. falling through to dependency/event resolution
        # again) even though it once was explicit. In practice this makes
        # no observable difference, since the value is the same either way,
        # so this edge case is accepted rather than worked around.
        self._psds_kwarg = deepcopy(kwargs.get("psds"))
        self._xml_psds_kwarg = deepcopy(kwargs.get("xml psds"))
        self._psds_set_on_analysis = "psds" in kwargs
        self._xml_psds_set_on_analysis = "xml psds" in kwargs

        # Problems found while resolving PSDs (e.g. more than one `needs:`
        # dependency provides them) are recorded here rather than raised,
        # since the whole ledger is reconstructed on every load and an
        # exception here would break commands that have nothing to do with
        # this analysis. `manage.py`'s build-time check turns these into a
        # hard failure before a run configuration is generated.
        self._psd_errors = {}

        super().__init__(subject, name, pipeline, **kwargs)

    def set_defaults(self):
        if "scheduler" not in self.meta:
            self.meta["scheduler"] = {}

        if "likelihood" not in self.meta:
            self.meta["likelihood"] = {}
        if "marginalization" not in self.meta["likelihood"]:
            self.meta["likelihood"]["marginalization"] = {}

        if "data" not in self.meta:
            self.meta["data"] = {}
        if "data files" not in self.meta["data"]:
            self.meta["data"]["data files"] = {}

    def migrate(self):
        self._checks()

        if "cip jobs" in self.meta:
            # TODO: Should probably raise a deprecation warning
            self.meta["sampler"]["cip jobs"] = self.meta["cip jobs"]

        if "lmax" in self.meta:
            # TODO: Should probably raise a deprecation warning
            self.meta["sampler"]["lmax"] = self.meta["lmax"]

        # Migrate maximum frequency from quality to likelihood
        if "quality" in self.meta and "maximum frequency" in self.meta["quality"]:
            self.logger.warning(
                "Found 'maximum frequency' in the 'quality' section; "
                "this is deprecated. Please move it to the 'likelihood' section. "
                "It has been automatically migrated for this run."
            )
            if "maximum frequency" not in self.meta["likelihood"]:
                self.meta["likelihood"]["maximum frequency"] = self.meta["quality"]["maximum frequency"]

        # Migrate minimum frequency from quality to likelihood
        if "quality" in self.meta and "minimum frequency" in self.meta["quality"]:
            self.logger.warning(
                "Found 'minimum frequency' in the 'quality' section; "
                "this is deprecated. Please move it to the 'likelihood' section. "
                "It has been automatically migrated for this run."
            )
            if "minimum frequency" not in self.meta["likelihood"]:
                self.meta["likelihood"]["minimum frequency"] = self.meta["quality"]["minimum frequency"]

        # Calculate maximum frequency from sample rate if not provided
        self._derived_maximum_frequency = None
        if "sample rate" in self.meta["likelihood"] and "interferometers" in self.meta:
            if "maximum frequency" not in self.meta["likelihood"]:
                derived = _maximum_frequency_from_sample_rate(self.meta)
                self.meta["likelihood"]["maximum frequency"] = derived
                self._derived_maximum_frequency = dict(derived)

        if ("quality" in self.meta) and ("event time" in self.meta):
            if ("segment start" not in self.meta["quality"]) and (
                "segment length" in self.meta["data"]
            ):
                self.meta["likelihood"]["segment start"] = (
                    self.meta["event time"] - self.meta["data"]["segment length"] + 2
                )
                # self.event.meta['likelihood']['segment start'] = self.meta['data']['segment start']

        # Update waveform data
        if "waveform" not in self.meta:
            self.logger.info("Didn't find waveform information in the metadata")
            self.meta["waveform"] = {}
        if "approximant" in self.meta:
            self.logger.warning(
                "Found deprecated approximant information, "
                "moving to waveform area of ledger"
            )
            approximant = self.meta.pop("approximant")
            # An explicit waveform setting wins over the deprecated key, which
            # may have been inherited from the event.
            self.meta["waveform"].setdefault("approximant", approximant)
        if "reference frequency" in self.meta["likelihood"]:
            self.logger.warning(
                "Found deprecated ref freq information, "
                "moving to waveform area of ledger"
            )
            ref_freq = self.meta["likelihood"].pop("reference frequency")
            # An explicit waveform setting wins over the deprecated key. This
            # matters after ``apply --update``: the event-level value is
            # inherited by every analysis on each load, and must not overwrite
            # the value an existing analysis already migrated (and froze).
            self.meta["waveform"].setdefault("reference frequency", ref_freq)
        priors = self.meta.get("priors") or {}
        if (
            "amplitude order" in priors
            and "pn amplitude order" not in self.meta["waveform"]
        ):
            self.logger.warning(
                "Found 'amplitude order' in the 'priors' section; this is "
                "deprecated. Please move it to 'waveform: pn amplitude order'. "
                "It has been automatically migrated for this run."
            )
            # Copied rather than moved: it stays where the ledger has it.
            self.meta["waveform"]["pn amplitude order"] = priors["amplitude order"]

    def after_build(self):
        # Gather the PSDs for the job
        self.psds = self._collect_psds()
        self.xml_psds = self._collect_psds(format="xml")

    @classmethod
    def from_dict(cls, parameters, subject=None, ledger=None):
        """
        Build the analysis which a document describes.

        This is what :data:`asimov.event.Production` is, and what everything which
        builds an analysis calls, so it chooses the analysis type (see
        :mod:`asimov.analysis_types`): called on this class, it builds an analysis of
        whatever type the document asks for, which is a gravitational-wave one
        unless it says (or its pipeline says) otherwise. Called on any other class
        it builds that class.

        Raises
        ------
        asimov.analysis_types.AnalysisTypeError
            If the type which the document asks for is not installed.
        """
        if cls is GravitationalWaveTransient:
            from asimov.analysis_types import analysis_class_for

            target = analysis_class_for(parameters)
            if target is not cls:
                return target.from_dict(parameters, subject=subject, ledger=ledger)
        return super().from_dict(parameters, subject=subject, ledger=ledger)

    def _checks(self):
        """
        Carry-out a number of data consistency checks on the information from the ledger.
        """
        # Check that the upper frequency is included, otherwise calculate it
        if self.quality:
            if ("high-frequency" not in self.quality) and (
                "sample-rate" in self.quality
            ):
                # Account for the PSD roll-off with the 0.875 factor
                self.meta["quality"]["high-frequency"] = int(
                    0.875 * self.meta["quality"]["sample-rate"] / 2
                )
            elif ("high-frequency" in self.quality) and ("sample-rate" in self.quality):
                if self.meta["quality"]["high-frequency"] != int(
                    0.875 * self.meta["quality"]["sample-rate"] / 2
                ):
                    self.logger.warn(
                        "The upper-cutoff frequency is not equal to 0.875 times the Nyquist frequency."
                    )

    @property
    def quality(self):
        if "quality" in self.meta:
            return self.meta["quality"]
        else:
            return None

    @property
    def reference_frame(self):
        """
        Calculate the appropriate reference frame.
        """
        ifos = self.meta["interferometers"]
        if len(ifos) == 1:
            return ifos[0]
        else:
            return "".join(ifos[:2])

    def get_timefile(self):
        """
        Find this event's time file.

        Returns
        -------
        str
           The location of the time file.
        """
        return self.event.repository.find_timefile(self.category)

    def get_coincfile(self):
        """
        Find this event's coinc.xml file.

        Returns
        -------
        str
           The location of the time file.
        """
        try:
            coinc = self.event.repository.find_coincfile(self.category)
            return coinc
        except FileNotFoundError:
            self.event.get_gracedb(
                "coinc.xml",
                os.path.join(
                    self.event.repository.directory, self.category, "coinc.xml"
                ),
            )
            coinc = self.event.repository.find_coincfile(self.category)
            return coinc

    def get_configuration(self):
        """
        Get the configuration file contents for this event.
        """
        if "ini" in self.meta:
            ini_loc = self.meta["ini"]
            if isinstance(ini_loc, str):
                ini_loc = resolve_path(ini_loc)
        else:
            # We'll need to search the repository for it.
            try:
                repository = self.subject.repository
                ini_loc = repository.find_prods(self.name, self.category)[0]
                if not os.path.exists(ini_loc):
                    # It may only exist upstream: pull and look again.
                    ini_loc = repository.find_prods(
                        self.name, self.category, update=True
                    )[0]
                if not os.path.exists(ini_loc):
                    raise ValueError("Could not open the ini file.")
            except IndexError:
                raise ValueError("Could not open the ini file.")
        try:
            ini = RunConfiguration(ini_loc)
        except ValueError:
            raise ValueError("Could not open the ini file")
        except configparser.MissingSectionHeaderError:
            raise ValueError("This isn't a valid ini file")

        return ini

    def _check_compatible(self, previous_analysis):
        """
        Placeholder compatibility check between analyses.
        Extend when additional metadata comparisons are needed.
        """
        return True

    def _normalise_psds(self, psds, keyword):
        """
        Normalise a PSD mapping into the detector-keyed form the ledger
        vocabulary documents (``psds``/``xml psds`` in ``vocabulary.yaml``).

        Some older event blueprints key PSDs by sample rate first, e.g.
        ``psds: {1024: {H1: ..., L1: ...}}`` (see
        ``tests/integration/GW190426190642.yaml``), instead of directly by
        detector. When every key of the mapping looks like a sample rate
        (an ``int``, or a string of digits) and every value is itself a
        mapping, this picks out the entry for this analysis's configured
        ``likelihood: sample rate``, rather than passing the whole,
        sample-rate-keyed dict on as if it were detector-keyed.

        Parameters
        ----------
        psds : dict
            The raw PSD mapping, as found on the analysis or event.
        keyword : str
            ``"psds"`` or ``"xml psds"``, used only for log messages.

        Returns
        -------
        dict
            The detector-keyed PSD mapping, or ``{}`` if ``psds`` was
            sample-rate-keyed but no entry matched.
        """
        if not isinstance(psds, dict) or not psds:
            return psds or {}

        def _looks_like_rate(key):
            return isinstance(key, int) or (isinstance(key, str) and key.isdigit())

        if not (
            all(_looks_like_rate(key) for key in psds)
            and all(isinstance(value, dict) for value in psds.values())
        ):
            # Already detector-keyed.
            return psds

        sample_rate = self.meta.get("likelihood", {}).get("sample rate")
        if sample_rate is None:
            self.logger.warning(
                f"'{keyword}' for {self.name} looks like it's keyed by sample "
                "rate, but this analysis has no 'likelihood: sample rate' "
                "set, so the correct entry can't be picked; ignoring these PSDs."
            )
            return {}

        # Try both the int and str forms of the sample rate, since the
        # blueprint may have written either as the mapping's keys.
        candidates = [sample_rate, str(sample_rate)]
        try:
            candidates.append(int(sample_rate))
        except (TypeError, ValueError):
            pass

        for candidate in candidates:
            if candidate in psds:
                return deepcopy(psds[candidate])

        self.logger.warning(
            f"None of the sample-rate-keyed entries in '{keyword}' for "
            f"{self.name} match its sample rate ({sample_rate}); "
            "ignoring these PSDs."
        )
        return {}

    def _collect_psds(self, format="ascii"):
        """
        Collect the required PSDs for this production.

        The precedence, highest first, is:

        1. ``psds``/``xml psds`` set on this analysis itself.
        2. PSDs from a ``needs:`` dependency's ``pipeline.collect_assets()``.
        3. ``psds``/``xml psds`` set at the event level.

        If a ``needs:`` dependency is expected to provide PSDs (its pipeline
        declares ``psd``/``psds`` in ``available_outputs``, or its assets
        include a ``psds``/``xml psds`` key), the event-level block is never
        used: if the dependency hasn't produced any PSDs yet, that is
        recorded as a problem instead.

        If more than one dependency provides PSDs of the requested format,
        this is ambiguous -- silently picking one (as used to happen,
        because ``self.dependencies`` iterated a set in a non-deterministic
        order) could give different results between runs. Rather than
        raising here -- the whole ledger is rebuilt on every load, so an
        exception in ``__init__`` would break unrelated commands -- the
        problem is recorded on ``self._psd_errors`` (keyed by format) and
        ``{}`` is returned;
        ``asimov.cli.manage.check_psds_available`` turns this into a hard
        error at build time.
        """
        if format == "ascii":
            keyword = "psds"
            set_on_analysis = self._psds_set_on_analysis
            analysis_value = self._psds_kwarg
        elif format == "xml":
            keyword = "xml psds"
            set_on_analysis = self._xml_psds_set_on_analysis
            analysis_value = self._xml_psds_kwarg
        else:
            raise ValueError(f"This PSD format ({format}) is not recognised.")

        # Start from a clean slate for this format: `_collect_psds` is
        # called more than once during construction.
        self._psd_errors.pop(keyword, None)

        if set_on_analysis:
            # The analysis's own value wins outright, and replaces any
            # event-level block entirely rather than being merged with it
            # (see the comment in __init__ about update()'s deep merge).
            psds = self._normalise_psds(analysis_value, keyword)
        else:
            psds = {}
            # Dependencies which are expected to supply PSDs, as
            # (name, assets) pairs, in the (sorted) order of `dependencies`.
            psd_sources = []
            # Read once: resolving ``needs`` is not free. Keyed by the name
            # this analysis refers to each one by (``subject/name`` for one
            # in another subject), in name order.
            productions = {
                self._qualified_name(dependency): dependency
                for dependency in self.dependency_objects
            }
            if productions:
                for previous_job, dependency in productions.items():
                    if str(dependency.status).lower() == "skipped":
                        continue  # it failed for good: whatever it left is not an output
                    try:
                        assets = dependency.pipeline.collect_assets() or {}
                    except Exception as e:
                        self.logger.warning(
                            f"Could not collect assets from dependency "
                            f"'{previous_job}' while looking for {keyword}: {e}",
                            exc_info=True,
                        )
                        assets = {}
                    declared = (
                        getattr(dependency.pipeline.__class__, "available_outputs", None)
                        or []
                    )
                    if (
                        "psd" in declared
                        or "psds" in declared
                        or "psds" in assets
                        or "xml psds" in assets
                    ):
                        psd_sources.append((previous_job, assets))

            providers = []
            for name, assets in psd_sources:
                if assets.get(keyword):
                    dependency = productions[name]
                    if self._check_compatible(dependency):
                        providers.append((name, assets[keyword]))
                    else:
                        self.logger.info(
                            f"The PSDs from {name} are not compatible with this job."
                        )

            # Dependencies expected to provide PSDs which haven't produced
            # any yet, in either format (e.g. they're still running).
            pending = [
                name
                for name, assets in psd_sources
                if not (assets.get("psds") or assets.get("xml psds"))
            ]

            if len(providers) > 1:
                candidate_names = ", ".join(name for name, _ in providers)
                # Logged at debug level: the ledger rebuilds every analysis
                # on each load, and `check_psds_available` reports this as
                # an error at build time, which is when it matters.
                self.logger.debug(
                    f"Analysis '{self.name}' has more than one 'needs:' "
                    f"dependency providing {keyword}: {candidate_names}. "
                    "Refusing to guess which one to use; narrow the "
                    "'needs:' list, or set the PSDs explicitly on this "
                    "analysis."
                )
                self._psd_errors[keyword] = (
                    f"ambiguous {keyword}: dependencies {candidate_names} "
                    "all provide them"
                )
            elif len(providers) == 1:
                psds = providers[0][1]
            elif pending:
                # A dependency which should supply this analysis's PSDs
                # hasn't done so yet. Don't fall back to the event-level
                # PSDs: that would quietly build the run with a different
                # noise curve from the one the `needs:` asked for.
                self._psd_errors[keyword] = (
                    f"dependency {', '.join(pending)} has not produced "
                    "any PSDs yet (has it finished running?)"
                )
            elif psd_sources:
                # The PSD dependency has finished but only provides the
                # other format (e.g. BayesWave without an XML converter
                # installed). The dependency remains the source of this
                # analysis's PSDs, so leave this format empty rather than
                # mixing in the event-level block.
                pass
            elif keyword in self.subject.meta:
                # No dependency supplies PSDs; fall back to the event-level
                # block.
                psds = self._normalise_psds(self.subject.meta[keyword], keyword)

        for ifo, psd in psds.items():
            self.logger.debug(f"PSD-{ifo}: {psd}")

        return psds
