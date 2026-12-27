// The page never retains a confirmation token after its preview is closed.
const hub = window.projhub;
const {esc, bytes, state, post, refresh, openProject, watchJob, notify, archiveEnabled, archiveLabel, readableLog} = hub;
const $ = selector => document.querySelector(selector);
const dialog = $("#action-dialog");
const body = $("#action-body");
const buttons = $("#action-buttons");
const waitingKey = "projhub.pending-backups.v1";
const modes = {
  snapshot_backup:"精简备份",
  mirror_backup:"全量备份",
  artifacts_only:"仅归档成品",
  cold_archive:"冷归档（全量）",
};
const options = Object.entries(modes).map(([key,label])=>`<option value="${key}">${label}</option>`).join("");
const trashNote = "项目文件将移入扫描根目录的 .projhub-trash，仍会占用磁盘空间。可在“回收站”中还原或永久清空这一批次。";
const online = () => archiveEnabled() && Boolean(state.overview.disk?.external_mounted);
let view = 0;

function show(title,content) {
  view++;
  $("#action-title").textContent=title;
  body.innerHTML=content;
  buttons.replaceChildren();
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop=0;
  return view;
}
function button(text,handler,primary=false) {
  const element=document.createElement("button");
  element.textContent=text;
  if (primary) element.className="primary";
  element.onclick=handler;
  buttons.append(element);
  return element;
}
const close = ()=>dialog.close();
$("#action-close").onclick=close;
dialog.addEventListener("close",()=>{
  if (dialog.open) return;
  view++;
  buttons.replaceChildren();
  body.replaceChildren();
});
function errorBox(message) {
  body.querySelector(".failure")?.remove();
  body.insertAdjacentHTML("afterbegin",`<p role="alert" class="notice failure">${esc(message)}</p>`);
  dialog.scrollTop=0;
}
function queue() {
  try {
    const rows=JSON.parse(localStorage.getItem(waitingKey)||"[]");
    return Array.isArray(rows) ? rows.filter(r=>r && Number.isInteger(r.id) &&
      typeof r.path==="string" && Object.hasOwn(modes,r.mode)) : [];
  } catch {return [];}
}
function saveQueue(rows) {
  try { localStorage.setItem(waitingKey,JSON.stringify(rows)); }
  catch { notify("浏览器无法保存待备份清单，请检查本地存储权限。"); return false; }
  if (location.pathname==="/sync") renderQueue();
  return true;
}
const queuedProject = row=>state.projects.find(p=>!p.protected && p.id===row.id && p.path===row.path);
function addToQueue(project,mode) {
  const {id,name,path}=project;
  const rows=queue().filter(row=>row.path!==path);
  if(saveQueue([...rows,{id,name,path,mode}])) notify("已加入待备份清单，可在“备份与同步”中查看。");
}
function removeFromQueue(project,mode) {
  const rows=queue();
  const keep=rows.filter(row=>row.path!==project.path || row.id!==project.id || (mode && row.mode!==mode));
  if(keep.length!==rows.length) saveQueue(keep);
}
function backup(project,mode) {
  return {project,action:"backup",params:{mode},title:modes[mode]};
}
function operationPath(request) {
  if (request.batchId) {
    if (!["purge","restore"].includes(request.action) || !/^[A-Za-z0-9_-]+$/.test(request.batchId)) {
      throw new Error("回收站批次无效，请刷新列表。");
    }
    return `/api/trash/${encodeURIComponent(request.batchId)}/${request.action}`;
  }
  return `/api/projects/${Number(request.project.id)}/${request.action}`;
}
function previewContent(request,plan) {
  const files=plan.files || [];
  const lines=files.map(path=>typeof path==="string" && !/[\n\r\t]/.test(path) ? path : JSON.stringify(path));
  const extra=request.describe?.(plan);
  return `<article><h3>${esc(request.project.name)} · ${esc(request.title)}</h3>
    <p class="muted">${request.batchId?"原位置　":""}${esc(request.project.path)}</p>
    <p>${files.length.toLocaleString()} 项　${bytes(plan.bytes)}</p>
    ${plan.dest?`<p>目标位置　${esc(plan.dest)}</p>`:""}
    ${plan.command?`<pre>${esc(plan.command)}</pre>`:""}
    ${extra?`<pre tabindex="0">${esc(extra)}</pre>`:""}
    ${plan.excludes?.length?`<p class="muted">排除规则　${esc(plan.excludes.join("、"))}</p>`:""}
    <details ${files.length<=12?"open":""}><summary>查看完整清单（${files.length.toLocaleString()} 项）</summary>
      <pre tabindex="0">${esc(lines.join("\n") || "无文件")}</pre></details></article>`;
}

// Every action goes through a dry run, then sends the exact same payload and server-issued confirmation.
async function preview(requests,{title="操作预览",note="",confirmLabel="确认执行"}={}) {
  if (!requests.length) return notify("请先选择项目。");
  const id=show(title,"");
  button("取消",close);
  const prepared=[];
  try {
    for (const request of requests) {
      body.textContent=`正在预览 ${request.project.name}（${prepared.length+1} / ${requests.length}）…`;
      const plan=await post(operationPath(request),{...request.params,dry_run:true});
      if (view!==id || !dialog.open) return;
      if (!plan.confirmation) throw new Error("预览缺少确认凭据，请重新预览。");
      prepared.push({request,plan});
    }
    body.innerHTML=(note?`<div class="notice">${esc(note)}</div>`:"")+
      (prepared.length>1 ? `<p>共 ${prepared.length} 个项目，预计复制 ${bytes(prepared.reduce((sum,p)=>sum+Number(p.plan.bytes),0))}</p>`:"")+
      prepared.map(({request,plan})=>previewContent(request,plan)).join("");
    const submit=button(confirmLabel,()=>{
      if (id===view && dialog.open && !submit.disabled) {
        submit.disabled=true;
        execute(prepared);
      }
    },true);
    if(prepared.some(({request})=>request.batchId && request.action==="purge")) {
      submit.className="danger";
      submit.disabled=true;
      body.insertAdjacentHTML("beforeend",`<label class="purge-ack"><input type="checkbox" id="ack">
        我已核对本批次的内容，确认永久删除后无法还原。</label>`);
      $("#ack").onchange=e=>{submit.disabled=!e.target.checked;};
    }
  } catch(error) {
    if (id!==view || !dialog.open) return;
    const name=requests[prepared.length]?.project.name;
    body.textContent="预览中止，未提交执行任务。";
    errorBox((name ? name+" · " : "") + error.message);
  }
}
async function execute(prepared) {
  const id=show("执行进度",`<p class="muted">关闭窗口后，已提交的任务仍会继续，可在<a href="/jobs" target="_blank" rel="noopener">任务日志</a>查看。</p>`);
  const tasks=[];
  let failed=0;
  for (const {request,plan} of prepared) {
    const node=document.createElement("article");
    if(id===view) body.append(node);
    node.innerHTML=`<h3>${esc(request.project.name)} · ${esc(request.title)}</h3><pre class="run-log" tabindex="0">正在提交…</pre>`;
    const log=node.querySelector("pre");
    try {
      const {job_id}=await post(operationPath(request),{...request.params,dry_run:false,confirmation:plan.confirmation});
      log.textContent=`任务 #${job_id} 正在排队`;
      tasks.push({job_id,request,log});
    } catch(error) {
      failed++;
      log.textContent=`提交失败 · ${error.message}。已停止提交后续项目。`;
      break;
    }
  }
  // The server executes queued jobs in order. Follow one stream at a time to conserve browser connections.
  for(const {job_id,request,log} of tasks) {
    try {
      const job=await watchJob(job_id,current=>{
        const atBottom=log.scrollHeight-log.scrollTop-log.clientHeight<24;
        log.textContent=readableLog(current.log_text) || `任务 #${job_id} 正在排队`;
        if(atBottom) log.scrollTop=log.scrollHeight;
      });
      if (job.status!=="succeeded") {
        failed++;
        log.textContent+="\n任务未完成，请检查日志。";
      } else if(request.action==="backup") {
        removeFromQueue(request.project,request.params.mode);
      }
    } catch(error) {
      failed++;
      log.textContent+=`\n未能读取任务状态 · ${error.message}，请在任务日志核实。`;
    }
  }
  const message=failed?"部分任务未完成，请检查日志":"所有任务已完成";
  if(id===view && dialog.open) {
    $("#action-title").textContent=message;
    if(!failed && tasks.some(({request})=>["clean","archive/release"].includes(request.action))) {
      body.insertAdjacentHTML("beforeend",'<a href="/trash">管理回收站 →</a>');
    }
    button("关闭",close);
  } else notify(message);
  try {
    await refresh();
    if ($("#drawer").open && prepared.some(({request})=>request.project.id===state.project?.id)) {
      if (prepared[0].request.action==="archive/release" && !failed) $("#drawer").close();
      else await openProject(state.project.id);
    }
  } catch(error) {notify("请手动刷新项目状态 · "+error.message);}
}

function trashActions() {
  document.querySelectorAll("button[data-trash-index]").forEach(btn=>btn.onclick=()=>{
    const batch=state.batches[Number(btn.dataset.trashIndex)];
    const action=btn.dataset.action;
    const purge=action==="purge";
    if (!batch?.batch_id || !(purge?batch.can_purge:batch.can_restore)) return;
    const title=purge?"永久清空批次":"还原批次";
    const request={
      project:{name:batch.project_name || "未知项目",id:batch.project_id,path:batch.source},
      batchId:batch.batch_id, action, title, params:{},
      describe:()=>`批次　${batch.batch_id}`
    };
    preview([request],{
      title:title+" · 预览",
      note:purge?"此操作将永久删除本批次在回收站中的全部文件，无法撤销。请核对清单，确认无需保留这些文件。":
        "本批次将还原到原位置。若发现同名文件或目录，还原会中止，不会覆盖已有内容。",
      confirmLabel:purge?"确认永久清空":"确认还原"
    });
  });
}

const previewBackups = requests=>preview(requests,{
  title:"备份预览",
  note:"请核对目标位置及排除规则。备份可能包含本地密钥与配置。冷归档校验通过后，仍需单独确认才能移出本地副本。",
  confirmLabel:requests.length>1?`确认备份 ${requests.length} 个项目`:"确认备份"
});
function projectActions(p) {
  const slot=$("#project-actions");
  if(p.protected) {
    slot.innerHTML="<small>当前服务目录受保护，仅可巡检。</small>";
    document.querySelectorAll('#detail input[name="item_ids"]').forEach(i=>i.disabled=true);
    return;
  }
  const cold=p.backups?.find(b=>b.verified && b.mode==="cold_archive");
  const canMove=archiveEnabled() && cold && !p.parent_project_id && p.is_scan_root===false && p.lifecycle_status!=="archived_external";
  const disabled=online()?"":"disabled";
  const backups = archiveEnabled()?`<select id="backup-mode" aria-label="备份模式">${options}</select>
    <button id="backup-project" ${disabled}>预览备份</button>
    <button id="queue-project">加入待备份</button>
    ${!online()?`<small>${esc(archiveLabel())} 未就绪。连接硬盘后请重新检查，再预览和确认备份。</small><button id="check-disk">重新检查外置盘</button>`:""}
    ${canMove?`<button id="move-project" ${disabled}>预览移出本地副本</button>`:""}`:"";
  slot.innerHTML=`${backups}
    ${p.cleanable_items?.length?'<button id="clean-project" disabled>预览清理</button><small id="clean-hint">在下方勾选可清理项后可预览影响。</small>':""}
    <div id="git-actions"></div>`;
  gitActions(p);
  const mode=()=>$("#backup-mode").value;
  if(archiveEnabled()) {
    $("#backup-project").onclick=()=>previewBackups([backup(p,mode())]);
    $("#queue-project").onclick=()=>addToQueue(p,mode());
  }
  if($("#check-disk")) $("#check-disk").onclick=async()=>{
    try {await refresh(); if (state.project?.id===p.id) await openProject(p.id);}
    catch(error){notify(error.message);}
  };
  if(canMove) $("#move-project").onclick=()=>preview([{project:p,action:"archive/release",
    title:"归档后移出本地副本",params:{backup_id:cold.id}}],{
    title:"确认移出本地副本",note:`将重新核对归档 ${cold.dest_path}。原位置会保留 .archived_pointer.json 指针。${trashNote}`,
    confirmLabel:"确认移至回收站"});
  const clean=$("#clean-project");
  if(clean) {
    const selected=()=>Array.from(document.querySelectorAll('#detail input[name="item_ids"]:checked'),i=>Number(i.value));
    document.querySelectorAll('#detail input[name="item_ids"]').forEach(input=>input.onchange=()=>{
      const ids=selected();
      clean.disabled=!ids.length;
      $("#clean-hint").hidden=ids.length>0;
      const bar=$("#clean-bar");
      if(bar) bar.remove();
      if(ids.length) {
        const button=document.createElement("button");
        button.className="primary";
        button.textContent="预览清理 · "+bytes(p.cleanable_items.filter(i=>ids.includes(i.id)).reduce((n,i)=>n+i.bytes,0));
        button.onclick=()=>clean.click();
        const footer=document.createElement("div");
        footer.id="clean-bar";
        footer.textContent="已选择 "+ids.length+" 项";
        footer.append(button);
        $("#detail").append(footer);
      }
      clean.textContent=ids.length ? `预览清理（${ids.length} 项）` : "预览清理";
    });
    clean.onclick=()=>{
      const item_ids=selected();
      if(item_ids.length) preview([{project:p,action:"clean",title:"清理产物",params:{item_ids}}],
        {title:"清理预览",note:trashNote,confirmLabel:"确认移至回收站"});
    };
  }
}
function batch() {
  show("批量备份",`<div class="controls"><label for="batch-mode">统一备份模式</label>
    <select id="batch-mode">${options}</select></div>
    <p class="muted">选择项目后，请逐项核对预览内容。</p>
    <div id="batch-list">${state.projects.filter(p=>!p.protected).map(p=>`<label><input type="checkbox" name="batch" value="${Number(p.id)}">
      <span>${esc(p.name)}<br><small>${esc(p.path)}</small></span><small>${bytes(p.total_bytes)}</small></label>`).join("")}</div>`);
  button("取消",close);
  const selected=()=>Array.from(body.querySelectorAll("input:checked"),i=>Number(i.value));
  const next=button("预览备份",()=>{
    const ids=selected();
    previewBackups(state.projects.filter(p=>!p.protected && ids.includes(p.id)).map(p=>backup(p,$("#batch-mode").value)));
  },true);
  next.disabled=true;
  $("#batch-list").onchange=()=>{
    next.disabled=!selected().length;
    next.textContent=`预览备份（${selected().length} 个项目）`;
  };
}
function renderQueue() {
  const card=$("#queue-card");
  if(!card) return;
  const rows=queue();
  const valid=rows.filter(queuedProject);
  card.innerHTML=`<div class="row"><h2>待备份清单 <small>${rows.length}</small></h2>
    <button id="queue-preview" ${online()&&valid.length?"":"disabled"}>预览清单中的备份</button></div>
    <p class="muted">清单仅保存在当前浏览器。连接硬盘后请重新检查，确认预览后才会执行。</p>
    ${rows.map((r,index)=>`<div class="queued"><span>${esc(r.name)} · ${esc(modes[r.mode])}
      ${queuedProject(r)?"":"（项目已失效，请重新选择）"}<br><small>${esc(r.path)}</small></span>
      <button class="link" data-remove="${index}">移除</button></div>`).join("")}`;
  $("#queue-preview").onclick=()=>previewBackups(valid.map(r=>backup(queuedProject(r),r.mode)));
  card.querySelectorAll("[data-remove]").forEach(btn=>btn.onclick=()=>removeFromQueue(rows[Number(btn.dataset.remove)]));
}
function syncActions() {
  const slot=$("#sync-actions");
  slot.innerHTML=`<button id="reload">重新检查外置盘</button>
    <button id="batch" ${online()&&state.projects.some(p=>!p.protected)?"":"disabled"}>批量备份</button>`;
  $("#batch").onclick=batch;
  slot.closest("section").insertAdjacentHTML("beforebegin",'<section class="card" id="queue-card"></section>');
  renderQueue();
}
function liveJob(node) {
  if(!node.open || !["queued","running"].includes(node.dataset.status) || node.dataset.watching) return;
  node.dataset.watching="1";
  watchJob(node.dataset.job,job=>{
    if(!node.isConnected) return;
    node.querySelector("pre").textContent=readableLog(job.log_text) || "等待任务执行…";
    if(!["queued","running"].includes(job.status)) {
      const wrapper=document.createElement("div");
      wrapper.innerHTML=hub.jobRow(job);
      wrapper.firstElementChild.open=node.open;
      node.replaceWith(wrapper.firstElementChild);
    }
  }).catch(error=>{delete node.dataset.watching;notify(error.message);});
}
const gitOperations = {
  "git/init":["初始化 Git 并提交","请核实忽略规则、作者与首个版本的文件清单。本次操作仅在项目目录内创建仓库并提交。","确认初始化并提交"],
  "git/commit":["提交本地改动","请核对本次提交的文件清单和差异，尤其是未跟踪文件。此操作只创建本地提交。","确认本地提交"],
  "git/ignore":["生成 .gitignore","确认要写入的忽略规则。已由 Git 跟踪的文件仍会被跟踪。","确认写入规则"],
  "github/publish":["创建私有库并推送","将在 GitHub 创建私有仓库、设置 origin 并上传分支的提交历史。请核对目标账户、分支和文件。","确认建库并推送"],
  "github/link":["关联已有私有库","将在本地将 origin 指向所选 GitHub 私有库。关联后需另行确认推送。","确认关联"],
  "github/push":["推送至私有库","将向已关联的 GitHub 私有库上传本地提交及历史。请核对目标仓库和分支。","确认推送"],
};
function gitPreview(project,action,params={}) {
  const [title,note,confirmLabel]=gitOperations[action];
  const format = value=>typeof value==="string"?value:JSON.stringify(value,null,2);
  const describe=plan=>[
    plan.repo && "目标仓库　"+plan.repo,
    plan.branch && "分支　"+plan.branch,
    plan.head && "本地 HEAD　"+plan.head,
    plan.author && "作者　"+format(plan.author),
    (plan.message || params.message) && "提交说明　"+(plan.message||params.message),
    plan.gitignore && "\n.gitignore\n"+format(plan.gitignore),
    plan.diff && "\n变更预览\n"+format(plan.diff),
  ].filter(Boolean).join("\n");
  return preview([{project,action,params,title,describe}],{title:title+" · 预览",note,confirmLabel});
}
function commitForm(project,action) {
  const init=action==="git/init";
  show(gitOperations[action][0],`<p>${esc(project.name)} · ${esc(project.git_branch||"新仓库")}</p>
    <div class="git-form">
      <label>提交说明<textarea rows="3" id="commit-message" placeholder="简要说明这次改动">${init?"初始化项目":""}</textarea></label>
      <label>作者名（可选）<input type="text" id="author-name" placeholder="ProjHub Local" autocomplete="off"></label>
      <label>作者邮箱（可选）<input type="email" id="author-email" placeholder="projhub@localhost" autocomplete="off"></label>
      <small>留空优先使用项目已有 Git 身份，否则使用 ProjHub Local &lt;projhub@localhost&gt;。作者信息会写入 Git 历史。</small>
    </div>`);
  button("取消",close);
  button("预览提交",()=>{
    const message=$("#commit-message").value.trim();
    const author_name=$("#author-name").value.trim();
    const author_email=$("#author-email").value.trim();
    if(!message) return errorBox("请填写提交说明。");
    if(Boolean(author_name)!==Boolean(author_email)) return errorBox("请同时填写作者名和邮箱，或将两项都留空。");
    if(author_email && !$("#author-email").checkValidity()) return errorBox("请检查作者邮箱格式。");
    gitPreview(project,action,{message,author_name,author_email});
  },true);
  $("#commit-message").focus();
}
function repoForm(project,action) {
  const create=action==="github/publish";
  const login=state.overview.github?.login;
  const name=create && /^[a-z0-9_.-]+$/i.test(project.name) ? project.name : "";
  show(gitOperations[action][0],`<p>${esc(project.name)} · ${esc(project.git_branch||"未识别到分支")}</p>
    <div class="git-form">
      <label>${create?"新私有库名称":"已有私有库的所有者和名称"}
        <input id="repo-name" type="text" autocomplete="off" spellcheck="false" value="${esc(name)}"
          placeholder="${create?"my-project":"owner/my-project"}"></label>
      <small>${create?"只填写仓库名。将以当前令牌所属账户创建私有仓库。":"按 owner/repo 格式填写。请勿输入完整网址、令牌或 .git 后缀。"}</small>
      <small>${login?"上次验证的账户　"+esc(login):"可在“备份与同步”页测试 GitHub 连接。"}</small>
    </div>`);
  button("取消",close);
  button("预览关联"+(create?"与推送":""),()=>{
    const repo_name=$("#repo-name").value.trim();
    const parts=repo_name.split("/");
    if(parts.length!==(create?1:2) || parts.some(part=>!part || !/^[a-z0-9_.-]+$/i.test(part) ||
      [".",".."].includes(part)) || /\.git$/i.test(repo_name)) {
      return errorBox(create?"请填写仓库名，仅可使用字母、数字、点、连字符和下划线。":"请按 owner/repo 填写私有库名称。");
    }
    gitPreview(project,action,{repo_name});
  },true);
  $("#repo-name").focus();
}
function gitActions(project) {
  const slot=$("#git-actions");
  if(!slot || project.protected) return;
  const actions=["git/ignore",project.has_git?"git/commit":"git/init"];
  if(project.has_git && !project.git_remote_url) actions.push("github/publish","github/link");
  else if(project.github_repo_full_name && project.github_visibility!=="public") actions.push("github/push");
  const tip=project.github_visibility==="public" ? "已关联公开仓库，当前服务只支持私有库推送。"
    : project.has_git ? "GitHub 只支持私有库。提交或推送前可检查预览。" : "初始化本地仓库后可以关联 GitHub 私有库。";
  slot.innerHTML=`<h3>版本管理</h3><div class="row">${actions.map(action=>
    `<button data-git="${action}">${esc(gitOperations[action][0])}</button>`).join("")}</div>
    <small>${tip} <a href="/sync">备份与同步 →</a></small>`;
  slot.querySelectorAll("[data-git]").forEach(btn=>btn.onclick=()=>{
    const action=btn.dataset.git;
    if(["git/init","git/commit"].includes(action)) commitForm(project,action);
    else if(["github/publish","github/link"].includes(action)) repoForm(project,action);
    else gitPreview(project,action);
  });
}


document.addEventListener("toggle",e=>{
  if(e.target.matches?.("details[data-job]")) liveJob(e.target);
},true);
document.addEventListener("projhub:project",event=>projectActions(event.detail));
function pageActions(){
  if($("#sync-actions")) syncActions();
  if(state.batches) trashActions();
  const running=$('details[data-status="running"]');
  if (running) running.open=true;
}
document.addEventListener("projhub:page",pageActions);
if($("#page").children.length) pageActions();
if(state.project && $("#project-actions")) projectActions(state.project);
hub.preview=preview;
