"use strict";
const $ = id => document.getElementById(id);
const el = (tag, text) => {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
};

function compare() {
  const n = Number($("months").value);
  const period = n + (n === 1 ? " month" : " months");
  $("duration").textContent = period;
  $("calendar").replaceChildren(...Array.from({length:12}, (_, i) => {
    const month = el("span", i+1);
    month.className = i<n ? "used" : "due";
    return month;
  }));
  $("rate").textContent = "Flexible · $25 × " + period;
  $("cost").textContent = "$" + 25*n;
  const delta = 180 - 25*n;
  $("difference").textContent = (delta>0 ? "Flexible" : "Acme Pro") +
    " costs $" + Math.abs(delta) + " less";
  $("explanation").textContent = n===12 ? "Both plans cover the full year." :
    "$" + 15*(12-n) + " remains on the annual schedule. The terms leave the actual cancellation charge open.";
}
$("months").oninput = compare;
compare();

async function read(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(path);
  return response.json();
}

async function evidence() {
  const bundle = await read("commitment.json");
  const verified = new Map();
  for (const record of bundle.records) {
    const data = new TextEncoder().encode(record.snapshot);
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
    const digest = Array.from(hash, x => x.toString(16).padStart(2,"0")).join("");
    if (digest !== record.evidence.snapshot_digest) throw new Error("Digest mismatch");
    verified.set(record.evidence.id, record);
  }
  let expected;
  function select(kind) {
    const finding = bundle.findings.find(x => x.kind === kind);
    const record = verified.get(finding.evidence_id);
    const {start, end} = finding;
    expected = Array.from(record.snapshot).slice(start, end).join("");
    if (!expected || expected !== finding.quote) throw new Error("Invalid saved span");
    $("source").textContent = record.snapshot;
    $("digest").textContent = "SHA-256 " + record.evidence.snapshot_digest;
    $("ref").textContent = record.evidence.title + " · offsets [" + start + ", " + end + ")";
    for (const id of ["condition","price"]) $(id).setAttribute("aria-pressed", String(id===kind));
    $("reset").onclick();
  }
  $("quote").oninput = () => {
    $("result").className = "";
    $("result").textContent = "Ready to check against the saved span.";
  };
  $("reset").onclick = () => {
    $("quote").value = expected;
    $("quote").oninput();
  };
  $("verify").onclick = () => {
    const exact = $("quote").value === expected;
    $("result").className = exact ? "" : "bad";
    $("result").textContent = exact ? "Exact match · snapshot digest verified" :
      "Mismatch · wording differs at these offsets";
  };
  select("condition");
  for (const id of ["condition","price"]) $(id).onclick = () => select(id);
  for (const id of ["quote","reset","verify"]) $(id).disabled = false;
}
evidence().catch(() => {
  $("result").className = "bad";
  $("ref").textContent = "Verification unavailable";
  $("result").textContent = "Could not verify the saved example. Use HTTPS or localhost.";
});

async function receipts() {
  const {rows} = await read("live.json");
  const names = {github:"GitHub",slack:"Slack",adobe:"Adobe",tavily:"Tavily",exa:"Exa",firecrawl:"Firecrawl"};
  rows.forEach((row,i) => $("run").add(new Option(names[row.case]+" · "+names[row.route], i)));
  $("run").onchange = () => {
    const row = rows[Number($("run").value)];
    $("steps").replaceChildren(...row.trace.map(step => {
      const item = document.createElement("li");
      const task = {discover:"Find route",search:"Find pages",extract:"Read page"}[step.phase];
      item.append(el("strong",task+" · "+names[step.provider]),
        el("span",(step.phase==="discover"?"search":"execute")+" · "+step.elapsed_ms+" ms · "+step.status));
      return item;
    }));
    const missing = row.issues.filter(x=>!x.cited).map(x=>x.label);
    $("summary").textContent = row.calls+" provider attempts in "+(row.elapsed_ms/1000).toFixed(2)+
      " s. "+row.exact+"/"+row.findings+" exact findings. "+
      (missing.length ? "Still missing wording for "+missing.join(", ").toLowerCase()+"." : "All requested topics had cited wording.");
  };
  $("run").onchange();
}
receipts().catch(() => { $("summary").textContent = "The saved trace could not be loaded."; });
