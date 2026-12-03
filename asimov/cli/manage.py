"""
Olivaw management commands
"""

from asimov.analysis import subjects_dirname
import os
import pathlib
import warnings

import click

from asimov.context import active_ledger as ledger
from asimov.context import resolve_path
import asimov
from asimov import condor
from asimov import LOGGER_LEVEL
from asimov.event import DescriptionException
from asimov.pipeline import PipelineException
from asimov.git import EventRepo
from asimov import accounting, retry
from asimov.throttle import (
    SubmissionThrottle,
    is_transient_submit_error,
)

def check_dependencies_satisfied(analysis, logger):
    """
    Run validate_needs() for an analysis ahead of building its configuration.

    validate_needs() issues a UserWarning for each required data product
    that no dependency advertises producing; this is surfaced to the CLI
    user as well as the log, but never blocks the build, since pipelines
    which don't declare available_outputs/required_inputs (the majority,
    at least until every pipeline has adopted the new metadata) will
    always pass trivially, and a bug in a third-party pipeline's metadata
    should not prevent an otherwise-ready job from being built.

    Args:
    analysis: the analysis (production or project analysis) to check
    logger: the logger to record any problems to
    """
    try:
        from asimov import retry

        for skipped in retry.note_skipped_inputs(analysis):
            message = (
                f"{analysis.name} needs {skipped}, which was skipped after failing: "
                "its outputs are not there"
            )
            click.echo(click.style("●", fg="yellow") + f" {message}")
            logger.warning(message)
    except Exception as e:
        logger.warning(f"Could not check for skipped inputs of {analysis.name}: {e}")
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            analysis.validate_needs()
        for warning in caught:
            click.echo(
                click.style("●", fg="yellow") + f" {warning.message}"
            )
            logger.warning(str(warning.message))
    except Exception as e:
        logger.warning(f"Could not validate dependencies for {analysis.name}: {e}")


def report_unresolved_needs(analysis, logger):
    """
    Warn about required ``needs`` entries which match no analysis.

    Such an entry contributes no dependency, so the analysis would otherwise
    be treated as having no dependency on it and be eligible to run at once.
    The warning is always given. An analysis with ``strict needs: true`` is
    also held back until every entry resolves, and so is one which has an
    entry naming an analysis as ``subject/name`` (#231) which does not
    resolve, whether or not it sets that.

    Args:
    analysis: the analysis to check
    logger: the logger to record the problem to

    Returns True if the analysis should be held back, otherwise False.
    """
    try:
        unresolved = analysis.unresolved_needs
        qualified = set(getattr(analysis, "unresolved_qualified_needs", []))
    except Exception as e:
        logger.warning(f"Could not check the needs of {analysis.name}: {e}")
        return False
    if not unresolved:
        return False
    # An analysis which couldn't be loaded may be the one which is needed.
    missing = sorted(getattr(getattr(analysis, "event", None), "unloaded", {}))
    strict = analysis.strict_needs
    hold = False
    for problem in unresolved:
        held = strict or problem in qualified or bool(missing)
        hold = hold or held
        message = f"{analysis.name} has an unresolved need: {problem}"
        if held:
            if problem in qualified:
                message += " (not ready)"
            elif strict:
                message += " (strict needs: not ready)"
            else:
                message += f" (not ready: {', '.join(missing)} couldn't be loaded)"
        click.echo(click.style("●", fg="yellow") + f" {message}")
        logger.warning(message)
    return hold


def check_psds_available(analysis, logger):
    """
    Raise a build-blocking error when this analysis's PSDs can't be
    trusted, ahead of building its configuration.

    Unlike ``check_dependencies_satisfied``, this *does* raise, because a
    silently-wrong PSD would produce a run configuration that's quietly
    using the wrong noise curve, or none at all. The problems themselves
    are found by
    :meth:`asimov.analysis.GravitationalWaveTransient._collect_psds` when
    the analysis is loaded, and recorded on ``analysis._psd_errors``:

    - more than one ``needs:`` dependency provides PSDs of the same format,
      so which one to use is ambiguous (asimov#153); or
    - a ``needs:`` dependency which is expected to provide PSDs hasn't
      produced any yet, for example because it's still running.

    Analyses which have nothing to do with PSDs never record any problems,
    so they pass this check untouched.

    Args:
    analysis: the analysis (production) to check
    logger: the logger to record any problems to

    Raises:
    DescriptionException: if the analysis's PSDs can't be trusted.
    """
    # The same problem can be recorded for both formats (e.g. a pending
    # dependency provides neither), so report each distinct one once.
    problems = list(
        dict.fromkeys((getattr(analysis, "_psd_errors", None) or {}).values())
    )

    if problems:
        message = (
            f"PSDs for analysis '{analysis.name}' could not be resolved: "
            + "; ".join(problems)
        )
        logger.error(message)
        raise DescriptionException(message, production=analysis.name)


def check_priority_method(production):
    """         
    Check the priority method to be used for the production
                
    Args:           
    production: the production to be checked
                
    Returns:    
    the priority method to be used (between vanilla and is_interesting)
    """             
    if "needs settings" not in production.meta.keys():
        return "vanilla"
    else:   
        if "condition" in production.meta["needs settings"].keys():
            return production.meta["needs settings"]["condition"]
        else:   
            # if not specified, go back to the default method
            return "vanilla"

@click.group(chain=True)
def manage():
    """Perform management tasks such as job building and submission."""
    pass

def build_analyses(event=None, dryrun=False):
    """
    Create the run configuration files for a given event for jobs which are ready to run.
    If no event is specified then all of the events will be processed.

    This is what ``asimov manage build`` runs. It works on the active
    project, and says what it does with ``click.echo``.

    Parameters
    ----------
    event : str, optional
        Only build this subject.
    dryrun : bool
        Print the commands which would be run without running them.
    """
    asimov.setup_file_logging()
    logger = asimov.logger.getChild("cli").getChild("manage.build")
    logger.setLevel(LOGGER_LEVEL)

    click.echo("Loading events...")
    events = ledger.get_event(event)
    # (What the subjects are called, if their type says; otherwise what it always said.)
    from asimov.subject_types import noun_of

    noun = noun_of(events)
    click.echo(f"Building {len(events)} {noun[0] + '(s)' if noun else 'event(s)'}")
    # Coalesce ledger writes: each one rewrites the whole ledger.
    with ledger.batch_saves():
        for analysis in ledger.project_analyses:
            try:
                # MW disabling hanabi and golum_joint unless explicity re-enabled in submit
                if "hanabi" in analysis.name or "golum_joint" in analysis.name:
                    if analysis.status in {"ready"}:
                        analysis.status = "unready"
                        ledger.update_analysis_in_project_analysis(analysis)
                    elif analysis.status in {"analysis-ready"}:
                        analysis.status = "ready"
                        ledger.update_analysis_in_project_analysis(analysis)

                if analysis.status in {"ready"} and not retry.deferred(analysis):
                    # Need to ensure a directory exists for these!
                    subj_string = subjects_dirname(analysis._subjects)
                    project_analysis_dir = resolve_path(
                        os.path.join("checkouts", "project-analyses", subj_string)
                    )
                    os.makedirs(project_analysis_dir, exist_ok=True)
                    click.echo(
                        click.style("●", fg="green")
                        + f" Building project analysis {analysis.name}"
                    )

                    analysis.pipeline.before_config()

                    check_dependencies_satisfied(analysis, logger)
                    try:
                        check_psds_available(analysis, logger)
                    except DescriptionException as e:
                        click.echo(
                            click.style("●", fg="red")
                            + f" Not building {analysis.name}: {e.message}"
                        )
                        continue

                    try:
                        accounting.prepare(analysis)
                    except accounting.AccountingError as error:
                        logger.error(str(error))
                        click.echo(click.style("●", fg="red") + f" {error}")
                        continue
                    analysis.make_config(
                        filename=os.path.join(project_analysis_dir, f"{analysis.name}.ini"),
                        dryrun=dryrun,
                    )
                    click.echo(
                        click.style("●", fg="green")
                        + f" Created configuration for {analysis.name}"
                    )
            except Exception as e:
                logger.exception(e)
                click.echo(
                    click.style("●", fg="red")
                    + f" Failed to build project analysis {analysis.name}: {e}"
                )

        for event in ledger.get_event(event):

            click.echo(f"● Working on {event.name}")
            ready_productions = event.get_all_latest()
            for production in ready_productions:
                try:
                    logger.info(f"{event.name}/{production.name}")
                    click.echo(f"\tWorking on production {production.name}")
                    if production.status in {
                        "running",
                        "stuck",
                        "wait",
                        "finished",
                        "uploaded",
                        "cancelled",
                        "stopped",
                    }:
                        if dryrun:
                            click.echo(
                                click.style("●", fg="yellow")
                                + f" {production.name} is marked as {production.status.lower()} so no action will be performed"
                            )
                        continue  # I think this test might be unused
                    if report_unresolved_needs(production, logger):
                        continue
                    try:
                        ini_loc = production.event.repository.find_prods(
                            production.name, production.category
                        )[0]
                        if not os.path.exists(ini_loc) and not dryrun:
                            # Only pull if it isn't here: it may exist upstream.
                            # A dry run must not touch the repository, which can
                            # mean creating it and a network round trip.
                            ini_loc = production.event.repository.find_prods(
                                production.name, production.category, update=True
                            )[0]
                        if not os.path.exists(ini_loc):
                            raise KeyError
                    except KeyError:
                        try:

                            # if production.rundir:
                            #     path = pathlib.Path(production.rundir)
                            # else:
                            #     path = pathlib.Path(config.get("general", "rundir_default"))

                            check_dependencies_satisfied(production, logger)
                            check_psds_available(production, logger)

                            if dryrun:
                                print(f"Will create {production.name}.ini")
                            else:
                                # path.mkdir(parents=True, exist_ok=True)
                                config_loc = os.path.join(f"{production.name}.ini")
                                try:
                                    accounting.prepare(production)
                                except accounting.AccountingError as error:
                                    logger.error(str(error))
                                    click.echo(click.style("●", fg="red") + f" {error}")
                                    continue
                                production.pipeline.before_config()
                                production.make_config(config_loc, dryrun=dryrun)
                                click.echo(f"Production config {production.name} created.")
                                try:
                                    event.repository.add_file(
                                        config_loc,
                                        os.path.join(
                                            f"{production.category}", f"{production.name}.ini"
                                        ),
                                    )
                                    logger.info(
                                        "Configuration committed to event repository.",
                                    )
                                    ledger.update_event(event)

                                except Exception as e:
                                    logger.error(
                                        f"Configuration could not be committed to repository.\n{e}",
                                    )
                                    logger.exception(e)
                                os.remove(config_loc)

                        except DescriptionException as e:
                            logger.error("Run configuration failed")
                            logger.exception(e)
                except Exception as e:
                    logger.exception(e)
                    click.echo(
                        click.style("●", fg="red")
                        + f" Failed to build {production.name}: {e}"
                    )


@click.option(
    "--event",
    "event",
    default=None,
    help="The event which the ledger should be returned for, optional.",
)
@click.option(
    "--dryrun",
    "-d",
    "dryrun",
    is_flag=True,
    default=False,
    help="Print all commands which will be executed without running them",
)
@manage.command()
def build(event, dryrun):
    """
    Create the run configuration files for a given event for jobs which are ready to run.
    If no event is specified then all of the events will be processed.
    """
    build_analyses(event=event, dryrun=dryrun)


def submit_analyses(event=None, update=False, dryrun=False, max_submit=None):
    """
    Submit the run configuration files for a given event for jobs which are ready to run.
    If no event is specified then all of the events will be processed.

    Submissions are throttled by the [scheduler] max_queued,
    max_submit_per_pass and submit_interval settings: analyses which don't
    fit in the budget are left ready and picked up by a later pass.

    This is what ``asimov manage submit`` runs. It works on the active
    project, and says what it does with ``click.echo``.

    Parameters
    ----------
    event : str, optional
        Only submit this subject's analyses.
    update : bool
        Pull the git repositories before submitting.
    dryrun : bool
        Print the commands which would be run without running them.
    max_submit : int, optional
        Submit at most this many analyses (overrides
        ``[scheduler] max_submit_per_pass``).

    Returns
    -------
    int
        How many analyses were submitted.
    """
    asimov.setup_file_logging()
    logger = asimov.logger.getChild("cli").getChild("manage.submit")
    logger.setLevel(LOGGER_LEVEL)

    throttle = SubmissionThrottle.from_config(ledger, max_per_pass=max_submit)
    if dryrun:
        throttle.interval = 0
    submitted_any = False

    # check the interest dictionary if needed
    # keep only the highest production number for the analyses
    interest_dict_project_analyses = {}
    for analysis in ledger.project_analyses:
        subj_string = subjects_dirname(analysis._subjects)
        if analysis.pipeline.name not in interest_dict_project_analyses.keys():
            interest_dict_project_analyses[analysis.pipeline.name] = {}
        if subj_string not in interest_dict_project_analyses[analysis.pipeline.name].keys():
            interest_dict_project_analyses[analysis.pipeline.name][subj_string] = {
                "prod number" : -1, "interest status" : False, "finished": False
            }
        if "interest status" in analysis.meta.keys():
            # check the production number for this event
            # assuming ProdX is somewhere in the analysis name
            prod_num = int(analysis.name.split("d")[1].split("_")[0])
            if prod_num > interest_dict_project_analyses[analysis.pipeline.name][subj_string]["prod number"]:
                interest_dict_project_analyses[analysis.pipeline.name][subj_string]["prod number"] = prod_num
                interest_dict_project_analyses[analysis.pipeline.name][subj_string]["interest status"] = analysis.meta["interest status"]
                if analysis.meta["status"] in {"uploaded", "finished"}:
                    interest_dict_project_analyses[analysis.pipeline.name][subj_string]["finished"] = True
    
    for analysis in ledger.project_analyses:
        # see which events are being analyzed
        subj_string = subjects_dirname(analysis._subjects)
        # need to change the logic of analysis set up as to account for
        # dependencies
        to_analyse = True
        extra_prio = False
        to_cancel = False
        if analysis.status not in {"ready", "unready"}:
            to_analyse = False
        elif retry.deferred(analysis):
            # It failed, and is to be tried again after its delay.
            to_analyse = False
        elif analysis.meta['needs']:
            # check if the parent jobs are said to be interesting
            interested_pipelines = 0
            finished_pipelines = 0
            for old_analysis in analysis.meta['needs']:
                if old_analysis in interest_dict_project_analyses.keys():
                    if subj_string in interest_dict_project_analyses[old_analysis].keys():
                        if interest_dict_project_analyses[old_analysis][subj_string]["interest status"] is True:
                            interested_pipelines += 1
                        if interest_dict_project_analyses[old_analysis][subj_string]["finished"] is True:
                            finished_pipelines += 1
            # verify if enough parent analyses are interesting
            if "needs settings" in analysis.meta.keys():
                if interested_pipelines < int(analysis.meta["needs settings"]["minimum"]):
                    to_analyse = False
                    remaining_pipelines = int(len(analysis.meta["needs"]) - finished_pipelines)
                    remaining_interest_threshold = int(analysis.meta["needs settings"]["minimum"]) - interested_pipelines
                    if remaining_pipelines < remaining_interest_threshold:
                        to_cancel = True

            # check if we need to account for extra priority comming from any pipeline
            if "extra priority" in analysis.meta["needs settings"].keys():
                extra_prio_pipeline = analysis.meta["needs settings"]["extra priority"]
                if extra_prio_pipeline in interest_dict_project_analyses.keys():
                    if subj_string in interest_dict_project_analyses[extra_prio_pipeline].keys():
                        extra_prio = interest_dict_project_analyses[extra_prio_pipeline][subj_string]["interest status"]

        # Smart dependencies (``analyses:``): wait until the analyses this one
        # depends on exist and have finished, rather than building it now and
        # letting the pipeline mark it "stuck" permanently. It is reported as
        # "not ready to submit" below and re-checked on the next pass.
        if to_analyse and not analysis.source_analyses_ready():
            to_analyse = False

        running_and_requiring_priority_check = False
        if analysis.status in {"running"} and analysis.meta['needs']:
            if "needs settings" in analysis.meta.keys():
                if "logic" in analysis.meta["needs settings"]:
                    if analysis.meta["needs settings"]["logic"] == "add_priority":
                        running_and_requiring_priority_check = True

        if to_cancel:
            analysis.status = "cancelled"
            ledger.update_analysis_in_project_analysis(analysis)
            click.echo(
                click.style("●", fg="red")
                + f" Project analysis {analysis.name} will not run, set to cancelled"
            )

        elif to_analyse:
            #MW: Set unready analyses to analysis-ready, i.e. fix for hanabi
            if analysis.status in {"unready"}:
                analysis.status = "analysis-ready"
                ledger.update_analysis_in_project_analysis(analysis)
                click.echo(
                    click.style("●", fg="yellow")
                    + f"Project analysis {analysis.name} set to analysis-ready will be subitted on next pass"
                )
                continue

            if not throttle.can_submit():
                throttle.defer(analysis.name)
                click.echo(
                    click.style("●", fg="yellow")
                    + f" Deferring project analysis {analysis.name}: submission limit reached"
                )
                continue

            # Need to ensure a directory exists for these!
            project_analysis_dir = os.path.join(
                "checkouts",
                "project-analyses",
                subj_string,
            )
            if analysis.repository is None:
                analysis.repository = EventRepo.create(project_analysis_dir)
            else:
                if isinstance(analysis.repository, str):
                    if (
                        "git@" in analysis.repository
                        or "https://" in analysis.repository
                    ):
                        analysis.repository = EventRepo.from_url(
                            analysis.repository,
                            analysis.event.name,
                            directory=None,
                            update=update,
                        )
                    else:
                        analysis.repository = EventRepo.create(analysis.repository)

            click.echo(
                click.style("●", fg="green")
                + f" Submitting project analysis {analysis.name}"
            )
            pipe = analysis.pipeline
            try:
                pipe.build_dag(dryrun=dryrun)
            except PipelineException as e:
                logger.error(
                    "The pipeline failed to build a DAG file.",
                )
                logger.exception(e)
                click.echo(
                    click.style("●", fg="red") + f" Failed to submit {analysis.name}"
                )
            except ValueError:
                logger.info("Unable to submit an unbuilt project analysis")
                click.echo(
                    click.style("●", fg="red")
                    + f" Unable to submit {analysis.name} as it hasn't been built yet."
                )
                click.echo("Try running `asimov manage build` first.")
            try:
                accounting.check(analysis, dryrun=dryrun)
            except accounting.AccountingError as error:
                logger.error(str(error))
                click.echo(click.style("●", fg="red") + f" {error}")
                continue
            try:
                throttle.pace()
                cluster_id = pipe.submit_dag(dryrun=dryrun)
                throttle.record_submission()
                if not dryrun:
                    submitted_any = True
                    analysis.job_id = int(cluster_id)
                    click.echo(
                        click.style("●", fg="green") + f" Submitted {analysis.name}"
                    )
                    analysis.status = "running"
                    ledger.update_analysis_in_project_analysis(analysis)

                    # directly add the extra priority related if needed
                    if extra_prio:
                        job_id = analysis.scheduler["job id"]
                        extra_prio = 20
                        condor.change_job_priority(job_id, extra_prio, use_old=False)

            except Exception as e:
                if is_transient_submit_error(e):
                    # The scheduler is busy: leave this analysis ready, and
                    # stop submitting for this pass rather than marking it stuck.
                    throttle.halt()
                    throttle.defer(analysis.name)
                    click.echo(
                        click.style("●", fg="yellow")
                        + f" Scheduler busy, deferring {analysis.name}"
                    )
                    logger.warning(f"Deferred {analysis.name}: {e}")
                elif isinstance(e, PipelineException):
                    analysis.status = "stuck"
                    click.echo(
                        click.style("●", fg="red") + f" Unable to submit {analysis.name}"
                    )
                    logger.exception(e)
                    ledger.update_analysis_in_project_analysis(analysis)
                    ledger.save()
                    logger.error(
                        f"The pipeline failed to submit the DAG file to the cluster. {e}",
                    )
                else:
                    raise
            if not dryrun:
                # Update the ledger
                ledger.save()

        else:
            click.echo(
                click.style("●", fg="yellow")
                + f"Project analysis {analysis.name} not ready to submit"
            )

        # addition to see if we need to adjust the priority of a running job
        if running_and_requiring_priority_check:
            # enquire about the old priority
            try:
                current_prio = int(
                    condor.get_job_priority(analysis.meta["scheduler"]["job id"])
                )
            except TypeError:
                # can happen when the job has done running
                current_prio = 0

            # calculate the priority it is expected to have
            interested_pipelines = 0
            for old_analysis in analysis.meta['needs']:
                if old_analysis in interest_dict_project_analyses.keys():
                    if subj_string in interest_dict_project_analyses[old_analysis].keys():
                        if interest_dict_project_analyses[old_analysis][subj_string]["interest status"] is True:
                            interested_pipelines += 1
            if interested_pipelines < analysis.meta["needs settings"]["minimum"]:
                theoretical_prio = 0
            else:
                theoretical_prio = int((interested_pipelines-analysis.meta["needs settings"]["minimum"])*10)
            extra_prio = False
            if "extra priority" in analysis.meta["needs settings"].keys():
                extra_prio_pipeline = analysis.meta["needs settings"]["extra priority"]
                if extra_prio_pipeline in interest_dict_project_analyses.keys():
                    if subj_string in interest_dict_project_analyses[extra_prio_pipeline].keys():
                        extra_prio = interest_dict_project_analyses[extra_prio_pipeline][subj_string]["interest status"]
            if extra_prio:
                theoretical_prio += 20

            # check if we currently have the correct priority or if an adaptation is needed
            if theoretical_prio != current_prio:
                logger.info(
                    f"Adjusting priority of {analysis.name} from {current_prio} to {theoretical_prio}"
                )
                condor.change_job_priority(
                    analysis.meta["scheduler"]["job id"],
                    theoretical_prio,
                    use_old=False,
                )

    # deal with single event analysis to also allow for same prior set up
    interest_dict_single_analysis = {}
    for ev in ledger.get_event(event):
        if ev.name not in interest_dict_single_analysis.keys():
            interest_dict_single_analysis[ev.name] = {}
        productions = ev.get_all_latest()
        for production in productions:
            if production.name not in interest_dict_single_analysis[ev.name].keys():
                # default value is false to not start the run if the production is not completed
                interest_dict_single_analysis[ev.name][production.name] = {'interest status' : False,
                                                                           'done' : False}
                if "interest status" in production.meta.keys():
                    interest_dict_single_analysis[ev.name][production.name] = production.meta["interest status"]
                if production.status in {"finished", "uploaded"}:
                    interest_dict_single_analysis[ev.name][production.name]['done'] = True
    
    for event in ledger.get_event(event):
        ready_productions = event.get_all_latest()
        for production in ready_productions:
            logger.info(f"{event.name}/{production.name}")
            if production.status.lower() in {
                "running",
                "stuck",
                "wait",
                "processing",
                "uploaded",
                "finished",
                "manual",
                "cancelled",
                "stopped",
            }:
                if dryrun:
                    click.echo(
                        click.style("●", fg="yellow")
                        + f" {production.name} is marked as {production.status.lower()} so no action will be performed"
                    )
                continue

            # For SubjectAnalysis, check if all source analyses are finished
            from asimov.analysis import SubjectAnalysis
            if isinstance(production, SubjectAnalysis):
                if not production.source_analyses_ready():
                    if dryrun:
                        click.echo(
                            click.style("●", fg="yellow")
                            + f" {production.name} is waiting on source analyses to finish"
                        )
                    continue

            if report_unresolved_needs(production, logger):
                continue

            if not throttle.can_submit():
                throttle.defer(f"{event.name}/{production.name}")
                click.echo(
                    click.style("●", fg="yellow")
                    + f" Deferring {event.name}/{production.name}: submission limit reached"
                )
                continue

            if production.status.lower() == "restart":
                pipe = production.pipeline
                try:
                    pipe.clean(dryrun=dryrun)
                except PipelineException as e:
                    logger.error("The pipeline failed to clean up after itself.")
                    logger.exception(e)
                try:
                    accounting.check(production, dryrun=dryrun)
                except accounting.AccountingError as error:
                    logger.error(str(error))
                    click.echo(click.style("●", fg="red") + f" {error}")
                    continue
                try:
                    throttle.pace()
                    pipe.submit_dag(dryrun=dryrun)
                except Exception as e:
                    if not is_transient_submit_error(e):
                        raise
                    # The scheduler is busy: leave the analysis to restart
                    # on a later pass and stop submitting for this pass.
                    throttle.halt()
                    throttle.defer(f"{event.name}/{production.name}")
                    click.echo(
                        click.style("●", fg="yellow")
                        + f" Scheduler busy, deferring {event.name}/{production.name}"
                    )
                    logger.warning(f"Deferred {production.name}: {e}")
                    continue
                throttle.record_submission()
                submitted_any = submitted_any or not dryrun
                click.echo(
                    click.style("●", fg="green")
                    + f" Resubmitted {production.event.name}/{production.name}"
                )
                production.status = "running"
                if not dryrun:
                    ledger.update_event(event)
            else:
                pipe = production.pipeline

                dag_built = False
                try:
                    pipe.build_dag(dryrun=dryrun)
                    dag_built = True
                except PipelineException as e:
                    logger.error(
                        "failed to build a DAG file.",
                    )
                    logger.exception(e)
                    click.echo(
                        click.style("●", fg="red")
                        + f" Unable to submit {production.name}"
                    )
                except ValueError:
                    logger.info("Unable to submit an unbuilt production")
                    click.echo(
                        click.style("●", fg="red")
                        + f" Unable to submit {production.name} as it hasn't been built yet."
                    )
                    click.echo("Try running `asimov manage build` first.")
                if not dag_built:
                    continue
                try:
                    accounting.check(production, dryrun=dryrun)
                except accounting.AccountingError as error:
                    logger.error(str(error))
                    click.echo(click.style("●", fg="red") + f" {error}")
                    continue
                try:
                    throttle.pace()
                    cluster_id = pipe.submit_dag(dryrun=dryrun)
                    throttle.record_submission()
                    if not dryrun:
                        submitted_any = True
                        # cluster_id may be a scalar or a sequence; normalize it
                        if isinstance(cluster_id, (list, tuple)):
                            job_id_value = cluster_id[0]
                        else:
                            job_id_value = cluster_id
                        production.job_id = int(job_id_value)
                        click.echo(
                            click.style("●", fg="green")
                            + f" Submitted {production.event.name}/{production.name}"
                        )
                        production.status = "running"
                        # Persist straight away so a crash later in the
                        # pass can't lose the job id of a submitted DAG.
                        ledger.update_event(event)

                except Exception as e:
                    if is_transient_submit_error(e):
                        # The scheduler is busy: leave the analysis ready
                        # and stop submitting for this pass.
                        throttle.halt()
                        throttle.defer(f"{event.name}/{production.name}")
                        click.echo(
                            click.style("●", fg="yellow")
                            + f" Scheduler busy, deferring {event.name}/{production.name}"
                        )
                        logger.warning(f"Deferred {production.name}: {e}")
                    elif isinstance(e, PipelineException):
                        production.status = "stuck"
                        click.echo(
                            click.style("●", fg="red")
                            + f" Unable to submit {production.name}"
                        )
                        logger.exception(e)
                        ledger.update_event(event)
                        logger.error(
                            f"The pipeline failed to submit the DAG file to the cluster. {e}",
                        )
                    else:
                        raise

    if not dryrun and submitted_any:
        # Refresh the condor job list once per pass (only when using HTCondor),
        # rather than querying the whole queue after every submission.
        from asimov import config as _cfg
        if _cfg.get("scheduler", "type", fallback="htcondor") == "htcondor":
            condor.CondorJobList(force_refresh=True)

    if throttle.limited or throttle.deferred:
        click.echo(throttle.summary())

    # Read by ``asimov monitor --chain``, which runs this more than once in a
    # pass and keeps to the per-pass limit across the runs. (It is ignored when
    # this is run from the command line.)
    return throttle.submitted


@click.option(
    "--event",
    "event",
    default=None,
    help="The event which the ledger should be returned for, optional.",
)
@click.option(
    "--update",
    "update",
    default=False,
    help="Force the git repos to be pulled before submission occurs.",
)
@click.option(
    "--dryrun",
    "-d",
    "dryrun",
    is_flag=True,
    default=False,
    help="Print all commands which will be executed without running them",
)
@click.option(
    "--max-submit",
    "max_submit",
    type=int,
    default=None,
    help="Submit at most this many analyses in this pass "
    "(overrides [scheduler] max_submit_per_pass).",
)
@manage.command()
def submit(event, update, dryrun, max_submit):
    """
    Submit the run configuration files for a given event for jobs which are ready to run.
    If no event is specified then all of the events will be processed.

    Submissions are throttled by the [scheduler] max_queued,
    max_submit_per_pass and submit_interval settings: analyses which don't
    fit in the budget are left ready and picked up by a later pass.
    """
    # The return value is read by ``asimov monitor --chain``.
    return submit_analyses(
        event=event, update=update, dryrun=dryrun, max_submit=max_submit
    )


@click.option(
    "--event",
    "event",
    default=None,
    help="The event which the ledger should be returned for, optional.",
)
@click.option(
    "--update",
    "update",
    default=False,
    help="Force the git repos to be pulled before submission occurs.",
)
@manage.command()
def results(event, update):
    """
    Find all available results for a given event.
    """
    for event in ledger.get_event(event):
        click.secho(f"{event.name}")
        for production in event.productions:
            click.echo(f"\t- {production.name}")
            try:
                for result, meta in production.results().items():
                    click.echo(
                        f"- {production.event.name}/{production.name}/{result}, {production.results(result)}"
                    )
            except Exception:
                click.echo("\t  (No results available)")


@click.option(
    "--event",
    "event",
    default=None,
    help="The event which the ledger should be returned for, optional.",
)
@click.option(
    "--update",
    "update",
    default=False,
    help="Force the git repos to be pulled before submission occurs.",
)
@click.option("--root", "root")
@manage.command()
def resultslinks(event, update, root):
    """
    Find all available results for a given event.
    """
    for event in ledger.get_event(event):
        click.secho(f"{event.name}")
        for production in event.productions:
            try:
                for result, meta in production.results().items():
                    print(
                        f"{production.event.name}/{production.name}/{result}, {production.results(result)}"
                    )
                    pathlib.Path(
                        os.path.join(root, production.event.name, production.name)
                    ).mkdir(parents=True, exist_ok=True)
                    os.symlink(
                        f"{production.results(result)}",
                        f"{root}/{production.event.name}/{production.name}/{result.split('/')[-1]}",
                    )
            except AttributeError:
                pass
