// Node-only unit test of the exact JS delivered in the local HTML, with a minimal event target.
// No browser, network, model token or third-party modules required.
const {readFileSync}=require("node:fs");
const assert=require("node:assert/strict");
const vm=require("node:vm");
const {join}=require("node:path");
const html=readFileSync(join(__dirname,"../DeepCheck.html"),"utf8");
assert(!html.includes("__CASE_PAYLOAD__"));
const source=html.split("<script>")[1].split("</script>")[0];
const elements={}, events={}, storage={};
const element=(id)=>elements[id]??=( {dataset:{},innerHTML:"",textContent:"",focus(){},close(){this.open=false},showModal(){this.open=true}} );
const document={getElementById:element,querySelector:element,addEventListener:(type,fn)=>events[type]=fn};
const context={document,window:{scrollTo(){},print(){this.printed=true}},localStorage:{
 getItem:key=>storage[key],setItem:(key,val)=>storage[key]=val
}};
vm.createContext(context);
vm.runInContext(source,context);
const act=(action,data={})=>events.click({target:{closest(){return {dataset:{action,...data}}}}});
const read=()=>elements.app.innerHTML;
const check=(term)=>assert.ok(read().includes(term),"Expected "+term);
const hide=(term)=>assert(!read().includes(term),"Should not display "+term);
const submit=value=>{element("target").value=value;events.submit({target:{id:"lookup"},preventDefault(){}})};
const pick=(n,checked)=>events.change({target:{dataset:{doc:String(n)},checked}});
check("Deep Check");submit("123451");assert(element("hint").textContent.includes("美的"));
let count=0;
for(const [ticker,name,actual,direction] of [["000333.SZ","美的集团","439.45","低估"],["海尔","海尔智家","195.53","高估"]]){
 for(const mode of ["financial","research","comprehensive"]){
  for(let set=mode==="financial"?0:1;set<=(mode==="financial"?0:7);set++){
   act("home");submit(ticker);check(name);
   act("mode",{mode});act("all");assert(element("run").disabled);
   pick(-1,mode!=="research");
   for(let i=0;i<3;i++)pick(i,!!(set&(1<<i)));
   assert(!element("run").disabled);act("run");hide(actual);hide("undefined");hide("NaN");
   check("证据索引");check("揭晓 2025 年报");
   if(mode==="financial")hide("预测背后");
   if(mode==="research")hide("经营数据核对");
   if(name==="海尔智家"&&mode==="comprehensive"&&(set&4))check("830.10");
   else hide("830.10");
   act("reveal");check(actual);hide("undefined");hide("NaN");
   if(mode!=="financial")check(direction);
   if(set===7){
    act("compare");check("+9.84");check("-17.85");act("return");check(actual)
   }
   act("reveal");hide(actual);count++;
  }
 }
}
act("history");assert(element("modal").open);act("resume",{i:0});check("海尔智家");hide("195.53");
events.change({target:{id:"depth",value:"brief"}});hide("证据索引");act("expand");check("证据索引");
act("print");assert(context.window.printed);act("edit");check("选择研究资料");
for(const name of ["method","guide"]){act(name);assert(element("modal").open);act("close")}
console.log("Passed",count,"case / mode / material combinations, plus history, navigation and print event.");
