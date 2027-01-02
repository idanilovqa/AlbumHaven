const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const { measureInteractionContract } = require('../helpers/request-capture');
const root = path.resolve(__dirname, '../../..');
function load(overrides = {}) {
  const context = { state: { utility: { integrationDrafts: {lastfm:{}}, librarySettings: {
    loaded:true, settings:{}, draft:{main_library_roots:[{id:'own',path:'/approved/music',layout_mode:'artist'}],hoarding_library_roots:[{id:'hoarding_library_roots-1',path:''}],new_arrivals_roots:[{id:'new_arrivals_roots-1',path:''}],move_policy:{}},
    allowedActions:{'library.settings.manage':true,'library.filesystem.browse':true,'library.paths.read':true}
  }, lastfmScrobbles: { summary: null, loading: false, submitting: false } } }, escapeHtml: value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;'),
    cloneRuntimeJson: value => JSON.parse(JSON.stringify(value)), renderUtilityModalContent(){},
    formatLogHistoryTimestamp: value => value, getDetectedBrowserTimeZone:()=> 'America/Denver',getSupportedBrowserTimeZones:()=>[],
    showRepairAlert(){}, showToast(){}, closeTagEditorExceptionMenu(){}, showsTrackListens: () => true, wantsTrackPopularity: () => false,
    getTagEditorElements: () => ({ form: null }), getUtilityModalElements: () => ({}), document: { querySelector: () => null }, console, setTimeout, clearTimeout, ...overrides };
  context.window = context; vm.createContext(context);
  for (const file of ['button-component.js','path-input.js','runtime/utility-loop-playback.js','runtime/library-settings.js','runtime/utility-list-builders.js','runtime/utility-renderers-and-actions.js'])
    vm.runInContext(fs.readFileSync(path.join(root,'music_app/static/js',file),'utf8'),context);
  context.renderUtilityModalContent = overrides.renderUtilityModalContent || (() => {});
  return context;
}

function loadLastfmActions(overrides = {}) {
  const context = load(overrides);
  vm.runInContext(fs.readFileSync(path.join(root,'music_app/static/js/runtime/utility-loaders-and-cover-lookup.js'),'utf8'),context);
  return context;
}

test('connected Scrobbling shows three separate Last.fm counts and an enabled shared Submit button',()=>{
 const c=load();c.state.utility.lastfmScrobbles.summary={scrobbled:17,lastfm_total:12000,pending:3,can_submit:true};
 const html=c.buildUtilityIntegrationDetail({key:'lastfm',connected:true,api_configured:true,username:'listener',listen_history_count:9,pending_scrobble_count:8,playback_statistics:{full_plays:4,partial_plays:2,total_listening_seconds:3661}});
 assert.match(html,/Last\.FM/); assert.match(html,/Connected/);
 assert.match(html,/data-lastfm-scrobbled[^>]*>Scrobbled: 17</);
 assert.match(html,/data-lastfm-total[^>]*>LastFM Total: 12,000</);
 assert.match(html,/data-lastfm-pending[^>]*>Pending: 3</);
 assert.match(html,/data-submit-lastfm-scrobbles="1"/);
 assert.doesNotMatch(html,/data-submit-lastfm-scrobbles="1"[^>]*disabled/);
 // Full plays meet the scrobble rule, Partial plays are the other finished plays, then listening time.
 assert.match(html,/<dt>Full plays<\/dt><dd>4<\/dd><\/div><div><dt>Partial plays<\/dt><dd>2<\/dd><\/div><div><dt>Total listening time<\/dt><dd>1 hour 1 minute</);
 assert.doesNotMatch(html,/Local playcount/);
 assert.doesNotMatch(html,/Queued:|data-lastfm-field="timezone"|Save timezone|Connected as|account connected/i);
});

test('a scrobble summary refresh updates the plays and Total listening time with Scrobbled', async () => {
 const lastfm={key:'lastfm',connected:true,api_configured:true,username:'listener',listen_history_count:120,pending_scrobble_count:0,
  playback_statistics:{full_plays:86,partial_plays:80,total_listening_seconds:26460}};
 const c=loadLastfmActions({fetch:async()=>({ok:true,json:async()=>({ok:true,scrobbled:127,lastfm_total:null,pending:0,can_submit:true,
  playback_statistics:{full_plays:87,partial_plays:82,total_listening_seconds:26700}})})});
 const shown=()=>c.buildUtilityIntegrationDetail(lastfm);
 assert.match(shown(),/Full plays<\/dt><dd>86</);assert.match(shown(),/Partial plays<\/dt><dd>80</);assert.match(shown(),/7 hours 21 minutes/);
 await c.loadLastfmScrobbleSummary(lastfm,{replace:true});
 assert.match(shown(),/Scrobbled: 127</);
 assert.match(shown(),/Full plays<\/dt><dd>87</);assert.match(shown(),/Partial plays<\/dt><dd>82</);assert.match(shown(),/7 hours 25 minutes/);
});

test('the statistics show the Last.fm listening time and the total with what was only played here, once the import is done', async () => {
 const lastfm={key:'lastfm',connected:true,api_configured:true,username:'listener'};
 const answers=[
  {ok:true,phase:'reading',plays_stored:1200,plays_expected:250000,error:'',can_import:true,listened_seconds:null,unscrobbled_seconds:null},
  {ok:true,phase:'ready',plays_stored:250000,plays_expected:250000,error:'',can_import:true,listened_seconds:2923200,unscrobbled_seconds:64800},
 ];
 const c=loadLastfmActions({fetch:async()=>({ok:true,json:async()=>answers.shift()}),
  document:{querySelector:()=>null},setTimeout:()=>1,clearTimeout(){}});
 const shown=()=>c.buildUtilityIntegrationDetail(lastfm);
 assert.match(shown(),/Last\.fm listening time<\/dt><dd[^>]*>Loading\.\.\.</);
 await c.loadLastfmHistoryImport();
 assert.match(shown(),/Last\.fm listening time<\/dt><dd[^>]*>After the import</);
 await c.loadLastfmHistoryImport();
 assert.match(shown(),/Last\.fm listening time<\/dt><dd[^>]*>~812 hours</);
 assert.match(shown(),/All listening<\/dt><dd[^>]*>~830 hours</);
 // Not connected: the statistics are Album Haven's own.
 assert.doesNotMatch(c.buildUtilityIntegrationDetail({...lastfm,connected:false}),/Last\.fm listening time/);
});

test('the Last.fm history section follows the import from start to ready, which leaves nothing to press', async () => {
 const lastfm={key:'lastfm',connected:true,api_configured:true,username:'listener'};
 const answers=[
  {ok:true,phase:'not_started',plays_stored:0,plays_expected:0,error:'',can_import:true},
  {ok:true,phase:'reading',plays_stored:1200,plays_expected:250000,error:'',can_import:true},
  {ok:true,phase:'ready',plays_stored:250000,plays_expected:250000,error:'',can_import:true},
 ];
 const requests=[],timers=[];
 // The section on screen; closing the page hides it, which ends the following.
 const section={offsetParent:{},outerHTML:''};
 const c=loadLastfmActions({fetch:async(url,options={})=>{requests.push([url,options.method||'GET',options.body||'']);return {ok:true,json:async()=>answers.shift()};},
  document:{querySelector:selector=>selector.endsWith('[data-lastfm-history]')?section:null},setTimeout:(run,delay)=>{timers.push([run,delay]);return timers.length;},clearTimeout(){},
  });
 const shown=()=>c.buildUtilityIntegrationDetail(lastfm);
 assert.match(shown(),/Listening history and loved songs/);
 assert.match(shown(),/data-lastfm-history-import="1"[^>]*disabled/);

 await c.loadLastfmHistoryImport();
 assert.match(shown(),/have not been imported\.</);
 assert.match(shown(),/>Import from Last\.fm</);
 assert.doesNotMatch(shown(),/data-lastfm-history-import="1"[^>]*disabled/);

 await c.loadLastfmHistoryImport({start:true});
 assert.deepEqual(requests.at(-1),['/utilities/integrations/lastfm/history-import','POST','{"rematch":false}']);
 assert.match(shown(),/Reading your history: 1,200 of 250,000 plays\.</);
 assert.match(shown(),/>Importing\.\.\.<[\s\S]*|data-lastfm-history-import="1"[^>]*disabled/);
 // A running import is read again a few seconds later; a finished one is not.
 assert.equal(timers.length,1);assert.equal(timers[0][1],3000);

 assert.match(section.outerHTML,/Reading your history: 1,200 of 250,000 plays/);
 await timers[0][0]();
 assert.match(shown(),/250,000 plays imported\. New plays and loved songs are checked every 5 minutes\.</);
 assert.doesNotMatch(shown(),/data-lastfm-history-import/);
 assert.equal(timers.length,1);
 // The loved songs are named once Last.fm listed them all, also when it listed none or one.
 for(const [loves,text] of [[1204,'1,204 loved songs'],[1,'1 loved song'],[0,'0 loved songs']]){
  c.state.utility.lastfmHistory.status.loves_listed=loves;
  assert.ok(c.buildUtilityIntegrationDetail({key:'lastfm',connected:true,api_configured:true}).includes(`250,000 plays and ${text} imported.`),text);
 }
});

test('request capture: reading the Last.fm import asks once, whatever the number of plays', async () => {
 await measureInteractionContract('js:runtime/utility-loaders-and-cover-lookup.js#loadLastfmHistoryImport', {
  setup(plays) {
   const {createRequestCapture,jsonResponse}=require('../helpers/request-capture');
   const capture=createRequestCapture(()=>jsonResponse({ok:true,phase:'ready',plays_stored:plays,plays_expected:plays,error:'',can_import:true}));
   return {capture,c:loadLastfmActions({fetch:capture.fetch,document:{querySelector:()=>null},setTimeout(){},clearTimeout(){}})};
  },
  async act({capture,c}) {
   const before=capture.requests.length;
   await c.loadLastfmHistoryImport();
   assert.match(c.buildUtilityIntegrationDetail({key:'lastfm',connected:true,api_configured:true}),/plays imported/);
   return {requests:capture.requests.slice(before)};
  },
 });
});

test('the Last.fm switches change nothing until Apply, which saves them together and keeps them after a refusal', async () => {
 const lastfm={key:'lastfm',connected:true,api_configured:true,username:'listener'};
 const status={ok:true,phase:'ready',plays_stored:5,plays_expected:5,error:'',can_import:true,unlove_sends:true,unlove_removed:false};
 const posts=[],device=[],scores=[];let listens=true,popularity=false,answer={ok:true,body:status};
 const c=loadLastfmActions({fetch:async(_url,options={})=>{if(options.method)posts.push(options.body);return {ok:answer.ok,json:async()=>answer.body};},
  document:{querySelector:()=>null},setTimeout(){},clearTimeout(){},showsTrackListens:()=>listens,setTrackListensShown:value=>{listens=value;device.push(value);},
  wantsTrackPopularity:()=>popularity,setTrackPopularityShown:value=>{popularity=value;scores.push(value);}});
 const on=name=>new RegExp(`data-lastfm-choice="${name}"[^>]* checked>`).test(c.buildUtilityIntegrationDetail(lastfm));
 const canApply=()=>!/data-lastfm-choices-apply="1"[^>]*disabled|disabled[^>]*data-lastfm-choices-apply="1"/.test(c.buildUtilityIntegrationDetail(lastfm));
 // Without an import there are no loves to choose about.
 assert.doesNotMatch(c.buildUtilityIntegrationDetail(lastfm),/Removing Love/);
 await c.loadLastfmHistoryImport();
 assert.deepEqual([on('show_listens'),on('unlove_sends'),on('unlove_removed'),canApply()],[true,true,false,false]);

 // The Popularity column is off until asked for.
 assert.equal(on('show_popularity'),false);
 c.chooseLastfmSetting('show_popularity',true);
 assert.deepEqual([on('show_popularity'),canApply(),popularity],[true,true,false]);
 c.chooseLastfmSetting('show_listens',false);c.chooseLastfmSetting('unlove_sends',false);
 assert.deepEqual([on('show_listens'),on('unlove_sends'),canApply(),listens,posts.length],[false,false,true,true,0]);
 answer={ok:false,body:{ok:false,error:'Not saved.'}};
 await c.applyLastfmChoices();
 assert.deepEqual([listens,on('unlove_sends'),canApply()],[false,false,true]);
 answer={ok:true,body:{...status,unlove_sends:false}};
 await c.applyLastfmChoices();
 assert.deepEqual(posts,['{"unlove_sends":false}','{"unlove_sends":false}']);
 assert.deepEqual([device,scores,on('unlove_sends'),canApply()],[[false],[true],false,false]);
});

test('the place of featured artists is shown while connected, saved at once and put back when it fails', async () => {
 const lastfm={key:'lastfm',connected:true,api_configured:true,username:'listener',featured_artists:'title'};
 const requests=[],toasts=[];let ok=true;
 const c=loadLastfmActions({fetch:async(url,options={})=>{requests.push([url,options.body]);return {ok,json:async()=>ok?{ok,integration:lastfm}:{ok,error:'Not saved.'}};},
  showToast:text=>toasts.push(text)});
 c.state.utility.integrations=[lastfm];
 const chosen=()=>/value="(\w+)" data-lastfm-featured-artists="1" checked/.exec(c.buildUtilityIntegrationDetail(lastfm))?.[1];
 assert.equal(chosen(),'title');
 await c.saveLastfmFeaturedArtists('artist');
 assert.deepEqual(requests,[['/utilities/integrations/lastfm','{"featured_artists":"artist"}']]);
 assert.equal(chosen(),'artist');
 ok=false;await c.saveLastfmFeaturedArtists('title');
 assert.equal(chosen(),'artist');assert.deepEqual(toasts,['Not saved.']);
 assert.doesNotMatch(c.buildUtilityIntegrationDetail({...lastfm,connected:false}),/Featured artists/);
});

test('a failed import shows its message and the section is absent while Last.fm is disconnected', async () => {
 const delays=[];
 const c=loadLastfmActions({fetch:async()=>({ok:true,json:async()=>({ok:true,phase:'reading',plays_stored:400,plays_expected:900,
  error:'Album Haven could not finish reading your Last.fm history. It will try again.',can_import:true})}),
  document:{querySelector:selector=>selector.endsWith('[data-lastfm-history]')?{offsetParent:{},outerHTML:''}:null},setTimeout:(_run,delay)=>{delays.push(delay);return 1;},clearTimeout(){}});
 await c.loadLastfmHistoryImport();
 const html=c.buildUtilityIntegrationDetail({key:'lastfm',connected:true,api_configured:true});
 assert.match(html,/data-lastfm-history-status[^>]*>Album Haven could not finish reading your Last\.fm history\. It will try again\.</);
 assert.match(html,/>Import from Last\.fm</);
 // The server tries again some minutes later, so the section asks less often meanwhile.
 assert.deepEqual(delays,[30000]);
 assert.doesNotMatch(c.buildUtilityIntegrationDetail({key:'lastfm',connected:false,api_configured:true}),/data-lastfm-history/);
});

test('LastFM Total distinguishes loading from provider unavailability',()=>{
 const c=load();c.state.utility.lastfmScrobbles.loading=true;
 let html=c.buildUtilityIntegrationDetail({key:'lastfm',connected:true,api_configured:true,listen_history_count:4,pending_scrobble_count:0});
 assert.match(html,/data-lastfm-total[^>]*>LastFM Total: Loading\.\.\.</);
 c.state.utility.lastfmScrobbles.loading=false;
 c.state.utility.lastfmScrobbles.summary={scrobbled:4,lastfm_total:null,pending:0,can_submit:true};
 html=c.buildUtilityIntegrationDetail({key:'lastfm',connected:true,api_configured:true});
 assert.match(html,/data-lastfm-total[^>]*>LastFM Total: Unavailable</);
});

test('disconnected Scrobbling hides Last.fm counts and Submit',()=>{
 const c=load();c.state.utility.lastfmScrobbles.summary={scrobbled:17,lastfm_total:12000,pending:3,can_submit:true};
 const html=c.buildUtilityIntegrationDetail({key:'lastfm',connected:false,api_configured:true});
 assert.doesNotMatch(html,/data-lastfm-(?:scrobbled|total|pending)|data-submit-lastfm-scrobbles/);
});

test('Submit is disabled when no pending scrobbles exist',()=>{
 const c=load();c.state.utility.lastfmScrobbles.summary={scrobbled:17,lastfm_total:12000,pending:0,can_submit:true};
 const html=c.buildUtilityIntegrationDetail({key:'lastfm',connected:true,api_configured:true});
 assert.match(html,/data-submit-lastfm-scrobbles="1"[^>]*disabled/);
 assert.match(html,/>\s*<span class="ui-button__content">Submit<\/span>/);
});

test('Submit shows disabled in-flight copy while scrobbles are being sent',()=>{
 const c=load();c.state.utility.lastfmScrobbles={summary:{scrobbled:17,lastfm_total:12000,pending:3,can_submit:true},loading:false,submitting:true};
 const html=c.buildUtilityIntegrationDetail({key:'lastfm',connected:true,api_configured:true});
 assert.match(html,/data-submit-lastfm-scrobbles="1"[^>]*disabled/);
 assert.match(html,/Submitting\.\.\./);
});

test('loading Integrations renders local data before the Last.fm provider summary resolves',async()=>{
 let resolveProvider;const requests=[];const c=loadLastfmActions({fetch:async(url)=>{
  requests.push(url);
  if(url==='/utilities/integrations')return {ok:true,json:async()=>({ok:true,integrations:[{key:'lastfm',connected:true,api_configured:true,username:'listener',user_timezone:'America/Denver'}]})};
  if(url==='/utilities/integrations/lastfm/history-import')return {ok:true,json:async()=>({ok:true,phase:'ready',plays_stored:5,plays_expected:5,error:'',can_import:true})};
  assert.equal(url,'/utilities/integrations/lastfm/scrobbles');
  return new Promise(resolve=>{resolveProvider=resolve;});
 }});
 await c.loadUtilityIntegrations(true);
 // The import's own state is read beside the summary, and waits for neither it nor Last.fm.
 assert.deepEqual(requests,['/utilities/integrations','/utilities/integrations/lastfm/scrobbles','/utilities/integrations/lastfm/history-import']);
 assert.equal(c.state.utility.integrationsLoading,false);
 assert.equal(c.state.utility.lastfmScrobbles.loading,true);
 assert.match(c.buildUtilityIntegrationDetail(c.state.utility.integrations[0]),/LastFM Total: Loading\.\.\./);
 const providerLoad=c.state.utility.lastfmScrobbles.loadPromise;
 resolveProvider({ok:true,json:async()=>({ok:true,scrobbled:17,lastfm_total:12000,pending:3,can_submit:true})});
 await providerLoad;
 assert.equal(c.state.utility.lastfmScrobbles.summary.scrobbled,17);
});

test('an older Last.fm summary cannot repopulate after disconnect and reconnect',async()=>{
 let resolveOld,resolveNew,getCount=0;const c=loadLastfmActions({fetch:async()=>{
  getCount++;
  return new Promise(resolve=>{if(getCount===1)resolveOld=resolve;else resolveNew=resolve;});
 }});
 const oldLoad=c.loadLastfmScrobbleSummary({connected:true,listen_history_count:1,pending_scrobble_count:1});
 await c.loadLastfmScrobbleSummary({connected:false});
 const newLoad=c.loadLastfmScrobbleSummary({connected:true,listen_history_count:2,pending_scrobble_count:2});
 resolveNew({ok:true,json:async()=>({ok:true,scrobbled:22,lastfm_total:220,pending:0,can_submit:true})});
 await newLoad;
 resolveOld({ok:true,json:async()=>({ok:true,scrobbled:11,lastfm_total:110,pending:1,can_submit:true})});
 await oldLoad;
 assert.equal(getCount,2);
 assert.equal(JSON.stringify(c.state.utility.lastfmScrobbles.summary),JSON.stringify({scrobbled:22,lastfm_total:220,pending:0, too_old: 0, can_submit:true}));
 assert.equal(c.state.utility.lastfmScrobbles.loading,false);
});

// A fake server for one background submission: POST queues it, each progress
// read reports the pending count the worker has reached, and the final summary
// read (no ?progress) carries the refreshed Last.fm total; a list of summaries
// answers successive summary reads.
function lastfmSubmissionServer({ progress, submit = { status: 200, body: {} }, summary = null, summaryFails = false }) {
 const requests = [], timers = [];
 const reads = [...progress];
 return {
  requests, timers,
  setTimeout: (callback, delay) => { timers.push({ callback, delay }); return timers.length; },
  async fetch(url, options = {}) {
   requests.push([url, options.method || 'GET']);
   if (options.method === 'POST') return { ok: submit.status < 400, status: submit.status, json: async () => ({ ...submit.body }) };
   if (url.endsWith('?progress=1')) {
    const next = reads.shift();
    if (next instanceof Error) throw next;
    return { ok: true, json: async () => ({ ok: true, can_submit: true, ...next }) };
   }
   if (summaryFails) return { ok: false, json: async () => ({ ok: false, error: 'status unavailable' }) };
   const read = Array.isArray(summary) ? summary.shift() : summary;
   return { ok: true, json: async () => ({ ok: true, can_submit: true, ...read }) };
  },
 };
}

async function runLastfmPolls(server, count = Infinity) {
 for (let ran = 0; ran < count && server.timers.length; ran += 1) {
  const { callback, delay } = server.timers.shift();
  assert.equal(delay, 2000);
  await callback();
 }
}

function connectedLastfmSubmission(server, overrides = {}) {
 const c = loadLastfmActions({ fetch: server.fetch, setTimeout: server.setTimeout, ...overrides });
 c.state.utility.integrations = [{ key: 'lastfm', connected: true, api_configured: true }];
 c.state.utility.lastfmScrobbles.summary = { scrobbled: 17, lastfm_total: 12000, pending: 120, can_submit: true };
 return c;
}

const queuedSubmit = (pending, state = 'queued') => ({
 status: 200,
 body: { ok: true, scrobbled: 17, pending, pending_before: pending, attempted: 0, succeeded: 0, failed: 0, pending_after: pending, queued: pending, submission: { state, error: '' } },
});

test('Submit queues the background run, shows the expected result at once, and confirms it when the run ends',async()=>{
 const toasts = [];
 let renders = 0;
 const server = lastfmSubmissionServer({
  submit: queuedSubmit(120),
  progress: [
   { scrobbled: 17, pending: 120, submission: { state: 'running', error: '' } },
   { scrobbled: 67, pending: 70, submission: { state: 'running', error: '' } },
   { scrobbled: 67, pending: 70, submission: { state: 'running', error: '' } },
   { scrobbled: 137, pending: 0, submission: { state: 'idle', error: '' } },
  ],
  summary: { scrobbled: 137, lastfm_total: 12120, pending: 0, submission: { state: 'idle', error: '' } },
 });
 const c = connectedLastfmSubmission(server, {
  showToast: (...args) => toasts.push(args),
  renderUtilityModalContent: () => { renders += 1; },
 });
 assert.equal(await c.submitPendingLastfmScrobbles(), true);
 assert.equal(c.state.utility.lastfmScrobbles.submitting, true);
 const busy = c.buildUtilityIntegrationDetail(c.state.utility.integrations[0]);
 assert.match(busy, /data-submit-lastfm-scrobbles="1"[^>]*disabled/);
 assert.match(busy, /Submitting\.\.\./);
 // Optimistic: every pending scrobble counted as sent before the worker answers.
 assert.match(busy, /data-lastfm-scrobbled[^>]*>Scrobbled: 137</);
 assert.match(busy, /data-lastfm-total[^>]*>LastFM Total: 12,120</);
 assert.match(busy, /data-lastfm-pending[^>]*>Pending: 0</);
 const rendersBeforeProgress = renders;
 await runLastfmPolls(server, 3);
 assert.equal(renders, rendersBeforeProgress, 'the worker progress keeps the expected numbers on screen');
 assert.match(c.buildUtilityIntegrationDetail(c.state.utility.integrations[0]), /data-lastfm-pending[^>]*>Pending: 0</);
 assert.deepEqual(toasts, []);
 await runLastfmPolls(server);
 assert.deepEqual(server.requests, [
  ['/utilities/integrations/lastfm/scrobbles/submit', 'POST'],
  ['/utilities/integrations/lastfm/scrobbles?progress=1', 'GET'],
  ['/utilities/integrations/lastfm/scrobbles?progress=1', 'GET'],
  ['/utilities/integrations/lastfm/scrobbles?progress=1', 'GET'],
  ['/utilities/integrations/lastfm/scrobbles?progress=1', 'GET'],
  ['/utilities/integrations/lastfm/scrobbles', 'GET'],
 ]);
 assert.equal(server.timers.length, 0, 'the poller stops when the run ends');
 assert.equal(JSON.stringify(c.state.utility.lastfmScrobbles.summary), JSON.stringify({ scrobbled: 137, lastfm_total: 12120, pending: 0, too_old: 0, can_submit: true }));
 assert.equal(c.state.utility.lastfmScrobbles.submitting, false);
 assert.deepEqual(toasts, [['Pending Last.fm scrobbles submitted.', 'success', 2600]]);
});

test('Submit replaces an in-flight pre-Submit Last.fm summary refresh',async()=>{
 let resolveOld, summaryReads = 0;
 const server = lastfmSubmissionServer({
  submit: queuedSubmit(1),
  progress: [{ scrobbled: 18, pending: 0, submission: { state: 'idle', error: '' } }],
  summary: { scrobbled: 18, lastfm_total: 12001, pending: 0 },
 });
 const c = connectedLastfmSubmission(server, { fetch: async (url, options = {}) => {
  if (url === '/utilities/integrations/lastfm/scrobbles' && ++summaryReads === 1) {
   server.requests.push([url, 'GET']);
   return new Promise(resolve => { resolveOld = resolve; });
  }
  return server.fetch(url, options);
 } });
 c.state.utility.lastfmScrobbles.summary = { scrobbled: 17, lastfm_total: 12000, pending: 1, can_submit: true };
 const oldLoad = c.loadLastfmScrobbleSummary(c.state.utility.integrations[0]);
 await c.submitPendingLastfmScrobbles();
 resolveOld({ ok: true, json: async () => ({ ok: true, scrobbled: 16, lastfm_total: 11000, pending: 1, can_submit: true }) });
 await oldLoad;
 assert.equal(c.state.utility.lastfmScrobbles.summary.scrobbled, 18, 'the stale pre-Submit read is discarded; Submit shows its expected count');
 await runLastfmPolls(server);
 assert.deepEqual(server.requests, [
  ['/utilities/integrations/lastfm/scrobbles', 'GET'],
  ['/utilities/integrations/lastfm/scrobbles/submit', 'POST'],
  ['/utilities/integrations/lastfm/scrobbles?progress=1', 'GET'],
  ['/utilities/integrations/lastfm/scrobbles', 'GET'],
 ]);
 assert.equal(JSON.stringify(c.state.utility.lastfmScrobbles.summary), JSON.stringify({ scrobbled: 18, lastfm_total: 12001, pending: 0, too_old: 0, can_submit: true }));
});

test('a rejected Submit refreshes counts and uses the regular bottom-right Error alert without polling',async()=>{
 const alerts = [];
 const server = lastfmSubmissionServer({
  submit: { status: 409, body: { ok: false, error: 'Last.fm account is not connected.', pending_before: 1, attempted: 0, succeeded: 0, failed: 0, pending_after: 1 } },
  progress: [],
  summary: { scrobbled: 17, lastfm_total: 12000, pending: 1 },
 });
 const c = connectedLastfmSubmission(server, { showRepairAlert: (...args) => alerts.push(args) });
 c.state.utility.lastfmScrobbles.summary = { scrobbled: 17, lastfm_total: 12000, pending: 1, can_submit: true };
 assert.equal(await c.submitPendingLastfmScrobbles(), false);
 assert.deepEqual(server.requests, [['/utilities/integrations/lastfm/scrobbles/submit', 'POST'], ['/utilities/integrations/lastfm/scrobbles', 'GET']]);
 assert.equal(server.timers.length, 0);
 assert.equal(c.state.utility.lastfmScrobbles.summary.pending, 1);
 assert.equal(c.state.utility.lastfmScrobbles.submitting, false);
 assert.equal(c.state.utility.logHistoryLoaded, false);
 assert.deepEqual(alerts, [['Last.fm account is not connected.', 'error', null]]);
});

test('a rejected Submit keeps its fresher counts and permission when the refresh fails',async()=>{
 const alerts = [];
 const server = lastfmSubmissionServer({
  submit: { status: 503, body: { ok: false, error: 'Last.fm API credentials are not configured on the server.', scrobbled: 18, pending: 2, pending_before: 2, pending_after: 2 } },
  progress: [],
  summaryFails: true,
 });
 const c = connectedLastfmSubmission(server, { showRepairAlert: (...args) => alerts.push(args) });
 await c.submitPendingLastfmScrobbles();
 assert.equal(JSON.stringify(c.state.utility.lastfmScrobbles.summary), JSON.stringify({ scrobbled: 18, lastfm_total: 12000, pending: 2, too_old: 0, can_submit: true }));
 assert.doesNotMatch(c.buildUtilityIntegrationDetail(c.state.utility.integrations[0]), /data-submit-lastfm-scrobbles="1"[^>]*disabled/);
 assert.deepEqual(alerts, [['Last.fm API credentials are not configured on the server.', 'error', null]]);
});

test('a background run that fails a batch ends the poll with the server error alert',async()=>{
 const alerts = [], toasts = [];
 const server = lastfmSubmissionServer({
  submit: queuedSubmit(120),
  progress: [
   { scrobbled: 67, pending: 70, submission: { state: 'running', error: '' } },
   { scrobbled: 67, pending: 70, submission: { state: 'failed', error: 'Some pending scrobbles could not be submitted to Last.fm.' } },
  ],
  summary: { scrobbled: 67, lastfm_total: 12050, pending: 70, submission: { state: 'failed', error: 'Some pending scrobbles could not be submitted to Last.fm.' } },
 });
 const c = connectedLastfmSubmission(server, { showRepairAlert: (...args) => alerts.push(args), showToast: (...args) => toasts.push(args) });
 await c.submitPendingLastfmScrobbles();
 await runLastfmPolls(server);
 assert.equal(server.timers.length, 0);
 assert.equal(c.state.utility.lastfmScrobbles.submitting, false);
 assert.equal(c.state.utility.lastfmScrobbles.summary.pending, 70);
 assert.doesNotMatch(c.buildUtilityIntegrationDetail(c.state.utility.integrations[0]), /data-submit-lastfm-scrobbles="1"[^>]*disabled/);
 assert.equal(c.state.utility.logHistoryLoaded, false);
 assert.deepEqual(alerts, [['Some pending scrobbles could not be submitted to Last.fm.', 'error', null]]);
 assert.deepEqual(toasts, []);
});

test('a failed progress read stops the poller with the regular Error alert',async()=>{
 const alerts = [];
 const server = lastfmSubmissionServer({ submit: queuedSubmit(120), progress: [new Error('Network unavailable')], summaryFails: true });
 const c = connectedLastfmSubmission(server, { showRepairAlert: (...args) => alerts.push(args) });
 await c.submitPendingLastfmScrobbles();
 await runLastfmPolls(server);
 assert.equal(server.timers.length, 0);
 assert.equal(c.state.utility.lastfmScrobbles.submitting, false);
 assert.deepEqual(alerts, [['Network unavailable', 'error', null]]);
});

test('a run whose count stops moving for a minute releases Submit without an alert',async()=>{
 const alerts = [], toasts = [];
 const running = { scrobbled: 17, pending: 120, submission: { state: 'running', error: '' } };
 const server = lastfmSubmissionServer({ submit: queuedSubmit(120, 'running'), progress: Array.from({ length: 40 }, () => running) });
 const c = connectedLastfmSubmission(server, { showRepairAlert: (...args) => alerts.push(args), showToast: (...args) => toasts.push(args) });
 await c.submitPendingLastfmScrobbles();
 await runLastfmPolls(server);
 assert.equal(server.requests.filter(([url]) => url.endsWith('?progress=1')).length, 30);
 assert.equal(server.timers.length, 0);
 assert.equal(c.state.utility.lastfmScrobbles.submitting, false);
 assert.deepEqual([alerts, toasts], [[], []]);
});

test('disconnecting Last.fm stops following a background run',async()=>{
 const server = lastfmSubmissionServer({ submit: queuedSubmit(120), progress: [{ pending: 70, submission: { state: 'running', error: '' } }] });
 const c = connectedLastfmSubmission(server);
 await c.submitPendingLastfmScrobbles();
 c.invalidateLastfmScrobbleSummary();
 await runLastfmPolls(server);
 assert.deepEqual(server.requests, [['/utilities/integrations/lastfm/scrobbles/submit', 'POST']]);
 assert.equal(c.state.utility.lastfmScrobbles.submitting, false);
});

for (const [race, expectFollow] of [['a summary refresh', true], ['a disconnect', false]]) test(`${race} while Submit is out ${expectFollow ? 'still follows' : 'ends'} the background run`,async()=>{
 let resolveSubmit;
 const server = lastfmSubmissionServer({ progress: [{ pending: 0, submission: { state: 'idle', error: '' } }], summary: { pending: 120 } });
 const c = connectedLastfmSubmission(server, { fetch: async (url, options = {}) => {
  if (options.method === 'POST') return new Promise(resolve => { resolveSubmit = resolve; });
  return server.fetch(url, options);
 } });
 const submit = c.submitPendingLastfmScrobbles();
 if (expectFollow) await c.loadLastfmScrobbleSummary(c.state.utility.integrations[0], { replace: true });
 else c.invalidateLastfmScrobbleSummary();
 resolveSubmit({ ok: true, status: 200, json: async () => queuedSubmit(120).body });
 await submit;
 assert.equal(c.state.utility.lastfmScrobbles.submitting, expectFollow);
 assert.equal(server.timers.length, expectFollow ? 1 : 0);
});

test('reopening Integrations during a background run resumes its progress',async()=>{
 const toasts = [];
 const server = lastfmSubmissionServer({
  progress: [{ scrobbled: 137, pending: 0, submission: { state: 'idle', error: '' } }],
  summary: [
   { scrobbled: 67, lastfm_total: 12050, pending: 70, submission: { state: 'running', error: '' } },
   { scrobbled: 137, lastfm_total: 12120, pending: 0, submission: { state: 'idle', error: '' } },
  ],
 });
 const c = connectedLastfmSubmission(server, { showToast: (...args) => toasts.push(args) });
 await c.loadLastfmScrobbleSummary(c.state.utility.integrations[0], { replace: true });
 assert.equal(c.state.utility.lastfmScrobbles.submitting, true);
 assert.equal(c.state.utility.lastfmScrobbles.summary.pending, 70);
 await runLastfmPolls(server, 1);
 assert.equal(c.state.utility.lastfmScrobbles.submitting, false);
 assert.deepEqual(toasts, [['Pending Last.fm scrobbles submitted.', 'success', 2600]]);
});

test('bounded interaction: following a background Last.fm submission does constant work per poll at 5,000 pending scrobbles',async()=>{
 const { createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
 const { measureInteractionContract } = require('../helpers/request-capture');
 await measureInteractionContract('js:runtime/utility-loaders-and-cover-lookup.js#followLastfmScrobbleSubmission', {
  async setup(pending) {
   const counter = createInteractionCounter();
   // The worker sends 50 scrobbles per batch, so every other poll sees a lower count.
   const progress = Array.from({ length: 21 }, (_value, poll) => ({
    scrobbled: Math.min(pending, Math.floor(poll / 2) * 50),
    pending: Math.max(0, pending - Math.floor(poll / 2) * 50),
    submission: { state: 'running', error: '' },
   }));
   const server = lastfmSubmissionServer({ submit: queuedSubmit(pending), progress });
   const c = connectedLastfmSubmission(server, {
    fetch: async (url, options) => { counter.count('requests'); return server.fetch(url, options); },
    setTimeout: (callback, delay) => { counter.count('timers'); return server.setTimeout(callback, delay); },
    renderUtilityModalContent: () => counter.count('renderCommits'),
   });
   c.state.utility.lastfmScrobbles.summary = { scrobbled: 0, lastfm_total: 12000, pending, can_submit: true };
   await c.submitPendingLastfmScrobbles();
   await runLastfmPolls(server, 1);
   return { c, counter, server };
  },
  // Ten more progress polls.
  async act({ c, counter, server }) {
   const before = server.requests.length;
   const metrics = await counter.measure(() => runLastfmPolls(server, 10));
   assert.equal(c.state.utility.lastfmScrobbles.submitting, true);
   return { requests: server.requests.slice(before).map(([url, method]) => ({ url, method })), metrics };
  },
 });
});

test('reopening loaded Integrations explicitly retries the Last.fm summary without erasing existing counts',async()=>{
 let resolveRefresh;const c=loadLastfmActions({fetch:async(url)=>(url.endsWith('/history-import')
  ? {ok:true,json:async()=>({ok:true,phase:'ready',plays_stored:5,plays_expected:5,error:'',can_import:true})}
  : new Promise(resolve=>{resolveRefresh=resolve;}))});
 c.state.utility.integrationsLoaded=true;
 c.state.utility.integrations=[{key:'lastfm',connected:true,api_configured:true}];
 c.state.utility.lastfmScrobbles.summary={scrobbled:17,lastfm_total:12000,pending:1,can_submit:true};
 await c.loadUtilityIntegrations();
 assert.equal(c.state.utility.lastfmScrobbles.loading,true);
 const refresh=c.state.utility.lastfmScrobbles.loadPromise;
 resolveRefresh({ok:false,json:async()=>({ok:false,error:'status unavailable'})});
 await refresh;
 assert.equal(JSON.stringify(c.state.utility.lastfmScrobbles.summary),JSON.stringify({scrobbled:17,lastfm_total:12000,pending:1,can_submit:true}));
});

test('Integrations shows the remembered Last.fm total at once and later updates only that number',async()=>{
 // An earlier version's per-username key: read once, then moved into the one key (owner, 2026-12-04).
 const stored=new Map([['albumHaven.lastfmTotal.listener','12000'],['albumHaven.lastfmTotal.someone-else','5']]);
 const totalNode={textContent:'LastFM Total: 12,000'};let renders=0;let resolveTotal;const requests=[];
 const c=loadLastfmActions({
  getLocalStorageItem:key=>stored.has(key)?stored.get(key):'',setLocalStorageItem:(key,value)=>stored.set(key,value),
  removeLocalStorageItemsWithPrefix:prefix=>{const keys=[...stored.keys()].filter(key=>key.startsWith(prefix));keys.forEach(key=>stored.delete(key));return keys;},
  document:{querySelector:selector=>selector==='#utility-modal [data-lastfm-total]'?totalNode:null},
  renderUtilityModalContent(){renders+=1;},
  fetch:async(url)=>{requests.push(url);
   if(url==='/utilities/integrations/lastfm/scrobbles')return {ok:true,json:async()=>({ok:true,scrobbled:17,lastfm_total:null,lastfm_total_current:false,pending:3,can_submit:true})};
   assert.equal(url,'/utilities/integrations/lastfm/scrobbles?refresh_total=1');
   return new Promise(resolve=>{resolveTotal=resolve;});
  }});
 const lastfm={key:'lastfm',connected:true,api_configured:true,username:'listener'};
 c.state.utility.integrations=[lastfm];
 const load=c.loadLastfmScrobbleSummary(lastfm);
 assert.match(c.buildUtilityIntegrationDetail(lastfm),/LastFM Total: 12,000</);
 await load;
 assert.deepEqual(requests,['/utilities/integrations/lastfm/scrobbles','/utilities/integrations/lastfm/scrobbles?refresh_total=1']);
 assert.match(c.buildUtilityIntegrationDetail(lastfm),/Scrobbled: 17<[\s\S]*LastFM Total: 12,000<[\s\S]*Pending: 3</);
 const rendersBeforeFresh=renders;
 resolveTotal({ok:true,json:async()=>({ok:true,scrobbled:99,lastfm_total:12345,lastfm_total_current:true,pending:9,can_submit:true})});
 await new Promise(resolve=>setTimeout(resolve,0));
 assert.equal(totalNode.textContent,'LastFM Total: 12,345');
 assert.equal(renders,rendersBeforeFresh);
 assert.equal(JSON.stringify(c.state.utility.lastfmScrobbles.summary),JSON.stringify({scrobbled:17,lastfm_total:12345,pending:3,too_old:0,can_submit:true}));
 assert.deepEqual([...stored.keys()],['albumHaven.lastfmTotal'],'the per-username keys were moved away');
 assert.deepEqual(JSON.parse(stored.get('albumHaven.lastfmTotal')),{username:'listener',total:12345});
});

test('a failed Last.fm total refresh keeps the remembered number on screen',async()=>{
 const totalNode={textContent:''};let resolveTotal;
 const c=loadLastfmActions({
  getLocalStorageItem:key=>key==='albumHaven.lastfmTotal'?JSON.stringify({username:'listener',total:12000}):'',
  setLocalStorageItem(){assert.fail('nothing new to remember');},removeLocalStorageItemsWithPrefix:()=>[],
  document:{querySelector:()=>totalNode},
  fetch:async(url)=>url.endsWith('refresh_total=1')
   ? new Promise(resolve=>{resolveTotal=resolve;})
   : {ok:true,json:async()=>({ok:true,scrobbled:17,lastfm_total:null,lastfm_total_current:false,pending:3,can_submit:true})},
 });
 const lastfm={key:'lastfm',connected:true,api_configured:true,username:'listener'};
 await c.loadLastfmScrobbleSummary(lastfm);
 resolveTotal({ok:true,json:async()=>({ok:true,scrobbled:17,lastfm_total:null,lastfm_total_current:false,pending:3,can_submit:true})});
 await new Promise(resolve=>setTimeout(resolve,0));
 assert.equal(totalNode.textContent,'LastFM Total: 12,000');
 assert.equal(c.state.utility.lastfmScrobbles.summary.lastfm_total,12000);
});

test('missing measured statistics are unavailable rather than invented zero or sample values',()=>{
 const html=load().buildUtilityIntegrationDetail({key:'lastfm',connected:false,api_configured:false});
 assert.match(html,/Playback statistics/);assert.match(html,/Unavailable/);assert.doesNotMatch(html,/1,248|86 hours/);
});

test('playlist integration exposes only one disabled Import control',()=>{
 const html=load().buildUtilityIntegrationDetail({key:'local_playlist_import',target_options:[{title:'Album Top'}]});
 assert.equal((html.match(/<button\b/g)||[]).length,1);assert.match(html,/<button[^>]*disabled[^>]*>[\s\S]*Import/);
 assert.doesNotMatch(html,/data-analyze-local-playlist|textarea|target_recommendation|Album Top/);
});

test('Foobar uses shared format trigger and truthful unavailable import with left guide action',()=>{
 const html=load().buildUtilityIntegrationDetail({key:'foobar',help_route:'/utilities/integrations/foobar/help'});
 assert.match(html,/SQLite database/);assert.match(html,/data-foobar-format-trigger/);assert.match(html,/Playback Statistics XML/);
 assert.match(html,/data-foobar-import[^>]*disabled|disabled[^>]*data-foobar-import/);
 assert.match(html,/Read setup instructions/);assert.match(html,/unavailable in this build/i);assert.doesNotMatch(html,/<select|<iframe/);
});

test('root path rows keep browse and destructive remove inside one accessible input shell',()=>{
 const html=load().buildLibrarySettingsRootSection('main_library_roots','Main Library','');
 assert.match(html,/ui-path-input ui-input-action/);assert.match(html,/aria-label="Main Library path 1"/);
 assert.match(html,/data-browse-library-root="main_library_roots"/);assert.match(html,/aria-label="Choose Main Library folder 1"/);
 assert.match(html,/action-button--destructive/);assert.doesNotMatch(html,/C:\\Music|>Browse<|>Remove</);
});

test('picker cancellation leaves the draft and persistence untouched',async()=>{
 let fetched=[];const c=load({fetch:async(url,options)=>{fetched.push([url,options]);return {ok:true,json:async()=>({ok:true,path:'',parent_path:null,entries:[{name:'Music',path:'/approved/music'}]})};},showAppFormDialog:async()=>null});
 const before=JSON.stringify(c.state.utility.librarySettings.draft);
 assert.equal(await c.browseLibraryRootDraft('main_library_roots',0),false);
 assert.equal(JSON.stringify(c.state.utility.librarySettings.draft),before);
 assert.equal(fetched.length,1);assert.match(fetched[0][0],/^\/library-settings\/browse/);assert.notEqual(fetched[0][1]?.method,'POST');
});

for (const failed of [false, true]) test(`picker never submits the previous folder during ${failed ? 'failed' : 'pending'} child navigation`, async () => {
  let finishChild, observations;
  const response = path => ({ ok: true, json: async () => ({ ok: true, path, entries: [] }) });
  const c = load({ fetch: async url => {
    const target = new URL(url, 'https://fixture.invalid').searchParams.get('path');
    return target.endsWith('/child') ? new Promise(resolve => { finishChild = resolve; }) : response(target);
  } });
  const before = JSON.stringify(c.state.utility.librarySettings.draft);
  c.showAppFormDialog = async options => {
    let click; const enabled = [];
    const content = { innerHTML: '', addEventListener(_name, callback) { click = callback; }, removeEventListener() {}, setAttribute() {} };
    options.onMount(content, { setSubmitEnabled(value) { enabled.push(value); } });
    const navigate = path => click({ preventDefault() {}, target: { closest: () => ({ getAttribute: () => path }) } });
    await navigate('/approved/music');
    const child = navigate('/approved/music/child');
    const submit = () => { try { return options.onSubmit(); } catch (error) { return { error: error.message }; } };
    observations = { initialEnabled: options.submitEnabled, during: submit(), disabled: enabled.at(-1) };
    finishChild(failed ? { ok: false, json: async () => ({ ok: false, error: 'Directory unavailable' }) } : response('/approved/music/child'));
    await child;
    observations.after = submit(); observations.afterEnabled = enabled.at(-1);
    options.onClose(); return null;
  };
  await c.browseLibraryRootDraft('main_library_roots', 0);
  assert.equal(observations.initialEnabled, false);
  assert.match(observations.during.error || '', /loading|wait|folder first/i);
  assert.equal(observations.disabled, false);
  if (failed) { assert.match(observations.after.error || '', /folder first/i); assert.equal(observations.afterEnabled, false); }
  else { assert.equal(observations.after, '/approved/music/child'); assert.equal(observations.afterEnabled, true); }
  assert.equal(JSON.stringify(c.state.utility.librarySettings.draft), before);
});

test('absent picker grant fails closed before a filesystem request',async()=>{
 const c=load({fetch:()=>assert.fail('unauthorized filesystem request')});c.state.utility.librarySettings.allowedActions={};
 assert.equal(await c.browseLibraryRootDraft('main_library_roots',0),false);
});


test('Foobar guide fetches approved live copy into the wide reading owner and escapes content',async()=>{
 let dialog;const c=load({fetch:async url=>{assert.equal(url,'/utilities/integrations/foobar/help');return {ok:true,json:async()=>({ok:true,sections:[{title:'Portable profiles',body_markdown:'Keep backups. <script>bad</script>'}]})};},showAppFormDialog:async options=>{dialog=options;return null;}});
 await c.openUtilityFoobarGuide();assert.equal(dialog.mode,'reading');assert.match(dialog.contentHtml,/Portable profiles/);
 assert.match(dialog.contentHtml,/&lt;script>/);assert.doesNotMatch(dialog.contentHtml,/<iframe|<script>/);
});


test('late guide and folder responses cannot reopen a different Settings section',async()=>{
 for (const kind of ['guide','folder']) {
  let finish, dialogs=0;const c=load({fetch:()=>new Promise(resolve=>{finish=resolve;}),showAppFormDialog:async()=>{dialogs++;return null;}});
  c.state.utility.activeTab='integrations';c.state.utility.selectedIntegrationKey=kind==='guide'?'foobar':'library';
  const pending=kind==='guide'?c.openUtilityFoobarGuide():c.browseLibraryRootDraft('main_library_roots',0);
  c.state.utility.activeTab='rules';
  finish({ok:true,json:async()=>({ok:true,sections:[],entries:[],path:''})});await pending;assert.equal(dialogs,0);
 }
});


test('remove then add preserves unique root IDs for saved move policy',()=>{
 const c=load();c.state.utility.librarySettings.draft.main_library_roots=[{id:'main_library_roots-2',path:'/approved/second'}];
 c.addLibraryRootDraftEntry('main_library_roots');const roots=c.state.utility.librarySettings.draft.main_library_roots;
 assert.notEqual(roots[0].id,roots[1].id);
});


test('integration navigation uses the four approved section names',()=>{
 const c=load();c.state.utility.integrations=[{key:'lastfm',title:'Last.FM'},{key:'foobar',title:'Foobar2000'},{key:'local_playlist_import',title:'Import Local Playlist'}];
 assert.deepEqual(Array.from(c.buildUtilityIntegrationItems(),item=>item.title),['Library','Scrobbling','Foobar2000','Import Local Playlist']);
});

test('guide markdown renders safe paragraphs lists and code instead of raw syntax',()=>{
 const c=load();const html=c.formatUtilityGuideMarkdown('Read `portable_mode_enabled`.\n\n1. Open preferences.\n2. Copy the preset.\n\n```\nheader\nbody\n```\n\n<script>bad</script>');
 assert.match(html,/<p>Read <code>portable_mode_enabled<\/code>\.<\/p>/);assert.match(html,/<ol><li>Open preferences\.<\/li><li>Copy the preset\.<\/li><\/ol>/);
 assert.match(html,/<pre><code>header\nbody<\/code><\/pre>/);assert.doesNotMatch(html,/<script>|```/);
});

test('picker selects only server-returned paths and changes draft only after Choose',async()=>{
 const requests=[];const c=load({fetch:async url=>{requests.push(url);return {ok:true,json:async()=>({ok:true,path:requests.length===1?'':'/approved/album',parent_path:null,entries:[{name:'Album',path:'/approved/album'}]})};}});
 const before=c.state.utility.librarySettings.draft.main_library_roots[0].path;
 c.showAppFormDialog=async options=>{
  const listeners={};const content={innerHTML:'',addEventListener:(name,fn)=>{listeners[name]=fn;},removeEventListener:(name)=>{delete listeners[name];}};
  options.onMount(content);await listeners.click({preventDefault(){},target:{closest:()=>({getAttribute:()=>'/approved/album'})}});
  assert.equal(c.state.utility.librarySettings.draft.main_library_roots[0].path,before);
  const result=options.onSubmit();options.onClose();return result;
 };
 assert.equal(await c.browseLibraryRootDraft('main_library_roots',0),true);
 assert.equal(c.state.utility.librarySettings.draft.main_library_roots[0].path,'/approved/album');
 assert.equal(requests.length,2);assert.match(requests[1],/path=%2Fapproved%2Falbum/);
});


test('integration selection retains mounted tree buttons and scroll instead of rebuilding',()=>{
 const c=load();const keys=['library','lastfm','foobar','local_playlist_import'];
 const nodes=keys.map(key=>({getAttribute:()=>key,remove:()=>assert.fail('existing row removed')}));
 nodes.forEach((node,index)=>Object.defineProperty(node,'nextElementSibling',{get:()=>nodes[index+1]||null}));
 const list={dataset:{utilityNavigationOwner:'integrations'},scrollTop:123,querySelectorAll:()=>nodes,get firstElementChild(){return nodes[0];},insertBefore:()=>assert.fail('existing row moved'),set innerHTML(value){assert.fail('tree rebuilt');}};
 c.getUtilityModalElements=()=>({overlay:{},list,detail:{innerHTML:''},count:{}});
 c.window.NavigationTree={setItemSelected:(node,selected)=>{node.selected=selected;}};
 c.state.utility.integrations=keys.slice(1).map(key=>({key,title:key}));c.state.utility.selectedIntegrationKey='lastfm';
 c.buildUtilityIntegrationDetail=()=>'<div>Detail</div>';
 c.renderUtilityIntegrations();assert.equal(nodes[1].selected,true);
 c.state.utility.selectedIntegrationKey='foobar';c.renderUtilityIntegrations();
 assert.equal(nodes[1].selected,false);assert.equal(nodes[2].selected,true);assert.equal(list.scrollTop,123);
});

test('integration tree rows use the registered NavigationTree component',()=>{
 const c=load();let options;c.window.NavigationTree={renderItem:value=>{options=value;return 'shared-tree';}};
 assert.equal(c.buildUtilityIntegrationListItem({key:'foobar',title:'Foobar2000'},true),'shared-tree');
 assert.equal(options.label,'Foobar2000');assert.equal(options.attributes['data-utility-integration-key'],'foobar');
});


test('clicking the selected integration does not reload or replace its detail',async()=>{
 const c=load({document:{querySelectorAll:()=>[]}});c.state.coverLookup={};c.state.utility.selectedIntegrationKey='foobar';
 vm.runInContext(fs.readFileSync(path.join(root,'music_app/static/js/runtime/bootstrap-utility-event-handlers.js'),'utf8'),c);
 let selections=0,renders=0;c.handleLibrarySettingsIntegrationSelection=()=>{selections++;return false;};c.renderUtilityModalContent=()=>{renders++;};
 await c.handleUtilityBootstrapClick({preventDefault(){},target:{closest:selector=>selector==='[data-utility-integration-key]'?{getAttribute:()=> 'foobar'}:null}});
 assert.equal(selections,0);assert.equal(renders,0);
});

test('clicking Submit dispatches the pending Last.fm scrobble action',async()=>{
 const c=load({document:{querySelectorAll:()=>[]}});c.state.coverLookup={};
 vm.runInContext(fs.readFileSync(path.join(root,'music_app/static/js/runtime/bootstrap-utility-event-handlers.js'),'utf8'),c);
 let submissions=0,prevented=false;c.submitPendingLastfmScrobbles=async()=>{submissions++;};
 await c.handleUtilityBootstrapClick({preventDefault(){prevented=true;},target:{closest:selector=>selector==='[data-submit-lastfm-scrobbles="1"]'?{}:null}});
 assert.equal(prevented,true);assert.equal(submissions,1);
});


for (const stage of ['initial', 'navigation']) for (const transition of ['section', 'tab', 'settings-owner', 'utility-owner']) {
  test(`late picker ${stage} error stays with its ${transition} owner`, async () => {
    const toasts = []; let rejectRead;
    const c = load({ showToast: message => toasts.push(message) });
    c.state.utility.activeTab = 'integrations'; c.state.utility.selectedIntegrationKey = 'library';
    const leave = () => {
      if (transition === 'section') c.state.utility.selectedIntegrationKey = 'foobar';
      if (transition === 'tab') c.state.utility.activeTab = 'rules';
      if (transition === 'settings-owner') c.state.utility.librarySettings = { ...c.state.utility.librarySettings };
      if (transition === 'utility-owner') c.state.utility = { ...c.state.utility };
    };
    c.fetch = url => {
      if (stage === 'navigation' && url.endsWith('path=')) return Promise.resolve({ ok: true, json: async () => ({ok:true,path:'',entries:[]}) });
      return new Promise((_resolve, reject) => { rejectRead = reject; });
    };
    c.showAppFormDialog = async options => {
      assert.equal(stage, 'navigation');
      let click;
      const content = { addEventListener(_event, callback) {click=callback;}, removeEventListener() {}, setAttribute() {} };
      options.onMount(content, {setSubmitEnabled() {}});
      const navigation = click({preventDefault() {}, target:{closest:()=>({getAttribute:()=>'/approved/child'})}});
      leave(); rejectRead(new Error('Directory unavailable'));
      await navigation; options.onClose(); return null;
    };
    const pending = c.browseLibraryRootDraft('main_library_roots', 0);
    if (stage === 'initial') { leave(); rejectRead(new Error('Directory unavailable')); }
    assert.equal(await pending, false);
    assert.deepEqual(toasts, []);
  });
}

// Owner (2026-11-21): Submit is optimistic until the worker saves; the worker's actual
// numbers then replace it, and a failed run rolls back to the numbers before Submit.
test('an optimistic Submit is replaced by the numbers the worker actually saved',async()=>{
 const server = lastfmSubmissionServer({
  submit: queuedSubmit(120),
  progress: [{ scrobbled: 127, pending: 10, submission: { state: 'idle', error: '' } }],
  summary: { scrobbled: 127, lastfm_total: 12110, pending: 10, submission: { state: 'idle', error: '' } },
 });
 const c = connectedLastfmSubmission(server);
 await c.submitPendingLastfmScrobbles();
 assert.equal(JSON.stringify(c.state.utility.lastfmScrobbles.summary), JSON.stringify({ scrobbled: 137, lastfm_total: 12120, pending: 0, can_submit: true }));
 await runLastfmPolls(server);
 assert.equal(JSON.stringify(c.state.utility.lastfmScrobbles.summary), JSON.stringify({ scrobbled: 127, lastfm_total: 12110, pending: 10, too_old: 0, can_submit: true }));
 assert.equal(c.state.utility.lastfmScrobbles.preSubmitSummary, null);
});

test('a failed run rolls the optimistic Submit back to the previous numbers with the readable error',async()=>{
 const alerts = [], shown = [];
 const error = 'Some pending scrobbles could not be submitted to Last.fm.';
 const server = lastfmSubmissionServer({
  submit: queuedSubmit(120),
  progress: [{ scrobbled: 17, pending: 120, submission: { state: 'failed', error } }],
  summary: { scrobbled: 17, lastfm_total: 12000, pending: 120, submission: { state: 'failed', error } },
 });
 const c = connectedLastfmSubmission(server, {
  showRepairAlert: (...args) => alerts.push(args),
  renderUtilityModalContent: () => shown.push(c.state.utility.lastfmScrobbles.summary && c.state.utility.lastfmScrobbles.summary.pending),
 });
 await c.submitPendingLastfmScrobbles();
 assert.equal(c.state.utility.lastfmScrobbles.summary.pending, 0, 'optimistic before the worker answers');
 await runLastfmPolls(server);
 assert.ok(shown.indexOf(120) > shown.indexOf(0), 'the rollback is painted after the optimistic numbers');
 assert.equal(JSON.stringify(c.state.utility.lastfmScrobbles.summary), JSON.stringify({ scrobbled: 17, lastfm_total: 12000, pending: 120, too_old: 0, can_submit: true }));
 assert.equal(c.state.utility.lastfmScrobbles.submitting, false);
 assert.deepEqual(alerts, [[error, 'error', null]]);
});

test('a failed run rolls back even when the refresh after it fails',async()=>{
 const alerts = [];
 const server = lastfmSubmissionServer({
  submit: queuedSubmit(120),
  progress: [{ scrobbled: 17, pending: 120, submission: { state: 'failed', error: 'Last.fm is unavailable.' } }],
  summaryFails: true,
 });
 const c = connectedLastfmSubmission(server, { showRepairAlert: (...args) => alerts.push(args) });
 await c.submitPendingLastfmScrobbles();
 await runLastfmPolls(server);
 assert.equal(JSON.stringify(c.state.utility.lastfmScrobbles.summary), JSON.stringify({ scrobbled: 17, lastfm_total: 12000, pending: 120, can_submit: true }));
 assert.deepEqual(alerts, [['Last.fm is unavailable.', 'error', null]]);
});

test('listens Last.fm can no longer take are counted readably, and the line is absent while there are none', () => {
  const c = load();
  c.state.utility.lastfmScrobbles.summary = { scrobbled: 17, lastfm_total: 12000, pending: 0, too_old: 2, can_submit: true };
  assert.match(c.buildUtilityIntegrationDetail({ key: 'lastfm', connected: true }),
    /data-lastfm-too-old[^>]*>Too old for Last\.fm: 2\. Listened more than 14 days ago; Last\.fm no longer accepts it</);
  c.state.utility.lastfmScrobbles.summary = { scrobbled: 17, lastfm_total: 12000, pending: 0, too_old: 0, can_submit: true };
  assert.doesNotMatch(c.buildUtilityIntegrationDetail({ key: 'lastfm', connected: true }), /data-lastfm-too-old/);
});

test('the device remembers the Last.fm total of the current username only, replaced when it changes',async()=>{
 const stored=new Map();
 const c=loadLastfmActions({
  getLocalStorageItem:key=>stored.has(key)?stored.get(key):'',setLocalStorageItem:(key,value)=>stored.set(key,value),
  removeLocalStorageItemsWithPrefix:()=>[],
 });
 c.rememberLastfmTotal('first-user',10);
 assert.equal(c.readRememberedLastfmTotal('first-user'),10);
 c.rememberLastfmTotal('second-user',20);
 assert.equal(c.readRememberedLastfmTotal('first-user'),null,"another username's total is not shown");
 assert.equal(c.readRememberedLastfmTotal('second-user'),20);
 assert.deepEqual([...stored.keys()],['albumHaven.lastfmTotal']);
});

// FTC-PLAYBACK-OFFLINE-009 (run 51022548035): the page's read was answered at 40.022 and the listen's save confirmed
// at 40.023, so the open page stayed one play behind until it was reopened.
const LISTEN_STATISTICS_URL = '/utilities/integrations/lastfm/scrobbles?progress=1';

/** An Integrations page with [shown] full plays on it; [server] is what the server counts now. */
function openStatisticsPage({ shown = 86, connected = false, open = true } = {}) {
  const server = { fullPlays: shown, scrobbled: 17, pending: 0 };
  const lastfm = () => ({ key: 'lastfm', connected, api_configured: true, username: 'listener', user_timezone: 'America/Denver',
    listen_history_count: server.scrobbled, pending_scrobble_count: server.pending,
    playback_statistics: { full_plays: server.fullPlays, partial_plays: 80, total_listening_seconds: 26460 } });
  const requests = [], timers = new Map(), writes = [];
  let nextTimer = 1, renders = 0, held = null;
  const node = (name, text) => ({ get textContent() { return text; }, set textContent(value) { text = value; writes.push(name); } });
  const nodes = { plays: node('full plays', String(shown)), partial: node('partial plays', '80'), time: node('listening time', '7 hours 21 minutes'),
    scrobbled: node('scrobbled', 'Scrobbled: 17'), pending: node('pending', 'Pending: 0'),
    submit: { disabled: true, setAttribute() {} } };
  const detail = { scrollTop: 40,
    querySelectorAll: () => [nodes.plays, nodes.partial, nodes.time],
    querySelector: (selector) => (!connected ? null : { '[data-lastfm-scrobbled]': nodes.scrobbled,
      '[data-lastfm-pending]': nodes.pending, '[data-submit-lastfm-scrobbles]': nodes.submit }[selector] || null) };
  Object.defineProperty(detail, 'innerHTML', { set() { throw new Error('the page was drawn again'); } });
  const overlay = { hidden: !open };
  const c = loadLastfmActions({
    getUtilityModalElements: () => ({ overlay, detail }),
    renderUtilityModalContent: () => { renders += 1; },
    scheduleBrowserTimeout: (callback, delay) => { timers.set(nextTimer, { callback, delay }); return nextTimer++; },
    clearBrowserTimeout: (id) => timers.delete(id),
    fetch: async (url) => {
      requests.push(url);
      const body = url === '/utilities/integrations' ? { ok: true, integrations: [lastfm()] }
        : { ok: true, scrobbled: server.scrobbled, pending: server.pending, can_submit: true, playback_statistics: lastfm().playback_statistics };
      if (held) await held;
      return { ok: true, json: async () => body };
    },
  });
  Object.assign(c.state.utility, { activeTab: 'integrations', integrations: [lastfm()], integrationsLoaded: true });
  if (connected) c.state.utility.lastfmScrobbles.summary = { scrobbled: 17, lastfm_total: 12000, pending: 0, can_submit: true };
  const settle = async () => {
    for (let turn = 0; turn < 20; turn += 1) await Promise.resolve();
  };
  /** The page's own wait after the last confirmed save runs out. */
  const elapse = async () => {
    const due = [...timers.values()];
    timers.clear();
    due.forEach(({ callback }) => callback());
    await settle();
  };
  const hold = () => { let release; held = new Promise((resolve) => { release = resolve; }); return () => { held = null; release(); }; };
  return { c, server, requests, timers, writes, nodes, detail, overlay, settle, elapse, hold, renders: () => renders };
}

for (const connected of [false, true]) {
  test(`a listen confirmed after the ${connected ? 'connected ' : ''}page was read shows the new count, changing only that number`, async () => {
    const page = openStatisticsPage({ connected });
    await page.c.loadUtilityIntegrations(true);
    await page.settle();
    const [renders, requests] = [page.renders(), page.requests.length];

    page.server.fullPlays = 87;
    page.c.refreshListenStatisticsAfterSave();
    await page.elapse();

    assert.equal(page.nodes.plays.textContent, '87');
    assert.deepEqual(page.writes, ['full plays'], 'no other number is touched');
    assert.deepEqual(page.requests.slice(requests), [LISTEN_STATISTICS_URL]);
    assert.equal(page.renders(), renders, 'the page is not drawn again');
    assert.equal(page.detail.scrollTop, 40);
    assert.match(page.c.buildUtilityIntegrationDetail(page.c.state.utility.integrations[0]), /Full plays<\/dt><dd>87</, 'a later render keeps it');
  });
}

test('a listen left unsent to Last.fm shows in Pending and makes Submit available', async () => {
  const page = openStatisticsPage({ connected: true });
  page.server.pending = 1;
  page.c.refreshListenStatisticsAfterSave();
  await page.elapse();
  assert.equal(page.nodes.pending.textContent, 'Pending: 1');
  assert.equal(page.nodes.submit.disabled, false);
  assert.equal(page.c.state.utility.lastfmScrobbles.summary.lastfm_total, 12000, 'the Last.fm total stays');
});

test('a running Submit keeps its expected numbers, and its rollback keeps the new play', async () => {
  const page = openStatisticsPage({ connected: true });
  const owner = page.c.state.utility.lastfmScrobbles;
  Object.assign(owner, { submitting: true, preSubmitSummary: { ...owner.summary, pending: 3 } });
  Object.assign(page.server, { fullPlays: 87, pending: 2 });
  page.c.refreshListenStatisticsAfterSave();
  await page.elapse();
  assert.equal(page.nodes.plays.textContent, '87');
  assert.equal(page.nodes.pending.textContent, 'Pending: 0');
  assert.equal(owner.preSubmitSummary.pending, 3);
  assert.equal(owner.preSubmitSummary.playback_statistics.full_plays, 87);
});

test('a listen confirmed while the page is being read is read once more after it', async () => {
  const page = openStatisticsPage();
  const answer = page.hold();
  const opening = page.c.loadUtilityIntegrations(true);
  await page.settle();
  page.server.fullPlays = 87;
  page.c.refreshListenStatisticsAfterSave();
  await page.elapse();
  assert.deepEqual(page.requests, ['/utilities/integrations'], 'it waits for the read on its way');
  answer();
  await opening;
  await page.settle();
  assert.deepEqual(page.requests, ['/utilities/integrations', LISTEN_STATISTICS_URL]);
  assert.equal(page.nodes.plays.textContent, '87');
});

test('listens confirmed during the numbers\' own read cause one more read, however many they are', async () => {
  const page = openStatisticsPage();
  page.c.refreshListenStatisticsAfterSave();
  const answer = page.hold();
  await page.elapse();
  for (let listen = 1; listen <= 3; listen += 1) {
    page.server.fullPlays = 86 + listen;
    page.c.refreshListenStatisticsAfterSave();
    await page.elapse();
  }
  assert.equal(page.requests.length, 1);
  answer();
  await page.settle();
  assert.equal(page.requests.length, 2);
  assert.equal(page.nodes.plays.textContent, '89');
});

test('a page closed before its read is sent asks nothing, and a failed read keeps the numbers', async () => {
  const page = openStatisticsPage();
  page.c.refreshListenStatisticsAfterSave();
  page.overlay.hidden = true;
  await page.elapse();
  assert.deepEqual(page.requests, []);

  page.overlay.hidden = false;
  page.c.console = { warn() {}, error() {} };
  page.c.fetch = async () => ({ ok: false, json: async () => ({ ok: false }) });
  page.c.refreshListenStatisticsAfterSave();
  await page.elapse();
  assert.deepEqual(page.writes, []);
});

for (const failure of ['the request', 'the redraw after it']) {
  test(`after a page load failed in ${failure} and was retried, a saved listen still updates the numbers`, async () => {
    const page = openStatisticsPage();
    page.c.console = { warn() {}, error() {} };
    const { fetch, renderUtilityModalContent } = page.c;
    let fail;
    page.c.fetch = () => new Promise((_resolve, reject) => { fail = () => reject(new TypeError('Failed to fetch')); });
    const opening = page.c.loadUtilityIntegrations(true);
    opening.catch(() => {});
    // A listen confirmed during that load waits for it.
    page.c.refreshListenStatisticsAfterSave();
    await page.elapse();
    if (failure !== 'the request') page.c.renderUtilityModalContent = () => { throw new Error('render failed'); };
    page.c.fetch = fetch;
    fail();
    await page.settle();
    Object.assign(page.c, { renderUtilityModalContent });

    page.c.state.utility.integrationsLoading = false;
    await page.c.loadUtilityIntegrations(true);
    await page.settle();
    page.server.fullPlays = 87;
    page.c.refreshListenStatisticsAfterSave();
    await page.elapse();
    assert.equal(page.requests.at(-1), LISTEN_STATISTICS_URL);
    assert.equal(page.nodes.plays.textContent, '87');
  });
}

test('bounded interaction: confirmed listens read an open statistics page once, and a closed one never', async () => {
  await measureInteractionContract('js:runtime/utility-loaders-and-cover-lookup.js#readListenStatistics', {
    setup: (listens) => ({ ...openStatisticsPage(), listens }),
    async act(page) {
      const before = page.requests.length;
      page.server.fullPlays += 1;
      for (let listen = 0; listen < page.listens; listen += 1) page.c.refreshListenStatisticsAfterSave();
      assert.equal(page.timers.size, 1);
      await page.elapse();
      return { requests: page.requests.slice(before) };
    },
    async unrelatedChange(page) {
      const before = page.requests.length;
      for (const [hidden, activeTab] of [[true, 'integrations'], [false, 'appearance']]) {
        page.overlay.hidden = hidden;
        page.c.state.utility.activeTab = activeTab;
        page.c.refreshListenStatisticsAfterSave();
        assert.equal(page.timers.size, 0, 'nothing waits either');
        await page.elapse();
      }
      return { requests: page.requests.slice(before) };
    },
  });
});

test('the Last.fm settings offer to show or hide Last.fm listens on this device', () => {
  for (const shown of [true, false]) {
    const html = load({ showsTrackListens: () => shown }).buildUtilityIntegrationDetail({ key: 'lastfm', connected: true, api_configured: true, username: 'listener' });
    assert.match(html, /aria-label="Show public Last\.fm play counts on this device"/);
    assert.equal(/data-lastfm-choice="show_listens"[^>]* checked>/.test(html), shown);
  }
});
