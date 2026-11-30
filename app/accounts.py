"""Account isolation and Stripe-hosted subscriptions. Never handles card details."""
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from urllib.parse import urlparse
from uuid import uuid4
import requests
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.db import connect
from app.mail import send_account_link

router=APIRouter(prefix='/api')
COOKIE='eie_session'
TIERS={'owner':1,'operator':10}

def production(): return os.getenv('EIE_MODE','local')=='production'
def public_url(): return os.getenv('EIE_PUBLIC_URL','http://127.0.0.1:8000').rstrip('/')
def initialize_accounts():
    if os.getenv('EIE_MODE','local') not in ('local','production'): raise RuntimeError('EIE_MODE must be local or production')
    if production():
        parsed=urlparse(public_url())
        if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.path or parsed.query or parsed.fragment:
            raise RuntimeError('Production requires EIE_PUBLIC_URL as an HTTPS origin')
        required=['STRIPE_SECRET_KEY','STRIPE_WEBHOOK_SECRET','STRIPE_PRICE_OWNER','STRIPE_PRICE_OPERATOR','EIE_SMTP_HOST','EIE_SMTP_USER','EIE_SMTP_PASSWORD','EIE_MAIL_FROM']
        if any(not os.getenv(k) for k in required): raise RuntimeError('Production billing configuration is incomplete')
        if os.getenv('STRIPE_SECRET_KEY','').startswith('sk_live_') and os.getenv('EIE_ALLOW_LIVE_BILLING')!='yes': raise RuntimeError('Live charging requires explicit EIE_ALLOW_LIVE_BILLING=yes after launch acceptance checks')
        if os.getenv('STRIPE_PRICE_OWNER')==os.getenv('STRIPE_PRICE_OPERATOR'): raise RuntimeError('Each subscription tier needs a distinct price')
    with connect() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY,email TEXT UNIQUE NOT NULL,password_hash TEXT NOT NULL,customer_id TEXT UNIQUE,created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS account_sessions(token_hash TEXT PRIMARY KEY,account_id TEXT NOT NULL,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS subscriptions(account_id TEXT PRIMARY KEY,subscription_id TEXT,status TEXT NOT NULL,tier TEXT,expires REAL NOT NULL,checked REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS billing_checkouts(account_id TEXT PRIMARY KEY,tier TEXT NOT NULL,request_key TEXT NOT NULL,url TEXT,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS billing_events(id TEXT PRIMARY KEY,processed REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS auth_attempts(key TEXT PRIMARY KEY,count INTEGER NOT NULL,expires REAL NOT NULL);''')
        columns={row['name'] for row in c.execute('PRAGMA table_info(accounts)')}
        if 'email_verified' not in columns: c.execute('ALTER TABLE accounts ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0')
        c.execute('CREATE TABLE IF NOT EXISTS billing_sync(account_id TEXT PRIMARY KEY,next_attempt REAL NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS account_tokens(digest TEXT PRIMARY KEY,account_id TEXT NOT NULL,purpose TEXT NOT NULL,expires REAL NOT NULL)')


def guard_request(request):
    host=request.headers.get('host','').lower()
    if production():
        allowed=urlparse(public_url()).netloc.lower()
        if host!=allowed: raise HTTPException(400,'Unrecognized host')
        if request.method not in ('GET','HEAD','OPTIONS') and request.url.path!='/api/billing/webhook':
            if request.headers.get('origin')!=public_url(): raise HTTPException(403,'Same-origin request required')
    else:
        if host.split(':')[0] not in ('127.0.0.1','localhost','testserver'): raise HTTPException(400,'Local mode accepts loopback hosts only')
        origin=request.headers.get('origin')
        if origin and urlparse(origin).netloc.lower()!=host: raise HTTPException(403,'Same-origin request required')

def rate_limit(key,limit=10,window=900):
    key=hashlib.sha256(key.encode()).hexdigest();now=time.time()
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('DELETE FROM auth_attempts WHERE expires<?',(now,))
        row=c.execute('SELECT count FROM auth_attempts WHERE key=?',(key,)).fetchone()
        if row and row['count']>=limit: raise HTTPException(429,'Too many attempts. Try later.')
        c.execute('INSERT INTO auth_attempts VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET count=count+1',(key,1,now+window))

def password_hash(password,salt=None):
    salt=salt or secrets.token_hex(16)
    value=hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1,dklen=32).hex()
    return salt+':'+value

def password_matches(password,encoded):
    return hmac.compare_digest(password_hash(password,encoded.split(':')[0]),encoded)

class Credentials(BaseModel):
    model_config=ConfigDict(extra='forbid')
    email:str=Field(min_length=3,max_length=254)
    password:str=Field(min_length=12,max_length=128)
    @field_validator('email')
    @classmethod
    def email_valid(cls,v):
        v=v.strip().lower()
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',v): raise ValueError('Enter a valid email')
        return v

class Checkout(BaseModel):
    model_config=ConfigDict(extra='forbid')
    tier:str


def session_account(request):
    token=request.cookies.get(COOKIE,'')
    if not token or len(token)>200: return None
    digest=hashlib.sha256(token.encode()).hexdigest()
    with connect() as c:
        row=c.execute('SELECT a.* FROM accounts a JOIN account_sessions s ON a.id=s.account_id WHERE s.token_hash=? AND s.expires>?',(digest,time.time())).fetchone()
    return dict(row) if row else None

def current_account(request:Request):
    if not production(): return {'id':'local','email':None,'customer_id':None}
    account=session_account(request)
    if not account: raise HTTPException(401,'Sign in to continue')
    return account

def entitlement(account):
    if account['id']=='local' and not production(): return {'active':True,'tier':'local','max_plans':100,'monitoring':True,'status':'local'}
    with connect() as c: row=c.execute('SELECT * FROM subscriptions WHERE account_id=?',(account['id'],)).fetchone()
    active=bool(row and row['status']=='active' and row['expires']>time.time() and row['checked']>time.time()-86400 and row['tier'] in TIERS)
    return {'active':active,'tier':row['tier'] if row else None,'max_plans':TIERS[row['tier']] if active else 0,'monitoring':active,'status':row['status'] if row else 'none','expires':row['expires'] if row else None}

def issue_session(account_id,response):
    token=secrets.token_urlsafe(32);now=time.time()
    with connect() as c:
        c.execute('DELETE FROM account_sessions WHERE expires<?',(now,))
        c.execute('INSERT INTO account_sessions VALUES(?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),account_id,now+86400))
    response.set_cookie(COOKIE,token,max_age=86400,httponly=True,secure=production(),samesite='strict',path='/')

@router.post('/auth/register')
def register(data:Credentials,request:Request,response:Response):
    if not production(): raise HTTPException(409,'Accounts are enabled only in production mode')
    rate_limit('register:'+(request.client.host if request.client else 'unknown'),5,3600)
    account_id=str(uuid4());encoded=password_hash(data.password)
    try:
        with connect() as c: c.execute('INSERT INTO accounts(id,email,password_hash,created) VALUES(?,?,?,?)',(account_id,data.email,encoded,time.time()))
    except sqlite3.IntegrityError: raise HTTPException(409,'Cannot create this account. Try signing in.')
    issue_session(account_id,response)
    send_token(account_id,data.email,'verify')
    return {'id':account_id,'email':data.email,'verification_required':True}

@router.post('/auth/login')
def login(data:Credentials,request:Request,response:Response):
    if not production(): raise HTTPException(409,'Accounts are enabled only in production mode')
    rate_limit('login-ip:'+(request.client.host if request.client else 'unknown'),30)
    rate_limit('login-email:'+data.email,10)
    with connect() as c: row=c.execute('SELECT * FROM accounts WHERE email=?',(data.email,)).fetchone()
    encoded=row['password_hash'] if row else password_hash('placeholder-not-a-password','00'*16)
    if not password_matches(data.password,encoded) or not row: raise HTTPException(401,'Email or password incorrect')
    issue_session(row['id'],response)
    return {'id':row['id'],'email':row['email']}

@router.post('/auth/logout')
def logout(request:Request,response:Response):
    token=request.cookies.get(COOKIE,'')
    with connect() as c: c.execute('DELETE FROM account_sessions WHERE token_hash=?',(hashlib.sha256(token.encode()).hexdigest(),))
    response.delete_cookie(COOKIE,path='/',secure=production(),httponly=True,samesite='strict')
    return {'ok':True}

@router.get('/auth/me')
def me(request:Request):
    account=current_account(request)
    if account.get('customer_id'):
        with connect() as c: row=c.execute('SELECT checked FROM subscriptions WHERE account_id=?',(account['id'],)).fetchone()
        if not row or row['checked']<time.time()-900: reconcile_account(account)
    return {'id':account['id'],'email':account['email'],'mode':'production' if production() else 'local','entitlement':entitlement(account),'billing_configured':production(),'email_verified':bool(account.get('email_verified',not production()))}


def stripe_call(method,path,data=None,idempotency=None):
    headers={'Stripe-Version':'2026-11-18.endive'}
    if idempotency: headers['Idempotency-Key']=idempotency
    try:
        response=requests.request(method,'https://api.stripe.com/v1/'+path,auth=(os.environ['STRIPE_SECRET_KEY'],''),data=data,headers=headers,timeout=(5,20))
        response.raise_for_status()
        return response.json()
    except (requests.RequestException,ValueError,KeyError): raise HTTPException(503,'Payment provider unavailable. No access was granted.')

def billing_account(request):
    if not production(): raise HTTPException(409,'Billing is disabled in local mode')
    account=current_account(request)
    rate_limit('billing:'+account['id'],10,300)
    return account

@router.post('/billing/checkout')
def checkout(data:Checkout,request:Request):
    account=billing_account(request)
    if not account.get('email_verified'): raise HTTPException(403,'Verify your email before subscribing')
    if data.tier not in TIERS: raise HTTPException(400,'Unknown subscription tier')
    if entitlement(account)['active']: raise HTTPException(409,'Manage your existing subscription through the billing portal')
    price=stripe_call('GET','prices/'+os.environ['STRIPE_PRICE_'+data.tier.upper()])
    recurring=price.get('recurring') or {}
    if not price.get('active') or price.get('type')!='recurring' or price.get('currency')!='usd' or not isinstance(price.get('unit_amount'),int) or price['unit_amount']<=0 or recurring.get('usage_type')!='licensed' or recurring.get('interval') not in ('month','year') or price.get('billing_scheme')!='per_unit':
        raise HTTPException(503,'Subscription price configuration requires review')
    customer=account['customer_id']
    if not customer:
        customer=stripe_call('POST','customers',{'email':account['email'],'metadata[account_id]':account['id']},'customer-'+account['id'])['id']
        with connect() as c: c.execute('UPDATE accounts SET customer_id=? WHERE id=? AND customer_id IS NULL',(customer,account['id']))
    # Always inspect Stripe before checkout; local state may miss a webhook.
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        current=stripe_call('GET','subscriptions?customer='+customer+'&status=all&limit=100')
        if current.get('has_more') or any(sub.get('status') not in ('canceled','incomplete_expired') for sub in current.get('data',[])):
            raise HTTPException(409,'An existing subscription needs attention. Use the billing portal.')
        pending=c.execute('SELECT * FROM billing_checkouts WHERE account_id=?',(account['id'],)).fetchone()
        if pending and pending['expires']>time.time():
            if pending['tier']!=data.tier: raise HTTPException(409,'A checkout for another tier is pending. Finish it or wait for it to expire before changing tiers.')
            if pending['url']: return {'url':pending['url']}
            key=pending['request_key']
        else:
            key='checkout-'+str(uuid4())
            c.execute('INSERT OR REPLACE INTO billing_checkouts VALUES(?,?,?,?,?)',(account['id'],data.tier,key,None,time.time()+86400))
    # Persist idempotency before the network request so timeouts cannot create a second payment session.
    result=stripe_call('POST','checkout/sessions',{'customer':customer,'mode':'subscription','line_items[0][price]':os.environ['STRIPE_PRICE_'+data.tier.upper()],'line_items[0][quantity]':'1','success_url':public_url()+'/?billing=success','cancel_url':public_url()+'/?billing=cancelled','client_reference_id':account['id']},key)
    with connect() as c: c.execute('UPDATE billing_checkouts SET url=?,expires=? WHERE account_id=? AND request_key=?',(result['url'],result['expires_at'],account['id'],key))
    return {'url':result['url']}

@router.post('/billing/portal')
def portal(request:Request):
    account=billing_account(request)
    if not account['customer_id']: raise HTTPException(409,'No billing customer exists yet')
    result=stripe_call('POST','billing_portal/sessions',{'customer':account['customer_id'],'return_url':public_url()+'/'})
    return {'url':result['url']}


def verify_event(body,signature):
    if len(body)>1_000_000: raise HTTPException(413,'Webhook too large')
    try:
        pairs=[part.split('=',1) for part in signature.split(',')]
        stamp=int(next(v for k,v in pairs if k=='t'))
        signatures=[v for k,v in pairs if k=='v1']
        if abs(time.time()-stamp)>300: raise ValueError()
        expected=hmac.new(os.environ['STRIPE_WEBHOOK_SECRET'].encode(),str(stamp).encode()+b'.'+body,hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(expected,v) for v in signatures): raise ValueError()
        event=json.loads(body)
        if not isinstance(event,dict) or not isinstance(event.get('id'),str): raise ValueError()
        return event
    except (ValueError,KeyError,StopIteration,TypeError): raise HTTPException(400,'Invalid webhook signature or payload')

def apply_subscription_state(c,account_id,customer,result):
    if result.get('has_more'): raise HTTPException(503,'Subscription reconciliation requires review')
    candidates=[]
    prices={os.environ['STRIPE_PRICE_'+tier.upper()]:tier for tier in TIERS}
    for sub in result.get('data',[]):
        if sub.get('customer')!=customer: continue
        for item in sub.get('items',{}).get('data',[]):
            tier=prices.get(item.get('price',{}).get('id'))
            expiry=item.get('current_period_end',sub.get('current_period_end',0))
            if tier and sub.get('status')=='active' and expiry>time.time() and item.get('quantity',1)==1:
                candidates.append((TIERS[tier],tier,expiry,sub['id']))
    if candidates:
        _,tier,expiry,sub_id=max(candidates);status='active'
    else: tier=None;expiry=0;sub_id=None;status='inactive'
    c.execute('INSERT INTO subscriptions VALUES(?,?,?,?,?,?) ON CONFLICT(account_id) DO UPDATE SET subscription_id=excluded.subscription_id,status=excluded.status,tier=excluded.tier,expires=excluded.expires,checked=excluded.checked',(account_id,sub_id,status,tier,expiry,time.time()))

def reconcile_account(account):
    if not account.get('customer_id'): return
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        result=stripe_call('GET','subscriptions?customer='+account['customer_id']+'&status=all&limit=100')
        apply_subscription_state(c,account['id'],account['customer_id'],result)

def process_event(event):
    with connect() as c:
        if c.execute('SELECT 1 FROM billing_events WHERE id=?',(event['id'],)).fetchone(): return {'received':True,'duplicate':True}
    if event.get('type') not in ('checkout.session.completed','customer.subscription.created','customer.subscription.updated','customer.subscription.deleted','invoice.paid','invoice.payment_failed'):
        return {'received':True,'ignored':True}
    obj=event.get('data',{}).get('object',{});customer=obj.get('customer')
    if not isinstance(customer,str): return {'received':True,'ignored':True}
    with connect() as c: row=c.execute('SELECT id FROM accounts WHERE customer_id=?',(customer,)).fetchone()
    if not row: return {'received':True,'ignored':True}
    # Serialize network retrieval and updates to prevent out-of-order overwrites.
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute('SELECT 1 FROM billing_events WHERE id=?',(event['id'],)).fetchone(): return {'received':True,'duplicate':True}
        result=stripe_call('GET','subscriptions?customer='+customer+'&status=all&limit=100')
        apply_subscription_state(c,row['id'],customer,result)
        c.execute('INSERT INTO billing_events VALUES(?,?)',(event['id'],time.time()))
    return {'received':True}

@router.post('/billing/webhook')
async def webhook(request:Request):
    if not production(): raise HTTPException(409,'Billing is disabled in local mode')
    event=verify_event(await request.body(),request.headers.get('stripe-signature',''))
    return await asyncio.to_thread(process_event,event)


class EmailRequest(BaseModel):
    email:str=Field(min_length=3,max_length=254)

class TokenRequest(BaseModel):
    token:str=Field(min_length=30,max_length=200)

class PasswordReset(TokenRequest):
    password:str=Field(min_length=12,max_length=128)


def send_token(account_id,email,purpose):
    token=secrets.token_urlsafe(32);digest=hashlib.sha256(token.encode()).hexdigest()
    with connect() as c:
        c.execute('DELETE FROM account_tokens WHERE expires<? OR (account_id=? AND purpose=?)',(time.time(),account_id,purpose))
        c.execute('INSERT INTO account_tokens VALUES(?,?,?,?)',(digest,account_id,purpose,time.time()+1800))
    try: send_account_link(email,purpose,token)
    except Exception:
        with connect() as c: c.execute('DELETE FROM account_tokens WHERE digest=?',(digest,))
        raise HTTPException(503,'Account email could not be delivered. Try again later.')


@router.post('/auth/request-verification')
def request_verification(request:Request):
    account=current_account(request)
    if not production(): raise HTTPException(409,'Email verification is disabled locally')
    rate_limit('verify:'+account['id'],3,1800)
    if not account['email_verified']: send_token(account['id'],account['email'],'verify')
    return {'message':'Check your email for a verification link.'}


@router.post('/auth/forgot-password')
def forgot_password(data:EmailRequest,request:Request):
    if not production(): raise HTTPException(409,'Account recovery is disabled locally')
    rate_limit('recovery-ip:'+(request.client.host if request.client else 'unknown'),10,1800)
    email=data.email.strip().lower();rate_limit('recovery-email:'+email,3,1800)
    with connect() as c: row=c.execute('SELECT id FROM accounts WHERE email=?',(email,)).fetchone()
    if row:
        try: send_token(row['id'],email,'reset')
        except HTTPException: pass # Same response for unknown emails and delivery failures.
    return {'message':'If that account exists and email is available, a reset link has been sent.'}


@router.post('/auth/verify-email')
def verify_email(data:TokenRequest):
    if not production(): raise HTTPException(409,'Verification is disabled locally')
    digest=hashlib.sha256(data.token.encode()).hexdigest()
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute("SELECT account_id FROM account_tokens WHERE digest=? AND purpose='verify' AND expires>?",(digest,time.time())).fetchone()
        if not row: raise HTTPException(400,'Link is invalid or expired. Request another verification email.')
        c.execute('UPDATE accounts SET email_verified=1 WHERE id=?',(row['account_id'],))
        c.execute('DELETE FROM account_tokens WHERE digest=?',(digest,))
    return {'message':'Email verified. Return to the workspace to choose a subscription.'}


@router.post('/auth/reset-password')
def reset_password(data:PasswordReset):
    if not production(): raise HTTPException(409,'Recovery is disabled locally')
    digest=hashlib.sha256(data.token.encode()).hexdigest()
    # Validate before expensive password derivation; recheck under the write lock.
    with connect() as c: valid=c.execute("SELECT 1 FROM account_tokens WHERE digest=? AND purpose='reset' AND expires>?",(digest,time.time())).fetchone()
    if not valid: raise HTTPException(400,'Reset link is invalid or expired')
    encoded=password_hash(data.password)
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute("SELECT account_id FROM account_tokens WHERE digest=? AND purpose='reset' AND expires>?",(digest,time.time())).fetchone()
        if not row: raise HTTPException(400,'Reset link is invalid or expired')
        c.execute('UPDATE accounts SET password_hash=? WHERE id=?',(encoded,row['account_id']))
        c.execute('DELETE FROM account_sessions WHERE account_id=?',(row['account_id'],))
        c.execute('DELETE FROM account_tokens WHERE account_id=?',(row['account_id'],))
    return {'message':'Password updated and prior sessions signed out. Sign in with the new password.'}


def refresh_billing_due():
    if not production(): return
    now=time.time()
    with connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute("""SELECT a.* FROM accounts a LEFT JOIN subscriptions s ON s.account_id=a.id
          LEFT JOIN billing_sync b ON b.account_id=a.id WHERE a.customer_id IS NOT NULL
          AND COALESCE(s.checked,0)<? AND COALESCE(b.next_attempt,0)<=? ORDER BY COALESCE(s.checked,0) LIMIT 1""",(now-21600,now)).fetchone()
        if not row: return
        c.execute('INSERT INTO billing_sync VALUES(?,?) ON CONFLICT(account_id) DO UPDATE SET next_attempt=excluded.next_attempt',(row['id'],now+3600))
    try: reconcile_account(dict(row))
    except HTTPException: return # Retain verified status until its 24-hour freshness limit.
    with connect() as c: c.execute('UPDATE billing_sync SET next_attempt=? WHERE account_id=?',(now+21600,row['id']))
