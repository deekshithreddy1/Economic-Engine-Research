from pathlib import Path
from contextlib import asynccontextmanager
from app.db import connect, initialize
from fastapi import FastAPI, Query, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi import HTTPException
import asyncio
from contextlib import suppress
from app.plans import Plan, FIELDS, TASKS, initialize_plans, list_plans, get_plan, save_plan, evaluate, delete_plan
from app.monitor import monitor_loop
from app.area import remote_json
from app.plans import STATES
from app.accounts import initialize_accounts, router as account_router, current_account, entitlement, production, guard_request
from app.actuals import initialize_actuals, ActualMonth, save_actual, list_actuals
import html
import logging
import time
from collections import defaultdict, deque

@asynccontextmanager
async def lifespan(app):
    initialize()
    initialize_plans()
    initialize_actuals()
    initialize_accounts()
    monitor=asyncio.create_task(monitor_loop())
    try:
        yield
    finally:
        monitor.cancel()
        with suppress(asyncio.CancelledError): await monitor

app=FastAPI(title='Economic Intelligence Engine', lifespan=lifespan, docs_url=None if production() else '/docs', redoc_url=None if production() else '/redoc', openapi_url=None if production() else '/openapi.json')
app.include_router(account_router)
_rate_buckets=defaultdict(deque)

@app.middleware('http')
async def security_boundary(request:Request, call_next):
    try:
        guard_request(request)
        if request.method in ('POST','PUT','PATCH'):
            try: length=int(request.headers.get('content-length','0'))
            except ValueError: raise HTTPException(400,'Invalid request length')
            if length>262144: raise HTTPException(413,'Request too large')
            # Bound streamed bodies too; content-length alone is not trustworthy.
            body=b''
            async for chunk in request.stream():
                body+=chunk
                if len(body)>262144: raise HTTPException(413,'Request too large')
            request._body=body
        if request.url.path.startswith('/api/') and request.url.path!='/api/billing/webhook':
            now=time.monotonic();key=request.client.host if request.client else 'unknown'
            if key not in _rate_buckets and len(_rate_buckets)>10000:
                for old in list(_rate_buckets):
                    if not _rate_buckets[old] or _rate_buckets[old][-1]<now-60: del _rate_buckets[old]
                if len(_rate_buckets)>10000: raise HTTPException(429,'Server busy. Retry shortly.')
            bucket=_rate_buckets[key]
            while bucket and bucket[0]<now-60: bucket.popleft()
            if len(bucket)>=120: raise HTTPException(429,'Too many requests. Retry after one minute.')
            bucket.append(now)
        response=await call_next(request)
    except HTTPException as error:
        response=JSONResponse({'detail':error.detail},status_code=error.status_code)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Referrer-Policy']='same-origin'
    response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    if production(): response.headers['Strict-Transport-Security']='max-age=31536000'
    if not request.url.path.startswith('/assets/'): response.headers['Cache-Control']='no-store'
    return response


def paid_account(account=Depends(current_account)):
    if not entitlement(account)['active']: raise HTTPException(402,'An active subscription is required. Your saved data remains available to read and export.')
    return account

app.mount('/assets', StaticFiles(directory=Path(__file__).parent / 'assets'), name='assets')
def query(sql,params=()):
    with connect() as conn:
        return [dict(row) for row in conn.execute(sql,params).fetchall()]
@app.get('/',response_class=HTMLResponse)
def home(request:Request):
    if production():
        try: current_account(request)
        except HTTPException: return RedirectResponse('/account')
    return Path(__file__).with_name('workspace.html').read_text(encoding='utf-8')

@app.get('/account',response_class=HTMLResponse)
def account_page(): return Path(__file__).with_name('account.html').read_text(encoding='utf-8')

@app.get('/area-explorer',response_class=HTMLResponse)
def explorer(account=Depends(paid_account)): return Path(__file__).with_name('index.html').read_text(encoding='utf-8').replace('<body>', '<body data-owner="'+html.escape(account['id'],quote=True)+'">')
@app.get('/research', response_class=HTMLResponse)
def research(account=Depends(paid_account)): return Path(__file__).with_name('research.html').read_text(encoding='utf-8').replace('<body>', '<body data-owner="'+html.escape(account['id'],quote=True)+'">')

@app.get('/api/area')
def area(lat:float=Query(...,ge=18,le=72), lon:float=Query(...,ge=-180,le=180), radius:float=Query(1,ge=0.25,le=5),account=Depends(paid_account)):
    from app.area import analyze_area
    return analyze_area(lat,lon,radius)
@app.get('/api/health')
def health():
    return {**query('SELECT 1 AS ok')[0], 'service':'economic-intelligence-engine', 'version':'0.5'}

@app.get('/api/workspace')
def workspace(account=Depends(current_account)):
    access=entitlement(account)
    return {'fields':FIELDS,'tasks':TASKS,'plans':list_plans(account['id']),'account':{'email':account.get('email'),'access':access},'billing':{'status':'configured' if production() else 'local_only','mode':'Subscription workspace' if production() else 'Local evaluation','tiers':[{'id':'owner','name':'Owner','scope':'One saved business plan, monthly reviews, exports and public source checks'},{'id':'operator','name':'Operator','scope':'Up to ten saved business plans, each with monthly reviews, exports and public source checks'}]},'refresh_policy':'Watched locations checked daily while the server runs and subscription is active; failed refreshes retried hourly. ACS is an annual release, not live household data.'}

@app.post('/api/plans/evaluate')
def evaluate_plan(plan:Plan,account=Depends(paid_account)): return evaluate(plan)

@app.post('/api/plans')
def create_plan(plan:Plan,account=Depends(paid_account)):
    try: return save_plan(plan,owner_id=account['id'],max_plans=entitlement(account)['max_plans'])
    except ValueError as error: raise HTTPException(400,str(error))

@app.get('/api/plans/{plan_id}')
def read_plan(plan_id:str,account=Depends(current_account)):
    result=get_plan(plan_id,account['id'])
    if result is None: raise HTTPException(404,'Plan not found')
    return result

@app.put('/api/plans/{plan_id}')
def update_plan(plan_id:str,plan:Plan,account=Depends(paid_account)):
    try: return save_plan(plan,plan_id,owner_id=account['id'],max_plans=entitlement(account)['max_plans'])
    except KeyError: raise HTTPException(404,'Plan not found')
    except RuntimeError as error: raise HTTPException(409,str(error))
    except ValueError as error: raise HTTPException(400,str(error))

@app.get('/api/geocode')
def geocode(q:str=Query(...,min_length=6,max_length=300),account=Depends(paid_account)):
    try:
        result=remote_json('https://geocoding.geo.census.gov/geocoder/locations/onelineaddress',{'address':q,'benchmark':'Public_AR_Current','format':'json'})
        matches=[]
        for match in result['result']['addressMatches']:
            if match['addressComponents'].get('state') in STATES:
                matches.append({'address':match['matchedAddress'],'latitude':match['coordinates']['y'],'longitude':match['coordinates']['x'],'state':match['addressComponents']['state']})
        return {'matches':matches[:5],'source':'US Census address geocoder'}
    except Exception:
        raise HTTPException(503,'Address lookup unavailable. You can enter site coordinates manually; no location was guessed.')
@app.get('/api/latest')
def latest(account=Depends(paid_account)):
    return query('''SELECT source,region,metric,period,value,unit,source_url,fetched_at FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY source,region,metric ORDER BY period DESC) AS rank FROM observations) WHERE rank=1 ORDER BY source,region,metric''')
@app.get('/api/history')
def history(region:str,metric:str,limit:int=Query(60,ge=1,le=600),account=Depends(paid_account)):
    return query('SELECT * FROM observations WHERE region=? AND metric=? ORDER BY period DESC LIMIT ?',(region,metric,limit))
@app.get('/api/runs')
def runs(account=Depends(paid_account)): return query('SELECT * FROM ingestion_runs ORDER BY id DESC LIMIT 20')


@app.delete('/api/plans/{plan_id}')
def remove_plan(plan_id:str,account=Depends(current_account)):
    try: delete_plan(plan_id,account['id']); return {'deleted':True}
    except KeyError: raise HTTPException(404,'Plan not found')

@app.get('/api/plans/{plan_id}/actuals')
def read_actuals(plan_id:str,account=Depends(current_account)):
    try: return {'months':list_actuals(plan_id,account['id'])}
    except KeyError: raise HTTPException(404,'Plan not found')

@app.put('/api/plans/{plan_id}/actuals')
def write_actuals(plan_id:str,actual:ActualMonth,account=Depends(paid_account)):
    if len(list_plans(account['id']))>entitlement(account)['max_plans']: raise HTTPException(402,'Saved plans exceed your subscription limit. Export and delete excess plans before editing.')
    try: return {'months':save_actual(plan_id,account['id'],actual)}
    except KeyError: raise HTTPException(404,'Plan not found')
