"""Coherence thresholding before SNAPHU, with resumable provenance.

SNAPHU byte masks apply during primary optimization after initialization.
Disconnected retained regions can have independent 2*pi offsets.
"""
from __future__ import annotations
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

import numpy as np
from teresa.processor.postprocess import parse_result_section, product_shape, data_output_path

META = 'unwrap_mask.json'
MASK = 'unwrap_valid_mask.raw'
MASKED = 'filtered_interferogram.masked.raw'
CORR = 'unwrap_coherence.masked.raw'
VERSION = 1


def atomic_json(path, data):
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding='utf-8')
    os.replace(temp, path)


def is_enabled(params):
    value = params.get('unwrap', {}).get('coherence_mask', {}).get('enabled', False)
    return value.lower() in ('true', '1', 'on', 'yes') if isinstance(value, str) else bool(value)


def validate_config(params):
    if not is_enabled(params):
        return
    threshold = float(params['unwrap']['coherence_mask'].get('threshold', .3))
    if not np.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError('unwrap.coherence_mask.threshold must be finite and in [0,1]')
    nodata = float(params.get('los', {}).get('input_nodata', -999))
    if not np.isfinite(nodata):
        raise ValueError('los.input_nodata must be finite for masked unwrap')
    if str(params['unwrap'].get('UW_OUT_FORMAT','REAL4')).upper() not in ('REAL4','R4'):
        raise ValueError('Coherence mask requires REAL4 unwrapped output')


def within_pair(pair, name):
    path = (pair / name).resolve()
    if pair.resolve() not in path.parents:
        raise ValueError('Generated output must be inside pair directory: '+str(path))
    return path


def describe_inputs(pair, params):
    validate_config(params)
    filtered = parse_result_section(pair/'coreg.out','filtphase')
    coherent = parse_result_section(pair/'coreg.out','coherence')
    shape = product_shape(filtered)
    if product_shape(coherent) != shape:
        raise ValueError('Filtered phase/coherence grid shape mismatch')
    for key in ['First_line_(w.r.t._original_master)','Last_line_(w.r.t._original_master)',
                'First_pixel_(w.r.t._original_master)','Last_pixel_(w.r.t._original_master)',
                'Multilookfactor_azimuth_direction','Multilookfactor_range_direction']:
        if filtered.get(key) != coherent.get(key):
            raise ValueError('Filtered phase/coherence grid mismatch: '+key)
    if filtered.get('Data_output_format') != 'complex_real4' or coherent.get('Data_output_format') != 'real4':
        raise ValueError('Mask requires complex_real4 interferogram and real4 coherence')
    source = data_output_path(pair,filtered).resolve()
    coherence = (pair/str(params['unwrap'].get('UW_SNAPHU_COH','coherence.raw'))).resolve()
    if coherence != data_output_path(pair,coherent).resolve():
        raise ValueError('UW_SNAPHU_COH must match the coherence product in coreg.out')
    files=[]
    for path,size in [(source,np.prod(shape)*8),(coherence,np.prod(shape)*4)]:
        st=path.stat()
        if st.st_size != size:
            raise ValueError('Wrong raster size: '+str(path))
        files.append(dict(path=str(path),size=st.st_size,mtime_ns=st.st_mtime_ns))
    threshold=float(params['unwrap']['coherence_mask'].get('threshold',.3))
    info=dict(version=VERSION, shape=list(shape), threshold=threshold, inputs=files,
              unwrap_config=params['unwrap'], nodata=float(params.get('los',{}).get('input_nodata',-999)))
    signature=hashlib.sha256(json.dumps(info,sort_keys=True).encode()).hexdigest()
    return source,coherence,shape,dict(info,signature=signature)


def valid_pixels(interferogram, coherence, threshold):
    return (np.isfinite(interferogram) & (np.abs(interferogram)>0) &
            np.isfinite(coherence) & (coherence>=threshold) & (coherence>=0) & (coherence<=1))


def prepare_mask(pair, params):
    source,coherence,shape,info=describe_inputs(pair,params)
    image=np.memmap(source,dtype='complex64',mode='r',shape=shape)
    coh=np.memmap(coherence,dtype='float32',mode='r',shape=shape)
    retained=0
    outputs=[pair/MASK,pair/MASKED,pair/CORR]
    temps=[p.with_suffix(p.suffix+'.tmp') for p in outputs]
    try:
        with temps[0].open('wb') as fm,temps[1].open('wb') as fi,temps[2].open('wb') as fc:
            for start in range(0,shape[0],256):
                a=image[start:start+256];c=coh[start:start+256]
                valid=valid_pixels(a,c,info['threshold'])
                retained+=int(valid.sum())
                valid.astype('uint8').tofile(fm)
                np.where(valid,a,np.complex64(0)).astype('complex64').tofile(fi)
                np.where(valid,c,np.float32(0)).astype('float32').tofile(fc)
        if not retained:
            raise ValueError('No pixels survive coherence threshold; existing results retained')
        for temp,out in zip(temps,outputs):
            os.replace(temp,out)
    finally:
        for temp in temps:
            if temp.exists():temp.unlink()
    info.update(retained_pixels=retained,total_pixels=int(np.prod(shape)),
                retained_fraction=retained/int(np.prod(shape)),mask_file=MASK,masked_interferogram=MASKED,
                snaphu_mask_semantics='Mask applied after initialization, during primary optimization')
    return info


def clear_unwrap_state(pair):
    file=pair/'coreg.out'
    content=file.read_text()
    content=re.sub(r'(?m)^([ \t]*unwrap:[ \t]*)[01][ \t]*$',r'\g<1>0',content)
    content=re.sub(r'\*_Start_unwrap:.*?\*\s*End_unwrap:_NORMAL','',content,flags=re.S)
    file.write_text(content)


def archive_results(pair,params):
    """Preserve old products before invalidating only unwrap and dependents."""
    stamp=dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    backup=pair/'unwrap_history'/stamp
    backup.mkdir(parents=True)
    shutil.copyfile(pair/'coreg.out',backup/'coreg.out')
    paths=[within_pair(pair,params['unwrap'].get('UW_OUT_FILE','unwrapped_phase.raw')),
           within_pair(pair,params.get('los',{}).get('output_file','los_displacement.raw')),
           pair/META]
    paths.append(paths[1].with_suffix(paths[1].suffix+'.json'))
    geodir=within_pair(pair,params.get('geotiff',{}).get('output_dir','geocoded'))
    paths += [geodir/name for name in ['filtered_amplitude.tif','filtered_phase.tif','unwrapped_phase.tif','los_displacement.tif']]
    for path in paths:
        if path.exists():
            dest=backup/path.relative_to(pair)
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.move(str(path),str(dest))
    clear_unwrap_state(pair)
    (backup/'README.txt').write_text('Prior unwrap and dependent products preserved before changing coherence mask settings. Filtered source, coherence, DEM and LUT remain unchanged.\n')
    return backup


def invalidate_disabled_mask(pair,params):
    pair=Path(pair).resolve()
    if (pair/META).exists() and not is_enabled(params):
        archive_results(pair,params)


SHIM = '''#!__PYTHON__
import json, pathlib, subprocess, sys
job=json.loads(pathlib.Path(__file__).with_name("job.json").read_text())
args=sys.argv[1:]
# Some Core builds emit empty optional mask/component arguments and config
# entries. Normalize only those empty entries; keep all populated settings.
original_args=list(args)
args=[a for i,a in enumerate(args) if not
      (a in ("-M","-g") and (i+1==len(args) or args[i+1].startswith("-")))]
cleaned_configs=[]
for i,a in enumerate(args[:-1]):
    if a=="-f":
        config=pathlib.Path(args[i+1])
        lines=config.read_text().splitlines(keepends=True)
        clean=[line for line in lines if line.strip() not in ("BYTEMASKFILE","CONNCOMPFILE")]
        if clean!=lines:
            normalized=config.with_name(config.stem+".masked"+config.suffix)
            normalized.write_text("".join(clean))
            args[i+1]=str(normalized)
            cleaned_configs.append(str(normalized))
matches=[i for i,a in enumerate(args) if pathlib.Path(a).resolve()==pathlib.Path(job["source"])]
if len(matches)!=1:
    raise RuntimeError("Cannot identify DORIS interferogram argument")
args[matches[0]]=job["masked"]
args += ["-M",job["mask"],"-c",job["coherence"],"-o",job["output"]]
record={"command":[job["executable"]]+args,"original_arguments":original_args,
        "normalized_config_files":cleaned_configs}
try:
    record["returncode"]=subprocess.call(record["command"])
finally:
    pathlib.Path(job["audit"]).write_text(json.dumps(record,indent=2))
sys.exit(record["returncode"])
'''


def run_masked_unwrap(processor,pair,executable):
    pair=Path(pair).resolve();params=processor.params
    source,_,shape,description=describe_inputs(pair,params)
    output=within_pair(pair,params['unwrap'].get('UW_OUT_FILE','unwrapped_phase.raw'))
    old=json.loads((pair/META).read_text()) if (pair/META).exists() else {}
    if (old.get('signature')==description['signature'] and processor._process_complete(str(pair/'coreg.out'),'unwrap')
        and output.exists() and output.stat().st_size==int(np.prod(shape))*4
        and old.get('output_mtime_ns')==output.stat().st_mtime_ns
        and (pair/MASK).exists() and (pair/MASK).stat().st_size==int(np.prod(shape))
        and (pair/MASKED).exists() and (pair/MASKED).stat().st_size==int(np.prod(shape))*8
        and (pair/CORR).exists() and (pair/CORR).stat().st_size==int(np.prod(shape))*4):
        return True
    info=prepare_mask(pair,params)  # validate fully before archiving prior results
    backup=archive_results(pair,params)
    audit=pair/'snaphu_mask_command.json'
    if audit.exists():shutil.move(str(audit),str(backup/audit.name))
    job=dict(source=str(source),masked=str(pair/MASKED),mask=str(pair/MASK),
             coherence=str(pair/CORR),output=str(output),executable=str(Path(executable).resolve()),audit=str(audit))
    try:
        with tempfile.TemporaryDirectory(prefix='.snaphu_mask_') as folder:
            folder=Path(folder)
            (folder/'job.json').write_text(json.dumps(job))
            shim=folder/'snaphu'
            shim.write_text(SHIM.replace('__PYTHON__',sys.executable))
            shim.chmod(0o700)
            status=processor._doris('../dorisin/unwrap.dorisin',extra_path=str(folder))
        record=json.loads(audit.read_text()) if audit.exists() else {}
        if (status!=0 or record.get('returncode')!=0
            or not processor._process_complete(str(pair/'coreg.out'),'unwrap')
            or not processor._unwrap_output_valid(str(pair))):
            raise RuntimeError('Masked SNAPHU failed; see doris.log and snaphu_mask_command.json')
        phase=np.memmap(output,dtype='float32',mode='r+',shape=shape)
        mask=np.memmap(pair/MASK,dtype='uint8',mode='r',shape=shape)
        count=0
        for start in range(0,shape[0],256):
            block=phase[start:start+256];valid=(mask[start:start+256]!=0)&np.isfinite(block)
            count+=int(valid.sum())
            block[~valid]=info['nodata']
        phase.flush();del phase,mask
        if count==0:raise RuntimeError('SNAPHU returned no finite retained output pixels')
        info.update(completed=dt.datetime.now().astimezone().isoformat(),output_mtime_ns=output.stat().st_mtime_ns,
                    finite_retained_output_pixels=count,backup=str(backup))
        atomic_json(pair/META,info)
        print('Coherence mask: threshold=%.3f; retained %d/%d (%.2f%%)' %
              (info['threshold'],info['retained_pixels'],info['total_pixels'],info['retained_fraction']*100),flush=True)
    except BaseException:
        clear_unwrap_state(pair)
        raise
    return False
