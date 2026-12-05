import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import crypto from 'node:crypto';
import { Workbook, SpreadsheetFile } from '@oai/artifact-tool';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const out=path.resolve(root,'../outputs/01a1aa44-9102-79b0-9f1a-f4a2b2d978cb');
await fs.mkdir(path.join(out,'previews'),{recursive:true});
const d=JSON.parse(await fs.readFile(path.join(root,'data/standard_samples.v0.1.json'),'utf8'));
let evaluation={runs:[],rows:[]};
try {evaluation=JSON.parse(await fs.readFile(path.join(root,'data/evaluation_summary.json'),'utf8'));} catch {}
const w=Workbook.create();
const names=['概览','要求矩阵','材料清单','河南技术响应','陕西技术响应','原表字段','待确认条款','模型评测','河南商务空表','河南报价空表','陕西报价空表'];
const sheets=Object.fromEntries(names.map(n=>[n,w.worksheets.add(n)]));
const colors={navy:'#263B60',ink:'#172B4D',muted:'#52647A',amber:'#FFF4D6',red:'#FCE5E5',light:'#EFF3F8'};
function col(i){let s='';for(i++;i;i=Math.floor((i-1)/26))s=String.fromCharCode(65+(i-1)%26)+s;return s;}
function base(s,lastCol,lastRow){
 s.showGridLines=false;
 s.getRange(`A1:${lastCol}${lastRow}`).format.font={name:'Arial',size:10,color:colors.ink};
 s.getRange(`A1:${lastCol}${lastRow}`).format.verticalAlignment='top';
}
function makeTable(name,title,headers,rows,widths,{start=5,editable=[],heights=true}={}){
 const s=sheets[name],end=col(headers.length-1),last=start+rows.length;
 base(s,end,last);s.getRange('A2').values=[[title]];s.getRange('A2').format.font={size:14,bold:true};
 s.getRange(`A${start}:${end}${start}`).values=[headers];
 if(rows.length)s.getRange(`A${start+1}:${end}${last}`).values=rows;
 const tab=s.tables.add(`A${start}:${end}${last}`,true,'TenderTable'+names.indexOf(name));
 tab.showFilterButton=true;
 s.getRange(`A${start}:${end}${start}`).format={fill:colors.navy,font:{name:'Arial',size:10,bold:true,color:'#FFFFFF'},wrapText:true,horizontalAlignment:'center',verticalAlignment:'center',rowHeight:32};
 widths.forEach((v,i)=>s.getRange(`${col(i)}${start}:${col(i)}${last}`).format.columnWidth=v);
 if(rows.length){
  s.getRange(`A${start+1}:${end}${last}`).format.wrapText=true;
  if(heights) rows.forEach((row,i)=>{
    const lines=Math.max(...row.map((v,j)=>String(v??'').split('\n').reduce((sum,line)=>sum+Math.max(1,Math.ceil([...line].reduce((a,c)=>a+(c.charCodeAt(0)>255?2:1),0)/(widths[j]*0.95))),0)));
    s.getRange(`A${start+1+i}:${end}${start+1+i}`).format.rowHeight=Math.min(380,Math.max(32,lines*13+8));
  });
 }
 editable.forEach(i=>{if(rows.length)s.getRange(`${col(i)}${start+1}:${col(i)}${last}`).format.fill=colors.amber;});
 s.freezePanes.freezeRows(start);s.freezePanes.freezeColumns(1);return {s,last,start};
}
const short=sid=>sid==='henan-software'?'河南医院软件':'陕西教育设备';
const refs=r=>r.references.map(x=>`PDF ${x.pdf_page} / 印刷 ${x.printed_page??'未识别'}`).join('\n');
const mainRows=d.requirements.map(r=>[r.id,short(r.source_id),r.lot,r.category,r.title,r.requirement,r.condition,r.materials.join('\n'),r.consequence,refs(r),r.review_status]);
const req=makeTable('要求矩阵','要求矩阵',['编号','项目','标段范围','类别','条目','要求及后果','适用条件','关联材料','后果整理状态','来源位置','核对状态'],mainRows,[15,19,25,17,28,88,45,36,30,25,35]);
req.s.getRange('A3').values=[['业务要求为条款组；技术条目按原编号整理，复合条件尚未全部原子化。']];
req.s.getRange(`D6:D${req.last}`).conditionalFormats.add('containsText',{text:'冲突',format:{fill:colors.red,font:{color:'#9C3030'}}});
const materialRows=d.materials.map(m=>[m.id,short(m.source_id),m.material,m.category,m.condition,m.requirement_ids.join('\n'),m.requirements.join('\n'),m.source_pages.join(', '),m.supplier_file,m.availability]);
const mat=makeTable('材料清单','材料准备与核验清单',['编号','项目','材料或核验输入','关联类别','适用条件','关联要求','材料条件','PDF来源页','企业文件（填写）','当前状态'],materialRows,[12,19,40,18,49,23,85,18,30,34],{editable:[8]});
mat.s.getRange('A3').values=[['包括提交件、核验输入与阶段凭证；按条件筛选，不能视作全部供应商统一必交清单。']];
const hn=d.requirements.filter(r=>r.source_id==='henan-software'&&r.origin==='technical_inventory');
const h=makeTable('河南技术响应','河南技术偏差表工作样本',['序号','名称','招标技术要求','投标技术指标（填写）','对招标文件偏差（填写）','偏差说明（填写）','要求编号','来源位置'],hn.map((r,i)=>[i+1,r.title,r.requirement,'','','',r.id,refs(r)]),[9,42,95,65,27,48,15,24],{editable:[3,4,5]});
h.s.getRange('A3').values=[['前六列对应原表，右侧为工作定位列；尚无企业资料，实际响应与偏差留空。']];
h.s.getRange(`E6:E${h.last}`).dataValidation={rule:{type:'list',values:['负偏差','正偏差','无偏差','待核实']}};
const sx=d.requirements.filter(r=>r.source_id==='shaanxi-equipment'&&r.origin==='technical_inventory');
const x=makeTable('陕西技术响应','陕西技术指标偏离表工作样本',['序号','产品名称','型号（填写）','招标文件技术参数需求','投标文件技术参数响应情况（填写）','偏离情况（填写）','偏离说明（填写）','佐证资料说明（填写）','标段范围','要求编号','来源位置'],sx.map((r,i)=>[i+1,r.scope.split(' / ').slice(1).join(' / '),'',r.requirement,'','','','',r.lot,r.id,refs(r)]),[9,30,22,95,65,22,45,42,14,16,24],{editable:[2,4,5,6,7]});
x.s.getRange('A3').values=[['须筛选所投标段再组装原表；型号、实际参数、偏离与证据留空，严禁预填完全响应。']];
x.s.getRange(`F6:F${x.last}`).dataValidation={rule:{type:'list',values:['正偏离','响应','负偏离','待核实']}};
makeTable('原表字段','原始响应及报价表字段',['模板编号','项目','表名','字段顺序','PDF页','印刷页','使用说明'],d.response_templates.flatMap(t=>t.columns.map((c,i)=>[t.id,short(t.source_id),t.name,`${i+1}. ${c}`,t.pdf_pages.join(', '),t.printed_pages.join(', '),t.notes])),[15,19,26,55,15,15,78]);
for(const [id,name] of [['HN-F01','河南商务空表'],['HN-F03','河南报价空表'],['SX-F02','陕西报价空表']]){
 const t=d.response_templates.find(t=>t.id===id);
 const widths=t.columns.map((c,i)=>c==='序号'?9:c.includes('章节')?52:c==='偏差说明'?65:c.includes('小微')?30:24);
 const a=makeTable(name,t.name+' · 原字段空表',t.columns,Array.from({length:10},()=>t.columns.map(()=>'')),widths,{editable:t.columns.map((_,i)=>i)});
 a.s.getRange('A3').values=[[`原表：PDF ${t.pdf_pages.join('、')}页；只保留表字段，项目名称、签章及页眉页脚须另按原件补齐。`]];
}
makeTable('待确认条款','待确认条款与处理方式',['编号','项目','PDF页','问题','应如何处理','当前状态','专业复核意见（填写）'],d.issues.map(i=>[i.id,short(i.source_id),i.pages.join(', '),i.issue,i.handling,i.status,'']),[10,19,16,47,85,24,65],{editable:[6]});
const evalRows=evaluation.rows.map(r=>[r.model,r.case_id,r.kind,r.exact===null?'人工复核':(r.exact?'值与类型全对':'有差异'),r.field_correct??null,r.field_total??null,r.seconds,r.citation_status,r.error_summary,r.raw_output.replace(/\s+/g,' ')]);
const ev=makeTable('模型评测','本地模型逐题结果',['模型','题号','任务类型','字段结果','正确字段','检查字段','耗时（秒）','引用与结构','差异说明','模型输出（空白压缩）'],evalRows.length?evalRows:[['尚未运行','','','','','','','','','']], [32,14,29,18,13,13,16,38,80,95]);
ev.s.getRange('A3').values=[['字段检查含类型。OCR链的vision_qa为识别后文本回答；其余视觉题直接看图。详细对比见补测报告。']];
if(evalRows.length)ev.s.getRange(`G6:G${ev.last}`).setNumberFormat('0.0');
const o=sheets['概览'];base(o,'H',39);o.getRange('A2').values=[['投标标准样本与模型评测']];o.getRange('A2').format.font={size:14,bold:true};
o.getRange('A4:B10').values=[['样本版本','v0.1，修订2'],['业务条款组',d.metadata.curated_count],['技术原编号条目',d.metadata.technical_count],['材料准备记录',d.materials.length],['原始表结构',d.response_templates.length],['需保留的问题',d.issues.length],['企业真实响应','未提供，响应表留空']];
o.getRange('A4:A10').format.font={bold:true};o.getRange('A13').values=[['范围与读法']];o.getRange('A13').format.font={bold:true};
o.getRange('A14:B17').values=[['样本性质','基于公开历史原件整理，未经独立招投标专家复核。'],['计数口径','条款组和原编号技术条目，不能当作全部原子义务数。'],['资料范围','两份原始招标文件，不包含后续更正公告和真实企业证明。'],['空白含义','淡黄色为企业待填写，空白不能视为满足、无偏离或已批准。']];
o.getRange('A20:D20').values=[['来源编号','文件','PDF页数','公开来源']];
o.getRange('A21:D22').values=d.metadata.sources.map(s=>[s.name,short(s.name),s.pages,s.url]);
o.getRange('A20:D20').format={fill:colors.navy,font:{bold:true,color:'#FFFFFF'},rowHeight:28};
o.getRange('A25').values=[['模型任务结果']];o.getRange('A25').format.font={bold:true};
o.getRange('A26:E26').values=[['运行','任务','题数','字段值与类型全对','局限']];
let row=27;
for(const run of evaluation.runs)for(const [kind,v] of Object.entries(run.by_kind)){
 o.getRange(`A${row}:E${row}`).values=[[run.model,kind,v.cases,kind==='requirement_extraction'?null:v.exact,'定点页片段；非全流程效果']];row++;
}
if(row===27)o.getRange('A27').values=[['测试结果将在模型实际运行后填入。']];
o.getRange('A26:E26').format={fill:colors.navy,font:{bold:true,color:'#FFFFFF'},rowHeight:28};
o.getRange('A4:A39').format.columnWidth=30;o.getRange('B4:B39').format.columnWidth=78;o.getRange('C4:C39').format.columnWidth=16;o.getRange('D4:D39').format.columnWidth=85;o.getRange('E4:E39').format.columnWidth=39;
o.getRange('A4:E39').format.wrapText=true;o.getRange('A4:E39').format.rowHeight=31;o.getRange('A21:E22').format.rowHeight=65;
o.getRange('A14:B17').format.rowHeight=36;o.tabColor=colors.navy;
w.recalculate();
const inspect=await w.inspect({kind:'table',range:'概览!A4:B10',include:'values,formulas',tableMaxRows:8,tableMaxCols:2});
console.log(inspect.ndjson);
const errors=await w.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#NUM!|#SPILL!',options:{useRegex:true,maxResults:20},summary:'final error scan'});
await fs.writeFile(path.join(out,'previews/inspection.ndjson'),inspect.ndjson+'\n'+errors.ndjson);
let previewCache={};try{previewCache=JSON.parse(await fs.readFile(path.join(out,'previews/cache.json'),'utf8'));}catch{}
for(const name of names){
 const hash=crypto.createHash('sha256').update(JSON.stringify({name,source: d,nameSensitiveEvaluation:['概览','模型评测'].includes(name)?evaluation:null,builderVersion:['概览','模型评测'].includes(name)?4:2})).digest('hex');
 if(previewCache[name]===hash)continue;
 const range=name==='概览'?'A1:B17':name==='河南技术响应'?'A1:F9':name==='陕西技术响应'?'A1:F9':name==='待确认条款'?'A1:F9':name==='材料清单'?'A1:G8':name==='原表字段'?'A1:G9':name==='模型评测'?'A1:I9':'A1:F9';
 const blob=await w.render({sheetName:name,range,scale:1,format:'png'});
 await fs.writeFile(path.join(out,'previews',name+'.png'),new Uint8Array(await blob.arrayBuffer()));
 previewCache[name]=hash;
}
await fs.writeFile(path.join(out,'previews/cache.json'),JSON.stringify(previewCache));
if(evaluation.runs.length>2){
 for(const [name,range,file] of [['概览','A25:D38','overview-results'],['模型评测','A89:I94','ocr-model-results']]){
  const blob=await w.render({sheetName:name,range,scale:1,format:'png'});
  await fs.writeFile(path.join(out,'previews',file+'.png'),new Uint8Array(await blob.arrayBuffer()));
 }
}
await (await SpreadsheetFile.exportXlsx(w)).save(path.join(out,'投标标准样本与模型评测.xlsx'));
console.log(JSON.stringify({output:path.join(out,'投标标准样本与模型评测.xlsx'),sheets:names,requirements:d.requirements.length,materials:d.materials.length}));
