"""Recorded monthly business results, compared with a frozen budget version."""
import json
import re
from datetime import date, datetime, timezone
from pydantic import Field, field_validator
from app.db import connect
from app.plans import StrictModel, get_plan


class ActualMonth(StrictModel):
    month: str
    revenue: float = Field(ge=0, le=1_000_000_000)
    variable_costs: float = Field(ge=0, le=1_000_000_000)
    labor: float = Field(ge=0, le=1_000_000_000)
    occupancy: float = Field(ge=0, le=1_000_000_000)
    other_fixed: float = Field(ge=0, le=1_000_000_000)
    debt: float = Field(ge=0, le=1_000_000_000)
    capital_reserve: float = Field(ge=0, le=1_000_000_000)
    source: str = Field(min_length=3, max_length=1500)
    notes: str = Field('', max_length=2000)

    @field_validator('month')
    @classmethod
    def valid_month(cls, value):
        if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', value):
            raise ValueError('Use YYYY-MM')
        if value >= date.today().strftime('%Y-%m'):
            raise ValueError('Use a completed month; partial months are not comparable')
        return value

    @field_validator('source')
    @classmethod
    def source_present(cls, value):
        if len(value.strip()) < 3: raise ValueError('Record the source document reference')
        return value.strip()


def initialize_actuals():
    with connect() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS monthly_actuals(
            plan_id TEXT NOT NULL, owner_id TEXT NOT NULL, month TEXT NOT NULL,
            payload TEXT NOT NULL, budget TEXT, budget_revision INTEGER NOT NULL,
            updated_at TEXT NOT NULL, PRIMARY KEY(plan_id,owner_id,month))''')


def review(actual, budget):
    operating = actual.revenue - actual.variable_costs - actual.labor - actual.occupancy - actual.other_fixed
    cash = operating - actual.debt - actual.capital_reserve
    actions = []
    if cash < 0:
        actions.append('Recorded outflows exceed sales. Review the cash balance and near-term payment commitments.')
    if actual.revenue > 0 and actual.variable_costs >= actual.revenue:
        actions.append('Variable costs consume all recorded sales. Reconcile costs, pricing, refunds and category assignments.')
    variances = None
    if budget:
        variances = {'revenue':actual.revenue-budget['revenue'], 'labor':actual.labor-budget['loaded_labor'],
                     'occupancy':actual.occupancy-budget['occupancy'], 'cash_flow':cash-budget['cash_after_debt_reserve']}
        if variances['revenue'] < 0:
            actions.append('Sales are below the saved budget. Separate transaction-count changes from changes in average sale before changing spending.')
        if variances['labor'] > 0:
            actions.append('Labor spending exceeds the saved budget. Reconcile paid hours, overtime and employer costs.')
        if variances['occupancy'] > 0:
            actions.append('Occupancy exceeds the saved budget. Check lease charges, escalations and timing of payments.')
    else:
        actions.append('No complete budget existed when this month was first recorded. Actual results are shown without a budget comparison.')
    return {'operating_surplus':operating, 'cash_after_debt_reserve':cash, 'variances':variances, 'actions':actions,
            'limits':'User-recorded management figures, not audited accounts or a forecast. Sales exclude collected tax; income tax and working-capital timing are excluded. Expense variance above zero means higher spending.'}


def save_actual(plan_id, owner_id, actual):
    # Lock ownership/budget and write in one transaction, preventing deletion races.
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        saved=get_plan(plan_id,owner_id)
        if not saved: raise KeyError('Plan not found')
        old=conn.execute('SELECT budget,budget_revision FROM monthly_actuals WHERE plan_id=? AND owner_id=? AND month=?',
                         (plan_id,owner_id,actual.month)).fetchone()
        budget=old['budget'] if old else json.dumps(saved['report']['metrics'])
        revision=old['budget_revision'] if old else saved['plan']['revision']
        conn.execute('''INSERT INTO monthly_actuals VALUES(?,?,?,?,?,?,?)
                     ON CONFLICT(plan_id,owner_id,month) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at''',
                     (plan_id,owner_id,actual.month,actual.model_dump_json(),budget,revision,datetime.now(timezone.utc).isoformat()))
    return list_actuals(plan_id,owner_id)


def list_actuals(plan_id,owner_id):
    if not get_plan(plan_id,owner_id): raise KeyError('Plan not found')
    with connect() as conn:
        rows=conn.execute('SELECT * FROM monthly_actuals WHERE plan_id=? AND owner_id=? ORDER BY month DESC',(plan_id,owner_id)).fetchall()
    return [{'actual':json.loads(row['payload']), 'budget_revision':row['budget_revision'], 'updated_at':row['updated_at'],
             'review':review(ActualMonth.model_validate_json(row['payload']),json.loads(row['budget']) if row['budget'] else None)} for row in rows]
