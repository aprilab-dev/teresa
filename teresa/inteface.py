import os
import ast
import json

from teresa.slcStack.dorisSlcStack import dorisSlcStack
from teresa.slcStack.snapSlcStack import snapSlcStack  

from teresa.coregistion.dorisCoregistion import dorisCoregistion
from teresa.coregistion.snapCoregistion import snapCoregistion


def load_parameters(parms_path):
    """Load a Teresa parameter file without executing arbitrary Python code."""
    with open(parms_path, "r", encoding="utf-8") as inp:
        content = inp.read()

    try:
        parms = json.loads(content)
    except json.JSONDecodeError:
        # Keep compatibility with legacy Teresa files that use Python literals.
        parms = ast.literal_eval(content)

    if not isinstance(parms, dict):
        raise ValueError("The parameter file must contain a mapping/object.")
    return parms

def createSlcStack(parms_path):
    """
    Create a stack of SLC images from the given parameters.
    
    Parameters:
        parms_path (dict): A dictionary containing the parameters for creating the SLC stack.
    
    Returns:
        None
    """
    
    parms = load_parameters(parms_path)
    
    parms_file_name = 'snap.parms' if backend(parms_path, parms) == 'snap' else 'doris.parms'

    if parms_file_name == 'snap.parms':
        return snapSlcStack(parms)
    elif parms_file_name == 'doris.parms':
        return dorisSlcStack(parms)
    else:
        raise ValueError("The specified filename is incorrect. Please verify and try again.")



def createCoregistion(parms_path, slc_stack):
    """
    Create a coregistration object from the given parameters.
    
    Parameters:
        params (dict): A dictionary containing the parameters for creating the coregistration object.
    
    Returns:
        None
    """
    
    parms = load_parameters(parms_path)
    
    parms_file_name = 'snap.parms' if backend(parms_path, parms) == 'snap' else 'doris.parms'

    if parms_file_name == 'snap.parms':
        return snapCoregistion(parms, slc_stack)
    elif parms_file_name == 'doris.parms':
        return dorisCoregistion(parms, slc_stack)
    else:
        raise ValueError("The specified filename is incorrect. Please verify and try again.")


def backend(parms_path, params):
    value = params.get("processor", "snap" if os.path.basename(parms_path) == "snap.parms" else "doris")
    if value not in ("doris", "snap"):
        raise ValueError("processor must be doris or snap")
    return value


def workflow(parms_path, params, requested=None):
    value = params.get("workflow")
    if value and requested and value != requested:
        raise ValueError("--stage conflicts with workflow in parameter file")
    value = requested or value
    if value is None and backend(parms_path, params) == "snap":
        return "coregister"
    if value not in ("coregister", "interferometry"):
        raise ValueError("Choose a split parameter file, or explicitly use --stage coregister / --stage interferometry with a legacy file")
    if value == "interferometry" and backend(parms_path, params) != "doris":
        raise ValueError("Split interferometry is currently supported for DORIS only")
    return value


def createCoregisteredStack(parms_path, log=True):
    from teresa.slcStack.dorisCoregisteredStack import dorisCoregisteredStack
    return dorisCoregisteredStack(load_parameters(parms_path), log=log)


def createInterferograms(parms_path, coregistered_stack):
    from teresa.coregistion.dorisInterferometry import dorisInterferometry
    return dorisInterferometry(load_parameters(parms_path), coregistered_stack)


def validate_workflow(parms_path, requested=None):
    from teresa.processor.postprocess import validate_postprocess_config, resolve_executable
    params = load_parameters(parms_path)
    stage = workflow(parms_path, params, requested)
    stack = params.get("stack_parameters", {})
    for key in ("work_dir", "masterDate"):
        if not stack.get(key):
            raise ValueError("Missing stack_parameters." + key)
    if backend(parms_path, params) == "doris":
        executable = os.getenv("STACK_BUILDER_DORIS", params.get("doris_path", ""))
        if not executable or resolve_executable(executable) is None:
            raise FileNotFoundError("DORIS executable not found: " + executable)
    if stage == "coregister":
        if not os.path.isdir(stack.get("data_dirs", "")):
            raise FileNotFoundError("stack_parameters.data_dirs must be an existing source directory")
    else:
        registered = createCoregisteredStack(parms_path, log=False)
        validate_postprocess_config(params, check_dependencies=True)
        from teresa.coregistion.pair_workspace import pair_output_directory
        pairs = pair_output_directory(registered.workspace, params)
        if params.get("pair_grid", "common") == "common":
            from teresa.coregistion.common_interferometry import CommonGridInterferometry
            job = createInterferograms(parms_path, registered)
            CommonGridInterferometry(job, pairs, resolve_executable(executable), [])
    return stage
