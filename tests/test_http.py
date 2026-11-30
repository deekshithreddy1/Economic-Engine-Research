"""Real HTTP boundary checks on an isolated test database; no external calls."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import urllib.error
from unittest.mock import patch
from app.accounts import initialize_accounts
from app.db import connect


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.env={**os.environ,'EIE_DB_PATH':str(Path(cls.temp.name)/'http.sqlite3'),'EIE_MODE':'production','EIE_PUBLIC_URL':'https://example.test','STRIPE_SECRET_KEY':'sk_test_fixture','STRIPE_WEBHOOK_SECRET':'whsec_fixture','STRIPE_PRICE_OWNER':'price_owner','STRIPE_PRICE_OPERATOR':'price_operator','EIE_SMTP_HOST':'smtp.example.test','EIE_SMTP_USER':'fixture','EIE_SMTP_PASSWORD':'fixture','EIE_MAIL_FROM':'hello@example.test'}
        cls.tokens={name:secrets.token_urlsafe(32) for name in ['alice','bob','expired']}
        with patch.dict(os.environ,cls.env):
            initialize_accounts()
            with connect() as c:
                for name,token in cls.tokens.items():
                    c.execute('INSERT INTO accounts(id,email,password_hash,created,email_verified) VALUES(?,?,?,?,1)',(name,name+'@example.test','not-used-by-http-test',time.time()))
                    c.execute('INSERT INTO account_sessions VALUES(?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),name,time.time()+3600))
                    if name!='expired': c.execute('INSERT INTO subscriptions VALUES(?,?,?,?,?,?)',(name,'sub_'+name,'active','owner',time.time()+3600,time.time()))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        cls.url='http://127.0.0.1:'+str(port)
        cls.server=subprocess.Popen([sys.executable,'-m','uvicorn','app.main:app','--host','127.0.0.1','--port',str(port)],env=cls.env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(80):
            try:
                request=urllib.request.Request(cls.url+'/api/health',headers={'Host':'example.test'})
                with urllib.request.urlopen(request,timeout=.5) as response:
                    if response.status==200:return
            except (OSError,urllib.error.URLError):time.sleep(.1)
        cls.server.terminate();cls.server.wait();cls.temp.cleanup()
        raise RuntimeError('Isolated HTTP test server did not start')

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate();cls.server.wait(timeout=10);cls.temp.cleanup()

    def request(self,path,method='GET',body=None,account='alice',origin='https://example.test',host='example.test'):
        headers={'Host':host,'Content-Type':'application/json'}
        if origin:headers['Origin']=origin
        if account:headers['Cookie']='eie_session='+self.tokens[account]
        request=urllib.request.Request(self.url+path,method=method,headers=headers,data=json.dumps(body).encode() if body is not None else None)
        try:response=urllib.request.urlopen(request,timeout=5)
        except urllib.error.HTTPError as error:response=error
        with response:
            raw=response.read()
            return response.status,json.loads(raw) if raw and 'application/json' in response.headers.get('Content-Type','') else raw,response.headers

    def test_http_tenant_quota_and_subscription_boundary(self):
        code,saved,_=self.request('/api/plans','POST',{'name':'ISOLATED HTTP TEST'})
        self.assertEqual(code,200);key=saved['id']
        self.assertEqual(self.request('/api/plans/'+key,account='bob')[0],404)
        self.assertEqual(self.request('/api/plans/'+key,'DELETE',account='bob')[0],404)
        self.assertEqual(self.request('/api/plans','POST',{'name':'OVER QUOTA'})[0],400)
        self.assertEqual(self.request('/api/plans','POST',{'name':'NO ACCESS'},account='expired')[0],402)
        self.assertEqual(self.request('/api/workspace',account='expired')[0],200)
        self.assertEqual(self.request('/api/plans/'+key,'DELETE')[0],200)

    def test_request_security(self):
        self.assertEqual(self.request('/api/workspace',account=None)[0],401)
        self.assertEqual(self.request('/api/plans','POST',{'name':'CSRF'},origin=None)[0],403)
        self.assertEqual(self.request('/api/health',host='evil.test')[0],400)
        code,_,headers=self.request('/api/workspace')
        self.assertEqual(code,200);self.assertEqual(headers['Cache-Control'],'no-store')
        self.assertIn("frame-ancestors 'none'",headers['Content-Security-Policy'])
        self.assertEqual(self.request('/api/plans','POST',{'name':'X'*270000})[0],413)
        self.assertEqual(self.request('/docs')[0],404)

    def test_complete_business_review_workflow(self):
        from test_plans import fixture
        draft=fixture().model_dump(mode='json')
        draft['name']='ISOLATED WORKFLOW TEST - NOT MARKET DATA'
        code,evaluation,_=self.request('/api/plans/evaluate','POST',draft,account='bob')
        self.assertEqual(code,200)
        self.assertEqual(evaluation['metrics']['revenue'],60000)
        code,saved,_=self.request('/api/plans','POST',draft,account='bob')
        self.assertEqual(code,200)
        key=saved['id']
        try:
            code,reloaded,_=self.request('/api/plans/'+key,account='bob')
            self.assertEqual(code,200)
            self.assertEqual(reloaded['plan']['inputs'],draft['inputs'])
            actual={'month':'2020-01','revenue':50000,'variable_costs':18000,'labor':2500,
                    'occupancy':3500,'other_fixed':1800,'debt':500,'capital_reserve':200,
                    'source':'TEST FIXTURE - NOT BUSINESS RECORDS'}
            code,months,_=self.request('/api/plans/'+key+'/actuals','PUT',actual,account='bob')
            self.assertEqual(code,200)
            self.assertEqual(months['months'][0]['review']['cash_after_debt_reserve'],23500)
            self.assertEqual(months['months'][0]['review']['variances']['revenue'],-10000)
            self.assertEqual(self.request('/api/plans/'+key+'/actuals',account='alice')[0],404)
            changed=reloaded['plan'];changed['inputs']['ticket']['value']=30
            code,updated,_=self.request('/api/plans/'+key,'PUT',changed,account='bob')
            self.assertEqual(code,200)
            self.assertEqual(updated['report']['metrics']['revenue'],90000)
            self.assertEqual(self.request('/api/plans/'+key,'PUT',changed,account='bob')[0],409)
            code,months,_=self.request('/api/plans/'+key+'/actuals',account='bob')
            self.assertEqual(code,200)
            self.assertEqual(months['months'][0]['budget_revision'],1)
            self.assertEqual(months['months'][0]['review']['variances']['revenue'],-10000)
            changed=updated['plan'];changed['inputs']['rent']['value']=None
            code,incomplete,_=self.request('/api/plans/'+key,'PUT',changed,account='bob')
            self.assertEqual(code,200)
            self.assertIsNone(incomplete['report']['metrics'])
            self.assertIn('rent',incomplete['report']['missing'])
        finally:
            self.assertEqual(self.request('/api/plans/'+key,'DELETE',account='bob')[0],200)
        self.assertEqual(self.request('/api/plans/'+key,account='bob')[0],404)
