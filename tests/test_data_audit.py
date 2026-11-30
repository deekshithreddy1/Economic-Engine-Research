import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from scripts.audit_data import audit_database, validate_snapshot, provenance, live_probes, timestamp


class DataAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'audit.sqlite3'
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript(Path('schema.sql').read_text())
            conn.execute('CREATE TABLE area_cache(payload TEXT)')
        self.now = datetime(2026, 11, 30, tzinfo=timezone.utc)

    def insert(self, value=4.2, period='2026-10-01', source_url='https://fred.stlouisfed.org/graph/fredgraph.csv?id=NYUR', metric='unemployment'):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute('INSERT INTO observations VALUES(?,?,?,?,?,?,?,?)', ('FRED', 'New York State', metric, period, value, 'percent', source_url, '2026-11-29 12:00:00'))

    def test_valid_row_does_not_imply_full_coverage_or_accuracy(self):
        self.insert()
        report = audit_database(self.path, self.now)
        self.assertEqual(report['observations']['invalid'], 0)
        self.assertEqual(report['coverage']['FRED']['present_series'], 1)
        self.assertEqual(report['coverage']['FRED']['expected_series'], 4)
        self.assertEqual(report['coverage']['historical_Census_2024']['expected_series'], 104)
        self.assertEqual(report['coverage']['historical_Census_2024']['present_series'], 0)
        self.assertFalse(report['accuracy_verified'])
        self.assertEqual(report['status'], 'review_required')

    def test_bad_numeric_period_and_provenance_detected(self):
        self.insert(value=float('inf'), period='2027-01-01', source_url='https://example.com/?key=private-token-value')
        report = audit_database(self.path, self.now)
        self.assertEqual(report['observations']['invalid'], 1)
        self.assertEqual(report['status'], 'failed')
        self.assertNotIn('private-token-value', json.dumps(report))
        self.assertGreaterEqual(len(report['errors'][0]['problems']), 3)

    def test_series_mapping_and_percentage(self):
        self.insert(value=101, source_url='https://fred.stlouisfed.org/graph/fredgraph.csv?id=NJUR')
        report = audit_database(self.path, self.now)
        self.assertIn('FRED series mapping mismatch', report['errors'][0]['problems'])
        self.assertIn('unemployment percentage above 100', report['errors'][0]['problems'])

    def test_malformed_cache_and_failed_run(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute('INSERT INTO area_cache VALUES (?)', ('{invalid',))
            conn.execute('INSERT INTO ingestion_runs(source,status,detail,finished_at) VALUES(?,?,?,?)', ('Census', 'error', 'secret detail', '2025-01-01'))
        report = audit_database(self.path, self.now)
        self.assertEqual(report['snapshots']['area_cache']['malformed'], 1)
        self.assertTrue(report['latest_runs'][0]['stale_by_48_hour_policy'])
        self.assertNotIn('secret detail', json.dumps(report))

    def test_unavailable_is_not_zero_or_invalid(self):
        errors, gaps = validate_snapshot({'businesses': {'status': 'unavailable'}, 'demographics': {'status': 'unavailable'}})
        self.assertEqual(errors, [])
        self.assertEqual(len(gaps), 2)

    def test_snapshot_detects_count_and_coordinate_errors(self):
        errors, _ = validate_snapshot({'businesses': {'status': 'ok', 'records': [{'category': 'cafe', 'latitude': 999, 'longitude': -74, 'distance_miles': 1, 'source_url': 'https://www.openstreetmap.org/node/1'}], 'counts': {'cafe': 0}}, 'demographics': {'status': 'unavailable'}})
        self.assertIn('businesses: invalid coordinates', errors)
        self.assertIn('businesses: counts do not match records', errors)

    def test_live_failure_is_sanitized_and_never_verified(self):
        import requests
        with patch('app.area.demographics', side_effect=requests.exceptions.ProxyError('secret')), patch('app.area.businesses', side_effect=requests.exceptions.ProxyError('secret')), patch('requests.get', side_effect=requests.exceptions.ProxyError('secret')):
            result = live_probes()
        self.assertEqual(len(result), 3)
        self.assertTrue(all(r['status'] == 'unavailable' and not r['accuracy_verified'] for r in result))
        self.assertNotIn('secret', json.dumps(result))

    def test_missing_database_is_not_created(self):
        missing = self.path.parent / 'missing.db'
        self.assertEqual(audit_database(missing)['status'], 'failed')
        self.assertFalse(missing.exists())

    def test_provenance_and_timestamp(self):
        self.assertFalse(provenance('FRED', 'https://fred.stlouisfed.org.evil.test/graph/fredgraph.csv?id=NYUR'))
        self.assertFalse(provenance('Census ACS 5-year', 'https://api.census.gov/data/2024/acs/acs5?key=private-token-value'))
        self.assertEqual(timestamp('2026-11-29T23:00:00-05:00').hour, 4)


if __name__ == '__main__': unittest.main()
