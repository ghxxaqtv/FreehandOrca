// A narrow Pi extension host. No Pi prompt builder, agent loop, auth storage or model calls.
import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';
import { randomUUID, createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
const write = process.stdout.write.bind(process.stdout);
console.log = console.info = console.debug = (...a) => console.error(...a);
const send = data => write(JSON.stringify(data) + '\n');
const { loadExtensions, createExtensionRuntime } = await import(pathToFileURL(process.argv[2]));
let extensions = [], ctx, active = false, extra = '', prompt = '';
const definitions = () => extensions.flatMap(e => [...e.tools.values()].map(t => t.definition));
const commands = () => extensions.flatMap(e => [...e.commands.values()]);
async function event(name, fields = {}) {
  for (const extension of extensions) {
    for (const callback of extension.handlers.get(name) ?? []) {
      const r = await callback({type:name, ...fields}, ctx);
      if (r?.block) throw Error('extension veto');
      if (name === 'before_agent_start') {
        if (typeof r?.systemPrompt === 'string') fields.systemPrompt = r.systemPrompt;
        if (typeof r?.message?.content === 'string') extra += '\n' + r.message.content;
        if (r?.cancel) throw Error('extension cancelled');
      }
      if (name === 'tool_result' && r?.content) fields.content = r.content;
    }
  }
  return fields;
}
const notify = data => send({ui:{id:randomUUID(), ...data}});
async function start(a) {
  for (const x of a.extensions) {
    if (createHash('sha256').update(readFileSync(x.path)).digest('hex') !== x.sha256) throw Error('approval changed');
  }
  const runtime = createExtensionRuntime();
  runtime.getCommands = commands;
  runtime.getActiveTools = () => ['bash','orca_write_file', ...definitions().map(t=>t.name)];
  runtime.getAllTools = definitions;
  runtime.getSessionName = () => a.id;
  runtime.getThinkingLevel = () => a.level;
  const result = await loadExtensions(a.extensions.map(x => x.path), process.cwd(), undefined, runtime);
  if (result.errors.length || result.extensions.length !== a.extensions.length) throw Error('extension load');
  extensions = result.extensions;
  ctx = {cwd:process.cwd(), hasUI:true, isIdle:()=>!active, model:{provider:'freehand',id:a.model},
    getSystemPrompt:()=>prompt, hasPendingMessages:()=>false,
    sessionManager:{getSessionFile:()=>a.file, getSessionId:()=>a.id, getCwd:()=>process.cwd()},
    ui:{setStatus:(statusKey,statusText)=>notify({method:'setStatus',statusKey,statusText}),
        notify:(message,notifyType='info')=>notify({method:'notify',message,notifyType})}};
  await event('session_start',{reason:a.resume?'resume':'startup'});
  prompt=a.prompt;
  const initial=await event('before_agent_start',{prompt:a.text,systemPrompt:prompt,images:a.images});
  active=true;
  await event('agent_start');
  return {prompt:initial.systemPrompt+extra,tools:definitions().map(t=>({name:t.name,description:t.description,parameters:t.parameters,type:'function'}))};
}
async function run(a) {
  if(a.op==='start')return await start(a);
  if(a.op==='end'){
    active=false;
    await event('agent_end',{messages:[]});await event('session_shutdown',{reason:'quit'});return {};
  }
  const fields={toolName:a.name,toolCallId:a.id,input:a.args};
  if(a.op==='before')return await event('tool_call',fields);
  if(a.op==='after')return await event('tool_result',{...fields,content:[{type:'text',text:a.text}],isError:false});
  if(a.op==='execute'){
    const tool=definitions().find(t=>t.name===a.name);
    if(!tool)throw Error('unknown tool');
    return await tool.execute(a.id,a.args,new AbortController().signal,()=>{},ctx);
  }
  throw Error('unknown operation');
}
for await (const raw of createInterface({input:process.stdin,crlfDelay:Infinity})) {
  let a;
  try { a=JSON.parse(raw); send({result:await run(a)}); }
  catch(e) { if(process.env.FH_BRIDGE_TEST_TRACE==='1')console.error(e);send({error:'EXTENSION_FAILED'}); }
  if(a?.op==='end')break;
}
