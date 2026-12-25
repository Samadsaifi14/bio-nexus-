"""Source-backed preparation for the simple GEO accession-to-figures workflow."""
import re
from .geo_counts import GeoCountsError

class GeoNoClearComparisonError(GeoCountsError):
    kind = 'no_clear_comparison'

GROUP_KEYS = ('condition', 'disease state', 'disease', 'diagnosis', 'treatment', 'group', 'genotype', 'phenotype')
UNIT_KEYS = ('experimental unit', 'biological unit', 'subject id', 'subject_id', 'subject', 'patient id', 'patient_id', 'patient', 'donor id', 'donor_id', 'donor', 'animal id', 'animal', 'individual id')
TECHNICAL = re.compile(r'(^|[ _-])(batch|run|lane|plate|operator|site|processing[ _-]?day|extraction[ _-]?batch|kit[ _-]?lot|flow[ _-]?cell)([ _-]|$)', re.I)
RAW = re.compile(r'\b(?:raw|unnormalized|un-normalized)\s+(?:gene\s+|read\s+|integer\s+)?counts?\b|\bfeaturecounts\b|\bhtseq[ -]count\b', re.I)

def _covariate_name(key, taken):
    """Safe R/metadata column name for a GEO characteristic key."""
    name = re.sub(r'[^A-Za-z0-9_]+', '_', key.strip().lower()).strip('_') or 'factor'
    if not name[0].isalpha():
        name = 'factor_' + name
    base, suffix = name, 2
    while name in taken:
        name = f'{base}_{suffix}'; suffix += 1
    taken.add(name)
    return name


def _design_rank(columns):
    """Rank of the dummy design matrix for categorical columns.

    columns: list of per-sample value lists (first = condition). Treatment
    contrasts (drop first level) plus intercept, matching R model.matrix.
    Pure-python Gaussian elimination; sample counts here are <= a few hundred.
    """
    rows = [[1.0] for _ in columns[0]]
    for values in columns:
        for level in sorted(set(values), key=str.casefold)[1:]:
            for row, value in zip(rows, values):
                row.append(1.0 if value == level else 0.0)
    rank = 0
    matrix = [row[:] for row in rows]
    width = len(matrix[0]) if matrix else 0
    for col in range(width):
        pivot = max(range(rank, len(matrix)), key=lambda r: abs(matrix[r][col]), default=None)
        if pivot is None or abs(matrix[pivot][col]) < 1e-9:
            continue
        matrix[rank], matrix[pivot] = matrix[pivot], matrix[rank]
        divisor = matrix[rank][col]
        matrix[rank] = [v / divisor for v in matrix[rank]]
        for r in range(len(matrix)):
            if r != rank and abs(matrix[r][col]) > 1e-9:
                factor = matrix[r][col]
                matrix[r] = [v - factor * p for v, p in zip(matrix[r], matrix[rank])]
        rank += 1
        if rank == len(matrix):
            break
    return rank, width


def _factor_table(characteristics, condition_values, chosen_key, modelled):
    """Every varying GEO characteristic, with its modelling disposition.

    Orthogonal biological factors are auto-added as covariates; confounded,
    collinear, incomplete or unidentifiable factors are reported as
    unmodelled with the reason instead of being silently ignored.
    Returns (factors, added) where added is [(key, column_name, values)].
    """
    n = len(condition_values)
    keys = sorted({k for row in characteristics for k in row}, key=str.casefold)
    factors, added = [], []
    taken = {'sample', 'condition', 'experimental_unit'}
    modelled_columns = [condition_values] + [values for _k, _n, values in modelled]
    for key in keys:
        if key == chosen_key:
            continue
        values = [row.get(key, '').strip() for row in characteristics]
        levels = sorted(set(v for v in values if v), key=str.casefold)
        if len(levels) <= 1:
            continue  # constant in this matrix: cannot confound the contrast
        numeric, present = [], [v for v in values if v and v.casefold() not in
                                ('na', 'n/a', 'nan', 'none', 'unknown', 'missing', '-')]
        for v in present:
            try: numeric.append(float(v.replace(',', '')))
            except (ValueError, AttributeError): pass
        continuous = len(levels) > 10 and present and len(numeric) >= 0.8 * len(present)
        entry = {'key': key, 'levels': levels[:50], 'level_count': len(levels),
                 'kind': 'continuous' if continuous else 'categorical',
                 'summary': (f'continuous, range {min(numeric):g}–{max(numeric):g}, {len(levels)} distinct values'
                             if continuous else f'{len(levels)} levels'),
                 'counts': {level: values.count(level) for level in levels[:50]},
                 'modelled': False, 'covariate': None, 'reason': None}
        factors.append(entry)
        if continuous:
            entry['reason'] = ('continuous variable; not auto-modelled as a categorical covariate '
                               '(add it explicitly in an advanced design if needed)')
            continue
        if TECHNICAL.search(key):
            entry['reason'] = 'technical variable; modelled separately as a batch covariate when complete'
            continue
        if key in UNIT_KEYS:
            entry['reason'] = 'experimental-unit identifier, not a biological factor'
            continue
        if not all(values):
            entry['reason'] = 'missing for some samples; not auto-modelled'
            continue
        if len(levels) == n:
            entry['reason'] = 'unique per sample (identifier-like); not a replicated factor'
            continue
        if min(values.count(v) for v in levels) < 2:
            entry['reason'] = 'a level has fewer than 2 samples; not auto-modelled'
            continue
        # A factor whose every level sits inside one condition cannot be
        # separated from the comparison (nested/confounded).
        nested = all(len({c for c, v in zip(condition_values, values) if v == level}) == 1
                     for level in levels)
        if nested:
            entry['reason'] = ('confounded with the chosen comparison (each level occurs in only '
                               'one group); its effect cannot be separated from the group effect')
            continue
        if len(added) >= 3:
            entry['reason'] = 'not auto-modelled: free-tier design cap of 3 added covariates reached'
            continue
        rank, width = _design_rank(modelled_columns + [values])
        if rank < width:
            entry['reason'] = 'collinear with the comparison or an already-modelled factor; not added'
            continue
        if n - rank < 2:
            entry['reason'] = 'adding it would leave fewer than 2 residual degrees of freedom; not added'
            continue
        name = _covariate_name(key, taken)
        entry.update(modelled=True, covariate=name,
                     reason='orthogonal biological factor; included as a covariate')
        added.append((key, name, values))
        modelled_columns.append(values)
    return factors, added


def prepare(series, matrix, filename, source_url, group_key=None):
    samples = {s['accession']: s for s in series['samples']}
    identities = matrix['matched_samples']
    if any(gsm not in samples for gsm in identities) or len(set(identities)) != len(identities):
        mapping = matrix.get('sample_mapping', [])
        identity_counts = {gsm: identities.count(gsm) for gsm in identities if gsm}
        unresolved = [
            {
                'column': column,
                'status': (
                    'duplicate_sample' if index < len(identities) and identities[index]
                    and identity_counts.get(identities[index], 0) > 1
                    else mapping[index].get('status', 'unmatched') if index < len(mapping) else 'unmatched'
                ),
                'candidates': mapping[index].get('candidates', []) if index < len(mapping) else [],
                'method': mapping[index].get('method') if index < len(mapping) else None,
            }
            for index, column in enumerate(matrix.get('columns', []))
            if index >= len(identities) or not identities[index]
            or identity_counts.get(identities[index], 0) > 1
        ]
        preview = '; '.join(
            f"{item['column']} ({item['status']}; candidates: {', '.join(item['candidates']) or 'none'})"
            for item in unresolved[:8]
        )
        suffix = f" Unresolved columns: {preview}." if preview else ""
        raise GeoCountsError(
            'Automatic GEO sample mapping could not uniquely establish a complete one-to-one identity match. '
            'BioNexus compared GSM accessions, GEO titles, source names, descriptions, sample relations, '
            'and sample characteristics. Review the sample mapping manually or choose a matrix whose '
            'columns can be linked to this Series without ambiguity; no columns were guessed or combined.'
            + suffix
        )
    selected = [samples[gsm] for gsm in identities]
    methods = series.get('processing_methods', [])
    evidence = [line for line in methods if RAW.search(line)]
    # A deposited file explicitly named raw counts is itself a source statement,
    # distinct from merely seeing integer values in an arbitrary matrix.
    if re.search(r'(?:^|[._/-])raw[._ -]*(?:gene[._ -]*)?counts?(?:[._/-]|$)', filename, re.I):
        evidence.append('GEO deposited supplement explicitly labelled raw counts: ' + filename)
    if not evidence:
        raise GeoCountsError('This file contains integers, but GEO does not describe it as raw counts. Choose a supplement labelled raw counts or use the advanced source review. Normalized values cannot be converted back into original counts.')
    characteristics = [s.get('characteristics', {}) for s in selected]
    keys = list(dict.fromkeys([*GROUP_KEYS, *sorted({k for row in characteristics for k in row})]))
    choices = []
    seen = set()
    for key in keys:
        if TECHNICAL.search(key) or key in UNIT_KEYS:
            continue
        values = [row.get(key, '').strip() for row in characteristics]
        levels = sorted(set(values), key=str.casefold)
        if len(levels) == 2 and all(values) and min(values.count(v) for v in levels) >= 2 and tuple(values) not in seen:
            seen.add(tuple(values)); choices.append({'key': key, 'levels': levels, 'values': values})
    if not choices:
        # Replicate suffixes are removed only from complete matched GEO titles.
        values = [re.sub(r'(?:[ _.-]+(?:rep(?:licate)?[ _.-]*)?\d+)$', '', s['title'], flags=re.I).strip() for s in selected]
        levels = sorted(set(values), key=str.casefold)
        if len(levels) == 2 and all(values) and min(values.count(v) for v in levels) >= 2:
            choices.append({'key': 'sample title', 'levels': levels, 'values': values})
    if not choices:
        raise GeoNoClearComparisonError('GEO does not describe a clear replicated two-group comparison for this matrix. Use advanced analysis to choose the study design; no sample groups have been guessed.')
    preferred = [c for c in choices if c['key'] in GROUP_KEYS]
    automatic = preferred[0] if len(preferred) == 1 else choices[0] if len(choices) == 1 else None
    choice = next((c for c in choices if c['key'] == group_key), None) if group_key else automatic
    if group_key and not choice:
        raise GeoCountsError('The chosen comparison is no longer present in the GEO metadata. Load the study again.')
    if not choice:
        return {'status': 'choose_comparison', 'comparisons': [{k: c[k] for k in ('key', 'levels')} for c in choices]}
    levels = choice['levels']
    controls = [v for v in levels if re.search(r'\b(control|healthy|normal|untreated|vehicle|wild[ -]?type|wt)\b', v, re.I)]
    reference = controls[0] if len(controls) == 1 else levels[0]
    test = next(v for v in levels if v != reference)
    unit_key = next((k for k in UNIT_KEYS if all(row.get(k, '').strip() for row in characteristics)), None)
    units = [row[unit_key].strip() for row in characteristics] if unit_key else identities
    if not unit_key and re.search(r'\b(paired|repeated|technical replicates|multiple samples per|same (?:patient|donor|animal))\b', series.get('design', ''), re.I):
        raise GeoCountsError('This study describes paired or repeated samples but does not identify their biological units. Use advanced analysis to supply the subject information.')
    if any(sum(unit == u and group == g for unit, group in zip(units, choice['values'])) > 1 for u, g in zip(units, choice['values'])):
        raise GeoCountsError('This comparison contains repeated measurements within a group. Advanced analysis needs an appropriate repeated-measurement design.')
    rows = [{'sample': gsm, 'condition': group, 'experimental_unit': unit} for gsm, group, unit in zip(identities, choice['values'], units)]
    structural = []  # (key, column, values): unit/batch terms already required
    skipped_technical = []
    if len(set(units)) < len(units):
        structural.append(('experimental unit', 'experimental_unit', list(units)))
    for index, key in enumerate(sorted({k for row in characteristics for k in row if TECHNICAL.search(k)})):
        values = [row.get(key, '').strip() for row in characteristics]
        if len(set(values)) <= 1:
            continue
        if not all(values):
            raise GeoCountsError(f'GEO is missing {key} for some samples. Use advanced analysis to review the missing batch information.')
        name = f'batch_{index + 1}'
        labelled = ['level:' + value for value in values]
        rank, width = _design_rank([choice['values']] + [v for _k, _n, v in structural] + [labelled])
        if rank < width or len(values) - rank < 1:
            # Confounded batch cannot be separated from the comparison;
            # adding it would fail the R rank check, so warn instead.
            skipped_technical.append(key)
            continue
        structural.append((key, name, labelled))
        for row, value in zip(rows, values):
            row[name] = 'level:' + value
    # Multi-factor design: orthogonal biological factors recorded by GEO
    # (e.g. developmental stage in GSE60450, cell line in GSE130437) are
    # modelled as covariates instead of being silently ignored; anything
    # confounded/collinear/incomplete is reported, not hidden.
    factors, added = _factor_table(characteristics, choice['values'], choice['key'], structural)
    for _key, name, values in added:
        for row, value in zip(rows, values):
            row[name] = value
    covariates = [name for _k, name, _v in added] + [name for _k, name, _v in structural]
    condition_name = _covariate_name(choice['key'], set()) if choice['key'] != 'sample title' else 'condition'
    design_formula = '~' + ' + '.join([*covariates, condition_name])
    design_warnings = [
        f"GEO factor '{f['key']}' ({', '.join(f['levels'])}) is not in the model: {f['reason']}."
        for f in factors if not f['modelled'] and 'technical variable' not in (f['reason'] or '')
        and 'experimental-unit' not in (f['reason'] or '')]
    design_warnings += [
        f"Technical variable '{key}' is confounded with the comparison and cannot be "
        'separated from the group effect; it is not in the model.' for key in skipped_technical]
    for factor in factors:
        if factor['key'] in skipped_technical:
            factor['reason'] = 'technical variable confounded with the comparison; not modelled'
    sample_table = [{'sample': gsm, 'title': sample.get('title'), 'condition': group,
                     'characteristics': {k: v for k, v in sample.get('characteristics', {}).items()}}
                    for gsm, sample, group in zip(identities, selected, choice['values'])]
    return {'status': 'ready', 'accession': series['accession'], 'filename': filename, 'source_sha256': matrix['sha256'],
            'source_record_sha256': series['source_record_sha256'], 'genes': matrix['genes'], 'samples': len(rows),
            'reference_level': reference, 'test_level': test, 'group_key': choice['key'],
            'groups': [{'name': v, 'samples': choice['values'].count(v)} for v in (reference, test)],
            'covariates': covariates, 'metadata': rows,
            'design_formula': design_formula, 'factors': factors,
            'design_warnings': design_warnings, 'sample_table': sample_table,
            'organism': 'human' if set(series.get('organisms', [])) == {'Homo sapiens'} else 'mouse' if set(series.get('organisms', [])) == {'Mus musculus'} else 'auto',
            'source': {'classification': 'deposited_raw_counts', 'classification_basis': 'GEO_source_statement',
                       'evidence': evidence, 'processing_methods': methods, 'source_url': source_url,
                       'annotation_status': 'see_source_methods', 'independently_verified': False,
                       'experimental_unit_basis': unit_key or 'distinct deposited GEO samples; biological independence not independently verified',
                       'original_columns': matrix['columns'], 'mapped_samples': identities,
                       'design_formula': design_formula, 'factors': factors,
                       'design_warnings': design_warnings}}
