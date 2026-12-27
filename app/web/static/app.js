const $ = (selector) => document.querySelector(selector);
const page = location.pathname;
const state = {projects: [], overview: {}, filter: new URLSearchParams(location.search).get("filter") || "all",
  search: "", group: "", sort: "total_bytes", dismissed: false, project: null};
const token = $('meta[name="projhub-token"]').content;
const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const icons = {
  grid:"M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  folder:"M3 5h7l2 3h9v12H3z M3 11h18",
  sync:"M20 11a8 8 0 0 0-14-4L3 10m0-5v5h5 M4 13a8 8 0 0 0 14 4l3-3m0 5v-5h-5",
  trash:"M3 6h18 M9 6V3h6v3 M5 6l1 15h12l1-15 M10 10v7 M14 10v7",
  box:"M12 2 3 7v10l9 5 9-5V7z M3 7l9 5 9-5 M12 12v10 M7.5 4.5l9 5",
  list:"M4 4h16v16H4z M8 9h8M8 13h8M8 17h4",
  shield:"M12 2 4 5v6q0 7 8 11 8-4 8-11V5z M8 11l3 3 5-5",
  scan:"M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5M2 12h20",
  close:"M6 6l12 12M6 18 18 6",
  disk:"M3 13l3-9h12l3 9v7H3z M3 13h18 M7 16.5h1 M11 16.5h1",
  git:"M6 3v12 M6 15a3 3 0 1 0 .01 0 M6 5a2 2 0 1 0 .01 0 M18 4a3 3 0 1 0 .01 0 M18 10q0 7-9 7",
  alert:"M12 3 2 21h20z M12 10v4m0 3v.5",
  clean:"M4 19h16M7 16l-4-4 9-9 7 7-6 6zM8 7l7 7",
};
const icon = key => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[key]}"/></svg>`;
const units = ["B","KiB","MiB","GiB","TiB","PiB"];
function bytes(value) {
  if (value == null || !Number.isFinite(+value)) return "—";
  const n = Math.max(0,+value), i = Math.max(0,Math.min(5,Math.floor(Math.log(n || 1)/Math.log(1024))));
  return `${Number((n / 1024**i).toFixed(i > 0 ? 1 : 0))} ${units[i]}`;
}
const date = v => v ? new Date(v).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false}) : "—";
const localStamp = value => value ? new Date(value).toLocaleString("zh-CN",{
  year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"
}) : "—";
function readableLog(text) {
  return String(text ?? "")
    .replace(/^\[(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))\]/gm,(_,iso)=>`[${localStamp(iso)}]`)
    .replace(/(\d+)\s*字节/g,(_,n)=>bytes(n));
}
const archiveLabel=()=>state.overview.archive_label || "外置归档盘";
const archiveEnabled=()=>Boolean(state.overview.archive_configured);
const cleanThreshold=()=>state.overview.clean_threshold ?? 100*1024**2;
const percent = (n,total) => total ? Math.max(0,Math.min(100,100*(Number(n)||0)/total)) : 0;
const tag = (name,color="") => `<span class="tag ${color}">${esc(name)}</span>`;
const empty = text => `<div class="empty">${esc(text)}</div>`;
const notice = values => (values||[]).map(e => `<div class="notice">${esc(e)}</div>`).join("");
const section = (title,html,right="") => `<section class="card"><div class="section-title"><h2>${title}</h2>${right}</div>${html}</section>`;
const count = n => `<span class="count">${Number(n)}</span>`;
const table = (headers,rows,fallback="暂无记录") => rows ? `<div class="scroll"><table><thead><tr>${headers.map(h=>`<th>${h}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>` : empty(fallback);
const dirty = p => (+p.git_dirty_count || 0) + (+p.git_untracked_count || 0);
const remote = p => p.github_repo_full_name || (p.git_remote_url ? "其他远端" : p.has_git ? "无远端" : "—");
const gitDelta = p => p.git_ahead == null && p.git_behind == null ? "—" : `↑ ${Number(p.git_ahead || 0)}　↓ ${Number(p.git_behind || 0)}`;
const openButton = (p, label="查看详情") => `<button class="link" data-project="${Number(p.id)}">${esc(label)}</button>`;
let toastTimer;
function notify(text) {
  const toast = $("#toast");
  (document.querySelector("dialog[open]:last-of-type") || $("dialog[open]") || document.body).append(toast);
  toast.textContent = text;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(()=>{toast.hidden = true;},4800);
}
async function api(path,options={}) {
  const response = await fetch(path,{cache:"no-store",...options});
  const result = await response.json().catch(()=>null);
  if (!response.ok) throw new Error(typeof result?.detail === "string" ? result.detail : `请求失败（${response.status}）`);
  return result;
}
const post = (path,body={}) => api(path,{method:"POST",headers:{"Content-Type":"application/json","X-ProjHub-Token":token},body:JSON.stringify(body)});

function statusBar() {
  const {disk:d,github:g,last_scan,errors,trash_bytes,trash_count,needs_setup} = state.overview;
  const used = percent(d.ssd_used_bytes,d.ssd_total_bytes);
  $("#trash-badge").textContent=bytes(trash_bytes ?? 0);
  $("#trash-badge").classList.toggle("occupied",Boolean(trash_count || trash_bytes));
  $("#trash-link").title=`${Number(trash_count || 0)} 个批次，合计 ${bytes(trash_bytes ?? 0)}`;
  $("#last").textContent = needs_setup ? "首次使用，请先设置项目目录" :
    last_scan ? `上次巡检　${date(last_scan)}` : "尚未巡检，请点击全量扫描";
  $("#scan").disabled=Boolean(needs_setup);
  $("#errors").innerHTML = (needs_setup ? `<section class="setup"><h2>开始使用 ProjHub</h2>
    <p>在终端运行 <code>projhub init</code>，选择项目扫描目录。生成 <code>config.yaml</code> 后重启服务并刷新此页。</p>
    <small>从源码运行时请使用 <code>uv run projhub init</code>。可以跳过外置盘设置。</small></section>` : "") + notice(errors);
  $("#status").innerHTML = `
    <div class="device"><div class="row"><strong class="inline">${icon("disk")}内置 SSD</strong><span>${bytes(d.ssd_free_bytes)} 可用</span></div>
      <div class="track"><i class="${used>85?"warn":""}" style="width:${used}%"></i></div>
      <small>已用 ${Math.round(used)}% · 总量 ${bytes(d.ssd_total_bytes)} · 交换 ${bytes(d.vm_swap_bytes)}</small></div>
    <div class="device"><div class="row"><strong class="inline">${icon("box")}${esc(archiveLabel())}</strong>
      ${archiveEnabled()?`<small class="inline"><i class="dot ${d.external_mounted?"ok":""}"></i>${d.external_mounted?"已挂载":"未就绪"}</small>`:""}</div>
      <small>${!archiveEnabled()?"未配置外置归档盘（可选）":d.external_mounted ? bytes(d.external_free_bytes)+" 可用" : esc(d.external_reason || "外置盘未挂载")}</small></div>
    <div class="device"><div class="row"><strong class="inline">${icon("git")}GitHub</strong>
      <small class="inline"><i class="dot ${g.connected?"ok":""}"></i>${g.connected?"已连接":"未连接"}</small></div>
      <small>${g.connected ? esc(g.login)+" · 剩余配额 "+esc(g.remaining ?? "—") : page==="/sync" ? "可在下方测试连接" : '<a href="/sync">查看仓库映射 →</a>'}</small></div>`;
}
function metric(name,n,unit,note,symbol,color,href) {
  return `<a class="metric" href="${href}"><div class="metric-head">${name}<span class="badge ${color}">${icon(symbol)}</span></div><b>${esc(n)}<span>${esc(unit)}</span></b><small>${esc(note)}</small></a>`;
}
function recommendation(r) {
  const severity = {critical:"紧急",high:"高",medium:"中",low:"低"};
  return `<article class="recommendation">
    ${tag(severity[r.severity] || "提示",Object.hasOwn(severity,r.severity)?r.severity:"")}
    <div><p><b>${esc(r.name || "全局工具链")}</b> · ${esc(r.title)}</p><p class="muted">${esc(r.reason)}</p></div>
    <strong>${r.est_reclaim_bytes ? bytes(r.est_reclaim_bytes) : ""}</strong>
    <div class="row">${r.project_id ? openButton({id:r.project_id},"查看") : '<a href="/toolchains">查看</a>'}
      <button class="link muted" data-dismiss="${Number(r.id)}">${state.dismissed?"恢复":"忽略"}</button></div></article>`;
}
async function overview() {
  const {kpi:k,recommendations,last_scan} = state.overview;
  const items = state.dismissed ? await api("/api/recommendations?status=dismissed") : recommendations;
  const [size,unit] = bytes(k.cleanable_bytes).split(" ");
  const toggle=`<button class="link" id="dismissed">${state.dismissed?"返回待处理":"查看已忽略"}</button>`;
  const list=(title,rows,right,fallback)=>section(title+count(rows.length),
    rows.map(recommendation).join("") || empty(last_scan?fallback:"扫描项目后将在这里列出建议"),right);
  const urgent=items.filter(r=>r.priority);
  const routine=items.filter(r=>!r.priority);
  return `<div class="metrics">
    ${metric("项目总数",k.projects,"",`${k.projects-k.git_count} 个未建 Git`,"folder","blue","/projects")}
    ${metric("Git 覆盖率",k.projects ? Math.round(percent(k.git_count,k.projects)) : "—","%",`${k.git_count} 个仓库`,"git","","/projects?filter=noGit")}
    ${metric("预计可释放",size,unit,"含需确认的成品与缓存","clean","","/projects?filter=clean")}
    ${metric("需优先处理",k.alerts,"个项目",`另有 ${Number(k.improvements || 0)} 个项目建议完善`,"alert",k.alerts?"amber":"","/projects?filter=alert")}
    </div>` + (state.dismissed ? list("已忽略建议",items,toggle,"暂无已忽略的建议") :
      list("需优先处理告警",urgent,toggle,"暂无优先告警") +
      list("建议完善",routine,"","暂无其他建议"));
}
const filters = {
  all:["全部",()=>true], noGit:["未建 Git",p=>!p.has_git], noRemote:["无远端",p=>p.has_git&&!p.git_remote_url],
  dirty:["未提交",p=>dirty(p)>0], clean:["可清理",p=>!p.protected && p.cleanable_bytes>=cleanThreshold()],
  risk:["风险或大文件",p=>p.secret_risk_count||p.large_file_count],
  cold:["闲置超 30 天",p=>p.last_modified_at && Date.now()-Date.parse(p.last_modified_at)>30*864e5],
  nested:["嵌套 Git",p=>p.is_nested_git], alert:["需优先处理",p=>p.priority],
};
function projectRows() {
  const base = state.projects.filter(p=>(!state.group || p.root_group === state.group) &&
    [p.path,p.project_type,p.name,p.github_repo_full_name].join(" ").toLowerCase().includes(state.search.toLowerCase().trim()));
  if (!Object.hasOwn(filters,state.filter)) state.filter="all";
  const rows = base.filter(filters[state.filter][1]).sort((a,b)=>state.sort==="name" ? a.name.localeCompare(b.name) : b[state.sort]-a[state.sort]);
  $("#filters").innerHTML = Object.entries(filters).map(([id,[name,fn]])=>
    `<button data-filter="${id}" aria-pressed="${id===state.filter}">${name}${id==="clean"?" ≥"+bytes(cleanThreshold()):""}<small>${base.filter(fn).length}</small></button>`).join("");
  $("#project-list").innerHTML = section("项目列表"+count(rows.length),table(
    ["项目 / 分组","技术栈","总大小 / 源码","可清理","分支 / 变更","远端 / ↑ ↓","最近备份",""],
    rows.map(p=>`<tr data-project="${Number(p.id)}"><td title="${esc(p.path)}"><strong>${esc(p.name)}</strong><small>${esc(p.root_group)}</small></td>
      <td>${tag(p.project_type)}${p.is_nested_git?" "+tag("嵌套","amber"):""}</td>
      <td data-field="总大小 / 源码">${bytes(p.total_bytes)}<small>${bytes(p.source_est_bytes)}</small></td><td data-field="可清理" class="teal">${p.protected?"受保护":bytes(p.cleanable_bytes)}</td>
      <td data-field="分支 / 变更">${p.has_git ? esc(p.git_branch || "无分支")+`<small>${dirty(p)?dirty(p)+" 项变更":"无变更"}</small>` : "未建 Git"}</td>
      <td data-field="远端 / ↑ ↓">${esc(remote(p))}<small>${p.git_remote_url?gitDelta(p):""}</small></td><td data-field="最近备份">${date(p.last_backup_at)}</td><td>${openButton(p,"详情")}</td></tr>`).join(""),"没有匹配的项目"));
}
function projects() {
  const groups = [...new Set(state.projects.map(p=>p.root_group))];
  return `<div><div class="controls"><input type="search" id="search" aria-label="搜索项目" placeholder="搜索项目名、路径或技术栈" value="${esc(state.search)}">
    <select id="group" aria-label="分组"><option value="">所有分组</option>${groups.map(g=>`<option ${state.group===g?"selected":""}>${esc(g)}</option>`).join("")}</select>
    <select id="sort" aria-label="排序">${Object.entries({total_bytes:"总大小从高到低",cleanable_bytes:"可清理从高到低",name:"按名称排序"}).map(([key,label])=>`<option value="${key}" ${state.sort===key?"selected":""}>${label}</option>`).join("")}</select>
    </div><div class="filters" id="filters"></div></div><div id="project-list"></div>`;
}

function backupRows(backups) {
  return table(["时间","模式","位置","大小","校验"],backups.map(b=>`<tr><td>${date(b.created_at)}</td>
    <td>${esc(({snapshot_backup:"精简备份",mirror_backup:"全量备份",cold_archive:"冷归档",artifacts_only:"成品归档"})[b.mode]||b.mode)}</td><td class="wrap">${esc(b.dest_path)}</td><td>${bytes(b.total_bytes)}</td>
    <td>${b.verified?tag("已校验","good"):tag("未通过","critical")}</td></tr>`).join(""),"暂无备份记录");
}
function syncRow(p,check) {
  const sameRepo = !check?.repo || check.repo.toLowerCase()===p.github_repo_full_name?.toLowerCase();
  const sameBranch = !check?.branch || check.branch===p.git_branch;
  const row = sameRepo && sameBranch ? check : null;
  const labels = {
    ahead:["待推送","blue"], behind:["待拉取","amber"], diverged:["分叉","critical"],
    identical:["已同步","good"], unavailable:["无法访问","amber"],
    missing_branch:["远端无此分支","amber"], unknown:["未知",""],
  };
  const [label,color]=labels[row?.status]||[p.github_repo_full_name?"未体检":p.git_remote_url?"其他远端":"未关联",""];
  const visibility=row?.visibility||p.github_visibility;
  const delta=row ? gitDelta({git_ahead:row.ahead,git_behind:row.behind}) : p.git_remote_url ? gitDelta(p) : "—";
  const pending=row?.commits || [];
  return `<tr><td>${openButton(p,p.name)}<small>${esc(p.root_group)}</small></td>
    <td>${esc(remote(p))}<small>${esc(p.git_branch || "无分支")}${visibility==="public"?" · 公开":visibility==="private"?" · 私有":""}</small></td>
    <td>${tag(label,color)}<small>${date(row?.checked_at)}</small></td>
    <td>${delta}${!row&&p.git_remote_url?"<small>本地记录</small>":""}</td>
    <td class="wrap">${pending.length?`<details class="commits"><summary>查看 ${pending.length} 条</summary>
      <pre tabindex="0">${esc(pending.join("\n"))}</pre></details>`:"—"}</td><td>${openButton(p)}</td></tr>`;
}
async function sync() {
  const [backups,checks] = await Promise.all([api("/api/backups"),api("/api/github/status")]);
  const projects = state.projects.filter(p=>p.has_git);
  const byId = new Map(checks.map(row=>[Number(row.project_id),row]));
  const github = `<div id="github-actions"><button id="test-github">测试 GitHub 连接</button>
    <button class="primary" id="check-github">同步体检</button></div>`;
  const help = `<div class="sync-info">
    <p id="github-msg" role="status">同步体检查阅 GitHub 远端状态，不会自动提交、推送或拉取。点击项目名可预览操作。</p>
    <details><summary>如何配置 GitHub 连接</summary>
      <p>优先使用 macOS 钥匙串或 Windows 凭据管理器的普通凭据。服务名称填写 <code>projhub-github-pat</code>，用户名填写 <code>github</code>，密码填写个人访问令牌。</p>
      <p>也可以在配置目录的 <code>.env</code> 内设置 <code>GITHUB_TOKEN</code>。macOS 文件权限须为 <code>0600</code>。请勿将令牌粘贴到网页、仓库地址或提交说明中。</p>
    </details></div>`;
  return section("GitHub 仓库映射"+count(projects.length),help+table(
    ["项目 / 分组","仓库 / 分支","状态 / 体检时间","领先 / 落后","待推送提交",""],
    projects.map(p=>syncRow(p,byId.get(p.id))).join(""),"未发现 Git 仓库"),github)+
    section(esc(archiveLabel())+" 备份记录"+count(backups.length),
      (archiveEnabled()?"":'<p class="sync-info">未配置外置归档盘（可选）。配置归档盘并重启服务后即可备份。</p>')+backupRows(backups),
      archiveEnabled()?'<div id="sync-actions"></div>':"");
}
let githubBusy=false;
function showGithubProgress(text) {
  const output=$("#github-msg");
  if(!output) return;
  output.textContent=text;
  $("#test-github").disabled=githubBusy;
  $("#check-github").disabled=githubBusy;
}
async function githubProbe(test) {
  if(githubBusy) return;
  githubBusy=true;
  showGithubProgress(test?"正在验证 GitHub 连接…":"正在检查 GitHub 仓库…");
  let result="";
  try {
    if(test) {
      const info=await post("/api/github/test");
      state.overview.github=info;
      statusBar();
      result=info.connected?`已连接 ${info.login} · API 剩余配额 ${info.remaining??"—"}`:"GitHub 未连接，请检查令牌和网络。";
    } else {
      const {job_id}=await post("/api/github/check");
      const job=await watchJob(job_id,current=>showGithubProgress(readableLog(current.log_text).trim().split("\n").at(-1)||"同步体检排队中…"));
      await refresh();
      result=job.status==="succeeded"?"体检已完成，已更新仓库状态。":"体检未完成，请在任务日志中查看原因。";
    }
  } catch(error) {
    result=error.message;
    if(test) {state.overview.github={connected:false};statusBar();}
  } finally {
    githubBusy=false;
    showGithubProgress(result);
  }
}
async function toolchains() {
  const [tools,history] = await Promise.all([api("/api/toolchains"),api("/api/toolchains/history")]);
  const data = history.map(h=>Number(h.ssd_free_bytes));
  const high = Math.max(0,...data), low = data.length?Math.min(...data):0;
  const span = Math.max(1024**3,high-low);
  const bottom = Math.max(0,(high+low-span)/2);
  const top=bottom+span;
  const ticks=[top,(top+bottom)/2,bottom];
  const realtime=bytes(state.overview.disk.ssd_free_bytes);
  const curve = history.map((h,i)=>{
    const x = data.length===1 ? 50 : 2 + 96*i/(data.length-1);
    const y = 12 + 76*(top-data[i])/span;
    return {x,y,label:localStamp(h.captured_at)+" · "+bytes(data[i])};
  });
  const chart = history.length ? `<div class="trend">
    <div class="metric-head"><small>巡检快照 · ${history.length} 次</small><small>最近一次　${curve.at(-1).label}</small></div>
    <div class="trend-plot">
    <svg class="trend-axis" width="80" height="154" aria-hidden="true">
      ${ticks.map((v,i)=>`<text x="100%" y="${12+38*i}%" text-anchor="end" dominant-baseline="middle">${(v/1024**3).toFixed(1)} GiB</text>`).join("")}
    </svg>
    <svg width="100%" height="154" role="img" aria-label="内置 SSD 巡检快照，最低 ${bytes(low)}，最高 ${bytes(high)}">
      <svg width="100%" height="100%" viewBox="0 0 100 100" preserveAspectRatio="none">
        <path d="M2 12H98M2 50H98M2 88H98" stroke="#e8eff1" stroke-width="1" vector-effect="non-scaling-stroke"/>
        <polyline points="${curve.map(p=>p.x+","+p.y).join(" ")}" stroke="#08796f" fill="none" stroke-width="2" vector-effect="non-scaling-stroke"/>
      </svg>
      ${curve.map(p=>`<circle cx="${p.x}%" cy="${p.y}%" r="3.2" fill="#08796f"><title>${esc(p.label)}</title></circle>`).join("")}
    </svg></div>
    <div class="metric-head trend-dates"><small>${date(history[0].captured_at)}</small><small>${history.length>1?date(history.at(-1).captured_at):"下一次巡检后将显示变化"}</small></div></div>` : empty("暂无巡检记录");
  return section("内置 SSD 可用空间",chart,`<div class="row"><b class="teal">实时剩余 ${realtime}</b><button class="link" id="reload">刷新</button></div>`)+
    section("工具链与包缓存",table(["名称","目录","大小","建议"],tools.map(t=>`<tr><td>${esc(t.name)}</td><td class="wrap">${esc(t.path)}</td>
    <td>${t.exists ? bytes(t.bytes) : "未发现"}</td><td class="wrap">${esc(t.advice)}</td></tr>`).join("")));
}
function jobRow(j) {
  const labels = {queued:"排队中",running:"执行中",succeeded:"已完成",failed:"失败",cancelled:"已取消"};
  const color = {running:"blue",succeeded:"good",failed:"critical"}[j.status];
  return `<details data-job="${Number(j.id)}" data-status="${esc(j.status)}"><summary>${tag(labels[j.status]||j.status,color)}
    #${Number(j.id)}　${esc(({scan:"项目巡检",clean:"清理产物",backup:"外置盘备份","archive/release":"归档后移出",
      "trash/restore":"回收站还原","trash/purge":"永久清空批次",
      "git/ignore":"生成 .gitignore","git/init":"初始化 Git","git/commit":"本地提交",
      "github/publish":"私有库建库并推送","github/link":"关联私有库","github/push":"推送私有库","github/check":"GitHub 同步体检"})[j.job_type]||j.job_type)} ${j.dry_run?" · 预览":""}
    ${j.project_name?" · "+esc(j.project_name):j.target_project_id?" · 已移除项目":""}
    <small>${localStamp(j.started_at)}${j.finished_at?" – "+localStamp(j.finished_at):""}</small></summary><pre>${esc(readableLog(j.log_text) || "暂无日志")}</pre></details>`;
}
async function jobs() {
  const rows = await api("/api/jobs");
  return section("操作记录",`<div id="job-list">${rows.map(jobRow).join("")||empty("暂无任务")}</div>
    <button class="link" id="more-jobs" ${rows.length<100?'style="display:none"':''}>加载更早的任务</button>`,
    `<div id="job-actions"><small>本地时间 · ${esc(Intl.DateTimeFormat().resolvedOptions().timeZone)}</small><button id="reload">刷新</button></div>`);
}
async function trash() {
  const batches = await api("/api/trash");
  state.batches = batches;
  const total = batches.reduce((sum,b)=>sum+Number(b.bytes || 0),0);
  const intro=`<div class="trash-intro">
    <div class="trash-icon">${icon("trash")}</div>
    <div><h2>回收站占用　${bytes(total)}</h2><p class="muted">文件移入后仍占用磁盘。还原会保留同名文件并中止操作，永久清空后无法撤销。</p></div>
    <button id="reload">刷新</button></div>`;
  const rows=batches.map((b,i)=>`<article class="trash-row">
    <div class="trash-info">
      <div class="row"><h3>${esc(b.project_name || "未知项目")}</h3>
        ${b.can_restore?tag("可还原","good"):tag("无法还原","amber")}</div>
      <p class="muted">${esc(b.source)}</p>
      <small>${localStamp(b.created_at)}　批次 ${esc(b.batch_id)}</small>
      ${b.reason?`<p class="reason">${esc(b.reason)}</p>`:""}
      <details><summary>包含 ${b.items.length} 项</summary><ul>${b.items.map(path=>`<li>${esc(path)}</li>`).join("")}</ul></details>
    </div>
    <strong>${bytes(b.bytes)}</strong>
    <div class="row"><button data-trash-index="${i}" data-action="restore" ${b.can_restore?"":"disabled"}>预览还原</button>
      <button class="purge" data-trash-index="${i}" data-action="purge" ${b.can_purge?"":"disabled"}>预览永久清空</button></div>
    </article>`).join("");
  return intro+section("已移入的批次"+count(batches.length),rows||empty("回收站为空，清理后的批次将显示在这里。"));
}
function projectDetails(p) {
  const sections = [["源码估算",p.source_est_bytes,"#08796f"],[".git",p.git_dir_bytes,"#729ac9"],["构建产物",p.cleanable_bytes,"#e3aa62"],["成品",p.artifact_bytes,"#987cbb"]];
  const part = (title,items,render) => items?.length ? `<section><h3>${title}${count(items.length)}</h3>${items.map(render).join("")}</section>` : "";
  return `${notice(p.errors)}<div class="metric-head">${tag(p.project_type)}<button class="link" id="rescan">重新扫描此项目</button></div>
    <p class="muted">${esc(p.path)}</p>
    <p>${p.has_git ? esc(p.git_branch||"无分支")+" · "+esc(remote(p))+(p.git_remote_url?"　"+gitDelta(p):"") : "未建 Git"} ${p.is_nested_git?tag("嵌套 Git","amber"):""}</p>
    <small>最近修改 ${date(p.last_modified_at)}　最近备份 ${date(p.last_backup_at)}</small>
    <div id="project-actions"></div>
    <section><h3>空间分布　${bytes(p.total_bytes)}</h3>
      <div class="bar">${sections.map(([,value,color])=>`<i style="width:${percent(value,p.total_bytes)}%;background:${color}"></i>`).join("")}</div>
      <div class="legend">${sections.map(([name,value,color])=>`<small><i style="background:${color}"></i>${name} ${bytes(value)}</small>`).join("")}</div>
    </section>
    ${part("敏感文件风险",p.secret_files,f=>`<div class="notice">${esc(f)}</div>`)}
    ${part("可清理项",p.cleanable_items,item=>`<label class="item"><input type="checkbox" name="item_ids" value="${Number(item.id)}">
      <span>${esc(item.rel_path)}　${item.risk_level==="confirm"?tag("需核实","amber"):""}<br><small>${esc(item.description)}</small></span><b>${bytes(item.bytes)}</b></label>`)}
    ${part("建议",p.recommendations,r=>`<p>${esc(r.title)}<br><small>${esc(r.reason)}</small></p>`)}
    ${part("大文件",p.large_files?.slice(0,20),f=>`<div class="item"><span>${esc(f.rel_path)}</span><b>${bytes(f.bytes)}</b></div>`)}
    ${part("Git 历史大对象",p.history_large_files?.slice(0,20),f=>`<div class="item"><span>${esc(f.rel_path)}</span><b>${bytes(f.bytes)}</b></div>`)}
    ${part("Git 变更摘要",p.changes,f=>`<p class="muted">${esc(f)}</p>`)}
    ${p.backups?.length ? "<section><h3>历史备份</h3>"+backupRows(p.backups)+"</section>" : ""}`;
}
let generation=0;
async function openProject(id) {
  const key = ++generation, dialog = $("#drawer");
  const p = await api("/api/projects/"+Number(id));
  if (key!==generation) return;
  state.project=p;
  $("#project-title").textContent=p.name;
  $("#detail").innerHTML=projectDetails(p);
  if(!dialog.open) dialog.showModal();
  dialog.scrollTop=0;
  document.dispatchEvent(new CustomEvent("projhub:project",{detail:p}));
}
async function refresh() {
  const [overviewData,rows] = await Promise.all([api("/api/overview"),["/projects","/sync"].includes(page)?api("/api/projects"):[]]);
  state.overview=overviewData;
  state.projects=rows;
  statusBar();
  $("#page").innerHTML = await ({"/":overview,"/projects":projects,"/sync":sync,"/toolchains":toolchains,"/jobs":jobs,"/trash":trash})[page]();
  if(page==="/projects") projectRows();
  document.dispatchEvent(new CustomEvent("projhub:page",{detail:state}));
}
async function pollJob(id,onUpdate) {
  while(true) {
    const job = await api("/api/jobs/"+Number(id));
    onUpdate?.(job);
    if(!["queued","running"].includes(job.status)) return job;
    await new Promise(resolve=>setTimeout(resolve,800));
  }
}
function watchJob(id,onUpdate) {
  if (!window.EventSource) return pollJob(id,onUpdate);
  return new Promise((resolve,reject)=>{
    const stream = new EventSource("/api/jobs/"+Number(id)+"/stream");
    stream.onmessage = event=>{
      try {
        const job = JSON.parse(event.data);
        onUpdate?.(job);
        if (!["queued","running"].includes(job.status)) {
          stream.close();
          resolve(job);
        }
      } catch (error) {
        stream.close();
        reject(error);
      }
    };
    stream.onerror = ()=>{
      stream.close();
      pollJob(id,onUpdate).then(resolve,reject);
    };
  });
}
async function scan(projectId) {
  const btn = $("#scan");
  if (btn.disabled) return;
  btn.disabled=true;
  btn.textContent="扫描中…";
  try {
    const {job_id} = await post("/api/scan",projectId?{project_id:projectId}:{});
    const job = await watchJob(job_id,progress=>{
      $("#last").textContent=readableLog(progress.log_text).trim().split("\n").at(-1) || "等待巡检…";
    });
    await refresh();
    if($("#drawer").open && state.project) await openProject(state.project.id);
    notify(job.status==="succeeded"?"扫描已完成":"扫描失败，请查看任务日志");
  } finally {
    btn.disabled=Boolean(state.overview.needs_setup);
    btn.innerHTML=icon("scan")+"全量扫描";
  }
}
document.addEventListener("click",async e=>{
  const target=e.target.closest("button,[data-project]");
  if(!target || target.disabled) return;
  try {
    const {id,dataset:d}=target;
    if(d.project) await openProject(d.project);
    else if(d.filter) {state.filter=d.filter; projectRows();}
    else if(d.dismiss) {
      target.disabled=true;
      try {await post(`/api/recommendations/${Number(d.dismiss)}/dismiss`); await refresh();}
      finally {target.disabled=false;}
    }
    else if(id==="dismissed") {state.dismissed=!state.dismissed; await refresh();}
    else if(id==="test-github") await githubProbe(true);
    else if(id==="check-github") await githubProbe(false);
    else if(id==="scan") await scan();
    else if(id==="rescan") await scan(state.project.id);
    else if(id==="close") $("#drawer").close();
    else if(id==="reload") await refresh();
    else if(id==="more-jobs") {
      target.disabled=true;
      try{
        const last=$("#job-list").lastElementChild?.dataset.job;
        const list = await api("/api/jobs?before="+Number(last));
        $("#job-list").insertAdjacentHTML("beforeend",list.map(jobRow).join(""));
        if(list.length<100) target.remove();
      } finally {target.disabled=false;}
    }
  } catch(err) {notify(err.message);}
});
document.addEventListener("input",e=>{
  if(["search","sort","group"].includes(e.target.id)) {
    state[e.target.id]=e.target.value;
    projectRows();
  }
});
$("#drawer").addEventListener("close",()=>{generation++;state.project=null;});
$("#drawer").addEventListener("click",e=>{if(e.target===$("#drawer") && e.clientX<$("#drawer").getBoundingClientRect().left) $("#drawer").close();});
$("h1").textContent=({"/":"项目总览","/projects":"项目与 Git","/sync":"备份与同步","/toolchains":"开发工具链","/jobs":"任务日志","/trash":"回收站管理"})[page];
document.title="ProjHub · "+$("h1").textContent;
$("#host").textContent=location.host;
document.querySelectorAll("[data-icon]").forEach(el=>el.insertAdjacentHTML("afterbegin",icon(el.dataset.icon)));
const active=$(`nav a[href="${page}"]`);
active.setAttribute("aria-current","page");
active.scrollIntoView({block:"nearest",inline:"nearest"});
window.projhub={api,post,refresh,openProject,notify,esc,bytes,watchJob,jobRow,state,archiveEnabled,archiveLabel,readableLog};
refresh().catch(err=>{$("#last").textContent="加载失败";$("#errors").innerHTML=notice([err.message])+'<button id="reload">重试</button>';});

