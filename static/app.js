const $ = s => document.querySelector(s);
const calendar = $("#calendar");
const chosen = new Set();
let tool = "paint", drawing = false, changedThisStroke = new Set();
function iso(d){return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,"0")}-${String(d.getDate()).padStart(2,"0")}`}
function utcDate(s){return new Date(`${s}T12:00:00Z`)}
function addDays(d,n){const x=new Date(d);x.setUTCDate(x.getUTCDate()+n);return x}
function localTodayISO(){
  const d=new Date();
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,"0")}-${String(d.getDate()).padStart(2,"0")}`;
}
function render(){
  calendar.innerHTML="";
  const todayISO=localTodayISO();
  const today=utcDate(todayISO);
  const currentSunday=addDays(today,-today.getUTCDay());
  // 53 columns aligned to Sundays, like the GitHub contribution calendar.
  const start=addDays(currentSunday,-52*7);
  const end=addDays(currentSunday,6);
  const earliest=addDays(today,-364).toISOString().slice(0,10);
  const total=Math.round((end-start)/86400000)+1;
  const weeks=total/7;
  calendar.style.gridTemplateColumns=`repeat(${weeks},13px)`;
  calendar.style.gridTemplateRows="repeat(7,13px)";
  const labels=[["Пн",1],["Ср",3],["Пт",5]];
  for(const [label,row] of labels){const el=document.createElement("span");el.className="weekday";el.style.top=`${row*16}px`;el.textContent=label;calendar.appendChild(el)}
  for(let i=0;i<total;i++){
    const d=addDays(start,i), date=d.toISOString().slice(0,10), b=document.createElement("button");
    const isFuture=date>todayISO, isTooOld=date<earliest, unavailable=isFuture||isTooOld;
    b.type="button";b.className="day";b.dataset.date=date;b.dataset.index=String(i);
    b.title=`${date} · ${["Вс","Пн","Вт","Ср","Чт","Пт","Сб"][d.getUTCDay()]}`;
    b.setAttribute("aria-label",b.title);
    if(unavailable){b.disabled=true;b.classList.add("unavailable");b.title+=isFuture?" · дата ещё не наступила":" · вне доступного периода"}
    if(chosen.has(date))b.classList.add("selected");
    if(date===todayISO)b.classList.add("today");
    b.addEventListener("pointerdown",e=>{if(unavailable)return;e.preventDefault();drawing=true;changedThisStroke=new Set();applyCell(b,e.button===2?"erase":tool)});
    b.addEventListener("pointerenter",e=>{if(drawing&&e.buttons!==0&&!unavailable)applyCell(b,e.buttons===2?"erase":tool)});
    b.addEventListener("click",()=>{if(!unavailable&&!changedThisStroke.has(date))applyCell(b,tool)});
    b.addEventListener("contextmenu",e=>{e.preventDefault();if(!unavailable)applyCell(b,"erase")});
    calendar.appendChild(b);
  }
  $("#calendarTitle").textContent="Contributions · последние 53 недели";
  $("#firstDate").textContent=start.toISOString().slice(0,10);
  $("#lastDate").textContent=todayISO;
  $("#windowLabel").textContent=`${earliest} — ${todayISO}`;
  updateStats();
}
function applyCell(el,mode){
  const s=el.dataset.date;if(!s)return;
  changedThisStroke.add(s);
  if(mode==="erase")chosen.delete(s);else chosen.add(s);
  el.classList.toggle("selected",chosen.has(s));updateStats();
}
function updateStats(){
  const count=Math.max(1,Math.min(100,Number($("#count").value)||1));
  const today=localTodayISO(), earliest=addDays(utcDate(today),-364).toISOString().slice(0,10);
  const dates=[...chosen].filter(d=>d>=earliest&&d<=today).sort();
  $("#summary").textContent=`${dates.length} ${plural(dates.length,"день","дня","дней")} выбрано`;
  $("#daysStat").textContent=dates.length;$("#perDayStat").textContent=count;$("#totalStat").textContent=(dates.length*count).toLocaleString("ru-RU");
  $("#datesList").textContent=dates.length?dates.join(" · "):"Нет выбранных дат.";
}
function plural(n,a,b,c){n=Math.abs(n)%100;const n1=n%10;return n>10&&n<20?c:n1>1&&n1<5?b:n1===1?a:c}
window.addEventListener("pointerup",()=>{drawing=false;changedThisStroke=new Set()});
window.addEventListener("blur",()=>{drawing=false});
window.addEventListener("pointercancel",()=>{drawing=false});
document.addEventListener("contextmenu",e=>{if(e.target.classList.contains("day"))e.preventDefault()});
document.querySelectorAll("[data-tool]").forEach(b=>b.addEventListener("click",()=>{tool=b.dataset.tool;document.querySelectorAll("[data-tool]").forEach(x=>x.classList.toggle("active",x===b))}));
$("#count").addEventListener("input",updateStats);
$("#clear").addEventListener("click",()=>{chosen.clear();render()});
async function api(url,body){
 const opts=body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)};
 const r=await fetch(url,opts);const data=await r.json();if(!r.ok||data.ok===false)throw new Error(data.error||"Ошибка запроса");return data;
}
async function refreshPresets(selectedName="") {
 const data=await api("/api/presets");
 const select=$("#presetSelect");select.innerHTML="";
 const names=Object.keys(data.presets||{}).sort((a,b)=>a.localeCompare(b));
 if(!names.length){const option=document.createElement("option");option.value="";option.textContent="Нет сохранённых пресетов";select.appendChild(option);}
 for(const name of names){const option=document.createElement("option");option.value=name;option.textContent=name;select.appendChild(option);}
 if(names.includes(selectedName))select.value=selectedName;
 $("#loadPreset").disabled=!names.length;$("#deletePreset").disabled=!names.length;
 return data.presets||{};
}
function result(msg,kind=""){const el=$("#result");el.textContent=msg;el.className="result "+kind}
async function status(){
 try{
  const s=await api("/api/status");
  if(!s.git) $("#status").textContent="Git не найден в PATH";
  else if(!s.tokenConfigured) $("#status").textContent="Добавь токен в .env и перезапусти приложение";
  else if(!s.authenticated) $("#status").textContent=`Ошибка токена: ${s.error||"проверь .env"}`;
  else $("#status").textContent=`GitHub: @${s.account}`;
  $("#prepare").disabled=!s.git||!s.authenticated;
  $("#deleteRepo").disabled=!s.git||!s.authenticated;
  $("#cleanProject").disabled=!s.git||!s.authenticated;
 }catch(e){$("#status").textContent="Не удалось проверить окружение";$("#prepare").disabled=true;$("#deleteRepo").disabled=true;$("#cleanProject").disabled=true}
}
$("#prepare").addEventListener("click",async()=>{result("Проверяю/подготавливаю репозиторий…");$("#prepare").disabled=true;try{const d=await api("/api/prepare");result(`${d.created?"Репозиторий создан":"Репозиторий найден"}: ${d.repo}\nРабочая копия: ${d.path}`,"success");await status()}catch(e){result(e.message,"error")}finally{$("#prepare").disabled=false}});
$("#plan").addEventListener("click",async()=>{try{const d=await api("/api/plan",{commitsPerDay:Number($("#count").value),dates:[...chosen]});result(`План проверен.\nПериод: последние 53 недели\nДней: ${d.days}\nКоммитов на день: ${d.commitsPerDay}\nВсего коммитов: ${d.total}\nДаты: ${d.dates.join(", ")||"—"}`,"success")}catch(e){result(e.message,"error")}});
$("#publish").addEventListener("click",async()=>{
 const today=localTodayISO(), earliest=addDays(utcDate(today),-364).toISOString().slice(0,10);
 const dates=[...chosen].filter(d=>d>=earliest&&d<=today).sort(), count=Number($("#count").value), total=dates.length*count;
 if(!dates.length){result("Сначала закрась хотя бы один день.","error");return}
 if(!confirm(`Будет создано ${total.toLocaleString("ru-RU")} коммитов за ${dates.length} дней в репозитории GitHub-Art-Activity.\nДни будут чередоваться: ${dates.map(d=>`${d}1`).join(" → ")} …\n\nПродолжить?`))return;
 $("#publish").disabled=true;$("#prepare").disabled=true;$("#cleanProject").disabled=true;result("Публикация выполняется. Не закрывай окно сервера…");
 try{const d=await api("/api/publish",{commitsPerDay:count,dates});result(`${d.message}\nРепозиторий: ${d.repo}`,"success");await status()}catch(e){result(e.message,"error")}finally{$("#publish").disabled=false;$("#prepare").disabled=false;$("#cleanProject").disabled=false}
});
$("#savePreset").addEventListener("click",async()=>{
 const name=$("#presetName").value.trim();
 if(!name){result("Введи название пресета.","error");$("#presetName").focus();return}
 const cells=[...calendar.querySelectorAll(".day.selected")].map(el=>Number(el.dataset.index));
 if(!cells.length){result("Сначала нарисуй рисунок на календаре.","error");return}
 try{const d=await api("/api/presets/save",{name,cells,commitsPerDay:Number($("#count").value)});await refreshPresets(d.preset.name);result(`Пресет «${d.preset.name}» сохранён. Ячеек: ${d.preset.cells.length}. Коммитов на день: ${d.preset.commitsPerDay}.`,"success")}catch(e){result(e.message,"error")}
});
$("#loadPreset").addEventListener("click",async()=>{
 const name=$("#presetSelect").value;if(!name){result("Выбери пресет.","error");return}
 try{const presets=await refreshPresets(name),preset=presets[name];if(!preset)throw new Error("Пресет не найден.");
  chosen.clear();const cells=[...calendar.querySelectorAll(".day")];let skipped=0;
  for(const index of preset.cells){const el=cells[Number(index)];if(!el||el.disabled){skipped++;continue}chosen.add(el.dataset.date)}
  $("#count").value=preset.commitsPerDay||100;
  for(const el of cells)el.classList.toggle("selected",chosen.has(el.dataset.date));updateStats();
  result(`Загружен пресет «${name}». Восстановлено ячеек: ${chosen.size}.${skipped?` Пропущено недоступных ячеек: ${skipped}.`:""}`,"success");
 }catch(e){result(e.message,"error")}
});
$("#deletePreset").addEventListener("click",async()=>{
 const name=$("#presetSelect").value;if(!name){result("Выбери пресет.","error");return}
 if(!confirm(`Удалить локальный пресет «${name}»?`))return;
 try{await api("/api/presets/delete",{name});await refreshPresets();result(`Пресет «${name}» удалён.` ,"success")}catch(e){result(e.message,"error")}
});
$("#deleteRepo").addEventListener("click",async()=>{
 const typed=prompt("Это удалит GitHub-репозиторий вместе со всей историей коммитов и локальную папку work-repo. Для подтверждения введи точное имя: GitHub-Art-Activity");
 if(typed!=="GitHub-Art-Activity"){if(typed!==null)result("Имя не совпало. Удаление отменено.","error");return}
 if(!confirm("Последнее подтверждение: удалить репозиторий без возможности восстановления?"))return;
 $("#deleteRepo").disabled=true;$("#cleanProject").disabled=true;$("#prepare").disabled=true;$("#publish").disabled=true;result("Удаляю репозиторий GitHub и локальную рабочую копию…");
 try{const d=await api("/api/repo/delete",{});result(`Удаление завершено: ${d.repo}.\nТеперь нажми «Подготовить / создать репозиторий», чтобы создать пустой репозиторий заново.`,"success");await status()}catch(e){result(e.message,"error");await status() }finally{$("#deleteRepo").disabled=false;$("#cleanProject").disabled=false;$("#publish").disabled=false;$("#prepare").disabled=false}
});
$("#cleanProject").addEventListener("click",async()=>{
 if(!confirm("Удалить локальную папку work-repo вместе со всей её историей коммитов? GitHub-репозиторий останется без изменений."))return;
 $("#cleanProject").disabled=true;$("#prepare").disabled=true;$("#publish").disabled=true;result("Очищаю локальную рабочую копию…");
 try{await api("/api/project/clean",{});result("Локальная история удалена. Для продолжения нажми «Подготовить / создать репозиторий».","success");await status()}catch(e){result(e.message,"error");await status()}finally{$("#cleanProject").disabled=false;$("#prepare").disabled=false;$("#publish").disabled=false}
});
refreshPresets().catch(e=>result(`Не удалось загрузить пресеты: ${e.message}`,"error"));
render();status();
