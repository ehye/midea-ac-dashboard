const $ = s => document.querySelector(s);
const energy = n => Number.isFinite(n) ? n.toFixed(2) + " kWh" : "—";
const temp = n => n == null ? "—" : n + "°C";
let pendingMode = null;
let ac, busy = false, polling = false;
async function api(path, options) {
  const response = await fetch("/api/devices" + path, {cache:"no-store", ...options});
  if (!response.ok) throw Error();
  return response.json();
}
function lock(disabled) {
  $("fieldset").disabled = $("#power").disabled = disabled;
}
function render() {
  const t = ac.target_temperature;
  const live = ac.online && !ac.stale;
  $("#badge").textContent = live ? "Online" : ac.last_seen ? "Stale" : "Offline";
  $("#badge").classList.toggle("live", live);
  $("#watts").textContent = live && Number.isFinite(ac.power_w) ? ac.power_w + " W" : "—";
  $("#room").textContent = temp(ac.indoor_temperature);
  $("#outside").textContent = temp(ac.outdoor_temperature);
  $("#target").textContent = temp(t);
  $("#power").textContent = ac.power == null ? "—" : ac.power ? "On" : "Off";
  $("#power").setAttribute("aria-checked", String(!!ac.power));
  $("#minus").disabled = t == null || t <= 17;
  $("#plus").disabled = t == null || t >= 30;
  if (ac.power === true) pendingMode = null;
  $("#mode").disabled = ac.power == null;
  $("#mode").value = pendingMode ?? ac.mode ?? "";
  const fan = $("#fan");
  fan.querySelector("[data-extra]")?.remove();
  fan.value = ac.fan_speed ?? "";
  if (!fan.value && ac.fan_speed != null) {
    const option = new Option(ac.fan_speed + "%", ac.fan_speed, true, true);
    option.dataset.extra = "";
    fan.add(option);
  }
  lock(!live);
}
const picker = $("#month");
let calendarRequest = 0;
let selectedDate = null;
function showDay(day) {
  const panel = $("#dayDetails");
  panel.hidden = !selectedDate;
  if (panel.hidden) return;
  const active = day?.runtime_s > 0;
  panel.querySelectorAll("div").forEach(item => item.hidden = !active);
  panel.querySelector("span").hidden = active;
  if (active) {
    $("#dayRuntime").textContent = runtime(day);
    $("#dayLow").textContent = temp(day.min_indoor_c);
    $("#dayHigh").textContent = temp(day.max_indoor_c);
  }
}
function monthControls() {
  $("#prevMonth").disabled = !picker.value || picker.value <= picker.min;
  $("#nextMonth").disabled = !picker.value || picker.value >= picker.max;
}
function shiftMonth(delta) {
  const [year, month] = picker.value.split("-").map(Number);
  picker.value = new Date(Date.UTC(year, month-1+delta)).toISOString().slice(0,7);
  loadCalendar(true);
}
$("#prevMonth").onclick = () => shiftMonth(-1);
$("#nextMonth").onclick = () => shiftMonth(1);
picker.onchange = () => {
  if (!picker.value || !picker.checkValidity()) picker.value = picker.max;
  loadCalendar(true);
};
monthControls();

async function loadCalendar(changed = false) {
  const request = ++calendarRequest;
  const grid = $("#dates");
  if (changed) {
    selectedDate = null;
    showDay();
  }
  if (changed) grid.textContent = "Loading...";
  monthControls();
  try {
    const query = picker.value ? "?month="+encodeURIComponent(picker.value) : "";
    const data = await api("/"+ac.device_id+"/monthly"+query);
    if (request !== calendarRequest) return;
    picker.min = data.earliest;
    picker.max = data.today.slice(0,7);
    picker.value = data.month;
    monthControls();
    const [year, month] = data.month.split("-").map(Number);
    const count = new Date(Date.UTC(year, month, 0)).getUTCDate();
    const offset = new Date(Date.UTC(year, month-1, 1)).getUTCDay();
    const days = new Map(data.daily.map(d => [d.date, d]));
    const cells = [];
    for (let i=1; i<=count; i++) {
      const date = data.month+"-"+String(i).padStart(2,"0");
      const day = days.get(date);
      const cell = document.createElement("button");
      cell.disabled = date > data.today;
      cell.setAttribute("aria-label", date + (day?.runtime_s > 0 ? " " + energy(day.energy_kwh) : ""));
      cell.setAttribute("aria-pressed", String(selectedDate === date));
      cell.onclick = () => {
        selectedDate = selectedDate === date ? null : date;
        cells.forEach(item => item.setAttribute("aria-pressed", String(item === cell && !!selectedDate)));
        showDay(day);
      };
      if (i === 1) cell.style.gridColumnStart = offset+1;
      if (date === data.today) cell.setAttribute("aria-current","date");
      if (date > data.today) cell.className = "future";
      const number = document.createElement("time");
      number.dateTime = date;
      number.textContent = i;
      cell.append(number);
      if (day?.runtime_s > 0 && date <= data.today) {
        const value = document.createElement("span");
        value.textContent = energy(day.energy_kwh);
        cell.append(value);
      }
      cells.push(cell);
    }
    const focus = Array.from(grid.children).indexOf(document.activeElement);
    grid.replaceChildren(...cells);
    if (focus >= 0) cells[focus]?.focus({preventScroll:true});
    showDay(days.get(selectedDate));
  } catch {
    if (request === calendarRequest) {
      $("#dayDetails").hidden = true;
      grid.textContent = "Monthly usage unavailable";
    }
  }
}

async function refresh() {
  if (busy || polling) return;
  polling = true;
  try {
    const [latest] = await api("");
    if (busy) return;
    ac = latest;
    render();
  } catch {
    $("#watts").textContent = "—";
    lock(true);
    $("#badge").classList.remove("live");
    $("#badge").textContent = "Disconnected";
    return;
  } finally { polling = false; }
  if (Date.now() >= nextStats) {
    nextStats = Date.now() + 60000;
    loadCalendar();
    try {
      const [day, week, month] = await Promise.all(["hours=24","days=7","days=30"]
        .map(query => api("/" + ac.device_id + "/stats?" + query)));
      drawUsage(day);
      $("tbody").replaceChildren(...[week, month].map((s, i) => {
        const row = document.createElement("tr");
        for (const v of [i ? "30 days" : "7 days", energy(s.energy_kwh),
                         runtime(s), temp(s.avg_indoor_c)]) row.insertCell().textContent = v;
        return row;
      }));
    } catch {
      nextStats = 0;
      $("#plot").hidden = true;
      $("#plot").replaceChildren();
      for (const id of ["#energy","#runtime","tbody"]) $(id).textContent = "—";
      $("#detail").textContent = "History unavailable";
    }
  }
}

let nextStats = 0, selected = null;
const timeLabel = new Intl.DateTimeFormat("en-GB", {
  timeZone:"Asia/Shanghai", hour:"2-digit", minute:"2-digit"
});
const label = ts => timeLabel.format(ts * 1000);
function runtime(s) {
  if (!s.observed_s && !s.runtime_s) return "—";
  const m = Math.floor(s.runtime_s / 60);
  return m === 0 && s.runtime_s ? "<1 min" : Math.floor(m/60)+" h "+m%60+" min";
}

function drawUsage(day) {
  $("#energy").textContent = energy(day.energy_kwh);
  $("#runtime").textContent = runtime(day);
  const plot = $("#plot");
  const focused = plot.contains(document.activeElement);
  const usage = day.usage_bars;
  plot.hidden = !usage.length;
  if (!usage.length) {
    plot.replaceChildren();
    selected = null;
    $("#detail").textContent = day.observed_s ? "No AC activity" : "No readings";
    return;
  }
  const start = usage[0].start, end = usage.at(-1).end;
  const peak = Math.max(0.2, Math.ceil(Math.max(...usage.map(h => h.energy_kwh || 0))*5)/5);
  const x = ts => 100 * (ts-start)/(end-start);
  const ticks = Array.from({length:5}, (_,i) =>
    `<line x1="0" y1="${i*25}%" x2="100%" y2="${i*25}%" stroke="#d7e6e5" stroke-dasharray="3 3"/>`);
  const curves = [], markers = [];
  let path = "", runStart, previousY;
  usage.forEach((h, i) => {
    const cx = x((h.start + h.end) / 2);
    if (h.energy_kwh == null) {
      markers.push(`<text x="${cx}%" y="96%" text-anchor="middle" fill="#547076">?</text>`);
      return;
    }
    const cy = 100 - h.energy_kwh * 100 / peak;
    const previous = usage[i-1], next = usage[i+1];
    if (!path) {
      runStart = x(h.start);
      path = `M${runStart} ${cy} H${cx}`;
    } else {
      // Horizontal tangents keep each curve between adjacent readings.
      const mid = (x((previous.start + previous.end) / 2) + cx) / 2;
      path += ` C${mid} ${previousY} ${mid} ${cy} ${cx} ${cy}`;
    }
    previousY = cy;
    markers.push(`<circle cx="${cx}%" cy="${cy}%" r="2.7" fill="white" stroke="#138479" stroke-width="1.6"/>`);
    if (next?.start !== h.end || next.energy_kwh == null) {
      path += ` H${x(h.end)}`;
      curves.push(`<path d="${path} V100 H${runStart} Z" fill="url(#energyFill)"/>
        <path d="${path}" fill="none" stroke="#138479" stroke-width="2.5" vector-effect="non-scaling-stroke"/>`);
      path = "";
    }
  });
  const strip = day.intervals.filter(v => v.power).map(v =>
    `<rect x="${x(v.start)}%" width="${x(v.end)-x(v.start)}%" height="8" fill="#eba748"/>`);
  plot.innerHTML = `<svg aria-hidden="true" width="100%" height="160">${ticks.join("")}<svg width="100%" height="160" viewBox="0 0 100 100" preserveAspectRatio="none">
      <defs><linearGradient id="energyFill" x2="0" y2="1">
        <stop stop-color="#138479" stop-opacity=".26"/>
        <stop offset="1" stop-color="#138479" stop-opacity=".02"/>
      </linearGradient></defs>
      ${curves.join("")}</svg>${markers.join("")}</svg>
    <svg aria-hidden="true" width="100%" height="8">${strip.join("")}</svg>`;
  for(let i=0;i<=4;i++){
    const y = document.createElement("span");
    y.style.top = i*40+"px";
    y.textContent = (peak*(4-i)/4).toFixed(2);
    plot.append(y);
  }
  const step = Math.max(1, Math.ceil((end-start)/3600 / 5)) * 3600;
  const labels = [start];
  for (let t = Math.ceil(start/step)*step; t < end; t += step) {
    if (x(t)-x(labels.at(-1)) >= 20 && x(t) <= 80) labels.push(t);
  }
  for (const ts of [...labels, end]) {
    const tick = document.createElement("time");
    tick.style.left = x(ts)+"%";
    tick.textContent = label(ts);
    plot.append(tick);
  }
  const buttons = [];
  function select(i) {
    selected = usage[i].start;
    buttons.forEach((b,j) => b.setAttribute("aria-pressed", String(i===j)));
    $("#detail").textContent = buttons[i].getAttribute("aria-label");
  }
  usage.forEach((h,i) => {
    const b = document.createElement("button");
    const amount = h.energy_kwh == null ? "No reading" : energy(h.energy_kwh);
    const duration = runtime({observed_s:true, runtime_s:h.end-h.start})+" on";
    const partial = h.energy_observed_s < h.end-h.start;
    b.setAttribute("aria-label", label(h.start)+" – "+label(h.end)+" · "+amount+
      " · "+duration+(partial ? " (partial)" : ""));
    b.style.left = x(h.start)+"%";
    b.style.width = (x(h.end)-x(h.start))+"%";
    b.onclick = b.onfocus = b.onmouseenter = () => select(i);
    b.onkeydown = e => {
      if (["ArrowLeft","ArrowRight"].includes(e.key)) buttons[i+(e.key==="ArrowLeft"?-1:1)]?.focus();
    };
    buttons.push(b);
    plot.append(b);
  });
  const match = usage.findIndex(h => h.start === selected);
  const index = match < 0 ? buttons.length-1 : match;
  select(index);
  if (focused) buttons[index].focus({preventScroll:true});
}
async function send(key, value) {
  if (busy || ac.stale) return;
  busy = true;
  lock(true);
  $("#message").textContent = "";
  $("#acTitle").textContent = "Checking with AC…";
  try {
    ac = await api("/"+ac.device_id+"/control", {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({[key]:value})
    });
    render();
  } catch {
    $("#message").textContent = "Change unconfirmed. Check AC before retrying.";
  } finally {
    $("#acTitle").textContent = "";
    busy = false;
    refresh();
  }
}
$("#power").onclick = () => ac.power === false && pendingMode != null
  ? send("power_on_mode", pendingMode)
  : send("power", !ac.power);
$("#minus").onclick = () => send("target_temperature", Math.max(17, ac.target_temperature-0.5));
$("#plus").onclick = () => send("target_temperature", Math.min(30, ac.target_temperature+0.5));
$("#mode").onchange = e => {
  const mode = Number(e.target.value);
  if (ac.power === false) {
    pendingMode = mode === ac.mode ? null : mode;
    render();
  } else if (ac.power === true) {
    send("mode", mode);
  }
};
$("#fan").onchange = e => send("fan_speed", Number(e.target.value));
refresh();
setInterval(refresh, 10000);

