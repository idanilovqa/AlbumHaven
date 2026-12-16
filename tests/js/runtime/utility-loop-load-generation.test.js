const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');
const source = fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/js/runtime/utility-loaders-and-cover-lookup.js'), 'utf8');
const loader = source.slice(source.indexOf('async function loadUtilityLoops('), source.indexOf('function normalizeUtilityLogHistoryRevision('));
function harness() {
  let resolve; const pending = new Promise(done => { resolve = done; });
  const events=[];
  const context=vm.createContext({state:{utility:{loops:[{id:'existing'}],activeTab:'loops',loopDataGeneration:4,loopMutationGeneration:2}},
    fetch:()=>pending,renderUtilityModalContent:()=>events.push('render'),showToast:()=>events.push('toast'),console,
    groupUtilityLoops:items=>[{key:'track:1',loops:items}],collapseAllUtilityLoopGroups(){},syncLoopCreateCapability(){}});
  vm.runInContext(loader,context);
  return {context,events,resolve:()=>resolve({ok:true,json:async()=>({ok:true,allowed_actions:{'library.loops.create':true},loops:[{id:'stale'}]})})};
}
test('fresh authorized load advances data generation so older reorder cannot replace cache',async()=>{
  const h=harness();const pending=h.context.loadUtilityLoops(true);
  assert.equal(h.context.state.utility.loopDataGeneration,5);h.resolve();await pending;
});

test('loop projection preserves independently verified log grants and revokes omitted loop grants',async()=>{
  const h=harness();
  h.context.state.utility.allowedActions={'library.logs.read':true,'library.logs.export':true,'library.loops.delete':true};
  const pending=h.context.loadUtilityLoops(true);h.resolve();await pending;
  assert.equal(h.context.state.utility.allowedActions['library.logs.export'],true);
  assert.equal(h.context.state.utility.allowedActions['library.logs.read'],true);
  assert.equal(h.context.state.utility.allowedActions['library.loops.delete'],false);
});
test('late loop load cannot write into a replacement account utility state or render it',async()=>{
  const h=harness();const pending=h.context.loadUtilityLoops(true);
  const next={loops:[{id:'other-account'}],loopsLoading:true,loopsLoadPromise:{current:true}};
  h.context.state.utility=next;h.events.length=0;h.resolve();await pending;
  assert.deepEqual(next.loops,[{id:'other-account'}]);assert.equal(next.loopsLoading,true);
  assert.deepEqual(next.loopsLoadPromise,{current:true});assert.deepEqual(h.events,[]);
});
test('load started before reorder cannot overwrite its newer cache or render stale rows',async()=>{
  const h=harness();const pending=h.context.loadUtilityLoops(true);
  h.context.state.utility.loopMutationGeneration+=1;h.context.state.utility.loops=[{id:'committed-order'}];
  h.events.length=0;h.resolve();await pending;
  assert.deepEqual(h.context.state.utility.loops,[{id:'committed-order'}]);assert.deepEqual(h.events,[]);
  assert.equal(h.context.state.utility.loopsLoading,false);
});
test('late loops response does not rerender the unrelated active tab',async()=>{
  const h=harness();const pending=h.context.loadUtilityLoops(true);
  h.context.state.utility.activeTab='rules';h.events.length=0;h.resolve();await pending;
  assert.deepEqual(h.events,[]);
});
test('main save invalidates an older pending loop list response before replacing its cache',async()=>{
  const h=harness();const pending=h.context.loadUtilityLoops(true);
  h.context.state.player={current:{path:'owned'},loopActive:true,loopStart:0,loopEnd:1,saveBusy:false};
  Object.assign(h.context,{showLoopNameDialog:async()=> 'Saved',setLoopActive(){},updatePlayerUi(){},
    buildUtilityLoopGroupKey:()=> 'track:1',fetch:async()=>({ok:true,json:async()=>({ok:true,loop:{id:'saved'},loops:[{id:'saved'}]})})});
  const player=fs.readFileSync(path.resolve(__dirname,'../../../music_app/static/js/runtime/player-loop-playback.js'),'utf8');
  vm.runInContext(player.slice(player.indexOf('async function saveCurrentLoop('),player.indexOf('function handlePlayerLoopEditKeydown(')),h.context);
  await h.context.saveCurrentLoop();h.events.length=0;h.resolve();await pending;
  assert.equal(h.context.state.utility.loops[0].id,'saved');assert.deepEqual(h.events,[]);
});
for(const operation of ['create','delete']) test(`saved ${operation} invalidates an earlier pending collection load`,async()=>{
  const h=harness();const pending=h.context.loadUtilityLoops(true);
  h.context.state.utility.loopEditors={existing:{active:true,startSeconds:0,endSeconds:1}};
  const expected=operation==='delete'?[]:[{id:'new-child'}];
  Object.assign(h.context,{showLoopNameDialog:async()=> 'Child',buildUtilityLoopGroupKey:()=> 'track:1',
    mountSavedLoopControls:()=>({}),getSavedLoopRangeDuration:()=>2,setSavedLoopEditorBusy(){},
    loopEditSessionExpiryController:{stop(){}},getSavedLoopExpiryOwnerId:()=> 'owner',cssEscape:value=>value,
    document:{querySelector:()=>null},fetch:async()=>({ok:true,json:async()=>({ok:true,loop:expected[0],loops:expected})})});
  const saved=fs.readFileSync(path.resolve(__dirname,'../../../music_app/static/js/runtime/utility-loop-playback.js'),'utf8');
  vm.runInContext(saved.slice(saved.indexOf('async function createLoopFromSavedLoop('),saved.indexOf('function getUtilityLoopOrderScope(')),h.context);
  if(operation==='create') await h.context.createLoopFromSavedLoop('existing');
  else await h.context.deleteSavedLoop('existing',{confirmed:true});
  h.events.length=0;h.resolve();await pending;
  assert.deepEqual(h.context.state.utility.loops,expected);assert.deepEqual(h.events,[]);
});

// A live change from elsewhere (FTC-SETTINGS-L02, FTC-UTIL-LOOPS-021): the open Loops list keeps what the user had
// open instead of collapsing every group and returning the detail to the group.
function backgroundHarness(loops) {
  const events = [];
  const context = vm.createContext({
    state: { utility: {
      loops: [{ id: 'a' }, { id: 'b' }], activeTab: 'loops', loopDataGeneration: 1, loopMutationGeneration: 0,
      collapsedLoopGroups: { 'track:1': false }, selectedLoopGroupKey: 'track:1', selectedLoopId: 'b', selectedLoopDetailMode: 'loop',
    } },
    fetch: async () => ({ ok: true, json: async () => ({ ok: true, allowed_actions: {}, loops }) }),
    renderUtilityModalContent: () => events.push('render'), showToast() {}, console, syncLoopCreateCapability() {},
    groupUtilityLoops: items => [
      { key: 'track:1', loops: items.filter(item => item.id !== 'n') },
      ...(items.some(item => item.id === 'n') ? [{ key: 'track:2', loops: items.filter(item => item.id === 'n') }] : []),
    ],
    collapseAllUtilityLoopGroups() { events.push('collapse-all'); },
  });
  vm.runInContext(loader, context);
  return { context, events };
}
test('a background loop refresh keeps expanded groups, the selected loop and its detail, with no loading render first', async () => {
  const h = backgroundHarness([{ id: 'a' }, { id: 'b' }, { id: 'n' }]);
  await h.context.loadUtilityLoops(true, { background: true });
  const utility = h.context.state.utility;
  assert.deepEqual({ ...utility.collapsedLoopGroups }, { 'track:1': false, 'track:2': true });
  assert.equal(utility.selectedLoopId, 'b');
  assert.equal(utility.selectedLoopDetailMode, 'loop');
  assert.deepEqual(h.events, ['render']);
});
test('a background loop refresh whose selected loop is gone selects the group as a full load does', async () => {
  const h = backgroundHarness([{ id: 'a' }]);
  await h.context.loadUtilityLoops(true, { background: true });
  assert.equal(h.context.state.utility.selectedLoopId, 'a');
  assert.equal(h.context.state.utility.selectedLoopDetailMode, 'group');
});
test('an ordinary forced loop load still collapses every group and shows the group detail', async () => {
  const h = backgroundHarness([{ id: 'a' }, { id: 'b' }]);
  await h.context.loadUtilityLoops(true);
  assert.deepEqual(h.events, ['render', 'collapse-all', 'render']);
  assert.equal(h.context.state.utility.selectedLoopDetailMode, 'group');
});
// FTC-SETTINGS-L02: the live event of this tab's own drag reads the loops already on screen; a redraw would replace
// the playing loop's audio element.
test('a background loop refresh that reads the loops on screen draws nothing, so a playing loop keeps its audio', async () => {
  const h = backgroundHarness([{ name: 'B', id: 'b' }, { id: 'a' }]);
  const utility = h.context.state.utility;
  Object.assign(utility, { loopsLoaded: true, allowedActions: {}, loops: [{ id: 'b', name: 'B' }, { id: 'a' }] });
  const shown = utility.loops;
  await h.context.loadUtilityLoops(true, { background: true });
  assert.deepEqual(h.events, []);
  assert.equal(utility.loops, shown);
  assert.equal(utility.loopsLoading, false);
  assert.equal(utility.selectedLoopDetailMode, 'loop');
});
// FTC-UTIL-LOOPS-021: a loop saved from the bottom player sends a live 'loops' event; Settings reopened on the
// Loops tab while that refresh ran drew "Loading loops...", and the refresh, reading the loops already in memory,
// drew nothing. The list stayed on its loading text with no loading under way.
test('a loop refresh whose loading text was drawn meanwhile draws the list when it ends, even unchanged', async () => {
  const h = backgroundHarness([{ name: 'B', id: 'b' }, { id: 'a' }]);
  const utility = h.context.state.utility;
  Object.assign(utility, { loopsLoaded: true, allowedActions: {}, loops: [{ id: 'b', name: 'B' }, { id: 'a' }] });
  const refresh = h.context.loadUtilityLoops(true, { background: true });
  h.context.noteUtilityLoopsLoadingShown();
  await refresh;
  assert.equal(utility.loopsLoading, false);
  assert.deepEqual(h.events, ['render']);
});
test('opening the Loops tab during a background refresh loads the list itself instead of joining the refresh', async () => {
  const fetches = [];
  const h = backgroundHarness([{ id: 'a' }]);
  const utility = h.context.state.utility;
  Object.assign(utility, { loopsLoaded: true, allowedActions: {}, loops: [{ id: 'a' }] });
  h.context.fetch = () => new Promise((resolve) => fetches.push(resolve));
  const refresh = h.context.loadUtilityLoops(true, { background: true });
  const generationAfterRefresh = utility.loopDataGeneration;
  const opened = h.context.loadUtilityLoops(true);
  assert.equal(utility.loopDataGeneration, generationAfterRefresh + 1);
  assert.equal(fetches.length, 2);
  const answer = { ok: true, json: async () => ({ ok: true, allowed_actions: {}, loops: [{ id: 'a' }, { id: 'n' }] }) };
  fetches[1](answer);
  await opened;
  fetches[0](answer);
  await refresh;
  assert.equal(utility.loopsLoading, false);
  assert.deepEqual(utility.loops.map(({ id }) => id), ['a', 'n']);
  assert.equal(h.events.at(-1), 'render');
});
test('a background refresh or a second open while a load runs joins it', async () => {
  let fetches = 0;
  const h = backgroundHarness([{ id: 'a' }]);
  const answer = { ok: true, json: async () => ({ ok: true, allowed_actions: {}, loops: [{ id: 'a' }] }) };
  h.context.fetch = async () => { fetches += 1; return answer; };
  const first = h.context.loadUtilityLoops(true);
  const joined = [h.context.loadUtilityLoops(true, { background: true }), h.context.loadUtilityLoops(true)];
  await Promise.all([first, ...joined]);
  assert.equal(fetches, 1);
});
test('a loop load a save superseded still replaces the loading text it left on screen', async () => {
  const h = harness();
  const pending = h.context.loadUtilityLoops(true);
  h.context.noteUtilityLoopsLoadingShown();
  h.context.state.utility.loopMutationGeneration += 1;
  h.context.state.utility.loops = [{ id: 'committed' }];
  h.events.length = 0;
  h.resolve();
  await pending;
  assert.deepEqual(h.context.state.utility.loops, [{ id: 'committed' }]);
  assert.deepEqual(h.events, ['render']);
});
test('a background loop refresh that reads another order draws it', async () => {
  const h = backgroundHarness([{ id: 'b' }, { id: 'a' }]);
  Object.assign(h.context.state.utility, { loopsLoaded: true, allowedActions: {} });
  await h.context.loadUtilityLoops(true, { background: true });
  assert.deepEqual(h.events, ['render']);
});
