"""Evidence-backed local business plans and deterministic budget calculations."""
from datetime import date, datetime, timezone
from typing import Literal
from uuid import uuid4
import json
from pydantic import BaseModel, Field, ConfigDict, field_validator
from app.db import connect

FIELDS = {
 'transactions_day':('Transactions per operating day','transactions/day'),
 'days_month':('Operating days per month','days/month'),
 'ticket':('Average sale excluding sales tax','$ / transaction'),
 'cogs_pct':('Product / ingredient variable costs','% of revenue'),
 'payment_pct':('Variable payment and delivery costs','% of revenue'),
 'rent':('Base commercial rent','$ / month'),
 'occupancy':('Lease extras and occupancy taxes','$ / month'),
 'insurance':('Business insurance','$ / month'),
 'utilities':('Utilities','$ / month'),
 'other_fixed':('Other fixed costs including owner pay not in staffing','$ / month'),
 'payroll_pct':('Employer payroll burden budget','% of wages'),
 'benefits':('Employee benefits not in payroll burden','$ / month'),
 'debt':('Debt principal and interest','$ / month'),
 'maintenance':('Recurring capital replacement reserve','$ / month'),
 'startup':('One-time startup spending excluding deposit','$'),
 'deposit':('Refundable lease and utility deposits','$'),
 'cash':('Cash available before opening','$'),
 'sales_tax_pct':('Applicable sales tax budget rate','%'),
 'taxable_pct':('Share of sales subject to that rate','%')}
STATES=set('AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC'.split())
TASKS=[
 ('location','Confirm zoning, permitted use and lease conditions'),
 ('entity','Choose entity and register with the relevant state'),
 ('tax','Confirm federal, state and local tax registrations'),
 ('permits','Confirm activity-specific licenses, health and safety permits'),
 ('insurance','Obtain insurance and workers compensation quotes'),
 ('staffing','Confirm wages, overtime treatment, scheduling and payroll setup'),
 ('vendors','Verify supplier pricing, payment terms and inventory needs'),
 ('opening','Confirm inspections, opening budget and cash reserve'),
 ('weekly','Reconcile weekly sales, labor, waste and cash'),
 ('monthly','Review monthly profitability, taxes, lease costs and renewals')]

class StrictModel(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)

class Evidence(StrictModel):
    value:float|None=Field(None,ge=0,le=1_000_000_000)
    basis:Literal['unknown','assumption','quote','record','official']='unknown'
    source:str=Field('',max_length=1500)
    observed_on:date|None=None
    @field_validator('observed_on')
    @classmethod
    def no_future_date(cls,value):
        if value and value>date.today(): raise ValueError('Observation date cannot be in the future')
        return value

class Role(StrictModel):
    name:str=Field('',max_length=100)
    count:int|None=Field(None,ge=0,le=10000)
    hours:float|None=Field(None,ge=0,le=168)
    overtime_hours:float|None=Field(None,ge=0,le=168)
    overtime_multiplier:float|None=Field(None,ge=1,le=5)
    wage:Evidence

class Task(StrictModel):
    id:str=Field(max_length=50)
    status:Literal['todo','in_progress','done']='todo'
    due:date|None=None
    notes:str=Field('',max_length=2000)

class Plan(StrictModel):
    name:str=Field(min_length=1,max_length=150)
    business_type:Literal['restaurant','retail','service']='restaurant'
    state:str='NY'
    location:str=Field('',max_length=250)
    latitude:float|None=Field(None,ge=18,le=72)
    longitude:float|None=Field(None,ge=-180,le=180)
    radius:float=Field(1,ge=.25,le=5)
    inputs:dict[str,Evidence]=Field(default_factory=dict,max_length=30)
    roles:list[Role]=Field(default_factory=list,max_length=40)
    tasks:list[Task]=Field(default_factory=list,max_length=30)
    notes:str=Field('',max_length=10000)
    watch:bool=False
    revision:int=Field(0,ge=0)
    @field_validator('state')
    @classmethod
    def valid_state(cls,value):
        value=value.upper()
        if value not in STATES: raise ValueError('Use a US state abbreviation or DC')
        return value
    @field_validator('inputs')
    @classmethod
    def valid_inputs(cls,values):
        for key,evidence in values.items():
            if key not in FIELDS: raise ValueError('Unknown cost field')
            if evidence.value is not None:
                if key.endswith('_pct') and evidence.value>100: raise ValueError('Percentages must be 0–100')
                if key=='days_month' and evidence.value>31: raise ValueError('Operating days cannot exceed 31')
        return values


def evaluate(plan:Plan):
    missing=[key for key in FIELDS if key not in plan.inputs or plan.inputs[key].value is None]
    issues=[]; evidence_issues=[]
    for key,item in plan.inputs.items():
        if item.value is None: continue
        age=(date.today()-item.observed_on).days if item.observed_on else None
        if item.basis in ('unknown','assumption') or not item.source.strip() or age is None or age>90:
            evidence_issues.append({'field':key,'reason':'Assumed, unsourced, undated, or older than the 90-day review policy'})
    if not plan.roles: missing.append('staffing')
    for i,role in enumerate(plan.roles):
        if role.wage.value is None or not role.name.strip() or any(getattr(role,k) is None for k in ('count','hours','overtime_hours','overtime_multiplier')): missing.append('staffing_'+str(i))
        if role.hours is not None and role.overtime_hours is not None and role.hours+role.overtime_hours>168: issues.append('Total hours per employee exceed hours in a week.')
        e=role.wage
        if e.basis in ('unknown','assumption') or not e.source.strip() or not e.observed_on or (date.today()-e.observed_on).days>90:
            evidence_issues.append({'field':role.name,'reason':'Staff wage evidence needs review'})
    result={'missing':missing,'evidence_issues':evidence_issues,'issues':issues,'status':'incomplete','metrics':None,'scenarios':[],'monthly_cash':[]}
    if missing or issues: return result
    v={key:plan.inputs[key].value for key in FIELDS}
    if v['cogs_pct']+v['payment_pct']>=100:
        result['issues'].append('Variable costs consume all or more of revenue. Break-even is not achievable.');return result
    wages=sum(r.count*(r.hours+r.overtime_hours*r.overtime_multiplier)*r.wage.value*52/12 for r in plan.roles)
    labor=wages*(1+v['payroll_pct']/100)+v['benefits']
    fixed=v['rent']+v['occupancy']+v['insurance']+v['utilities']+v['other_fixed']+labor
    contribution_rate=1-(v['cogs_pct']+v['payment_pct'])/100
    revenue=v['transactions_day']*v['days_month']*v['ticket']
    operating=revenue*contribution_rate-fixed
    net=operating-v['debt']-v['maintenance']
    startup=v['startup']+v['deposit']; opening=v['cash']-startup
    break_even_revenue=(fixed+v['debt']+v['maintenance'])/contribution_rate
    break_even_day=break_even_revenue/(v['ticket']*v['days_month']) if v['ticket']*v['days_month']>0 else None
    tax_collected=revenue*v['taxable_pct']/100*v['sales_tax_pct']/100
    result['metrics']={'revenue':revenue,'wages':wages,'loaded_labor':labor,'occupancy':v['rent']+v['occupancy'],'fixed_costs':fixed,'operating_profit':operating,'cash_after_debt_reserve':net,'sales_tax_collected':tax_collected,'customer_receipts':revenue+tax_collected,'startup_cash_needed':startup,'cash_after_opening':opening,'break_even_revenue':break_even_revenue,'break_even_transactions_day':break_even_day,'runway_months':max(0,opening)/-net if net<0 else None}
    for label,factor in [('Demand -20%',.8),('Base assumptions',1),('Demand +20%',1.2)]:
        sales=revenue*factor;flow=sales*contribution_rate-fixed-v['debt']-v['maintenance']
        result['scenarios'].append({'label':label,'revenue':sales,'monthly_cash_flow':flow,'cash_month_12':opening+flow*12})
    result['monthly_cash']=[{'month':month,'ending_cash':opening+net*month} for month in range(1,13)]
    if opening<0: result['issues'].append('Available cash does not cover startup spending and deposits.')
    if net<0: result['issues'].append('The entered demand does not cover wages, occupancy, debt and replacement reserves.')
    if break_even_day is not None and break_even_day>v['transactions_day']: result['issues'].append('Break-even requires more daily transactions than your current assumption.')
    result['status']='scenario_only' if evidence_issues else 'documented_inputs'
    return result


def initialize_plans():
    with connect() as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS business_plans(id TEXT PRIMARY KEY, name TEXT NOT NULL, payload TEXT NOT NULL, revision INTEGER NOT NULL, updated_at TEXT NOT NULL, next_refresh REAL, last_attempt TEXT, snapshot TEXT)''')
        columns={row['name'] for row in conn.execute('PRAGMA table_info(business_plans)')}
        if 'owner_id' not in columns:
            conn.execute("ALTER TABLE business_plans ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'local'")
        conn.execute('CREATE INDEX IF NOT EXISTS idx_plan_owner ON business_plans(owner_id)')


def list_plans(owner_id="local"):
    with connect() as conn:
        return [dict(row) for row in conn.execute('SELECT id,name,revision,updated_at,next_refresh,last_attempt FROM business_plans WHERE owner_id=? ORDER BY updated_at DESC',(owner_id,))]

def get_plan(plan_id,owner_id="local"):
    with connect() as conn: row=conn.execute('SELECT * FROM business_plans WHERE id=? AND owner_id=?',(plan_id,owner_id)).fetchone()
    if not row: return None
    plan=Plan.model_validate_json(row['payload'])
    return {'id':row['id'],'plan':plan.model_dump(mode='json'),'report':evaluate(plan),'updated_at':row['updated_at'],'last_attempt':row['last_attempt'],'next_refresh':row['next_refresh'],'snapshot':json.loads(row['snapshot']) if row['snapshot'] else None}

def save_plan(plan,plan_id=None,owner_id="local",max_plans=100):
    if plan.watch and (plan.latitude is None or plan.longitude is None): raise ValueError('Enter both coordinates before enabling monitoring')
    now=datetime.now(timezone.utc).isoformat()
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if plan_id:
            if conn.execute('SELECT count(*) FROM business_plans WHERE owner_id=?',(owner_id,)).fetchone()[0]>max_plans: raise ValueError('Saved plans exceed your subscription limit. Export and delete excess plans before editing.')
            current=conn.execute('SELECT revision,payload,next_refresh FROM business_plans WHERE id=? AND owner_id=?',(plan_id,owner_id)).fetchone()
            if not current: raise KeyError('Plan not found')
            if plan.revision!=current['revision']: raise RuntimeError('Plan changed elsewhere. Reload before saving.')
            previous=json.loads(current['payload']); changed=any(previous.get(k)!=getattr(plan,k) for k in ('latitude','longitude','radius'))
            plan=plan.model_copy(update={'revision':plan.revision+1})
            due=(0 if changed or current['next_refresh'] is None else current['next_refresh']) if plan.watch else None
            conn.execute('UPDATE business_plans SET name=?,payload=?,revision=?,updated_at=?,next_refresh=?,snapshot=CASE WHEN ? THEN NULL ELSE snapshot END WHERE id=?',(plan.name,plan.model_dump_json(),plan.revision,now,due,int(changed),plan_id))
        else:
            count=conn.execute('SELECT COUNT(*) FROM business_plans WHERE owner_id=?',(owner_id,)).fetchone()[0]
            if count>=max_plans: raise ValueError('Your plan limit has been reached. Archive or delete a plan before creating another.')
            plan_id=str(uuid4());plan=plan.model_copy(update={'revision':1})
            conn.execute('INSERT INTO business_plans(id,name,payload,revision,updated_at,next_refresh,owner_id) VALUES(?,?,?,?,?,?,?)',(plan_id,plan.name,plan.model_dump_json(),1,now,0 if plan.watch else None,owner_id))
    return get_plan(plan_id,owner_id)


def delete_plan(plan_id,owner_id="local"):
    with connect() as conn:
        changed=conn.execute('DELETE FROM business_plans WHERE id=? AND owner_id=?',(plan_id,owner_id))
        if changed.rowcount!=1: raise KeyError('Plan not found')
        conn.execute('DELETE FROM monthly_actuals WHERE plan_id=? AND owner_id=?',(plan_id,owner_id))
