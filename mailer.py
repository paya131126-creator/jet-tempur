"""One place that sends e-mail over HTTPS (free Render services cannot use SMTP). Resend or Brevo, whichever key is set."""
import json, os, urllib.request
import app

def provider():
    if os.environ.get("RESEND_API_KEY"): return "resend"
    if os.environ.get("BREVO_API_KEY") and os.environ.get("MAIL_FROM"): return "brevo"
    return None

def configured(): return provider() is not None

def send(to, subject, text):
    p = provider()
    if not p: raise app.Err("mail_not_configured", 503)
    if p == "resend":
        sender = os.environ.get("MAIL_FROM") or "onboarding@resend.dev"  # works without a domain, but only to the Resend account owner's address
        url, headers = "https://api.resend.com/emails", {"Authorization": "Bearer " + os.environ["RESEND_API_KEY"]}
        body = {"from": f"TIMOR PAY <{sender}>", "to": [to], "subject": subject, "text": text}
    else:
        url, headers = "https://api.brevo.com/v3/smtp/email", {"api-key": os.environ["BREVO_API_KEY"]}
        body = {"sender": {"name": "TIMOR PAY", "email": os.environ["MAIL_FROM"]}, "to": [{"email": to}], "subject": subject, "textContent": text}
    headers.update({"Content-Type": "application/json", "User-Agent": "TimorPay/3.1"})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode(), headers), timeout=20): pass
    except OSError as e:
        print("Mail error:", p, getattr(e, "code", type(e).__name__))  # never log keys or codes
        raise app.Err("mail_unavailable", 502)
