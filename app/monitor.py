"""Daily checks for saved locations while this local server is running."""
import asyncio
import json
import time
import logging
from datetime import datetime, timezone
from app.db import connect
from app.area import analyze_area


def refresh_due():
    now=time.time()
    with connect() as conn:
        row=conn.execute('SELECT * FROM business_plans WHERE next_refresh IS NOT NULL AND next_refresh <= ? ORDER BY next_refresh LIMIT 1',(now,)).fetchone()
        if not row: return
        claimed=conn.execute('UPDATE business_plans SET next_refresh=? WHERE id=? AND next_refresh=?',(now+3600,row['id'],row['next_refresh']))
        if claimed.rowcount!=1: return
    from app.accounts import production, entitlement
    if production():
        access=entitlement({'id':row['owner_id']})
        from app.plans import list_plans
        if not access['active'] or len(list_plans(row['owner_id']))>access['max_plans']: return
    plan=json.loads(row['payload']);stamp=datetime.now(timezone.utc).isoformat()
    try:
        snapshot=analyze_area(plan['latitude'],plan['longitude'],plan['radius'],force=True)
    except Exception:
        snapshot={'fetched_at':stamp,'businesses':{'status':'unavailable','message':'Refresh failed; previous evidence may be retained.'},'demographics':{'status':'unavailable','message':'Refresh failed; previous evidence may be retained.'}}
    previous=json.loads(row['snapshot']) if row['snapshot'] else {}
    all_ok=all(snapshot[k]['status']=='ok' for k in ('businesses','demographics'))
    for key in ('businesses','demographics'):
        current=snapshot[key]
        if current['status']=='ok': current['last_success_at']=stamp
        elif previous.get(key,{}).get('status') in ('ok','stale'):
            snapshot[key]={**previous[key],'status':'stale','refresh_error':current.get('message','Refresh unavailable'),'failed_at':stamp}
    with connect() as conn:
        conn.execute('UPDATE business_plans SET snapshot=?,last_attempt=?,next_refresh=? WHERE id=? AND revision=?',(json.dumps(snapshot),stamp,now+(86400 if all_ok else 3600),row['id'],row['revision']))

async def monitor_loop():
    while True:
        try:
            from app.accounts import refresh_billing_due
            await asyncio.to_thread(refresh_billing_due)
            await asyncio.to_thread(refresh_due)
        except Exception: logging.getLogger(__name__).exception('Location monitor failed')
        await asyncio.sleep(15)
