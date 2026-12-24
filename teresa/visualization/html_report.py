"""Incremental, offline HTML previews for DORIS products.

CLI: python -m teresa.visualization.html_report --params templates/doris.parms --all
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import warnings

VERSION = '1.4.2'
RENDER_VERSION = '1.1.0'
TEXTBOOK_RENDER_VERSION = '1.3.0'
RESULT_RENDER_VERSION = '1.4.1'
TEXTBOOK_KINDS = {'coherence', 'unwrapped', 'los'}
RESULT_LIMITS = {'unwrapped': 30., 'los': 500.}
PAIR_NAME = re.compile(r'([0-9]{8})_([0-9]{8})')
STAGES = [
    ('interfero', '原始干涉图', 'Interferogram'),
    ('coherence', '相干性', 'Coherence'),
    ('subtrrefpha', '去平地相位', 'Flat-earth removed'),
    ('subtrrefdem', '去地形相位', 'Topographic phase removed'),
    ('large_look', '大视数低频校正', 'Large-look phase correction'),
    ('filtphase', 'Goldstein 滤波', 'Filtered interferogram'),
    ('unwrap', '相位解缠', 'Unwrapped phase'),
    ('los', 'LOS 位移', 'Line-of-sight displacement'),
    ('geocode', '地理定位查找表', 'Geolocation lookup tables'),
    ('geotiff', '地理编码结果', 'Geocoded products'),
]
SECTIONS = {'interfero': 'interfero', 'coherence': 'coherence',
            'subtrrefpha': 'subtr_refphase', 'subtrrefdem': 'subtr_refdem',
            'filtphase': 'filtphase', 'unwrap': 'unwrap'}


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.'+path.name, dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            if callable(data):
                data(stream)
            else:
                stream.write(data if isinstance(data, bytes) else data.encode('utf-8'))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def enabled(value):
    return value.lower() not in ('false', '0', 'off', 'no') if isinstance(value, str) else bool(value)


def section(pair, name):
    from teresa.processor.postprocess import parse_result_section, product_shape, data_output_path
    fields = parse_result_section(pair/'coreg.out', name)
    return data_output_path(pair, fields), product_shape(fields), fields['Data_output_format'].lower()


def products(pair, stage, params):
    """Describe sources without loading raster arrays."""
    if stage == 'large_look':
        _, shape, _ = section(pair, 'subtr_refdem')
        return [
            dict(path=str(pair/name), shape=shape, dtype='complex64', kind='wrapped', label=label)
            for name, label in (
                ('large_look_low_frequency.raw', '估计的低频相位'),
                ('large_look_corrected.raw', '校正后包裹相位'),
            )
        ]
    if stage in SECTIONS:
        path, shape, fmt = section(pair, SECTIONS[stage])
        is_complex = stage not in ('coherence', 'unwrap')
        expected = 'complex_real4' if is_complex else 'real4'
        if fmt != expected:
            raise ValueError('Unsupported format %s; expected %s' % (fmt, expected))
        kind = 'wrapped' if is_complex else ('coherence' if stage == 'coherence' else 'unwrapped')
        labels = {'subtrrefpha': '去平地后包裹相位', 'subtrrefdem': '去地形后包裹相位'}
        label = labels.get(stage, {'wrapped': '相位', 'coherence': '相干性', 'unwrapped': '解缠相位'}[kind])
        items = [dict(path=str(path.resolve()), shape=shape, dtype='complex64' if is_complex else 'float32',
                      kind=kind, label=label)]
        if stage in ('interfero', 'filtphase'):
            items.append(dict(items[0], kind='amplitude', label='幅度'))
        if stage == 'unwrap':
            items[0]['nodata'] = float(params.get('los', {}).get('input_nodata', -999))
            metadata = pair/'unwrap_mask.json'
            if metadata.exists():
                mask_info = json.loads(metadata.read_text())
                threshold = mask_info['threshold']
                items[0]['label'] = '解缠相位（相干性 ≥ %s）' % threshold
                items.extend([
                    dict(path=str(pair/'filtered_interferogram.masked.raw'), shape=shape,
                         dtype='complex64', kind='wrapped', label='筛选后的输入相位'),
                    dict(path=str(pair/'unwrap_valid_mask.raw'), shape=shape,
                         dtype='uint8', kind='mask', label='保留掩膜（相干性 ≥ %s）' % threshold),
                ])
        return items
    if stage == 'los':
        _, shape, _ = section(pair, 'unwrap')
        config = params.get('los', {})
        return [dict(path=str(pair/str(config.get('output_file', 'los_displacement.raw'))),
                     shape=shape, dtype='float32', kind='los', label='LOS 位移', nodata=float(config.get('nodata', -999)))]
    if stage == 'geocode':
        # LUT grid follows the multilooked DEM product, not an assumed unwrap grid.
        _, shape, _ = section(pair, 'comp_refdem')
        return [dict(path=str(pair.parent/name), shape=shape, dtype='float32', kind=kind, label=label)
                for name, kind, label in [('lat.raw', 'latitude', '纬度查找表'), ('lon.raw', 'longitude', '经度查找表')]]
    if stage == 'geotiff':
        folder = pair/str(params.get('geotiff', {}).get('output_dir', 'geocoded'))
        return [dict(path=str(folder/name), tiff=True, kind=kind, label=label)
                for name, kind, label in [('filtered_phase.tif', 'wrapped', '滤波相位'),
                    ('unwrapped_phase.tif', 'unwrapped', '解缠相位'),
                    ('los_displacement.tif', 'los', 'LOS 位移'),
                    ('filtered_amplitude.tif', 'amplitude', '幅度')]]
    raise ValueError('Unknown stage: '+stage)


def sample_product(item, max_side, byte_order='native'):
    import numpy as np
    path = Path(item['path'])
    if item.get('tiff'):
        import rasterio
        from rasterio.enums import Resampling
        with rasterio.open(path) as ds:
            rows, cols = ds.shape
            stride = max(1, math.ceil(max(rows, cols)/max_side))
            array = ds.read(1, out_shape=(math.ceil(rows/stride), math.ceil(cols/stride)),
                            masked=True, resampling=Resampling.nearest).astype('float32').filled(np.nan)
            # Current exporter produces north-up EPSG:4326. Reject rotated grids
            # instead of assigning misleading longitude/latitude axes.
            if ds.transform.b or ds.transform.d or not ds.crs or ds.crs.to_epsg() != 4326:
                raise ValueError('Preview requires north-up EPSG:4326 GeoTIFF')
            extent = [ds.bounds.left, ds.bounds.right, ds.bounds.bottom, ds.bounds.top]
            axes = ['Longitude (degrees)', 'Latitude (degrees)']
            crs = str(ds.crs)
    else:
        rows, cols = item['shape']
        if rows <= 0 or cols <= 0:
            raise ValueError('Invalid raster shape')
        dtype = np.dtype(item['dtype']).newbyteorder({'native': '=', 'little': '<', 'big': '>'}[byte_order])
        expected = rows*cols*dtype.itemsize
        if path.stat().st_size != expected:
            raise ValueError('%s: %s bytes; expected %s' % (path.name, path.stat().st_size, expected))
        stride = max(1, math.ceil(max(rows, cols)/max_side))
        mapped = np.memmap(path, dtype=dtype, mode='r', shape=(rows, cols))
        array = np.array(mapped[::stride, ::stride], copy=True)
        del mapped
        extent = [0, cols, rows, 0]
        axes = ['Range pixel (product grid)', 'Azimuth line (product grid)']
        crs = 'Radar grid'
    if np.iscomplexobj(array):
        valid = np.isfinite(array) & (np.abs(array) > 0)
        array = np.abs(array) if item['kind'] == 'amplitude' else np.angle(array)
        array = np.where(valid, array, np.nan)
    else:
        array = np.asarray(array, dtype='float32')
        invalid = ~np.isfinite(array)
        if 'nodata' in item:
            invalid |= array == np.float32(item['nodata'])
        array[invalid] = np.nan
    return array, dict(shape=[rows, cols], preview_shape=list(array.shape), stride=stride,
                       extent=extent, axes=axes, crs=crs)


def draw(item, destination, max_side, byte_order):
    import numpy as np
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    import matplotlib
    array, meta = sample_product(item, max_side, byte_order)
    kind = item['kind']
    if kind == 'los':
        array = array.astype('float64') * 1000
    finite = array[np.isfinite(array)]
    if finite.size == 0:
        raise ValueError('No finite, non-nodata samples: '+item['path'])
    p2, p98 = [float(x) for x in np.percentile(finite, [2, 98])]
    minimum, maximum = float(finite.min()), float(finite.max())
    units = dict(wrapped='rad', unwrapped='rad', coherence='0–1', los='mm',
                 latitude='°', longitude='°', amplitude='幅度', mask='0/1')[kind]
    scale_note = '显示范围取预览采样值的第 2 至第 98 百分位，超出范围的值使用端点颜色。'
    cmap, lo, hi = 'viridis', p2, p98
    display = array
    colorbar_label = units
    if kind == 'wrapped':
        cmap, lo, hi = 'jet_r', -math.pi, math.pi
        scale_note = '包裹相位使用固定的 jet_r 色标，范围为 −π 到 π rad。'
    elif kind == 'coherence':
        cmap, lo, hi = 'gray', 0., 1.
        scale_note = '教材样式灰度色标，范围固定为 0–1，每 0.1 标一格，亮度随相干性增加。'
        if minimum < 0 or maximum > 1:
            scale_note += ' 采样中超出 0–1 的值使用端点颜色。'
    elif kind == 'mask':
        cmap, lo, hi = 'gray', 0., 1.
        scale_note = '黑色（0）为排除像元，白色（1）为保留像元。'
    elif kind in RESULT_LIMITS:
        bound = RESULT_LIMITS[kind]
        cmap, lo, hi = 'RdBu_r', -bound, bound
        scale_note = f'统一蓝—白—红色标，范围固定为 −{bound:g} 至 {bound:g} {units}，零值为白色。'
        if kind == 'los':
            scale_note += ' 预览色标与统计值采用 mm，源位移栅格的单位为 m。'
        if minimum < lo or maximum > hi:
            scale_note += ' 超出显示范围的像元使用端点颜色。'
    elif kind == 'amplitude':
        positive = np.isfinite(array) & (array > 0)
        cmap, colorbar_label = 'gray', 'amplitude'
        if positive.any():
            display = np.full_like(array, np.nan)
            np.log10(array, out=display, where=positive)
            display *= 20
            lo, hi = [float(value) for value in np.percentile(display[positive], [2, 98])]
            display[array == 0] = lo
            colorbar_label = 'dB re 1'
            scale_note = '灰度显示 20 log₁₀(A)，参考幅度为 1。色标使用正幅度采样的第 2 至第 98 百分位，统计值为原始幅度。'
        else:
            scale_note = '采样中没有正幅度值，色标显示原始幅度。'
    if hi <= lo:
        hi = lo + max(abs(lo)*1e-6, 1e-6)
    fig = Figure(figsize=(9, 6.8), dpi=150, facecolor='#ffffff', layout='constrained')
    FigureCanvasAgg(fig)
    ax = fig.subplots()
    color = matplotlib.colormaps[cmap].copy()
    color.set_bad('#edf1f5')
    aspect = 'equal'
    if meta['crs'] == 'EPSG:4326':
        aspect = 1/max(0.1, math.cos(math.radians((meta['extent'][2]+meta['extent'][3])/2)))
    im = ax.imshow(np.ma.masked_invalid(display), cmap=color, vmin=lo, vmax=hi,
                   extent=meta['extent'], origin='upper', interpolation='nearest', aspect=aspect)
    ax.set_xlabel(meta['axes'][0])
    ax.set_ylabel(meta['axes'][1])
    ax.set_title(Path(item['path']).name, loc='left', fontsize=12, pad=12)
    if kind in RESULT_LIMITS:
        colorbar = fig.colorbar(im, ax=ax, shrink=.83, pad=.025, extend='neither')
        colorbar.set_ticks([lo, lo/2, 0, hi/2, hi])
        colorbar.set_label(colorbar_label)
        colorbar.outline.set_linewidth(.65)
    else:
        colorbar = fig.colorbar(im, ax=ax, shrink=.83, pad=.025)
        if kind == 'coherence':
            colorbar.outline.set_linewidth(.65)
            colorbar.set_ticks([i / 10 for i in range(11)], labels=[f'{i / 10:g}' for i in range(11)])
        else:
            colorbar.set_label(colorbar_label)
        if kind == 'wrapped':
            colorbar.set_ticks([-math.pi, -math.pi/2, 0, math.pi/2, math.pi],
                               labels=['−π', '−π/2', '0', 'π/2', 'π'])
        elif kind == 'mask':
            colorbar.set_ticks([0, 1])
    import io
    stream = io.BytesIO()
    fig.savefig(stream, format='png', dpi=150)
    atomic_write(destination, stream.getvalue())
    meta.update(label=item['label'], source=item['path'], units=units, image=destination.name,
                min=minimum, max=maximum, p2=p2, p98=p98, valid_percent=float(finite.size/array.size*100),
                scale_note=scale_note, limits=[lo, hi])
    return meta


def fingerprint(items, config, *, version=None):
    sources = [(x, Path(x['path']).stat().st_size, Path(x['path']).stat().st_mtime_ns) for x in items]
    if version is None:
        kinds = {item['kind'] for item in items}
        if 'wrapped' in kinds:
            version = '1.4.2'
        elif kinds.intersection(RESULT_LIMITS):
            version = RESULT_RENDER_VERSION
        elif 'coherence' in kinds:
            version = TEXTBOOK_RENDER_VERSION
        else:
            version = RENDER_VERSION
    return hashlib.sha256(json.dumps([version, sources, config], sort_keys=True).encode()).hexdigest()


def write_page(page, manifest, assets):
    view = {**manifest, 'version': VERSION}
    payload = json.dumps(view, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')
    template = Path(__file__).with_name('report.html').read_text(encoding='utf-8')
    digest = hashlib.sha256((template + '\0' + payload).encode('utf-8')).hexdigest()
    revision = f'<!--teresa-report:{digest}-->'
    if page.is_file():
        marker = revision.encode('ascii')
        with page.open('rb') as stream:
            if marker in stream.read(512):
                stream.seek(-len(marker), os.SEEK_END)
                if stream.read() == marker:
                    return
    document = template.replace('<!--__REPORT_REVISION__-->', revision).replace('/*__REPORT_DATA__*/', payload)
    before, after = document.split('<!--__PREVIEW_IMAGES__-->')
    images = dict.fromkeys(
        product['image']
        for pair in view['pairs'].values()
        for stage in pair['stages'].values()
        for product in stage.get('products', [])
    )

    def write(stream):
        stream.write(before.encode('utf-8'))
        for name in images:
            if not re.fullmatch(r'[A-Za-z0-9_-]+\.png', name):
                raise ValueError(f'Invalid preview asset name: {name}')
            stream.write(f'<script id="preview-{name}" type="application/octet-stream">'.encode('ascii'))
            image = assets/name
            if image.is_symlink():
                raise ValueError(f'Unexpected symbolic link for preview asset: {image}')
            with image.open('rb') as source:
                # The block size is a multiple of three, so only the last chunk is padded.
                while chunk := source.read(192 * 1024):
                    stream.write(base64.b64encode(chunk))
            stream.write(b'</script>\n')
        stream.write(after.encode('utf-8'))
        stream.write(revision.encode('ascii'))

    atomic_write(page, write)


def _publish(folder, manifest):
    page = folder/'index.html'
    write_page(page, manifest, folder/'assets')

    # Remove the obsolete entry from pairs/ only after its replacement is ready.
    if folder.parent.name == 'pairs':
        previous = folder.parent/'index.html'
        archived = folder/'.legacy-index.html'
        if previous.is_file() and not previous.is_symlink() and not archived.exists():
            with previous.open('rb') as stream:
                prefix = stream.read(16384)
            if b'<title>TERESA' in prefix and b'id="report-data"' in prefix:
                previous.rename(archived)
    return page


def publish_cached_report(folder):
    """Refresh the standalone page from an existing manifest and its cached PNGs."""
    folder = Path(folder)
    with (folder/'.report.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = folder/'manifest.json'
        return _publish(folder, json.loads(state.read_text(encoding='utf-8')))


def update_report(pair_dir, stage, params, strict=False, *, publish=True):
    """Step hook. Preview failures are recorded; never abort SAR processing."""
    config = params.get('visualization', {})
    if not enabled(config.get('enabled', True)):
        return None
    pair = Path(pair_dir).resolve()
    if stage == 'geocode' and not (pair/'coreg.out').exists():
        # The hook receives a pair root or a legacy shared workspace.
        for result in sorted(pair.glob('*/coreg.out')):
            if result.parent.name != 'dem':
                update_report(result.parent, stage, params, strict=strict, publish=publish)
        return None
    workdir = Path(params['stack_parameters']['work_dir']).resolve()
    dates = PAIR_NAME.fullmatch(workdir.name) if pair == workdir/'slave' else None
    shared = bool(dates and workdir.parent.name == 'pairs')
    report_root = workdir.parent if shared else workdir
    folder = report_root/'visualization'
    assets = folder/'assets'
    page = folder/'index.html'
    assets.mkdir(parents=True, exist_ok=True)
    with (folder/'.report.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = folder/'manifest.json'
        manifest = json.loads(state.read_text(encoding='utf-8')) if state.exists() else dict(version=VERSION, pairs={}, stages=STAGES)
        manifest['stages'] = STAGES
        master = str(params['stack_parameters'].get('masterDate', ''))
        if dates:
            first, second = dates.groups()
            if master not in (first, second):
                raise ValueError(f'Master date {master} is not part of {workdir.name}')
            key, slave = workdir.name, first if second == master else second
        else:
            key, slave = master+'_'+pair.name, pair.name
        entry = manifest['pairs'].setdefault(key, dict(master=master, slave=slave, directory=str(pair), stages={}))
        now = dt.datetime.now().astimezone().isoformat(timespec='seconds')
        failure = None
        try:
            max_side = max(128, min(2400, int(config.get('max_side', 1200))))
            byte_order = str(config.get('byte_order', 'native'))
            items = products(pair, stage, params)
            render_config = [max_side, byte_order]
            signature = fingerprint(items, render_config)
            prior = entry['stages'].get(stage, {})
            if prior.get('fingerprint') == signature and all((assets/p['image']).is_file() for p in prior.get('products', [])):
                if publish:
                    _publish(folder, manifest)
                return page
            previous = prior.get('products', [])
            redraw_kinds = {item['kind'] for item in items}
            # A style-only update can keep the unchanged layers of a mixed stage.
            if prior.get('fingerprint') == signature:
                redraw_kinds = set()
            elif previous and any(item['kind'] not in RESULT_LIMITS for item in items):
                known_styles = (
                    ('1.4.0', RESULT_LIMITS),
                    (TEXTBOOK_RENDER_VERSION, RESULT_LIMITS),
                    (RENDER_VERSION, TEXTBOOK_KINDS),
                )
                for version, changed in known_styles:
                    if prior.get('fingerprint') == fingerprint(items, render_config, version=version):
                        redraw_kinds = set(changed) | {'wrapped'}
                        break
            rendered = []
            for i, item in enumerate(items):
                if (item['kind'] not in redraw_kinds and i < len(previous)
                        and (assets/previous[i]['image']).is_file()):
                    rendered.append(previous[i])
                    continue
                filename = hashlib.sha256(f'{key}:{stage}:{signature}:{i}'.encode()).hexdigest()[:20]+'.png'
                rendered.append(draw(item, assets/filename, max_side, byte_order))
            entry['stages'][stage] = dict(status='ready', updated=now, products=rendered, fingerprint=signature)
        except Exception as exc:
            failure = exc
            entry['stages'][stage] = dict(status='error', updated=now, products=[], message=str(exc))
            warnings.warn('TERESA preview %s/%s: %s' % (pair.name, stage, exc))
        manifest['version'] = VERSION
        manifest['updated'] = now
        atomic_write(state, json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False))
        if publish:
            _publish(folder, manifest)
        if failure and strict:
            raise failure
    return page


def _pair_report_params(params, pair_root):
    stack = params['stack_parameters']
    metadata = pair_root/'.pair-inputs.json'
    if metadata.is_file():
        master = str(json.loads(metadata.read_text(encoding='utf-8'))['master_date'])
    else:
        first, second = PAIR_NAME.fullmatch(pair_root.name).groups()
        master = second if str(stack.get('masterDate')) == second else first
    return {**params, 'stack_parameters': {**stack, 'work_dir': str(pair_root), 'masterDate': master}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--params', required=True)
    parser.add_argument('--pair', help='YYYYMMDD_YYYYMMDD, or YYYYMMDD for a legacy slave; default: all existing pairs')
    parser.add_argument('--stage', choices=[x[0] for x in STAGES])
    parser.add_argument('--all', action='store_true', help='Build all stages from existing products; no processing')
    args = parser.parse_args()
    if not args.all and not args.stage:
        parser.error('Specify --all or --stage')
    if args.pair and not (PAIR_NAME.fullmatch(args.pair) or re.fullmatch(r'[0-9]{8}', args.pair)):
        parser.error('--pair must be YYYYMMDD_YYYYMMDD or a legacy YYYYMMDD date')
    import ast
    text = Path(args.params).read_text(encoding='utf-8')
    try:
        params = json.loads(text)
    except json.JSONDecodeError:
        params = ast.literal_eval(text)
    from contextlib import ExitStack
    from teresa.coregistion.pair_workspace import pair_layout_lock, pair_output_directory
    workspace = Path(params['stack_parameters']['work_dir'])/'workspace'
    pairs_dir = pair_output_directory(workspace, params)
    with ExitStack() as locks:
        for directory in sorted({pairs_dir, workspace/'pairs'}):
            if directory.is_dir():
                locks.enter_context(pair_layout_lock(directory))
        render_existing_pairs(workspace, pairs_dir, args, params)


def render_existing_pairs(workspace, pairs_dir, args, params):
    if args.pair and PAIR_NAME.fullmatch(args.pair):
        root = pairs_dir/args.pair
        if not (root/'slave'/'coreg.out').is_file():
            root = workspace/'pairs'/args.pair
        pair_roots = [root]
    elif args.pair:
        pair_roots = []
    else:
        pair_roots = [result.parent.parent for result in sorted(pairs_dir.glob('*/slave/coreg.out'))
                      if result.is_file() and PAIR_NAME.fullmatch(result.parent.parent.name)]
        if not pair_roots and pairs_dir != workspace/'pairs':
            pair_roots = [result.parent.parent for result in sorted((workspace/'pairs').glob('*/slave/coreg.out'))
                          if result.is_file() and PAIR_NAME.fullmatch(result.parent.parent.name)]

    if pair_roots:
        pairs = [root/'slave' for root in pair_roots if (root/'slave'/'coreg.out').is_file()]
    elif args.pair:
        pairs = [workspace/args.pair] if (workspace/args.pair/'coreg.out').is_file() else []
    else:
        pairs = [result.parent for result in sorted(workspace.glob('*/coreg.out'))
                 if result.is_file() and result.parent.name != 'dem']
    if not pairs:
        raise FileNotFoundError('No matching pair coreg.out files in '+str(workspace))

    pages = set()
    for pair in pairs:
        pair_params = _pair_report_params(params, pair.parent) if pair_roots else params
        label = pair.parent.name if pair_roots else pair.name
        for stage, _, _ in STAGES:
            if args.all or stage == args.stage:
                page = update_report(pair, stage, pair_params, publish=False)
                if page is not None:
                    pages.add(page)
                print(label, stage, flush=True)
    for page in sorted(pages):
        print(publish_cached_report(page.parent))


if __name__ == '__main__':
    main()
