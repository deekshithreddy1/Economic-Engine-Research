"""Transactional account mail. Tokens never appear in API responses or logs."""
import os
import smtplib
import ssl
from email.message import EmailMessage


def send_account_link(recipient, purpose, token):
    origin=os.environ['EIE_PUBLIC_URL'].rstrip('/')
    message=EmailMessage()
    message['From']=os.environ['EIE_MAIL_FROM']
    message['To']=recipient
    message['Subject']='Verify your EIE email' if purpose=='verify' else 'Reset your EIE password'
    message.set_content('Use this one-time account link within 30 minutes:\n\n'+origin+'/account#'+purpose+'='+token+'\n\nIf you did not request this, ignore this email. Never share this link.')
    with smtplib.SMTP(os.environ['EIE_SMTP_HOST'],int(os.getenv('EIE_SMTP_PORT','587')),timeout=15) as smtp:
        smtp.ehlo()
        smtp.starttls(context=ssl.create_default_context())
        smtp.ehlo()
        smtp.login(os.environ['EIE_SMTP_USER'],os.environ['EIE_SMTP_PASSWORD'])
        smtp.send_message(message)
