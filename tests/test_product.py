import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from datetime import date
from pydantic import ValidationError
from app.plans import Plan, Role, initialize_plans, save_plan, get_plan, list_plans, evaluate, delete_plan
from app.actuals import ActualMonth, initialize_actuals, save_actual, list_actuals
from test_plans import fixture


class ProductTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,{'EIE_DB_PATH':str(Path(self.temp.name)/'test.sqlite3')})
        self.env.start();initialize_plans();initialize_actuals()
    def tearDown(self): self.env.stop();self.temp.cleanup()

    def test_tenants_and_quota(self):
        saved=save_plan(fixture(),owner_id='alice',max_plans=1)
        self.assertIsNone(get_plan(saved['id'],'bob'))
        self.assertEqual(list_plans('bob'),[])
        with self.assertRaises(KeyError):save_plan(Plan.model_validate(saved['plan']),saved['id'],owner_id='bob')
        with self.assertRaises(KeyError):delete_plan(saved['id'],'bob')
        with self.assertRaises(ValueError):save_plan(fixture(),owner_id='alice',max_plans=1)
        self.assertIsNotNone(save_plan(fixture(),owner_id='bob',max_plans=1))

    def test_incomplete_staffing_is_saveable_without_calculation(self):
        p=fixture();p.roles=[Role(wage={})]
        saved=save_plan(p)
        self.assertIsNone(saved['report']['metrics'])
        self.assertIn('staffing_0',saved['report']['missing'])

    def actual(self):
        return ActualMonth(month='2020-01',revenue=50000,variable_costs=18000,labor=2500,occupancy=3500,other_fixed=1800,debt=500,capital_reserve=200,source='TEST RECORD')

    def test_monthly_review_freezes_budget_and_checks_ownership(self):
        saved=save_plan(fixture(),owner_id='alice');key=saved['id']
        result=save_actual(key,'alice',self.actual())[0]
        self.assertEqual(result['review']['cash_after_debt_reserve'],23500)
        self.assertEqual(result['review']['variances']['revenue'],-10000)
        changed=Plan.model_validate(saved['plan']);changed.inputs['ticket'].value=99
        save_plan(changed,key,owner_id='alice')
        updated=save_actual(key,'alice',self.actual())[0]
        self.assertEqual(updated['budget_revision'],1)
        self.assertEqual(updated['review']['variances']['revenue'],-10000)
        with self.assertRaises(KeyError):list_actuals(key,'bob')
        with self.assertRaises(KeyError):save_actual(key,'bob',self.actual())
        delete_plan(key,'alice')
        self.assertIsNone(get_plan(key,'alice'))

    def test_actuals_reject_partial_month_and_nonfinite(self):
        payload=self.actual().model_dump()
        for update in [{'month':date.today().strftime('%Y-%m')},{'month':'2020-13'},{'labor':float('nan')},{'source':'   '}]:
            with self.assertRaises(ValidationError):ActualMonth(**{**payload,**update})
