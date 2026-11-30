"""Bounded public-data area lookups. No synthetic population or competitor data."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
import os
import time
import requests
from app.db import connect

CATEGORIES = {'restaurant': 'Restaurants', 'cafe': 'Cafés', 'fast_food': 'Quick service', 'supermarket': 'Supermarkets', 'convenience': 'Convenience stores', 'bakery': 'Bakeries', 'pharmacy': 'Pharmacies', 'childcare': 'Childcare', 'fitness_centre': 'Fitness centers', 'laundry': 'Laundry', 'hairdresser': 'Hair salons', 'department_store': 'Department stores', 'wholesale': 'Wholesale stores'}

def remote_json(url, params):
    with requests.get(url, params=params, timeout=(5, 22), stream=True, headers={'User-Agent': 'EIE-local-research/0.2'}) as response:
        response.raise_for_status()
        chunks=[]; size=0
        for chunk in response.iter_content(65536):
            size += len(chunk)
            if size > 8_000_000:
                raise ValueError('Response exceeds local download limit')
            chunks.append(chunk)
        return json.loads(b''.join(chunks))

def distance_miles(lat, lon, other_lat, other_lon):
    a,b=math.radians(lat),math.radians(other_lat)
    h=math.sin((b-a)/2)**2+math.cos(a)*math.cos(b)*math.sin(math.radians(other_lon-lon)/2)**2
    return 3958.7613*2*math.asin(math.sqrt(min(1,max(0,h))))

def normalize_businesses(elements, lat, lon, radius):
    records=[]; seen=set()
    for item in elements:
        tags=item.get('tags',{})
        category=next((tags[k] for k in ['amenity','shop','leisure'] if tags.get(k) in CATEGORIES),None)
        center=item.get('center',item)
        if not category or 'lat' not in center or 'lon' not in center: continue
        latitude,longitude=float(center['lat']),float(center['lon'])
        if not math.isfinite(latitude) or not math.isfinite(longitude) or not -90<=latitude<=90 or not -180<=longitude<=180:
            raise ValueError('Invalid provider coordinates')
        if item.get('type') not in ('node','way','relation'):
            raise ValueError('Invalid mapped record type')
        distance=distance_miles(lat,lon,latitude,longitude)
        if distance>radius: continue
        name=tags.get('name') or tags.get('brand') or 'Unnamed mapped business'
        # Remove only exact nearby representations with the same name/category.
        fingerprint=(name.casefold(),category,round(latitude,5),round(longitude,5)) if name!='Unnamed mapped business' else (item['type'],item['id'])
        if fingerprint in seen: continue
        seen.add(fingerprint)
        records.append({'name':name,'category':category,'category_label':CATEGORIES[category], 'latitude':latitude,'longitude':longitude,'distance_miles':round(distance,3),'brand':tags.get('brand',''),'cuisine':tags.get('cuisine',''), 'source_url':f"https://www.openstreetmap.org/{item['type']}/{int(item['id'])}"})
    return sorted(records,key=lambda row:row['distance_miles'])

def businesses(lat,lon,radius):
    meters=round(radius*1609.344)
    clauses=[]
    for field,values in [('amenity',['restaurant','cafe','fast_food','pharmacy','childcare']),('shop',['supermarket','convenience','bakery','laundry','hairdresser','department_store','wholesale']),('leisure',['fitness_centre'])]:
        clauses.append(f'nwr(around:{meters},{lat},{lon})["{field}"~"^({"|".join(values)})$"];')
    query='[out:json][timeout:18];('+''.join(clauses)+');out center 3001;'
    data=remote_json('https://overpass-api.de/api/interpreter',{'data':query})
    if data.get('remark'): raise ValueError('Overpass returned an incomplete result')
    elements=data['elements']; truncated=len(elements)>=3001
    records=normalize_businesses(elements[:3000],lat,lon,radius)
    counts={key:sum(row['category']==key for row in records) for key in CATEGORIES}
    return {'status':'ok','records':records,'counts':counts,'truncated':truncated,'source':'OpenStreetMap contributors / Overpass','source_url':'https://www.openstreetmap.org/copyright','data_timestamp':data.get('osm3s',{}).get('timestamp_osm_base'), 'note':'Mapped listings, not a verified census of operating businesses. Distances use points or building centers and straight-line miles. Zero means none returned, not no local supply.'}

def demographics(lat,lon):
    import re
    vintages=remote_json('https://geocoding.geo.census.gov/geocoder/vintages',{'benchmark':'4','format':'json'})
    candidates=[]
    for v in vintages['vintages']:
        match=re.fullmatch(r'ACS(20\d{2})_Current',v['vintageName'])
        if match and 2020<=int(match[1])<datetime.now(timezone.utc).year:
            candidates.append((int(match[1]),v['vintageName']))
    if not candidates: raise ValueError('No supported ACS geography vintage available')
    variables={'population':'B01003_001','households':'B11001_001','median_household_income':'B19013_001','median_gross_rent':'B25064_001'}
    names=['NAME']+[code+suffix for code in variables.values() for suffix in ['E','M']]
    raw=None
    for year,vintage in sorted(set(candidates),reverse=True)[:3]:
        try:
            geo=remote_json('https://geocoding.geo.census.gov/geocoder/geographies/coordinates',{'x':lon,'y':lat,'benchmark':'Public_AR_Current','vintage':vintage,'layers':'Census Tracts','format':'json'})
            tract=geo['result']['geographies']['Census Tracts'][0]
            # US state/DC FIPS only; do not silently treat foreign locations as US.
            if tract['STATE'] not in {'01','02','04','05','06','08','09','10','11','12','13','15','16','17','18','19','20','21','22','23','24','25','26','27','28','29','30','31','32','33','34','35','36','37','38','39','40','41','42','44','45','46','47','48','49','50','51','53','54','55','56'}:
                raise ValueError('Choose a location in a US state or Washington DC')
            params={'get':','.join(names),'for':'tract:'+tract['TRACT'],'in':f"state:{tract['STATE']} county:{tract['COUNTY']}"}
            if os.environ.get('CENSUS_API_KEY'): params['key']=os.environ['CENSUS_API_KEY']
            raw=remote_json(f'https://api.census.gov/data/{year}/acs/acs5',params)
            break
        except requests.HTTPError as error:
            # A geocoder vintage can precede that year's ACS five-year release.
            if error.response is not None and error.response.status_code==404: continue
            raise
    if not isinstance(raw,list) or len(raw)<2: raise ValueError('No accessible ACS five-year release')
    row=dict(zip(raw[0],raw[1]))
    def value(code):
        try:
            number=float(row[code]); return number if math.isfinite(number) and number>=0 else None
        except (ValueError,TypeError,KeyError): return None
    return {'status':'ok','geography':row['NAME'],'geoid':tract['GEOID'],'release_year':year,'vintage':f'{year-4}?{year} ACS 5-year estimates','scope':'Census tract containing the center, NOT the selected radius','values':{key:{'estimate':value(code+'E'),'margin_of_error':value(code+'M')} for key,code in variables.items()},'source_url':'https://data.census.gov/profile?g=140XX00US'+tract['GEOID'],'note':f'Income is annual household income in {year} dollars, not disposable spending. Gross rent is residential monthly rent, not commercial rent. Margins of error are supplied by ACS. The newest accessible five-year release among the three latest supported geography vintages is selected.'}

def safe_load(loader,*args):
    try: return loader(*args)
    except (requests.RequestException,ValueError,KeyError,IndexError,TypeError) as error:
        # Never expose provider URLs that can contain a Census key.
        if isinstance(error, requests.exceptions.ProxyError):
            message='The configured network proxy could not be reached. Start the app in a terminal with working internet/proxy access. No data was substituted.'
        elif isinstance(error, requests.exceptions.Timeout):
            message='The public provider timed out. Try again after a few minutes. No data was substituted.'
        elif isinstance(error, json.JSONDecodeError) and loader is demographics:
            message='Census returned a non-JSON response. Check provider access and whether CENSUS_API_KEY is required. No data was substituted.'
        else:
            message='Public source could not be loaded. Check internet access or provider availability. No data was substituted.'
        return {'status':'unavailable','error':type(error).__name__,'message':message}

def analyze_area(lat,lon,radius,force=False):
    key='v3:'+json.dumps([float(lat),float(lon),float(radius)])
    now=time.time()
    with connect() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS area_cache (key TEXT PRIMARY KEY, created REAL NOT NULL, ttl INTEGER NOT NULL, payload TEXT NOT NULL)')
        cached=conn.execute('SELECT * FROM area_cache WHERE key=?',(key,)).fetchone()
        if cached and not force and now-cached['created']<cached['ttl']:
            result=json.loads(cached['payload']);result['cached']=True;return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        business_future=pool.submit(safe_load,businesses,lat,lon,radius)
        census_future=pool.submit(safe_load,demographics,lat,lon)
        business=business_future.result();census=census_future.result()
    result={'center':{'latitude':lat,'longitude':lon},'radius_miles':radius,'fetched_at':datetime.now(timezone.utc).isoformat(),'cached':False,'categories':CATEGORIES,'businesses':business,'demographics':census}
    ttl=86400 if business['status']=='ok' and census['status']=='ok' else 300
    with connect() as conn:
        conn.execute('INSERT OR REPLACE INTO area_cache VALUES (?,?,?,?)',(key,now,ttl,json.dumps(result)))
        conn.execute('DELETE FROM area_cache WHERE created < ?',(now-7*86400,))
        conn.execute('DELETE FROM area_cache WHERE key NOT IN (SELECT key FROM area_cache ORDER BY created DESC LIMIT 100)')
    return result
