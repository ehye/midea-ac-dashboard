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
  try {
    const rows = await Promise.all([1,7,30].map(async days => {
      const s = await api("/" + ac.device_id + "/stats?calendar=true&days=" + days);
      $({1:"#today", 7:"#week", 30:"#month"}[days]).textContent = energy(s.energy_kwh);
      if (days === 1) return null;
      const row = document.createElement("tr");
      for (const v of [days + " days", s.observed_s ? (s.runtime_s/3600).toFixed(1)+" h" : "—",
                       temp(s.avg_indoor_c), Math.round(100*s.observed_s/(s.observed_s+s.gap_s))+"%"])
        row.insertCell().textContent = v;
      return row;
    }));
    $("tbody").replaceChildren(...rows.slice(1));
  } catch {
    for (const id of ["#today", "#week", "#month"]) $(id).textContent = "—";
    $("tbody").textContent = "History unavailable";
  }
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

