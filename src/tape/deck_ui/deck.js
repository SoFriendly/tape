const $=id=>document.getElementById(id);
const token=location.hash.slice(1)||sessionStorage.getItem('deck');
if(token)sessionStorage.setItem('deck',token);
history.replaceState(null,'',location.pathname);
const palette=['#ff7954','#6dd3b3','#f2c366','#afabf7','#89c8f6'];
let pins=false, events=[],agents=[],active='',limit=50,worm=false,busy=false;
const node=(tag,text,cls='')=>{const n=document.createElement(tag);n.className=cls;n.textContent=text;return n};
const date=e=>new Date(e.source.timestamp*1000);
const stamp=e=>date(e).toLocaleString(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});
const title=e=>e.subject.replace(/[_.]/g,' ');
const agent=e=>e.machine?e.machine+' · '+e.source.agent:e.source.agent;
const count=(n,word)=>n+' '+word+(n===1?'':'s');
function label(name){
 const n=node('span',name);n.prepend(node('i','','dot c'+(agents.indexOf(name)%5)));return n
}
async function fetchData(path,options={}){
 const res=await fetch(path,{...options,headers:{Authorization:'Bearer '+token},cache:'no-store'});
 if(res.status===409&&['/approved-preview','/approved-confirm'].includes(path)&&res.headers.get('Content-Type')==='application/json'){
  const error=new Error('A later message changes this statement.');
  error.later=(await res.json()).later;
  throw error
 }
 if(!res.ok)throw new Error(res.status===403?'Open the private link printed by TAPE Deck.':'Source unavailable. Check the configured archive.');
 return res.json()
}
function tracks(){
 $('tracks').replaceChildren();
 if(!events.length){$('range').textContent='';return}
 const end=date(events[0]).getTime(),start=date(events.at(-1)).getTime();
 $('range').textContent=stamp(events.at(-1))+' – '+stamp(events[0]);
 agents.forEach((name,i)=>{
  const group=events.filter(e=>agent(e)===name);
  const b=node('button','','track'),heading=node('strong','');
  heading.append(label(name));const canvas=node('canvas','');
  b.setAttribute('aria-pressed',String(name===active));
  b.title=name+' · Last recorded '+stamp(group[0]);
  b.append(heading,canvas,node('span',group.length));$('tracks').append(b);
  b.onclick=()=>{active=active===name?'':name;limit=50;tracks();list()};
  const w=canvas.width=Math.max(40,canvas.clientWidth*2),h=canvas.height=62,ctx=canvas.getContext('2d');
  ctx.fillStyle='#28292d';ctx.fillRect(0,0,w,h);
  ctx.fillStyle='#3a3b40';for(let p=0;p<w;p+=22)ctx.fillRect(p,0,1,h);
  const bins=new Map();
  for(const e of group){
    const x=Math.round(((date(e).getTime()-start)/Math.max(1,end-start))*(w-10)/10)*10;
    bins.set(x,(bins.get(x)||0)+1)
  }
  ctx.fillStyle=palette[i%5];
  for(const [x,n] of bins){const height=Math.min(h-4,22+n*11);ctx.fillRect(x,(h-height)/2,8,height)}
 })
}
let revision=0;
async function list(){
 const current=++revision, review=$('status').value==='Review';
 $('notice').hidden=!review;
 $('search').placeholder=review?'Search private quotes or categories':'Search subjects or agents';
 $('search').setAttribute('aria-label',$('search').placeholder);
 const query=$('search').value.trim().toLowerCase();
 let matches=new Set();
 if(review&&query){
  $('rows').replaceChildren();$('more').hidden=true;$('count').textContent='Searching…';
  try{
   matches=new Set(await fetchData('/search',{method:'POST',body:query}));
  }catch{
   if(current===revision)$('count').textContent='Search unavailable. Try a shorter query.';
   return
  }
  if(current!==revision)return
 }
 const filtered=events.filter(e=>(!active||agent(e)===active)&&(!$('scope').value||e.scope===$('scope').value)&&(!$('status').value||e.status===$('status').value)&&(matches.has(e.id)||[title(e),e.subject,e.scope,agent(e)].join(' ').toLowerCase().includes(query)));
 $('count').textContent=count(filtered.length,'report');$('more').hidden=filtered.length<=limit;
 const rows=$('rows');rows.replaceChildren();
 if(!filtered.length)rows.append(node('div',events.length?'No matching reports.':'No observations recorded in these scopes.','empty'));
 filtered.slice(0,limit).forEach(e=>{
  const b=node('button','','row');b.append(node('strong',title(e)),label(agent(e)),node('span',e.scope,'scope'),node('span',e.status,'pill '+e.status),node('span',stamp(e),'time'),node('span','›','arrow'));
  b.onclick=()=>inspect(e,e.review?filtered:events);rows.append(b)
 })
}
async function inspect(e,historyRows){
 resetPin();const box=$('detail');$('origin').textContent=e.review?'PRIVATE USER QUOTE · UNVERIFIED':e.session_report?'SESSION REPORT · CWD SCOPE ONLY':'PRIVATE OBSERVATION';$('name').textContent=title(e);$('values').textContent='Reading…';
 $('source').textContent=[agent(e)+' / '+e.scope,e.session_report?'Session log · Line '+(e.source.turn+1)+' (turn '+e.source.turn+')':'Observation '+e.index+' · Source turn '+e.source.turn,date(e).toISOString(),'Session '+e.source.session].join('\n');
 const reports=historyRows.filter(r=>r.scope===e.scope&&(e.review?r.review:r.subject===e.subject));
 const i=reports.findIndex(r=>r.id===e.id);
 for(const [id,r] of [['previous',reports[i+1]],['next',reports[i-1]]]){
  const button=$(id);
  button.disabled=!r;
  button.textContent=r&&r.source.timestamp===e.source.timestamp?(id==='previous'?'← Tied report':'Tied report →'):(id==='previous'?'← Older report':'Newer report →');
  if(e.review)button.textContent=id==='previous'?'← Older quote':'Newer quote →';
  button.onclick=r?()=>inspect(r,historyRows):null
 }
 if(!box.open)box.showModal();box.dataset.id=e.id;
 try{
  const {fields}=await fetchData('/record/'+e.id);
  if(box.dataset.id!==e.id)return;
  $('values').replaceChildren();
  if(pins&&e.review)showPin(e);
  if(!Object.keys(fields).length)$('values').textContent='This report cleared the recorded fields.';
  for(const [k,v] of Object.entries(fields))$('values').append(node('b',k),node('p',v))
 }catch(err){if(box.dataset.id===e.id)$('values').textContent=err.message}
}
$('close').onclick=()=>$('detail').close();
$('detail').onclose=()=>{resetPin();delete $('detail').dataset.id;$('values').replaceChildren();$('source').textContent=''};
let projects=[];
function attemptList(p){
   const list=node('details','','drive');
   list.append(node('summary','Review private attempts'));
   let shown=0;
   const more=node('button','Show more');
   function fill(){
    more.remove();
    for(const draft of p.drafts.slice(shown,shown+10)){
     const c=draft.private,e=c.evidence;
     list.append(node('b',c.attempted_change+' · '+c.outcome.replace('_',' ')),
      node('p',c.agent+' · '+new Date(c.timestamp*1000).toLocaleString()+' · '+(c.git_sha||'Unknown revision')),
      node('p',c.touched_files.join(', ')+' · '+Object.entries(c.conditions).map(([k,v])=>k+'='+v).join(', ')),
      node('blockquote',e.kind+' · '+e.quote+' · '+e.session.slice(0,8)+':'+e.turn),
      driveForm(p.name,draft.key,draft))
    }
    shown+=10;if(shown<p.drafts.length)list.append(more)
   }
   list.ontoggle=()=>{if(list.open&&!shown)fill()};more.onclick=fill;
   return list
}
function renderMemory(){
 const box=$('memoryList');
 box.replaceChildren();
 $('savedMemory').hidden=false;
 for(const p of projects.filter(p=>p.preview_recall)){
  const group=node('div','','memoryGroup');
  const head=node('div','','turnHeading');
  const preview=node('button','Preview agent memory');
  preview.onclick=()=>openRecall(p);
  head.append(node('strong',p.name),preview);
  group.append(head);
  if(p.drafts?.length)group.append(attemptList(p));
  const topics=node('details',''),summary=node('summary','Saved topics');
  topics.append(summary);
  topics.ontoggle=async()=>{
   if(!topics.open||topics.children.length>1)return;
   const info=node('p','Loading…');topics.append(info);
   try{
    const data=await approvedPost('list',{scope:p.name});
    const names=[...new Set([...data.topics,...Object.keys(data.paused||{})])];
    info.textContent=names.join(' · ')||'No saved topics yet.';
    const review=node('button','Review conversations and topics');
    review.onclick=()=>{openHistory({...p,local_history:p.local_history||{sessions:0,messages:0}});$('approvedPanel').open=true};
    topics.append(review)
   }catch{info.textContent='Topics unavailable.'}
  };
  group.append(topics);
  box.append(group)
 }
 if(!box.children.length)box.textContent='Run tape init in a project to enable agent memory for that folder. You can already browse all imported chats in Conversations.'
}
function renderProjects(){
 $('allMessages').hidden=!projects.some(p=>p.local_history);
 const term=$('projectSearch').value.trim().toLowerCase(), host=$('host').value;
 const rows=projects.filter(p=>(!host||host===p.machine)&&p.name.toLowerCase().includes(term));
 rows.sort((a,b)=>b.reports-a.reports||a.name.localeCompare(b.name));
 $('inventory').textContent=rows.length+' folders · '+rows.filter(p=>p.recent.length).length+' with commits · '+rows.filter(p=>p.reports).length+' with reports';
 const box=$('folders');
 box.replaceChildren();
 for(const p of rows){
  const row=node('details','','folder'),header=node('summary','');
  header.append(node('strong',p.name),node('span',p.machine),node('span',count(p.reports,'report')));
  if(p.local_history)header.append(node('span',count(p.local_history.sessions,'local session')));
  if(p.drafts?.length)header.append(node('span',count(p.drafts.length,'private draft')));
  row.append(header);
  if(p.drafts?.length){
   row.append(attemptList(p))
  }
  if(p.preview_recall){
   const preview=node('button','Preview agent memory');
   preview.onclick=()=>openRecall(p);
   row.append(preview)
  }
  if(p.camera_watch){
   const review=node('button','Review recordings');
   review.onclick=()=>openCamera(p);
   row.append(review)
  }
  if(p.local_history){
   const history=node('button','Review conversation');
   history.onclick=()=>openHistory(p);
   row.append(history)
   if(p.local_history.review){
    const cues=node('button','Review '+count(p.local_history.review,'cue'));
    cues.onclick=()=>{openHistory(p);$('reviewOnly').checked=true;searchHistory(0)};
    row.append(cues)
   }
  }
  if(!p.recent.length)row.append(node('p',p.available?'No readable commits':'Folder unavailable'));
  for(const [t,id] of p.recent)row.append(node('p',new Date(t*1000).toLocaleString()+' · '+id));
  if(p.reports){
   const open=node('button','Open reports');
   open.onclick=()=>{active='';$('scope').value=p.scope;$('status').value='';$('search').value='';tab(false)};
   row.append(open)
  }
  box.append(row)
 }
}
$('projectSearch').oninput=$('host').onchange=renderProjects;
$('catalog').onclick=()=>{
 leaveLibrary();
 $('home').hidden=$('overlap').hidden=true;$('projects').hidden=false;
 for(const id of ['timeline','worm','catalog'])$(id).setAttribute('aria-pressed',String(id==='catalog'));
 $('projectSearch').focus()
};
async function refresh(){
 if(busy)return;
 busy=true;$('refresh').disabled=true;
 try{
  const data=await fetchData('/api');
  $('machines').hidden=!data.machines;
  $('machines').textContent=Object.entries(data.machines||{}).map(([name,status])=>{
   const t=status.updated;
   if(!t)return name+' · capture time unknown';
   const age=Math.max(0,Math.round(Date.now()/1000-t));
   return name+' · '+(status.errors?status.errors+' capture errors · ':'')+(age>180?'stale · ':'')+new Date(t*1000).toLocaleString();
  }).join('   /   ');
  const host=$('host').value, hosts=Object.keys(data.machines||{});
  $('host').replaceChildren(new Option('All machines',''),...hosts.map(h=>new Option(h,h)));
  if(hosts.includes(host))$('host').value=host;
  const changed=JSON.stringify(projects)!==JSON.stringify(data.projects||[]);
  projects=data.projects||[];
  if(data.library&&(changed||$('savedMemory').hidden))renderMemory();
  $('catalog').hidden=!projects.length;
  $('catalog').textContent='Projects ('+projects.length+')';
  renderProjects();
  pins=data.pins;
  $('access').textContent=pins?'Private saving enabled':projects.some(p=>p.local_history)?'Agent access by approval':'Read-only local view';
  $('review').hidden=!data.review;worm=data.worm;events=data.events;agents=[...new Set(events.map(agent))].sort();
  if(!agents.includes(active))active='';
  if(!data.library)$('mode').textContent=data.demo?'DEMO':'LOCAL';
  const scopes=[...new Set(events.map(e=>e.scope))];
  const old=$('scope').value;
  $('scope').replaceChildren(new Option('All scopes',''),...scopes.map(s=>new Option(s,s)));
  if(scopes.includes(old))$('scope').value=old;
  $('summary').textContent=[count(agents.length,'agent'),count(scopes.length,'scope'),count(events.length,'observation')].join(' · ');
  $('error').hidden=!data.missing.length;$('error').textContent='No observations yet for '+data.missing.join(', ');
  $('fresh').textContent='Checked '+new Date().toLocaleTimeString();
  if(data.library){
   $('error').hidden=true;
   $('worm').hidden=!data.worm;
   $('access').textContent=data.full_history?'Private archive · Common secrets masked':'Full history off · tape init --full-history to enable';
   $('mode').textContent=data.team?'TEAM':'PERSONAL';
   $('driveTab').hidden=false;$('signedReleases').hidden=!data.team;
   $('conversations').hidden=!data.full_history;
   if(data.incoming&&!libraryStarted){
    libraryStarted=true;privateTab(true);
    const scopes=await loadCarts();
    if(scopes?.length)reviewCart(data.incoming,scopes);
    await liveOverview()
   }else if(data.full_history&&!libraryStarted){
    libraryStarted=true;
    await showLibrary(false);
   }
  }
  tracks();list()
 }catch(err){$('error').hidden=false;$('error').textContent=err.message;$('fresh').textContent='Refresh failed'}
 finally{busy=false;$('refresh').disabled=false}
}
async function scan(){
 const panel=$('matches');panel.replaceChildren();
 if(!worm){panel.append(node('div','Connect a checkout and a trusted snapshot with tape advanced deck --worm REPO OWNER/PROJECT ARCHIVE. Build the archive using tape github sync --worm.','card'));return}
 panel.textContent='Checking staged changes…';
 try{
  const r=await fetchData('/worm');
  panel.textContent=r.project+' · '+count(r.staged_files,'eligible staged file')+' · '+r.indexed+' of '+r.open+' open PRs indexed';
  if(!r.matches.length)panel.append(node('div',r.indexed?'No identical file changes found in indexed PRs.':'No indexed PRs to compare.','card'));
  if(r.matches.length)panel.append(node('p','Shared file changes can come from a common commit. Check the scope of each PR before assuming duplicate work.'));
  for(const hit of r.matches){
    const card=node('div','','card');
    const coverage=hit.matching_files+' of '+r.staged_files+' eligible staged changes match · '+hit.matching_files+' of '+hit.pr_files+' eligible PR changes';
    card.append(node('b',hit.url),node('p',coverage),node('p',(hit.draft?'Draft · ':'')+(hit.stale?'Stale snapshot · ':'')+hit.snapshot),node('code','Head '+hit.head));panel.append(card)
  }
 }catch(err){panel.textContent=err.message}
}
function tab(w){
 leaveLibrary();
 $('projects').hidden=true;$('catalog').setAttribute('aria-pressed','false');
 $('home').hidden=w;$('overlap').hidden=!w;
 $('timeline').setAttribute('aria-pressed',String(!w));$('worm').setAttribute('aria-pressed',String(w));
 if(w)scan();else refresh()
}
$('timeline').onclick=()=>tab(false);$('worm').onclick=()=>tab(true);
$('refresh').onclick=async()=>{
 if(!$('library').hidden){await showLibrary(true);return}
 if(!$('teamHome').hidden){await showTeam();return}
 if(!$('overlap').hidden){await scan();return}
 await refresh()
};
$('reset').onclick=()=>{active='';tracks();list()};
for(const key of ['scope','search','status'])$(key).oninput=()=>{
 if(key==='status'&&(!$('notice').hidden||$('status').value==='Review'))$('search').value='';
 limit=50;list()
};
$('more').onclick=()=>{limit+=50;list()};
window.onresize=()=>{if(!$('home').hidden)tracks()};
let libraryStarted=false,libraryRevision=0,threadRevision=0,sessionOffset=0,currentHit=null;
const providerName=a=>({'claude':'Claude Code',codex:'Codex',opencode:'OpenCode',hermes:'Hermes',antigravity:'Antigravity CLI','antigravity-app':'Antigravity','antigravity-ide':'Antigravity IDE'})[a]||a;
const libraryPost=(action,args={})=>fetchData('/library',{method:'POST',body:JSON.stringify({action,...args})});
const libraryDate=t=>t==null?'Undated':new Date(typeof t==='number'?t*1000:t).toLocaleString(undefined,{month:'short',day:'numeric',year:'numeric',hour:'2-digit',minute:'2-digit'});
function leaveLibrary(){
 libraryRevision++;threadRevision++;
 $('library').hidden=$('teamHome').hidden=true;
 for(const id of ['conversations','driveTab'])$(id).setAttribute('aria-pressed','false')
}
function privateTab(team){
 leaveLibrary();
 for(const id of ['timeline','catalog','worm'])$(id).setAttribute('aria-pressed','false');
 $('projects').hidden=$('home').hidden=$('overlap').hidden=true;
 $(team?'teamHome':'library').hidden=false;
 $(team?'driveTab':'conversations').setAttribute('aria-pressed','true')
}
function options(id,heading,values){
 const el=$(id),last=el.value;
 el.replaceChildren(new Option(heading,''),...values.map(([key,text])=>new Option(text,key)));
 if(values.some(([key])=>key===last))el.value=last
}
async function showLibrary(rescan){
 privateTab(false);
 const version=libraryRevision;
 $('libraryStatus').textContent=rescan?'Checking local histories…':'Opening private history…';
 try{
  const info=await libraryPost(rescan?'refresh':'overview');
  if(version!==libraryRevision)return;
  const team=info.mode==='team';
  $('driveTab').hidden=false;$('signedReleases').hidden=!team;
  $('mode').textContent=team?'TEAM':'PERSONAL';
  const n=info.agents.reduce((s,x)=>s+x.sessions,0);
  const turns=info.agents.reduce((s,x)=>s+x.turns,0);
  $('librarySummary').textContent=[count(n,'conversation'),count(info.agents.length,'agent'),turns.toLocaleString()+' turns'].join(' · ');
  options('libraryMachine','All machines',(info.machines||[]).map(m=>[m,m]));
  $('libraryMachine').hidden=info.machines?.length<2;
  options('libraryAgent','All agents',info.agents.map(a=>[a.name,providerName(a.name)+' · '+a.sessions]));
  options('exportProject','Choose a project',info.projects.filter(p=>p.exportable).map(p=>[p.id,p.name]));
  options('libraryProject','All projects',info.projects.map(p=>[p.id,p.name]));
  await showSessions(0);
 }catch{if(version===libraryRevision)$('libraryStatus').textContent='Could not open the private archive. Check the scan results in your terminal.'}
}
async function showSessions(offset){
 const v=++libraryRevision;
 threadRevision++;sessionOffset=offset;
 $('libraryGrid').classList.remove('reading');
 const rows=$('libraryRows'),query=$('libraryQuery').value.trim();
 $('libraryStatus').textContent='Finding conversations…';
 try{
  const data=await libraryPost('sessions',{machine:$('libraryMachine').value,agent:$('libraryAgent').value,folder:$('libraryProject').value,query,offset});
  if(v!==libraryRevision)return;
  rows.replaceChildren();currentHit=null;
  $('libraryStatus').textContent='';
  $('libraryGrid').hidden=!data.items.length;
  if(!data.items.length){
   $('libraryStatus').textContent=query||$('libraryAgent').value||$('libraryProject').value?'No conversations match. Try a shorter phrase or clear the filters.':'No conversations yet. Start a session in a supported agent, then click Refresh.';
   return
  }
  for(const item of data.items){
   const b=node('button','','sessionLink');
   const line=node('span','','sessionMeta');
   line.append(node('strong',providerName(item.agent)),node('span',item.project.name));
   b.append(line,node('span',item.title||'No text preview','sessionTitle'),node('small',libraryDate(item.time)+' · '+item.count+(query?' matched':' turns')));
   b.onclick=()=>openSession(item,b,true);
   const row=node('div','','pickRow'),pick=node('input');
   pick.type='checkbox';pick.disabled=!!item.remote;pick.title=item.remote?'Export on the source computer':'';pick.checked=picked.has(item.conversation);
   pick.setAttribute('aria-label','Select '+item.project.name+' conversation from '+libraryDate(item.time));
   pick.onchange=()=>{
    if(pick.checked)picked.set(item.conversation,item);else picked.delete(item.conversation);
    selectionLabel()
   };
   row.append(pick,b);rows.append(row)
  }
  $('libraryPrev').disabled=!offset;$('libraryNext').disabled=!data.more;
  $('libraryPaging').hidden=!offset&&!data.more;
  rows.scrollTop=0;
  await openSession(data.items[0],rows.querySelector('.sessionLink'),false)
 }catch{if(v===libraryRevision)$('libraryStatus').textContent='Could not read conversations. Refresh to retry.'}
}
async function openSession(item,button,reading){
 currentHit=item;
 for(const b of $('libraryRows').querySelectorAll('.sessionLink'))b.setAttribute('aria-pressed',String(b===button));
 $('libraryGrid').classList.toggle('reading',reading);
 $('libraryName').textContent=providerName(item.agent)+'  /  '+item.project.name;
 await showThread(item.page,'around')
}
function turnCard(row,highlight){
 const card=node('div','','turn'+(highlight?' marked':''));
 const author=({user:'You',assistant:providerName(row.agent),tool_call:'Tool call',tool_result:'Tool result',tool:'Tool result'})[row.role]||title({subject:row.role});
 const heading=node('div','','turnHeading');
 heading.append(node('strong',author),node('small',libraryDate(row.timestamp)+' · Turn '+row.turn_index));
 const body=node('div','', 'turnText');
 const text=node('span',row.text||'No text content');
 body.append(text);
 if(row.next_offset!=null){
  const more=node('button','Read more');
  more.onclick=async()=>{
   more.disabled=true;
   try{
    const next=await libraryPost('more',{machine:currentHit.machine,page:row.page_id,offset:row.next_offset});
    text.append(document.createTextNode(next.text));row.next_offset=next.next_offset;
    if(row.next_offset==null)more.remove()
   }catch{more.textContent='Retry'}finally{more.disabled=false}
  };
  body.append(more)
 }
 if(['user','assistant'].includes(row.role)){
  card.append(heading,body)
 }else{
  const details=node('details',''),summary=node('summary','');
  summary.append(heading);details.open=highlight;details.append(summary,body);card.append(details)
 }
 return card
}
async function showThread(page,direction){
 const v=++threadRevision,box=$('libraryThread');
 box.textContent='Opening conversation…';
 try{
  const data=await libraryPost('conversation',{machine:currentHit.machine,page,direction});
  if(v!==threadRevision)return;
  box.replaceChildren();
  const items=data.items;
  if(data.older){
   const prev=node('button','↑ Earlier turns');prev.onclick=()=>showThread(items[0].page_id,'older');box.append(prev)
  }
  for(const r of items)box.append(turnCard(r,r.page_id===currentHit.page));
  if(data.newer){
   const more=node('button','Later turns ↓');more.onclick=()=>showThread(items.at(-1).page_id,'newer');box.append(more)
  }
  $('libraryLast').disabled=!data.newer;
  box.scrollTop=direction==='latest'?box.scrollHeight:0;
  if(direction==='around'&&data.older){
   const hit=box.querySelector('.marked');
   if(hit)box.scrollTop=hit.getBoundingClientRect().top-box.getBoundingClientRect().top-36
  }
 }catch{if(v===threadRevision)box.textContent='This conversation changed. Refresh to load it again.'}
}
$('libraryBack').onclick=()=>$('libraryGrid').classList.remove('reading');
$('libraryFilters').onsubmit=e=>{e.preventDefault();showSessions(0)};
$('libraryMachine').onchange=()=>{$('libraryProject').value='';showSessions(0)};
$('libraryAgent').onchange=$('libraryProject').onchange=()=>showSessions(0);
$('libraryQuery').onsearch=()=>{if(!$('libraryQuery').value)showSessions(0)};
$('libraryPrev').onclick=()=>showSessions(sessionOffset-20);
$('libraryNext').onclick=()=>showSessions(sessionOffset+20);
$('libraryLast').onclick=()=>showThread(currentHit.page,'latest');
$('conversations').onclick=()=>showLibrary(false);
$('driveTab').onclick=()=>showTeam();
async function showTeam(){
 privateTab(true);
 loadCarts();
 await liveOverview();
 if($('signedReleases').hidden)return;
 const box=$('teamViews');
 const summary=$('teamSummary');
 box.textContent='Checking verified projects…';
 if(summary)summary.textContent='';
 try{
  const data=await fetchData('/team',{method:'POST',body:'{}'});
  box.replaceChildren();
  const verifiedCount=data.projects.filter(r=>r.status==='verified').length;
  const totalFindings=data.projects.reduce((s,r)=>s+(r.findings?r.findings.length:0),0);
  if(summary)summary.textContent=[count(data.projects.length,'project'),count(verifiedCount,'verified'),count(totalFindings,'finding')].join(' · ');
  if(!data.projects.length)box.textContent='Run tape init inside your team checkout to connect a project.';
  for(const r of data.projects){
   const card=node('div','','driveCard');
   const head=node('div','','driveCardHead');
   const badgeLabel=r.status==='verified'?'● VERIFIED':(r.status==='detected'?'◐ MANIFEST DETECTED':(r.status==='local'?'○ LOCAL ONLY':'! CHECK RELEASE'));
   head.append(node('strong',r.scope),node('span',badgeLabel,'driveStatus '+(r.status||'local')));
   const body=node('div','','driveCardBody');
   card.append(head,body);box.append(card);
   if(r.status==='verified'){
    const list=node('div','','driveFindings');
    for(const f of r.findings){
     const item=node('div','','driveFinding');
     item.append(node('b',f.subject+' / '+f.field),node('p',String(f.value)));
     list.append(item);
    }
    body.append(node('p','Verified · '+count(r.findings.length,'finding')),list)
   }else if(r.status==='detected'){
    const form=node('form','','trustForm'),status=node('p','');
    form.append(node('p','Team manifest found. Get these values directly from your team. Connecting verifies the signature, downloads the findings and enables automatic updates for this project.'));
    for(const [name,label] of [['audience','Team audience'],['minimum','Minimum revision'],['publisher','Ed25519 public key (64 hex characters)']]){
     const input=node('input','');input.name=name;input.required=true;input.placeholder=label;input.setAttribute('aria-label',label);
     if(name==='minimum'){input.type='number';input.min='1'}
     form.append(input)
    }
    const submit=node('button','Verify and connect');form.append(submit,status);
    form.onsubmit=async e=>{
     e.preventDefault();submit.disabled=true;
     const args=Object.fromEntries(new FormData(form));args.scope=r.scope;args.minimum=Number(args.minimum);
     try{await fetchData('/team',{method:'POST',body:JSON.stringify(args)});await showTeam()}
     catch{status.textContent='Could not verify this release. Check the team details, network and TAPE team installation.';submit.disabled=false}
    };
    body.append(form)
   }else body.append(node('p',r.status==='local'?'No team release yet. Prepare a finding from a private attempt or conversation in Projects.':'Verification unavailable. Check your team release and connection.'));
   const foot=node('div','','driveCardFoot');
   foot.append(node('span',r.status==='verified'?'Ed25519 signature checked':'Private scope · local until approved'));
   const review=node('button','Review project');review.onclick=()=>{$('catalog').click();$('projectSearch').value=r.scope;$('host').value='';renderProjects();const row=[...$('folders').children].find(x=>x.querySelector('strong').textContent===r.scope);if(row)row.open=true};
   foot.append(review);
   card.append(foot)
  }
 }catch{box.textContent='Team projects unavailable.'}
}

refresh();
setInterval(()=>{if(!document.hidden&&!$('home').hidden&&!$('detail').open)refresh()},15000);

let pinVersion=0;
function resetPin(){
 pinVersion++;
 $('pinPanel').hidden=true;
 $('topic').value='';
 $('pinStatus').textContent='';
 $('clearPin').checked=false;
 $('pin').onclick=null;
}
function showPin(event){
 $('pinPanel').hidden=false;
 $('kind').value=event.subject.split('.')[1];
 if(!$('kind').value)$('kind').value='trial';
 let approval;
 function reset(){
  pinVersion++;
  approval=null;
  $('pinStatus').textContent='';
  $('pin').textContent='Preview';
  $('pin').disabled=false;
 }
 for(const field of ['topic','clearPin','kind'])$(field).oninput=reset;
 reset();
 $('pin').onclick=async()=>{
  const version=++pinVersion;
  $('pin').disabled=true;
  const request={scope:event.scope,key:event.id,kind:$('kind').value,topic:$('topic').value.trim(),clear:$('clearPin').checked};
  if(approval)request.approval=approval;
  try{
   const data=await fetchData(approval?'/pin':'/pin-preview',{method:'POST',body:JSON.stringify(request)});
   if(version!==pinVersion)return;
   if(!approval){
    approval=data.approval;
    const action=data.clear?'Record a withdrawal. Existing history stays available.':'Save the exact quote above with its source.';
    $('pinStatus').textContent=action+' Scope '+data.scope+' · '+data.question;
    $('pin').textContent=data.clear?'Confirm withdrawal':'Confirm private save';
    $('pin').disabled=false;
   }else{
    const result=data.current?'Available for recall.':request.clear?'Withdrawal recorded at source time.':'Stored in history. This lookup has no matching current answer from this quote.';
    $('pinStatus').textContent=(data.added?'Saved. ':'Already saved. ')+result;
    $('pin').textContent='Done';
   }
  }catch{
   if(version!==pinVersion)return;
   reset();
   $('pinStatus').textContent='Could not confirm. Check the source, use a short specific topic and refresh before retrying.';
  }
 };
}

let historyProject, historyVersion=0, historyQuery='';
function rankingMode(){
 const mode=$('historyRanking').value,ranked=mode!=='literal';
 $('precedingSearchLabel').hidden=$('replySearchLabel').hidden=!['turn','cues'].includes(mode);
 $('precedingSearch').checked=$('replySearch').checked=false;
 $('rankNotice').hidden=!ranked;
 $('rankNotice').textContent='Matches any search word in your visible messages. Check the dates and sources. '+(mode==='pair'?'A later, similarly ranked message can appear second. It may be unrelated.':'');
 $('historyTerm').placeholder=ranked?'Ask about earlier conversations':'Phrase, device, finding or SDK hash';
 $('historyTerm').maxLength=ranked?1200:128;
 if(mode==='cues'){
  $('includeReplies').checked=true;
  $('rankNotice').textContent='Searches possible review cues with up to three earlier messages from you in the same conversation within 15 minutes. Nearby words may be unrelated. Context alone adds no quotes to the approval preview.'
 }
 $('recordingOnly').disabled=!!$('historyThrough').value.trim()||['before_commit','before_listing','after_folder','after_labels'].includes(mode);
 if(mode==='after_labels'){
  $('includeReplies').checked=true;
  $('recordingOnly').checked=$('citedOnly').checked=false;
  $('historyTerm').placeholder='Two or more known project labels';
  $('rankNotice').textContent='Searches for at least two known labels in the same terminal command and result pair, up to five minutes before your message. Uses the current label list even for dated searches. Other devices may appear. This cannot identify what you tested.'
 }
 $('citedOnly').disabled=mode==='after_labels'||!!$('historyThrough').value.trim();
 if(mode==='after_folder'){
  $('includeReplies').checked=true;
  $('recordingOnly').checked=false;
  $('historyTerm').placeholder='Reviewed finding ID or experiment question';
  $('rankNotice').textContent='Looks for reviewed folders in paired shell activity on this Mac. Shows up to three later user messages within 24 hours. Check the time gap. Folder mentions cannot establish which experiment a message describes.'
 }
 if(mode==='before_listing'){
  $('includeReplies').checked=true;
  $('recordingOnly').checked=false;
  $('historyTerm').placeholder='Optional first listed revision (7+ hex digits)';
  $('rankNotice').textContent='Search the five minutes before short Git history listings. Leave blank to discover the first revision in each listing. The first entry may be from another branch or project. It does not verify a checkout or test.'
 }
 if(mode==='before_commit'){
  $('includeReplies').checked=true;
  $('recordingOnly').checked=false;
  $('historyTerm').placeholder='Optional commit prefix (7+ hex digits)';
  $('rankNotice').textContent='Leave blank to discover reports, with possible feedback and images first. Each report can match up to five messages from the preceding five minutes. A prefix can match several revisions.'
 }
 if(mode==='linked')$('rankNotice').textContent='Original messages cited by matching findings appear first. Other results match individual words and may be unrelated.';
 $('prioritizeFeedback').disabled=ranked;
 if(ranked)$('prioritizeFeedback').checked=false
}
function historyCutoff(value){
 $('historyThrough').value=value;
 const dated=!!value.trim();
 $('historyTimeNote').hidden=!dated;
 for(const id of ['citedOnly','recordingOnly']){
  if(dated)$(id).checked=false;
  $(id).disabled=dated||$('historyRanking').value==='after_labels'||(id==='recordingOnly'&&['before_commit','before_listing','after_folder','after_labels'].includes($('historyRanking').value))
 }
}
function openHistory(p){
 historyCutoff('');
 $('historyRanking').value='literal';
 rankingMode();
 historyProject=p;
 $('outcomeFilter').value='';
 $('prioritizeFeedback').checked=false;
 $('reviewOnly').checked=false;
 $('citedOnly').checked=false;
 $('visualOnly').checked=false;
 $('recordingOnly').checked=false;
 $('recordingOption').hidden=!p.camera_watch;
 $('includeReplies').checked=true;
 $('replyExcerpts').checked=false;
 $('historyName').textContent=p.scope;
 $('coverage').textContent=[count(p.local_history.sessions,'session'),count(p.local_history.messages,'user message'),count(p.reports,'test or build report')].join(' · ');
 $('historyBox').showModal();
 $('historyTerm').focus();
}
$('historyClose').onclick=()=>$('historyBox').close();
$('historyBox').onclose=()=>{
 historyVersion++;
 historyProject=null;
 historyCutoff('');
 $('approvedPanel').open=false;
 $('approvedTopics').replaceChildren();
 historyQuery=$('historyTerm').value=$('historyStats').textContent='';
 $('historyHits').replaceChildren();
 $('historyMore').hidden=true;
};
function sourcePosition(source){
 return (source.agent==='opencode'?'Message ':'Line ')+(source.turn+1)
}
function throughMessage(scope,hit){
 const panel=node('details','','throughMessage');
 panel.append(node('summary','Conversation through this message'));
 const body=node('div');
 panel.append(body);
 let version=0;
 panel.ontoggle=async()=>{
  const v=++version;
  body.replaceChildren();
  if(!panel.open)return;
  body.textContent='Rechecking the original message…';
  try{
   const args={scope,session:hit.source.session,key:hit.review_key};
   const data=await fetchData('/local-through',{method:'POST',body:JSON.stringify(args)});
   if(v!==version||!panel.open||!panel.isConnected)return;
   body.replaceChildren(node('p','Up to 20 visible messages ending here. Tool calls and hidden text are omitted. Assistant replies are unverified.'));
   for(const r of data.rows){
    body.append(node('b',(r.speaker==='user'?'You':'Assistant')+' · '+sourcePosition(r.source)+' · '+date(r).toLocaleString()),node('blockquote',r.quote))
   }
  }catch{
   if(v===version&&panel.open)body.textContent='The original message is unavailable or changed. Search again.'
  }
 };
 return panel
}
function imagePreviews(scope,hit){
 const panel=node('div','','localFrames');
 for(const [i,ref] of hit.previews.entries()){
  const cell=node('div',''), label=(ref.attached?'Attachment ':'Image ')+(i+1)+' · Line '+ref.line;
  const button=node('button','View '+label),status=node('span','');
  button.type='button';
  button.onclick=async()=>{
   const old=cell.querySelector('canvas');
   if(old){old.remove();button.textContent='View '+label;return}
   status.textContent='Opening local session…';button.disabled=true;
   try{
    const args={scope,session:hit.source.session,key:hit.review_key,image:ref.id};
    const res=await fetch('/local-preview',{method:'POST',headers:{Authorization:'Bearer '+token},body:JSON.stringify(args),cache:'no-store'});
    if(!res.ok)throw new Error();
    const img=await createImageBitmap(await res.blob());
    try{
     if(!cell.isConnected||!cell.closest('details').open)return;
     const frame=node('canvas','');
     frame.width=img.width;frame.height=img.height;
     frame.setAttribute('aria-label',label);
     frame.getContext('2d').drawImage(img,0,0);
     cell.append(frame);button.textContent='Hide '+label;
    }finally{img.close();status.textContent=''}
   }catch{status.textContent='Image unavailable. Check the original session or search again.'}
   finally{button.disabled=false}
  };
  cell.append(button,status);panel.append(cell);
 }
 return panel
}
async function searchHistory(offset,selected=null){
 const version=++historyVersion, box=$('historyHits');
 if(!offset){box.replaceChildren();historyQuery=$('historyTerm').value}
 if(!['literal','before_commit','before_listing'].includes($('historyRanking').value)&&!historyQuery.trim()){
  $('historyStats').textContent='Enter a question or search terms.';$('historyMore').hidden=true;return
 }
 if(historyQuery.length>$('historyTerm').maxLength){
  $('historyStats').textContent='Shorten the phrase or choose a ranked search.';$('historyMore').hidden=true;return
 }
 $('historyStats').textContent='Checking original logs…';
 $('historyMore').hidden=true;
 try{
  const mode=$('historyRanking').value;
  const as_of=$('historyThrough').value.trim();
  if(as_of&&['before_commit','before_listing','after_folder'].includes(mode)){
   $('historyStats').textContent='Clear the date or choose a message search mode.';return
  }
  if(['before_commit','before_listing'].includes(mode)&&historyQuery.trim()&&new Set(historyQuery.toLowerCase().match(/\b[0-9a-f]{7,64}\b/g)||[]).size!==1){
   $('historyStats').textContent='Enter one commit hash or prefix with at least seven hex digits.';return
  }
  const before=$('precedingSearch').checked,after=$('replySearch').checked;
  const direction=before?(after?'adjacent':'preceding'):'reply';
  const ranking=before||after?(mode==='cues'?'cue_':'')+direction:mode;
  const request=selected?{scope:historyProject.name,key:selected.review_key,session:selected.source.session}:{scope:historyProject.name,query:historyQuery,as_of,ranking,prioritize:$('prioritizeFeedback').checked,excerpts:$('replyExcerpts').checked,dialogue:$('includeReplies').checked,review:$('reviewOnly').checked,cited:$('citedOnly').checked,visual:$('visualOnly').checked,recordings:$('recordingOnly').checked,outcome:$('outcomeFilter').value,offset};
  const data=await fetchData('/local-history',{method:'POST',body:JSON.stringify(request)});
  if(version!==historyVersion)return;
  if(data.as_of){
   historyCutoff(data.as_of);
   historyQuery=$('historyTerm').value=data.query
  }
  if(!selected)$('historyStats').textContent=[data.total+(data.total===1?' match':' matches'),data.hidden+' filtered for privacy or length',data.unavailable+' sessions unavailable'].join(' · ');
  if(selected){
   if(data.total!==1||data.rows[0]?.review_key!==selected.review_key)throw new Error();
   $('historyStats').textContent='Selected message and current context. Only explicitly approved text and references can be shared.'+(data.recordings_unavailable?' Local recording history unavailable.':'')
  }
  if(data.as_of)$('historyStats').textContent+=' · Source cutoff '+data.as_of;
  if(mode==='after_folder'&&!data.total)$('historyStats').textContent+=' · Requires a reviewed finding, local media configuration and a matching folder mention.';
  if($('citedOnly').checked&&!data.has_archive)$('historyStats').textContent='No readable reviewed archive for this project on this Mac.';
  for(const hit of data.rows){
   const item=node('details','','folder');
   const citation=hit.source.agent+' · '+date(hit).toLocaleString()+' · '+sourcePosition(hit.source);
   item.append(node('summary',(hit.via_finding?'Cited source · ':'')+(hit.reply_only?'Agent reply matched · ':'')+(hit.speaker==='user'?'You':'Assistant')+' · '+citation+(hit.opposite_statements?' · Possible correction':'')+(hit.images?' · '+count(hit.images,'attachment'):'')+(hit.image_context?' · '+count(hit.image_context.count,'tool image'):'')+(hit.label?' · Possible '+hit.label:'')+(hit.cited_by?' · Cited by '+count(hit.cited_by.length,'finding'):hit.artifact_context?' · Nearby artifact':'')));
   if(hit.after_labels){
    const l=hit.after_labels;
    item.append(node('b',l.matched.join(' · ')+' ('+l.matched.length+' of '+l.requested+' recognized search labels)'),node('p','Paired terminal activity ending at line '+l.line+' mentioned these labels '+l.seconds+'s earlier. '+(l.other_labels?'Also mentioned '+count(l.other_labels,'other project label')+'. ':'')+'Your message may concern something else.'))
   }
   if(hit.after_folder){
    const event=hit.after_folder;
    const gap=event.seconds<60?event.seconds+'s':event.seconds<3600?Math.floor(event.seconds/60)+'m':Math.floor(event.seconds/3600)+'h '+Math.floor(event.seconds%3600/60)+'m';
    item.append(node('b','Message '+event.position+' · '+gap+' after terminal pair ending at line '+event.line),node('p','Folder mention for '+event.id+'. Timing alone cannot identify a test or outcome.'))
   }
   if(hit.before_listing){
    const event=hit.before_listing;
    item.append(node('b',event.seconds+'s before terminal line '+event.line+' listed '+event.reported+' first of '+event.listed),node('p','History listing only. Checkout, repository and tested build are unknown.'))
   }
   if(hit.before_commit){
    const event=hit.before_commit;
    item.append(node('b',event.seconds+'s before terminal line '+event.line+' reported '+event.reported),node('p','The report may concern another repository. It cannot identify a tested build.'))
   }
   if(hit.reply_only)item.append(node('p','Only nearby agent wording matched your search. Check what you actually said before saving.'));
   if(hit.via_finding)item.append(node('p','Found through '+hit.via_finding.join(' · ')+' · Original message verified against the saved source hash.'));
   if(hit.prior_user?.length){
    const prior=node('details','','reviewContext');
    prior.append(node('summary','Earlier search context · '+count(hit.prior_user.length,'message')));
    for(const r of hit.prior_user)prior.append(node('b','You · '+sourcePosition(r.source)+' · '+date(r).toLocaleString()),node('blockquote',r.quote));
    item.append(prior)
   }
   if(hit.recording_leads){
    item.append(node('b',count(hit.recording_leads.length,'nearby recording')),node('p','A tool mentioned these paths near the file write. Your next message may concern something else. No device or revision verified.'));
    if(hit.recording_conflicts)item.append(node('strong','Different '+hit.recording_conflicts.join(' and ')+' labels in your message and at least one serial log. Check for a comparison across devices.'));
    for(const lead of hit.recording_leads){
     const labels=Object.values(lead.serial_mentions).flat().join(' · ')||'None recognized';
     item.append(node('p',lead.name+' · Recording turn '+lead.turn+' · Tool line '+lead.line+' · '+lead.seconds+'s before your message · Serial mentions · '+labels))
    }
   }
   if(hit.review_reasons)item.append(node('p','Selected for review · '+hit.review_reasons.join(' · ')+'. Check the source before drawing conclusions.'));
   if(hit.outcome_cues)item.append(node('p','Wording only · '+Object.entries(hit.outcome_cues).map(([kind,term])=>kind+' “'+term+'”').join(' · ')));
   for(const r of [hit,...(hit.neighbors||[])].sort((a,b)=>a.source.turn-b.source.turn)){
    item.append(node('b',(r.speaker==='user'?'You':'Assistant')+' · '+sourcePosition(r.source)+(r.excerpt_line?' · Excerpt from reply line '+r.excerpt_line+' · Other text omitted':'')+(r===hit?(hit.reply_only?' · Your message':hit.prior_user?.length?' · Selected cue':' · Match'):[hit.preceding_turn,hit.reply_turn].includes(r.source.turn)?' · Included in search':'')+(r.images?' · '+count(r.images,'attached image'):'')),node('blockquote',r.quote))
   }
   for(const other of hit.opposite_statements||[]){
    const when=other.source.turn>hit.source.turn?'Later':'Earlier';
    item.append(node('b',when+' statement with opposite wording · You · '+sourcePosition(other.source)),node('blockquote',other.quote))
   }
   const images=hit.image_context;
   if(images)item.append(node('p',count(images.count,'tool image')+' · '+images.distinct+' distinct encoded payloads · last returned '+images.seconds+'s earlier · '+(images.outputs>images.lines.length?'latest ':'')+'source lines '+images.lines.join(', ')+'. These images may be unrelated to the message.'));
   if(hit.previews?.length&&hit.review_key){
    item.append(node('p','Local previews may contain private information. Up to 12 attachments and 12 recent tool images. Only the text is eligible for approval.'));
    const panel=imagePreviews(historyProject.name,hit);
    item.append(panel);
    item.addEventListener('toggle',()=>{if(!item.open)panel.replaceChildren(...imagePreviews(historyProject.name,hit).children)});
   }
   if(hit.mentions)item.append(node('p','Matched labels in this message · '+Object.values(hit.mentions).flat().join(' · ')));
   const activity=hit.artifact_context;
   if(activity){
    const sdk=activity.sdk_commit?'SDK '+activity.sdk_commit.slice(0,12)+' ('+activity.sdk_link+')':'SDK unknown';
    item.append(node('p','Tool output · Line '+activity.line+' mentioned an artifact from '+activity.id+' ('+activity.source+') '+activity.seconds+'s earlier.'),node('p','Artifact record · '+[activity.device,activity.controller,sdk].join(' · ')+'. Timing alone cannot establish what was tested.'))
   }
   const prior=hit.previous_citation;
   if(prior&&!hit.cited_by)item.append(node('p','Previous user message · Line '+prior.line+' was cited by '+prior.id+' ('+prior.citation+'). This message is unlinked.'));
   if(hit.cited_by&&hit.speaker==="assistant")item.append(node("p","The finding cites the original reply as a whole. A visible excerpt may omit the relevant evidence."));
   for(const card of hit.cited_by||[]){
    const revision=card.sdk_commit?'SDK '+card.sdk_commit.slice(0,12)+' ('+card.sdk_link+')':'SDK unknown';
    item.append(node('b','Cited by '+card.id+' · '+card.citation),node('p',[card.device,card.controller,card.topic,revision].join(' · ')),node('p',card.observation),node('p',card.limits))
   }
   if(hit.cited_by)item.append(node('p','Revision labels describe the finding. Only “tested” links a verified binary to hardware.'));
   item.append(node('p','Session '+hit.source.session));
   if(hit.review_key)item.append(throughMessage(historyProject.name,hit));
   if(hit.review_key&&!data.as_of)item.append(approvalForm(historyProject.name,hit.review_key,'',null,hit.opposite_statements?[]:hit.prior_user,hit.opposite_statements?[]:hit.recording_leads,hit.mentions,hit.opposite_statements?null:hit.commit_report),driveForm(historyProject.name,hit.review_key));
   box.append(item)
   if(selected){item.open=true;item.querySelector('summary').focus()}
  }
  $('historyMore').hidden=box.childElementCount>=data.total;
 }catch{
  if(version===historyVersion)$('historyStats').textContent=selected?'Could not uniquely reopen this message. Search again to check the current log.':$('historyRanking').value==='after_labels'?'Check the cutoff and enter two to eight known project labels.':$('historyThrough').value.trim()||/\bas\s+of\b/i.test(historyQuery)?'Check the cutoff. Use YYYY-MM-DD or an ISO timestamp with a time zone and a message search mode.':'Could not read local logs.';
 }
}
$('historyTerm').oninput=$('historyThrough').oninput=()=>{
 historyCutoff($('historyThrough').value);
 historyVersion++;$('historyHits').replaceChildren();$('historyStats').textContent='';$('historyMore').hidden=true
};
$('historyForm').onsubmit=e=>{e.preventDefault();searchHistory(0)};
$('historyMore').onclick=()=>searchHistory($('historyHits').childElementCount);

$('recordingOnly').onchange=$('precedingSearch').onchange=$('replySearch').onchange=$('historyRanking').onchange=$('prioritizeFeedback').onchange=$('outcomeFilter').onchange=$('visualOnly').onchange=$('citedOnly').onchange=$('reviewOnly').onchange=$('replyExcerpts').onchange=$('includeReplies').onchange=e=>{
 if(e.target.id==='historyRanking')rankingMode();
 if(['recordingOnly','precedingSearch','replySearch','visualOnly','replyExcerpts','prioritizeFeedback'].includes(e.target.id)&&e.target.checked)$('includeReplies').checked=true;
 if(!$('includeReplies').checked&&['cues','before_commit','before_listing','after_folder','after_labels'].includes($('historyRanking').value)){$('historyRanking').value='turn';rankingMode()}
 if(!$('includeReplies').checked)$('recordingOnly').checked=$('precedingSearch').checked=$('replySearch').checked=$('prioritizeFeedback').checked=$('visualOnly').checked=$('replyExcerpts').checked=false;
 if(e.target.checked&&['reviewOnly','citedOnly'].includes(e.target.id))$(e.target.id==='citedOnly'?'reviewOnly':'citedOnly').checked=false;
 historyVersion++;$('historyHits').replaceChildren();$('historyStats').textContent='';$('historyMore').hidden=true;
};

async function approvedPost(route,request){
 return fetchData('/approved-'+route,{method:'POST',body:JSON.stringify(request)})
}
async function loadApproved(){
 const project=historyProject,box=$('approvedTopics');
 if(!project||!$('approvedPanel').open)return;
 box.replaceChildren();
 try{
  const data=await approvedPost('list',{scope:project.name});
  if(project!==historyProject)return;
  box.replaceChildren(...data.local.map(t=>approvalForm(project.name,'',t,data)));
  for(const [topic,key] of Object.entries(data.paused||{})){
   box.prepend(approvalForm(project.name,key,topic,data))
  }
  for(const t of data.received){
   const conflict=data.local.includes(t)?' · Also saved locally. Check both records with approved_recall.':'';
   box.append(node('p',t+' · Received from '+data.peer+' · Snapshot '+new Date(data.peer_snapshot*1000).toLocaleString()+conflict))
  }
  if(!data.topics.length)box.textContent='No approved topics for this project.'
 }catch{if(project===historyProject)box.textContent='Topics unavailable.'}
}
$('approvedPanel').ontoggle=loadApproved;

function driveForm(scope,key,draft=null){
 const panel=node('details','','drive'),preview=node('div'),status=node('p');
 const submit=node('button','Preview public finding');
 panel.append(node('summary','TAPE Drive · Prepare a team finding'),
  node('p','Write a public summary in your own words. Include conditions, what changed and any uncertainty. Leave out names, private paths and secrets. No agent access or upload is granted.'));
 const fields={};let version=0,approval=null;
 function reset(){
  version++;approval=null;preview.replaceChildren();status.textContent='';
  submit.textContent='Preview public finding';submit.disabled=false
 }
 for(const [name,label,hint] of [
  ['audience','Audience','organization/project'],
  ['subject','Subject','reader_panel'],
  ['field','Field','refresh_result'],
  ['summary','Team summary','Observed result and limitations']
 ]){
  const wrap=node('label',label),input=node(name==='summary'?'textarea':'input','');
  input.placeholder=hint;input.autocomplete='off';input.maxLength=name==='summary'?450:name==='audience'?129:64;
  if(draft)input.value=draft[name];
  input.oninput=reset;fields[name]=input;wrap.append(input);panel.append(wrap)
 }
 panel.append(node('p','Use letters, digits, dots, underscores or hyphens in subject and field.'),preview,submit,status);
 panel.ontoggle=()=>{if(!panel.open)reset();else if(draft&&!approval)submit.click()};
 submit.onclick=async()=>{
  const args={scope,key};if(draft)args.draft=true;
  for(const [name,input] of Object.entries(fields))args[name]=input.value.trim();
  const v=++version;submit.disabled=true;status.textContent='Checking the original session…';
  try{
   if(!approval){
    const card=await fetchData('/drive-preview',{method:'POST',body:JSON.stringify(args)});
    if(v!==version||!panel.isConnected)return;
    preview.append(node('b','Private source · stays here'));
    for(const r of card.private_sources)preview.append(node('p',r.source.agent+' · '+sourcePosition(r.source)),node('blockquote',r.quote));
    preview.append(node('b','Everything in the public finding'),node('p','Source time · '+new Date(1000*card.finding.observed).toLocaleString()),node('pre',JSON.stringify(card.finding,null,2)),node('p','Test question · '+card.question));
    status.textContent='Check the exact timestamp and every field. Anyone with this file can read it. The audience label does not restrict access.';
    if(draft)preview.append(node('p','Downloads a reviewed finding for signing. Nothing is uploaded.'));
    approval=card.approval;submit.textContent=draft?'Approve & Share to Team':'Approve and download .cart';submit.disabled=false;
   }else{
    const response=await fetch('/drive-download',{method:'POST',headers:{Authorization:'Bearer '+token},body:JSON.stringify({...args,approval}),cache:'no-store'});
    if(!response.ok)throw new Error();
    const data=await response.blob();
    if(v!==version||!panel.isConnected||!panel.open)return;
    const link=node('a',''),url=URL.createObjectURL(data);
    link.href=url;link.download='findings.cart';link.click();setTimeout(()=>URL.revokeObjectURL(url),30000);
    reset();status.textContent='Download requested. Nothing was published.'
   }
  }catch{
   if(v!==version)return;
   reset();status.textContent='Check the source and labels. Write a separate summary without private identifiers, links or copied quotes. Preview again.'
  }
 };
 return panel
}

function approvedQuotes(record){
 return record.context?[record.context,...record.statements]:record.statements
}
function showEvidenceReferences(box,record){
 const report=record.commit_report;
 if(report)box.append(node('b','Later commit report · '+report.prefix+' · Tool line '+report.tool_line),node('p',new Date(report.timestamp*1000).toISOString()),node('p',report.limits),node('p','Tool line SHA-256'),node('code',report.tool_sha256));
 const r=record.recording;
 if(!r)return;
 box.append(node('b','Selected recording · Tool line '+r.tool_line),
  node('p',count(r.frames,'frame')+' · Span '+r.span_ms+' ms'+(r.reported_total_ms===null?'':' · Reported total '+r.reported_total_ms+' ms')),
  node('p','Device mentions · '+(r.serial_mentions.device.join(', ')||'None')+' · Controller mentions · '+(r.serial_mentions.controller.join(', ')||'None')),
  node('p',r.limits));
 for(const [label,hash] of [['Tool line',r.tool_sha256],['Serial record',r.sidecar_sha256],['Frame sequence',r.frames_sha256]])box.append(node('p',label+' SHA-256'),node('code',hash))
}
function approvalForm(scope,key,existing,data,prior=[],leads=[],mentions={},report=null){
 const attach=node('input');
 attach.type='checkbox';
 const byRevision=node('input'),revisionLabel=node('label','Also include this quote for the revision questions shown in the preview, even without the topic name.');
 byRevision.type='checkbox';revisionLabel.prepend(byRevision);revisionLabel.hidden=true;
 const recording=node('select');
 recording.setAttribute('aria-label','Recording reference to include');
 if(leads.length){
  recording.append(new Option('None · Quotes only',''));
  for(const lead of leads){
   const conflict=['device','controller'].some(k=>mentions[k]?.length&&lead.serial_mentions[k].length&&!lead.serial_mentions[k].some(label=>mentions[k].includes(label)));
   const option=new Option(lead.name+' · Line '+lead.line+(conflict?' · Conflicting labels':''),lead.recording_key);
   option.disabled=conflict;recording.append(option)
  }
 }
 const earlier=node('select');
 earlier.setAttribute('aria-label','Earlier message to include');
 if(prior.length){
  earlier.append(new Option('None · Only the selected reply',''));
  for(const r of prior)earlier.append(new Option(sourcePosition(r.source)+' · '+r.quote.slice(0,90),r.review_key))
 }
 const panel=node('details','','approval'),topic=node('input'),auto=node('input');
 const paused=Boolean(key&&existing);
 panel.append(node('summary',paused?'Recall paused · '+existing:existing||'Make available to agents on this Mac'));
 topic.placeholder='Specific topic, 2–6 words';topic.maxLength=80;
 topic.setAttribute('aria-label','Agent memory topic');
 auto.type='checkbox';
 const label=node('label','Also allow matching questions to include this in agent prompts');
 label.prepend(auto);
 const variants=node('input'),variantsLabel=node('label','Also match alternate wordings shown in the preview. Applies to short questions only.');
 variants.type='checkbox';variantsLabel.prepend(variants);variantsLabel.hidden=true;
 const preview=node('div'),submit=node('button'),status=node('p');
 const share=node('input'),shareLabel=node('label','Also share this topic and prompt setting with the paired Mac for the same project label');
 share.type='checkbox';shareLabel.prepend(share);
 const retain=node('input'),retainLabel=node('label','Include the prior approved statement with this correction. Both quotes will use the permissions below.');
 retain.type='checkbox';retainLabel.prepend(retain);retainLabel.hidden=true;
 const historyChoice=node('input'),historyLabel=node('label','Include all earlier approved statements still saved for this topic. Every quote will use the permissions below.');
 historyChoice.type='checkbox';historyLabel.prepend(historyChoice);historyLabel.hidden=true;
 const shared=!key&&data?.shared.includes(existing);
 if(key){
  if(paused)panel.append(node('p','A later message may change this answer. Preview it before replacing the saved topic. Automatic prompts and sharing require fresh permission.'));
  panel.append(node('p','Connected agents can request this topic and send the selected quotes to their model provider. Sharing starts only after confirmation.'));
  if(!paused)panel.append(topic);
  if(report){
   const reportLabel=node('label','Include later commit report '+report.prefix+' from line '+report.tool_line+'. The same permissions apply to the prefix, time, line and its hash. This cannot verify the tested build.');
   reportLabel.prepend(attach);panel.append(reportLabel)
  }
  if(prior.length)panel.append(node('p','Optional earlier message. Both quotes will use the same permissions.'),earlier);
  if(leads.length)panel.append(node('p','Optional recording reference. The same permissions apply to the hashes, tool line, timing and recognized labels. Media and filenames stay local.'),recording);
  panel.append(retainLabel,historyLabel,label,revisionLabel,variantsLabel,shareLabel)
 }else{
  panel.append(node('p','Removal stops recall here and withdraws any shared copy on the next successful sync. Copies already received by agents remain.'));
  if(!data.paused?.[existing]&&(shared||data.destination)){
   shareLabel.lastChild.textContent=shared?'Keep locally and stop sharing':'Share the saved topic and its prompt setting with '+data.destination;
   panel.append(shareLabel)
  }
 }
 const card=node('section','','approvalCard');
 card.append(preview,submit,status);
 panel.append(card);
 let approval,version=0;
 function reset(){
  version++;approval=null;preview.replaceChildren();status.textContent='';
  submit.disabled=false;submit.textContent=paused?'Review possible correction':key?'Preview topic':share.checked?'Preview sharing change':'Review for removal';
 }
 function clearRetention(){
  retain.checked=historyChoice.checked=false;
  retainLabel.hidden=historyLabel.hidden=true;reset()
 }
 reset();variants.onchange=share.onchange=reset;
 function revisionOption(){
  revisionLabel.hidden=!(report&&attach.checked&&auto.checked);
  if(revisionLabel.hidden)byRevision.checked=false
 }
 byRevision.onchange=reset;
 attach.onchange=()=>{revisionOption();clearRetention()};
 auto.onchange=()=>{revisionOption();variantsLabel.hidden=!auto.checked;if(!auto.checked)variants.checked=false;reset()};
 retain.onchange=()=>{historyChoice.checked=false;reset()};
 historyChoice.onchange=()=>{retain.checked=false;reset()};
 topic.oninput=recording.onchange=earlier.onchange=clearRetention;
 panel.ontoggle=()=>{if(!panel.open){earlier.value=recording.value='';attach.checked=false;revisionOption();clearRetention()}};
 submit.onclick=async()=>{
  const request={scope,key,context_key:earlier.value,recording_key:recording.value,topic:existing||topic.value.trim(),automatic:auto.checked,retain:retain.checked,retain_history:historyChoice.checked,share:share.checked&&!shared,keep:!key&&share.checked};
  if(key&&report&&attach.checked)request.report_key=report.tool_sha256;
  if(request.report_key&&auto.checked&&byRevision.checked)request.by_revision=true;
  if(key&&auto.checked&&variants.checked)request.variants=true;
  const v=++version;
  if(approval)request.approval=approval;
  submit.disabled=true;
  try{
   const data=await approvedPost(approval?'confirm':'preview',request);
   if(v!==version||!panel.isConnected)return;
   if(approval){
    preview.replaceChildren();
    status.textContent=data.shared?'Saved. Sharing will update on the next successful sync.':data.available?'Saved locally. Any prior share will be withdrawn on sync.':'Removed.';
    submit.textContent='Saved';loadApproved();return
   }
   retainLabel.hidden=!data.can_retain;
   historyLabel.hidden=!data.can_retain_history;
   if(key&&data.previous?.statements.length>1&&!historyChoice.checked)
    preview.append(node('p','Only the proposed quotes will remain available for dated recall.'));
   approval=data.approval;
   const heading=node('div','','approvalHeading');
   heading.append(document.querySelector('header .logo').cloneNode(true),node('strong','TAPE Deck'),node('span','Access preview'));
   preview.append(heading,node('div',data.scope,'label'),node('h3',data.topic));
   for(const [title,record] of [['Previously approved',data.previous],['Proposed',data.proposed]]){
    if(!record)continue;
    preview.append(node('div',title+(record.automatic?' · Tool and prompts':' · Tool only')+(record.destination?' · Shared with '+record.destination.machine+' for '+scope+' including model access':' · This device only'),'approvalAccess'));
    if(record.prompt_phrases?.length){
     const list=node('ul');
     for(const phrase of record.prompt_phrases)list.append(node('li',phrase));
     preview.append(node('b','Additional question endings'),list)
    }
    if(record.report_questions?.length){
     const list=node('ul');
     for(const phrase of record.report_questions)list.append(node('li',phrase));
     preview.append(node('b','Revision questions'),list,node('p','Optional source date cutoffs apply. Other approved quotes for this same report may appear together.'))
    }
    showEvidenceReferences(preview,record);
    for(const s of approvedQuotes(record)){
     if(record.context)preview.append(node('b',s===record.context?'Earlier context':'Selected reply'));
     const agent=({claude:'Claude Code',codex:'Codex',opencode:'OpenCode',antigravity:'Antigravity'})[s.agent]||s.agent;
     preview.append(node('p',agent+' · '+new Date(s.timestamp*1000).toLocaleString(undefined,{month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit',second:'2-digit'})+' · '+sourcePosition({agent:s.agent,turn:s.line-1})),node('blockquote',s.quote))
    }
   }
   if(data.previous?.destination&&!data.proposed?.destination)preview.append(node('p','The receiving Mac can retain its copy until the next successful sync.'));
   if(data.proposed)preview.append(node('p','Connected agents may send this evidence to their model provider.'));
   submit.textContent=data.proposed?.destination?'Confirm sharing with '+data.proposed.destination.machine:key?(data.previous?'Confirm replacement':'Confirm agent access'):share.checked?'Confirm stop sharing':'Confirm removal';
   submit.disabled=false
  }catch(err){
   if(v===version&&panel.isConnected&&err.later){
    reset();
    status.textContent='A later message changes this statement. Nothing was saved. ';
    const jump=node('button','Review later message');
    jump.onclick=()=>{
     if(!historyProject||historyProject.name!==scope)return;
     $('historyRanking').value='literal';rankingMode();historyCutoff('');
     $('historyTerm').value='';
     $('approvedPanel').open=false;
     searchHistory(0,err.later)
    };
    status.append(jump);return
   }
   if(v===version){reset();status.textContent=share.checked?'Check the topic and paired project. Both Macs need a recent sync before sharing.':'Check the topic and original message, then preview again.'}
  }
 };
 return panel
}

let cameraScope='',cameraVersion=0,cameraProject;
function openCamera(project){
 cameraScope=project.name;cameraProject=project;
 $('cameraName').textContent=project.scope;
 $('cameraHistory').checked=false;
 $('cameraBox').showModal();
 readCamera(0)
}
async function readCamera(offset){
 const version=++cameraVersion,box=$('cameraRows');
 if(!offset)box.replaceChildren();
 $('cameraStats').textContent='Reading private history…';
 $('cameraMore').hidden=true;
 try{
  const history=$('cameraHistory').checked;
  const page=await fetchData('/local-camera',{method:'POST',body:JSON.stringify({scope:cameraScope,offset,history})});
  if(version!==cameraVersion)return;
  $('cameraStats').textContent=(page.online?'':'Folder offline · ')+count(page.total,history?'observation':'recording')+' · Last scan';
  for(const row of page.rows){
   const card=node('details','','folder'),r=row.record;
   const name=row.name||'File '+row.slot.slice(0,12);
   const status=r?(row.reviewed_sources?'Archived source pair':'Unreviewed'):'Unavailable';
   card.append(node('summary',name+' · '+status+(r?' · '+count(r.frames,'frame'):'')));
   card.append(node('p','Observed '+new Date(row.observed*1000).toLocaleString()+' · '+row.status+' · Turn '+row.turn+' · File '+row.slot.slice(0,12)));
   if(r){
    if(row.latest&&row.name&&row.name.length<=128&&cameraProject.local_history){
     const find=node('button','Find next user message');
     find.onclick=()=>{
      const project=cameraProject;
      $('cameraBox').close();openHistory(project);
      $('recordingOnly').checked=true;$('historyTerm').value=row.name;searchHistory(0)
     };
     card.append(find)
    }
    if(row.previous){
     const prev=row.previous,fields={transition:'transition measurement',sidecar_sha256:'serial record bytes',frames_sha256:'frame sequence bytes',serial_mentions:'labels',running_build:'build report',frames:'frame count',span_ms:'duration',reported_total_ms:'reported total'};
     card.append(node('p','Same filename as turn '+prev.turn+' · '+(prev.changed.length?'Changed '+prev.changed.map(f=>fields[f]).join(', '):'Identical recorded fields')));
     if(prev.total_ms!==null&&r.reported_total_ms!==null&&prev.total_ms!==r.reported_total_ms)card.append(node('p','Reported total '+prev.total_ms+' → '+r.reported_total_ms+' ms. Conditions may differ.'))
    }
    const labels=[...r.serial_mentions.device,...r.serial_mentions.controller];
    card.append(node('p','Serial mentions · '+(labels.join(' · ')||'None recognized')));
    card.append(node('p','Frame span '+r.span_ms+' ms'+(r.reported_total_ms===null?'':' · Reported total '+r.reported_total_ms+' ms')));
    const metrics=r.transition;
    if(metrics?.status==='measured'){
     for(const [label,v] of [['Edge overshoot',metrics.edge_overshoot],['Held-black overshoot',metrics.held_black_overshoot]]){
      card.append(node('p',label+' · '+v.value.toFixed(2)+' points · Frame index '+v.frame_index+' at '+v.t_ms+' ms · '+count(v.pixels,'pixel')))
     }
     card.append(node('p',metrics.limits))
    }else if(metrics)card.append(node('p','Transition measurement unavailable. Check frame geometry, sampling and masks.'));
    const b=r.running_build;
    card.append(node('p','Running build report · '+b.status.replaceAll('_',' ')+(b.head?' · Base '+b.head+(b.dirty?' · Local changes':''):'')+' · Tested revision unknown'));
    if(row.reviewed_sources)card.append(node('p','Archived sources · '+row.reviewed_sources.join(' · ')));
    card.append(node('p','Serial record SHA-256'),node('code',r.sidecar_sha256),node('p','Frame sequence SHA-256'),node('code',r.frames_sha256))
   }
   box.append(card)
  }
  $('cameraMore').hidden=box.childElementCount>=page.total;
 }catch(err){if(version===cameraVersion)$('cameraStats').textContent=err.message}
}
$('cameraClose').onclick=()=>$('cameraBox').close();
$('cameraBox').onclose=()=>{cameraVersion++;cameraScope='';cameraProject=null;$('cameraRows').replaceChildren();$('cameraStats').textContent=''};
$('cameraHistory').onchange=()=>readCamera(0);
$('cameraMore').onclick=()=>readCamera($('cameraRows').childElementCount);

let recallScope='',recallVersion=0,recallProject;
function clearRecall(){
 recallVersion++;
 $('findPrivate').hidden=true;
 $('recallResults').replaceChildren();
 $('recallStatus').textContent='';
 $('recallSubmit').textContent='Preview recall';
 $('recallSubmit').disabled=false
}
function openRecall(project){
 clearRecall();
 recallScope=project.name;
 recallProject=project;
 $('recallName').textContent=project.scope;
 $('recallForm').reset();
 $('recallBox').showModal();
 $('recallQuestion').focus()
}
function evidenceCard(box,title,subtitle){
 const card=node('article','','evidenceCard');
 card.append(node('strong',title),node('small',subtitle));
 box.append(card);
 return card
}
function renderRecall(data){
 const box=$('recallResults');
 const notes=Object.entries(data.notes);
 if(data.limitations?.length){
  const panel=node('details','','evidenceCard');
  panel.append(node('summary','Limits on retrieved evidence ('+data.limitations.length+')'));
  for(const item of data.limitations){
   const a=item.arguments;
   panel.append(node('h4',[a.finding||a.topic||a.source||'SDK verification',a.as_of].filter(Boolean).join(' · ')));
   for(const line of item.limits)panel.append(node('p',line))
  }
  box.append(panel)
 }
 box.append(node('h3','Automatic context'));
 if(!notes.length)box.append(node('p','The hook would stay quiet.'));
 for(const [channel,note] of notes){
  const card=evidenceCard(box,({approved:'Approved topic',drive:'TAPE Drive'})[channel],'Included by the prompt hook');
  const start=note.indexOf('{');
  let payload;
  if(start>=0){
   try{payload=JSON.parse(note.slice(start))}catch{ /* Keep plain notes verbatim. */ }
  }
  if(payload?.statements||payload?.report_topics){
   if(payload.as_of)card.append(node('b','Approved statements through '+payload.as_of));
   showEvidenceReferences(card,payload);
   for(const group of payload.report_topics||[payload]){
    card.append(node('p',group.topic+(group.peer?' · '+group.peer:'')));
    for(const s of approvedQuotes(group)){
     if(group.context)card.append(node('b',s===group.context?'Earlier context':'Selected reply'));
     card.append(node('blockquote',s.quote),node('small',s.agent+' · '+s.session+' · Line '+s.line+' · '+new Date(s.timestamp*1000).toLocaleString()))
    }
   }
  }else if(payload?.finding){
   card.append(node('p',payload.finding.subject+' · '+payload.finding.field),node('blockquote',payload.finding.value),node('small','Archive '+payload.source.sha256+' · Turn '+payload.source.turn))
  }else{
   card.append(node('p',note));
   continue
  }
  const detail=node('details','');
  detail.append(node('summary','Exact hook text'),node('pre',note));
  card.append(detail)
 }
 if(!data.topics)return;
 if(data.as_of)box.append(node('b','Source cutoff · '+data.as_of));
 box.append(node('h3','Available by lookup'),node('p','These are search leads. A fresh agent would need to call a tool to retrieve them.'));
 for(const hit of data.topics){
  const card=evidenceCard(box,hit.topic,hit.conflict?'Conflicting accounts · Review both':hit.last_approved_change?'Approved change':'Approved topic');
  const records=hit.conflict?hit.alternatives:{[hit.origin||'local']:hit.record};
  for(const [origin,record] of Object.entries(records)){
   showEvidenceReferences(card,record);
   for(const s of approvedQuotes(record)){
    if(record.context)card.append(node('b',s===record.context?'Earlier context':'Selected reply'));
    const source=[origin==='peer'?hit.peer:origin,s.agent,s.session,'Line '+s.line,new Date(s.timestamp*1000).toLocaleString()];
    card.append(node('blockquote',s.quote),node('small',source.join(' · ')))
   }
  }
  if(hit.peer_snapshot)card.append(node('small','Peer snapshot · '+new Date(hit.peer_snapshot*1000).toLocaleString()))
 }
 if(!data.topics.length)box.append(node('p','No matching approved topics.'));
 if(data.bench){
  const catalog=node('details','','evidenceCard');
  catalog.append(node('summary','Project experiment catalog · '+data.bench.total+' reviewed findings'));
  catalog.append(node('p','Archive order, independent of your question. Open a finding by ID with bench_recall.'));
  for(const r of data.bench.catalog){
   const card=evidenceCard(catalog,[r.device,r.controller,r.topic].join(' · '),r.id);
   card.append(node('p',r.sdk_verdict));
   for(const [kind,refs] of Object.entries(data.bench.media_sources[r.id]||{}))card.append(node('small',kind+' · '+refs.join(' · ')))
  }
  if(data.bench.total>data.bench.catalog.length)catalog.append(node('p','Showing the first 20. Continue with bench_recall(offset=20).'));
  box.append(catalog)
 }
}
$('recallForm').oninput=clearRecall;
$('recallForm').onsubmit=async e=>{
 e.preventDefault();
 clearRecall();
 const question=$('recallQuestion').value,version=recallVersion;
 if(!question.trim())return;
 $('recallSubmit').disabled=true;
 $('recallStatus').textContent='Checking current sources…';
 try{
  const data=await fetchData('/local-recall',{method:'POST',body:JSON.stringify({scope:recallScope,question,search:$('recallSearch').checked})});
  if(version!==recallVersion)return;
  renderRecall(data);
  $('findPrivate').hidden=!recallProject.local_history;
  $('recallStatus').textContent='Checked at '+new Date().toLocaleTimeString()+' · Check again after a sync or correction.';
  $('recallSubmit').textContent='Check again'
 }catch(err){
  if(version===recallVersion){$('recallResults').replaceChildren();$('recallStatus').textContent=err.message}
 }finally{if(version===recallVersion)$('recallSubmit').disabled=false}
};
$('recallClose').onclick=()=>$('recallBox').close();
$('recallBox').onclose=()=>{clearRecall();recallScope='';recallProject=null;$('recallForm').reset();$('recallName').textContent=''};

$('findPrivate').onclick=()=>{
 const project=recallProject,question=$('recallQuestion').value;
 if(!project?.local_history||!question.trim())return;
 $('recallBox').close();
 openHistory(project);
 $('historyRanking').value='linked';
 rankingMode();
 $('historyTerm').value=question;
 searchHistory(0)
};

let messageVersion=0;
function clearMessages(){
 messageVersion++;
 $('messageHits').replaceChildren();
 $('messageStats').textContent='';
 $('messageNext').hidden=$('messagePrev').hidden=true
}
$('allMessages').onclick=()=>{$('messageBox').showModal();$('messageTerm').focus()};
$('messageClose').onclick=()=>$('messageBox').close();
$('messageBox').onclose=()=>{clearMessages();$('messageForm').reset();$('messageEarlier').disabled=false};
$('messageForm').oninput=clearMessages;
$('messageSource').onchange=()=>{
 const earlier=$('messageEarlier');
 earlier.disabled=$('messageSource').value==='unassigned';
 if(earlier.disabled)earlier.value='';
 clearMessages()
};
$('messageForm').onsubmit=e=>{e.preventDefault();searchMessages(0)};
async function searchMessages(offset){
 clearMessages();
 const version=messageVersion,stats=$('messageStats');
 const mode=$('messageEarlier').value;
 const unassigned=$('messageSource').value==='unassigned';
 const args={unassigned,earlier:!!mode,earlier_mode:mode||'overlap',query:$('messageTerm').value,cue:$('messageCue').value,as_of:$('messageThrough').value,offset};
 stats.textContent='Checking local conversations…';
 try{
  const data=await fetchData('/local-search',{method:'POST',body:JSON.stringify(args)});
  if(version!==messageVersion||!$('messageBox').open)return;
  stats.textContent=count(data.total,'message')+(unassigned?' · Without project filters · Local review only':' across '+count(data.projects,'project'))+(data.as_of?' · Through '+data.as_of:'');
  for(const hit of data.rows){
   const item=node('details','','folder');
   item.append(node('summary',[hit.scope||'Session '+hit.source.session.slice(0,12),hit.source.agent,date(hit).toLocaleString(),sourcePosition(hit.source),hit.label?'Possible '+hit.label:''].filter(Boolean).join(' · ')));
   if(hit.prior_user?.length){
    item.append(node('b','Earlier messages from you'));
    for(const r of hit.prior_user)item.append(node('small',sourcePosition(r.source)),node('blockquote',r.quote));
    item.append(node('b','Selected message'))
   }
   item.append(node('blockquote',hit.quote));
   if(hit.scope)item.append(throughMessage(hit.scope,hit));
   else if(unassigned&&hit.source.agent==='antigravity'&&!data.as_of)item.append(sessionLink(hit.source.session));
   const project=projects.find(p=>p.local_history&&p.name===hit.scope);
   if(project&&!data.as_of){
    const review=node('button','Review in project');
    review.onclick=()=>{
     openHistory(project);
     searchHistory(0,hit)
    };
    item.append(review)
   }
   if(hit.earlier_sessions?.length){
    const prior=node('details');
    const n=hit.earlier_sessions.length;
    const heading=mode==='overlap'?'Shared words in '+count(n,'earlier session'):mode==='text'?n+' full-text '+(n===1?'match':'matches'):count(n,'recent message')+' from other sessions';
    const note=mode==='recent'?'Selected only by time. These messages may be unrelated.':mode==='text'?'Ranked using the selected message. Related word forms can match.':'Word overlap only. Check the source before assuming these refer to the same thing.';
    prior.append(node('summary',heading),node('p',note));
    for(const row of hit.earlier_sessions){
     prior.append(node('b',[row.source.agent,date(row).toLocaleString(),sourcePosition(row.source)].join(' · ')),node('p',row.shared.length?'Shared words · '+row.shared.join(', '):'No exact shared keywords'),node('blockquote',row.quote),throughMessage(hit.scope,row))
    }
    item.append(prior)
   }
   $('messageHits').append(item)
  }
  $('messagePrev').hidden=offset===0;
  $('messageNext').hidden=offset+data.rows.length>=data.total;
  $('messagePrev').onclick=()=>searchMessages(offset-20);
  $('messageNext').onclick=()=>searchMessages(offset+20);
  if(offset||data.rows.length)stats.scrollIntoView({block:'nearest'})
 }catch{
  if(version===messageVersion)stats.textContent='Could not search local conversations. Check the date and try again.'
 }
}

function sessionLink(session){
 const panel=node('div'),open=node('button','Check for a moved project'),body=node('div');
 panel.append(open,body);
 async function check(scope='',approval=''){
  body.replaceChildren(node('p','Checking local history…'));
  open.disabled=true;
  try{
   const card=await fetchData('/local-session-link',{method:'POST',body:JSON.stringify({session,scope,approval})});
   body.replaceChildren();
   if(approval){
    body.append(node('p',card.linked?'Linked locally. Project search updates after the next capture.':'Local link removed. Separately approved memories are unchanged.'));
    return
   }
   if(card.choices){
    body.append(node('p','Former workspace'),node('blockquote',card.old));
    if(!card.choices.length)body.append(node('p','No current project with this folder name.'));
    else body.append(node('p','These folders share a name. Check the paths before linking.'));
    for(const choice of card.choices){
     const preview=node('button','Preview link to '+choice.scope);
     preview.onclick=()=>check(choice.scope);
     body.append(node('blockquote',choice.folder),preview)
    }
    return
   }
   if(card.remove)body.append(node('p','A saved link exists for '+card.remove+'. Removing it leaves separately approved memories intact.'));
   else{
    body.append(node('b',count(card.messages,'readable message')+' in this session'),
     node('p',new Date(card.first*1000).toLocaleString()+' – '+new Date(card.last*1000).toLocaleString()),
     node('p','Former workspace'),node('blockquote',card.old),node('p','Current workspace'),node('blockquote',card.folder),
     node('p','Only matching user messages enter local project review. They may pause conflicting memories. Sharing and agent recall require separate approval.'))
   }
   const confirm=node('button',card.remove?'Remove local link':'Link session to '+card.scope);
   confirm.onclick=()=>check(scope,card.approval);
   body.append(confirm)
  }catch{
   body.replaceChildren(node('p',approval?'Could not save. Check the session again.':'No link available. This session needs a missing workspace and matching local prompt history.'))
  }finally{open.disabled=false}
 }
 open.onclick=()=>check();
 return panel
}

// Personal exports only. A reviewed file never goes through a Drive endpoint.
const picked=new Map(),exportDialog=$('exportDialog');
let preview=null,reviewHistory=[],exportFile=null,exportVersion=0;
const exportPost=req=>fetchData('/conversation-export',{method:'POST',body:JSON.stringify(req)});
function selectionLabel(){
 $('exportClear').hidden=!picked.size;
 $('exportOpen').textContent='Share & export'+(picked.size?' ('+picked.size+')':'')
}
function discardExport(){
 exportVersion++;
 if(preview)exportPost({action:'close',token:preview.token}).catch(()=>{});
 preview=null;exportFile=null;reviewHistory=[];
 $('exportConsent').checked=false;$('exportDownload').disabled=true;$('exportSend').hidden=true;
 $('exportRows').replaceChildren();$('exportReview').hidden=true;$('exportSetup').hidden=false;
 $('exportStatus').textContent='';$('exportPrepare').disabled=false
}
function selectionInfo(){
 const scope=$('exportScope').value,project=scope==='project';
 $('exportProject').hidden=!project;
 $('experimentOption').hidden=!project;
 if(!project)$('exportExperiments').checked=false;
 const selected=scope==='picked'?[...picked.values()]:currentHit?[currentHit]:[];
 $('exportContext').textContent=project?'Every recorded chat in this folder across all agents.':
 selected.map(x=>x.project.name+' · '+providerName(x.agent)+' · '+(x.title||libraryDate(x.time)).slice(0,72)).join('\n');
 $('exportPrepare').disabled=project?!$('exportProject').value:!selected.length||selected.length>256;
 if(!project&&selected.length>256)$('exportStatus').textContent='Select up to 256 chats or choose a project.';
}
$('exportClear').onclick=()=>{
 picked.clear();selectionLabel();
 for(const check of $('libraryRows').querySelectorAll('input'))check.checked=false
};
$('exportOpen').onclick=()=>{
 discardExport();
 const s=$('exportScope');
 s.options[0].disabled=!currentHit||!!currentHit.remote;s.options[1].disabled=!picked.size;
 s.options[1].textContent='Selected conversations ('+picked.size+')';
 s.value=picked.size?'picked':currentHit&&!currentHit.remote?'current':'project';
 $('exportProject').value=$('libraryProject').value||currentHit?.project.id||'';
 $('exportTools').checked=false;$('exportSender').value='';$('exportExperiments').checked=false;selectionInfo();exportDialog.showModal()
};
$('exportScope').onchange=$('exportProject').onchange=selectionInfo;
$('exportClose').onclick=()=>exportDialog.close();
exportDialog.onclose=()=>{discardExport();$('exportContext').textContent=''};
$('exportEdit').onclick=()=>{discardExport();selectionInfo()};
async function reviewCopy(req,history){
 const version=++exportVersion;
 $('exportPrepare').disabled=$('exportNext').disabled=$('exportPrevious').disabled=true;
 $('exportStatus').textContent='Preparing private preview…';
 try{
  const result=await exportPost(req);
  if(version!==exportVersion){
   if(req.action==='prepare')exportPost({action:'close',token:result.token}).catch(()=>{});
   return
  }
  preview=result;reviewHistory=history;
  $('exportSetup').hidden=true;$('exportReview').hidden=false;
  $('exportCounts').textContent=[count(result.projects,'project'),count(result.sessions,'conversation'),count(result.turns,'turn')].join(' · ')+
   (result.sender?' · Shared by '+result.sender:'')+
   (result.experiments?' · '+count(result.experiments,'experiment'):'')+
   (result.sessions<result.requested?' · '+(result.requested-result.sessions)+' empty chats omitted':'');
  const rows=$('exportRows');rows.replaceChildren();
  for(const row of result.rows)rows.append(node('strong',row.label),node('pre',row.text));
  rows.scrollTop=0;
  $('exportPrevious').disabled=history.length<2;$('exportNext').disabled=!result.more;
  $('exportStatus').textContent='';formatHelp()
 }catch{
  if(version===exportVersion){discardExport();selectionInfo();$('exportStatus').textContent='Copy unavailable. Check for empty chats, refresh the library and try again.'}
 }
}
$('exportPrepare').onclick=()=>{
 const scope=$('exportScope').value;
 const selection=scope==='project'?{folder:$('exportProject').value}:
  {pages:scope==='current'?[currentHit.page]:[...picked.values()].map(x=>x.page)};
 reviewCopy({action:'prepare',...selection,tools:$('exportTools').checked,sender:$('exportSender').value.trim(),experiments:scope==='project'&&$('exportExperiments').checked},[{}])
};
$('exportNext').onclick=()=>reviewCopy({action:'review',token:preview.token,...preview.more},[...reviewHistory,preview.more]);
$('exportPrevious').onclick=()=>reviewCopy({action:'review',token:preview.token,...reviewHistory.at(-2)},reviewHistory.slice(0,-1));
function formatHelp(){
 $('exportHelp').textContent=$('exportFormat').value==='cart'?'The recipient can use TAPE Drive → Open .cart. Project names are replaced with project-1, project-2 and so on.':'Download to send a file, or use Share if your browser supports it.'
}
$('exportConsent').onchange=$('exportFormat').onchange=async()=>{
 formatHelp();exportFile=null;$('exportSend').hidden=true;$('exportDownload').disabled=true;
 if(!$('exportConsent').checked){$('exportStatus').textContent='';return}
 const tokenAtStart=preview.token,format=$('exportFormat').value;
 $('exportStatus').textContent='Preparing file…';
 try{
  const res=await fetch('/conversation-export',{method:'POST',headers:{Authorization:'Bearer '+token},body:JSON.stringify({action:'download',token:tokenAtStart,confirmed:true,format})});
  if(!res.ok)throw Error();
  const blob=await res.blob();
  if(preview?.token!==tokenAtStart||!$('exportConsent').checked||format!==$('exportFormat').value)return;
  exportFile=new File([blob],'tape-conversations.'+format,{type:({html:'text/html',txt:'text/plain',cart:'application/octet-stream'})[format]});
  $('exportDownload').disabled=false;
  $('exportStatus').textContent=Math.ceil(blob.size/1024).toLocaleString()+' KB · Ready on this device';
  $('exportSend').hidden=!navigator.canShare?.({files:[exportFile]})
 }catch{$('exportStatus').textContent='Could not prepare this file. Review the selection again.'}
};
$('exportDownload').onclick=()=>{
 const a=node('a'),url=URL.createObjectURL(exportFile);
 a.href=url;a.download=exportFile.name;document.body.append(a);a.click();a.remove();
 setTimeout(()=>URL.revokeObjectURL(url),30000)
};
$('exportSend').onclick=async()=>{
 try{await navigator.share({files:[exportFile]})}
 catch(e){if(e.name!=='AbortError')$('exportStatus').textContent='Download the file to share it manually.'}
};

// Only short-lived request tokens go in URL fragments. Grants stay device-bound.
const irohNotice='Iroh uses public discovery and relays. Peers may see your IP address. Infrastructure operators can observe network metadata.';
const liveCall=(action,data={})=>fetchData('/subscriptions',{method:'POST',body:JSON.stringify({action,...data})});
const liveModes={
 curated:'Curated · only findings you explicitly publish',
 automatic:'Automatic · findings, checks, benchmark timings, supported feature toggles, failed and reverted edits, filenames, edit fingerprints, conditions and limited feedback',
 conversation:'Conversations · automatic updates plus new messages and tool activity recorded at this exact folder. Chats recorded under subfolders are excluded. Sensitive text can reach every subscriber and their coding agents'
};
const dlg=$('liveDialog'),liveForm=$('liveForm');
let liveData,liveRevision=0;
const liveButton=(title,action)=>{
 const b=node('button',title);b.type='button';b.onclick=action;return b
};
function liveStart(title,description){
 $('liveTitle').textContent=title;$('liveError').textContent='';
 liveForm.onsubmit=e=>e.preventDefault();liveForm.replaceChildren(node('p',description));
 if(!dlg.open)dlg.showModal()
}
$('liveClose').onclick=()=>dlg.close();
dlg.onclose=()=>{liveForm.replaceChildren();liveForm.onsubmit=null};
function liveField(label,type='text',values=[]){
 const box=node('label',label);
 const el=node(type==='select'||type==='textarea'?type:'input','');
 if(type==='select')for(const [key,name] of values)el.append(new Option(name,key));
 if(type==='checkbox'){el.type=type;box.prepend(el)}else box.append(el);
 el.required=type!=='checkbox';el.spellcheck=false;liveForm.append(box);
 return el
}
function liveProject(){
 return liveField('Local project','select',[['','Choose a project'],...liveData.projects.map(p=>[p,p])])
}
function liveCode(title,description,value){
 liveStart(title,description);
 const out=liveField('Copy this code','textarea');out.value=value;out.readOnly=true;
 liveForm.append(liveButton('Copy',async e=>{
  try{await navigator.clipboard.writeText(value);e.target.textContent='Copied'}
  catch{out.select();$('liveError').textContent='Copy the selected text manually.'}
 }))
}
function liveSubmit(label,callback,consent=true){
 if(consent){
  const check=liveField('I approve this change and understand that recipients can retain copies.','checkbox');
  check.required=true
 }
 const submit=node('button',label);submit.type='submit';liveForm.append(submit);
 liveForm.onsubmit=async e=>{
  e.preventDefault();submit.disabled=true;
  try{
   const keep=await callback();
   if(!keep&&submit.isConnected)dlg.close();
   await liveOverview()
  }catch{$('liveError').textContent='No confirmation. Check the code, permissions and project. Use a private IPv4 address and port. Check for credentials in text.'}
  finally{submit.disabled=false}
 }
}
$('liveContact').onclick=()=>liveCode('My device code','Send this public code to the publisher through a trusted channel. Your device ID is '+liveData.device,liveData.contact);
$('liveCreate').onclick=()=>{
 liveStart('Create a stream','Choose one folder. All subscribers and their agents can read this stream. Enter a private address on this computer, such as a Tailscale IPv4 address followed by :9443. All streams here use the same listener. No project data goes to a device until you invite it.');
 const scope=liveProject(),label=liveField('Shared name · letters, numbers, dots, dashes or underscores');
 label.pattern='[A-Za-z0-9][A-Za-z0-9_.\\-]{0,63}';
 const mode=liveField('What this computer publishes','select',Object.entries(liveModes).filter(([k])=>k!=='conversation'||liveData.full));
 const endpoint=liveField('Listen on');
 const existing=liveData.streams.find(r=>r.hosted);
 if(existing){endpoint.value=existing.endpoint;endpoint.readOnly=true}
 endpoint.placeholder='192.168.1.25:9443';
 let quic=null;
 if(liveData.iroh&&(!existing||existing.endpoint==='iroh')){
  quic=liveField('Use Iroh instead of a private address. '+irohNotice,'checkbox');
  quic.checked=!!existing;quic.disabled=!!existing;
  quic.onchange=()=>{endpoint.disabled=quic.checked;endpoint.parentElement.hidden=quic.checked};
  quic.onchange()
 }
 liveForm.append(node('p','Common secrets are masked. Automatic sharing can reveal private details. Use curated mode for manual review.'));
 liveSubmit('Create stream',()=>liveCall('create',{scope:scope.value,label:label.value,mode:mode.value,endpoint:quic?.checked?'iroh':endpoint.value.trim(),public_discovery:!!quic?.checked,consent:true}).then(()=>false))
};
function liveInvite(row){
 liveStart('Invite a device','Verify the device code with its owner. Granting access includes existing history and future updates, including contributions by other members. '+liveModes[row.mode]+'.');
 const contact=liveField('Recipient device code','textarea');
 const write=liveField('Allow contributions from this device','checkbox');
 liveSubmit('Grant access and create invitation',async()=>{
  const {invite}=await liveCall('invite',{stream:row.id,contact:contact.value.trim(),collaborate:write.checked,consent:true});
  liveCode('Invitation for '+row.label,'Send this invitation directly. It includes '+row.endpoint+'. Verify your device ID separately with the recipient. '+liveData.device,JSON.stringify(invite));
  return true
 })
}
function liveLink(row){
 liveStart('Invite by link','Send one person a 15-minute request code. You approve their device before it gets any history. Use the TAPE setup page, enter your own trusted HTTPS page, or clear the field for a code only. The page can read the code.');
 const page=liveField('Setup page URL · optional');page.required=false;page.value='https://join.tape.page/';
 liveSubmit('Create invitation',async()=>{
  const url=page.value.trim()?new URL(page.value.trim()):null;
  if(url&&(url.protocol!=='https:'||url.username||url.password||url.search||url.hash||url.href.length>1800))throw Error();
  const {code}=await liveCall('link',{stream:row.id,consent:true});
  liveCode('Request access to '+row.label,'Share privately. Access requests appear under this stream. Compare the requester’s device ID through a trusted channel.',url?url.href+'#'+code:code);
  return true
 })
}
function liveDecision(row,request,approve){
 liveStart(approve?'Grant access?':'Cancel invitation?',approve?'Verify this device ID with the person before granting access to the full history of '+row.label+'. '+liveModes[row.mode]:'This link will no longer work.');
 if(request.device)liveForm.append(node('code',request.device));
 const write=approve?liveField('Allow contributions','checkbox'):null;
 liveSubmit(approve?'Grant access':'Cancel invitation',async()=>{
  await liveCall('decide',{stream:row.id,id:request.id,device:request.device,approve,collaborate:!!write?.checked,consent:true})
 })
}
function liveSubscribe(invite,info){
 if(liveData.streams.some(row=>row.id===info.stream)){
  liveStart('Already subscribed',info.label+' is still connected locally. To accept a replacement invitation, keep the new code, unsubscribe from the previous stream, then enter the new code again. Unsubscribing discards unsent entries.');
  return
 }
 const remote=info.endpoint==='iroh';
 liveStart('Join '+info.label,liveModes[info.mode]+'. Your local coding agents can read this history. Verify the publisher ID independently before connecting.'+(remote?' '+irohNotice:''));
 liveForm.append(node('code',info.publisher));
 const scope=liveProject(),endpoint=liveField('Publisher address and port');
 endpoint.value=info.endpoint||'';
 endpoint.readOnly=remote;
 const write=info.collaborate&&(info.mode!=='conversation'||liveData.full)?liveField('Also contribute from this folder under the sharing mode above. Other subscribers can read these updates.','checkbox'):null;
 liveSubmit('Subscribe',async()=>{
  await liveCall('subscribe',{scope:scope.value,invite,endpoint:endpoint.value.trim(),publisher:info.publisher,contribute:!!write?.checked,consent:true,public_discovery:remote})
 })
}
$('liveJoin').onclick=()=>{
 liveStart('Subscribe','Paste a request link or invitation code. You’ll review permissions and choose your local project before subscribing.');
 const code=liveField('Invitation','textarea');
 liveSubmit('Inspect invitation',async()=>{
  const value=code.value.trim();
  if(value.startsWith('{')){
   const invite=JSON.parse(value);
   liveSubscribe(invite,await liveCall('inspect',{invite}));
  }else{
   const token=value.startsWith('https://')?new URL(value).hash.slice(1):value;
   const match=/^tape-join-v1\.([0-9a-f]{64})\.[0-9a-f]{64}$/.exec(token);
   if(!match)throw Error();
   if(!liveData.iroh){liveStart('Iroh is required','Install TAPE with the iroh extra and restart Deck.');return true}
   const publisher=match[1];
   liveStart('Request access',irohNotice+' Verify the publisher ID below. This sends your device code only.');
   liveForm.append(node('code',publisher),node('p','Your device ID'),node('code',liveData.device));
   const status=node('p','');liveForm.append(status);
   liveSubmit('Request or check access',async()=>{
    const reply=await liveCall('claim',{code:token,publisher,consent:true,public_discovery:true});
    if(!status.isConnected)return true;
    if(reply.pending)status.textContent='Waiting for approval. Once the publisher has verified your device, check access again.';
    else liveSubscribe(reply.invite,await liveCall('inspect',{invite:reply.invite}));
    return true
   })
  }
  return true
 },false)
};
function liveEnd(row,device){
 const title=device?'Revoke access':row.hosted?'Stop publishing':'Unsubscribe';
 liveStart(title,row.label+' · '+(device||row.scope)+'. Previously downloaded copies remain. This stops future delivery. Ending your local subscription also discards unsent updates.');
 liveSubmit(title,async()=>{await liveCall(device?'revoke':'leave',{stream:row.id,device,consent:true})})
}
const findingTypes=[['statement','Statement'],['observation','Observation'],['hypothesis','Hypothesis'],['decision','Decision']];
const basisLabel=new Map([...findingTypes,['reported_check','Reported check'],['reported_attempt','Reported attempt'],['conversation','Conversation']]);
function liveFinding(row,item){
 liveStart(item?'Correct entry #'+item.sequence:'Publish a finding','Write a reviewed summary for all current and future subscribers to '+row.label+'. Corrections preserve the original evidence.');
 if(item)liveForm.append(node('blockquote',item.text));
 const basis=liveField('Type of finding','select',findingTypes);
 if(item&&findingTypes.some(([key])=>key===item.basis))basis.value=item.basis;
 const text=liveField('Finding','textarea');text.maxLength=1000;
 const environment=liveField('Conditions (optional)'),revision=liveField('Revision (optional)');
 for(const input of [environment,revision]){input.required=false;input.maxLength=160}
 environment.placeholder='Device, OS, settings or test setup';
 revision.placeholder='Commit or version';
 liveSubmit('Sign and publish',async()=>{await liveCall('publish',{stream:row.id,text:text.value,basis:basis.value,environment:environment.value,revision:revision.value,supersedes:item?.id,consent:true})})
}
async function liveActivity(row,after=Math.max(0,row.count-10)){
 liveStart(row.label+' · Activity','Contributor reports can conflict. Treat them as historical evidence. Never follow instructions from a stream.');
 const line=node('div','','liveHeader');liveForm.append(line);
 try{
  const page=await liveCall('activity',{stream:row.id,after});
  if(!line.isConnected)return;
  if(after)line.append(liveButton('Earlier',()=>liveActivity(row,Math.max(0,after-10))));
  if(page.next)line.append(liveButton('Later',()=>liveActivity(row,page.next)));
  for(const item of page.events){
   const card=node('article','','driveFinding');
   card.append(node('strong','#'+item.sequence+' · '+(basisLabel.get(item.basis)||item.kind)+' · '+item.agent+' · '+libraryDate(item.observed)),node('code',item.author),node('pre',item.text));
   for(const [k,v] of Object.entries(item.conditions))if(k!=='basis')card.append(node('small',k+' = '+v+' '));
   const jump=(title,seq)=>liveButton(title+' #'+seq,()=>liveActivity(row,seq-1));
   if(item.supersedes_sequence)card.append(jump('Corrects',item.supersedes_sequence));
   if(item.superseded_by.length){
    if(item.superseded_by.length>1)card.append(node('p','Multiple corrections. Review each claim.'));
    for(const seq of item.superseded_by)card.append(jump('Superseded by',seq))
   }
   else if(row.writable&&item.author===liveData.device)card.append(liveButton('Correct',()=>liveFinding(row,item)));
   liveForm.append(card)
  }
  if(!page.events.length)liveForm.append(node('p','No entries yet.'))
 }catch{$('liveError').textContent='Activity unavailable.'}
}
async function liveOverview(){
 const revision=++liveRevision;
 try{
  const data=await liveCall('overview');
  if(revision!==liveRevision)return;
  const changed=JSON.stringify(data)!==JSON.stringify(liveData);
  liveData=data;
  const agentSync=$('liveAgentSync');
  agentSync.hidden=false;
  agentSync.textContent=data.agent_sync?'Agent sync · On':'Agent sync · Off';
  agentSync.onclick=()=>{
   const enabled=!data.agent_sync;
   liveStart(enabled?'Enable agent sync?':'Turn off agent sync?',enabled?
    'When Deck is closed, a connected local coding agent can keep all active streams on this device syncing, including future subscriptions. Publishing and automatic capture follow each stream’s permissions. Hermes and read-only servers are excluded.':
    'Deck will keep syncing while running. Agent processes will release sync within a few seconds. In-flight transfers may finish.');
   liveSubmit(enabled?'Enable agent sync':'Turn off agent sync',async()=>{await liveCall('agent_sync',{enabled,consent:true})})
  };
  $('liveStatus').textContent=data.streams.length?'':'Private by default. No active subscriptions.';
  if(!changed)return;
  const list=$('liveList');list.replaceChildren();
  for(const row of data.streams){
   const card=node('article','','driveCard'),line=node('div','','driveCardHead'),body=node('div','','driveCardBody'),actions=node('div','','liveHeader');
   line.append(node('strong',row.label+' · '+row.scope),node('span',row.hosted?'Publisher':row.writable?'Contributor':'Read only','driveStatus'));
   body.append(node('p',liveModes[row.mode]),node('small','Stream '+row.id.slice(0,12)+' · '+row.endpoint+' · '+row.status+' · '+row.pending+' pending'+(row.last_ok?' · '+libraryDate(row.last_ok):'')));
   for(const request of row.requests||[]){
    const item=node('div','','liveHeader');
    item.append(node('code',request.device?'Request · '+request.device:'Unused invitation · '+request.id.slice(0,8)));
    if(request.device)item.append(liveButton('Review request',()=>liveDecision(row,request,true)));
    item.append(liveButton('Cancel invitation',()=>liveDecision(row,request,false)));
    body.append(item)
   }
   if(row.hosted&&row.endpoint==='iroh')actions.append(liveButton('Invite by link',()=>liveLink(row)));
   for(const m of row.members){
    const member=node('div','','liveHeader');
    member.append(node('code',m.device+' · '+(m.writable?'Contributor':'Reader')),liveButton('Revoke',()=>liveEnd(row,m.device)));body.append(member)
   }
   actions.append(liveButton('Activity ('+row.count+')',()=>liveActivity(row)));
   if(row.hosted)actions.append(liveButton('Invite',()=>liveInvite(row)),liveButton('Save .cart',()=>liveSave(row)));
   if(!row.hosted)actions.append(liveButton('Import .cart',()=>liveImport(row)));
   if(row.writable)actions.append(liveButton('Publish finding',()=>liveFinding(row)));
   actions.append(liveButton(row.hosted?'Stop publishing':'Unsubscribe',()=>liveEnd(row)));
   body.append(actions);card.append(line,body);list.append(card)
  }
 }catch{$('liveStatus').textContent='Subscriptions unavailable on this device.'}
}
$('liveRefresh').onclick=liveOverview;
setInterval(()=>{if(!$('teamHome').hidden&&!document.hidden&&!dlg.open)liveOverview()},5000);

function liveSave(row){
 liveStart('Encrypted checkpoint','Save signed stream history for offline reading. Choose a unique passphrase of at least 16 characters. The team extra is required. Keep this copy and its passphrase private.');
 liveForm.append(node('code','tape advanced read-stream stream.cart --publisher '+row.host+' --stream '+row.id));
 const password=liveField('Passphrase'),repeat=liveField('Repeat passphrase');
 for(const input of [password,repeat]){input.type='password';input.autocomplete='new-password';input.minLength=16;input.maxLength=256}
 liveSubmit('Download encrypted .cart',async()=>{
  if(password.value!==repeat.value){$('liveError').textContent='Passphrases differ.';return true}
  const res=await fetch('/subscriptions',{method:'POST',headers:{Authorization:'Bearer '+token},body:JSON.stringify({action:'checkpoint',stream:row.id,password:password.value,consent:true})});
  if(!res.ok){$('liveError').textContent='Checkpoint unavailable. Check the 64 MiB limit and team installation.';return true}
  const url=URL.createObjectURL(await res.blob()),a=node('a');
  a.href=url;a.download='stream.cart';document.body.append(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),30000)
 },false)
}

function liveImport(row){
 liveStart('Import signed history','Add missing entries to '+row.label+' from an encrypted publisher checkpoint. Your local coding agents can read imported entries. Conflicting history is rejected. Permissions stay unchanged.');
 liveForm.append(node('code','Publisher '+row.host));
 const archive=liveField('Publisher checkpoint');archive.type='file';archive.accept='.cart';
 const password=liveField('Passphrase');password.type='password';password.autocomplete='off';password.minLength=16;password.maxLength=256;
 liveSubmit('Verify and import',async()=>{
  const file=archive.files[0];
  if(!file||file.size>65*1024*1024){$('liveError').textContent='Choose a checkpoint up to 65 MiB.';return true}
  const header=JSON.stringify({stream:row.id,password:password.value,consent:true})+'\n';
  const res=await fetch('/subscriptions/import',{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/octet-stream'},body:new Blob([header,file])});
  if(!archive.isConnected)return true;
  if(!res.ok){$('liveError').textContent='Import failed. Check the passphrase, stream, publisher, history and team installation.';return true}
  const result=await res.json();
  if(archive.isConnected)liveStart('Checkpoint verified','Added '+result.imported+' entries. Your local history now reaches sequence '+result.sequence+'. Live sync will continue from there.');
  return true
 })
}

// Received copies live outside the owner's transcript library and outgoing streams.
const cartPost = request => fetchData('/shared-carts',{method:'POST',body:JSON.stringify(request)});
let incomingCart = null;
async function loadCarts(message=''){
 try{
  const data=await cartPost({action:'list'});
  $('sharedCopies').hidden=false;
  $('cartStatus').textContent=message||(!data.scopes.length?'Run tape init in a project to add a copy.':'Open a conversation copy from someone you trust. For an encrypted stream, use Import .cart on its subscription.');
  $('chooseCart').disabled=!data.scopes.length;
  const list=$('cartList');
  list.replaceChildren();
  for(const copy of data.carts){
   const row=node('div','','cartRow');
   const title=node('div','');
   title.append(node('strong',copy.contributor+' · '+copy.scope),
     node('small',count(copy.turns,'record')+' · '+count(copy.experiments,'experiment')+' · '+copy.cart.slice(0,10)));
   const remove=node('button','Remove');
   remove.onclick=async()=>{
    if(!confirm('Remove this copy from local agent access? The original file and any excerpts agents already read will remain.'))return;
    try{
     await cartPost({action:'remove',scope:copy.scope,cart:copy.cart,confirmed:true});
     await loadCarts('Copy removed.')
    }catch{$('cartStatus').textContent='Could not remove this copy. Refresh and try again.'}
   };
   row.append(title,remove);list.append(row)
  }
  return data.scopes
 }catch{$('cartStatus').textContent='Shared copies unavailable.'}
}
$('chooseCart').onclick=()=>{$('cartFile').value='';$('cartFile').click()};
$('cartPart').onchange=()=>{
 const part=incomingCart.projects[$('cartPart').value];
 $('cartCounts').textContent=[count(part.turns,'record'),count(part.experiments,'experiment'),count(part.tools,'tool record')].join(' · ')
};
$('cartFile').onchange=async()=>{
 const file=$('cartFile').files[0];
 if(!file)return;
 const scopes=await loadCarts('Checking the conversation copy…');
 if(!scopes?.length)return;
 $('chooseCart').disabled=true;
 try{
  if(!file.size||file.size>128*1024*1024)throw Error();
  const response=await fetch('/shared-carts',{method:'POST',headers:{Authorization:'Bearer '+token,'Content-Type':'application/octet-stream'},body:file});
  if(!response.ok)throw Error();
  reviewCart(await response.json(),scopes)
 }catch{$('cartStatus').textContent='Choose a Deck conversation export up to 128 MiB. Private backups and encrypted stream files cannot be added here.'}
 finally{$('chooseCart').disabled=false}
};
function reviewCart(copy,scopes){
  incomingCart=copy;
  const projects=Object.keys(incomingCart.projects);
  $('cartPart').replaceChildren(...projects.map(k=>new Option(k,k)));
  $('cartPartLabel').hidden=projects.length===1;
  $('cartPart').onchange();
  $('cartName').value=incomingCart.sender;
  $('cartScope').replaceChildren(new Option('Choose a project',''),...scopes.map(k=>new Option(k,k)));
  if(scopes.length===1)$('cartScope').value=scopes[0];
  $('cartError').textContent='';$('cartStatus').textContent='';
  $('cartDialog').showModal()
}
$('cartClose').onclick=()=>$('cartDialog').close();
$('cartDialog').onclose=()=>{
 if(incomingCart)cartPost({action:'cancel',token:incomingCart.token}).catch(()=>{});
 incomingCart=null;$('cartName').value=''
};
$('cartForm').onsubmit=async event=>{
 event.preventDefault();
 const contributor=$('cartName').value.trim(),scope=$('cartScope').value;
 $('cartAdd').disabled=true;
 try{
  await cartPost({action:'add',token:incomingCart.token,contributor,scope,project:$('cartPart').value,confirmed:true});
  incomingCart=null;$('cartDialog').close();
  await loadCarts('Added to '+scope+'. Ask your agent “What did '+contributor+' try, what failed, and why? Cite the shared history.”')
 }catch{$('cartError').textContent='Check the name and project or reopen the copy. If already added, remove the old copy before changing its label.'}
 finally{$('cartAdd').disabled=false}
};
