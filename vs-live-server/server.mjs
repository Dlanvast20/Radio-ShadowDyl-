import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { TikTokLiveConnection, ControlEvent, WebcastEvent } from 'tiktok-live-connector';
const HANDLE='shadowdyloff';
const clients=new Set();
let connection=null, timer=null, state='waiting', detail='En attente du LIVE public', generation=0;
const origin='https://shadowdyl-vs-nostalgie.onrender.com';
const emit=(event,data)=>{const wire='event: '+event+'\ndata: '+JSON.stringify(data)+'\n\n';for(const client of clients){if(!client.destroyed&&!client.writableEnded){if(client.writableLength>65536)client.destroy();else client.write(wire)}}};
const status=(s,d)=>{state=s;detail=d;emit('status',{state,detail,handle:HANDLE})};
const clean=(v,max=100)=>String(v??'').slice(0,max);
const user=d=>({displayId:clean(d.user?.displayId||d.user?.uniqueId||d.user?.nickname||'spectateur',45)});
const id=d=>clean(d.common?.msgId??d.msgId??'',40);
const finite=v=>{const n=Number(v);return Number.isSafeInteger(n)&&n>0?n:0};
function schedule(delay=60000){if(!clients.size||timer||connection)return;timer=setTimeout(()=>{timer=null;void connect()},delay)}
async function stop(c){try{await c.disconnect()}catch{}}
async function connect(){
 if(!clients.size||connection)return;
 const gen=++generation;
 status('connecting','Recherche du LIVE TikTok public…');
 let c;
 try{
 c=new TikTokLiveConnection(HANDLE,{processInitialData:false,enableExtendedGiftInfo:true,...(process.env.SIGN_API_KEY?{apiKey:process.env.SIGN_API_KEY}:{})});
 connection=c;
 const active=()=>connection===c&&generation===gen;
 const ended=()=>{if(!active())return;connection=null;generation++;status('waiting','LIVE terminé ou connexion interrompue. Nouvelle tentative automatique.');void stop(c);schedule()};
 c.on(ControlEvent.ERROR,()=>{});
 c.on('disconnected',ended);
 c.on('streamEnd',ended);
 c.on(WebcastEvent.CHAT,d=>{if(!active()||state!=='live')return;const comment=clean(d.content??d.comment,20).trim().toLowerCase();if(!['a','b'].includes(comment))return;emit('live-event',{type:'chat',data:{comment,user:user(d),msgId:id(d)}})});
 c.on(WebcastEvent.GIFT,d=>{if(!active()||state!=='live')return;const g=d.gift||{},ext=d.extendedGiftInfo||{};const type=Number(g.type??ext.type??ext.giftType??0);const repeatEnd=d.repeatEnd===1||d.repeatEnd===true; if(type===1&&!repeatEnd)return;const diamondCount=finite(g.diamondCount??ext.diamondCount);const repeatCount=finite(d.repeatCount)||1;if(!diamondCount)return;emit('live-event',{type:'gift',data:{user:user(d),msgId:id(d),groupId:clean(d.groupId,60),giftId:clean(d.giftId,40),gift:{name:clean(g.name||ext.name||ext.giftName),type,diamondCount},repeatCount,repeatEnd:true}})});
 await c.connect();
 if(!active()||!clients.size){if(active()){connection=null;generation++}await stop(c);return}
 status('live','Connexion au LIVE public établie. En attente de votes réels.');
 }catch(e){if(gen!==generation)return;connection=null;if(c)void stop(c);const n=clean(e?.name,60);console.info('LIVE connection:',n);status('waiting',n==='UserOfflineError'?'Le compte ne diffuse pas actuellement. Nouvelle tentative automatique.':'Connexion TikTok indisponible ('+n+'). Nouvelle tentative automatique.');schedule()}
}
const server=http.createServer(async(req,res)=>{
 const path=new URL(req.url,'http://localhost').pathname;
 if(req.method!=='GET'){res.writeHead(405).end();return}
 if(path==='/health'){res.writeHead(200,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify({ok:true,state,handle:HANDLE}));return}
 if(path==='/events'){
  if(req.headers.origin&&req.headers.origin!==origin&&req.headers.origin!=='https://'+req.headers.host){res.writeHead(403).end();return}
  if(clients.size>=15){res.writeHead(503).end('Trop de connexions');return}
  res.writeHead(200,{'Content-Type':'text/event-stream; charset=utf-8','Cache-Control':'no-cache, no-transform','Connection':'keep-alive','X-Accel-Buffering':'no','Access-Control-Allow-Origin':origin,'Vary':'Origin'});
  res.flushHeaders();clients.add(res);res.write('retry: 10000\nevent: status\ndata: '+JSON.stringify({state,detail,handle:HANDLE})+'\n\n');
  if(!connection&&!timer)void connect();
  const ping=setInterval(()=>res.write(': heartbeat\n\n'),20000);
  res.on('close',()=>{clearInterval(ping);clients.delete(res);if(!clients.size){clearTimeout(timer);timer=null;generation++;const c=connection;connection=null;if(c)void stop(c);state='waiting';detail='En attente du LIVE public'}});
  return
 }
 if(path==='/'||path==='/index.html'){try{const html=await readFile(new URL('../vs-nostalgie/index.html',import.meta.url));res.writeHead(200,{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-cache','X-Content-Type-Options':'nosniff'});res.end(html)}catch{res.writeHead(500).end('Overlay indisponible')}return}
 res.writeHead(404).end();
});
server.listen(Number(process.env.PORT)||10000,'0.0.0.0',()=>console.info('ShadowDyl LIVE relay ready'));
