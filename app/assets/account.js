'use strict';
const byId=id=>document.getElementById(id);
function notice(text){byId('authNotice').textContent=text}
async function submitAuth(action){
 if(!byId('authForm').reportValidity())return;
 byId('signIn').disabled=byId('register').disabled=true;
 try{
  const response=await fetch('/api/auth/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email:byId('email').value,password:byId('password').value})});
  const data=await response.json();
  if(!response.ok)throw Error(typeof data.detail==='string'?data.detail:'Check your email and password requirements.');
  location.assign('/');
 }catch(error){notice(error.message)}finally{byId('signIn').disabled=byId('register').disabled=false}
}
byId('authForm').onsubmit=event=>{event.preventDefault();submitAuth('login')};
byId('register').onclick=()=>submitAuth('register');
fetch('/api/auth/me').then(async response=>{
 if(response.status===401){notice('Sign in to access your saved business plans.');return}
 if(!response.ok)throw Error('Account service unavailable. Try again shortly.');
 const data=await response.json();
 if(data.mode==='local'){notice('Local evaluation mode: accounts and billing are disabled. Use the workspace directly.');byId('signIn').disabled=byId('register').disabled=true}
 else notice('You are signed in as '+data.email+'. Return to the workspace to manage your subscription.');
}).catch(error=>notice(error.message));

async function accountAction(path,body){const response=await fetch('/api/auth/'+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const data=await response.json();if(!response.ok)throw Error(typeof data.detail==='string'?data.detail:'Check the form fields.');notice(data.message);return data}
byId('forgotPassword').onclick=async()=>{try{await accountAction('forgot-password',{email:byId('email').value})}catch(error){notice(error.message)}};
byId('resendVerification').onclick=async()=>{try{await accountAction('request-verification',{})}catch(error){notice(error.message)}};
const accountLink=new URLSearchParams(location.hash.slice(1)),verifyToken=accountLink.get('verify'),resetToken=accountLink.get('reset');
if(verifyToken||resetToken){history.replaceState(null,'','/account');byId('tokenForm').hidden=false;byId('tokenTitle').textContent=verifyToken?'Verify your email':'Reset your password';byId('newPasswordLabel').hidden=!!verifyToken;byId('newPassword').required=!!resetToken;byId('consumeToken').textContent=verifyToken?'Verify email':'Update password'}
byId('tokenForm').onsubmit=async event=>{event.preventDefault();byId('consumeToken').disabled=true;try{await accountAction(verifyToken?'verify-email':'reset-password',verifyToken?{token:verifyToken}:{token:resetToken,password:byId('newPassword').value});byId('tokenForm').hidden=true;byId('newPassword').value=''}catch(error){notice(error.message)}finally{byId('consumeToken').disabled=false}};
