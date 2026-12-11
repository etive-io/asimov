0.8.5
=====

This is a bug-fix release for the v0.8 series. The fix is backported from the main development
line. One concerns how a database ledger keeps settings when an event is updated; the others
concern the monitor.

Bug Fixes
---------

Ledgers
^^^^^^^

**Analyses Stay Pinned After an Update on a Database Ledger**
  ``asimov apply --update`` keeps an existing analysis on the settings it was using, which
  includes the project defaults at the time. A database ledger then stored the analysis as its
  difference from its event, and the event includes the project defaults, so a pinned value which
  equalled a default was dropped and the analysis followed the default again when it changed. For
  example, after an update a spin 1 prior maximum of 0.99 became 0.8 when the project default
  changed to 0.8, where a YAML ledger kept 0.99. An analysis now keeps writing the settings it
  was stored with, or which an update pinned, even where they equal a default, so both ledgers
  agree. This also stops a YAML ledger unpinning an analysis when it is saved again, for example
  by the monitor. Without ``--update`` an analysis still follows the project defaults, as before.
  This resolves the part of the 0.8.4 known issue which follows an update, and the
  ``apply --update`` case on a YAML ledger which it describes.

Monitoring
^^^^^^^^^^

**Monitoring Only Queries the Configured HTCondor Scheduler for History**
  When an analysis's job was no longer in the queue, asimov looked for its resource usage in the
  history of the configured scheduler and, failing that, of every other scheduler the collector
  knew of, one after another with no timeout. On a large pool a single slow scheduler could block
  ``asimov monitor`` for hours. HTCondor cluster IDs are only unique within a scheduler, so
  another scheduler could also return the history of an unrelated job. Only the configured
  scheduler is now queried. If it has no record, the usage is not recorded, and monitoring carries
  on (`github#392 <https://github.com/etive-io/asimov/issues/392>`_).

**The Project Report Is Built Once Per Chained Monitor Pass**
  ``asimov monitor --chain`` rebuilt the report for the whole project after every event, so the
  time a pass took grew with the square of the number of events. The report is now built once,
  after every event has been monitored (`github#393 <https://github.com/etive-io/asimov/issues/393>`_).

Known Issues
------------

**Changing Defaults Affects Existing Analyses**
  Without ``--update``, changing a project or pipeline default still changes the settings
  reported for analyses which already exist, including finished ones, on a database ledger, and
  for pipeline defaults on a YAML ledger. Their run directories and configuration files are not
  rewritten, but rebuilding an analysis would use the new values. Keep a note of the defaults in
  force before changing them
  (`github#341 <https://github.com/etive-io/asimov/issues/341>`_).

GitHub Pull Requests
--------------------

+ Change from the main development line:
  `github#390 <https://github.com/etive-io/asimov/pull/390>`_,
  `github#394 <https://github.com/etive-io/asimov/pull/394>`_

0.8.4
=====

This is a bug-fix release for the v0.8 series. The fixes are backported from the main
development line, and all concern how a YAML or database ledger keeps settings when an event
is updated.

Bug Fixes
---------

Ledgers
^^^^^^^

**Finished Analyses Keep the Settings They Ran With**
  ``asimov apply --update`` and ``--update-unstarted`` stored only the old event's settings in
  analyses which must not change, so any setting the old event didn't give was taken from the
  updated event. On a YAML ledger a value an analysis had used from a pipeline default was
  replaced by the event's value. On both ledgers a newly added setting, such as a start
  frequency from a PEConfigurator recommendation, appeared on analyses which had already run, so
  their record no longer matched what they ran with. For every setting the update changes, the
  analysis now keeps the value it was using, or is recorded as not having set it. An unstarted
  analysis which takes the new settings is compared against everything it inherited, so a pipeline
  default is no longer mistaken for the analysis's own setting; this also fixes a pipeline default
  beating a new event value on a database ledger.

**Event Bookkeeping Isn't Frozen Into Analyses**
  With the change above, ``apply --update`` on a YAML ledger gave every finished or running
  analysis ``productions: null`` and ``working directory: null``, and the null working directory
  overrode the event's real one. The settings which identify an event or say where it is kept
  are now left out.

**Project Defaults Aren't Copied Into Events on a YAML Ledger**
  A YAML ledger held events with the project defaults merged in and wrote them back as they were,
  so any save after a reload, such as adding an analysis or ``apply --update``, copied the defaults
  into the event and a later change to a default never reached it. Only what an event sets itself
  is now saved, keeping anything the file already set explicitly. The database ledger already
  worked this way. This resolves the YAML ledger part of the 0.8.3 known issue
  (`github#327 <https://github.com/etive-io/asimov/issues/327>`_).

Known Issues
------------

**Changing Defaults Affects Existing Analyses**
  On a database ledger, the default, changing a project or pipeline default also changes the
  settings reported for analyses which already exist, including finished ones. On a YAML ledger
  this happens with pipeline defaults. Their run directories and configuration files are not
  rewritten, but rebuilding an analysis would use the new values. Keep a note of the defaults in
  force before changing them
  (`github#341 <https://github.com/etive-io/asimov/issues/341>`_). An explicit setting added to
  an event with ``apply --update`` on a YAML ledger which equals the current default is not
  stored, so it follows the default.

GitHub Pull Requests
--------------------

+ Changes from the main development line:
  `github#382 <https://github.com/etive-io/asimov/pull/382>`_,
  `github#384 <https://github.com/etive-io/asimov/pull/384>`_ and
  `github#387 <https://github.com/etive-io/asimov/pull/387>`_
+ Their backports to this branch:
  `github#383 <https://github.com/etive-io/asimov/pull/383>`_,
  `github#385 <https://github.com/etive-io/asimov/pull/385>`_ and
  `github#388 <https://github.com/etive-io/asimov/pull/388>`_

0.8.3
=====

This is a bug-fix release for the v0.8 series. Apart from the monitor fixes, which were found
on this branch, the changes are backported from the main development line.

The most important fixes stop changes to a YAML ledger being lost, keep CBCFlow write-back
working when some analyses haven't been built, and restore the old amplitude order setting,
which changes the configurations built from now on. Please also read the known issue below.

Bug Fixes
---------

Ledgers
^^^^^^^

**No Lost Writes on a YAML Ledger**
  A process which saved a YAML ledger after another had written it discarded the other's
  changes, so anything applied while ``asimov monitor`` was running could be lost. Only what
  the saving process has changed is now applied to the file. If both changed the same setting,
  the saving process's value is kept and the setting is reported; something either removed
  stays removed; and if both added a subject or analysis with the same name, the second save
  is refused. The database ledger, the default, was not affected.

**Updating a YAML Ledger Keeps Analysis Settings**
  ``apply --update`` on a YAML ledger let the old event settings overwrite settings made on
  an analysis, including a finished one. The analysis's settings now take precedence, as
  they already did on the database ledger.

**Analyses Whose Pipeline Can't Be Loaded**
  A database ledger left such an analysis out with only a warning in the log. It is now
  reported on the terminal, its name can't be reused, and while a subject has one, its other
  analyses with an unresolved need are held back.

**Analyses of an Event on a YAML Ledger**
  ``YAMLLedger.get_productions(event)`` failed with an ``AttributeError``.

**Migrating Ledgers Which Have Been Updated**
  ``asimov migrate-ledger --to sqlite`` failed on any YAML ledger in which an event had been
  updated with ``apply --update``, because the date of the change couldn't be stored.

**Analysis Comments Are Kept**
  A ``comment:`` given on an analysis was dropped.

Settings and Event Repositories
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

**The Old Amplitude Order Setting Is Honoured**
  asimov 0.5 used ``priors: amplitude order`` when ``waveform: pn amplitude order`` wasn't set.
  That fallback was lost in 0.6, so the pipeline was given its default amplitude order. The old
  setting is used again, with a deprecation warning. Projects which set it will get that
  amplitude order in configurations built from now on.

**Unstarted Analyses Follow Derived Settings**
  An analysis which doesn't set a maximum frequency is given one worked out from the sample
  rate. This was stored in the ledger, and ``apply --update-unstarted`` then treated it as
  the analysis's own setting, so changing the sample rate left the old maximum frequency in
  place. Settings copied from deprecated locations (the ``quality`` minimum and maximum
  frequencies, the ``likelihood`` reference frequency and ``approximant``) behaved the same
  way. The derived maximum frequency is now only stored once an analysis has started, and an
  update of unstarted analyses derives all of these again, including values already stored
  by earlier versions. A value set on an analysis which is exactly what would be derived is
  indistinguishable from a derived one, and is treated as one.

**Repository Paths Survive a Change of Directory**
  Since 0.8.0 event repositories are opened when first used, and their relative paths were
  resolved against whatever the current directory was at that moment. A pipeline which used
  its repository after changing directory, as BayesWave does while building, was pointed at
  the wrong place. Paths are now fixed when the repository is made.

**Dry Runs Leave Event Repositories Alone**
  ``asimov manage build --dryrun`` created, checked out and pulled the repository of every event
  with an analysis whose configuration had not been built yet. A dry run now never touches the
  repository. Asimov also no longer tries to pull a repository which has no remote.

Monitoring and CBCFlow
^^^^^^^^^^^^^^^^^^^^^^

**CBCFlow Write-Back With Unbuilt Analyses**
  One bilby, BayesWave or RIFT analysis which hadn't been built stopped write-back to CBCFlow
  for every event. A failing hook is now also reported on the terminal.

**The Monitor Job Uses the Project's Accounting Tag**
  ``asimov start`` took the accounting tag for the monitor's cron job from
  ``[asimov start] accounting`` before the project's ``condor/accounting``. The packaged
  ``asimov.conf`` sets the former, and ``asimov init`` copies it into every project, so the cron
  job was charged to that tag whatever the project was configured with, and pools which don't
  accept it refused the job. ``condor/accounting`` now takes precedence, with
  ``[asimov start]`` as the fallback, so projects with no accounting configured behave as
  before. When no schedd accepts a job the refusal is now reported, instead of being hidden
  behind an ``UnboundLocalError``.

Command Line
^^^^^^^^^^^^

**Applying Outside a Project**
  ``asimov apply`` in a directory which isn't a project failed with an ``AttributeError``
  after creating directories there. It now says what is wrong and writes nothing.

**Refused Applies**
  When ``asimov apply`` refuses a document it now says why, and what to do, without printing a
  traceback. Naming a subject which doesn't exist on a database ledger gives a short error.
  Exit statuses are unchanged.

**Reviews Without a Verdict**
  ``asimov review status`` crashed on an analysis with a review note but no verdict. It now
  shows the notes, and ``review add`` confirms that a note was added.

**asimov production create**
  This command could not add an analysis. It now says to use ``asimov apply``.

Known Issues
------------

**Changing Defaults Affects Existing Analyses**
  On a database ledger, the default, changing a project or pipeline default also changes the
  settings reported for analyses which already exist, including finished ones. On a YAML ledger
  this happens with pipeline defaults. Their run directories and configuration files are not
  rewritten, but rebuilding an analysis would use the new values. Keep a note of the defaults in
  force before changing them
  (`github#341 <https://github.com/etive-io/asimov/issues/341>`_). A YAML ledger also copies
  project defaults into an event when an analysis is added, so later changes to them don't reach
  that event (`github#327 <https://github.com/etive-io/asimov/issues/327>`_).

Performance
-----------

Large ledgers are handled much faster. ``get_all_latest`` no longer copies the dependency graph
once for every analysis, applying a blueprint loads each event once, collecting PSDs and assets
reads an analysis's dependencies once, and checking that an analysis name is unique uses a
single query.

Testing
-------

The bundled testing pipelines now render a configuration file from their templates and print it,
along with the ledger dump, at the start of each job. The end-to-end HTCondor tests check that
settings such as the approximant and the priors reach the configuration, including settings
inherited from project defaults and overridden by an analysis, and collect the configurations
and job output for review.

GitHub Pull Requests
--------------------

+ `github#326 <https://github.com/etive-io/asimov/pull/326>`_: Fix the LDG-parity workflow's monitor steps, and the monitor accounting bug they then found
+ Changes from the main development line:
  `github#251 <https://github.com/etive-io/asimov/pull/251>`_,
  `github#252 <https://github.com/etive-io/asimov/pull/252>`_,
  `github#254 <https://github.com/etive-io/asimov/pull/254>`_,
  `github#255 <https://github.com/etive-io/asimov/pull/255>`_,
  `github#256 <https://github.com/etive-io/asimov/pull/256>`_,
  `github#320 <https://github.com/etive-io/asimov/pull/320>`_,
  `github#332 <https://github.com/etive-io/asimov/pull/332>`_,
  `github#358 <https://github.com/etive-io/asimov/pull/358>`_,
  `github#362 <https://github.com/etive-io/asimov/pull/362>`_,
  `github#364 <https://github.com/etive-io/asimov/pull/364>`_,
  `github#365 <https://github.com/etive-io/asimov/pull/365>`_,
  `github#366 <https://github.com/etive-io/asimov/pull/366>`_,
  `github#367 <https://github.com/etive-io/asimov/pull/367>`_,
  `github#370 <https://github.com/etive-io/asimov/pull/370>`_,
  `github#371 <https://github.com/etive-io/asimov/pull/371>`_,
  `github#373 <https://github.com/etive-io/asimov/pull/373>`_,
  `github#374 <https://github.com/etive-io/asimov/pull/374>`_,
  `github#375 <https://github.com/etive-io/asimov/pull/375>`_ and
  `github#378 <https://github.com/etive-io/asimov/pull/378>`_
+ Their backports to this branch:
  `github#357 <https://github.com/etive-io/asimov/pull/357>`_,
  `github#359 <https://github.com/etive-io/asimov/pull/359>`_,
  `github#363 <https://github.com/etive-io/asimov/pull/363>`_,
  `github#368 <https://github.com/etive-io/asimov/pull/368>`_,
  `github#372 <https://github.com/etive-io/asimov/pull/372>`_,
  `github#376 <https://github.com/etive-io/asimov/pull/376>`_,
  `github#377 <https://github.com/etive-io/asimov/pull/377>`_ and
  `github#379 <https://github.com/etive-io/asimov/pull/379>`_

0.8.2
=====

This is a bug-fix release for the v0.8 series. The fixes are backported from the main
development line.

Bug Fixes
---------

**Incomplete Jobs Are Rescued, Not Marked Finished**
  When the scheduler reported a job as completed, the monitor started post-processing without
  asking the pipeline whether the analysis had actually finished. An HTCondor DAG with failed
  nodes still ends as a completed DAGMan job, so such an analysis was treated as finished
  (#296). If the pipeline now reports that the analysis is not complete, the monitor rescues it
  instead. After a successful rescue the ledger is saved and the job list refreshed, so the new
  job id is not lost and the work is not submitted a second time (#295).

**Resubmitting a DAG**
  ``submit_dag`` takes a ``force`` argument (``condor_submit_dag -force`` on HTCondor). This
  lets a DAG which has run before be submitted again, which is how a DAG with failed nodes is
  resumed from its rescue file (#314). Pipelines whose ``resurrect()`` resubmits a DAG should
  pass ``force=True``; without it HTCondor refuses the resubmission and the analysis is marked
  ``stuck``.

**Unresolved ``needs:`` Entries**
  An entry in ``needs:`` which matched no analysis, for example a misspelt name, added no
  dependency, so the analysis could be built and submitted at once. Because of the PSD
  precedence introduced in 0.8.0, a mistyped PSD dependency fell back to the event-level PSDs
  without warning. ``asimov manage build`` and ``asimov manage submit`` now warn about every
  such entry on each pass, and ``strict needs: true`` on an analysis holds it back until every
  required entry resolves (#244). The default behaviour is otherwise unchanged.

**Project Defaults on the Database Ledger**
  When an event was written back to the database ledger it was stored with the project-level
  defaults (``data``, ``priors``, ``quality``, ``likelihood``, ``scheduler`` and ``waveform``)
  merged in. After that, a change to a project default no longer reached the event. The YAML
  ledger was not affected. Only what the event sets itself is now stored. Rows written by
  0.8.0 or 0.8.1 keep the defaults of the time as if the event had set them, because they can't
  be told apart from real overrides automatically.

GitHub Pull Requests
--------------------

+ `github#325 <https://github.com/etive-io/asimov/pull/325>`_: Backport monitor rescue, DAG resubmission, unresolved ``needs:`` and database ledger defaults fixes to 0.8
  (from `github#250 <https://github.com/etive-io/asimov/pull/250>`_,
  `github#298 <https://github.com/etive-io/asimov/pull/298>`_,
  `github#315 <https://github.com/etive-io/asimov/pull/315>`_ and
  `github#323 <https://github.com/etive-io/asimov/pull/323>`_)

0.8.1
=====

This is a bug-fix release for the v0.8 series.

Bug Fixes
---------

**Run Directory No Longer Created Before the Pipeline Builds**
  Since 0.8.0, ``asimov manage build`` captured the software environment into the analysis
  run directory, creating it ahead of the pipeline. Pipelines which create the run directory
  themselves, and fail if it already exists, therefore stopped working (#288). The environment
  files are now staged in ``.asimov/environments/<subject>/<analysis>/`` instead, and asimov
  no longer creates the run directory. They are still copied into the results store when the
  analysis completes, so ``environment.files`` in the analysis metadata and the provenance
  records are otherwise unchanged. Ledgers built with 0.8.0 may hold ``environment.files``
  paths inside the run directory; these are skipped if they no longer exist.

0.8.0
=====

This release is intended for use in the IR1 run of the gravitational-wave detectors.

With this release the 0.5 and 0.6 series reach end of life: each receives one final maintenance release (0.5.16 and 0.6.2) and no further updates. Most of the functionality specific to those series was retired or replaced in 0.7.

Bug Fixes
---------

**Multiple PSDs per event**
  Analyses of the same event can now reliably use different PSDs, for example to compare
  parameter estimation results across PSD estimation methods within one project (#153).
  PSDs are now resolved with a fixed precedence: PSDs set on the analysis itself, then PSDs
  from a ``needs:`` dependency, then event-level PSDs. An analysis-level ``psds:`` block
  replaces the event-level one rather than being merged with it per detector, and legacy
  event-level PSDs keyed by sample rate (``psds: {1024: {H1: ...}}``) are resolved using
  ``likelihood: sample rate``. ``xml psds`` follow the same rules.

**Deterministic Dependency Order**
  ``Analysis.dependencies`` is now returned sorted by name. Its order previously depended
  on Python's string hash randomisation, so it could differ between runs.

**Project-Level Defaults on the Database Ledger**
  Project-level defaults (``data``, ``priors``, ``quality``, ``likelihood``, ``scheduler`` and
  ``waveform``) are now applied to events read from a database ledger, as they already were
  for the YAML ledger. Previously they were stored but never merged, so an event that set only
  some priors silently lost the rest of the project's priors, for example the spin priors, and
  the pipeline was given an incomplete prior. Event-level values still take precedence, and the
  two are merged recursively.

**Project Analyses**
  ``asimov manage submit`` now waits for a project analysis's ``analyses:`` dependencies
  to exist and finish before submitting it. Previously it was built immediately, the
  pipeline refused, and the analysis was marked ``stuck`` permanently (#197).
  ``asimov review add`` can now review project analyses, with or without ``--other_subjects``,
  and saves the review to the ledger (#198). Analyses over many subjects no longer fail with
  ``File name too long`` (#199).

**Re-applying an Existing Analysis on the Database Ledger**
  ``asimov apply`` of an analysis whose name already exists was refused on the YAML ledger but
  not on the database ledger (the default), which inserted a second row with the same name and
  reported success. The duplicate was hidden when the event was loaded, so the new blueprint
  silently had no effect. Both ledgers now refuse it, for analyses and project analyses
  (the latter crashed with a database ``IntegrityError``), and updates always go to the oldest
  row. ``asimov apply --iterate`` and ``--name`` also no longer crash on the database ledger.
  Ledgers which already contain a duplicate row keep loading the original.

**Analyses After an ``asimov apply --update``**
  Adding an analysis to an event on the YAML ledger, after the event had been changed with
  ``asimov apply --update``, changed the reference frequency of the event's *existing*
  analyses to the new event-level value. An explicit ``waveform`` setting now takes
  precedence over the deprecated ``likelihood: reference frequency`` (and top-level
  ``approximant``) it is migrated from.

**Subject Analyses on the Database Ledger**
  An analysis with an ``analyses:`` filter was reloaded from the database ledger (the default)
  as an ordinary analysis, so it lost its filter and combined nothing. It is now rebuilt as a
  ``SubjectAnalysis``, as it is for the YAML ledger.

**Project Analysis Subjects**
  ``ProjectAnalysis.subjects`` could raise ``AttributeError`` on a second access for events
  which already had analyses. The subjects are now fetched once and cached.

The fixes and improvements from the 0.7.1 release are listed under 0.7.1 below.

New Features
------------

**Ledger Migration**
  ``asimov migrate-ledger --to sqlite`` (or ``--to yamlfile``) converts a project's ledger between the
  YAML and SQL formats. It never runs automatically. The existing ledger is left in place, the new one is
  read back and compared with it before the command reports success, and ``--dry-run`` does the whole
  conversion into a temporary file without creating anything.

**Submission Throttling**
  ``asimov manage submit`` can now limit how many analyses it submits, since schedulers such as HTCondor
  only cope with a limited number of queued DAGs. Set ``max_queued`` (the most analyses from the project
  which may be active at once), ``max_submit_per_pass`` and ``submit_interval`` in the ``[scheduler]``
  section, or use ``--max-submit``. Analyses which don't fit stay ready for a later pass, and a submission
  rejected because the scheduler is busy stops the pass instead of marking the analysis as ``stuck``. The HTCondor job list
  is now refreshed once per pass rather than after every submission. No limit is applied by default.

**Lighter Event Repositories**
  Event git repositories are now opened only for the duration of each operation, so large projects no
  longer run out of file handles. A repository is initialised when first used rather than whenever an
  event is loaded, ``find_prods`` pulls once per repository rather than once per analysis, and the fixed
  15 second pause after each push has been removed. Set ``event_git = false`` in ``[general]`` to skip
  creating and updating event repositories entirely.

**Faster HTML Reports for Large Projects**
  The workflow graphs in the HTML report are now drawn lazily, only for events near the viewport and one
  at a time, instead of drawing every event's graph when the page loads and again on every filter click.
  Opening a report, and changing its filters, no longer freezes the page for as long as there are events.

**Updating Pending Analyses with the Event**
  ``asimov apply --update-unstarted`` updates an event and lets analyses which have not started
  (``ready`` and waiting states) inherit the new settings, while started or finished analyses keep the
  settings they ran with. Plain ``--update`` still pins every existing analysis to the old settings.

**SQL Database Ledger**
  A SQLAlchemy-backed ledger provides ACID transactions and supports SQLite, PostgreSQL and MySQL. It is now
  the default for new projects, using a local SQLite file; existing projects keep the ledger engine their
  ``asimov.conf`` specifies. The Python API (``Project``) now honours the configured ledger backend.

**REST API**
  A REST API with API-key authentication provides create, read, update and delete access to events and
  analyses, and ``GET /analyses/<event>/<analysis>/logs`` returns an analysis's logs.

**Python API**
  ``Project`` provides project creation and management from Python, usable as a context manager.

**Schedulers**
  A ``LocalProcessScheduler`` runs lightweight, short jobs on the local machine without a cluster. Slurm
  support is extended, and schedulers expose job history (``collect_history``), so CPU and GPU usage is
  recorded and shown in the report.

**Logs and Telemetry**
  ``Pipeline.collect_logs()`` now collects an analysis's ``*.out``, ``*.err`` and ``*.log`` files independently of
  the scheduler, and they are shown in the report's analysis modal. The monitor also emits structured
  telemetry events (status changes and resource snapshots), always written to ``telemetry.jsonl`` in the
  run directory, with pluggable external sinks via the ``asimov.hooks.telemetry`` entry point group. A
  Prometheus Pushgateway sink is included, and ``examples/`` contains a runnable Prometheus/Grafana demo.

**Labeller Plugins**
  Plugins can attach arbitrary labels to analyses, which can be used as dependencies and are shown as
  badges in the report. Labellers are discovered through an entry point group and configured in the
  project's blueprints.

**Environment Capture and Provenance**
  The software environment (conda or pip) is captured when an analysis is built and stored with its
  results. ``asimov provenance`` and ``asimov package`` export a W3C PROV-O graph of an analysis, with its
  configuration, environment, dependencies and outputs, as an RO-Crate. The results store's
  ``fetch_file`` and ``fetch_uuid`` previously failed for files stored with ``add_file``, and are fixed.

**Ledger Vocabulary**
  ``asimov/vocabulary.yaml`` defines every standard ledger key, and the ``asimov vocabulary`` command
  (``list``, ``show``, ``check``, ``export``, ``lint``) checks documents for unknown, aliased or deprecated
  keys. Plugins add terms through the ``asimov.vocabulary`` entry point group. The new
  ``likelihood.components`` terms (``signal``, ``glitch``, ``noise.psd``, ``noise.lines``) describe which
  components an analysis fits, with standard asset names for reconstructions, Bayes factors and skymaps.

**Pipeline Result Pages**
  ``Pipeline.result_pages()`` lets pipelines, including plugins, provide the result page links shown in
  the report modal. See the 0.8 pipeline migration guide in :ref:`pipeline-dev`.

**Dependency Validation**
  ``Analysis.validate_needs()`` checks an analysis's dependencies, including those of subject and project
  analyses, and ``asimov manage build`` calls it.

**Testing Pipelines and CI**
  The bundled testing pipelines write ``ledger_dump.json`` into their run directories, and there is a
  multi-event end-to-end scenario. End-to-end test suites run against HTCondor (including a pool
  configured with LIGO Data Grid submission policy), Slurm and the local scheduler.

Other Fixes
-----------

+ ``asimov apply`` of an existing event on the database ledger no longer silently overwrites it, and
  ``--update`` now finds the existing record (#201).
+ ``asimov production set`` and ``create`` now persist on the database ledger, where the change was
  previously reported but discarded (#202).
+ Blueprints of ``kind: configuration`` were silently discarded by the database ledger.
+ Concurrent saves on the database ledger no longer lose data.
+ Analysis nodes in the HTML report now open the modal (#205), and a backslash in the report's JavaScript
  regular expression is escaped (#206).
+ Project-analysis directory names which would exceed filename limits are shortened (#207).
+ Slow ``build`` and ``monitor`` runs, and quadratic costs when loading events and writing the report,
  on large projects were removed (#221, #222).
+ Event repositories are opened lazily, and bilby priors, including ``UniformSourceFrame``, were fixed.

Breaking Changes
----------------

**Default Ledger**
  New projects use the SQLite database ledger rather than the YAML ledger. Use
  ``asimov migrate-ledger`` to convert between them.

**PSD Resolution**
  An event-level ``psds:`` block no longer overrides the PSDs provided by an analysis's
  ``needs:`` dependency. ``asimov manage build`` now refuses to build an analysis when more
  than one ``needs:`` dependency provides PSDs, or when a PSD dependency has not yet
  produced its PSDs; previously such analyses were built silently with the wrong PSDs, or
  none.

GitHub Pull Requests
--------------------

+ `github#66 <https://github.com/etive-io/asimov/pull/66>`_: Add restful api
+ `github#87 <https://github.com/etive-io/asimov/pull/87>`_: Add labeller plugin system with arbitrary labels and dependency integration
+ `github#89 <https://github.com/etive-io/asimov/pull/89>`_: Capture and store software environment for analysis reproducibility
+ `github#99 <https://github.com/etive-io/asimov/pull/99>`_: Implement SQLAlchemy database backend for asimov ledger with ACID transactions
+ `github#108 <https://github.com/etive-io/asimov/pull/108>`_: Fix condor history logging and expose CPU/GPU usage in report UI
+ `github#110 <https://github.com/etive-io/asimov/pull/110>`_: Add LocalProcessScheduler for lightweight short-running jobs
+ `github#136 <https://github.com/etive-io/asimov/pull/136>`_: Default to the SQLite ledger backend, fix the object-identity bugs it exposed
+ `github#137 <https://github.com/etive-io/asimov/pull/137>`_: Add scheduler-independent log access for analyses
+ `github#138 <https://github.com/etive-io/asimov/pull/138>`_: Add analysis telemetry: structured events, local sink, pluggable external sinks
+ `github#139 <https://github.com/etive-io/asimov/pull/139>`_: Add a runnable Prometheus/Grafana demo for analysis telemetry
+ `github#140 <https://github.com/etive-io/asimov/pull/140>`_: Add a pipeline migration guide for 0.8 to pipelines-dev.rst
+ `github#141 <https://github.com/etive-io/asimov/pull/141>`_: Fix DatabaseLedger.data: kind: configuration blueprints were silently discarded
+ `github#147 <https://github.com/etive-io/asimov/pull/147>`_: DatabaseLedger config: address review findings + fix concurrent-save data loss
+ `github#158 <https://github.com/etive-io/asimov/pull/158>`_: Add LDG-parity HTCondor E2E test suite
+ `github#168 <https://github.com/etive-io/asimov/pull/168>`_: Fix validate_needs() for ProjectAnalysis/SubjectAnalysis and wire it into build
+ `github#169 <https://github.com/etive-io/asimov/pull/169>`_: Port v0.7.1 fixes and features to v0.8-preview
+ `github#170 <https://github.com/etive-io/asimov/pull/170>`_: Add provenance/RO-Crate export for analyses
+ `github#172 <https://github.com/etive-io/asimov/pull/172>`_: Add tests for API key auth and the provenance/package CLI commands
+ `github#175 <https://github.com/etive-io/asimov/pull/175>`_: Add a machine-readable ledger vocabulary
+ `github#177 <https://github.com/etive-io/asimov/pull/177>`_: Add likelihood.components vocabulary and reconstruction assets
+ `github#188 <https://github.com/etive-io/asimov/pull/188>`_: Fix PSD resolution for multiple PSDs per event
+ `github#190 <https://github.com/etive-io/asimov/pull/190>`_: Bring the 0.5 and 0.6 release-line changelogs into the main line, and credit Disha Hegde
+ `github#201 <https://github.com/etive-io/asimov/pull/201>`_: Fix `asimov apply` for existing events on the database ledger
+ `github#202 <https://github.com/etive-io/asimov/pull/202>`_: Persist `asimov production set/create` on the database ledger
+ `github#205 <https://github.com/etive-io/asimov/pull/205>`_: Fix analysis nodes in the HTML report not opening the modal
+ `github#206 <https://github.com/etive-io/asimov/pull/206>`_: Escape backslash in report JS regex
+ `github#207 <https://github.com/etive-io/asimov/pull/207>`_: Shorten project-analysis directory names that would exceed filename limits
+ `github#209 <https://github.com/etive-io/asimov/pull/209>`_: Let pipelines supply result page links for the report modal
+ `github#210 <https://github.com/etive-io/asimov/pull/210>`_: Fix manage submit and review add for project analyses
+ `github#211 <https://github.com/etive-io/asimov/pull/211>`_: Document Pipeline.result_pages in the 0.8 pipeline migration guide
+ `github#213 <https://github.com/etive-io/asimov/pull/213>`_: Testing pipelines: ledger dumps, multi-event e2e scenario, and output artifacts
+ `github#214 <https://github.com/etive-io/asimov/pull/214>`_: Add apply --update-unstarted so pending analyses inherit event updates
+ `github#215 <https://github.com/etive-io/asimov/pull/215>`_: Apply project-level defaults to events on the database ledger
+ `github#216 <https://github.com/etive-io/asimov/pull/216>`_: Add `asimov migrate-ledger` to convert between YAML and SQL ledgers
+ `github#217 <https://github.com/etive-io/asimov/pull/217>`_: Refuse to re-apply an existing analysis on the database ledger
+ `github#218 <https://github.com/etive-io/asimov/pull/218>`_: Throttle submissions and lighten event git repositories
+ `github#220 <https://github.com/etive-io/asimov/pull/220>`_: Draw report graphs lazily so large reports stay responsive
+ `github#221 <https://github.com/etive-io/asimov/pull/221>`_: Fix slow build/monitor on large projects and keep monitor --chain submitting
+ `github#222 <https://github.com/etive-io/asimov/pull/222>`_: Remove quadratic costs when loading events and writing the report
+ `github#223 <https://github.com/etive-io/asimov/pull/223>`_: Make project-init output assertions robust to stderr warnings
+ `github#225 <https://github.com/etive-io/asimov/pull/225>`_: Bring the 0.8.0 changelog up to date

0.7.1
=====

This is a bug-fix release for the v0.7 series, which also finishes some work
left in progress at 0.7.0 and adds test and documentation coverage.

Improvements
------------

**Subject Terminology**
  Completes the event -> subject terminology generalisation started in 0.7.0.
  ``kind: subject`` is now accepted as an alias for ``kind: event`` in
  ``apply_page()``, and ``Ledger.get_subject()`` is now the primary
  implementation, with ``get_event()`` kept as a backward-compatible wrapper
  (mirroring the existing ``add_subject``/``add_event`` pair).

**Waveform Defaults**
  ``YAMLLedger`` now supports specifying waveform defaults.

**Python API Tutorial**
  Adds a new Python API tutorial covering the ``gwdata``/``bayeswave``/``bilby``
  GW150914 workflow using ``apply_page()`` and ``project.ledger``, and adds a
  CI lint job which checks the CLI and API usage shown in the tutorials
  against the live asimov interfaces.

**Multiple PSDs Test Coverage**
  Adds end-to-end tests confirming that a production can pick up PSDs either
  from its own ``psds:`` block or from a ``needs:`` dependency's collected
  assets, and that an explicit ``psds:`` block correctly overrides a
  dependency.

Bug Fixes
---------

**Analysis Staleness**
  ``SubjectAnalysis`` and ``ProjectAnalysis`` resolve their dependencies via
  the ``analyses``/``needs`` spec rather than ``_needs``, so the inherited
  ``is_stale`` always reported ``True`` once ``resolved_dependencies`` was
  set, even immediately after a fresh refresh. Both classes now compare their
  resolved analyses against ``resolved_dependencies`` directly.

**Ledger Persistence Inside a Project Context**
  ``get_ledger()`` could construct a ``Ledger`` instance independent of
  ``project.ledger`` when called inside a ``with project:`` block, so
  mutations made through it were silently discarded when the context exited.
  ``get_ledger()`` is now context-aware, and the active project is tracked as
  a stack to correctly support nested ``with project:`` blocks.

**Documentation Fixes**
  Fixes an incorrect import and an indentation error in the
  ``adding-a-pipeline.rst`` tutorial, a pipeline entry-point case mismatch
  which meant the ``pyRing`` pipeline could never be resolved, and a step in
  ``remixing-analyses.rst`` which re-applied the wrong blueprint.

Breaking Changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

GitHub Pull Requests
--------------------

+ `github#149 <https://github.com/etive-io/asimov/pull/149>`_: Add Python API tutorial for 0.7, fix a docs bug, add tutorial CI lint
+ `github#155 <https://github.com/etive-io/asimov/pull/155>`_: Fix two 0.7.0 bugs: SubjectAnalysis/ProjectAnalysis.is_stale, and get_ledger() inside a project context
+ `github#156 <https://github.com/etive-io/asimov/pull/156>`_: Finish event -> subject terminology generalization
+ `github#157 <https://github.com/etive-io/asimov/pull/157>`_: Add end-to-end tests confirming multiple PSDs per event works
+ `github#159 <https://github.com/etive-io/asimov/pull/159>`_: Add waveform defaults handling in YAMLLedger

0.7.0
=====

This is a major feature release representing a significant evolution of asimov's
architecture and capabilities. It introduces a state-machine monitor loop, a flexible
dependency specification system, a Python API, pydantic-validated priors, first-class
Slurm scheduler support, and a hardened HTML report system. It also completes the
plugin-extraction work begun in 0.6: GraceDB and pipelines no longer ship with core asimov, they now live in their own
optional plugin packages.

This version is intended as a stepping-stone towards the required feature set for the IR1 run of the gravitational-wave detectors, but also as a first step towards making asimov into a more useful general-purpose tool.

New Features
------------

**State Machine Architecture**
  The monitor loop has been completely refactored into a state machine pattern, providing better control flow, plugin support, and pipeline-specific handlers. This enables more sophisticated workflow management and better extensibility.

**Advanced Dependency System**
  Implements a flexible dependency specification system with property-based filtering, AND/OR/negation logic, staleness tracking, and workflow graph integration. This allows complex relationships between analyses to be expressed naturally.

**Strategy Expansion**
  New strategy expansion feature enables creating multiple analyses from parameter matrices, making it easy to run parameter studies and systematic variations.

**Python API**
  Comprehensive Python API for project creation and management, including context manager support for programmatic control of asimov workflows.

**Enhanced HTML Reports**
  HTML reports now include graph-based workflow visualization with interactive modal popups, advanced filtering, and improved styling for better workflow monitoring.

**Blueprint Validator**
  Introduces validation for blueprint files to catch configuration errors early and ensure consistent project setup.

**Modern Prior Handling**
  Refactored prior handling with pydantic validation and pipeline-specific interfaces, providing better type safety and clearer error messages.

**First-class Slurm Scheduler Support**
  Asimov now ships with a full Slurm scheduler backend.  The implementation
  includes bidirectional DAG translation (HTCondor ↔ Slurm), so workflow
  graphs defined for one scheduler can be executed on the other without
  changes to the blueprint.  End-to-end CI coverage for Slurm has been added
  alongside the existing HTCondor suite.

Improvements
------------

**Hardened HTML Report Pages**
  The HTML report system has been substantially improved and hardened.  Subject
  analysis reports now render correctly, graph data generation has been
  refactored for correctness, and the overall report layout has been polished.

**CBCFlow Integration Tests**
  Integration tests for CBCFlow have been added, and ``apply_via_plugin`` has
  been updated to use the current ledger state rather than a stale snapshot.

**Enhanced Scheduler Testing Pipelines**
  Scheduler support and its associated testing pipelines have been further
  extended and hardened following the initial Slurm integration.

**GraceDB Decoupled from Core**
  ``ligo-gracedb``, ``gwpy``, ``lscsoft-glue``, and ``igwn-auth-utils`` are no longer
  dependencies of the core ``asimov`` package; GraceDB support now lives in the optional
  ``asimov-gracedb`` plugin (``pip install asimov-gracedb``). A new ``asimov.hooks.filesource``
  plugin entry-point group allows plugins to provide "fetch a file for an existing subject"
  behaviour. ``Event.get_gracedb()`` remains in core as a deprecated shim which discovers the
  plugin at call time and raises a clear error if it isn't installed; it will be removed from
  core in 0.9. ``asimov event create``'s GraceDB-backed ``--gid``/``--superevent``/``--search``
  flags are replaced by ``asimov apply -p gracedb -e <id>``, using the same
  ``asimov.hooks.applicator`` mechanism the ``cbcflow`` plugin already uses.

**Thread-Safe Logging**
  File logging setup has been refactored to ensure thread safety with shared locks, and logging is now lazy-loaded to prevent log file creation for read-only commands.

**PESummary Modernization**
  PESummary has been converted to a SubjectAnalysis with optional dependency support, enabling more flexible post-processing workflows.

**Improved Testing Infrastructure**
  Added minimal testing pipelines for SimpleAnalysis, SubjectAnalysis, and ProjectAnalysis. Comprehensive GitHub Actions workflows for HTCondor and LALInference end-to-end testing with concurrent execution.

**Build System Migration**
  Migrated from setup.py to pyproject.toml for modern Python packaging standards.

**Plugin Flexibility**
  Enhanced plugin system with additional flexibility for extending asimov's capabilities.

**Scheduler Improvements**
  Scheduler refresh implementation for better job management, which should allow asimov to integrate more easily with a larger family of job schedulling systems in the future. At present htcondor and slurm are fully supported.

**Removed Legacy Assumptions**
  Removed calibration categories and fixed hardcoded git branch assumptions for greater flexibility in deployment environments.

Bug Fixes
---------

**Git Repository Initialisation**
  Fixes an issue with ``git init`` during project creation that could cause
  project setup to fail in some environments.

**Event Application Reliability**
  Several bugs in the event-apply path have been fixed, covering analysis
  application ordering, ledger persistence during apply, and edge cases in
  the event update workflow.

**Ledger I/O Fix**
  A bug in ledger reading and writing that could corrupt state under certain
  conditions has been corrected.

**Production Status Persistence**
  ``asimov production set -s <status>`` reported success but never actually wrote the change
  to ``.asimov/ledger.yml``, silently losing it on the next ledger load.

**Minimum Frequency Canonical Location**
  An earlier 0.7 pre-release briefly documented, and enforced, a requirement that
  ``minimum frequency`` must live in the ``waveform`` section of a blueprint. In practice
  every pipeline that consumes it (``bilby``, ``bayeswave``, ``pesummary``) has always read
  it from ``likelihood``, and the ``waveform`` location was never actually wired up
  anywhere, so that requirement was corrected ahead of this release. ``likelihood`` is the
  documented, enforced canonical location, matching the ``Likelihood`` blueprint schema and
  every pipeline's own validation. The legacy ``quality`` location (its original home, from
  when the value came from data-quality recommendations) is kept as a deprecated fallback:
  values found under ``quality`` are automatically migrated into ``likelihood``, with a
  warning, the same way ``maximum frequency`` has always been handled.

**Documentation Build Fixed**
  ``sphinx-multiversion`` calls Sphinx's ``Config.read(confpath, overrides)``
  positionally, which Sphinx 9 broke by making ``overrides``/``tags`` keyword-only;
  the docs build crashed immediately with a ``TypeError``. ``sphinx<9`` is now pinned
  in the ``docs`` extra until ``sphinx-multiversion`` is patched or replaced.

Breaking Changes
----------------

This release introduces significant architectural changes. While efforts have been made to maintain backward compatibility where possible, some changes in behavior are expected, particularly in:

- Monitor loop behavior due to state machine refactoring
- Dependency specification syntax (old syntax may need updating)
- Prior specification format (now uses pydantic models)

**Bundled Pipelines Removed**
  Support for the ``bilby``, ``rift``, ``bayeswave``, ``lalinference``, and ``pesummary`` pipelines no longer
  ships with core ``asimov``; each now lives exclusively in its own optional plugin package
  (``bilby_pipe``, ``RIFT``, ``asimov-bayeswave``, ``asimov-lalinference``, ``asimov-pesummary``), installed via the
  same ``asimov.pipelines`` entry-point mechanism and the same pipeline names used in
  blueprints, following the pattern already established for GraceDB above. Blueprints that
  reference these pipelines will fail to apply unless the corresponding plugin is installed.

Known Issues
------------

**``bilby`` Pipeline Entry Point Naming**
  Blueprints referencing the ``bilby`` pipeline currently fail to resolve via the
  ``asimov.pipelines`` entry-point mechanism: the installed ``bilby_pipe`` registers its
  own asimov integration under the name ``bilby_native`` rather than ``bilby``. This is a
  naming mismatch in ``bilby_pipe``, not a missing asimov plugin -- unlike bayeswave,
  lalinference, and pesummary, ``bilby_pipe`` has shipped its own ``asimov.pipelines``
  entry point for some time. A ``bilby_pipe`` release dropping the ``bilby_native`` name
  in favour of ``bilby`` is expected soon, at which point this should resolve without any
  change needed in asimov core.

GitHub Pull Requests
--------------------

+ `github#3 <https://github.com/etive-io/asimov/pull/3>`_: Scheduler refresh
+ `github#7 <https://github.com/etive-io/asimov/pull/7>`_: Introduce a blueprint validator
+ `github#14 <https://github.com/etive-io/asimov/pull/14>`_: Update licence to MIT
+ `github#15 <https://github.com/etive-io/asimov/pull/15>`_: CI improvements
+ `github#16 <https://github.com/etive-io/asimov/pull/16>`_: Update licence
+ `github#17 <https://github.com/etive-io/asimov/pull/17>`_: Fix interest dict
+ `github#20 <https://github.com/etive-io/asimov/pull/20>`_: Remove pkg-resources
+ `github#21 <https://github.com/etive-io/asimov/pull/21>`_: Workflow to actions
+ `github#23 <https://github.com/etive-io/asimov/pull/23>`_: Update bilby final
+ `github#27 <https://github.com/etive-io/asimov/pull/27>`_: Bug hunt
+ `github#29 <https://github.com/etive-io/asimov/pull/29>`_: Update the PESummary interface
+ `github#36 <https://github.com/etive-io/asimov/pull/36>`_: Refactor prior handling with pydantic validation and pipeline interfaces
+ `github#38 <https://github.com/etive-io/asimov/pull/38>`_: Add GitHub Actions workflow for building and deploying documentation
+ `github#39 <https://github.com/etive-io/asimov/pull/39>`_: Add Python API for project creation and management
+ `github#40 <https://github.com/etive-io/asimov/pull/40>`_: Add LALInference end-to-end testing to HTCondor workflow with concurrent execution
+ `github#43 <https://github.com/etive-io/asimov/pull/43>`_: Make logging lazy and prevent log file creation for read-only commands
+ `github#48 <https://github.com/etive-io/asimov/pull/48>`_: Add minimal testing pipelines for SimpleAnalysis, SubjectAnalysis, and ProjectAnalysis
+ `github#50 <https://github.com/etive-io/asimov/pull/50>`_: Enhance HTML reports with graph-based workflow visualization, modal popups, and advanced filtering
+ `github#52 <https://github.com/etive-io/asimov/pull/52>`_: Implement flexible dependency specification with property-based filtering, AND/OR logic, staleness tracking, and workflow graph integration
+ `github#55 <https://github.com/etive-io/asimov/pull/55>`_: Add review information display to HTML reports and fix review command
+ `github#56 <https://github.com/etive-io/asimov/pull/56>`_: Fix frames in workflow
+ `github#58 <https://github.com/etive-io/asimov/pull/58>`_: Fix bilby priors
+ `github#60 <https://github.com/etive-io/asimov/pull/60>`_: Convert PESummary to SubjectAnalysis with optional dependency support
+ `github#61 <https://github.com/etive-io/asimov/pull/61>`_: Fix bilby tests
+ `github#63 <https://github.com/etive-io/asimov/pull/63>`_: Remove calibration categories and fix hardcoded git branch assumptions
+ `github#65 <https://github.com/etive-io/asimov/pull/65>`_: Fix dependency resolution, graph visualization, and ledger persistence bugs
+ `github#71 <https://github.com/etive-io/asimov/pull/71>`_: Fix SubjectAnalysis dependency resolution bugs
+ `github#72 <https://github.com/etive-io/asimov/pull/72>`_: Refactor monitor loop to state machine pattern with plugin support, programmatic API, and pipeline-specific handlers
+ `github#75 <https://github.com/etive-io/asimov/pull/75>`_: Add strategy expansion for creating multiple analyses from parameter matrices
+ `github#76 <https://github.com/etive-io/asimov/pull/76>`_: Allow additional plugin flexibility
+ `github#83 <https://github.com/etive-io/asimov/pull/83>`_: Refactor file logging setup to ensure thread safety with a shared lock
+ `github#86 <https://github.com/etive-io/asimov/pull/86>`_: Add first-class Slurm scheduler support with bidirectional DAG translation and end-to-end CI coverage
+ `github#97 <https://github.com/etive-io/asimov/pull/97>`_: Fix issue with git init in project creation
+ `github#103 <https://github.com/etive-io/asimov/pull/103>`_: Fix the application of analyses
+ `github#107 <https://github.com/etive-io/asimov/pull/107>`_: Enforce waveform minimum frequency location (later corrected in #130)
+ `github#112 <https://github.com/etive-io/asimov/pull/112>`_: Fix ledger I/O
+ `github#115 <https://github.com/etive-io/asimov/pull/115>`_: Fix event apply
+ `github#116 <https://github.com/etive-io/asimov/pull/116>`_: Add CBCFlow integration tests and update apply_via_plugin to use current ledger
+ `github#117 <https://github.com/etive-io/asimov/pull/117>`_: Refactor event rendering and improve graph data generation
+ `github#118 <https://github.com/etive-io/asimov/pull/118>`_: Fix event apply (follow-up)
+ `github#121 <https://github.com/etive-io/asimov/pull/121>`_: Enhance scheduler support and testing pipelines
+ `github#122 <https://github.com/etive-io/asimov/pull/122>`_: Fix Slurm tests
+ `github#123 <https://github.com/etive-io/asimov/pull/123>`_: Improve and harden the report page
+ `github#124 <https://github.com/etive-io/asimov/pull/124>`_: Fix subject report
+ `github#128 <https://github.com/etive-io/asimov/pull/128>`_: Decouple GraceDB and unused LVK-only deps from asimov core
+ `github#129 <https://github.com/etive-io/asimov/pull/129>`_: Fix ``asimov production set -s <status>`` not persisting to the ledger
+ `github#130 <https://github.com/etive-io/asimov/pull/130>`_: Fix minimum frequency section: canonical location is likelihood, not waveform
+ `github#131 <https://github.com/etive-io/asimov/pull/131>`_: Remove built-in bayeswave, lalinference, and pesummary pipelines
+ `github#133 <https://github.com/etive-io/asimov/pull/133>`_: Fix CI: pin sphinx<9 for docs build, update cbcflow test fixture for v3 schema

0.6.2
=====

This is the final release of the 0.6 series, which is now end of life. It is a bug-fix release, and does not introduce any new backwards-incompatible features.

Most of the functionality specific to the 0.6 series was retired or replaced in 0.7, and 0.6 will receive no further updates. Please upgrade to asimov 0.7 or later.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `#104 <https://github.com/etive-io/asimov/pull/104>`_: Removes the LensingFlow-specific submission-priority logic from ``asimov manage build`` and ``asimov manage submit``, which LensingFlow now handles itself, and restores the 0.6.1 submission behaviour for project analyses (using ``analysis._subjects``). Thanks to Disha Hegde.
+ Fixes a ``SyntaxError`` in ``asimov/cli/review.py`` introduced when merging the 0.5 backports, which prevented the review commands from loading.
+ `#113 <https://github.com/etive-io/asimov/issues/113>`_: Pins ``setuptools<81`` to avoid the ``pkg_resources`` deprecation warning (forward-ported from the 0.5 series).
+ Removes a stray merge-conflict marker from ``scripts/find_calibration.py``.
+ Includes backports from the 0.5 series: coinc.xml retrieval, updating events from blueprints, the review CLI, bilby configuration and PESummary fixes, and updated GWOSC configuration.

New contributors
----------------

+ **Disha Hegde** (`@disharh <https://github.com/disharh>`_) made their first contribution in `#104 <https://github.com/etive-io/asimov/pull/104>`_, removing the LensingFlow-specific submission logic and fixing the review CLI. The change is included in this release via `#189 <https://github.com/etive-io/asimov/pull/189>`_.
+ **Justin Janquart** made their first contribution to a release: the correction to ``ProjectAnalysis.dependencies`` from their LensingFlow work (``318ea72``) is included in this release.

0.6.1
=====

This is a bug-fix release, which does not introduce any new backwards-incompatible features.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!158 <https://git.ligo.org/asimov/asimov/-/merge_requests/158>`_: Fixes a bug with project analysis working directories.

0.6.0
=====

This is a major feature release which introduces some change in functionality which may have a minor effect on backwards compatibility.

New features
------------

*New analysis types*: asimov 0.6.0 introduces two new kinds of analysis: subject analyses, which allow an analysis to access configurations and results from multiple other analyses defined on a given event or subject, and project analyses which allow access to multiple analyses to be accessed across multiple events. These will allow much more complicated workflows than before which allow combinations of large numbers of subsidiary results.


Changes
-------

*Deprecation warnings*: Deprecation warnings have been added to each of the pipelines (bilby, pesummary, lalinference, rift, and bayeswave) which are currently supported "out of the box" by asimov, as these will be removed in asimov 0.7 and replaced with plugins.

*Bilby*: The online pe argument has been removed from the bilby configuration template as this has been deprecated.

*Removal of gitlab interfaces*: More logic related to the disused and deprecated gitlab issue tracker interface has been removed.

*Removal of calibration envelope logic*: We have removed the logic required to find calibration files on the LIGO Scientific Collaboration computing resources. These have been moved to the asimov-gwdata pipeline, which will be used in O4 collaboration analyses.

Deprecation
-----------

+ All pipeline interfaces in the main package have been deprecated, and will be removed in v0.7.0

Merges and fixes
----------------

+ `ligo!120 <https://git.ligo.org/asimov/asimov/-/merge_requests/120>`_: Fixes the event deletion CLI option.
+ `ligo!66 <https://git.ligo.org/asimov/asimov/-/merge_requests/66>`_: Updates the post-processing interface.
+ `ligo!128 <https://git.ligo.org/asimov/asimov/-/merge_requests/128>`_: Updates to the README
+ `ligo!157 <https://git.ligo.org/asimov/asimov/-/merge_requests/157>`_: Fixes to the interface between asimov and lensingflow

0.5.16
======

This is the final release of the 0.5 series, which is now end of life. It is a maintenance release, and does not introduce any new backwards-incompatible features.

Most of the functionality specific to the 0.5 series was retired or replaced in 0.7, and 0.5 will receive no further updates. Please upgrade to asimov 0.7 or later.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `#113 <https://github.com/etive-io/asimov/issues/113>`_: Pins ``setuptools<81`` to avoid the ``pkg_resources`` deprecation warning (`#114 <https://github.com/etive-io/asimov/pull/114>`_).
+ Removes a stray merge-conflict marker from ``scripts/find_calibration.py``.

0.5.15
======

This release refactors PSD collection, suppression, and storage in the BayesWave pipeline, and adds support for running BayesWave from within a container.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!183 <https://git.ligo.org/asimov/asimov/-/merge_requests/183>`_: Refactors PSD collection and suppression in the BayesWave pipeline to operate on the raw pipeline output PSDs directly, using ``gwpy.FrequencySeries`` in place of manual ``numpy`` text I/O. Fixes a bug where completion detection and asset collection read PSDs from mismatched locations, and adds handling for the case where a PSD has already been committed to the event repository.
+ `ligo!184 <https://git.ligo.org/asimov/asimov/-/merge_requests/184>`_: Adds support for running the BayesWave pipeline from within a container.

0.5.14
======

This release adds support for suppressing multiple frequency bands in the BayesWave PSD output, while remaining fully backwards compatible with the existing single-range configuration format.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!182 <https://git.ligo.org/asimov/asimov/-/merge_requests/182>`_: Adds support for specifying multiple PSD suppression notches per interferometer in the BayesWave pipeline. The ``quality.supress`` ledger key now accepts either a single ``{lower, upper}`` mapping (existing format, unchanged) or a list of such mappings for multi-notch suppression. All notches are applied in a single read/write/commit cycle, so the number of git commits is unchanged. Documentation updated for both the pipeline reference and the cookbook.

0.5.13
======

This is a maintenance release with no functional changes. It reverts an experimental multi-range PSD suppression enhancement that was merged in error; the feature was reinstated properly in 0.5.14.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

0.5.12
======

This is a bug-fix release, back-porting fixes from v0.7, which does not introduce any new backwards-incompatible features.
It fixes a bug where the ledger could be written to the wrong location when the working directory changed during a monitor run, ensures that failures in post-monitor hooks are logged rather than silently swallowed, and corrects ``asimov apply --update`` to robustly handle productions stored with null or variably-structured metadata.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!179 <https://git.ligo.org/asimov/asimov/-/merge_requests/179>`_: Back-ports fixes from v0.7 to stabilise ledger path handling, improve post-monitor hook error reporting, and fix ``asimov apply --update`` for productions with null or variable metadata structures.

0.5.11
======

This is a bug-fix release which does not introduce any new backwards-incompatible features.
It fixes several issues with the PESummary post-processing pipeline, improves the robustness of bilby executable discovery, and fixes a crash in the review CLI when adding notes without a status.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!172 <https://git.ligo.org/asimov/asimov/-/merge_requests/172>`_: Fixes several bugs in the PESummary pipeline: corrects iteration over keyword arguments (was unpacking tuples instead of calling ``.items()``), adds support for user-defined ``environment variables`` in the submit description, adds ``HOME`` to the ``getenv`` list, and adds the missing ``Queue`` statement to the generated submit file.
+ `ligo!167 <https://git.ligo.org/asimov/asimov/-/merge_requests/167>`_: Backports bilby configuration improvements: executable discovery now falls back gracefully from the configured environment path to ``shutil.which("bilby_pipe")`` before raising a clear error; normalises the pipeline ``name`` attribute to lowercase ``"bilby"``.
+ `ligo!170 <https://git.ligo.org/asimov/asimov/-/merge_requests/170>`_: Fixes a crash in ``asimov review add`` when no status is provided, and allows status-free notes to be added to an analysis.
+ `ligo!168 <https://git.ligo.org/asimov/asimov/-/merge_requests/168>`_: Adds SAST, dependency scanning, and secret detection CI templates to the GitLab CI configuration.

0.5.10
======

This is a bug-fix release, which does not introduce any new backwards-incompatible features, which fixes a critical bug when updating an event using the ``asimov apply --upgrade`` interface, where analyses were lost from the updated event.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!166 <https://git.ligo.org/asimov/asimov/-/merge_requests/166>`_: Corrects an issue with application of event updates.

0.5.9
=====

This is primarily a bug-fix release, which does not introduce any new backwards-incompatible features, but provides a number of small quality-of-life improvements.
These include a means of better handling updates to analyses by applying updates event-wide to the asimov ledger.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!147 <https://git.ligo.org/asimov/asimov/-/merge_requests/147>`_: Corrects an issue with luminosity distance priors for bilby.
+ `ligo!156 <https://git.ligo.org/asimov/asimov/-/merge_requests/156>`_: Adds units to disk and memory requests for bayewave condor jobs.
+ `ligo!160 <https://git.ligo.org/asimov/asimov/-/merge_requests/160>`_: Improves memory efficiency of the ``asimov monitor`` command.
+ `ligo!162 <https://git.ligo.org/asimov/asimov/-/merge_requests/162>`_: Restores tha ability of asimov to retrieve coinc.xml files from graceDB.
+ `ligo!163 <https://git.ligo.org/asimov/asimov/-/merge_requests/163>`_: Allows blueprints to update existing events.
+ `ligo!164 <https://git.ligo.org/asimov/asimov/-/merge_requests/164>`_: Transitions from setup.py to pyproject.toml for specifying build and install processes.



0.5.8
=====

This is a bug-fix release, which does not introduce any new backwards-incompatible features, but provides a number of small quality-of-life improvements.
These include bug-fixes to various aspects of the CLI, and improvements to make using the CLI easier.
This release also allows keyword arguments to be specified more easily to PESummary, and allows the environment of bilby and bayeswave executables to be specified on a per-analysis basis.

We have ceased testing 0.5.8 against python 3.6 and python 3.7, and will drop support for these entirely after the next release.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!140 <https://git.ligo.org/asimov/asimov/-/merge_requests/140>`_: Change CLI outputs to list events in alphanumeric order.
+ `ligo!145 <https://git.ligo.org/asimov/asimov/-/merge_requests/145>`_: Adds an error message if an unavailable pipeline is requested by an analysis.
+ `ligo!148 <https://git.ligo.org/asimov/asimov/-/merge_requests/148>`_: Fixes degraded performance when repeatedly querying the asimov ledger by caching the list of events rather than reconstructing it on every access.
+ `ligo!149 <https://git.ligo.org/asimov/asimov/-/merge_requests/149>`_: Fixes errors with various parts of the analysis review CLI, and improves error and information messages.
+ `ligo!151 <https://git.ligo.org/asimov/asimov/-/merge_requests/151>`_: Adds a confirmation message when a plugin is used to apply a new event to a project.
+ `ligo!152 <https://git.ligo.org/asimov/asimov/-/merge_requests/152>`_: Allows keyword arguments to be specified for summarypages jobs via a blueprint.
+ `ligo!153 <https://git.ligo.org/asimov/asimov/-/merge_requests/153>`_: Allows the analysis executable to be explicitly set from a blueprint for bilby and bayeswave.

0.5.7
=====

This is a bug-fix release, and doesn't introduce any new features.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!133 <https://git.ligo.org/asimov/asimov/-/merge_requests/133>`_: Fix a bug with template discovery for pipeline plugins.
+ `ligo!144 <https://git.ligo.org/asimov/asimov/-/merge_requests/144>`_: Allow the PSD roll-off factor to be specified rather than hardcoded.

  
0.5.6
=====

This is a bug-fix release, and doesn't introduce any new features.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!124 <https://git.ligo.org/asimov/asimov/-/merge_requests/124>`_: Fixes a bug in the disk request for bayeswave_post in bayeswave_pipe.


0.5.5
=====

This is a bug-fix release, and doesn't introduce any new features.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!115 <https://git.ligo.org/asimov/asimov/-/merge_requests/121>`_: Fixes a bug with bilby_pipe configurations when frame files are passed
+ `ligo!116 <https://git.ligo.org/asimov/asimov/-/merge_requests/116>`_: Allows configuration of a handful of bilby parameters and updates defaults to align with current bilby_pipe releases.
+ `ligo!118 <https://git.ligo.org/asimov/asimov/-/merge_requests/118>`_: Fixes the lower frequency cut-off (``flow``) not being passed to BayesWave correctly for PSD generation, so that the lowest interferometer minimum frequency is used.
+ `ligo!121 <https://git.ligo.org/asimov/asimov/-/merge_requests/121>`_: Fixes a bug with bilby_pipe when frame files as specified in a frame_dict.
+ `ligo!122 <https://git.ligo.org/asimov/asimov/-/merge_requests/122>`_: Adds a bayeswave_post disk request to the bayeswave config template.
+ `ligo!123 <https://git.ligo.org/asimov/asimov/-/merge_requests/123>`_: Fixes a bug related to filepaths and frame type specifications when bilby is using OSDF data retrieval.


0.5.4
=====

This is a bug-fix release, and doesn't introduce any new features.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!107 <https://git.ligo.org/asimov/asimov/-/merge_requests/107>`_: Allows additional files to be specified for condor transfers of bilby jobs.
+ `ligo!109 <https://git.ligo.org/asimov/asimov/-/merge_requests/109>`_: Allows total mass priors to be specified in bilby jobs.
+ `ligo!111 <https://git.ligo.org/asimov/asimov/-/merge_requests/111>`_: Fixes a bug with bilby frame retrieval when no frame files are specified.
+ `ligo!112 <https://git.ligo.org/asimov/asimov/-/merge_requests/112>`_: Passes required environment variables to PESummary.
+ `ligo!113 <https://git.ligo.org/asimov/asimov/-/merge_requests/113>`_: Fixes a bug with asset retrieval in analyses with multiple requirements.
+ `ligo!115 <https://git.ligo.org/asimov/asimov/-/merge_requests/115>`_: Increases the default disk request for Bayeswave jobs.


0.5.3
=====

This is a bug-fix release, and doesn't introduce any new features.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!105 <https://git.ligo.org/asimov/asimov/-/merge_requests/105>`_: Fixes an issue with accounting tags for the ``asimov start`` command.
+ `ligo!104 <https://git.ligo.org/asimov/asimov/-/merge_requests/104>`_: Restores ability to calculate the precessing SNR in a PESummary post-processing pipeline.
+ `ligo!106 <https://git.ligo.org/asimov/asimov/-/merge_requests/106>`_: Fixes a bug where the accounting group for PESummary jobs was submitted as a tuple rather than a string, which could prevent jobs from being accepted by some clusters.

0.5.2
=====

This is a bug-fix release, and doesn't introduce any new features.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges & changes
----------------

+ `ligo!94 <https://git.ligo.org/asimov/asimov/-/merge_requests/94>`_: Enables pipeline jobs to run without calibration information
+ `ligo!102 <https://git.ligo.org/asimov/asimov/-/merge_requests/102>`_: Fixes to the distribution infrastructure for asimov for pypi and conda forge
+ *Accounting information* - Support was restored for clusters which do not require accounting information by making accounting data optional
+ *Preferred event data* - Preferred event data is now stored correctly as ``ligo>preferred event`` in the ledger when new event data is downloaded from GraceDB.
+ *Frame files* (bayeswave) - Fixes are implemented in the Bayeswave interface to pass cache files rather than frame files to the pipeline, and ensure that these are associated to the correct interferometer. The Bayeswave interface was updated to explicitly skip the datafind step if cache files are provided.
+ *Frame files* (bilby) - A fix was added to ensure that the `data-dict` dictionary has the correct key:value format in the config file.
+ *PSD compatibility testing* - A bug was fixed whereby PSDs would fail to pass compatibility criteria because of flawed tests; these tests have been respecified to avoid the bug.

0.5.1
=====

This is a bug-fix release, and doesn't introduce any new features.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!98 <https://git.ligo.org/asimov/asimov/-/merge_requests/98>`_: Fixes to handling of preferred event data from LIGO GraceDB
+ `ligo!93 <https://git.ligo.org/asimov/asimov/-/merge_requests/93>`_: Fixes to allow code to run in environments where accounting tags are not required
+ `ligo!94 <https://git.ligo.org/asimov/asimov/-/merge_requests/94>`_: Fixes errors when calibration files are not available
+ `ligo!92 <https://git.ligo.org/asimov/asimov/-/merge_requests/92>`_: Fixes an issue with adding PSD files to some analyses
+ `ligo!90 <https://git.ligo.org/asimov/asimov/-/merge_requests/90>`_: Fixes an issue with bayeswave when data files are provided

0.5.0
=====

This is a minor feature release designed to implement new functionality required for running LIGO's O4a parameter estimation workflows.

Breaking changes
-----------------

This release is not believed to introduce any backwards-incompatible changes.

Merges
------

+ `ligo!51 <https://git.ligo.org/asimov/asimov/-/merge_requests/51>`_: Updates to the RIFT ini file
+ `ligo!71 <https://git.ligo.org/asimov/asimov/-/merge_requests/71>`_: Introduces monitor and application hooks
+ `ligo!72 <https://git.ligo.org/asimov/asimov/-/merge_requests/72>`_: Changes to the handling of state vectors
+ `ligo!73 <https://git.ligo.org/asimov/asimov/-/merge_requests/73>`_: Changes to allow bilby to use new likelihood models
+ `ligo!74 <https://git.ligo.org/asimov/asimov/-/merge_requests/74>`_: Changes to the handling of priors in bilby, removal of prior files
+ `ligo!76 <https://git.ligo.org/asimov/asimov/-/merge_requests/76>`_: Improvements to ledger file handling
+ `ligo!77 <https://git.ligo.org/asimov/asimov/-/merge_requests/77>`_: Fixes a bug with profiling data collection
+ `ligo!78 <https://git.ligo.org/asimov/asimov/-/merge_requests/78>`_: Allow ROQ use in bilby
+ `ligo!79 <https://git.ligo.org/asimov/asimov/-/merge_requests/79>`_: Fix a bug where accounting information is omitted from asimov-generated condor jobs
+ `ligo!86 <https://git.ligo.org/asimov/asimov/-/merge_requests/86>`_: Updates various bilby defaults
  
Major New Features
------------------

Hooks
"""""

Introduced in `ligo!71 <https://git.ligo.org/asimov/asimov/-/merge_requests/71>`_, asimov now allows plugins to interact with the monitor loop, and gain access to the ledger once the monitoring process has completed.
It also allows external packages to provide new data via the `asimov apply` interface.

ROQ bases in bilby
""""""""""""""""""

This version introduces support for ROQ bases in bilby.

Review status
-------------

The newly reviewed features in asimov 0.5.0 are: 

+ Monitor and apply hooks for `CBCflow <https://pypi.org/project/cbcflow/>`_
+ Integration of `peconfigurator <https://pypi.org/project/pe-configurator/>`_ via entry points
+ Integration of `asimov-gwdata <https://pypi.org/project/asimov-gwdata/>`_ via entry points
+ Reduced order quadrature support with `bilby <https://lscsoft.docs.ligo.org/bilby/index.html>`_ with the  `dynesty sampler <https://dynesty.readthedocs.io>`_

The newly reviewed capabilities in asimov 0.5.0 are: 

+ Operability on the `Open Science Grid <https://osg-htc.org/>`_ (OSG)
+ Support for shared user accounts

Additional reviewed updates:

+ Revised ``BayesWave`` defaults associated with v1.1.0 
+ Revised ``bilby_pipe`` defaults associated with v1.0.8 and also compatible with v1.1.0.
+ Compatibility with ``pesummary`` v1.0.0


Getting ``asimov v0.5.0``
-------------------------

pypi
""""
You can install this preview directly from pypi using pip:
``pip install --upgrade asimov==v0.5.0``

git
"""
You can clone this repository and install from source by running

::

   git clone git@git.ligo.org:asimov/asimov.git
   git checkout v0.5.0
   pip install .

What's next?
------------

You can find the most up to date O4 development roadmap `on the project wiki<https://git.ligo.org/asimov/asimov/-/wikis/o4-roadmap>`.

0.4.1
=====

This is a bug-fix release.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Bugs Fixed
----------

+ `ligo#125 <https://git.ligo.org/asimov/asimov/-/issues/125>`_

0.4.0
=====

Breaking changes
----------------

This release of asimov is not backwards compatible with releases from the v0.3 series, and has multiple breaking changes.

Major New Features
-------------------

Projects
""""""""

This version of asimov represents a major update compared to the previously released versions of asimov.
In the past asimov has relied on gitlab issue trackers in order to organise a project.
In this version we introduce infrastructure within asimov to enable management of much smaller projects as well as those asimov was initially intended for.
Projects can now be created in a user's home directory and used to organise and automate multiple runs.

Pipeline interface improvements
"""""""""""""""""""""""""""""""

We've made a serious effort in this version to improve the interface between asimov and various gravitational wave analysis pipelines, including Bayeswave, bilby, and lalinference.
We've made it much easier to use other pipelines with asimov too, which can now be implemented as plugins without requiring upstream changes to the asimov codebase.

Reporting improvements
""""""""""""""""""""""

We've introduced a number of new features to the report pages which are created by asimov in order to give a more useful overview of all of the analyses which are being run.

Command-line interface
""""""""""""""""""""""

Asimov now has a cleaner, and more consistent command line interface, which has been renamed ``asimov``.
When we started work on the project we weren't sure how asimov would be used, but we've come to the conclusion that having everything named consistently is for the best.

Blueprint files
"""""""""""""""

Setting up events and analyses in asimov requires a large amount of information.
To assist with this, asimov is now able to read-in this information in yaml-format files which we call "blueprints".
A curated collection of these for the events included in the GWTC catalogues, and the analyses used for those catalogues are available from https://git.ligo.org/asimov/data.


Review status
-------------

This release has been reviewed for use in parameter estimation analyses of the LVK.
+ Review statements can be found in the ``REVIEW.rst`` file in this repository.
+ Full information regarding the review is available `in this wiki page<https://git.ligo.org/pe/O4/asimov-review/-/wikis/Asimov-version-O4>`_.

Getting ``asimov v0.4.0``
-------------------------

pypi
""""
You can install this preview directly from pypi using pip:
``pip install --upgrade asimov==v0.4.0``

git
"""
You can clone this repository and install from source by running

::

   git clone git@git.ligo.org:asimov/asimov.git
   git checkout v0.4.0
   pip install .

What's next?
------------

You can find the most up to date O4 development roadmap `on the project wiki<https://git.ligo.org/asimov/asimov/-/wikis/o4-roadmap>`.

0.3.4
=====

This is a maintenance release with packaging, documentation, and CI updates. It corrects the package name on PyPI and updates the documentation build configuration and CI pipelines.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

0.3.3
=====

This is a minor update release.

Changes
-------

*LALInference templating*: Updates the handling of LALInference pipelines to allow analysis configuration to be expressed using Liquid templates, providing greater flexibility in how pipeline configurations are generated.

Bug Fixes
---------

*Review information*: Corrects a bug in the handling of review information stored in the ledger.

0.3.2
=====

This is a minor bug-fix release.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Bug Fixes
---------

*PESummary spin evolution*: Corrects a bug in the PESummary post-processing call which prevented spin evolution from being correctly calculated.

0.3.1
=====

This is a minor bug-fix release.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Bug Fixes
---------

*PESummary*: Adds redshift regeneration to the PESummary call at production completion.

*Bayeswave*: Removes writing of user information to Bayeswave productions in the ledger.

0.3.0
=====

This is the first fully reviewed version of asimov, representing the state of the codebase at the O3a_final review.

Reviewed support for bilby, RIFT, and Bayeswave job creation, as well as operability on LIGO Data Grid (LDG) computing resources. This version was prepared for the O3a and O3b parameter estimation projects.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes relative to the 0.2 series.

0.2.2
=====

Review version for the O3a final analyses. This release was used as the basis for the O3a final parameter estimation analyses and underwent internal LVK review for that purpose.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Bug Fixes
---------

*PSD suppression*: Corrects bugs in the PSD suppression code.

*Connectivity*: Removes the requirement to connect to GitLab when no connection is necessary (e.g. for local read-only operations).

*Requirements*: Cleans up package requirements specifications.

0.2.1
=====

This is a bug-fix release.

Breaking changes
----------------

This release is not believed to introduce any backwards-incompatible changes.

Bug Fixes
---------

+ Various bug fixes and stability improvements, including a correction to DAG construction and updates to bring the codebase in line with O3b operational requirements.

0.2.0
=====

This is a major release intended as a fully functional version for O3b parameter estimation analyses.

Asimov 0.2 represents a significant step towards production-ready workflow automation for LIGO parameter estimation, building on the O3a experience to provide a more robust and capable system.

Breaking changes
----------------

This release introduces changes that may not be fully backwards compatible with the 0.1 series.

0.1
===

This is the O3a reviewed version of asimov — the initial reviewed release, prepared for use in O3a parameter estimation analyses on the LIGO Data Grid.

0.0.1
=====

Initial release of asimov.
