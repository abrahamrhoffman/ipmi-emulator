'use strict';
const $ = id => document.getElementById(id);
const role = document.body.dataset.role, admin = role === 'admin', edit = role !== 'viewer';
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const views = ['Overview','Inventory','Events','Provisioning','Workloads','Faults','Console','Hosts'];
let nodes=[], jobs=[], selected=0, view='Overview', ws, terminal, historyTime=0;
let stamp=0;
const node = () => nodes[selected] || {};
const endpoint = () => '/nodes/'+node().node_name+'/';
const timeOf = t => new Date(t*1000).toLocaleTimeString();
const notify = (text,err=false) => {
  $('notice').hidden=!text; $('notice').textContent=text; $('notice').className=err?'error':'';
};
async function call(path,data) {
  const response=await fetch('/api/v1'+path, data===undefined ? {} : {
    method:'POST',headers:{'Content-Type':'application/json','X-Lab':'1'},body:JSON.stringify(data)});
  const reply=await response.json();
  if (!response.ok) throw Error(reply.detail || response.statusText);
  return reply;
}
const button = (label,id,primary=false,disabled=false) => '<button id="'+id+'" class="'+(primary?'primary':'')+'" '+(disabled?'disabled':'')+'>'+label+'</button>';
const pill = (label,kind='') => '<span class="pill '+kind+'">'+esc(label)+'</span>';
const panel = (title,content) => '<div class="panel"><h3>'+title+'</h3>'+content+'</div>';
const table = (columns,rows) => '<table><thead><tr>'+columns.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table>';
const entries = data => table([],Object.entries(data).map(([k,v])=>[esc(k),'<b>'+esc(v)+'</b>']));
const choices = (id,opts) => '<select aria-label="'+id+'" id="'+id+'">'+Object.entries(opts).map(([v,n])=>'<option value="'+v+'">'+n+'</option>').join('')+'</select>';
const pre = text => '<pre>'+esc(text)+'</pre>';
function rack(n) {
  const active = n.online && n.power, led = active ? '#9bffb8' : '#607577';
  let bays='';
  for(let i=0;i<12;i++){
    bays+='<g transform="translate('+(33+i*33)+',7)"><rect width="30" height="27" rx="2" fill="#102427"/><rect x="3" y="3" width="24" height="21" rx="1" fill="#344b4f"/><path d="M7 7h16M7 11h16M7 15h16" stroke="#112d31" stroke-width="2"/><rect x="6" y="19" width="5" height="2" fill="'+(i===0?led:'#75898b')+'"/></g>';
  }
  return '<svg class="rack" aria-hidden="true" viewBox="0 0 480 41"><rect width="480" height="41" rx="5" fill="#253a3d"/><path d="M23 2v37M457 2v37" stroke="#455d60" stroke-width="2"/><path d="M11 11v19M469 11v19" stroke="#12292b" stroke-width="6" stroke-linecap="round"/>'+bays+'<circle cx="442" cy="15" r="4" fill="'+led+'"/><circle cx="442" cy="27" r="2.5" fill="'+(n.faults?.length?'#ff8157':led)+'"/></svg>';
}
function meter(label,pct,value){
  return '<div><div class="meterlabel">'+label+'<b>'+esc(value)+'</b></div><div class="track"><i style="width:'+Math.max(0,Math.min(100,pct))+'%"></i></div></div>';
}
function card(n,i){
  const state=n.ironic?.provision_state || 'unknown';
  const memory=n.host||{}, free=memory.MemAvailable/1024;
  return '<button class="card" data-node="'+i+'" aria-pressed="'+(i===selected)+'"><div class="title"><h2>'+esc(n.node_name)+'</h2>'+pill(!n.online?'Unreachable':n.power?'Powered on':'Powered off',!n.online?'bad':n.power?'good':'')+'</div>'+
  '<div class="row"><span class="mono">spark'+i+' &nbsp; / &nbsp; '+(i?'x86_64 · TCG':'ARM64 · KVM')+'</span><b class="dim">'+esc(state)+'</b></div>'+rack(n)+
  (n.online?'<div class="hoststats">'+meter('VM CPU',n.load,n.load+'%')+meter('Host RAM free',free*1024/memory.MemTotal*100,free.toFixed(1)+' GiB')+'</div>':'<span class="danger">Worker unavailable</span>')+'</button>';
}
function update(){
  const n=node();
  const focused=document.activeElement.dataset.node;
  $('fleet').innerHTML=nodes.map(card).join('');
  if(focused!==undefined) document.querySelector('[data-node="'+focused+'"]')?.focus({preventScroll:true});
  $('count').textContent=nodes.filter(n=>n.online).length+' of '+nodes.length+' hosts online · '+nodes.filter(n=>n.power).length+' servers powered on';
  $('current').textContent=n.node_name;
  $('endpoint').textContent=n.online ? n.ipmi_address+':'+n.ipmi_port+' / UDP  ·  '+n.vcpus+' vCPU  ·  '+n.memory_mib/1024+' GiB RAM  ·  '+n.disk_gb+' GiB disk' : 'Worker offline';
  $('power').disabled=!edit||!n.online||!!n.ironic?.target_provision_state;
  $('openConsole').disabled=!edit||!n.online;
  $('time').textContent='Updated '+timeOf(stamp);
  $('tabs').innerHTML=views.filter(v=>edit||v!=='Console').map(v=>'<button aria-current="'+(view===v)+'">'+v+'</button>').join('');
  const rows=jobs.slice(0,10).map(j=>[timeOf(j.stamp),esc(j.node),'<span class="jobname">'+esc(j.action)+'</span>',esc(j.actor),
     '<details><summary>'+pill(j.state,j.state==='done'?'good':j.state==='running'?'warn':'bad')+'</summary>'+pre(j.result||'In progress')+'</details>']);
  if (!$('jobs').querySelector('details[open]')) $('jobs').innerHTML=panel('Recent operations',rows.length?table(['Time','Server','Operation','User','Result'],rows):'<div class="empty">No dashboard or CLI jobs have run yet.</div>');
  if(view==='Overview' && Date.now()-historyTime>4000) overview();
  if(view==='Provisioning' && $('progress')) $('progress').innerHTML=progress(n);
}
function plot(rows){
  const colors={cpu:'#007959',gpu:'#4d6bc6',tpu:'#bc641b'};
  const h=165;
  const grid=[0,25,50,75,100].map(v=>'<text x="0" y="'+(h-1.5*v+4)+'" font-size="11" fill="#6a7c7d">'+v+'°</text><path d="M37 '+(h-1.5*v)+'H555" stroke="#dfe8e6"/>').join('');
  const lines=Object.entries(colors).map(([k,c])=>'<polyline points="'+rows.map((r,i)=>(37+i*518/Math.max(1,rows.length-1))+','+(h-1.5*r[k])).join(' ')+'" stroke="'+c+'" stroke-width="2.4" fill="none" />').join('');
  return '<div class="legend">'+Object.entries(colors).map(([k,c])=>'<b style="color:'+c+'">'+k.toUpperCase()+' '+(rows.at(-1)?.[k]??'–')+' °C</b>').join('')+'</div><svg class="chart" viewBox="0 0 567 184">'+grid+lines+'</svg><div class="meterlabel"><span>'+timeOf(rows[0]?.stamp)+'</span><span>'+timeOf(rows.at(-1)?.stamp)+'</span></div>';
}
async function overview(){
  historyTime=Date.now();
  const n=node(), s=n.sensors||{};
  const rows=await call(endpoint()+'history').catch(()=>[]);
  if(view!=='Overview'||n.node_name!==node().node_name)return;
  const items=[['Board temperature',s.temperature+' °C'],['CPU temperature',s.cpu+' °C'],['GPU temperature',s.gpu+' °C'],['TPU temperature',s.tpu+' °C'],['System fan',100*s.fan+' RPM'],['Power supply',(s.voltage/10).toFixed(1)+' V'],['Memory health',s.memory+'%'],['Disk health',s.disk+'%']];
  $('detail').innerHTML=!n.online?panel('Worker offline',esc(n.error)): (n.error?pre(n.error):'')+
    '<div class="cols">'+panel('Temperature history','<p>Simulated readings from the virtual BMC</p>'+(rows.length?plot(rows):'Waiting for samples…'))+
    panel('Hardware sensors','<div class="row">'+pill(n.faults.length?n.faults.join(', '):'No active faults',n.faults.length?'bad':'good')+'</div>'+entries(Object.fromEntries(items)))+'</div>';
}
function progress(n){
  const p=n.ironic||{};
  return entries({'Provisioning state':p.provision_state,'Target':p.target_provision_state||'—','Last inspection':p.inspection_finished_at||'—','Last firmware boot':n.last_boot||'—','Next boot flags':n.boot||'—'})+(p.last_error?pre(p.last_error):'');
}
function readinessPanel(){
  return '<section class="panel cols readiness"><div><h3>Lab readiness</h3>'+
    '<p>This snapshot checks both workers, Ironic and all lab jobs. It does not reserve the Sparks.</p>'+
    '<div class="form">'+button('Check readiness','checkReadiness')+'<span id="readinessState" role="status"></span></div>'+
    '<div id="blockers"></div></div>'+
    '<div><h3>Physical host checks</h3><p>Run the command for your tool from the lab checkout on your Mac.</p>'+
    '<div class="row">SparkQual <code>./labctl qualify doctor</code></div>'+
    '<div class="row">SparkDeploy <code>./labctl rollout doctor --live</code></div></div></section>';
}
async function checkReadiness(){
  const check=$('checkReadiness'), state=$('readinessState'), reasons=$('blockers');
  check.disabled=true;state.textContent='Checking…';reasons.textContent='';
  try{
    const {ready,blockers}=await call('/readiness');
    if(!check.isConnected)return;
    if(!Array.isArray(blockers)||blockers.some(b=>typeof b!=='string')||ready!==(blockers.length===0))throw Error();
    state.innerHTML=pill(ready?'Ready':'Blocked',ready?'good':'warn')+' &nbsp; '+esc(new Date().toLocaleTimeString());
    if(blockers.length)reasons.innerHTML='<ul>'+blockers.map(b=>'<li>'+esc(b)+'</li>').join('')+'</ul>';
  }catch{
    state.innerHTML=pill('Check unavailable','bad');
  }finally{
    check.disabled=false;
  }
}
function tab(v){
  ws?.close(); terminal?.dispose(); terminal=null; ws=null;
  view=v;historyTime=0;notify('');$('detail').innerHTML='';update();
  const n=node(), root=endpoint(), d=$('detail');
  if (v==='Overview') return;
  if (v==='Hosts'){
    d.innerHTML=readinessPanel()+'<div class="cols">'+nodes.map((m,i)=>panel('spark'+i,entries({'LAN address':m.ipmi_address,'Worker':m.online?'Connected':'Offline','Available RAM':m.online?Math.round(m.host.MemAvailable/1024)+' GiB':'—','Free storage':m.online?m.free_gib+' GiB':'—','Guest MAC':m.mac,'GPU comparison':m.accelerator?.cuda?'Enabled':'Disabled'}))).join('')+'</div>';
    $('checkReadiness').onclick=checkReadiness;
  } else if(v==='Provisioning'){
    d.innerHTML='<div class="cols">'+panel('Ironic','<div id="progress">'+progress(n)+'</div><div class="form">'+choices('stage',{enroll:'Enroll',inspect:'Inspect',provide:'Clean and provide',deploy:'Deploy Debian 13',verify:'Verify',undeploy:'Undeploy'})+button('Run','provision',true,!edit)+'</div>')+
      panel('Boot options','<p>Applies when the server next starts. Ironic sets its own boot target during provisioning.</p><div class="form">'+choices('target',{disk:'Local disk',pxe:'Network (iPXE)',none:'Clear override'})+choices('duration',{once:'Once',persistent:'Persistent'})+button('Set boot device','boot',false,!edit)+'</div>')+'</div>';
    $('provision').onclick=()=>{const action=$('stage').value;if(action==='undeploy'&&prompt('This erases guest disk metadata. Type the server name to confirm.')!==n.node_name)return;run(action,{confirm:n.node_name});};
    $('boot').onclick=()=>run('boot',{target:$('target').value,persistent:$('duration').value==='persistent'});
  } else if(v==='Workloads'){
    d.innerHTML=panel('Accelerator and device tests','<p>Guest jobs verify their own results. The CPU interpreters model GPU and TPU kernels. CUDA comparison requires a running GB10 worker.</p><div class="form">'+choices('device',{'gpu-add':'GPU · Vector addition','gpu-matmul':'GPU · Matrix multiplication','tpu-matmul':'TPU · Matrix multiplication',graphics:'Graphics · DRM readback',kcs:'IPMI · KCS device ID'})+choices('mode',{guest:'Guest verification',selftest:'Worker self-test'})+'<label><input id="cuda" type="checkbox" '+(admin?'':'disabled')+'> Compare on GB10</label>'+button('Run test','execute',true,!edit)+'</div><div id="result"></div>');
    $('execute').onclick=()=>run('workloads',{op:$('mode').value,device:$('device').value,compare_cuda:$('cuda').checked});
  } else if(v==='Faults'){
    d.innerHTML=panel('Simulated hardware faults','<p>Changes affect this guest’s sensor readings and event log. Physical hardware is unaffected.</p><div class="form">'+choices('fault',{'fan-failure':'Fan failure','cpu-overheat':'CPU overheating','memory-error':'Memory error','disk-failure':'Disk failure','power-supply':'Low PSU voltage','gpu-overheat':'GPU overheating','gpu-unavailable':'GPU unavailable','tpu-unavailable':'TPU unavailable'})+button('Inject fault','inject',true,!admin)+button('Clear all faults','clear',false,!admin)+'</div><div id="result"></div>');
    $('inject').onclick=()=>run('faults',{name:$('fault').value});$('clear').onclick=()=>run('faults',{name:'clear'});
  } else if(v==='Console'){
    d.innerHTML=panel('Serial over LAN','<div class="form">'+button('Connect','connect',true,!edit)+button('Disconnect','disconnect')+'</div><div id="terminal" hidden></div><h3>Boot history</h3><div id="log"></div>');
    $('connect').onclick=()=>openTerminal().catch(e=>notify(e.message,true));$('disconnect').onclick=()=>tab('Console');
    load('console','log');
  } else if(v==='Inventory'){
    d.innerHTML='<div class="cols">'+panel('Field replaceable units','<div id="fru"></div>')+panel('Management controller','<div id="bmc"></div>')+'</div>';
    load('inventory','fru');load('bmc','bmc');
  } else {
    d.innerHTML=panel('System event log','<div class="form"><input id="search" type="search" placeholder="Filter events">'+button('Refresh','refresh')+'</div><div id="sel"></div>');
    $('refresh').onclick=()=>tab('Events');load('events','sel');
  }
}
async function load(op,id){
  const dest=$(id);dest.textContent='Reading…';
  try{
    const r=await call(endpoint()+op);const text=(r.text||r.log||'No records').replace(/\x1b\[[0-9;?=]*[a-zA-Z]/g,'');
    dest.innerHTML=pre(text);
    if(id==='sel'&&$('search'))$('search').oninput=()=>{dest.innerHTML=pre(text.split('\n').filter(l=>l.toLowerCase().includes($('search').value.toLowerCase())).join('\n'));};
    if(id==='log')dest.firstChild.scrollTop=dest.firstChild.scrollHeight;
  }catch(e){dest.textContent=e.message;}
}
async function run(op,data){
  try{
    const n=node().node_name, job=await call(endpoint()+op,data);
    notify(n+' · '+op+' in progress');
    while(true){
      await new Promise(r=>setTimeout(r,1200));
      const j=await call('/jobs/'+job.id);
      if(j.state==='running')continue;
      if(node().node_name===n){
        notify(n+' · '+op+' '+j.state+(j.state==='done'?'':' · '+j.result),j.state!=='done');
        if($('result'))$('result').innerHTML=pre(j.state==='done'?JSON.stringify(JSON.parse(j.result),null,2):j.result);
      }
      break;
    }
  }catch(e){notify(e.message,true);}
}
async function openTerminal(){
  const {ticket}=await call(endpoint()+'terminal',{});
  $('terminal').hidden=false;$('connect').disabled=true;
  const term=terminal=new Terminal({cols:100,rows:24,theme:{background:'#10262a'},fontSize:13});
  term.open($('terminal'));term.focus();
  const conn=ws=new WebSocket('wss://'+location.host+'/api/v1/sol/'+node().node_name+'?ticket='+ticket);
  conn.binaryType='arraybuffer';conn.onmessage=e=>term.write(new Uint8Array(e.data));
  term.onData(data=>{if(conn.readyState===1)conn.send(data);});
  conn.onclose=()=>{if(ws===conn)notify('Serial session closed. Disconnect to reset the terminal.');};
}
$('fleet').onclick=e=>{const b=e.target.closest('button');if(b){selected=Number(b.dataset.node);tab('Overview');}};
$('tabs').onclick=e=>{if(e.target.matches('button'))tab(e.target.textContent);};
$('power').onchange=()=>{const action=$('power').value;$('power').value='';if(action&&(action==='on'||confirm('Request '+action+' on '+node().node_name+'?')))run('power',{action});};
$('openConsole').onclick=()=>tab('Console');
const feed=new EventSource('/api/v1/stream');
feed.onmessage=e=>{
  const data=JSON.parse(e.data);if(!data.nodes.length)return;
  nodes=data.nodes;jobs=data.jobs;stamp=data.stamp;
  const fresh=data.age<30;
  $('live').textContent=fresh?'Live':'Data stale';$('live').className=fresh?'live ok':'live';
  update();
};
feed.onerror=()=>{$('live').textContent='Reconnecting';$('live').className='live';};
