"""Command-line wrappers for the two independent workflows."""
import click
from teresa.inteface import (load_parameters, workflow, validate_workflow,
    createSlcStack, createCoregistion, createCoregisteredStack, createInterferograms)

@click.group()
def cli():
    pass

def execute(path,stage):
    try:
        workflow(path,load_parameters(path),stage)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if stage == 'coregister':
        createCoregistion(path,createSlcStack(path)).run()
    else:
        createInterferograms(path,createCoregisteredStack(path)).run()

@cli.command()
@click.option('--parms_path',required=True,type=click.Path(exists=True,dir_okay=False,resolve_path=True))
def coregister(parms_path):
    """Run coregistration through resampling only."""
    execute(parms_path,'coregister')

@cli.command()
@click.option('--parms_path',required=True,type=click.Path(exists=True,dir_okay=False,resolve_path=True))
def interferometry(parms_path):
    """Run interferometry using existing coregistration results."""
    execute(parms_path,'interferometry')

@cli.command('validate')
@click.option('--parms_path',required=True,type=click.Path(exists=True,dir_okay=False,resolve_path=True))
@click.option('--stage',type=click.Choice(['coregister','interferometry']))
def validate(parms_path,stage):
    """Check only the selected workflow and its dependencies."""
    try:
        actual=validate_workflow(parms_path,stage)
    except (ValueError,FileNotFoundError,KeyError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo('Parameter validation succeeded (%s): %s'%(actual,parms_path))
