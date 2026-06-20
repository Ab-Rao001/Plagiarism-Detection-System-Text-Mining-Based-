const drop = document.getElementById("drop");
const file = document.getElementById("file");
const finfo = document.getElementById("fileInfo");
const btn = document.getElementById("analyze");
const preview = document.getElementById("preview");

const steps = ["upload","parse","grammar","similarity","store"];
function setStep(state){
  for(const k of steps){
    const el = document.querySelector(`.step[data-k="${k}"]`);
    if(!el) continue;
    el.classList.remove("run","done");
    if(state===k){ el.classList.add("run"); }
    if(steps.indexOf(k) < steps.indexOf(state)){ el.classList.add("done"); }
  }
}
let selected = null;
function setFile(f){
  selected = f || null;
  if(selected){
    finfo.textContent = `${selected.name} • ${Math.round(selected.size/1024)} KB`;
    btn.disabled = false;
  }else{
    finfo.textContent = "No file";
    btn.disabled = true;
  }
}
if(drop){
  drop.addEventListener("click", ()=> file.click());
  drop.addEventListener("dragover", e=>{ e.preventDefault(); drop.classList.add("hover"); });
  drop.addEventListener("dragleave", ()=> drop.classList.remove("hover"));
  drop.addEventListener("drop", e=>{
    e.preventDefault(); drop.classList.remove("hover");
    setFile(e.dataTransfer.files[0]);
    setStep("upload");
  });
}
if(file){
  file.addEventListener("change", e=>{
    setFile(e.target.files[0]);
    setStep("upload");
  });
}
function ringTo(pct){
  const CIRC=339.292; // 2πr for r=54
  const arc=document.getElementById("arc");
  if(!arc) return;
  const off = CIRC - CIRC * Math.max(0, Math.min(100, pct))/100;
  arc.style.transition = "stroke-dashoffset .8s ease";
  arc.style.strokeDashoffset = String(off);
}
function classify(p){ return p>=40 ? "bad" : (p>=20 ? "warn" : "ok"); }

async function analyze(){
  if(!selected) return;
  btn.disabled = true;
  setStep("parse");
  const fd = new FormData(); fd.append("file", selected);
  try{
    // optimistic preview while uploading
    preview.value = "Uploading and parsing...";
    const r = await fetch("/checker", { method:"POST", body: fd, redirect: 'follow' });

    // If the response is not JSON (e.g. redirected to login/home), show clearer message
    const ctype = r.headers.get("content-type") || "";
    if(!r.ok){
      // try to parse JSON error body if present
      if(ctype.includes("application/json")){
        const err = await r.json();
        alert(err.message || 'Analysis failed.');
      } else {
        const txt = await r.text();
        // likely redirected to login or an HTML error page
        alert('Analysis failed: server returned an HTML page (are you logged in?).');
        console.error('Non-JSON response from /checker:', txt);
      }
      return;
    }

    if(!ctype.includes("application/json")){
      const txt = await r.text();
      alert('Unexpected response from server (expected JSON). You may be logged out.');
      console.error('Non-JSON response from /checker:', txt);
      return;
    }

    setStep("grammar");
    const data = await r.json();
    if(data.status!=="success"){ alert(data.message||"Failed"); return; }

    // preview snippet
    preview.value = (data.reference_links?.length ? `References discovered:\n- ` + data.reference_links.join("\n- ") + "\n\n" : "")
                     + "Similarity overview and grammar details are shown on the right.";

    // score gauge
  const s = document.getElementById("score");
  const hint = document.getElementById("scoreHint");
  // ensure score is in 0-100 range; if backend returned 0-1, scale it
  let rawScore = Number(data.plagiarism_score ?? 0) || 0;
  if(rawScore <= 1) rawScore = rawScore * 100;
  const p = Math.round(Math.max(0, Math.min(100, rawScore)));
    ringTo(p);
    s.textContent = p + "%";
    s.classList.remove("ok","warn","bad","muted");
    s.classList.add(classify(p));
    hint.textContent = p>=40 ? "High similarity detected" : (p>=20 ? "Moderate similarity" : "Looks original");

    // refs
    const refs = document.getElementById("refs");
    refs.innerHTML = (data.reference_links?.length)
      ? data.reference_links.map(u => `<li class="pill"><svg class="icon" viewBox="0 0 24 24"><path d="M10 13a5 5 0 0 0 7.07 0l2.12-2.12a5 5 0 0 0-7.07-7.07L10 5"/></svg><a href="${u}" target="_blank" rel="noopener">${u}</a></li>`).join("")
      : `<li class="pill muted">No references found</li>`;

    // matches with bars
    const matches = document.getElementById("matches");
    matches.innerHTML = (data.similarities?.length)
      ? data.similarities.map(s => {
          const pct = Math.max(0, Math.min(100, s.match_percent||0));
          return `<li class="pill" style="flex-direction:column;align-items:stretch">
                    <div style="display:flex;gap:8px;align-items:center">
                      <a href="${s.url}" target="_blank" rel="noopener" style="flex:1">${s.url}</a>
                      <strong>${pct}%</strong>
                    </div>
                    <div class="bar"><span style="width:${pct}%"></span></div>
                  </li>`;
        }).join("")
      : `<li class="pill muted">No matches</li>`;

    // grammar
    const gram = document.getElementById("gram");
    gram.innerHTML = (data.grammar_issues?.length)
      ? data.grammar_issues.map(g => `<li class="pill"><div>
            <div>${g.message}</div>
            ${g.replacements?.length ? `<div class="muted">Try: ${g.replacements.join(", ")}</div>` : ""}
          </div></li>`).join("")
      : `<li class="pill muted">No issues detected</li>`;

    setStep("similarity");
    setTimeout(()=> setStep("store"), 400);
  }catch(e){
      console.error(e);
      alert("Failed to analyze document. See console for details.");
  }finally{
    btn.disabled = false;
  }
}
if(btn){ btn.addEventListener("click", analyze); }
