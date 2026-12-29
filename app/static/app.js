const $ = s => document.querySelector(s);
const energy = n => Number.isFinite(n) ? n.toFixed(2) + " kWh" : "—";
const temp = n => n == null ? "—" : n + "°C";
const clock = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium"
});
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
  $("#meterSeen").textContent = ac.meter_seen ? "Last meter update " + clock.format(ac.meter_seen*1000) : "Waiting for meter";
  $("#room").textContent = temp(ac.indoor_temperature);
  $("#outside").textContent = temp(ac.outdoor_temperature);
  $("#target").textContent = temp(t);
  $("#power").textContent = ac.power == null ? "—" : ac.power ? "On" : "Off";
  $("#power").setAttribute("aria-checked", String(!!ac.power));
  $("#minus").disabled = t == null || t <= 17;
  $("#plus").disabled = t == null || t >= 30;
  $("#mode").value = ac.mode || "";
  const fan = $("#fan");
  fan.querySelector("[data-extra]")?.remove();
  fan.value = ac.fan_speed ?? "";
  if (!fan.value && ac.fan_speed != null) {
    const option = new Option(ac.fan_speed + "%", ac.fan_speed, true, true);
    option.dataset.extra = "";
    fan.add(option);
  }
  $("#seen").textContent = ac.last_seen ?
    "Last seen " + clock.format(ac.last_seen * 1000) + " UTC+8" : "Waiting for first reading";
  lock(!live);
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
      $("#plot").replaceChildren();
      for (const id of ["#energy","#runtime","#coverage","tbody"]) $(id).textContent = "—";
      $("#detail").textContent = "History unavailable";
    }
  }
}

let nextStats = 0, selected = 23;
const timeLabel = new Intl.DateTimeFormat("en-GB", {
  timeZone:"Asia/Shanghai", hour:"2-digit", minute:"2-digit"
});
const label = ts => timeLabel.format(ts * 1000);
function runtime(s) {
  if (!s.observed_s) return "—";
  const m = Math.floor(s.runtime_s / 60);
  return m === 0 && s.runtime_s ? "<1 min" : Math.floor(m/60)+" h "+m%60+" min";
}

function drawUsage(day) {
  $("#energy").textContent = energy(day.energy_kwh);
  $("#runtime").textContent = runtime(day);
  $("#coverage").textContent = "Estimated energy · Meter coverage " +
    Math.floor(day.energy_observed_s / 864)+"% · Runtime coverage "+Math.floor(day.observed_s/864)+"%";
  const plot = $("#plot");
  const focused = plot.contains(document.activeElement);
  const peak = Math.max(0.2, Math.ceil(Math.max(...day.hourly.map(h => h.energy_kwh || 0))*5)/5);
  const x = ts => (ts-day.start)/864;
  const ticks = Array.from({length:5}, (_,i) =>
    `<line x1="0" y1="${i*25}%" x2="100%" y2="${i*25}%" stroke="#d7e6e5" stroke-dasharray="3 3"/>`);
  const bars = day.hourly.map((h,i) => {
    const height = h.energy_kwh * 100 / peak;
    return h.energy_kwh == null
      ? `<text x="${(i+.5)*100/24}%" y="96%" text-anchor="middle" fill="#547076">×</text>`
      : `<rect x="${(i+.15)*100/24}%" y="${100-height}%" width="2.92%" height="${height}%" rx="3" fill="#138479"/>`;
  });
  const strip = day.intervals.map(v =>
    `<rect x="${x(v.start)}%" width="${x(v.end)-x(v.start)}%" height="8" fill="${v.power?'#eba748':'#dce8e5'}"/>`);
  plot.innerHTML = `<svg aria-hidden="true" width="100%" height="160">${ticks.join("")}${bars.join("")}</svg>
    <svg aria-hidden="true" width="100%" height="8">${strip.join("")}</svg>`;
  for(let i=0;i<=4;i++){
    const y = document.createElement("span"), t = document.createElement("time");
    y.style.top = i*40+"px";
    y.textContent = (peak*(4-i)/4).toFixed(2);
    t.style.left = i*25+"%";
    t.textContent = label(day.start+i*21600);
    plot.append(y,t);
  }
  const buttons = [];
  function select(i) {
    selected = i;
    buttons.forEach((b,j) => b.setAttribute("aria-pressed", String(i===j)));
    $("#detail").textContent = buttons[i].getAttribute("aria-label");
  }
  day.hourly.forEach((h,i) => {
    const b = document.createElement("button");
    const amount = h.energy_kwh == null ? "No reading" : energy(h.energy_kwh);
    const duration = !h.observed_s ? "Unknown" : h.runtime_s ? runtime(h)+" on" : "Off";
    const partial = h.observed_s < 3600 || h.energy_observed_s < 3600;
    b.setAttribute("aria-label", label(h.start)+" – "+label(h.start+3600)+" · "+amount+
      " · "+duration+(partial ? " (partial)" : ""));
    b.style.left = i*100/24+"%";
    b.onclick = b.onfocus = b.onmouseenter = () => select(i);
    b.onkeydown = e => {
      if (["ArrowLeft","ArrowRight"].includes(e.key)) buttons[i+(e.key==="ArrowLeft"?-1:1)]?.focus();
    };
    buttons.push(b);
    plot.append(b);
  });
  select(selected);
  if (focused) buttons[selected].focus({preventScroll:true});
}
async function send(key, value) {
  if (busy || ac.stale) return;
  busy = true;
  lock(true);
  $("#message").textContent = "Checking with AC…";
  try {
    ac = await api("/"+ac.device_id+"/control", {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({[key]:value})
    });
    $("#message").textContent = "";
    render();
  } catch {
    $("#message").textContent = "Change unconfirmed. Check AC before retrying.";
  } finally { busy = false; refresh(); }
}
$("#power").onclick = () => send("power", !ac.power);
$("#minus").onclick = () => send("target_temperature", Math.max(17, ac.target_temperature-0.5));
$("#plus").onclick = () => send("target_temperature", Math.min(30, ac.target_temperature+0.5));
$("#mode").onchange = e => send("mode", Number(e.target.value));
$("#fan").onchange = e => send("fan_speed", Number(e.target.value));
refresh();
setInterval(refresh, 10000);

