"""Synthetic BDGD geodatabases that follow ANEEL's published data model.

No real customer record is used: every value is generated here.  Layer names
keep the ``_tab`` suffix found in the published files, so the assistant is
tested against the same naming it meets in production.
"""
from __future__ import annotations

import atexit
import json
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path

from osgeo import gdal, ogr, osr

DICTIONARY = json.loads(
    (Path(__file__).resolve().parents[1] / 'assistant' / 'dicionario_bdgd.json').read_text(encoding='utf-8')
)
CLASSES = ('RE1', 'RE1', 'RE1', 'RE2', 'CO1', 'IN', 'RU1', 'PP3')
CITIES = ('3304557', '3303302', '3301702')
NUMERIC = ('ENE_', 'DIC_', 'DEM_', 'PERD_', 'PNT', 'POT_', 'CAR_INST', 'COMP', 'PER_', 'TEN_OPE', 'TEN_LIN_SE')
INTEGER = ('FIC_', 'LIV', 'SEMRED', 'DIST', 'CONJ')


def field_type(entity, name):
    if name == 'COD_ID' and entity != 'CONJ':
        return ogr.OFTString
    if entity == 'CONJ' and name == 'COD_ID' or name.startswith(INTEGER):
        return ogr.OFTInteger
    if name.startswith(NUMERIC):
        return ogr.OFTReal
    return ogr.OFTString


def _layer(dataset, srs, entity, name, geometry, fields=None):
    layer = dataset.CreateLayer(name, srs if geometry != ogr.wkbNone else None, geometry)
    for field in fields or DICTIONARY['entidades'][entity]['campos']:
        if field.startswith('SHAPE'):
            continue
        layer.CreateField(ogr.FieldDefn(field, field_type(entity, field)))
    return layer


def _add(layer, values, wkt=None):
    feature = ogr.Feature(layer.GetLayerDefn())
    for key, value in values.items():
        if value is not None:
            feature.SetField(key, value)
    if wkt:
        feature.SetGeometry(ogr.CreateGeometryFromWkt(wkt))
    layer.CreateFeature(feature)


def make_geodatabase(path, customers=240, feeders=3, transformers=12, year=2024, seed=0, suffix='_tab'):
    """Create a small, internally consistent BDGD file geodatabase."""
    gdal.UseExceptions()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4674)
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    dataset = ogr.GetDriverByName('OpenFileGDB').CreateDataSource(str(path))
    dataset.StartTransaction(True)

    base = _layer(dataset, srs, 'BASE', 'BASE', ogr.wkbNone)
    _add(base, dict(DIST=382, DAT_INC=f'01/01/{year}', DAT_FNL=f'31/12/{year}', DAT_EXT=f'31/12/{year}'))
    substations = _layer(dataset, srs, 'SUB', 'SUB', ogr.wkbMultiPolygon)
    _add(substations, dict(COD_ID='SE-01', DIST=382, POS='PD', NOME='Centro'),
         'MULTIPOLYGON(((-43.2 -22.9,-43.19 -22.9,-43.19 -22.89,-43.2 -22.89,-43.2 -22.9)))')
    sets = _layer(dataset, srs, 'CONJ', 'CONJ', ogr.wkbMultiPolygon)
    _add(sets, dict(COD_ID=16001, DIST=382, NOME='Conjunto Centro'),
         'MULTIPOLYGON(((-43.4 -23.0,-43.0 -23.0,-43.0 -22.7,-43.4 -22.7,-43.4 -23.0)))')

    circuits = _layer(dataset, srs, 'CTMT', 'CTMT', ogr.wkbNone)
    for index in range(feeders):
        _add(circuits, dict(COD_ID=f'AL-{index + 1:02d}', NOME=f'Alimentador {index + 1}', SUB='SE-01', TEN_NOM='49',
                            DIST=382, **{f'ENE_{m:02d}': 1000.0 * (index + 1) for m in range(1, 13)}))
    points = _layer(dataset, srs, 'PONNOT', 'PONNOT', ogr.wkbPoint)
    units = _layer(dataset, srs, 'UNTRMT', 'UNTRMT', ogr.wkbPoint)
    lines = _layer(dataset, srs, 'SSDMT', 'SSDMT', ogr.wkbMultiLineString)
    for index in range(transformers):
        lon, lat = -43.3 + 0.01 * index, -22.9 + 0.005 * index
        feeder = f'AL-{index % feeders + 1:02d}'
        _add(points, dict(COD_ID=f'P-{index:05d}', DIST=382, TIP_PN='POS', MUN=CITIES[index % 3]), f'POINT({lon} {lat})')
        _add(units, dict(COD_ID=f'TR-{index:05d}', DIST=382, CTMT=feeder, SUB='SE-01', MUN=CITIES[index % 3],
                         POT_NOM=(30, 45, 75, 112.5)[index % 4], SIT_ATIV='AT', TIP_TRAFO='T', POS='PD', CONJ=16001),
             f'POINT({lon} {lat})')
        _add(lines, dict(COD_ID=f'SMT-{index:05d}', DIST=382, CTMT=feeder, SUB='SE-01', COMP=120.5 + index),
             f'MULTILINESTRING(({lon} {lat},{lon + 0.001} {lat + 0.001}))')

    consumers = _layer(dataset, srs, 'UCBT', 'UCBT' + suffix, ogr.wkbNone)
    definition = consumers.GetLayerDefn()
    index_of = {definition.GetFieldDefn(i).GetName(): i for i in range(definition.GetFieldCount())}
    energy = [index_of[f'ENE_{m:02d}'] for m in range(1, 13)]
    dic, fic = ([index_of[f'{p}_{m:02d}'] for m in range(1, 13)] for p in ('DIC', 'FIC'))
    feature = ogr.Feature(definition)
    for index in range(customers):
        feature.SetFID(-1)
        transformer = index % transformers
        for name, value in (
            ('COD_ID', f'UC{index:09d}'), ('DIST', 382), ('PAC', f'PAC-{index}'), ('PN_CON', f'P-{transformer:05d}'),
            ('UNI_TR_MT', f'TR-{transformer:05d}'), ('CTMT', f'AL-{transformer % feeders + 1:02d}'), ('SUB', 'SE-01'),
            ('CONJ', 16001), ('MUN', CITIES[transformer % 3]), ('CLAS_SUB', CLASSES[index % len(CLASSES)]),
            ('FAS_CON', 'ABN'), ('GRU_TEN', 'BT'), ('TEN_FORN', '10'), ('GRU_TAR', 'B1'),
            ('SIT_ATIV', 'DS' if index % 40 == 39 else 'AT'), ('DAT_CON', '15/03/2015'), ('ARE_LOC', 'UB'),
            ('TIP_CC', 'RES-Tipo01'), ('CAR_INST', 5.5), ('LIV', 0), ('BRR', 'Centro'), ('CEP', '20000-000'),
            ('CEG_GD', f'GD.RJ.000.{index:06d}' if index % 24 == 0 else ''),
        ):
            feature.SetField(index_of[name], value)
        for position, month in enumerate(energy):
            feature.SetField(month, float(100 + (index + seed) % 50 + position))
            feature.SetField(dic[position], 0.5)
            feature.SetField(fic[position], index % 3)
        consumers.CreateFeature(feature)
    generators = _layer(dataset, srs, 'UGBT', 'UGBT' + suffix, ogr.wkbNone)
    for index in range(0, customers if customers <= 5000 else 5000, 24):
        transformer = index % transformers
        _add(generators, dict(COD_ID=f'UC{index:09d}', DIST=382, PN_CON=f'P-{transformer:05d}', UNI_TR_MT=f'TR-{transformer:05d}',
                              CTMT=f'AL-{transformer % feeders + 1:02d}', MUN=CITIES[transformer % 3], SIT_ATIV='AT',
                              CEG_GD=f'GD.RJ.000.{index:06d}', POT_INST=4.5, **{f'ENE_{m:02d}': 300.0 for m in range(1, 13)}))
    dataset.CommitTransaction()
    dataset = None
    return path


@lru_cache(maxsize=None)
def _template(year, options):
    """Creating a geodatabase takes seconds: build each variant once per run."""
    folder = Path(tempfile.mkdtemp(prefix='bdgd-modelo-'))
    atexit.register(shutil.rmtree, folder, True)
    return make_geodatabase(folder / 'modelo.gdb', year=year, **dict(options))


def make_base(storage, name='TESTE_RJ_2024', **options):
    """Create the folder layout used by the download step and return the GDB."""
    target = Path(storage) / name / 'current' / f'{name}.gdb'
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(_template(int(name.rsplit('_', 1)[1]), tuple(sorted(options.items()))), target)
    (Path(storage) / name / 'sync.json').write_text(json.dumps({
        'item_id': 'teste', 'original_title': f'{name}_V11', 'friendly_name': name, 'gdb_path': str(target),
    }), encoding='utf-8')
    return target


@lru_cache(maxsize=1)
def prepared_storage():
    """Storage folder with two bases ready for queries, shared by the tests."""
    from bdgd_aneel_manager.assistant.local_base import build_index, discover_bases

    root = Path(tempfile.mkdtemp(prefix='bdgd-bases-'))
    atexit.register(shutil.rmtree, root, True)
    make_base(root, 'TESTE_RJ_2023', seed=3)
    make_base(root, 'TESTE_RJ_2024')
    for base in discover_bases(root):
        build_index(base)
    return root
