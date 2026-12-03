"""
Trigger handling code.
"""

import html
from copy import deepcopy
import os
import subprocess
import sys
import warnings

import networkx as nx
import yaml

if sys.version_info < (3, 10):
    from importlib_metadata import entry_points
else:
    from importlib.metadata import entry_points

from asimov import config, logger, LOGGER_LEVEL, set_logger_level
from asimov.context import resolve_path
from asimov.preview import is_dry_run
from asimov.analysis import SubjectAnalysis, GravitationalWaveTransient
from asimov.analysis_types import AnalysisTypeError
from asimov.pipelines import PipelineNotInstalled

from .git import EventRepo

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


class DescriptionException(Exception):
    """Exception for event description problems."""

    def __init__(self, message, production=None):
        super(DescriptionException, self).__init__(message)
        self.message = message
        self.production = production

    def __repr__(self):
        text = f"""
An error was detected with the YAML markup in this issue.
Please fix the error and then remove the `yaml-error` label from this issue.
<p>
  <details>
     <summary>Click for details of the error</summary>
     <p><b>Production</b>: {self.production}</p>
     <p>{self.message}</p>
  </details>
</p>

- [ ] Resolved
"""
        return text


_reported_unloaded = set()


def report_unloaded(log, subject, name, error):
    """
    Say that an analysis in the ledger couldn't be loaded.

    The analysis is left out of everything asimov does, so the first report of
    each in a process is an error, which is shown on the terminal.
    """
    key = (resolve_path("."), subject, name)
    report = log.warning if key in _reported_unloaded else log.error
    _reported_unloaded.add(key)
    report(
        "Skipped loading production %r for event %r: %s "
        "It is still in the ledger, but won't be monitored, built or submitted "
        "until this is fixed.",
        name, subject, error,
    )


class Event:
    """
    A specific gravitational wave event or trigger.

    This is the default type of a subject. A subject of another type (see
    :mod:`asimov.subject_types`) is a subclass, chosen by ``type:`` when the
    subject is built, whichever way it is built.
    """

    #: What subjects of this type are called, in the report and the build commands,
    #: or None to say what asimov always has ("subjects", and "events"). A type sets
    #: it (``subject_noun = "component"``); ``subject_noun_plural`` if adding "s"
    #: is not the plural.
    subject_noun = None
    subject_noun_plural = None

    def __new__(cls, *args, **kwargs):
        if cls is Event and "type" in kwargs:
            from asimov.subject_types import class_for

            return super().__new__(class_for(kwargs))
        return super().__new__(cls)

    def __init__(self, name, repository=None, update=False, **kwargs):
        """
        Parameters
        ----------
        update : bool
           Flag to determine if the event repo should be updated
           when it is loaded. Defaults to False.
        """
        self.name = name

        self.logger = logger.getChild("event").getChild(f"{self.name}")
        set_logger_level(self.logger, LOGGER_LEVEL)

        # pathlib.Path(os.path.join(config.get("logging", "location"), name)).mkdir(
        #    parents=True, exist_ok=True
        # )
        # logfile = os.path.join(config.get("logging", "location"), name, "asimov.log")

        # fh = logging.FileHandler(logfile)
        # formatter = logging.Formatter("%(asctime)s - %(message)s", "%Y-%m-%d %H:%M:%S")
        # fh.setFormatter(formatter)
        # self.logger.addHandler(fh)

        if "working_directory" in kwargs:
            self.work_dir = kwargs["working_directory"]
        else:
            self.work_dir = os.path.join(
                config.get("general", "rundir_default"), self.name
            )
        if not is_dry_run():
            os.makedirs(resolve_path(self.work_dir), exist_ok=True)

        if "ledger" in kwargs:
            if kwargs["ledger"]:
                self.ledger = kwargs["ledger"]
        else:
            self.ledger = None

        if "ledger" in kwargs:
            self.ledger = kwargs["ledger"]
        else:
            self.ledger = None

        if repository:
            if "git@" in repository or "https://" in repository:
                self.repository = EventRepo.from_url(
                    repository, self.name, directory=None, update=update
                )
            else:
                self.repository = EventRepo(repository)
        elif not repository:
            # If the repository isn't set you'll need to make one
            location = config.get("general", "git_default")
            location = os.path.join(location, self.name)
            self.repository = EventRepo.create(location)

        else:
            self.repository = repository

        if "psds" in kwargs:
            self.psds = kwargs["psds"]
        else:
            self.psds = {}

        self.meta = kwargs
        self.meta.pop('ledger', None)

        self.productions = []
        # Analyses which are in the ledger but couldn't be built, by name. Where
        # saving this subject would rewrite them, what the ledger held is kept.
        self.unloaded = {}
        self.graph = nx.DiGraph()

        if "productions" in kwargs:
            for production in kwargs["productions"]:
                # Normalise stored production structures. They may arrive either as
                # {name: {..metadata..}} (preferred) or a flat dict. Ensure the
                # inner dict carries the production name so downstream factories
                # have the required fields.
                if isinstance(production, dict) and len(production) == 1:
                    prod_name, prod_meta = next(iter(production.items()))
                    if prod_meta is None:
                        prod_meta = {}
                    if "name" not in prod_meta:
                        prod_meta["name"] = prod_name
                elif isinstance(production, dict):
                    prod_meta = dict(production)
                else:
                    # Unknown structure; skip
                    continue

                if ("analyses" in prod_meta) or ("productions" in prod_meta):
                    self.add_production(
                        SubjectAnalysis.from_dict(prod_meta, subject=self)
                    )
                else:
                    stored = deepcopy(prod_meta)
                    try:
                        built = Production.from_dict(
                            prod_meta, subject=self, ledger=self.ledger
                        )
                    except (PipelineNotInstalled, AnalysisTypeError) as error:
                        # A plugin is missing: leave this analysis out (as the database
                        # ledger does), rather than make the whole subject unreadable.
                        name = stored.get("name")
                        self.unloaded[name] = {name: stored}
                        report_unloaded(logger, self.name, name, error)
                        continue
                    self.add_production(built)
        # After all productions are added, update the graph to build dependency edges
        # This ensures dependencies can be resolved regardless of order in the ledger
        self.update_graph()
        self._check_required()

        if (
            ("interferometers" in self.meta)
            and ("calibration" in self.meta)
            and ("data" in self.meta)
        ):
            try:
                self._check_calibration()
            except DescriptionException:
                pass

    @property
    def analyses(self):
        return self.productions

    def __eq__(self, other):
        if isinstance(other, Event):
            if other.name == self.name:
                return True
            else:
                return False
        else:
            return False

    def __hash__(self):
        # Defining __eq__ without __hash__ makes instances unhashable in
        # Python, which broke silently until something tried to put an
        # Event in a set or use one as a dict key. Two Event objects
        # representing the same underlying event (e.g. reconstructed
        # independently from the ledger) should hash the same way they
        # already compare equal.
        return hash(self.name)

    def update_data(self):
        if self.ledger:
            self.ledger.update_event(self)
        pass

    def _check_required(self):
        """
        Find all of the required metadata is provided.
        """
        return True

    def _check_calibration(self):
        """
        Find the calibration envelope locations.
        """

        if "calibration" not in self.meta["data"]:
            self.logger.warning("There are no calibration envelopes for this event.")

        elif ("calibration" in self.meta["data"]) and (
            set(self.meta["interferometers"]).issubset(
                set(self.meta["data"]["calibration"].keys())
            )
        ):
            pass

        else:
            self.logger.warning(
                f"""Some of the calibration envelopes are missing from this event. """
                f"""{set(self.meta['interferometers']) - set(self.meta['data']['calibration'].keys())} are absent."""
            )

    def _check_psds(self):
        """
        Find the psd locations.
        """
        if ("calibration" in self.meta) and (
            set(self.meta["interferometers"]) == set(self.psds.keys())
        ):
            pass
        else:
            raise DescriptionException(
                "Some of the required psds are missing from this issue. "
                f"{set(self.meta['interferometers']) - set(self.meta['calibration'].keys())}"
            )

    @property
    def webdir(self):
        """
        Get the web directory for this event.
        """
        if "webdir" in self.meta:
            return self.meta["webdir"]
        else:
            return None

    _name_index = None

    def analysis_by_name(self, name):
        """
        Return the analysis of this event with a given name, or None.

        Names are unique within an event, so this is a dictionary lookup
        rather than a scan of every analysis. The dictionary is built when it
        is first needed and rebuilt if the number of analyses has changed
        since, so it follows :meth:`add_production`, :meth:`remove_production`
        and any other change to the list which alters its length.
        """
        index = self._name_index
        if index is None or index[0] != len(self.productions):
            index = (
                len(self.productions),
                {production.name: production for production in self.productions},
            )
            self._name_index = index
        return index[1].get(name)

    def subject_names(self):
        """
        The names of every subject of the project, this one included.

        Used to resolve a ``subject:`` filter in ``needs:`` which can match
        any subject; only the names are read, not the subjects.
        """
        names = getattr(self.ledger, "subject_names", None)
        return sorted(set(names() if names else []) | {self.name})

    _siblings = None

    #: Subjects which are being loaded to resolve a ``subject/name`` entry of
    #: ``needs:``. Loading one builds its analyses, which can read their own
    #: ``needs:``, so two subjects which need each other would otherwise load
    #: each other without end. A subject on this list resolves to nothing
    #: until the next pass, by which time it has been loaded.
    _loading = set()

    def sibling(self, name):
        """
        Return another subject of the same project, or None.

        This is for resolving a ``subject/name`` entry of ``needs:`` (#231).
        The subject is read from the ledger the first time it is asked for and
        kept until :meth:`update_graph` next runs, so a pass sees every
        analysis of it as it was at the start of the pass, and looks it up
        once however many analyses refer to it.

        Returns None if there is no ledger, no such subject, or the subject is
        this one (a ``subject/name`` entry naming its own subject is
        resolved against this subject's own analyses, not a second copy).
        """
        if name == self.name or self.ledger is None:
            return None
        if self._siblings is None:
            self._siblings = {}
        if name in self._siblings:
            return self._siblings[name]
        if name in Event._loading:
            return None
        added = {self.name, name} - Event._loading
        Event._loading |= added
        try:
            found = self.ledger.get_event(name)
            sibling = found[0] if isinstance(found, list) and found else None
        except (KeyError, ValueError):
            sibling = None
        finally:
            Event._loading -= added
        self._siblings[name] = sibling
        return sibling

    def remove_production(self, production):
        """
        Remove a production from this event.
        """
        self.productions.remove(production)
        self.graph.remove_node(production) if production in self.graph else None
        self._name_index = None

    def add_production(self, production):
        """
        Add an additional production to this event.
        """
        if production.name in [production_o.name for production_o in self.productions]:
            raise ValueError(
                f"A production with this name already exists for {self.name}. New productions must have unique names."
            )

        if production.name in self.unloaded:
            raise ValueError(
                f"A production with this name already exists for {self.name}, "
                "although it couldn't be loaded."
            )

        self.productions.append(production)
        self._name_index = None
        self.graph.add_node(production)

        # Note: Dependencies are resolved dynamically when accessed, so we don't
        # build edges here. Instead, call update_graph() after all productions
        # are added to ensure the graph reflects current dependencies.
        # This fixes the issue where dependencies appearing later in the ledger
        # couldn't be found during initial loading.
    
    def update_graph(self):
        """
        Rebuild the dependency graph based on current production dependencies.

        This is necessary because dependency queries (e.g., property-based filters)
        are evaluated dynamically and may change as productions are added or modified.
        Call this method before using the graph to ensure edges reflect current state.
        """
        # Clear all edges but keep nodes
        self.graph.clear_edges()

        # Other subjects are read again at the start of each pass.
        self._siblings = None

        # Rebuild edges based on current dependencies
        analysis_dict = {production.name: production for production in self.productions}

        for production in self.productions:
            if production.dependencies:
                for dependency_name in production.dependencies:
                    if dependency_name == production.name:
                        continue
                    if dependency_name in analysis_dict:
                        self.graph.add_edge(analysis_dict[dependency_name], production)

        # Re-resolve SubjectAnalysis dependencies now that all productions are loaded
        # This ensures smart dependencies work correctly regardless of production order
        from asimov.analysis import SubjectAnalysis
        for production in self.productions:
            if isinstance(production, SubjectAnalysis):
                production.resolve_analyses()
                # Note: We don't add graph edges for SubjectAnalysis to avoid disrupting
                # the topological layout. Instead, they'll be manually placed in the last
                # layer during HTML generation (see html() method below)

    def __repr__(self):
        return f"<Event {self.name}>"

    @classmethod
    def from_dict(cls, data, update=False, ledger=None):
        """
        Convert a dictionary representation of the event object to an Event object.
        """
        event = cls(**data, update=update, ledger=ledger)
        if ledger:
            ledger.add_event(event)
        return event

    @classmethod
    def from_yaml(cls, data, update=False, repo=True, ledger=None):
        """
                Parse YAML to generate this event.

        |        Parameters
                ----------
                data : str
                   YAML-formatted event specification.
                update : bool
                   Flag to determine if the repository is updated when loaded.
                   Defaults to False.
                ledger : `asimov.ledger.Ledger`
                   An asimov ledger which the event should be included in.

                Returns
                -------
                Event
                   An event.
        """
        data = yaml.safe_load(data)
        if "kind" in data:
            data.pop("kind")
        if (
            not {
                "name",
            }
            <= data.keys()
        ):
            raise DescriptionException(
                "Some of the required parameters are missing from this issue."
            )

        if "productions" in data:
            if isinstance(data["productions"], type(None)):
                data["productions"] = []

        if "working directory" not in data:
            data["working directory"] = os.path.join(
                config.get("general", "rundir_default"), data["name"]
            )

        if not repo and "repository" in data:
            data.pop("repository")
        event = cls.from_dict(data, update=update, ledger=ledger)

        if "productions" in data:
            if isinstance(data["productions"], type(None)):
                data["productions"] = []
        else:
            data["productions"] = []

        if "working directory" not in data:
            data["working directory"] = os.path.join(
                config.get("general", "rundir_default"), data["name"]
            )

        if not repo and "repository" in data:
            data.pop("repository")
        event = cls.from_dict(data, update=update, ledger=ledger)

        return event

    def get_gracedb(self, gfile, destination):
        """
        Get a file from Gracedb, and store it in the event repository.

        .. deprecated:: 0.8
           This method will be removed from :class:`Event` in asimov 0.9.
           GraceDB support now lives in the optional ``asimov-gracedb``
           plugin; call its ``asimov.hooks.filesource`` hook directly once
           this method is removed.

        Parameters
        ----------
        gfile : str
           The name of the gracedb file, e.g. `coinc.xml`.
        destination : str
           The location in the repository for this file.
        """
        warnings.warn(
            "Event.get_gracedb() will be removed from asimov core in 0.9; "
            "it now delegates to the asimov-gracedb plugin's filesource hook.",
            DeprecationWarning,
            stacklevel=2,
        )

        if "preferred event" in self.meta.get("ligo", {}):
            gid = self.meta["ligo"]["preferred event"]
        else:
            raise ValueError("No preferred event GID is included in this event's metadata.")

        discovered = entry_points(group="asimov.hooks.filesource")
        for hook in discovered:
            if hook.name == "gracedb":
                client = hook.load()(config)
                break
        else:
            raise RuntimeError(
                "GraceDB support requires the asimov-gracedb plugin. "
                "Install it with `pip install asimov-gracedb`."
            )

        try:
            content = client.fetch(gid, gfile)

            download = os.path.join(resolve_path(self.work_dir), "download.file")
            with open(download, "wb") as dest_file:
                dest_file.write(content)

            if "xml" in gfile:
                # Convert to the new xml format
                command = ["ligolw_no_ilwdchar", download]
                pipe = subprocess.Popen(
                    command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
                )
                out, err = pipe.communicate()

            self.repository.add_file(
                download,
                destination,
                commit_message=f"Downloaded {gfile} from GraceDB",
            )
            self.logger.info(f"Fetched {gfile} from GraceDB")
        except Exception as e:
            self.logger.error(
                f"Unable to fetch {gfile} from GraceDB. {e}"
            )
            raise

    @property
    def labels(self):
        """
        The labels on this subject, by name (a copy: change them with
        :func:`asimov.actions.add_label` and :func:`asimov.actions.remove_label`).

        These aren't inherited by the subject's analyses, which have their own
        labels in ``analysis.meta["labels"]``. An analysis reads its subject's
        with ``analysis.subject.labels``.
        """
        labels = self.meta.get("labels")
        return deepcopy(labels) if isinstance(labels, dict) else {}

    @property
    def manual_labels(self):
        """The names of the labels which were set by hand, and so stay put."""
        manual = self.meta.get("manual labels")
        return list(manual) if isinstance(manual, list) else []

    def to_dict(self, productions=True):
        data = {}
        data["name"] = self.name

        if self.repository.url:
            data["repository"] = self.repository.url
        else:
            data["repository"] = self.repository.directory

        for key, value in self.meta.items():
            data[key] = value
        # try:
        #    data['repository'] = self.repository.url
        # except AttributeError:
        #    pass
        if productions:
            data["productions"] = []
            for production in self.productions:
                # Store production metadata keyed by its name so it can be
                # reconstructed losslessly when reloading the ledger.
                data["productions"].append({production.name: production.to_dict(event=False)})
            # Leaving out those which couldn't be loaded would delete them.
            data["productions"].extend(
                deepcopy(stored) for stored in self.unloaded.values() if stored
            )

        data["working directory"] = self.work_dir
        if "ledger" in data:
            data.pop("ledger")
        if "pipelines" in data:
            data.pop("pipelines")
        return data

    def to_yaml(self):
        """Serialise this object as yaml"""
        data = self.to_dict()
        return yaml.dump(data, default_flow_style=False)

    def draw_dag(self):
        """
        Draw the dependency graph for this event.
        """
        return nx.draw(self.graph, labelled=True)

    def get_all_latest(self):
        """
        Get all of the jobs which are not blocked by an unfinished job
        further back in their history.

        Returns
        -------
        set
            A set of independent jobs which are not finished execution.
        """
        # Update graph to reflect current dependencies
        self.update_graph()
        
        unfinished = self.graph.subgraph(
            [
                production
                for production in self.productions
                if (production.finished is False and production.status not in {"wait", "skipped"})
            ]
        )

        # An analysis is waiting on nothing if no unfinished analysis feeds into
        # it. Read that off the graph directly: copying it with ``reverse()``
        # for every analysis made this quadratic in the size of the subject.
        ends = []
        for production in unfinished.nodes():
            if (
                "needs settings" not in production.meta
                or production.meta["needs settings"] == "default"
            ):
                if (
                    unfinished.in_degree(production) == 0
                    and production.finished is False
                ):
                    ends.append(production)
            elif "needs settings" in production.meta:
                interested_pipelines = 0

                if (
                    "minimum" in production.meta["needs settings"]
                    and production.meta["needs settings"]["condition"]
                    == "is_interesting"
                ):
                    for prod in unfinished.nodes():
                        if (
                            prod.pipeline.name != production.pipeline.name
                            and prod.pipeline.name in production._needs
                        ):
                            if prod.meta["interest status"] is True:
                                interested_pipelines += 1

                    if (
                        interested_pipelines
                        >= production.meta["needs settings"]["minimum"]
                    ):
                        ends.append(production)

        # The graph is of this subject only, so an analysis which needs one in
        # another subject (``needs: [subject/name]``) is held back here.
        ends = [
            end for end in ends if not getattr(end, "foreign_dependencies_unfinished", None)
        ]

        # (One which failed is not started again until its delay is over: see asimov.retry.)
        from asimov import retry

        ready_values = {
            end for end in ends if end.status.lower() == "ready" and not retry.deferred(end)
        }

        return set(ready_values)  # only want to return one version of each production!

    #: The most analyses of other subjects one analysis shows in this subject's graph,
    #: beyond which they are shown as a single node.
    FOREIGN_NODES_PER_ANALYSIS = 10

    def foreign_dependencies(self):
        """
        The analyses of other subjects which the analyses of this one need.

        Only what this subject's analyses reach is read, so this does not cost
        the size of the project (and what depends on this subject from
        elsewhere is not found, because that would).

        Returns
        -------
        list of (Analysis, list of Analysis)
            Each analysis of this subject which needs analyses of other
            subjects, with those, in name order.
        """
        from asimov.analysis import Analysis

        found = []
        for node in self.graph.nodes():
            if not getattr(node, "_needs", None):
                continue
            try:
                dependencies = [
                    dependency
                    for dependency in node.dependency_objects
                    if isinstance(dependency, Analysis)
                    and getattr(getattr(dependency, "event", None), "name", self.name)
                    != self.name
                ]
            except Exception:
                continue
            if dependencies:
                found.append((node, dependencies))
        return found

    def build_report(self):
        for production in self.productions:
            production.build_report()

    def html(self):
        # Helper function to get review info from a node
        def get_review_info(node):
            """Extract review status and message from a node."""
            review_status = 'none'
            review_message = ''
            if hasattr(node, 'review') and len(node.review) > 0:
                # Get the latest review message (Review class implements __getitem__)
                latest_review = node.review[-1]
                if latest_review:
                    review_status = latest_review.status.lower() if latest_review.status else 'none'
                    review_message = latest_review.message if latest_review.message else ''
            return review_status, review_message
        
        def get_profiling_attrs(node):
            """Extract profiling data attributes from a node's meta."""
            profiling = {}
            if hasattr(node, 'meta') and isinstance(node.meta, dict):
                profiling = node.meta.get('profiling', {}) or {}
            esc = lambda v: html.escape(str(v), quote=True)
            runtime = esc(profiling.get('runtime', ''))
            cpus = esc(profiling.get('cpus', ''))
            gpus = esc(profiling.get('gpus', ''))
            end = esc(profiling.get('end', ''))
            return (
                f'data-profiling-runtime="{runtime}" '
                f'data-profiling-cpus="{cpus}" '
                f'data-profiling-gpus="{gpus}" '
                f'data-profiling-end="{end}"'
            )


        card = f"""
        <div class="card event-data" id="card-{self.name}" data-event-name="{self.name}">
        <div class="card-body">
        <h3 class="card-title event-toggle">{self.name}</h3>
        """

        # Add event metadata if available
        if hasattr(self, 'meta') and self.meta:
            if "gps" in self.meta:
                card += f"""<p class="text-muted">GPS Time: {self.meta['gps']}</p>"""
            if "interferometers" in self.meta:
                ifos = ", ".join(self.meta["interferometers"]) if isinstance(self.meta["interferometers"], list) else self.meta["interferometers"]
                card += f"""<p class="text-muted">Interferometers: {ifos}</p>"""

        # Generate graph-based workflow visualization (Mermaid + ELK)
        if hasattr(self, 'graph') and self.graph and len(self.graph.nodes()) > 0:
            self.update_graph()

            import re
            import json as _json

            _REVIEW_PREFIX = {'approved': '✓ ', 'rejected': '✗ ', 'deprecated': '⊘ '}

            def _safe_token(name):
                """Sanitise a string into a token for Mermaid/DOM identifiers."""
                return re.sub(r'[^a-zA-Z0-9_]', '_', str(name))

            def _safe_dom_id(*parts):
                dom_id = '-'.join(str(part) for part in parts if part is not None)
                dom_id = re.sub(r'[^a-zA-Z0-9_-]', '-', dom_id).strip('-')
                return dom_id or 'analysis-data'

            def _escape_mermaid_label(value):
                return (str(value)
                        .replace('\\', '\\\\')
                        .replace('"', '\\"')
                        .replace('\r', ' ')
                        .replace('\n', ' '))

            card += f'<div class="workflow-graph" data-event-name="{self.name}">'
            card += '<h4>Workflow Graph</h4>'
            container_id = f'mermaid-{_safe_dom_id(self.name)}'
            card += f'<div id="{container_id}" class="mermaid-container"></div>'

            node_data_id_by_node = {}
            try:
                nodes_data = []
                node_map = {}
                node_mid_by_node = {}
                event_prefix = f'event_{_safe_token(self.name)}'
                for idx, node in enumerate(self.graph.nodes()):
                    mid = f'{event_prefix}_{_safe_token(node.name)}_{idx}'
                    data_id = _safe_dom_id('analysis-data', self.name, node.name, idx)
                    node_mid_by_node[node] = mid
                    node_data_id_by_node[node] = data_id
                    node_map[mid] = data_id
                    status = (node.status or 'unknown') if hasattr(node, 'status') else 'unknown'
                    review_status, _ = get_review_info(node)
                    pipeline_name = (node.pipeline.name
                                     if hasattr(node, 'pipeline') and node.pipeline else '')
                    prefix = _REVIEW_PREFIX.get(review_status, '')
                    labels = (node.meta.get('labels', {}) or {}) if hasattr(node, 'meta') and isinstance(node.meta, dict) else {}
                    label = _escape_mermaid_label(f'{prefix}{node.name}') + ('<br/><small>' + _escape_mermaid_label(pipeline_name) + '</small>' if pipeline_name else '')
                    if labels:
                        badges = []
                        for label_name, label_value in labels.items():
                            if isinstance(label_value, bool):
                                badge_class, badge_text = ('badge-success' if label_value else 'badge-secondary'), label_name
                            elif isinstance(label_value, (int, float)):
                                badge_class, badge_text = 'badge-info', f'{label_name}: {label_value}'
                            else:
                                badge_class, badge_text = 'badge-secondary', f'{label_name}: {label_value}'
                            badges.append(f'<span class="badge {badge_class}">{_escape_mermaid_label(badge_text)}</span>')
                        label += '<br/>' + ' '.join(badges)
                    is_subject = (getattr(node, 'category', '') == 'subject_analyses')
                    nodes_data.append({
                        'id': mid,
                        'label': label,
                        'status': status,
                        'review': review_status,
                        'isSubject': is_subject,
                        'dataId': data_id,
                    })

                edges_data = [{'from': node_mid_by_node[s], 'to': node_mid_by_node[t]}
                              for s, t in self.graph.edges()
                              if s in node_mid_by_node and t in node_mid_by_node]

                # What these analyses need in other subjects, as dashed nodes
                # which are not part of this subject (and so not counted).
                ghost_ids = {}
                for node, dependencies in self.foreign_dependencies():
                    if node not in node_mid_by_node:
                        continue
                    if len(dependencies) > self.FOREIGN_NODES_PER_ANALYSIS:
                        ghost_id = f'{node_mid_by_node[node]}_foreign_many'
                        nodes_data.append({
                            'id': ghost_id,
                            'label': _escape_mermaid_label(
                                f'{len(dependencies)} analyses in other subjects'),
                            'status': 'unknown',
                            'review': 'none',
                            'isSubject': False,
                            'foreign': True,
                            'dataId': '',
                        })
                        edges_data.append({'from': ghost_id, 'to': node_mid_by_node[node]})
                        continue
                    for dependency in dependencies:
                        other = dependency.event.name
                        key = (other, dependency.name)
                        if key not in ghost_ids:
                            ghost_ids[key] = (
                                f'{event_prefix}_foreign_{_safe_token(other)}_'
                                f'{_safe_token(dependency.name)}'
                            )
                            pipeline_name = (dependency.pipeline.name
                                             if getattr(dependency, 'pipeline', None) else '')
                            label = _escape_mermaid_label(f'{other}/{dependency.name}')
                            if pipeline_name:
                                label += '<br/><small>' + _escape_mermaid_label(pipeline_name) + '</small>'
                            nodes_data.append({
                                'id': ghost_ids[key],
                                'label': label,
                                'status': getattr(dependency, 'status', None) or 'unknown',
                                'review': 'none',
                                'isSubject': False,
                                'foreign': True,
                                'dataId': '',
                            })
                        edges_data.append(
                            {'from': ghost_ids[key], 'to': node_mid_by_node[node]}
                        )

                event_name_js = _json.dumps(self.name)
                container_id_js = _json.dumps(container_id)
                nodes_js = _json.dumps(nodes_data)
                edges_js = _json.dumps(edges_data)
                node_map_js = _json.dumps(node_map)

                card += f"""<script>
window.asimovGraphs = window.asimovGraphs || {{}};
window.asimovGraphs[{event_name_js}] = {{
  containerId: {container_id_js},
  nodes: {nodes_js},
  edges: {edges_js}
}};
window.asimovNodeMap = window.asimovNodeMap || {{}};
Object.assign(window.asimovNodeMap, {node_map_js});
</script>"""

            except Exception as e:
                card += f'<p class="text-muted">Error generating graph data: {str(e)}</p>'

            # Hidden data containers for modal — one per analysis node
            try:
                import os as _os

                for node in self.graph.nodes():
                    status = node.status if hasattr(node, 'status') else 'unknown'
                    review_status, review_message = get_review_info(node)
                    status_badge = status_map.get(status, 'secondary')
                    pipeline_name = (node.pipeline.name
                                     if hasattr(node, 'pipeline') and node.pipeline else '')
                    data_id = node_data_id_by_node.get(
                        node, _safe_dom_id('analysis-data', self.name, node.name)
                    )

                    def _node_attr(attr, fallback=''):
                        return getattr(node, attr, None) or fallback

                    comment = _node_attr('comment')
                    rundir = _node_attr('rundir')
                    approximant = (node.meta.get('approximant', '')
                                   if hasattr(node, 'meta') else '')

                    webdir = ''
                    if hasattr(node, 'event') and hasattr(node.event, 'webdir') and node.event.webdir:
                        webdir = node.event.webdir

                    result_pages = []
                    pages_dir = ''
                    modal_plots_str = ''
                    modal_plot_labels_str = ''
                    if webdir and rundir:
                        rundir_name = _os.path.basename(rundir.rstrip('/'))
                        base_url = f"{webdir}/{rundir_name}"
                        if pipeline_name.lower() == 'bilby':
                            result_pages.append(f"{base_url}/result/homepage.html|Bilby Results")
                            result_pages.append(f"{base_url}/result/corner.png|Corner Plot")
                        elif pipeline_name.lower() == 'bayeswave':
                            result_pages.append(f"{base_url}/post/megaplot.png|Bayeswave Megaplot")
                        elif pipeline_name.lower() == 'pesummary':
                            result_pages.append(f"{base_url}/home.html|PESummary Results")

                    node_pipeline = getattr(node, 'pipeline', None)
                    if node_pipeline is not None and status in ('finished', 'uploaded'):
                        try:
                            for page_label, page_url in node_pipeline.result_pages():
                                result_pages.append(f"{page_url}|{page_label}")
                        except Exception as e:
                            self.logger.warning(
                                f"Could not get result pages for {node.name}: {e}"
                            )

                    default_plots = ['luminosity_distance', 'chirp_mass']
                    modal_plots = (self.meta.get('report', {}).get('modal_plots', default_plots)
                                   if hasattr(self, 'meta') and self.meta else default_plots)

                    if pipeline_name.lower() in ('bilby', 'pesummary') and status in ('finished', 'uploaded'):
                        pages_dir = f"{self.name}/{node.name}/pesummary"
                        result_pages.append(f"{pages_dir}/home.html|Summary Pages")
                        modal_plots_str = ' '.join(modal_plots)
                        # bilby: label is the analysis name itself
                        # pesummary: labels are the resolved source analyses (combined page)
                        source_labels = ([a.name for a in node.analyses]
                                         if hasattr(node, 'analyses') and node.analyses
                                         else [node.name])
                        modal_plot_labels_str = ' '.join(source_labels)

                    result_pages_str = ';;'.join(result_pages)
                    result_pages_str_escaped = html.escape(result_pages_str, quote=True)
                    pages_dir_escaped = html.escape(pages_dir, quote=True)
                    modal_plots_str_escaped = html.escape(modal_plots_str, quote=True)
                    modal_plot_labels_str_escaped = html.escape(modal_plot_labels_str, quote=True)
                    dependencies = node.dependencies if hasattr(node, 'dependencies') else []
                    dependencies_str = ', '.join(dependencies) if dependencies else ''
                    dependencies_str_escaped = html.escape(dependencies_str, quote=True)
                    review_message_escaped = html.escape(review_message, quote=True)
                    labels = (node.meta.get('labels', {}) or {}) if hasattr(node, 'meta') and isinstance(node.meta, dict) else {}
                    labels_json_escaped = html.escape(_json.dumps(labels), quote=True)
                    # What the type of the analysis wants shown about it (see Analysis.card_details)
                    try:
                        details = [[str(k), str(v)] for k, v in node.card_details()]
                    except Exception:
                        details = []
                    details_json_escaped = html.escape(_json.dumps(details), quote=True)

                    # A small preview only - full logs are read live from disk via
                    # collect_logs(), which can return megabytes per file. Embedding
                    # that much text per analysis into every static report page
                    # wouldn't scale to a real project's hundreds of analyses.
                    _LOG_PREVIEW_CHARS = 4000
                    log_preview = {}
                    if hasattr(node, 'pipeline') and node.pipeline:
                        try:
                            for log_name, log_content in node.pipeline.collect_logs().items():
                                if len(log_content) > _LOG_PREVIEW_CHARS:
                                    log_content = (
                                        f"[... preview truncated, "
                                        f"{len(log_content)} characters total ...]\n"
                                        + log_content[-_LOG_PREVIEW_CHARS:]
                                    )
                                log_preview[log_name] = log_content
                        except Exception:
                            pass
                    log_preview_json_escaped = html.escape(_json.dumps(log_preview), quote=True)

                    card += f"""<div id="{data_id}" style="display:none;"
                         data-name="{node.name}"
                         data-analysis-key="{html.escape(self.name + '/' + node.name, quote=True)}"
                         data-status="{status}"
                         data-status-badge="{status_badge}"
                         data-pipeline="{pipeline_name}"
                         data-rundir="{rundir}"
                         data-approximant="{approximant}"
                         data-comment="{comment}"
                         data-dependencies="{dependencies_str_escaped}"
                         data-review-status="{review_status}"
                         data-review-message="{review_message_escaped}"
                         data-result-pages="{result_pages_str_escaped}"
                         data-pages-dir="{pages_dir_escaped}"
                         data-modal-plots="{modal_plots_str_escaped}"
                         data-modal-plot-labels="{modal_plot_labels_str_escaped}"
                         data-logs="{log_preview_json_escaped}"
                         data-labels="{labels_json_escaped}"
                         data-details="{details_json_escaped}"
                         {get_profiling_attrs(node)}></div>"""

            except Exception as e:
                card += f'<p class="text-muted">Error generating modal data: {str(e)}</p>'

            card += '</div>'

        return card


Production = GravitationalWaveTransient
Subject = Event
