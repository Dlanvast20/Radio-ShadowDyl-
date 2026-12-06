import threading, sys, getpass, math
import billing
import os, sqlite3, secrets, hashlib, hmac, json, time, subprocess, re, mimetypes
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from http.cookies import SimpleCookie
from email.parser import BytesParser
from email.policy import default
from contextlib import contextmanager
ROOT=Path(__file__).resolve().parent
DATA=Path(os.environ.get('RADIO_DATA', ROOT/'data')); DATA.mkdir(parents=True,exist_ok=True)
MUSIC=DATA/'music'; MUSIC.mkdir(exist_ok=True)
DB=DATA/'radio.sqlite3'
BILL_LOCK=threading.RLock()
AUTH_LOCK=threading.Lock()
ATTEMPTS={}
def throttle(key, limit=8, window=300):
    now=time.monotonic()
    with AUTH_LOCK:
        if len(ATTEMPTS)>10000:
            for k,v in list(ATTEMPTS.items()):
                if now-v[0]>300: ATTEMPTS.pop(k,None)
            if len(ATTEMPTS)>10000: raise Error('Réessaie dans quelques minutes',429)
        start,n=ATTEMPTS.get(key,(now,0))
        if now-start>=window: start,n=now,0
        if n>=limit: raise Error('Trop de tentatives. Réessaie dans quelques minutes.',429)
        ATTEMPTS[key]=(start,n+1)
def radio_position(tracks):
    total=sum(x['duration'] for x in tracks)
    if total:
        offset=time.time()%total
        for t in tracks:
            if offset<t['duration']: return {'id':t['id'],'offset':offset,'title':t['title'],'duration':t['duration']}
            offset-=t['duration']
    return None
@contextmanager
def db():
    c=sqlite3.connect(DB,timeout=15); c.row_factory=sqlite3.Row
    try:
        with c: yield c
    finally: c.close()
def password(p,salt=None):
    salt=salt or secrets.token_hex(16)
    return salt+'$'+hashlib.pbkdf2_hmac('sha256',p.encode(),bytes.fromhex(salt),600000).hex()
def init():
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,email TEXT UNIQUE,password TEXT,admin INTEGER DEFAULT 0,premium INTEGER DEFAULT 0); CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,uid INTEGER,expires REAL); CREATE TABLE IF NOT EXISTS tracks(id INTEGER PRIMARY KEY AUTOINCREMENT,title TEXT,file TEXT UNIQUE,duration REAL,spotify TEXT DEFAULT '',plays INTEGER DEFAULT 0);''')
        columns={x['name'] for x in c.execute('PRAGMA table_info(users)')}
        for name in ('stripe_customer','stripe_checkout'):
            if name not in columns: c.execute('ALTER TABLE users ADD COLUMN '+name+' TEXT')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS unique_customer ON users(stripe_customer)')
        if billing.configured(): c.execute('UPDATE users SET premium=0 WHERE admin=0 AND stripe_customer IS NULL')
        email=os.environ.get('RADIO_ADMIN_EMAIL','admin@shadowdyl.local').strip().lower()
        p=os.environ.get('RADIO_ADMIN_PASSWORD')
        admin=c.execute('SELECT id,email,password FROM users WHERE admin=1 AND email=?',(email,)).fetchone()
        if p:
            if len(p)<12 or len(p)>256: raise ValueError('Mot de passe admin: 12 à 256 caractères')
            if admin:
                if not hmac.compare_digest(admin['password'],password(p,admin['password'].split('$')[0])):
                    c.execute('UPDATE users SET password=? WHERE id=?',(password(p),admin['id']))
                    c.execute('DELETE FROM sessions WHERE uid=?',(admin['id'],))
            else:
                if c.execute('SELECT 1 FROM users WHERE email=?',(email,)).fetchone():
                    raise ValueError('Adresse administrateur déjà utilisée par un compte non administrateur')
                c.execute('INSERT INTO users(email,password,admin,premium) VALUES(?,?,1,1)',(email,password(p)))
            print('Administrateur configuré:',email,flush=True)
        elif not c.execute('SELECT 1 FROM users WHERE admin=1').fetchone():
            if os.environ.get('RADIO_HTTPS')=='1':
                raise ValueError('Configurer RADIO_ADMIN_PASSWORD dans les variables du serveur')
            p=secrets.token_urlsafe(20)
            c.execute('INSERT INTO users(email,password,admin,premium) VALUES(?,?,1,1)',(email,password(p)))
            print('Mot de passe administrateur local initial:',p,flush=True)
class Error(Exception):
    def __init__(self,msg,status=400): self.msg=msg; self.status=status
class Handler(BaseHTTPRequestHandler):
    def reply(self,obj,status=200,cookie=None):
        data=json.dumps(obj,ensure_ascii=False).encode(); self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(data))); self.send_header('X-Content-Type-Options','nosniff')
        if cookie: self.send_header('Set-Cookie',cookie)
        self.end_headers(); self.wfile.write(data)
    def body(self,maxlen=16384):
        try: n=int(self.headers.get('Content-Length','0'))
        except ValueError: raise Error('Requête invalide')
        if n<0 or n>maxlen: raise Error('Fichier trop volumineux',413)
        return self.rfile.read(n)
    def json(self):
        try: a=json.loads(self.body()); assert isinstance(a,dict); return a
        except (ValueError,AssertionError): raise Error('Données invalides')
    def token(self):
        try: return SimpleCookie(self.headers.get('Cookie','')).get('sd_session').value
        except (AttributeError,KeyError): return ''
    def user(self,c): return c.execute('SELECT u.id,u.email,u.admin,u.premium FROM sessions s JOIN users u ON u.id=s.uid WHERE s.token=? AND s.expires>?',(self.token(),time.time())).fetchone()
    def require(self,c,admin=False):
        u=self.user(c)
        if not u or (admin and not u['admin']): raise Error('Connexion autorisée requise',403)
        return u
    def cookie(self,t,age): return f'sd_session={t}; HttpOnly; SameSite=Strict; Path=/; Max-Age={age}'+('; Secure' if os.environ.get('RADIO_HTTPS')=='1' else '')
    def serve(self,path,typ,range_ok=False):
        size=path.stat().st_size; start=0; end=size-1; status=200
        r=self.headers.get('Range') if range_ok else None
        if r:
            m=re.fullmatch(r'bytes=(\d*)-(\d*)',r)
            if not m or not any(m.groups()): raise Error('Plage invalide',416)
            a,b=m.groups(); start=int(a) if a else max(0,size-int(b)); end=min(size-1,int(b)) if a and b else size-1
            if start>end or start>=size: raise Error('Plage invalide',416)
            status=206
        self.send_response(status); self.send_header('Content-Type',typ); self.send_header('Content-Length',str(end-start+1)); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('Cache-Control','no-store')
        if range_ok: self.send_header('Accept-Ranges','bytes')
        if status==206: self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
        self.end_headers()
        with path.open('rb') as f:
            f.seek(start); remaining=end-start+1
            while remaining:
                chunk=f.read(min(65536,remaining))
                if not chunk: break
                self.wfile.write(chunk); remaining-=len(chunk)
    def handle_api(self,method):
        p=urlsplit(self.path).path
        if method=='GET' and p=='/health': return self.reply({'ok':True})
        if method=='GET' and p in ('/','/index.html'): return self.serve(ROOT/'index.html','text/html; charset=utf-8')
        if method=='GET' and p=='/api/state':
            with db() as c:
                u=self.user(c); tracks=[dict(x) for x in c.execute('SELECT id,title,duration,spotify,plays FROM tracks ORDER BY id')]
                account=dict(u) if u else None
                if account: account['billing_customer']=bool(c.execute('SELECT stripe_customer FROM users WHERE id=?',(u['id'],)).fetchone()[0])
                return self.reply({'user':account,'tracks':tracks,'radio':radio_position(tracks),'billing':billing.configured()})
        if method=='GET' and re.fullmatch(r'/audio/\d+',p):
            tid=int(p.split('/')[-1])
            with db() as c:
                t=c.execute('SELECT file FROM tracks WHERE id=?',(tid,)).fetchone()
                u=self.user(c)
                if t and not (u and u['premium']):
                    tracks=list(c.execute('SELECT id,title,duration FROM tracks ORDER BY id')); now=radio_position(tracks)
                    allowed={now['id']} if now else set()
                    if now and now['offset']<30:
                        i=next(i for i,t in enumerate(tracks) if t['id']==now['id']); allowed.add(tracks[(i-1)%len(tracks)]['id'])
                    if tid not in allowed: raise Error('Ce morceau est réservé à la lecture radio ou Premium.',403)
            if not t: raise Error('Titre introuvable',404)
            f=MUSIC/t['file']; return self.serve(f,mimetypes.guess_type(f.name)[0] or 'application/octet-stream',True)
        if method!='POST': raise Error('Page introuvable',404)
        if p=='/api/stripe/webhook':
            try: event=billing.verify(self.body(1024*1024),self.headers.get('Stripe-Signature',''))
            except billing.BillingError as e: raise Error(str(e),400)
            if event.get('type') in ('customer.subscription.created','customer.subscription.updated','customer.subscription.deleted','customer.subscription.paused','customer.subscription.resumed','checkout.session.completed','checkout.session.async_payment_succeeded','checkout.session.async_payment_failed','invoice.paid','invoice.payment_failed'):
                customer=event.get('data',{}).get('object',{}).get('customer')
                if isinstance(customer,str):
                    with BILL_LOCK:
                        with db() as c: known=c.execute('SELECT id FROM users WHERE stripe_customer=?',(customer,)).fetchone()
                        if known:
                            active=billing.entitled(billing.subscriptions(customer))
                            with db() as c: c.execute('UPDATE users SET premium=? WHERE stripe_customer=? AND admin=0',(int(active),customer))
            return self.reply({'ok':True})
        origin=self.headers.get('Origin'); host=self.headers.get('Host','')
        if origin and origin.rstrip('/') not in ({os.environ['PUBLIC_URL'].rstrip('/')} if os.environ.get('PUBLIC_URL') else {f'http://{host}',f'https://{host}'}): raise Error('Origine non autorisée',403)
        if p in ['/api/register','/api/login']:
            a=self.json(); email=str(a.get('email','')).strip().lower(); pw=str(a.get('password',''))
            if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) or len(email)>254: raise Error('Entre une adresse email valide.')
            if not (12 if p.endswith('register') else 1)<=len(pw)<=256: raise Error('Mot de passe : 12 caractères minimum pour créer un compte.')
            throttle('account:'+email); throttle('global',120,300)
            with db() as c:
                if p.endswith('register'):
                    try: c.execute('INSERT INTO users(email,password) VALUES(?,?)',(email,password(pw)))
                    except sqlite3.IntegrityError: raise Error('Compte déjà existant',409)
                u=c.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
                if not u or not hmac.compare_digest(u['password'],password(pw,u['password'].split('$')[0])): raise Error('Identifiants incorrects',401)
                token=secrets.token_urlsafe(32); c.execute('DELETE FROM sessions WHERE expires<?',(time.time(),)); c.execute('INSERT INTO sessions VALUES(?,?,?)',(token,u['id'],time.time()+604800))
            return self.reply({'ok':True},cookie=self.cookie(token,604800))
        if p=='/api/logout':
            with db() as c: c.execute('DELETE FROM sessions WHERE token=?',(self.token(),))
            return self.reply({'ok':True},cookie=self.cookie('',0))
        if p=='/api/play':
            a=self.json()
            with db() as c: c.execute('UPDATE tracks SET plays=plays+1 WHERE id=?',(a.get('id'),))
            return self.reply({'ok':True})
        if p=='/api/upload':
            with db() as c: self.require(c,True)
            ct=self.headers.get('Content-Type','')
            if not ct.startswith('multipart/form-data'): raise Error('Formulaire invalide')
            raw=self.body(60*1024*1024); msg=BytesParser(policy=default).parsebytes(b'Content-Type: '+ct.encode()+b'\r\n\r\n'+raw); fields={part.get_param('name',header='content-disposition'):part for part in msg.iter_parts()}
            if 'audio' not in fields: raise Error('Fichier manquant')
            audio=fields['audio']; ext=Path(audio.get_filename() or '').suffix.lower()
            if ext not in ('.mp3','.m4a','.ogg','.wav','.flac','.aac'): raise Error('Format audio non autorisé')
            def field(k): return fields[k].get_payload(decode=True).decode('utf-8','replace').strip() if k in fields else ''
            title=field('title') or Path(audio.get_filename()).stem; spotify=field('spotify')
            if len(title)>150 or (spotify and not re.fullmatch(r'https://open\.spotify\.com/(?:intl-[a-z]+/)?track/[A-Za-z0-9]+(?:\?[^\s]*)?',spotify)): raise Error('Titre ou lien Spotify invalide')
            name=secrets.token_hex(16)+ext; file=MUSIC/name; file.write_bytes(audio.get_payload(decode=True) or b'')
            try:
                info=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries','stream=codec_type:format=duration','-of','json',str(file)],timeout=15)); duration=float(info['format']['duration']); assert any(s.get('codec_type')=='audio' for s in info['streams']) and 0<duration<=7200
                with db() as c: c.execute('INSERT INTO tracks(title,file,duration,spotify) VALUES(?,?,?,?)',(title,name,duration,spotify))
            except Exception: file.unlink(missing_ok=True); raise Error('Audio illisible ou FFmpeg/ffprobe absent')
            return self.reply({'ok':True})
        if p=='/api/delete':
            a=self.json()
            with db() as c:
                self.require(c,True); t=c.execute('SELECT file FROM tracks WHERE id=?',(a.get('id'),)).fetchone(); c.execute('DELETE FROM tracks WHERE id=?',(a.get('id'),))
            if t: (MUSIC/t['file']).unlink(missing_ok=True)
            return self.reply({'ok':True})
        if p in ('/api/checkout','/api/portal'):
            if not billing.configured(): raise Error('Paiement non configuré. Contacte l’administrateur.',503)
            with BILL_LOCK:
                with db() as c:
                    u=self.require(c); u=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
                if u['admin']: raise Error('Le compte administrateur possède déjà Premium.')
                customer=u['stripe_customer']; uid=u['id']; base=billing.base()
                if p=='/api/portal':
                    if not customer: raise Error('Aucun abonnement à gérer.')
                    return self.reply({'url':billing.api('billing_portal/sessions',{'customer':customer,'return_url':base+'/'})['url']})
                throttle('checkout:'+str(uid),12,300)
                billing.price_check()
                if not customer:
                    customer=billing.api('customers',{'email':u['email'],'metadata[radio_user]':uid},key='sd-customer-'+hashlib.sha256((base+':'+str(uid)+':'+u['email']).encode()).hexdigest())['id']
                    with db() as c: c.execute('UPDATE users SET stripe_customer=? WHERE id=?',(customer,uid))
                subs=billing.subscriptions(customer)
                if any(billing.matches(s) and s['status'] not in ('canceled','incomplete_expired') for s in subs):
                    return self.reply({'url':billing.api('billing_portal/sessions',{'customer':customer,'return_url':base+'/'})['url']})
                if u['stripe_checkout']:
                    previous=billing.api('checkout/sessions/'+u['stripe_checkout'])
                    if previous['status']=='open': return self.reply({'url':previous['url']})
                session=billing.api('checkout/sessions',{'mode':'subscription','customer':customer,'line_items[0][price]':os.environ['STRIPE_PRICE_ID'],'line_items[0][quantity]':1,'success_url':base+'/?payment=success','cancel_url':base+'/?payment=cancel','client_reference_id':str(uid),'subscription_data[metadata][radio_user]':str(uid)},key='sd-checkout-'+hashlib.sha256((customer+':'+str(u['stripe_checkout'])).encode()).hexdigest())
                with db() as c: c.execute('UPDATE users SET stripe_checkout=? WHERE id=?',(session['id'],uid))
                return self.reply({'url':session['url']})
        if p=='/api/premium-demo':
            if billing.configured() or os.environ.get('RADIO_HTTPS')=='1': raise Error('Mode démonstration désactivé.',403)
            a=self.json()
            with db() as c:
                self.require(c,True); cur=c.execute('UPDATE users SET premium=? WHERE email=? AND admin=0',(int(bool(a.get('enabled'))),str(a.get('email','')).lower().strip()))
            if not cur.rowcount: raise Error('Compte auditeur introuvable',404)
            return self.reply({'ok':True})
        raise Error('Page introuvable',404)
    def run_request(self,method):
        try: self.handle_api(method)
        except billing.BillingError as e: self.reply({'error':str(e)},502)
        except Error as e: self.reply({'error':e.msg},e.status)
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception as e: print(repr(e),flush=True); self.reply({'error':'Erreur serveur'},500)
    def do_GET(self): self.run_request('GET')
    def do_POST(self): self.run_request('POST')
if __name__=='__main__':
    init()
    host=os.environ.get('RADIO_HOST','127.0.0.1'); port=int(os.environ.get('PORT','8000')); print(f'Radio : http://{host}:{port}',flush=True); ThreadingHTTPServer((host,port),Handler).serve_forever()
