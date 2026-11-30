const fs=require('fs'),vm=require('vm'),assert=require('node:assert/strict');
const html=fs.readFileSync('app/workspace.html','utf8'),nodes={};
function element(){return {value:'',textContent:'',children:[],checked:false,append(...items){this.children.push(...items)},replaceChildren(...items){this.children=items},add(item){this.children.push(item)},setAttribute(){},addEventListener(){},reset(){},reportValidity(){return true},click(){}}}
for(const m of html.matchAll(/\bid="([^"]+)"/g)){assert(!nodes[m[1]],'duplicate id');nodes[m[1]]=element()}
nodes.inputGroup.value='demand';nodes.radius.value='1';nodes.businessType.value='restaurant';
const fields=Object.fromEntries(['transactions_day','days_month','ticket','cogs_pct','payment_pct'].map(k=>[k,[k,'unit']]));
const catalog={fields,tasks:[['location','Check zoning']],plans:[],billing:{tiers:[{name:'Owner',scope:'One location'}]}};
const ctx=vm.createContext({Intl,console,URL,Blob,AbortController,setTimeout,clearTimeout,setInterval(){},Option:function(text,value){return {text,value}},window:{addEventListener(){}},document:{hidden:false,getElementById(id){assert(nodes[id],id);return nodes[id]},createElement:element},fetch:async()=>({ok:true,json:async()=>catalog})});
vm.runInContext(fs.readFileSync('app/assets/workspace.js','utf8'),ctx);
const run=code=>vm.runInContext(code,ctx);
(async()=>{
 await new Promise(resolve=>setImmediate(resolve));
 assert.match(nodes.notice.textContent,/ready/);
 assert.equal(nodes.costInputs.children.length,5);
 assert.equal(run('inputs.ticket.value'),null);
 assert.equal(nodes.tiers.children[0].children.at(-1).disabled,true);
 run("showReport({status:'incomplete',missing:['rent'],issues:[],evidence_issues:[],metrics:null})");
 assert.equal(nodes.cashMetric.textContent,'—');
 assert.match(nodes.reportStatus.textContent,/withheld/);
 run('lastReport={metrics:{}}; changed()');
 assert.equal(run('lastReport'),null);
 assert.equal(run('dirty'),true);
 run("sourceHealth({snapshot:{businesses:{status:'unavailable',message:'Connection failed'},demographics:{status:'unavailable',message:'No source'}},next_refresh:null})");
 assert.match(nodes.sourceHealth.children[0].children[1].textContent,/Connection failed/);
 assert.equal(nodes.sourceHealth.children[0].children.some(n=>/0 mapped/.test(n.textContent)),false);
 run("renderActuals({months:[{actual:{month:'2020-01',revenue:100,source:'TEST ONLY'},budget_revision:1,review:{cash_after_debt_reserve:-20,variances:{revenue:-10,labor:5,occupancy:0,cash_flow:-15},actions:['Review costs'],limits:'Test fixture'}}]})");
 assert.equal(nodes.actualResults.children.length,1);
 assert.match(nodes.actualResults.children[0].children[0].textContent,/2020-01/);
 run("catalog.billing.status='configured';catalog.account={email:'fixture@example.test',access:{active:false}};renderBilling()");
 assert.equal(nodes.savePlan.disabled,true);
 assert.equal(nodes.tiers.children[0].children.at(-1).disabled,false);
 assert.match(nodes.accountState.textContent,/inactive/);
 console.log('PASS: workspace initialization, missing inputs, disabled billing, stale evaluation invalidation and unavailable-source display.');
})().catch(error=>{console.error(error);process.exitCode=1});
