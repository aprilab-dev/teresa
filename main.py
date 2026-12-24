"""Run either DORIS coregistration or interferometry, explicitly."""
import argparse
import sys
from teresa.inteface import (createSlcStack, createCoregistion, load_parameters,
    createCoregisteredStack, createInterferograms, workflow, validate_workflow)


def coregister(parms_path):
    slc_stack = createSlcStack(parms_path)
    coregistration = createCoregistion(parms_path, slc_stack)
    coregistration.run()


# Formation of interferograms from existing coregistration products.
def interferometry(parms_path):
    coregistered_stack = createCoregisteredStack(parms_path)
    interferograms = createInterferograms(parms_path, coregistered_stack)
    interferograms.run()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('parms_path', help='doris_coregister.parms or doris_interferometry.parms')
    parser.add_argument('--stage', choices=['coregister','interferometry'], help='Explicit stage for legacy parameter files')
    parser.add_argument('--validate', action='store_true', help='Check the selected stage without running processing')
    args = parser.parse_args(argv)
    try:
        params = load_parameters(args.parms_path)
        stage = workflow(args.parms_path, params, args.stage)
        if args.validate:
            validate_workflow(args.parms_path, args.stage)
            print('Parameter validation succeeded (%s): %s' % (stage, args.parms_path))
            return 0
    except (ValueError, FileNotFoundError, KeyError) as exc:
        print('Parameter error: %s' % exc, file=sys.stderr)
        return 2
    print('Running TERESA stage: ' + stage, flush=True)
    if stage == 'coregister':
        coregister(args.parms_path)
    else:
        interferometry(args.parms_path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
