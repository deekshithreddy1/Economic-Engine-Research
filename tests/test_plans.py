import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from pydantic import ValidationError
from app.plans import Evidence,Role,Plan,FIELDS,evaluate,initialize_plans,save_plan,get_plan
from app.monitor import refresh_due
from app.db import connect


def fixture():
    inputs={key:Evidence(value=0,basis='record',source='TEST FIXTURE, not real data',observed_on=date.today()) for key in FIELDS}
    values={'transactions_day':100,'days_month':30,'ticket':20,'cogs_pct':30,'payment_pct':3,'rent':3000,'occupancy':500,'insurance':200,'utilities':600,'other_fixed':1000,'payroll_pct':10,'benefits':300,'debt':500,'maintenance':200,'startup':10000,'deposit':3000,'cash':20000,'sales_tax_pct':8,'taxable_pct':100}
    for key,value in values.items():inputs[key]=inputs[key].model_copy(update={'value':value})
    wage=Evidence(value=10,basis='record',source='TEST FIXTURE',observed_on=date.today())
    role=Role(name='Test role',count=2,hours=20,overtime_hours=0,overtime_multiplier=1.5,wage=wage)
    return Plan(name='TEST BUSINESS',inputs=inputs,roles=[role])

class PlanTests(unittest.TestCase):
    def test_unknown_costs_withhold_results(self):
        result=evaluate(Plan(name='Unknown'))
        self.assertIsNone(result['metrics']);self.assertIn('rent',result['missing']);self.assertIn('staffing',result['missing'])

    def test_cashflow_tax_and_deposit_are_separate(self):
        r=evaluate(fixture());m=r['metrics']
        self.assertEqual(m['revenue'],60000)
        self.assertEqual(m['sales_tax_collected'],4800)
        self.assertEqual(m['customer_receipts'],64800)
        self.assertAlmostEqual(m['wages'],1733.333333,places=5)
        self.assertAlmostEqual(m['cash_after_debt_reserve'],31993.333333,places=5)
        self.assertEqual(m['cash_after_opening'],7000)
        self.assertEqual(r['status'],'documented_inputs')
        self.assertAlmostEqual(r['monthly_cash'][-1]['ending_cash'],7000+12*m['cash_after_debt_reserve'])

    def test_overtime_and_explicit_assumptions(self):
        p=fixture();p.roles[0].overtime_hours=5;p.roles[0].wage.basis='assumption'
        r=evaluate(p)
        self.assertAlmostEqual(r['metrics']['wages'],2*(20+5*1.5)*10*52/12)
        self.assertEqual(r['status'],'scenario_only')

    def test_negative_margin_not_reported_profitable(self):
        p=fixture();p.inputs['cogs_pct'].value=100
        self.assertIsNone(evaluate(p)['metrics'])

    def test_invalid_numbers_and_unknown_state(self):
        for value in [float('nan'),float('inf'),-1]:
            with self.assertRaises(ValidationError):Evidence(value=value)
        with self.assertRaises(ValidationError):Plan(name='Bad',state='XX')
        with self.assertRaises(ValidationError):Plan(name='Bad',inputs={'sales_tax_pct':{'value':101}})

    def test_saved_plan_revision_and_location_changes(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'EIE_DB_PATH':str(Path(d)/'test.sqlite3')}):
            initialize_plans();p=fixture();p.watch=True;p.latitude=40;p.longitude=-74
            saved=save_plan(p);saved_plan=Plan.model_validate(saved['plan'])
            saved_plan.name='Changed';updated=save_plan(saved_plan,saved['id'])
            self.assertEqual(updated['plan']['revision'],2)
            with self.assertRaises(RuntimeError):save_plan(saved_plan,saved['id'])
            with connect() as conn:conn.execute('UPDATE business_plans SET snapshot=? WHERE id=?',('{"old":true}',saved['id']))
            new=Plan.model_validate(updated['plan']);new.latitude=41
            self.assertIsNone(save_plan(new,saved['id'])['snapshot'])

    def test_failed_monitor_preserves_old_success_as_stale(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{'EIE_DB_PATH':str(Path(d)/'test.sqlite3')}):
            initialize_plans();p=fixture();p.watch=True;p.latitude=40;p.longitude=-74;saved=save_plan(p)
            ok={'businesses':{'status':'ok','records':[{'name':'Fixture only'}]},'demographics':{'status':'ok','values':{}}}
            with patch('app.monitor.analyze_area',return_value=ok):refresh_due()
            with connect() as conn:conn.execute('UPDATE business_plans SET next_refresh=0')
            failed={k:{'status':'unavailable','message':'test failure'} for k in ['businesses','demographics']}
            with patch('app.monitor.analyze_area',return_value=failed):refresh_due()
            result=get_plan(saved['id'])['snapshot']
            self.assertEqual(result['businesses']['status'],'stale')
            self.assertEqual(result['businesses']['records'][0]['name'],'Fixture only')
            self.assertIn('last_success_at',result['businesses'])

if __name__=='__main__':unittest.main()
