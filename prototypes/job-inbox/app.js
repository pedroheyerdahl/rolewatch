(() => {
  'use strict';
  const shapes = {
    inbox:'<path d="m3 13 4-8h10l4 8v6H3z"/><path d="M3 13h5l2 3h4l2-3h5"/>',
    applications:'<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M8 7V4h8v3M3 12c5 3 13 3 18 0"/>',
    screened:'<path d="M3 5h18l-7 8v6l-4 2v-8z"/>',skipped:'<path d="m6 5 8 7-8 7zM18 5v14"/>',
    setup:'<path d="M4 6h7m5 0h4M4 12h2m5 0h9M4 18h10m5 0h1"/><circle cx="13" cy="6" r="2.3"/><circle cx="8.5" cy="12" r="2.3"/><circle cx="16.5" cy="18" r="2.3"/>',
    search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/>',info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.3"/>',
    arrow:'<path d="M4 12h15m-6-6 6 6-6 6"/>',close:'<path d="m6 6 12 12M18 6 6 18"/>',
    check:'<path d="m4 12 5 5L20 6"/>',pin:'<path d="M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 1 1 14 0z"/><circle cx="12" cy="10" r="2"/>',
    pay:'<rect x="2" y="5" width="20" height="14" rx="3"/><circle cx="12" cy="12" r="3"/>',
    page:'<path d="M5 3h10l4 4v14H5zM14 3v5h5M8 12h8m-8 4h6"/>',
    layers:'<path d="m2 9 10-6 10 6-10 5zM3 13l9 5 9-5m-18 4 9 5 9-5"/>',
    menu:'<path d="M3 6h18M3 12h18M3 18h18"/>',refresh:'<path d="M20 9a8 8 0 1 0 .2 6M20 3v6h-6"/>',
    back:'<path d="M20 12H4m6-6-6 6 6 6"/>', flag:'<path d="M4 4v16m0-15c5-3 8 3 15 0v9c-7 3-10-3-15 0"/>'
  };
  const icon = key => '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">'+shapes[key]+'</svg>';
  const esc = text => String(text ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const pages = {inbox:'Job inbox', applications:'Applications', screened:'Screened out', skipped:'Skipped', setup:'Search setup'};
  const tabs = {preferences:'Search brief',experience:'Résumé & skills',activity:'Search activity'};
  const blurbs = {inbox:'Review the roles your search brought back.',applications:'Track where each application stands.',screened:'Inspect roles Rolewatch set aside and return them to your inbox.',skipped:'Revisit roles you chose to pass on.',setup:'Describe the roles you want and add the skills you bring.'};
  const main = document.querySelector('main'), rail=document.querySelector('#rail'), dialog=document.querySelector('dialog');
  const decisionPrefix='rolewatch-preview-decision-v2:';
  // Read the earlier shared history until a role first gets its own record.
  let legacy={};
  try { legacy=JSON.parse(localStorage.getItem('rolewatch-preview-decisions-v1')) || {}; } catch {}
  function readDecision(id){
    const stored=localStorage.getItem(decisionPrefix+id);
    const decision=stored===null ? legacy[id] : JSON.parse(stored);
    return decision?.queue==='saved' ? {...decision,queue:'inbox'} : decision || null;
  }
  const edits=Object.fromEntries(window.demoJobs.map(({id})=>[id,readDecision(id)]));
  let page,tab,inboxStatusFilter,selected,phoneDetail=false,search='',sorting='recommended',filters={},undo=null,noticeTimer;
  const roles=()=>window.previewMatch.apply(window.demoJobs,edits);
  const ageLabel=job=>job.age===0?'Today':job.age===1?'1d ago':job.age+'d ago';
  const tile=j=>'<span class="tile" aria-hidden="true" style="background:'+esc(j.color)+'">'+esc(j.mark)+'</span>';
  const $=s=>document.querySelector(s);
  function navigate(p,t){const h='#'+p+(p==='setup'?'/'+(t||'preferences'):''); if(location.hash!==h){history.pushState(null,"",h);route();}else{rail.classList.remove('open'); render();}}
  function route(){
    document.getElementById('feedback-dialog')?.close();
    const [p,t]=location.hash.slice(1).split('/');
    page=Object.hasOwn(pages,p)?p:'inbox';if(p==='inbox'&&t==='saved')history.replaceState(null,'','#inbox');inboxStatusFilter='all';tab=Object.hasOwn(tabs,t)?t:'preferences';
    filters={};search='';sorting=page==='inbox'?'recommended':'newest';selected=null;phoneDetail=false;
    rail.classList.remove('open'); if(dialog.open)dialog.close();render();window.scrollTo(0,0);
  }
  function notify(msg,action,addReason){
    clearTimeout(noticeTimer);const toast=$('#toast');toast.textContent=msg;
    if(addReason){const a=document.createElement('button');a.textContent='Add reason';a.onclick=addReason;toast.append(a);}
    if(action){const b=document.createElement('button');b.textContent='Undo';b.onclick=action;toast.append(b);}
    noticeTimer=setTimeout(()=>toast.replaceChildren(),8000);
  }
  function monitorCard(activity){
    return '<button class="monitor '+(activity.needsAttention?'alert-monitor':'healthy-monitor')+'" data-nav="setup" data-tab="activity"><i class="live-dot '+(activity.needsAttention?'warn':'')+'"></i><span><b>'+esc(activity.status)+'</b><small>'+esc(activity.detail)+'</small></span>'+icon('arrow')+'</button>';
  }
  function railContent(){
    const jobs=roles();
    const nav=(id,count)=>'<button class="navitem '+(page===id?'current':'')+'" '+(page===id?'aria-current="page"':'')+' data-nav="'+id+'">'+icon(id)+pages[id]+(count?'<span class="navcount">'+jobs.filter(j=>j.queue===id).length+'</span>':'')+'</button>';
    const activity=window.demoActivitySummary();
    rail.innerHTML='<div class="brand"><span class="brandmark"><i></i></span>Rolewatch</div><nav aria-label="Workspace"><p class="nav-title">Workspace</p>'+nav('inbox',true)+nav('applications',true)+nav('screened',true)+nav('skipped',true)+'<hr class="navline">'+nav('setup',false)+'<button class="navitem" data-action="screen-signals">'+icon('layers')+'Screening feedback</button></nav>'+(page==='inbox'?'':'<div class="rail-foot">'+monitorCard(activity)+'</div>');
  }
  const states = {
    ready:['Ready to review','green'], check:['Needs a closer look','amber'], restored:['Restored','teal'],
    screened:['Screened out','red'], skipped:['Skipped','slate'],
    Submitted:['Applied','blue'], Interviewing:['Interviewing','violet'], Offer:['Offer','green'], Rejected:['Rejected','red']
  };
  function status(j){
    if(j.queue==='applications')return j.stage;
    if(j.queue!=='inbox')return j.queue;
    if(j.restored)return 'restored';
    return j.eligibility==='Unclear'||j.evaluation.pay==='unknown'?'check':'ready';
  }
  function badge(j){const [label,tone]=states[status(j)]||['Unknown','slate'];return '<span class="state-badge tone-'+tone+'">'+esc(label)+'</span>';}
  function statusFilter(){
    const inbox=roles().filter(job=>job.queue==='inbox');
    const options=['ready','check','restored'].map(key=>{
      const count=inbox.filter(job=>status(job)===key).length;
      return '<option value="'+key+'">'+esc(states[key][0])+' ('+count+')</option>';
    });
    return '<label class="inbox-status">Status <select id="inbox-status"><option value="all">All statuses ('+inbox.length+')</option>'+options.join('')+'</select></label>';
  }
  function visibleJobs(){
    const query=search.trim().toLowerCase();
    const list=roles().filter(j=>j.queue===page && (page!=='inbox'||inboxStatusFilter==='all'||status(j)===inboxStatusFilter) && (!query||(j.title+' '+j.company).toLowerCase().includes(query)) &&
      (!filters.eligibility||j.eligibility===filters.eligibility) && (!filters.pay||(j.pay==='Undisclosed')===(filters.pay==='Undisclosed')) &&
      (!filters.age||j.age<=Number(filters.age)) && (!filters.stage||j.stage===filters.stage));
    return list.sort(sorting==='newest'?(a,b)=>a.age-b.age:(a,b)=>b.rank-a.rank||a.age-b.age);
  }
  function render(){
    document.title=pages[page]+' · Rolewatch preview';railContent();
    main.innerHTML='<header class="topbar"><div class="crumb"><button class="iconbtn mobile-nav" aria-label="Toggle navigation" aria-expanded="false" data-action="menu">'+icon('menu')+'</button><span>Personal workspace</span><i>/</i><b>'+pages[page]+'</b></div><span class="demo-label">Preview · Sample jobs</span></header><div class="wrap"><div class="hero"><div><h1>'+pages[page]+'</h1><p>'+blurbs[page]+'</p></div>'+(page==='inbox'?'<div class="run-tools">'+monitorCard(window.demoActivitySummary())+'<button class="secondary" data-action="run">'+icon('refresh')+'Run search</button></div>':'')+'</div><div id="content"></div></div>';
    if(page==='setup'){
      $('#content').innerHTML='<nav class="tabs" aria-label="Search setup">'+Object.entries(tabs).map(([id,name])=>'<button '+(id===tab?'class="current" aria-current="page"':'')+' data-nav="setup" data-tab="'+id+'">'+name+'</button>').join('')+'</nav>'+(tab==='preferences'?window.roleBrief.render():tab==='experience'?window.profileSkills.render():window.renderSetup('activity'));
      if(tab==='preferences')window.roleBrief.bind();else if(tab==='experience')window.profileSkills.bind();else window.bindSetup('activity');return;
    }
    $('#content').innerHTML='<div class="toolbar"><label class="searchbox">'+icon('search')+'<input type="search" aria-label="Search titles or companies" placeholder="Search titles or companies" value="'+esc(search)+'"></label>'+(page==='inbox'?statusFilter():'')+'<button class="chipbtn" data-action="filters">'+icon('setup')+'Filters</button><div class="sort"><label for="order">Sort by</label><select id="order">'+(page==='inbox'?'<option value="recommended">Recommended</option>':'')+'<option value="newest">Newest posting</option></select>'+(page==='inbox'?'<button class="smallbtn ranking-link" data-action="ranking" aria-label="Ranking history">'+icon('info')+'Ranking history</button>':'')+'</div></div><div id="pills"></div><div id="workspace" class="workspace"></div>';
    if(page==='inbox'){$('#inbox-status').value=inboxStatusFilter;$('#inbox-status').onchange=e=>{inboxStatusFilter=e.target.value;selected=null;phoneDetail=false;drawJobs();};}
    $('#order').value=sorting;$('#order').onchange=e=>{sorting=e.target.value;selected=null;drawJobs();};
    $('.searchbox input').oninput=e=>{search=e.target.value;selected=null;phoneDetail=false;drawJobs();};drawJobs();
  }
  function filterLabels(){return Object.entries(filters).map(([k,v])=>[k,k==='age'?'Last '+v+' days':k==='eligibility'?'Work location · '+v:k==='pay'?'Pay · '+v:v]);}
  function drawJobs(){
    const list=visibleJobs();const selectedJob=list.find(j=>j.id===selected)||list[0];selected=selectedJob?.id;
    $('.wrap').classList.toggle('mobile-detail',phoneDetail&&!!selectedJob);
    const pills=filterLabels();
    const filtered=search||pills.length||(page==='inbox'&&inboxStatusFilter!=='all');$('#pills').innerHTML=pills.length?'<div class="pills">'+pills.map(([k,v])=>'<button data-clear="'+k+'" aria-label="Remove '+esc(v)+' filter">'+esc(v)+' ×</button>').join('')+'</div>':'';
    $('#workspace').innerHTML='<section class="rolelist" aria-label="Jobs"><div class="listcap"><span>'+list.length+' '+(list.length===1?'role':'roles')+'</span><span>'+(sorting==='recommended'?'Recommended order':'Newest first')+'</span></div>'+
    list.map(j=>'<button class="role '+(j.id===selected?'selected':'')+'" data-job="'+j.id+'" aria-pressed="'+(j.id===selected)+'"><span class="row">'+tile(j)+esc(j.company)+'<span class="age">'+ageLabel(j)+'</span></span><strong>'+esc(j.title)+'</strong><span class="meta">'+esc(j.geo)+' · '+esc(j.pay)+'</span>'+
    '<span class="role-state">'+badge(j)+'</span>'+'</button>').join('')+
    (!list.length?'<div class="empty"><h3>No roles here</h3><p>'+(filtered?'Try clearing your search or filters.':'Roles will appear here as you review them.')+'</p>'+(filtered?'<button class="secondary" data-action="clear">Clear search and filters</button>':'')+'</div>':'')+'</section><article class="detail" aria-label="Role details">'+(selectedJob?detail(selectedJob):'<p class="empty">Select a role to see its details.</p>')+'</article>';
  }
  function detail(j){
    const screened=j.queue==='screened',recover=screened||j.queue==='skipped',application=j.queue==='applications';
    const button=(key,label,style='secondary',glyph='')=>'<button class="'+style+'" data-action="'+key+'">'+(glyph?icon(glyph):'')+label+'</button>';
    const decisionButtons=(action,label,style)=>'<div class="split-decision">'+button(action,label,style)+'<button class="'+style+' reason-trigger" data-action="'+action+'-reason" aria-label="'+label+' with a reason" title="'+label+' with a reason">▾</button></div>';
    const latest=j.feedbackHistory?.at(-1);
    const feedback=latest?'<div class="decision-note"><strong>'+esc(latest.action==='skip'?'Your skip':'Your restore')+'</strong><span>'+esc(latest.reason?window.screenFeedback.label(latest.reason,latest.originCountry):'No reason recorded')+'</span>'+button('edit-reason',latest.reason?'Edit reason':'Add reason','smallbtn')+'</div>':'';
    const fact=(key,label,quote,tag,warn)=>'<div class="factrow"><div>'+icon(key)+'<b>'+label+'</b>'+(tag?'<span class="tag '+(warn?'warn':'')+'">'+esc(tag)+'</span>':'')+'</div><p>“'+esc(quote)+'”</p></div>';
    return button('back','Back to roles','textbtn backlink','back')+'<div class="detail-company">'+tile(j)+esc(j.company)+badge(j)+'</div><h2 tabindex="-1">'+esc(j.title)+'</h2><div class="detail-meta"><span>'+esc(j.geo)+'</span>·<span>'+esc(j.pay)+(j.pay==='Undisclosed'?' pay':' / year')+'</span>·<span>'+ageLabel(j)+'</span></div>'+
    '<div class="actions">'+(recover?decisionButtons('restore','Restore to inbox','primary'):button('posting','View posting','primary','page'))+(recover?button('posting','View posting'):application?'<label>Stage <select class="stage-select" aria-label="Application stage">'+['Submitted','Interviewing','Offer','Rejected'].map(s=>'<option '+(j.stage===s?'selected':'')+'>'+s+'</option>').join('')+'</select></label>':button('apply','Mark applied')+button('skip','Skip','secondary'))+'</div>'+feedback+
    '<div class="callout '+(screened?'warn':'')+'"><strong>'+icon(screened?'flag':'layers')+(screened?'Why it was screened out':'Work in this role')+'</strong><p>'+esc(screened?j.reason:j.fit)+'</p></div>'+
    '<div class="facts-head"><h3>From the posting</h3><button class="smallbtn" data-nav="setup">Edit search brief '+icon('arrow')+'</button></div>'+fact('pin','Working from '+esc(window.roleBrief.countryName(j.residence)),j.placeEvidence,j.eligibility,j.eligibility!=='Confirmed')+fact('pay','Compensation',j.payEvidence,j.pay==='Undisclosed'?'Undisclosed':'USD / year',j.pay==='Undisclosed')+
    '<div class="factrow"><div>'+icon('applications')+'<b>Employer headquarters</b></div><p>'+esc(window.roleBrief.countryName(j.employerCountry))+'</p></div>'+
    '<details class="disclosure" open><summary>Match with your search</summary><p><b>Search brief</b> · '+esc([...j.titles,...j.desired].join(', ')||'No exact target phrase found in this sample role.')+'</p><p><b>Skills on your profile</b> · '+esc(j.knownSkills.join(', ')||'No listed skills overlap yet.')+'</p>'+(j.missing.length?'<p><b>Other skills in the posting</b> · '+esc(j.missing.join(', '))+'</p>':'')+'</details>'+
    (j.restored&&j.originalReason?'<details class="disclosure"><summary>Original screening decision</summary><p>'+esc(j.originalReason)+'</p></details>':'')+
    '<details class="disclosure"><summary>Job description</summary>'+paragraphs(j.description)+'</details>';
  }
  function paragraphs(value){return value.split('\n\n').map(p=>'<p>'+esc(p)+'</p>').join('');}
  function openDialog(title,body){
    dialog.innerHTML='<header><h2 id="dialog-title">'+title+'</h2><button class="iconbtn" data-action="dismiss" aria-label="Close dialog">'+icon('close')+'</button></header>'+body;dialog.showModal();
  }
  function filterDialog(){
    const field=(key,label,pairs)=>'<label class="field">'+label+'<select name="'+key+'"><option value="">Any</option>'+pairs.map(([v,n])=>'<option value="'+v+'" '+(filters[key]===v?'selected':'')+'>'+n+'</option>').join('')+'</select></label>';
    const options=a=>a.map(s=>[s,s]);openDialog('Filter these roles','<form id="filterForm">'+field('eligibility','Work location eligibility',options(['Confirmed','Unclear','Excluded']))+field('pay','Pay disclosure',options(['Published','Undisclosed']))+field('age','Posting date',[['7','Last 7 days'],['30','Last 30 days']])+(page==='applications'?field('stage','Application stage',options(['Submitted','Interviewing','Offer','Rejected'])):'')+'<div class="actions"><button class="primary">Show roles</button><button type="button" class="textbtn" data-action="resetFilters">Clear filters</button></div></form>');
    $('#filterForm').onsubmit=e=>{e.preventDefault();filters=Object.fromEntries([...new FormData(e.target)].filter(([,v])=>v));selected=null;phoneDetail=false;dialog.close();render();document.querySelector('[data-action="filters"]').focus();};
  }
  async function writeDecision(id,expected,next){
    const key=decisionPrefix+id;
    // Check and write together so a stale confirmation or Undo cannot replace a later edit.
    return navigator.locks.request(key,()=>{
      const current=readDecision(id);
      if(JSON.stringify(current)!==JSON.stringify(expected)){
        edits[id]=current;
        render();
        notify('This role changed in another tab. Review its latest decision.');
        return false;
      }
      localStorage.setItem(key,JSON.stringify(next));
      edits[id]=next;
      return true;
    });
  }
  function editReason(id,key){
    const j=roles().find(job=>job.id===id), history=j.feedbackHistory||[], entry=history.find(item=>item.key===key);
    if(!entry)return;
    const previous=edits[id];
    window.screenFeedback.prompt(entry.action,{...j,...entry.evidence,reason:entry.evidence.screeningReason,placeEvidence:entry.evidence.locationQuote,payEvidence:entry.evidence.payQuote,sourceQueue:entry.sourceQueue,feedback:entry},entry.reason,async code=>{
      const next={...previous,feedbackHistory:history.map(item=>item.key===key?{...item,reason:code}:item)};
      if(!await writeDecision(id,previous,next))return;
      if(undo?.id===id && undo.expected===previous)undo.expected=next;
      render();notify(code?'Reason saved':'Reason removed',undo?.id===id?undo.revert:undefined);
    });
  }
  function feedbackRows(){return roles().flatMap(j=>(j.feedbackHistory||[]).map(feedback=>({...j,feedback})));}
  async function record(id,patch,msg,entry,previous=edits[id]){
    const next={...previous,...patch};
    if(entry)next.feedbackHistory=[...(previous?.feedbackHistory||[]),entry];
    if(!await writeDecision(id,previous,next))return;
    phoneDetail=false;render();
    const last={id,expected:next,revert:async ()=>{
      if(undo!==last || !await writeDecision(id,last.expected,previous))return;
      undo=null;selected=id;render();notify('Decision undone');
    }};
    undo=last;notify(msg,last.revert,entry&&!entry.reason?()=>editReason(id,entry.key):undefined);
  }
  function decide(j,action,reason,previous=edits[j.id]){
    const isSkip=action==='skip';
    const entry={key:crypto.randomUUID(),action,reason,sourceQueue:j.queue,originCountry:window.roleBrief.countryName(j.residence),
      time:new Date().toISOString(),evidence:{screeningStatus:status(j),screeningReason:j.reason,locationQuote:j.placeEvidence,payQuote:j.payEvidence,employerCountry:j.employerCountry}};
    const patch=isSkip?{queue:'skipped'}:{queue:'inbox',restored:true,originalReason:j.queue==='screened'?j.reason:j.originalReason};
    record(j.id,patch,isSkip?'Moved to Skipped':'Restored to Job inbox',entry,previous);
  }
  document.addEventListener('change',e=>{if(e.target.matches('.stage-select'))record(selected,{stage:e.target.value},'Application stage updated');});
  document.addEventListener('click',e=>{
    const b=e.target.closest('button');if(!b)return;
    if(b.hasAttribute('data-nav')){navigate(b.dataset.nav,b.dataset.tab);return;}
    if(b.dataset.job){selected=b.dataset.job;phoneDetail=true;drawJobs();if(matchMedia('(max-width:650px)').matches){$('.detail h2').focus();}else{$('[data-job="'+selected+'"]').focus({preventScroll:true});}return;}
    if(b.dataset.clear){delete filters[b.dataset.clear];selected=null;render();return;}
    const j=roles().find(job=>job.id===selected);
    switch(b.dataset.action){
      case 'menu':b.setAttribute('aria-expanded',String(rail.classList.toggle('open')));break;
      case 'clear':search='';filters={};inboxStatusFilter='all';render();break;
      case 'filters':filterDialog();break;
      case 'resetFilters':for(const el of $('#filterForm').querySelectorAll('select'))el.value='';break;
      case 'dismiss':dialog.close();break;
      case 'back':phoneDetail=false;drawJobs();$('[data-job="'+selected+'"]')?.focus();break;
      case 'run':window.runDemoSearch();notify('Sample search completed. Activity updated.');break;
      case 'apply':record(j.id,{queue:'applications',stage:'Submitted'},'Recorded as applied');break;
      case 'restore':decide(j,'restore',null);break;
      case 'skip':case 'restore-reason':{
        const action=b.dataset.action.split('-')[0];
        const previous=edits[j.id];
        window.screenFeedback.prompt(action,{...j,pendingDecision:true,sourceQueue:j.queue,feedback:{sourceQueue:j.queue,originCountry:window.roleBrief.countryName(j.residence)}},null,reason=>decide(j,action,reason,previous));break;
      }
      case 'edit-reason':editReason(j.id,j.feedbackHistory.at(-1).key);break;
      case 'posting':openDialog('Sample posting','<p><b>'+esc(j.title)+' · '+esc(j.company)+'</b></p>'+paragraphs(j.description)+'<p>“'+esc(j.workEvidence)+'”</p><hr><p>Fictional '+esc(j.source)+' listing. The live interface would open the employer’s posting here.</p>');break;
      case 'feedback-brief':dialog.close();navigate('setup','preferences');break;
      case 'feedback-summary':dialog.close();window.openScreenFeedback();break;
      case 'screen-signals':rail.classList.remove('open');window.openScreenFeedback();break;
      case 'ranking':openDialog('Ranking history','<p>Rolewatch learns which titles you tend to apply to and which you skip. The live app uses those patterns to order eligible jobs. This preview orders its sample roles by target titles, desired work, matching skills and target pay.</p><div class="numbers"><div><b>97</b><small>Applications</small></div><div><b>109</b><small>Explicit skips</small></div></div><h3>How did it order past inbox roles?</h3><p>Among 57 roles previously shown to you, the learned order put an applied role ahead of a skipped one in <strong>51.4%</strong> of comparisons. Ordering by when Rolewatch first saw a role scored <strong>33.4%</strong> on the same measure.</p><details class="disclosure"><summary>Where the numbers come from</summary><p>Snapshot of your Rolewatch history on 23 November. Employers were held out of training for evaluation. Ties earned half credit. This measures past ordering. Location eligibility and screening decisions are evaluated separately. Only applications and explicit skips count. Sample decisions in this preview stay local.</p></details><div class="actions"><button class="secondary" data-action="feedback-summary">View screening feedback</button></div>');break;
    }
  });
  window.briefChanged=railContent;
  window.refreshView=render;
  window.openScreenFeedback=()=>openDialog('Screening feedback',window.screenFeedback.renderSummary(feedbackRows())+'<div class="actions"><button class="secondary" data-action="feedback-brief">Edit search brief</button></div>');
  window.addEventListener('storage',event=>{
    if(event.storageArea!==localStorage || !event.key?.startsWith(decisionPrefix))return;
    const id=event.key.slice(decisionPrefix.length);
    edits[id]=readDecision(id);
    const prompt=document.getElementById('feedback-dialog');
    if(prompt?.dataset.jobId===id)prompt.close();
    if(page==='setup')railContent();else render();
  });
  window.addEventListener('hashchange',route);route();
})();
