import { useEffect, useMemo, useState } from 'react';
import './EvidenceWorkspace.css';
import EvidenceGlobe from './EvidenceGlobe';
import ReviewQueue from './ReviewQueue';
import WatchActions from './WatchActions';
import OfflineWorkspace from './OfflineWorkspace';
import OperationsDesk from './OperationsDesk';
import ResearchDesk from './ResearchDesk';
import DeliveryAssurance from './DeliveryAssurance';
import { countryCatalog } from './watchOverview';
import { investigationRecords } from './evidenceGeography';
import { recordCountry } from './watchOverview';
import { analysisRequest } from './evidenceRequest';
import './WorldWorkbench.css';

const specimens = {
  open: { label: 'Documented open procedure', method: 'open', amount: 1000000 },
  direct: { label: 'Direct award above threshold', method: 'direct', amount: 1000000 },
  thin: { label: 'Sparse record', thin: true },
};

function specimen(key, currency) {
  if (specimens[key].thin) return { ocid: 'synthetic-sparse-001' };
  const { method, amount } = specimens[key];
  return {
    ocid: `synthetic-${key}-001`,
    buyer: { name: 'Illustrative public authority', id: 'EXAMPLE-BUYER', address: { countryName: 'United States' } },
    tender: { id: 'EXAMPLE-TENDER', title: 'Illustrative medical supply contract',
      deliveryLocations: [{ description: 'Fictional example delivery site / Washington, DC', geometry: { type: 'Point', coordinates: [-77.04, 38.9] } }],
      mainProcurementCategory: 'goods', procurementMethod: method, numberOfTenderers: method === 'open' ? 5 : 1,
      value: { amount, currency },
      tenderPeriod: { startDate: '2025-01-01T00:00:00Z', endDate: '2025-02-01T00:00:00Z' } },
    awards: [{ id: 'EXAMPLE-AWARD', date: '2025-02-15T00:00:00Z',
      value: { amount, currency }, suppliers: [{ name: 'Illustrative supplier', id: 'EXAMPLE-SUPPLIER', location: { description: 'Fictional supplier site / Rotterdam', geometry: { type: 'Point', coordinates: [4.48, 51.92] } } }] }],
  };
}

async function getJSON(path, options, preserveText = false) {
  const response = await fetch(path, options);
  const text = await response.text();
  const body = JSON.parse(text);
  if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail || body));
  return preserveText ? { body, text } : body;
}

function download(value, name) {
  const url = URL.createObjectURL(new Blob([typeof value === 'string' ? value : JSON.stringify(value, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url; link.download = name; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Preserve API number serialization: JSON.stringify would turn 1.0 into 1
// and can round large integers, invalidating canonical receipt hashes.
function packetText(run) {
  return `{"request":${JSON.stringify(run.request)},"input_origin":${JSON.stringify(run.input_origin)},"filename":${JSON.stringify(run.filename)},"response":${run.responseText}}`;
}

const title = value => String(value || 'Not assessed').replaceAll('_', ' ');

export default function EvidenceWorkspace() {
  const [tab, setTab] = useState(()=>window.location.hash==='#offline'?'offline':window.location.hash==='#queue'?'queue':window.location.hash==='#money'?'money':window.location.hash==='#connections'?'connections':window.location.hash==='#research'?'research':window.location.hash==='#operations'?'operations':window.location.hash==='#delivery'?'delivery':'review');
  const [opened,setOpened]=useState({review:true,operations:window.location.hash==='#operations',research:window.location.hash==='#research',delivery:window.location.hash==='#delivery'});
  const [assuranceRefresh,setAssuranceRefresh]=useState(0);
  const [queueOverview,setQueueOverview]=useState(null);
  const [queueError,setQueueError]=useState(false),[queueRequest,setQueueRequest]=useState(null);
  function openQueue(unassigned=false){setQueueRequest({unassigned,token:Date.now()});setTab('queue')}
  const [deliverySelection,setDeliverySelection]=useState(null),[operationSelection,setOperationSelection]=useState(null);
  function openDelivery(item){if(item)setDeliverySelection({id:item.id,token:Date.now()});setTab('delivery')}
  function openOperations(item){if(item)setOperationSelection({id:item.id,token:Date.now()});setTab('operations')}
  const [investigationContext,setInvestigationContext]=useState(null);
  const [inquiry,setInquiry]=useState('');
  useEffect(()=>{setOpened(v=>({...v,[tab]:true}));history.replaceState(null,'',tab==='review'?'#watch':`#${tab}`)},[tab]);
  useEffect(()=>{function change(){const value=window.location.hash.slice(1);setTab(['offline','queue','money','connections','delivery','research','operations','method','assurance'].includes(value)?value:'review')}window.addEventListener('hashchange',change);return()=>window.removeEventListener('hashchange',change)},[]);
  function investigate(context){setInvestigationContext({...context,id:Date.now()});setTab('research')}
  const [country, setCountry] = useState(()=>countryCatalog.find(c=>c.code===new URLSearchParams(location.search).get('country'))||null);
  useEffect(()=>{const url=new URL(location.href);country?url.searchParams.set('country',country.code):url.searchParams.delete('country');history.replaceState(null,'',url)},[country?.code]);
  useEffect(()=>{
    const controller=new AbortController();let revision=0;
    setQueueOverview(null);setQueueError(false);
    async function update(){
      if(document.hidden)return;
      const current=++revision;
      try{const response=await fetch('/workbench/review-queue?limit=1&country='+encodeURIComponent(country?.code||''),{signal:controller.signal});if(!response.ok)throw new Error();const data=await response.json();if(!controller.signal.aborted&&current===revision){setQueueOverview(data);setQueueError(false)}}
      catch(e){if(!controller.signal.aborted&&current===revision)setQueueError(true)}
    }
    update();const timer=setInterval(update,30000);document.addEventListener('visibilitychange',update);
    return()=>{controller.abort();clearInterval(timer);document.removeEventListener('visibilitychange',update)};
  },[country?.code,assuranceRefresh]);
  const [deskPanel, setDeskPanel] = useState(null);
  const inspect = index => { setSelected(index); setDeskPanel('inspector'); };
  const [importOpen, setImportOpen] = useState(false);
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all');
  const [profiles, setProfiles] = useState([]);
  const [profile, setProfile] = useState('us_federal');
  const [assurance, setAssurance] = useState(null);
  const [connection, setConnection] = useState('Connecting');
  const [offlinePolicy,setOfflinePolicy]=useState(false);
  useEffect(()=>{const c=new AbortController();fetch('/offline/status',{signal:c.signal}).then(r=>r.ok?r.json():null).then(d=>{if(d)setOfflinePolicy(d.offline_policy)}).catch(()=>{});return()=>c.abort()},[]);
  const [input, setInput] = useState(JSON.stringify(specimen('direct', 'USD'), null, 2));
  const [origin, setOrigin] = useState('Synthetic example');
  const [budget, setBudget] = useState('');
  const [run, setRun] = useState(null);
  const [selected, setSelected] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [uploadName, setUploadName] = useState('');

  useEffect(() => {
    if (!importOpen) return;
    const previous = document.activeElement;
    const oldOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    document.querySelector('.ev-close-import')?.focus();
    function trap(event) {
      if (event.key !== 'Tab') return;
      const controls = [...document.querySelectorAll('.ev-input button:not(:disabled), .ev-input select:not(:disabled), .ev-input textarea:not(:disabled), .ev-input input:not(:disabled)')].filter(el => el.getClientRects().length);
      const first = controls[0], last = controls.at(-1);
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    }
    document.addEventListener('keydown', trap);
    return () => { document.body.style.overflow = oldOverflow; document.removeEventListener('keydown', trap); previous?.focus(); };
  }, [importOpen]);

  useEffect(() => {
    let active = true;
    Promise.all([getJSON('/profiles'), getJSON('/assurance')]).then(([p, a]) => {
      if (!active) return;
      setProfiles(p.profiles); setAssurance(a); setConnection('API connected');
    }).catch(() => { if (active) setConnection('API unavailable'); });
    return () => { active = false; };
  }, []);

  function loadExample(key) {
    const currency = profiles.find(p => p.name === profile)?.currency || 'USD';
    setInput(JSON.stringify(specimen(key, currency), null, 2));
    setOrigin('Synthetic example'); setUploadName(''); setError(''); setRun(null);
  }

  async function upload(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) { setError('Choose a JSON file smaller than 2 MB.'); return; }
    try {
      const text = await file.text(); JSON.parse(text);
      setInput(text); setUploadName(file.name); setOrigin('User-supplied record'); setError(''); setRun(null);
    } catch { setError('The file is not valid JSON.'); }
    event.target.value = '';
  }

  async function analyze() {
    setError(''); setBusy(true); setRun(null);
    try {
      const payload = JSON.parse(input);
      const { path, request } = analysisRequest(payload, profile, budget);
      const { body: response, text: responseText } = await getJSON(path, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(request),
      }, true);
      setRun({ request, response, responseText, input_origin: origin, filename: uploadName || null }); setSelected(0); setImportOpen(false); setDeskPanel('inspector');
    } catch (e) { setError(e.message || 'Analysis could not complete.'); }
    finally { setBusy(false); }
  }

  const records = useMemo(()=>investigationRecords(run),[run]);
  const visibleRecords = records.filter(r => (!country || recordCountry(r.record)?.code === country.code) && `${r.label} ${r.result.ocid}`.toLowerCase().includes(search.toLowerCase()) && (filter === 'all' || (filter === 'findings' ? r.findings > 0 : !r.location)));
  const results = run ? (run.response.results || [run.response]) : [];
  const result = results[selected];
  const findings = result?.structure?.contradictions || [];
  const scoring = result?.structural_scoring;
  const quality = result?.ingestion_quality;
  const metadata = run?.response.threshold_metadata;

  return <div className={`evidence-app ev-cockpit ${tab!=='review'?'has-dock':''}`}>
    <header className="ev-header">
      <a className="ev-brand" href={import.meta.env.BASE_URL} aria-label="SUNLIGHT home"><span className="ev-sun" />SUNLIGHT<span className="ev-edition">THE GLOBAL HUMANITARIAN WATCH</span></a>
      <button aria-label="Offline workspace" className="ev-offline-access" onClick={()=>setTab('offline')}>{offlinePolicy?'Offline mode':'Offline workspace ↗'}</button>
      <span className={`ev-connection ${connection === 'API connected' ? 'connected' : ''}`}><i />{connection}</span>
    </header>
    <main className="ev-main">
      <nav className="ev-tabs" aria-label="Workspace sections">
        <a href="/watch-engine/ui">Subject ledger and watch health</a>
        {[['review', 'Global watch'], ['queue','Review queue'], ['money','Monetary atlas'], ['connections','Flow tracking'], ['delivery','Delivery assurance'], ['research', 'Investigate'], ['operations', 'Records & review'], ['method', 'Method & interpretation'], ['assurance', 'Capabilities & readiness']].map(([id, label]) => <button key={id} aria-pressed={tab === id} onClick={() => setTab(tab===id?'review':id)}><span aria-hidden="true" className="ev-tool-symbol">{{review:'◎',queue:'☷',money:'＄',connections:'⇄',delivery:'⇢',research:'⌕',operations:'▤',method:'≡',assurance:'◈'}[id]}</span>{label}</button>)}
        <button aria-pressed={deskPanel === 'register'} onClick={() => {setTab('review');setDeskPanel(tab === 'review' && deskPanel === 'register' ? null : 'register')}}>Session record register</button>
        <button aria-pressed={deskPanel === 'inspector'} onClick={() => {setTab('review');setDeskPanel(tab === 'review' && deskPanel === 'inspector' ? null : 'inspector')}}>Session evidence inspector</button>
        <button className="ev-import-button" onClick={() => { setTab('review'); setImportOpen(true); }}>+ Import evidence</button>
      </nav>

      <div className="ev-shared-scope"><span>{country?`WATCH SCOPE / ${country.name}`:'WATCH SCOPE / GLOBAL'}</span>{country&&<button onClick={()=>setCountry(null)}>Clear country ×</button>}<form onSubmit={e=>{e.preventDefault();investigate({question:inquiry,country_codes:country?[country.code]:[]})}}><label htmlFor="watch-inquiry">Ask SUNLIGHT</label><input id="watch-inquiry" minLength="8" required value={inquiry} onChange={e=>setInquiry(e.target.value)} placeholder={country?`Investigate a question about ${country.name}…`:'Ask about a country, flow, source or delivery discrepancy…'}/><button>Investigate →</button></form>{tab!=='review'&&<button onClick={()=>setTab('review')}>Close tools ×</button>}</div>
      <div className="ev-tool-dock" role="region" aria-label="Offline tools" hidden={tab!=='offline'}>{opened.offline&&<OfflineWorkspace active={tab==='offline'} onOpen={setTab}/>}</div><div className="ev-tool-dock" role="region" aria-label="Review queue tools" hidden={tab!=='queue'}>{opened.queue&&<ReviewQueue filterRequest={queueRequest} active={tab==='queue'} country={country?.code} refreshToken={assuranceRefresh} onChanged={()=>setAssuranceRefresh(v=>v+1)} onDelivery={openDelivery} onOperations={openOperations} onCountry={code=>setCountry(countryCatalog.find(c=>c.code===code)||null)} onInvestigate={investigate}/>}</div><div className="ev-tool-dock" id="watch-money-dock" role="region" aria-label="Monetary atlas tools" hidden={tab!=='money'}/><div className="ev-tool-dock" id="watch-connection-dock" role="region" aria-label="Flow tracking tools" hidden={tab!=='connections'}><div id="watch-connection-focus"/></div><div className="ev-tool-dock" role="region" aria-label="Records tools" hidden={tab!=='operations'}>{opened.operations&&<OperationsDesk profiles={profiles} scopeCountry={country?.code} selectionRequest={operationSelection} onChanged={()=>setAssuranceRefresh(v=>v+1)}/>}</div>
      <div className="ev-tool-dock" role="region" aria-label="Investigation tools" hidden={tab!=='research'}>{opened.research&&<ResearchDesk embedded context={investigationContext} onOperations={()=>setTab('operations')}/>}</div>
      <div className="ev-tool-dock" role="region" aria-label="Delivery tools" hidden={tab!=='delivery'}>{opened.delivery&&<DeliveryAssurance selectionRequest={deliverySelection} embedded profiles={profiles} active={tab==='delivery'} scopeCountry={country?.code} onInvestigate={investigate} onWatch={code=>{setCountry(countryCatalog.find(c=>c.code===code)||null)}} onChanged={()=>setAssuranceRefresh(v=>v+1)}/>}</div>
      <div className="ev-watch-surface">
        <WatchActions data={queueOverview} error={queueError} country={country?.name} compact={tab!=='review'} onQueue={openQueue} onRecord={item=>item.kind==='delivery'?openDelivery(item):openOperations(item)} onMoney={()=>setTab('money')} onDelivery={()=>setTab('delivery')} onOperations={()=>setTab('operations')} onRetry={()=>setAssuranceRefresh(v=>v+1)}/>
        <div className="ev-workspace">
          <aside className="ev-queue" hidden={deskPanel !== 'register'} aria-label="Record queue"><button className="ev-panel-close" onClick={() => setDeskPanel(null)}>Close register ×</button>
            <div className="ev-queue-title"><span>RECORD REGISTER</span><strong>{records.length.toString().padStart(2, '0')}</strong></div>
            <div className="ev-session-stats"><div><strong>{records.reduce((n, r) => n + r.findings, 0)}</strong><span>Findings</span></div><div><strong>{records.filter(r => !r.location).length}</strong><span>Unlocated</span></div></div>
            <label htmlFor="record-search">Find a record</label><input id="record-search" type="search" placeholder="Title or identifier" value={search} onChange={e => setSearch(e.target.value)}/>
            <label htmlFor="queue-filter">Show</label><select id="queue-filter" value={filter} onChange={e => setFilter(e.target.value)}><option value="all">All records</option><option value="findings">With findings</option><option value="unlocated">Without coordinates</option></select>
            <div className="ev-queue-list">{visibleRecords.map(r => <button key={r.index} className={`ev-queue-record ${selected === r.index ? 'active' : ''}`} aria-pressed={selected === r.index} onClick={() => inspect(r.index)}><span>{r.result.ocid}</span><strong>{r.label}</strong><small>{r.findings} findings · {r.location ? 'Located' : 'Unlocated'}{r.result.errors?.length ? ' · Analysis error' : ''}</small></button>)}</div>
            {!records.length && <div className="ev-queue-empty"><h2>Start with evidence.</h2><p>Import a record or examine a fictional example through the live engine.</p><button onClick={() => setImportOpen(true)}>Supply a record ↗</button></div>}
            {records.length > 0 && visibleRecords.length === 0 && <p className="ev-caption">No records match this filter.</p>}
            <div className="ev-register-note"><span>SESSION SCOPE</span><p>{run ? run.input_origin : 'No records analyzed'}. This register contains only this session’s analysis. Download packets to retain the evidence.</p></div>
          </aside>
          <EvidenceGlobe moneyOpen={tab==='money'} reviewOverview={queueOverview} onReview={()=>openQueue(false)} onDelivery={()=>setTab('delivery')} onMoney={()=>setTab('money')} connectionsOpen={tab==='connections'} onConnections={()=>setTab('connections')} onCloseConnections={()=>setTab('review')} records={records} selected={selected} onSelect={inspect} country={country} onCountry={value => { setCountry(value); setDeskPanel(null); }} origin={run?.input_origin} active={true} onInvestigate={investigate}/>
          {importOpen && <div className="ev-import-overlay" onClick={e => { if (e.target === e.currentTarget) setImportOpen(false); }} onKeyDown={e => { if (e.key === 'Escape') setImportOpen(false); }}>
          <section className="ev-panel ev-input" role="dialog" aria-modal="true" aria-labelledby="ev-import-title">
            <button className="ev-close-import" onClick={() => setImportOpen(false)} aria-label="Close import">Close ×</button>
            <div className="ev-section-title"><span className="ev-step">01</span><h2 id="ev-import-title">Supply a record</h2></div>
            <p>OCDS-shaped JSON, one record or an array of up to 1,000. Examples are fictional inputs; every result comes from the live API.</p>
            <label htmlFor="jurisdiction">Jurisdiction calibration</label>
            <select id="jurisdiction" value={profile} disabled={busy} onChange={e => { setProfile(e.target.value); setRun(null); }}>
              {(profiles.length ? profiles : [{ name: 'us_federal' }]).map(p => <option key={p.name} value={p.name}>{title(p.name)}{p.currency ? ` / ${p.currency}` : ''}</option>)}
            </select>
            <p className="ev-caption">Amounts must match the selected profile currency. SUNLIGHT does not convert currencies.</p>
            <div className="ev-examples">{Object.entries(specimens).map(([key, s]) => <button key={key} disabled={busy} onClick={() => loadExample(key)}>{s.label}</button>)}</div>
            <div className="ev-editor-heading"><label htmlFor="record">Record JSON</label><label className="ev-upload">Open JSON<input type="file" accept="application/json,.json" disabled={busy} onChange={upload} /></label></div>
            <textarea id="record" spellCheck="false" value={input} disabled={busy} onChange={e => { setInput(e.target.value); setOrigin('Edited input; source not authenticated'); setRun(null); }} />
            <div className="ev-input-footer"><span>{origin}{uploadName ? ` / ${uploadName}` : ''}</span><label>Batch capacity<input aria-label="Batch investigation capacity" type="number" min="0" step="1" placeholder="No ceiling" value={budget} disabled={busy} onChange={e => { setBudget(e.target.value); setRun(null); }} /></label></div>
            <button className="ev-primary" disabled={busy || connection !== 'API connected'} onClick={analyze}>{busy ? 'Running analysis...' : 'Analyze supplied evidence'}<span aria-hidden="true">↗</span></button>
            <p className="ev-caption">Submitted records are sent to this deployment's API. Use public or synthetic data until institutional access and data-handling controls are established.</p>
            {error && <div className="ev-error" role="alert">{error}</div>}
          </section>

          </div>}
          <section className="ev-panel ev-results" hidden={deskPanel !== 'inspector'} aria-live="polite" aria-busy={busy}>
            <button className="ev-panel-close" onClick={() => setDeskPanel(null)}>Close inspector ×</button><div className="ev-section-title"><span className="ev-step">EVIDENCE</span><h2>{run ? 'Record inspection' : 'Investigation desk'}</h2></div>
            {!run ? <div className="ev-empty"><span className="ev-empty-mark">◎</span><h3>{busy ? 'Analyzing evidence' : 'From record to review'}</h3><p>Select a record to follow its procedural facts, findings, and assessment limits.</p><ol className="ev-start-steps"><li><strong>Supply</strong> a procurement record.</li><li><strong>Examine</strong> the rules and their basis.</li><li><strong>Retain</strong> a reproducible evidence packet.</li></ol><button className="ev-primary" onClick={() => setImportOpen(true)}>Begin investigation ↗</button><span className="ev-caption">Geography provides context. Findings come from the record.</span></div> : <>
              <div className="ev-result-toolbar"><span className="ev-origin">{run.input_origin}</span><button onClick={() => download(packetText(run), 'sunlight-evidence-packet.json')}>Download evidence packet ↓</button></div>
              {metadata && <div className="ev-batch-summary"><strong>{run.response.total_processed} processed</strong><span>{metadata.recommended_count} recommended / {metadata.deferred_count} deferred / {run.response.total_errors} errors</span>{metadata.boundary_tie?.length > 0 && <p>Equal scores at the capacity boundary. OCID ordering selects work administratively; it adds no evidence of risk.</p>}</div>}
              {results.length > 1 && <><label htmlFor="result-record">Inspect record</label><select id="result-record" value={selected} onChange={e => setSelected(Number(e.target.value))}>{results.map((r, i) => <option key={i} value={i}>{r.ocid}{r.errors.length ? ' / errors' : ''}</option>)}</select></>}
              {result ? <>
                <p className="ev-record-id">{result.ocid}</p>
                <div className="ev-contract-context"><h3>{records[selected]?.label}</h3><p>{records[selected]?.record?.buyer?.name || 'Buyer not supplied'}</p><span>{records[selected]?.location?.label || 'No supported delivery coordinates supplied'}</span></div>
                <div className="ev-verdicts"><div><label>Structural reading</label><strong>{title(result.structure?.verdict)}</strong></div><div><label>Evidence gate</label><strong>{title(result.gate_verdict)}</strong></div><div><label>Normalized fields</label><strong>{quality ? `${quality.fields_present} / ${quality.fields_total}` : 'Not assessed'}</strong></div></div>
                <p className="ev-reading-note">Risk indicators for review. A green gate does not certify integrity; missing inputs may leave rules unassessable.</p>
                {result.errors.length > 0 && <div className="ev-error">{result.errors.join('; ')}</div>}
                <details className="ev-detail"><summary>Supplied source record</summary><pre className="ev-source-json">{JSON.stringify(records[selected]?.record, null, 2)}</pre></details>
                <h3 className="ev-subheading">Observed structural findings <span>{findings.length}</span></h3>
                {findings.length === 0 && <p>No structural contradictions reported for these inputs. This does not verify facts outside the supplied record.</p>}
                {findings.map((f, i) => <article className="ev-finding" key={`${f.rule_id}-${i}`}><div><code>{f.rule_id}</code><span>{title(f.layer)}</span></div><h4>{f.description}</h4><p>{f.evidence}</p><details><summary>Rule basis</summary><p>{f.legal_citation || 'Citation not supplied'}</p></details></article>)}
                <details className="ev-detail" open><summary>Input completeness and assessment limits</summary><p>Presence is measured on the normalized dossier; defaults may count as present. It does not verify truth. The v1 heuristic treats numeric zero as missing.</p>{quality?.missing_fields.length > 0 ? <div className="ev-chips">{quality.missing_fields.map(f => <span key={f}>{title(f)}</span>)}</div> : <p>No fields marked missing by the presence heuristic.</p>}{quality?.mapping_gaps?.length > 0 && <div className="ev-error"><strong>Input mapping requires review</strong><p>Supplied fields were not reflected in normalized inputs. Affected conclusions need review.</p>{quality.mapping_gaps.map(g => <div key={g.source_path}><code>{g.source_path}</code> → {title(g.normalized_field)}</div>)}</div>}<p>{scoring?.band_qualification}</p><p>{scoring?.assessment_context?.note || ''}</p></details>
                <details className="ev-detail"><summary>Calculation and evidence-gate trace</summary><p>Composite: {scoring?.composite_structural_score ?? 'Not assessable'}. This is not a probability of corruption.</p><p>{scoring?.composite_formula}</p>{Object.entries(scoring?.sub_scores || {}).map(([name, s]) => <div className="ev-trace" key={name}><span>{title(name)}</span><strong>{s.score ?? 'Indeterminate'}</strong></div>)}{result.gate_outcome?.dimension_results.map(d => <div className="ev-dimension" key={d.dimension}><strong>{title(d.dimension)} / {d.fired ? 'fired' : 'not fired'}</strong><p>{d.detail}</p></div>)}</details>
                <details className="ev-detail"><summary>Reproduction receipt</summary><p>Hashes bind content and calibration. They do not authenticate a document's issuer or certify a finding.</p><dl className="ev-hashes">{['input_sha256', 'result_sha256', 'profile_sha256', 'source_manifest_sha256'].map(k => <div key={k}><dt>{title(k)}</dt><dd>{result.analysis_receipt?.[k] || 'Not available'}</dd></div>)}</dl></details>
              </> : <p>The batch contained no records. No analysis was performed.</p>}
            </>}
          </section>
        </div>
      </div>

      {tab === 'method' && <section className="ev-method">
        <div className="ev-method-lead"><p className="ev-eyebrow">HOW TO READ A RESULT</p><h2>Three readings.<br />Different questions.</h2><p>Keeping these distinctions visible prevents a score from becoming a claim the evidence cannot support.</p></div>
        <div className="ev-method-grid">{[
          ['01', 'Structural analysis', 'Do the supplied relationships and procedural facts contain contradictions under the selected rules?', 'Findings expose their rule, observed basis, and citation. Jurisdiction calibration supplies monetary thresholds and fiscal context.'],
          ['02', 'Evidence gate', 'Do independent analytical dimensions meet the configured escalation conditions?', 'Read the observed value, threshold, and detail for each dimension. A gate verdict is distinct from the structural reading.'],
          ['03', 'Input completeness', 'Which engine-consumed fields were populated?', 'A full record can still be false. A sparse record can leave findings unassessable. Completeness does not alter analytical verdicts.'],
        ].map(([n, h, q, a]) => <article key={n}><span className="ev-step">{n}</span><h3>{h}</h3><p className="ev-question">{q}</p><p>{a}</p></article>)}</div>
        <div className="ev-panel ev-method-note"><h3>What the calculation establishes</h3><p>The structural composite summarizes determinate sub-scores. Indeterminate axes are excluded, and a result based on one axis carries a low-context qualification. The composite is not a calibrated probability of corruption.</p><p>Portfolio capacity changes the review queue, never the underlying findings. Equal scores use identifier ordering solely to meet the administrative ceiling; the tied group is disclosed in the batch response.</p><h3>What reproducibility requires</h3><p>Keep the exact request, source files, jurisdiction and global calibration, dependency versions, and substantive response. The receipt excludes elapsed processing time. A matching hash establishes content equality, not source authenticity or independent validation.</p></div>
      </section>}

      {tab === 'assurance' && <section className="ev-assurance">
        <div className="ev-method-lead"><p className="ev-eyebrow">AN INSPECTABLE INSTRUMENT</p><h2>Capability stated.<br />Readiness demonstrated.</h2><p>Procurement is the operational entry point. The wider watch is a staged program whose capabilities must earn their own evidence.</p></div>
        {!assurance ? <p>Connect the API to load its capability and assurance statement.</p> : <>
          <div className="ev-capabilities">{assurance.capabilities.map(c => <article key={c.name}><span className={`ev-state ${c.state === 'API available' ? 'available' : ''}`}>{c.state}</span><h3>{c.name}</h3><p>{c.scope}</p></article>)}</div>
          <div className="ev-assurance-columns"><section className="ev-panel"><h3>Before an institutional deployment</h3><ol>{assurance.deployment_requirements.map(s => <li key={s}>{s}</li>)}</ol><p>Institutional adoption, legal approval, and security certification are not implied by this workspace.</p></section><section className="ev-panel"><h3>Reference evaluation</h3><p>Historical metrics belong to their exact evaluation corpus and sampling protocol. This interface does not present them as a fresh validation.</p><p>The reference database and root prosecution-case corpus are required to reproduce the published floor.</p><button onClick={() => download(assurance, 'sunlight-assurance.json')}>Download capability statement ↓</button><a href="/docs" target="_blank" rel="noreferrer">Open API specification ↗</a></section></div>
          <details className="ev-detail"><summary>Interpretation boundaries</summary>{assurance.interpretation.map(s => <p key={s}>{s}</p>)}</details>
        </>}
      </section>}
    </main>
    <footer className="ev-footer"><span>SUNLIGHT / Evidence that can be examined.</span><span>Decision support. Human authority. Documented limits.</span></footer>
  </div>;
}
