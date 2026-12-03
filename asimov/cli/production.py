from copy import copy

import click
import yaml

from asimov import config
from asimov import current_ledger as ledger

from asimov.storage import Store


@click.group()
def production():
    """
    Commands to handle productions.
    """
    pass


@production.command(
    context_settings={"ignore_unknown_options": True},
    help="Removed: add analyses with `asimov apply`.",
)
@click.argument("arguments", nargs=-1, type=click.UNPROCESSED)
def create(arguments):
    """
    Say how to add an analysis. The command which was here could not.
    """
    raise click.ClickException(
        "`asimov production create` never worked and has been removed. "
        "Describe the analysis in a blueprint and add it with "
        "`asimov apply -f analysis.yaml -e EVENT`."
    )


@click.option(
    "--status",
    "-s",
    default=None,
    help="Change the run status. Options: ready | wait | stuck | stop | cancelled",
)
@click.argument("production")
@click.argument("event")
@production.command()
def set(event, production, status):
    """
    Set or update properties such as the status of a production.
    Note that some properties cannot be updated once the production is being run,
    and you should create a new production instead.
    """
    event = ledger.get_event(event=event)[0]
    production = [
        production_o
        for production_o in event.productions
        if production_o.name == production
    ][0]

    accepted_states = {"ready", "wait", "stuck", "stop", "cancelled"}
    if status:
        if status in accepted_states:
            production.status = status
            if config.get("ledger", "engine") == "yamlfile":
                ledger.events[event.name] = event.to_dict()
                ledger.save()
            else:
                ledger.update_event(event)
            click.echo(
                click.style("●", fg="green")
                + f" {production.name} status updated to {status}"
            )
        else:
            click.echo(
                click.style("●", fg="red")
                + f" Unable to change the state of {production.name} to {status}."
            )


@click.argument("production")
@click.argument("event")
@production.command()
def show(event, production):
    """
    Show the entire metadata for a given production.
    """
    event = ledger.get_event(event=event)[0]
    production = [
        production_o
        for production_o in event.productions
        if production_o.name == production
    ][0]

    meta = copy(production.meta)
    meta.pop("ledger")
    output = yaml.dump(meta, default_flow_style=False)
    click.echo_via_pager(output)


@click.option("--file", "file", default=None)
@click.argument("production")
@click.argument("event")
@production.command()
def results(event, production, file, hash=None):
    """
    Fetch or list the results of a production.
    """
    event = ledger.get_event(event)[0]
    production = [
        production_o
        for production_o in event.productions
        if production_o.name == production
    ][0]
    store = Store(root=config.get("storage", "directory"))

    if not file:
        try:
            items = store.manifest.list_resources(event.name, production.name).items()
            click.secho(f"{'Resource':30} {'Hash':32} {'UUID':32}")
            click.secho("-" * 96)
            for resource, details in items:
                click.secho(f"{resource:30} {details['hash']:32} {details['uuid']:32}")
        except KeyError:
            click.secho("There are no results for this production.")
    else:
        try:
            click.echo(store.fetch_file(event, production, file, hash))
        except FileNotFoundError:
            click.secho(f"{file} could not be found for this production.")
