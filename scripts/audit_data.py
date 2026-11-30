"""Read-only structural/coverage audit. A pass is not proof of source accuracy.

Run: python scripts/audit_data.py [--live] [--db PATH] [--output PATH]
Live probes respect the configured network proxy and never change stored evidence.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timezone
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from app.ingest import SERIES, ACS


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        return None


def provenance(source, url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.username or parsed.password:
            return False
        if any(k.lower() in ('key', 'api_key', 'token') for k in parse_qs(parsed.query)):
            return False
        if source == 'FRED':
            return parsed.hostname == 'fred.stlouisfed.org' and parsed.path == '/graph/fredgraph.csv' and parse_qs(parsed.query).get('id', [''])[0] in SERIES
        return source == 'Census ACS 5-year' and parsed.hostname == 'api.census.gov' and re.fullmatch(r'/data/20\d{2}/acs/acs5', parsed.path) is not None
    except (ValueError, TypeError):
        return False


def validate_snapshot(snapshot):
    errors, unavailable = [], []
    if not isinstance(snapshot, dict):
        return ['Snapshot must be an object'], []
    for kind in ('businesses', 'demographics'):
        item = snapshot.get(kind)
        if not isinstance(item, dict) or item.get('status') not in ('ok', 'stale', 'unavailable'):
            errors.append(kind + ': missing or invalid status')
            continue
        if item['status'] == 'unavailable':
            unavailable.append(kind)
            continue
        if item['status'] == 'stale':
            unavailable.append(kind + ': stale')
        if kind == 'businesses':
            records = item.get('records')
            if not isinstance(records, list):
                errors.append('businesses: records must be a list')
                continue
            counts = {}
            for record in records:
                if not isinstance(record, dict):
                    errors.append('businesses: malformed record'); continue
                lat, lon = record.get('latitude'), record.get('longitude')
                if not isinstance(lat, (float, int)) or not math.isfinite(lat) or not -90 <= lat <= 90 or not isinstance(lon, (float, int)) or not math.isfinite(lon) or not -180 <= lon <= 180:
                    errors.append('businesses: invalid coordinates')
                if not finite(record.get('distance_miles')):
                    errors.append('businesses: invalid distance')
                if not re.fullmatch(r'https://www\.openstreetmap\.org/(node|way|relation)/\d+', str(record.get('source_url', ''))):
                    errors.append('businesses: invalid provenance')
                category = record.get('category')
                if not isinstance(category, str):
                    errors.append('businesses: missing category'); continue
                counts[category] = counts.get(category, 0) + 1
            supplied = item.get('counts')
            if not isinstance(supplied, dict) or any(supplied.get(k) != v for k, v in counts.items()) or any(v != counts.get(k, 0) for k, v in supplied.items()):
                errors.append('businesses: counts do not match records')
            if item.get('truncated'):
                unavailable.append('businesses: truncated coverage')
        else:
            if not re.fullmatch(r'\d{11}', str(item.get('geoid', ''))):
                errors.append('demographics: invalid tract GEOID')
            if not isinstance(item.get('release_year'), int) or not 2020 <= item['release_year'] < datetime.now(timezone.utc).year:
                errors.append('demographics: invalid release year')
            if item.get('source_url') != 'https://data.census.gov/profile?g=140XX00US' + str(item.get('geoid')):
                errors.append('demographics: invalid provenance')
            values = item.get('values', {})
            for key in ('population', 'households', 'median_household_income', 'median_gross_rent'):
                value = values.get(key) if isinstance(values, dict) else None
                if not isinstance(value, dict) or not {'estimate', 'margin_of_error'} <= value.keys():
                    errors.append('demographics: missing ' + key); continue
                for field in ('estimate', 'margin_of_error'):
                    if value[field] is None:
                        unavailable.append('demographics: ' + key + ' ' + field + ' suppressed/missing')
                    elif not finite(value[field]):
                        errors.append('demographics: invalid ' + key + ' ' + field)
    return errors, unavailable


def audit_database(path, now=None):
    now = now or datetime.now(timezone.utc)
    report = {'checked_at': now.isoformat(), 'status': 'not_verified', 'accuracy_verified': False,
              'scope': 'All stored rows; structural validity, provenance shape, coverage and freshness. No independent ground-truth verification.',
              'errors': [], 'warnings': [], 'observations': {}, 'coverage': {}, 'latest_runs': [], 'snapshots': {}}
    if not Path(path).is_file():
        report['errors'].append('Database does not exist'); report['status'] = 'failed'; return report
    conn = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ('observations', 'ingestion_runs'):
            if table not in tables: report['errors'].append('Missing table: ' + table)
        invalid, count, coverage, newest, oldest_retrieval = 0, 0, set(), {}, None
        for row in conn.execute('SELECT * FROM observations') if 'observations' in tables else []:
            count += 1
            problems = []
            if not finite(row['value']): problems.append('nonfinite, missing or negative value')
            if any(not isinstance(row[k], str) or not row[k].strip() for k in ('source', 'region', 'metric', 'unit')):
                problems.append('missing identity or unit')
            try:
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(row['period'])): raise ValueError('Invalid period')
                period = date.fromisoformat(row['period'])
                if period > now.date(): problems.append('future observation period')
            except (TypeError, ValueError): problems.append('invalid ISO observation period')
            if not provenance(row['source'], row['source_url']): problems.append('unrecognized provenance or secret in URL')
            retrieved = timestamp(row['fetched_at'])
            if retrieved is None or retrieved > now: problems.append('invalid/future retrieval timestamp')
            elif oldest_retrieval is None or retrieved < oldest_retrieval: oldest_retrieval = retrieved
            key = (row['source'], row['region'], row['metric'])
            coverage.add(key)
            if row['source'] == 'FRED':
                try: sid = parse_qs(urlsplit(row['source_url']).query).get('id', [''])[0]
                except (TypeError, ValueError): sid = ''
                if sid not in SERIES or tuple(row[k] for k in ('region', 'metric', 'unit')) != SERIES[sid]: problems.append('FRED series mapping mismatch')
                if row['metric'] == 'unemployment' and finite(row['value']) and row['value'] > 100: problems.append('unemployment percentage above 100')
            elif row['source'] == 'Census ACS 5-year':
                if (row['metric'], row['unit']) not in ACS.values(): problems.append('Census metric/unit mismatch')
            if problems:
                invalid += 1
                if len(report['errors']) < 30: report['errors'].append({'row_number': count, 'problems': problems})
            if isinstance(row['period'], str): newest[key] = max(newest.get(key, ''), row['period'])
        report['observations'] = {'checked': count, 'invalid': invalid, 'oldest_retrieval': oldest_retrieval.isoformat() if oldest_retrieval else None}
        if not count: report['warnings'].append('No observations stored')
        fred_expected = {('FRED', region, metric) for region, metric, _ in SERIES.values()}
        census_regions = {'Bronx County, New York', 'Kings County, New York', 'New York County, New York', 'Queens County, New York', 'Richmond County, New York'} | {name + ' County, New Jersey' for name in 'Atlantic Bergen Burlington Camden Cape_May Cumberland Essex Gloucester Hudson Hunterdon Mercer Middlesex Monmouth Morris Ocean Passaic Salem Somerset Sussex Union Warren'.replace('Cape_May', 'Cape-May').split()}
        census_regions = {r.replace('Cape-May', 'Cape May') for r in census_regions}
        census_expected = {('Census ACS 5-year', region, metric) for region in census_regions for metric, _ in ACS.values()}
        for label, expected in [('FRED', fred_expected), ('historical_Census_2024', census_expected)]:
            missing = expected - coverage
            report['coverage'][label] = {'expected_series': len(expected), 'present_series': len(expected & coverage), 'missing_series': [list(x) for x in sorted(missing)]}
            if missing: report['warnings'].append(label + ': incomplete expected coverage')
        for key in fred_expected & coverage:
            try:
                if (now.date() - date.fromisoformat(newest[key])).days > 120:
                    report['warnings'].append('FRED latest period older than 120-day audit policy: ' + key[1] + ' / ' + key[2])
            except ValueError: pass
        report['warnings'].append('Census ingestion is a fixed historical 2024 vintage; retrieval freshness does not make it current.')
        for source in ('FRED', 'Census'):
            row = conn.execute('SELECT * FROM ingestion_runs WHERE source=? ORDER BY id DESC LIMIT 1', (source,)).fetchone() if 'ingestion_runs' in tables else None
            if not row:
                report['warnings'].append(source + ': no ingestion run'); continue
            finished = timestamp(row['finished_at'])
            stale = finished is None or (now - finished).total_seconds() > 2 * 86400 or finished > now
            report['latest_runs'].append({'source': source, 'status': row['status'], 'finished_at': row['finished_at'], 'stale_by_48_hour_policy': stale})
            if stale or row['status'] != 'ok': report['warnings'].append(source + ': latest ingestion failed or needs freshness review')
        for table, column in [('area_cache', 'payload'), ('business_plans', 'snapshot')]:
            checked = malformed = unavailable = 0
            if table in tables:
                for row in conn.execute(f'SELECT {column} FROM {table} WHERE {column} IS NOT NULL'):
                    checked += 1
                    try: errors, gaps = validate_snapshot(json.loads(row[0]))
                    except (ValueError, TypeError): errors, gaps = ['Invalid JSON'], []
                    if errors:
                        malformed += 1
                        if len(report['errors']) < 30: report['errors'].append({'table': table, 'row_number': checked, 'problems': errors[:10]})
                    if gaps: unavailable += 1
            report['snapshots'][table] = {'checked': checked, 'malformed': malformed, 'unavailable_stale_or_incomplete': unavailable}
            if not checked or unavailable: report['warnings'].append(table + ': no complete current coverage demonstrated')
        report['status'] = 'failed' if report['errors'] else 'review_required' if report['warnings'] else 'structure_passed'
        return report
    finally:
        conn.close()


def live_probes():
    """A single small site sample is reachability/shape evidence, never all-USA validation."""
    import requests
    from app.area import businesses, demographics
    def fred_probe():
        url = 'https://fred.stlouisfed.org/graph/fredgraph.csv'
        with requests.get(url, params={'id': 'NYUR', 'cosd': '2024-01-01'}, timeout=(5, 22), stream=True) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(16384):
                data.extend(chunk)
                if len(data) > 1_000_000: raise ValueError('Response exceeds audit limit')
        rows = list(csv.DictReader(io.StringIO(data.decode('utf-8-sig'))))
        if not rows or 'NYUR' not in rows[0]: raise ValueError('Unexpected CSV shape')
        numbers = [float(r['NYUR']) for r in rows if r['NYUR'] not in ('', '.')]
        if not numbers or not all(finite(v) and v <= 100 for v in numbers): raise ValueError('Invalid unemployment observations')
        return {'sample_rows': len(numbers)}
    def run(name, fn):
        try:
            result = fn()
            return {'source': name, 'status': 'reachable_sample_parsed', 'accuracy_verified': False,
                    'sample_count': len(result.get('records', [])) if name == 'OpenStreetMap' else result.get('sample_rows'),
                    'release_year': result.get('release_year')}
        except Exception as error:
            return {'source': name, 'status': 'unavailable', 'accuracy_verified': False, 'error_type': type(error).__name__, 'message': 'Live probe failed; no substitute values used. Check provider/network configuration.'}
    jobs = [('Census', lambda: demographics(40.7128, -74.006)), ('OpenStreetMap', lambda: businesses(40.7128, -74.006, .25)), ('FRED', fred_probe)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        return list(pool.map(lambda job: run(*job), jobs))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=os.getenv('EIE_DB_PATH', str(ROOT / 'data' / 'eie.sqlite3')))
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = audit_database(args.db)
    report['live_probes'] = live_probes() if args.live else {'status': 'not_requested'}
    report['launch_approved'] = False
    report['launch_note'] = 'This audit cannot approve commercial launch. Require hosted security, billing lifecycle, restore tests, provider permission/coverage, real customer validation and independent sample reconciliation.'
    destination = args.output or ROOT / 'data' / 'audits' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '.json')
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2, allow_nan=False), encoding='utf-8')
    print(json.dumps({'report': str(destination), 'status': report['status'], 'observations': report['observations'], 'live_probes': report['live_probes'], 'launch_approved': False}, indent=2))
    return 1 if report['errors'] or args.live and any(r['status'] == 'unavailable' for r in report['live_probes']) else 0


if __name__ == '__main__':
    raise SystemExit(main())
