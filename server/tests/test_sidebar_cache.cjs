const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const script = require('node:fs').readFileSync(require('node:path').join(__dirname, '../app/static/js/rbac_sidebar.js'), 'utf8');
const key = 'dcrystal_sidebar_1';
const token = sub => 'x.' + Buffer.from(JSON.stringify({sub, exp: 2000000000})).toString('base64url') + '.x';
const menus = [{url:'/a', title:'A'}, {url:'/b', title:'B'}];
function setup(age = 0) {
    let now = 1800000000000;
    const events = {}, pending = [];
    const store = new Map([['access_token', token('1')]]);
    function cache(items) {
        store.set(key, JSON.stringify({version:1, user_id:'1', cached_at:now-age, sidebar_menus:items}));
    }
    cache(menus);
    const localStorage = {getItem:k=>store.get(k) ?? null, setItem:(k,v)=>store.set(k,v), removeItem:k=>store.delete(k)};
    const element = () => ({children:[], append(n){this.children.push(n)}, setAttribute(){}, addEventListener(){}});
    const container = {...element(), scrollTop:0, replaceChildren(f){this.children=f?.children || [];this.scrollTop=0}};
    const listen = (name, fn) => events[name]=fn;
    const window = {location:{pathname:'/a'}, addEventListener:listen};
    const document = {addEventListener:listen, getElementById:()=>container, createDocumentFragment:element,
        createElement:element, dispatchEvent(){}};
    vm.runInNewContext(script,{window,document,localStorage,atob,CustomEvent,Date:{now:()=>now},
        fetch:()=>new Promise(resolve=>pending.push(resolve))});
    function reply(items, status=200, index=0) {
        pending.splice(index,1)[0]({status,ok:status===200,json:async()=>({sidebar_menus:items,permissions:['read']})});
    }
    return {window,events,container,store,reply,pending,cache,advance:ms=>now+=ms};
}
test('cache renders synchronously, identical responses keep nodes, changes keep scroll', async()=>{
    const {window,events,container,reply}=setup();
    const load=events.DOMContentLoaded();
    const first=container.children[0];
    assert.equal(first.href,'/a');
    reply(menus); await load;
    assert.equal(container.children[0],first);
    container.scrollTop=24;
    const update=window.reloadSidebar();
    reply([...menus].reverse()); await update;
    assert.equal(container.children[0].href,'/b');
    assert.equal(container.scrollTop,24);
});
test('empty preferences win over a slow earlier response',async()=>{
    const {window,store,reply,container}=setup();
    const old=window.reloadSidebar(), fresh=window.reloadSidebar();
    reply([],200,1); await fresh;
    reply(menus); await old;
    assert.equal(container.children.length,0);
    assert.deepEqual(JSON.parse(store.get(key)).sidebar_menus,[]);
});
test('expired cache is skipped and transient failures retain only fresh menus',async()=>{
    for (const age of [0,86400000]) {
        const {window,container,reply}=setup(age);
        const load=window.reloadSidebar();
        assert.equal(container.children.length,age?0:2);
        reply(null,503); await load;
        assert.equal(container.children[0].textContent || container.children[0].href,age?'Retry menu':'/a');
    }
});
test('denied access and logout clear shortcuts',async()=>{
    for (const status of [401,403,200]) {
        const {window,container,store,reply}=setup();
        const load=window.reloadSidebar();
        if(status===200) window.clearSidebarCache();
        reply(menus,status); await load;
        assert.equal(store.has(key),false);
        assert.equal(container.children.length,0);
    }
});
test('focus throttling, cross-tab updates and account isolation',async()=>{
    const {events,cache,advance,pending,container,store,reply}=setup();
    const load=events.DOMContentLoaded();
    reply(menus); await load;
    events.focus(); assert.equal(pending.length,0);
    advance(60000); events.focus(); events.visibilitychange();
    assert.equal(pending.length,1);
    cache([menus[1]]); events.storage({key});
    assert.equal(container.children[0].href,'/b');
    store.set('access_token',token('2')); events.storage({key:'access_token'});
    assert.equal(container.children.length,0);
    reply(menus); await new Promise(setImmediate);
    assert.equal(container.children.length,0);
});
test('another tab removing a shortcut supersedes an older request',async()=>{
    const {events,cache,container,reply}=setup();
    const load=events.DOMContentLoaded();
    cache([]); events.storage({key});
    reply(menus); await load;
    assert.equal(container.children.length,0);
});
