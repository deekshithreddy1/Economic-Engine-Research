import csv, io, os, math
from datetime import date
import requests
from app.db import connect, initialize
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SERIES = {'NYUR':('New York State','unemployment','percent'), 'NJUR':('New Jersey','unemployment','percent'), 'NYNA':('New York State','nonfarm employment','thousands of jobs'), 'NJNA':('New Jersey','nonfarm employment','thousands of jobs')}
BOROUGHS={'005','047','061','081','085'}
ACS={'B01003_001E':('population','people'),'B19013_001E':('median household income','USD'),'B25064_001E':('median gross rent','USD/month'),'B08301_010E':('public transit commuters','workers')}
def session():
    s=requests.Session(); s.mount('https://',HTTPAdapter(max_retries=Retry(total=2,backoff_factor=1,status_forcelist=[429,500,502,503,504]))); return s

def fred(s):
    for sid,(region,metric,unit) in SERIES.items():
        url=f'https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}'
        r=s.get(url,timeout=30); r.raise_for_status()
        for row in csv.DictReader(io.StringIO(r.text)):
            raw=row[sid]
            if raw in ('','.'): continue
            yield ('FRED',region,metric,date.fromisoformat(row.get('observation_date') or row['DATE']).isoformat(),float(raw),unit,url)

def census(s):
    # Fixed released vintage; annual estimates, not live mobility.
    year=2024; url=f'https://api.census.gov/data/{year}/acs/acs5'
    for state in ('34','36'):
        params={'get':'NAME,'+','.join(ACS),'for':'county:*','in':'state:'+state}
        if os.getenv('CENSUS_API_KEY'): params['key']=os.environ['CENSUS_API_KEY']
        r=s.get(url,params=params,timeout=30); r.raise_for_status(); data=r.json()
        for values in data[1:]:
            row=dict(zip(data[0],values))
            if state=='36' and row['county'] not in BOROUGHS: continue
            for field,(metric,unit) in ACS.items():
                if row[field] is None: continue
                v=float(row[field])
                if v<0 or not math.isfinite(v): continue
                yield ('Census ACS 5-year',row['NAME'],metric,date(year,12,31).isoformat(),v,unit,url)

def run():
    initialize()
    results=[]
    with session() as s:
        for name,loader in [('FRED',fred),('Census',census)]:
            try:
                rows=list(loader(s))
                if not rows: raise ValueError('No observations returned')
                with connect() as conn:
                    conn.executemany('''INSERT INTO observations(source,region,metric,period,value,unit,source_url) VALUES (?,?,?,?,?,?,?) ON CONFLICT(source,region,metric,period) DO UPDATE SET value=excluded.value,unit=excluded.unit,source_url=excluded.source_url,fetched_at=CURRENT_TIMESTAMP''',rows)
                status,detail='ok',f'{len(rows)} observations upserted'
            except Exception as e:
                status,detail='error',type(e).__name__ # avoid exposing API keys in URLs
            with connect() as conn:
                conn.execute('INSERT INTO ingestion_runs(source,status,detail) VALUES (?,?,?)',(name,status,detail))
            results.append(dict(source=name,status=status,detail=detail))
    return results
if __name__=='__main__':
    import json
    results=run(); print(json.dumps(results,indent=2)); raise SystemExit(any(x['status']=='error' for x in results))
