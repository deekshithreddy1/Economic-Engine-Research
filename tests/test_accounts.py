import asyncio
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from fastapi import HTTPException, Request, Response
from app import accounts as a
from app.db import connect

class AccountTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory()
  self.env=patch.dict(os.environ,{'EIE_DB_PATH':str(Path(self.temp.name)/'test.sqlite3'),'EIE_MODE':'production','EIE_PUBLIC_URL':'https://example.test','STRIPE_SECRET_KEY':'sk_test_fixture','STRIPE_WEBHOOK_SECRET':'whsec_fixture','STRIPE_PRICE_OWNER':'price_owner','STRIPE_PRICE_OPERATOR':'price_operator','EIE_SMTP_HOST':'smtp.example.test','EIE_SMTP_USER':'fixture','EIE_SMTP_PASSWORD':'fixture','EIE_MAIL_FROM':'hello@example.test'})
  self.env.start();a.initialize_accounts();self.mail=patch('app.accounts.send_account_link');self.mail.start()
 def tearDown(self):
  self.mail.stop();self.env.stop();self.temp.cleanup()
 def request(self,path='/',method='POST',cookie='',body=b'',signature='',origin='https://example.test'):
  headers=[(b'host',b'example.test'),(b'origin',origin.encode())]
  if cookie:headers.append((b'cookie',cookie.encode()))
  if signature:headers.append((b'stripe-signature',signature.encode()))
  async def receive():return {'type':'http.request','body':body,'more_body':False}
  return Request({'type':'http','method':method,'path':path,'headers':headers,'scheme':'https','server':('example.test',443),'client':('127.0.0.1',1000),'query_string':b''},receive)
 def account(self):
  with connect() as c:c.execute('INSERT INTO accounts(id,email,password_hash,customer_id,created) VALUES(?,?,?,?,?)',('a','a@example.test',a.password_hash('a-strong-password'),'cus_a',time.time()))
  return {'id':'a','email':'a@example.test','customer_id':'cus_a'}
 def signature(self,body,stamp=None):
  stamp=int(time.time()) if stamp is None else stamp
  digest=hmac.new(b'whsec_fixture',str(stamp).encode()+b'.'+body,hashlib.sha256).hexdigest()
  return f't={stamp},v1={digest}'
 def test_configuration_fails_closed(self):
  with patch.dict(os.environ,{'EIE_PUBLIC_URL':'http://example.test'}):
   with self.assertRaises(RuntimeError):a.initialize_accounts()
  with patch.dict(os.environ,{'STRIPE_PRICE_OPERATOR':'price_owner'}):
   with self.assertRaises(RuntimeError):a.initialize_accounts()
 def test_password_and_session(self):
  credentials=a.Credentials(email='One@example.test',password='a-strong-password')
  response=Response();result=a.register(credentials,self.request(),response)
  cookie=response.headers['set-cookie'];self.assertIn('HttpOnly',cookie);self.assertIn('Secure',cookie)
  account=a.current_account(self.request(cookie=cookie.split(';')[0]));self.assertEqual(account['id'],result['id'])
  self.assertNotIn(credentials.password,account['password_hash'])
  a.logout(self.request(cookie=cookie.split(';')[0]),Response())
  with self.assertRaises(HTTPException):a.current_account(self.request(cookie=cookie.split(';')[0]))
 def test_bad_password_and_unknown_account(self):
  self.account()
  for email in ('a@example.test','unknown@example.test'):
   with self.assertRaises(HTTPException) as error:a.login(a.Credentials(email=email,password='wrong-password-long'),self.request(),Response())
   self.assertEqual(error.exception.status_code,401)
 def test_origin_required(self):
  with self.assertRaises(HTTPException):a.guard_request(self.request(origin='https://attacker.test'))
  a.guard_request(self.request())
  a.guard_request(self.request(path='/api/billing/webhook',origin=''))
 def test_entitlement_expires(self):
  account=self.account();self.assertFalse(a.entitlement(account)['active'])
  with connect() as c:c.execute('INSERT INTO subscriptions VALUES(?,?,?,?,?,?)',('a','sub_a','active','owner',time.time()+100,time.time()))
  self.assertEqual(a.entitlement(account)['max_plans'],1)
  with connect() as c:c.execute('UPDATE subscriptions SET expires=0')
  self.assertFalse(a.entitlement(account)['active'])
 def test_rate_limit(self):
  a.rate_limit('same',1)
  with self.assertRaises(HTTPException) as error:a.rate_limit('same',1)
  self.assertEqual(error.exception.status_code,429)
 def test_signature_and_age(self):
  body=b'{"id":"evt_test"}'
  self.assertEqual(a.verify_event(body,self.signature(body))['id'],'evt_test')
  for content,sig in [(body+b' ',self.signature(body)),(body,self.signature(body,int(time.time())-301)),(body,'bad')]:
   with self.assertRaises(HTTPException):a.verify_event(content,sig)
 def test_webhook_reconciles_and_deduplicates(self):
  account=self.account()
  body=json.dumps({'id':'evt_test','type':'customer.subscription.updated','data':{'object':{'customer':'cus_a','status':'active'}}}).encode()
  current={'data':[{'id':'sub_a','customer':'cus_a','status':'active','items':{'data':[{'price':{'id':'price_operator'},'current_period_end':time.time()+1000,'quantity':1}]}}]}
  with patch.object(a,'stripe_call',return_value=current) as provider:
   asyncio.run(a.webhook(self.request('/api/billing/webhook',body=body,signature=self.signature(body))))
   self.assertEqual(a.entitlement(account)['tier'],'operator')
   result=asyncio.run(a.webhook(self.request('/api/billing/webhook',body=body,signature=self.signature(body))))
   self.assertTrue(result['duplicate']);self.assertEqual(provider.call_count,1)
  # A payload claiming active does not override the retrieved current cancellation.
  body=body.replace(b'evt_test',b'evt_second')
  with patch.object(a,'stripe_call',return_value={'data':[]}):asyncio.run(a.webhook(self.request('/api/billing/webhook',body=body,signature=self.signature(body))))
  self.assertFalse(a.entitlement(account)['active'])
 def test_webhook_foreign_customer_does_not_grant(self):
  account=self.account();body=b'{"id":"evt_other","type":"customer.subscription.created","data":{"object":{"customer":"cus_foreign"}}}'
  with patch.object(a,'stripe_call') as provider:asyncio.run(a.webhook(self.request('/api/billing/webhook',body=body,signature=self.signature(body))))
  provider.assert_not_called();self.assertFalse(a.entitlement(account)['active'])

 def test_verification_and_reset_are_one_use(self):
  self.account()
  with patch.object(a,'send_account_link') as mail:
   a.send_token('a','a@example.test','verify');token=mail.call_args.args[2]
  a.verify_email(a.TokenRequest(token=token))
  with self.assertRaises(HTTPException):a.verify_email(a.TokenRequest(token=token))
  response=Response();a.issue_session('a',response)
  with patch.object(a,'send_account_link') as mail:
   a.send_token('a','a@example.test','reset');token=mail.call_args.args[2]
  a.reset_password(a.PasswordReset(token=token,password='new-strong-password'))
  with connect() as c:
   row=c.execute("SELECT * FROM accounts WHERE id='a'").fetchone()
   self.assertEqual(row['email_verified'],1)
   self.assertTrue(a.password_matches('new-strong-password',row['password_hash']))
   self.assertEqual(c.execute("SELECT count(*) FROM account_sessions WHERE account_id='a'").fetchone()[0],0)
  with self.assertRaises(HTTPException):a.reset_password(a.PasswordReset(token=token,password='another-strong-password'))

 def test_unverified_cannot_checkout(self):
  self.account();response=Response();a.issue_session('a',response)
  with patch.object(a,'stripe_call') as provider:
   with self.assertRaises(HTTPException) as error:a.checkout(a.Checkout(tier='owner'),self.request(cookie=response.headers['set-cookie'].split(';')[0]))
   self.assertEqual(error.exception.status_code,403);provider.assert_not_called()

 def test_pending_checkout_reused(self):
  self.account()
  with connect() as c:c.execute("UPDATE accounts SET email_verified=1 WHERE id='a'")
  response=Response();a.issue_session('a',response);request=self.request(cookie=response.headers['set-cookie'].split(';')[0]);calls=[]
  def stripe(method,path,data=None,idempotency=None):
   calls.append(path)
   if path.startswith('prices/'):return {'active':True,'type':'recurring','currency':'usd','unit_amount':1000,'recurring':{'usage_type':'licensed','interval':'month'},'billing_scheme':'per_unit'}
   if path.startswith('subscriptions?'):return {'data':[]}
   if path=='checkout/sessions':return {'url':'https://checkout.stripe.com/test-only','expires_at':time.time()+3600}
   raise AssertionError(path)
  with patch.object(a,'stripe_call',side_effect=stripe):
   first=a.checkout(a.Checkout(tier='owner'),request);second=a.checkout(a.Checkout(tier='owner'),request)
   self.assertEqual(first,second);self.assertEqual(calls.count('checkout/sessions'),1)
   with self.assertRaises(HTTPException):a.checkout(a.Checkout(tier='operator'),request)

if __name__=='__main__':unittest.main()

