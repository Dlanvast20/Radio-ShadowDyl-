"""Stripe REST integration. Secrets stay on server; webhook signatures are checked."""
import os, json, time, hmac, hashlib, urllib.request, urllib.parse, urllib.error

class BillingError(Exception): pass

def configured():
    return all(os.environ.get(k) for k in ('STRIPE_SECRET_KEY','STRIPE_PRICE_ID','STRIPE_WEBHOOK_SECRET','PUBLIC_URL'))

def api(path, data=None, key=None):
    if not configured(): raise BillingError('Paiements non configurés sur ce serveur.')
    headers={'Authorization':'Bearer '+os.environ['STRIPE_SECRET_KEY'],'Stripe-Version':'2024-06-20'}
    if key: headers['Idempotency-Key']=key
    req=urllib.request.Request('https://api.stripe.com/v1/'+path, data=urllib.parse.urlencode(data).encode() if data is not None else None,headers=headers)
    try:
        with urllib.request.urlopen(req,timeout=15) as r: return json.load(r)
    except (OSError,ValueError) as e:
        print('Stripe request failed:',type(e).__name__,flush=True)
        raise BillingError('Service de paiement indisponible. Réessaie plus tard.') from e

def verify(raw, header):
    if not configured(): raise BillingError('Paiements non configurés.')
    try:
        pairs=[x.split('=',1) for x in header.split(',')]; stamp=int(next(v for k,v in pairs if k=='t'))
        expected=hmac.new(os.environ['STRIPE_WEBHOOK_SECRET'].encode(),str(stamp).encode()+b'.'+raw,hashlib.sha256).hexdigest()
        if abs(time.time()-stamp)>300 or not any(k=='v1' and hmac.compare_digest(v,expected) for k,v in pairs): raise ValueError()
        event=json.loads(raw); assert isinstance(event,dict)
        return event
    except (ValueError,TypeError,StopIteration,AssertionError): raise BillingError('Signature webhook invalide.')

def subscriptions(customer):
    out=[]; params={'customer':customer,'status':'all','limit':100}
    while True:
        page=api('subscriptions?'+urllib.parse.urlencode(params)); out.extend(page['data'])
        if not page.get('has_more'): return out
        params['starting_after']=page['data'][-1]['id']

def matches(sub):
    return any(i.get('price',{}).get('id')==os.environ.get('STRIPE_PRICE_ID') for i in sub.get('items',{}).get('data',[]))

def entitled(subs):
    return any(matches(s) and s['status'] in ('active','trialing') and not s.get('pause_collection') for s in subs)

def price_check():
    p=api('prices/'+urllib.parse.quote(os.environ['STRIPE_PRICE_ID'],safe=''))
    r=p.get('recurring') or {}
    if not (p.get('active') and p.get('currency')=='eur' and p.get('unit_amount')==499 and r.get('interval')=='month' and r.get('interval_count')==1):
        raise BillingError('Le prix Stripe doit être actif : 4,99 EUR par mois.')

def base(): return os.environ['PUBLIC_URL'].rstrip('/')
