// Optional local integration. Run this file from the project root with Node.
// PLAYWRIGHT_MODULE optionally specifies an installed Playwright module; CHROMIUM_BIN
// optionally supplies Chromium. No accounts, real provider, phone, or microphone.
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { spawn } from "node:child_process";
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
import { setTimeout as sleep } from "node:timers/promises";
const require=createRequire(import.meta.url);
const {WebSocketServer}=require("next/dist/compiled/ws");
const id="ag_fixture_preview", name="Preview Fixture Agent";
const workspace={id:"ws_fixture",name:"Fixture workspace",slug:"fixture",plan:"free",role:"owner"};
const user={id:"usr_fixture",name:"Synthetic tester",email:"owner@example.test",avatar_color:"blue"};
const agent={id,name,description:"Fixture",initials:"PF",color:"blue",status:"draft",voice_id:"voice_fixture",
  voice_name:"Fixture voice",llm_provider:"Fixture provider",llm_model:"Fixture model",language:"en",temperature:.3,
  tags:[],first_message:"Fixture greeting",system_prompt:"Synthetic",setup:{},updated_at:new Date().toISOString(),
  metrics:{conversations:0,conversations_change:0,success_rate:0,avg_duration_sec:0,total_cost:0,avg_cost:0,llm_cost:0,csat:0}};
const seen={creates:0,upgrades:0,frames:0,nonzero:0,firstBytes:null,lastClose:null,ends:[],playback:[]};
const sessions=new Map(), requestErrors=[];
const packet=(ws,o)=>ws.send(JSON.stringify(o));
const response=(res,code,body)=>{res.writeHead(code,{"Content-Type":"application/json"});res.end(JSON.stringify(body));};
// Next serves its UI and proxies HTTP API requests to the same loopback fixture.
const app=createServer((req,res)=>void fixture(req,res).catch(e=>{requestErrors.push(e.message);response(res,500,{detail:"Fixture error"});}));
async function fixture(req,res) {
  const path=new URL(req.url,"http://127.0.0.1").pathname.slice(7);
  let raw="";for await(const part of req) raw+=part;
  const body=raw?JSON.parse(raw):null;
  if(path==="/auth/me") return response(res,200,{user,workspace,role:"owner",workspaces:[workspace],auth_mode:"session"});
  if(path==="/agents/directory/entries") return response(res,200,[agent]);
  if(path==="/agents/"+id) return response(res,200,agent);
  if(path==="/voices") return response(res,200,[]);
  if(path==="/runtime/voice-readiness") return response(res,200,{ready:true,code:null,detail:null,llm_model:"Fixture model",
      llm_connection_id:"fixture_llm",speech_connection_id:"fixture_speech",local_fallback:false});
  if(path==="/runtime/sessions"&&req.method==="POST"){
    assert.equal(body.preview,true);assert.equal(body.agent_id,id);
    const sid="ses_fixture_"+(++seen.creates);
    const session={id:sid,agent_id:id,agent_name:name,status:"active",preview:true,release_id:null,transcript:[]};
    sessions.set(sid,session);return response(res,201,session);
  }
  const m=/^\/runtime\/sessions\/([\w-]+)\/(connection-ticket|end)$/.exec(path);
  if(m&&sessions.has(m[1])){
    if(m[2]==="connection-ticket") return response(res,200,{ticket:"synthetic-only",protocol:"oneone.runtime.v1",expires_in:30});
    seen.ends.push({by:"http",body});return response(res,200,{...sessions.get(m[1]),status:"ended"});
  }
  return response(res,404,{detail:"Unknown fixture route"});
}
const sockets=new WebSocketServer({noServer:true,handleProtocols:protocols=>protocols.has("oneone.runtime.v1")?"oneone.runtime.v1":false});
app.on("upgrade",(req,socket,head)=>{
  const url=new URL(req.url,"http://127.0.0.1"), m=/^\/api\/v1\/runtime\/sessions\/([\w-]+)\/audio$/.exec(url.pathname);
  if(!m||!sessions.has(m[1])||!req.headers["sec-websocket-protocol"]?.includes("ticket.synthetic-only")) return socket.destroy();
  sockets.handleUpgrade(req,socket,head,ws=>{
    const session=sessions.get(m[1]);
    seen.upgrades++;
    let replied=false;
    if (session.id.endsWith("_3")) {
      packet(ws,{type:"error",code:"speech_missing",detail:"PRIVATE_ERROR"});
      ws.close(4403,"PRIVATE_CLOSE"); return;
    }
    ws.on("error",e=>requestErrors.push(e.message));
    ws.on("close",code=>seen.lastClose=code);
    ws.on("message",(data,binary)=>{
      if(binary){
        assert.equal(data.length,1024);
        seen.frames++;seen.firstBytes??=data.length;
        if(data.some(v=>v!==0)) seen.nonzero++;
        if(!replied&&seen.nonzero>=2){
          replied=true;
          const pcm=Buffer.alloc(6400);
          for(let i=0;i<3200;i++) pcm.writeInt16LE(Math.floor(3200*Math.sin(i*2*Math.PI*570/16000)),i*2);
          packet(ws,{type:"transcript.user",text:"Generated caller tone",final:true});
          packet(ws,{type:"assistant.started"});
          packet(ws,{type:"audio.started",sample_rate:16000,playback_id:"fixture-reply",turn_id:"fixture-turn"});
          ws.send(pcm,{binary:true});
          packet(ws,{type:"audio.completed",playback_id:"fixture-reply"});
          packet(ws,{type:"assistant.completed",message:{text:"Synthetic reply from fixture."},session_status:"active",citations:[],tool_calls:[]});
        }
        return;
      }
      const input=JSON.parse(data.toString());
      if(input.type==="end"){
        seen.ends.push({by:"socket",body:input});
        packet(ws,{type:"session.ended",session:{...session,status:"ended"}});
      }
      if(input.type==="playback.progress") seen.playback.push(input);
    });
    packet(ws,{type:"audio.ready",protocol:"oneone.runtime.v1",session, format:"pcm16",channels:1,sample_rate:16000,
      stt_provider:"ffmpeg-whisper",tts_provider:session.id.endsWith("_1") ? "ffmpeg-flite" : "PRIVATE_ENGINE",playback_feedback:true});
  });
});
const listen=(s,p)=>new Promise((r,j)=>{s.once("error",j);s.listen(p,"127.0.0.1",r);});
await listen(app,49634);
const next=spawn(process.execPath,[require.resolve("next/dist/bin/next"),"dev","--webpack","--hostname","127.0.0.1","--port","49635"],{
  env:{...process.env, ONEONE_API_URL:"http://127.0.0.1:49634/api/v1",NEXT_TELEMETRY_DISABLED:"1",ONEONE_NEXT_DIST_DIR:".next-verification"},
  stdio:["ignore","pipe","pipe"],detached:true
});
let browser;

const waitFor=async f=>{for(let i=0;i<300;i++){if(f())return;await sleep(25);}throw Error("Timed out waiting for observed fixture event "+JSON.stringify(seen));};
try{
  await new Promise((ok,fail)=>{
    const timer=setTimeout(()=>fail(Error("Fixture frontend startup timed out")),30000);
    next.stdout.on("data",s=>{if(String(s).includes("Ready in")){clearTimeout(timer);ok();}});
    next.stderr.on("data",s=>process.stderr.write(s));
    next.once("exit",code=>{clearTimeout(timer);fail(Error("Fixture frontend exited "+code));});
  });
  browser=await chromium.launch({executablePath:process.env.CHROMIUM_BIN,headless:true,
    args:["--autoplay-policy=no-user-gesture-required","--mute-audio","--disable-background-networking",
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]});
  const page=await browser.newPage({viewport:{width:950,height:850}});
  page.setDefaultTimeout(12000);
  await page.route("**/*",route=>new URL(route.request().url()).hostname==="127.0.0.1"?route.continue():route.abort());
  await page.addInitScript(()=>{
    const NativeWebSocket=window.WebSocket;
    window.WebSocket=class extends NativeWebSocket {
      constructor(url,protocols) {
        const dest=new URL(url);
        if(dest.hostname==="127.0.0.1" && dest.pathname.startsWith("/api/v1/runtime/sessions/")) dest.port="49634";
        super(dest,protocols);
      }
    };
    const s=window.previewFixture={mode:"grant",requests:0,tracks:[],pending:[],sources:[]};
    function create(){
      const context=new AudioContext({sampleRate:16000}),sink=context.createMediaStreamDestination(),osc=context.createOscillator();
      osc.frequency.value=440;osc.connect(sink);osc.start();void context.resume();
      s.sources.push({context,osc});s.tracks.push(sink.stream.getAudioTracks()[0]);
      return sink.stream;
    }
    Object.defineProperty(navigator.mediaDevices,"getUserMedia",{configurable:true,value:()=>{
      s.requests++;
      if(s.mode==="hold") return new Promise(resolve=>s.pending.push(()=>resolve(create())));
      return Promise.resolve(create());
    }});
  });
  const site="http://127.0.0.1:49635";
  page.on("pageerror",e=>console.error("PAGE ERROR",e.message));
  const hydrated=page.waitForResponse(r=>r.url().includes("/runtime/voice-readiness"),{timeout:95000});
  void hydrated.catch(()=>{});
  const nav=await page.goto(site+"/agents/"+id+"/agent",{timeout:65000,waitUntil:"domcontentloaded"});
  assert.equal(nav?.status(),200, (await page.locator("body").innerText()).slice(0,500));
  await hydrated.catch(async error=>{console.error("Fixture page:",(await page.locator("body").innerText()).slice(0,500));throw error;});
  await page.getByRole("button",{name:"Open agent preview",exact:true}).click({timeout:40000});
  const modal=page.getByRole("dialog");
  await modal.waitFor();
  const snapshot=()=>page.evaluate(()=>({requests:previewFixture.requests,tracks:previewFixture.tracks.map(t=>t.readyState),pending:previewFixture.pending.length}));
  assert.deepEqual(await snapshot(),{requests:0,tracks:[],pending:0});
  await modal.getByRole("button",{name:"Browser voice",exact:true}).click();
  assert.deepEqual(await snapshot(),{requests:0,tracks:[],pending:0});assert.equal(seen.creates,0);
  const start=()=>modal.getByRole("button",{name:/^Start (a new )?browser voice preview$/i}).click();
  await start();
  await modal.getByText("Browser voice connected",{exact:true}).waitFor();
  await modal.getByRole("log").getByText("Synthetic reply from fixture.",{exact:true}).waitFor();
  await waitFor(()=>seen.playback.some(p=>p.state==="drained"&&p.played_samples===3200));
  assert.equal(seen.upgrades,1);assert.ok(seen.nonzero>=2);
  assert.match(await modal.innerText(), /External tools and workspace lifecycle webhooks are disabled/);
  assert.match(await modal.innerText(), /provider quota and save a transcript/);
  const ws = [...sockets.clients][0];
  // Unknown raw details cannot displace the first identified failure.
  packet(ws,{type:"error",code:"PRIVATE_UNKNOWN",detail:"PRIVATE_ERROR"});
  packet(ws,{type:"error",code:"stt_failed",detail:"PRIVATE_PROVIDER_DETAIL"});
  packet(ws,{type:"error",code:"tts_failed",detail:"PRIVATE_SESSION_URL"});
  ws.close(1011,"PRIVATE_CLOSE_REASON");
  const alert = modal.getByRole("alert");
  await alert.getByText(/Socket close 1011/).waitFor();
  assert.match(await alert.innerText(),/speech recognition request failed/);
  assert.doesNotMatch(await modal.innerText(), /PRIVATE_|voice synthesis request failed/);
  assert.match(await modal.innerText(), /Last preview: Recognition: local Whisper · Speech: local Flite/);
  await modal.getByRole("log").getByText("Synthetic reply from fixture.",{exact:true}).waitFor();
  await page.waitForFunction(()=>previewFixture.tracks[0].readyState==="ended");

  // Deliberate End must not become a disconnect, even after a fresh session.
  await start(); await modal.getByText("Browser voice connected",{exact:true}).waitFor();
  await modal.getByRole("button",{name:"End preview",exact:true}).click();
  await page.waitForFunction(()=>previewFixture.tracks[1].readyState==="ended");
  await waitFor(()=>seen.ends.some(e=>e.by==="socket"));
  assert.equal(await modal.getByRole("alert").count(),0);
  assert.doesNotMatch(await modal.innerText(),/PRIVATE_|speech recognition request failed|Socket close/);
  assert.match(await modal.innerText(),/Last preview: Recognition: local Whisper · Speech: unidentified engine/);

  // Before ready, keep the first typed reason and actual close, without
  // carrying over engines from the previous successful connection.
  await start();
  await modal.getByText(/Socket close 4403/).waitFor();
  assert.match(await alert.innerText(),/Assign a speech connection/);
  assert.doesNotMatch(await modal.innerText(),/PRIVATE_|Last preview:/);
  // A recoverable provider error is historical context, not the apparent
  // cause of an unrelated connection loss after a successful turn.
  await start();
  await modal.getByRole("log").getByText("Synthetic reply from fixture.",{exact:true}).waitFor();
  const recovered=[...sockets.clients][0];
  packet(recovered,{type:"error",code:"turn_failed",detail:"PRIVATE_DETAIL"});
  packet(recovered,{type:"assistant.started"});
  packet(recovered,{type:"assistant.completed",message:{text:"Successful later reply"},session_status:"active",citations:[],tool_calls:[]});
  await modal.getByRole("log").getByText("Successful later reply",{exact:true}).waitFor();
  recovered.terminate();
  await modal.getByText(/Socket close 1006/).waitFor();
  assert.match(await alert.innerText(),/First error reported in this preview: The agent could not generate its reply/);
  assert.doesNotMatch(await alert.innerText(),/PRIVATE_/);
  await modal.getByRole("log").getByText("Successful later reply",{exact:true}).waitFor();
  assert.equal(seen.upgrades,4); assert.deepEqual(requestErrors,[]);
  console.log("PASS: unexpected close retained first known cause, code, transcript and engines; " +
    "manual End stayed clean; restart cleared old state; error before ready kept its cause and code. Chromium " +browser.version());
} finally {
  if(next.pid && next.exitCode===null) process.kill(-next.pid,"SIGTERM");
  await browser?.close();
  for(const s of sockets.clients) s.terminate();
  sockets.close();app.closeAllConnections();app.close();
}
