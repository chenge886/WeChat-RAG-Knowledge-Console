const state = {
  token: localStorage.getItem("token") || "",
  user: null,
  quota: null,
  conversationId: null,
  activeTask: null,
  taskTimer: null,
  knowledgeBases: [],
  conversations: [],
  loadingCount: 0,
  documents: [],
  lastDocumentSyncAt: 0,
  evalDatasets: [],
  evalQuestions: [],
  evalRuns: [],
  activeEvalDatasetId: null,
  activeEvalRunId: null,
  editingEvalQuestionId: null,
  evalSelectedSourceIds: [],
  evalTimer: null,
};

const $ = (id) => document.getElementById(id);
const API_BASE = location.protocol === "file:" || location.port && location.port !== "8000"
  ? "http://127.0.0.1:8000"
  : "";

async function api(path, options = {}) {
  const headers = options.headers || {};
  if (!(options.body instanceof FormData)) headers["Content-Type"] = "application/json";
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  const res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  if (!res.ok) {
    let msg = "请求失败";
    try { msg = (await res.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return res.json();
}

function setLoading(active, label = "处理中") {
  state.loadingCount = Math.max(0, state.loadingCount + (active ? 1 : -1));
  document.body.classList.toggle("is-loading", state.loadingCount > 0);
  document.body.dataset.loadingText = label;
}

async function withLoading(label, fn) {
  setLoading(true, label);
  try {
    return await fn();
  } finally {
    setLoading(false);
  }
}

function formatDateTime(value) {
  if (!value) return "";
  return String(value).replace("T", " ").replace(/\+\d{2}:\d{2}$/, "").slice(0, 19);
}

function taskPageRange(task) {
  const payload = task.payload || {};
  const start = Number(payload.start_page ?? 0);
  const end = Number(payload.end_page ?? 0);
  const max = Number(payload.max_articles ?? 0);
  const pageText = Number.isFinite(start) && Number.isFinite(end) ? `页码 ${start} - ${end}` : "页码未记录";
  return `${pageText}${max ? ` · 最多 ${max} 篇` : ""}`;
}

function show(view) {
  $("loginView").classList.toggle("hidden", view !== "login");
  $("mainView").classList.toggle("hidden", view !== "main");
}

function renderChatEmpty() {
  const messages = $("messages");
  if (!messages || messages.children.length) return;
  messages.innerHTML = `<div class="chat-empty"><div class="empty-icon">问</div><strong>暂无会话</strong><span>输入你的问题开始提问吧</span></div>`;
}

function clearChatEmpty() {
  $("messages").querySelector(".chat-empty")?.remove();
}

function switchTab(tab) {
  document.querySelectorAll(".nav-btn").forEach(btn => btn.classList.toggle("active", btn.dataset.tab === tab));
  document.querySelectorAll(".tab").forEach(el => el.classList.toggle("active", el.id === `tab-${tab}`));
  if (tab === "history") loadConversations();
  if (tab === "kb") {
    loadKnowledgeBases();
    loadDocuments();
  }
  if (tab === "crawl") loadTasks();
  if (tab === "users") {
    loadKnowledgeBases();
    loadUsers();
  }
  if (tab === "tokens") loadTokenUsage();
  if (tab === "eval") loadEvalDashboard();
  if (tab === "settings") loadSettings();
  if (tab === "monitor") loadStatus();
}

function renderUser() {
  const role = state.user?.role || "";
  const used = Number(state.quota?.used_today || 0);
  const limit = Number(state.quota?.daily_limit || 0);
  const percent = limit > 0 ? Math.min(100, Math.round(used / limit * 100)) : 0;
  const warn = percent >= 80 ? " warn" : "";
  $("userBadge").innerHTML = `
    <div class="user-name">${escapeHtml(state.user.username)}</div>
    <div class="user-role">${escapeHtml(role)}</div>
    <div class="quota-meter${warn}">
      <div class="quota-meter-bar" style="width:${percent}%"></div>
    </div>
    <div class="quota-text">${used}/${limit} Token</div>
  `;
  document.querySelectorAll(".admin-only").forEach(el => el.classList.toggle("hidden", role !== "admin"));
}

async function bootstrap() {
  if (!state.token) return show("login");
  try {
    const data = await api("/api/me");
    state.user = data.user;
    state.quota = data.quota;
    renderUser();
    await loadKnowledgeBases();
    show("main");
    switchTab("chat");
    renderChatEmpty();
  } catch {
    localStorage.removeItem("token");
    state.token = "";
    show("login");
  }
}

$("loginForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("loginError").textContent = "";
  try {
    const data = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username: $("loginUsername").value, password: $("loginPassword").value }),
    });
    state.token = data.token;
    state.user = data.user;
    state.quota = data.quota;
    localStorage.setItem("token", state.token);
    renderUser();
    await loadKnowledgeBases();
    show("main");
    switchTab("chat");
    renderChatEmpty();
  } catch (err) {
    $("loginError").textContent = err.message;
  }
});

$("logoutBtn").addEventListener("click", () => {
  localStorage.removeItem("token");
  state.token = "";
  state.user = null;
  show("login");
});

document.querySelectorAll(".nav-btn").forEach(btn => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

$("sidebarToggle").addEventListener("click", () => {
  $("mainView").classList.toggle("sidebar-collapsed");
});

$("newChatBtn").addEventListener("click", () => {
  state.conversationId = null;
  $("messages").innerHTML = "";
  renderChatEmpty();
});

$("questionInput").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    $("chatForm").requestSubmit();
  }
});

$("questionInput").addEventListener("input", () => {
  const el = $("questionInput");
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
});

async function loadKnowledgeBases(options = {}) {
  const request = () => api("/api/knowledge-bases");
  state.knowledgeBases = await (options.silent ? request() : withLoading("加载知识库", request));
  renderKnowledgeBaseSelectors();
  renderKnowledgeBaseList();
}

function renderKnowledgeBaseSelectors() {
  const options = state.knowledgeBases.map(kb => `<option value="${kb.id}">${escapeHtml(kb.name)}</option>`).join("");
  ["chatKnowledgeBase", "docKnowledgeBase", "crawlKnowledgeBase"].forEach(id => {
    const el = $(id);
    if (!el) return;
    const current = el.value;
    el.innerHTML = options;
    if (current && state.knowledgeBases.some(kb => String(kb.id) === String(current))) el.value = current;
  });
}

function renderKnowledgeBaseList() {
  const list = $("kbList");
  if (!list) return;
  list.innerHTML = state.knowledgeBases.map(kb => `
    <div class="card compact">
      <h3>${escapeHtml(kb.name)}</h3>
      <div class="meta">文档 ${kb.document_count || 0} · ${escapeHtml(kb.path_name)}</div>
      <p>${escapeHtml(kb.description || "")}</p>
    </div>
  `).join("") || "<p>暂无知识库。</p>";
}

function addMessage(role, content, sources = [], usage = null) {
  const div = document.createElement("div");
  clearChatEmpty();
  div.className = `message ${role}`;
  const label = role === "user" ? "我" : "系统";
  const body = role === "assistant" ? renderMarkdown(content) : escapeHtml(content).replace(/\n/g, "<br>");
  div.innerHTML = `<div class="message-label">${label}</div><div class="message-body">${body}</div>`;
  if (usage) {
    const usageText = usage.billable
      ? `本次消耗：${usage.total_tokens} Token（prompt ${usage.prompt_tokens} / completion ${usage.completion_tokens} / embedding ${usage.embedding_tokens}）`
      : (usage.note || "本次未调用远程模型，不计入 Token 额度");
    div.innerHTML += `<div class="meta usage-line">${escapeHtml(usageText)}</div>`;
  }
  if (sources.length) div.innerHTML += renderSources(sources);
  $("messages").appendChild(div);
  $("messages").scrollTop = $("messages").scrollHeight;
}

function renderSources(sources) {
  const items = sources.map(source => {
    const meta = [source.knowledge_base_name || source.account_name, source.date].filter(Boolean).map(escapeHtml).join(" | ");
    const link = source.url ? `<a class="source-link" href="${escapeAttr(source.url)}" title="${escapeAttr(source.url)}" target="_blank" rel="noopener">查看原文</a>` : "";
    return `
      <li class="source-item">
        <div class="source-title">来源：《${escapeHtml(source.title || "未命名文章")}》</div>
        <div class="source-meta">${meta || "未标注来源"} ${link}</div>
        ${source.excerpt ? `<p>${escapeHtml(cleanExcerpt(source.excerpt))}</p>` : ""}
      </li>
    `;
  }).join("");
  return `
    <details class="sources-panel">
      <summary>引用来源 ${sources.length}</summary>
      <ol class="sources-list">${items}</ol>
    </details>
  `;
}

function showThinking() {
  const div = document.createElement("div");
  div.className = "thinking";
  const steps = ["检索知识库", "整理上下文", "调用模型生成回答"];
  let index = 0;
  div.innerHTML = `<span class="spinner"></span><span>${steps[index]}...</span>`;
  $("messages").appendChild(div);
  $("messages").scrollTop = $("messages").scrollHeight;
  const timer = setInterval(() => {
    index = Math.min(index + 1, steps.length - 1);
    div.querySelector("span:last-child").textContent = `${steps[index]}...`;
  }, 1400);
  return () => {
    clearInterval(timer);
    div.remove();
  };
}

$("chatForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = $("questionInput").value.trim();
  if (!question) return;
  $("questionInput").value = "";
  addMessage("user", question);
  const stopThinking = showThinking();
  const sendButton = event.submitter || $("chatForm").querySelector("button[type='submit']");
  sendButton.disabled = true;
  sendButton.textContent = "发送中";
  try {
    const data = await api("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        question,
        conversation_id: state.conversationId,
        knowledge_base_id: Number($("chatKnowledgeBase").value),
      }),
    });
    state.conversationId = data.conversation_id;
    state.quota = data.quota;
    renderUser();
    stopThinking();
    addMessage("assistant", data.answer, data.sources, data.token_usage);
  } catch (err) {
    stopThinking();
    addMessage("assistant", `请求失败：${err.message}`);
  } finally {
    sendButton.disabled = false;
    sendButton.textContent = "发送";
  }
});

async function loadConversations() {
  const isAdmin = state.user?.role === "admin";
  state.conversations = await withLoading("加载会话", () => api(isAdmin ? "/api/admin/conversations" : "/api/conversations"));
  renderConversations();
}

function renderConversations() {
  const isAdmin = state.user?.role === "admin";
  const keyword = ($("conversationSearch")?.value || "").trim().toLowerCase();
  const rows = state.conversations.filter(row => {
    const text = [row.title, row.username, row.knowledge_base_name, row.updated_at].filter(Boolean).join(" ").toLowerCase();
    return !keyword || text.includes(keyword);
  });
  $("conversationList").innerHTML = rows.map(row => `
    <div class="conversation-card list-item">
      <button class="conversation-open" onclick="openConversation('${row.id}', ${Number(row.knowledge_base_id || 0)})">
        <strong>${escapeHtml(row.title)}</strong>
        <span class="meta">${isAdmin ? `${escapeHtml(row.username)} · ` : ""}${escapeHtml(row.knowledge_base_name || "未绑定知识库")} · ${escapeHtml(row.updated_at || "")}</span>
      </button>
      <button class="ghost icon-danger conversation-delete" title="删除会话" onclick="deleteConversation(event, '${row.id}')">删除</button>
    </div>
  `).join("") || `<div class="empty-state"><div class="empty-icon">问</div><strong>暂无会话记录</strong><span>快去提问吧</span></div>`;
}

$("conversationSearch").addEventListener("input", renderConversations);

window.openConversation = async (id, knowledgeBaseId = 0) => {
  state.conversationId = state.user?.role === "admin" ? null : id;
  if (knowledgeBaseId && $("chatKnowledgeBase")) $("chatKnowledgeBase").value = String(knowledgeBaseId);
  const rows = await api(`/api/conversations/${id}/messages`);
  $("messages").innerHTML = "";
  rows.forEach(row => addMessage(row.role, row.content, row.sources || [], row.token_usage ? { total_tokens: row.token_usage, prompt_tokens: "-", completion_tokens: "-", embedding_tokens: "-" } : null));
  renderChatEmpty();
  switchTab("chat");
};

window.deleteConversation = async (event, id) => {
  event.stopPropagation();
  if (!confirm("确认删除该会话？")) return;
  await withLoading("删除会话", () => api(`/api/conversations/${id}`, { method: "DELETE" }));
  if (state.conversationId === id) {
    state.conversationId = null;
    $("messages").innerHTML = "";
  }
  loadConversations();
};

async function loadDocuments(options = {}) {
  if (!options.skipKnowledgeBases) {
    await loadKnowledgeBases({ silent: options.silent });
  }
  const request = () => api("/api/documents");
  state.documents = await (options.silent ? request() : withLoading("加载文档", request));
  state.lastDocumentSyncAt = Date.now();
  renderDocuments();
}

function renderDocuments() {
  const keyword = ($("documentSearch")?.value || "").trim().toLowerCase();
  const rows = state.documents.filter(doc => {
    const text = [doc.title, doc.knowledge_base_name, doc.account_name, doc.publish_date].filter(Boolean).join(" ").toLowerCase();
    return !keyword || text.includes(keyword);
  });
  $("documentList").innerHTML = rows.map(doc => `
    <div class="card">
      <h3>${escapeHtml(doc.title)}</h3>
      <div class="meta">${escapeHtml(doc.knowledge_base_name || "")} · ${escapeHtml(doc.account_name || "未标注公众号")} · ${escapeHtml(doc.publish_date || "无日期")}</div>
      <div class="card-actions">
        ${doc.source_url ? `<a class="ghost-link" href="${escapeAttr(doc.source_url)}" target="_blank" rel="noopener">查看原文</a>` : ""}
        <button class="danger-btn slim" onclick="deleteDocument('${doc.id}')">删除</button>
      </div>
    </div>
  `).join("") || `<div class="empty-state"><div class="empty-icon">文</div><strong>暂无文档</strong><span>上传 Markdown 或触发爬取后会显示在这里</span></div>`;
}

$("documentSearch").addEventListener("input", renderDocuments);

$("uploadForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = $("docFile").files[0];
  if (!file) return alert("请选择 Markdown 文件");
  const form = new FormData();
  form.append("file", file);
  form.append("account_name", $("docAccount").value);
  form.append("knowledge_base_id", $("docKnowledgeBase").value);
  await withLoading("上传文档", () => api("/api/admin/documents/upload", { method: "POST", body: form, headers: {} }));
  $("docFile").value = "";
  loadDocuments();
});

$("importLocalBtn").addEventListener("click", async () => {
  await withLoading("导入文档", () => api("/api/admin/documents/import-local", {
    method: "POST",
    body: JSON.stringify({ knowledge_base_id: Number($("docKnowledgeBase").value) }),
  }));
  loadDocuments();
});

$("createKbForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  await withLoading("创建知识库", () => api("/api/admin/knowledge-bases", {
    method: "POST",
    body: JSON.stringify({
      name: $("newKbName").value,
      description: $("newKbDesc").value,
    }),
  }));
  $("newKbName").value = "";
  $("newKbDesc").value = "";
  await loadKnowledgeBases();
});

window.deleteDocument = async (id) => {
  if (!confirm("确认删除该文档？")) return;
  await withLoading("删除文档", () => api(`/api/admin/documents/${id}`, { method: "DELETE" }));
  loadDocuments();
};

$("crawlForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = {
    account_name: $("crawlAccount").value,
    start_page: Number($("crawlStart").value),
    end_page: Number($("crawlEnd").value),
    max_articles: Number($("crawlMax").value),
    token: $("crawlToken").value,
    cookie: $("crawlCookie").value,
    appmsg_token: $("crawlAppmsg").value,
    knowledge_base_id: Number($("crawlKnowledgeBase").value),
  };
  const data = await withLoading("创建任务", () => api("/api/admin/crawl-tasks", { method: "POST", body: JSON.stringify(payload) }));
  state.activeTask = data.task_id;
  loadTasks();
  pollTaskEvents();
});

async function loadTasks() {
  const rows = await api("/api/admin/tasks");
  $("taskList").innerHTML = rows.map(task => `
    <div class="list-item">
      <button class="ghost wide" onclick="selectTask('${task.id}')">
        <strong>${escapeHtml(task.payload.account_name || "未命名任务")}</strong><br>
        <span class="meta">${escapeHtml(task.status)} · ${task.progress}% · ${formatDateTime(task.created_at)}</span><br>
        <span class="meta">${taskPageRange(task)}</span>
      </button>
      ${["queued", "running"].includes(task.status) ? `<button class="danger-btn" onclick="cancelTask('${task.id}')">取消</button>` : ""}
    </div>
  `).join("") || "<p>暂无任务。</p>";
}

window.selectTask = (id) => {
  state.activeTask = id;
  pollTaskEvents();
};

window.cancelTask = async (id) => {
  if (!confirm("确认取消该任务？正在处理的当前文章可能会完成，后续文章会停止。")) return;
  await withLoading("取消任务", () => api(`/api/admin/tasks/${id}/cancel`, { method: "POST", body: "{}" }));
  state.activeTask = id;
  pollTaskEvents();
};

async function pollTaskEvents() {
  if (!state.activeTask) return;
  if (state.taskTimer) clearInterval(state.taskTimer);
  async function load() {
    const eventBox = $("taskEvents");
    const shouldStickToBottom = eventBox.scrollHeight - eventBox.scrollTop - eventBox.clientHeight < 24;
    const rows = await api(`/api/admin/tasks/${state.activeTask}/events`);
    eventBox.innerHTML = rows.map(row => `<div class="event-line"><span class="event-time">[${formatDateTime(row.time)}]</span> ${escapeHtml(row.message)}</div>`).join("");
    if (shouldStickToBottom) {
      eventBox.scrollTop = eventBox.scrollHeight;
    }
    loadTasks();
    const hasFinished = rows.some(row => /任务(完成|失败|取消)|采集完成|入库完成/.test(row.message || ""));
    const shouldSyncDocuments = hasFinished || Date.now() - state.lastDocumentSyncAt > 15000;
    if (shouldSyncDocuments) {
      loadDocuments({ silent: true, skipKnowledgeBases: true });
    }
  }
  await load();
  state.taskTimer = setInterval(load, 2000);
}

async function loadUsers() {
  if (!state.knowledgeBases.length) await loadKnowledgeBases();
  const rows = await withLoading("加载用户", () => api("/api/admin/users"));
  $("userList").innerHTML = `<table class="user-table"><thead><tr><th>用户</th><th>角色</th><th>状态</th><th>知识库权限</th><th>今日用量</th><th>每日额度</th><th>总消耗</th><th>操作</th></tr></thead><tbody>
    ${rows.map(u => `<tr>
      <td class="cell-user" title="${escapeAttr(u.username)}">${escapeHtml(u.username)}</td>
      <td><select data-user-field="${u.id}" id="role-${u.id}"><option ${u.role === "user" ? "selected" : ""}>user</option><option ${u.role === "admin" ? "selected" : ""}>admin</option></select></td>
      <td><select data-user-field="${u.id}" id="status-${u.id}"><option value="active" ${u.status === "active" ? "selected" : ""}>active</option><option value="disabled" ${u.status === "disabled" ? "selected" : ""}>disabled</option></select></td>
      <td><div class="check-list">${renderKbChecks(u)}</div></td>
      <td>${u.used_today}</td>
      <td><input data-user-field="${u.id}" id="quota-${u.id}" type="number" value="${u.daily_token_limit}" min="0"></td>
      <td>${u.total_tokens}</td>
      <td class="action-cell"><button id="save-${u.id}" class="save-user-btn" onclick="saveUser(${u.id})" disabled>保存</button><button class="danger-btn slim" onclick="deleteUser(${u.id}, '${escapeAttr(u.username)}')">删除</button></td>
    </tr>`).join("")}
  </tbody></table>`;
  document.querySelectorAll("[data-user-field]").forEach(el => {
    el.addEventListener("change", () => markUserDirty(el.dataset.userField));
    el.addEventListener("input", () => markUserDirty(el.dataset.userField));
  });
  document.querySelectorAll(".check-list input").forEach(el => {
    const match = el.name.match(/^kb-(\d+)$/);
    if (match) el.addEventListener("change", () => markUserDirty(match[1]));
  });
}

$("createUserForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("createUserError").textContent = "";
  const username = $("newUsername").value.trim();
  const password = $("newPassword").value.trim();
  if (!username || !password) {
    $("createUserError").textContent = "用户名和密码不能为空";
    return;
  }
  await withLoading("创建用户", () => api("/api/admin/users", {
    method: "POST",
    body: JSON.stringify({
      username,
      password,
      role: $("newRole").value,
      daily_token_limit: Number($("newQuota").value),
    }),
  }));
  $("newUsername").value = "";
  $("newPassword").value = "";
  loadUsers();
});

function markUserDirty(id) {
  const btn = $(`save-${id}`);
  if (!btn) return;
  btn.disabled = false;
  btn.classList.add("dirty");
}

window.saveUser = async (id) => {
  await withLoading("保存用户", () => api(`/api/admin/users/${id}`, {
    method: "PATCH",
    body: JSON.stringify({
      role: $(`role-${id}`).value,
      status: $(`status-${id}`).value,
      daily_token_limit: Number($(`quota-${id}`).value),
    }),
  }));
  const ids = Array.from(document.querySelectorAll(`input[name="kb-${id}"]:checked`)).map(input => Number(input.value));
  await withLoading("保存权限", () => api(`/api/admin/users/${id}/knowledge-bases`, {
    method: "PUT",
    body: JSON.stringify({ knowledge_base_ids: ids }),
  }));
  loadUsers();
};

window.deleteUser = async (id, username) => {
  if (Number(id) === Number(state.user?.id)) {
    alert("不能删除当前登录账号");
    return;
  }
  if (!confirm(`确认删除用户 ${username}？该用户的会话和 Token 日志也会删除。`)) return;
  await withLoading("删除用户", () => api(`/api/admin/users/${id}`, { method: "DELETE" }));
  loadUsers();
};

async function loadTokenUsage() {
  const data = await withLoading("加载 Token", () => api("/api/admin/token-usage"));
  $("tokenSummary").innerHTML = `
    <div class="metric">总消耗<strong>${data.total_tokens}</strong></div>
    <div class="metric">请求明细<strong>${data.logs.length}</strong></div>
  `;
  $("dailyUsage").innerHTML = data.daily.map(row => `<div class="list-item"><strong>${row.usage_date}</strong><br><span class="meta">${row.total_tokens} Token · ${row.request_count} 次请求</span></div>`).join("") || "<p>暂无数据。</p>";
  $("userUsage").innerHTML = data.by_user.map(row => `<div class="list-item"><strong>${escapeHtml(row.username)}</strong><br><span class="meta">${row.total_tokens} Token</span></div>`).join("");
  $("tokenLogs").innerHTML = `<table><thead><tr><th>时间</th><th>用户</th><th>模型</th><th>RAG</th><th>Prompt</th><th>Completion</th><th>Embedding</th><th>Total</th><th>拦截</th></tr></thead><tbody>
    ${data.logs.map(l => `<tr><td>${l.created_at}</td><td>${escapeHtml(l.username)}</td><td>${escapeHtml(l.provider)}/${escapeHtml(l.model)}</td><td>${l.rag_mode}</td><td>${l.prompt_tokens}</td><td>${l.completion_tokens}</td><td>${l.embedding_tokens}</td><td>${l.total_tokens}</td><td>${escapeHtml(l.blocked_reason || "")}</td></tr>`).join("")}
  </tbody></table>`;
}

async function loadEvalDashboard() {
  if (!state.knowledgeBases.length) await loadKnowledgeBases();
  if (!state.documents.length) await loadDocuments({ silent: true, skipKnowledgeBases: true });
  renderEvalKbOptions();
  await Promise.all([loadEvalDatasets(), loadEvalRuns()]);
  if (state.activeEvalDatasetId) {
    await loadEvalQuestions(state.activeEvalDatasetId);
  }
}

function renderEvalKbOptions() {
  const select = $("evalKnowledgeBase");
  if (!select) return;
  const current = select.value;
  select.innerHTML = state.knowledgeBases.map(kb => `<option value="${kb.id}">${escapeHtml(kb.name)}</option>`).join("");
  if (current && state.knowledgeBases.some(kb => String(kb.id) === current)) select.value = current;
  renderEvalSourceDocs();
}

async function loadEvalDatasets() {
  state.evalDatasets = await withLoading("加载评测集", () => api("/api/admin/eval/datasets"));
  if (!state.activeEvalDatasetId && state.evalDatasets.length) {
    state.activeEvalDatasetId = state.evalDatasets[0].id;
  }
  renderEvalDatasets();
}

function renderEvalDatasets() {
  $("evalDatasetList").innerHTML = state.evalDatasets.map(ds => `
    <div class="list-item eval-dataset ${Number(state.activeEvalDatasetId) === Number(ds.id) ? "active" : ""}">
      <button class="ghost wide" onclick="selectEvalDataset(${ds.id})">
        <strong>${escapeHtml(ds.name)}</strong><br>
        <span class="meta">${escapeHtml(ds.knowledge_base_name || "")} · ${ds.question_count || 0} 题 · ${formatDateTime(ds.created_at)}</span>
      </button>
    </div>
  `).join("") || `<div class="empty-state"><div class="empty-icon">评</div><strong>暂无测试集</strong><span>先创建一个公众号问答评测集</span></div>`;
}

window.selectEvalDataset = async (id) => {
  state.activeEvalDatasetId = id;
  const dataset = state.evalDatasets.find(ds => Number(ds.id) === Number(id));
  if (dataset && $("evalKnowledgeBase")) $("evalKnowledgeBase").value = String(dataset.knowledge_base_id);
  renderEvalDatasets();
  renderEvalSourceDocs();
  await loadEvalQuestions(id);
};

async function loadEvalQuestions(datasetId) {
  state.evalQuestions = await withLoading("加载问题集", () => api(`/api/admin/eval/datasets/${datasetId}/questions`));
  renderEvalQuestions();
}

function renderEvalSourceDocs() {
  const list = $("evalSourceDocList");
  if (!list) return;
  const dataset = state.evalDatasets.find(ds => Number(ds.id) === Number(state.activeEvalDatasetId));
  const kbId = dataset?.knowledge_base_id || Number($("evalKnowledgeBase")?.value || 0);
  const keyword = ($("evalSourceSearch")?.value || "").trim().toLowerCase();
  const docs = state.documents.filter(doc => !kbId || Number(doc.knowledge_base_id) === Number(kbId));
  const selected = new Set(state.evalSelectedSourceIds.map(String));
  const rows = docs.filter(doc => {
    const text = [doc.title, doc.account_name, doc.publish_date].filter(Boolean).join(" ").toLowerCase();
    return !keyword || text.includes(keyword);
  });
  list.innerHTML = rows.map(doc => `
    <label class="source-option" title="${escapeAttr(doc.title)}">
      <input type="checkbox" value="${escapeAttr(doc.id)}" ${selected.has(String(doc.id)) ? "checked" : ""}>
      <span>${escapeHtml(doc.title)}</span>
      <small>${escapeHtml(doc.publish_date || doc.account_name || "")}</small>
    </label>
  `).join("") || `<div class="meta">没有匹配的来源文档</div>`;
}

function renderEvalQuestions() {
  const count = state.evalQuestions.length;
  if ($("evalQuestionCount")) $("evalQuestionCount").textContent = `${count} 题`;
  $("evalQuestionList").innerHTML = state.evalQuestions.map(q => `
    <div class="list-item eval-question ${Number(state.editingEvalQuestionId) === Number(q.id) ? "active" : ""}">
      <button class="eval-question-open" type="button" onclick="editEvalQuestion(${q.id})">
        <strong>${escapeHtml(q.question)}</strong>
        <div class="meta">${escapeHtml(q.question_type)} · 来源 ${q.source_doc_ids.length} 篇</div>
        <p>${escapeHtml(q.reference_answer || "未填写参考答案")}</p>
      </button>
      <div class="eval-question-actions">
        <button class="ghost slim" onclick="editEvalQuestion(${q.id})">修改</button>
        <button class="danger-btn slim" onclick="deleteEvalQuestion(${q.id})">删除</button>
      </div>
    </div>
  `).join("") || `<div class="empty-state"><div class="empty-icon">题</div><strong>暂无问题</strong><span>可以自动生成候选，再人工修正</span></div>`;
}

function getSelectedEvalSourceIds() {
  return Array.from(new Set(state.evalSelectedSourceIds.map(String)));
}

function setSelectedEvalSourceIds(ids = []) {
  state.evalSelectedSourceIds = Array.from(new Set(ids.map(String).filter(Boolean)));
  const selected = new Set(state.evalSelectedSourceIds);
  document.querySelectorAll("#evalSourceDocList input").forEach(input => {
    input.checked = selected.has(String(input.value));
  });
}

function resetEvalQuestionForm() {
  state.editingEvalQuestionId = null;
  $("evalQuestionText").value = "";
  $("evalReferenceAnswer").value = "";
  $("evalQuestionType").value = "fact";
  $("evalSourceSearch").value = "";
  state.evalSelectedSourceIds = [];
  renderEvalSourceDocs();
  $("evalQuestionSubmitBtn").textContent = "添加问题";
  $("cancelEvalEditBtn").classList.add("hidden");
  renderEvalQuestions();
}

$("evalDatasetForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = $("evalDatasetName").value.trim();
  if (!name) return alert("请填写测试集名称");
  const ds = await withLoading("创建测试集", () => api("/api/admin/eval/datasets", {
    method: "POST",
    body: JSON.stringify({
      name,
      knowledge_base_id: Number($("evalKnowledgeBase").value),
      description: $("evalDatasetDesc").value,
    }),
  }));
  $("evalDatasetName").value = "";
  $("evalDatasetDesc").value = "";
  state.activeEvalDatasetId = ds.id;
  await loadEvalDatasets();
  await loadEvalQuestions(ds.id);
});

$("evalKnowledgeBase").addEventListener("change", renderEvalSourceDocs);
$("evalSourceSearch").addEventListener("input", renderEvalSourceDocs);
$("evalSourceDocList").addEventListener("change", (event) => {
  if (event.target.tagName !== "INPUT") return;
  const value = String(event.target.value);
  const selected = new Set(state.evalSelectedSourceIds.map(String));
  if (event.target.checked) selected.add(value);
  else selected.delete(value);
  state.evalSelectedSourceIds = Array.from(selected);
});

$("generateEvalQuestionsBtn").addEventListener("click", async () => {
  if (!state.activeEvalDatasetId) return alert("请先选择测试集");
  const result = await withLoading("生成候选问题", () => api(`/api/admin/eval/datasets/${state.activeEvalDatasetId}/generate-candidates`, {
    method: "POST",
    body: JSON.stringify({ limit: 10 }),
  }));
  await loadEvalQuestions(state.activeEvalDatasetId);
  await loadEvalDatasets();
  alert(`已生成 ${result.created} 个候选问题，生成方式：${result.generator === "llm" ? "AI 结构化生成" : "规则兜底生成"}${result.note ? `\n${result.note}` : ""}`);
});

$("evalQuestionForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!state.activeEvalDatasetId) return alert("请先选择测试集");
  const question = $("evalQuestionText").value.trim();
  if (!question) return alert("请填写问题");
  const payload = {
    question,
    reference_answer: $("evalReferenceAnswer").value,
    question_type: $("evalQuestionType").value,
    source_doc_ids: getSelectedEvalSourceIds(),
  };
  if (state.editingEvalQuestionId) {
    await withLoading("保存问题", () => api(`/api/admin/eval/questions/${state.editingEvalQuestionId}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }));
  } else {
    await withLoading("添加问题", () => api("/api/admin/eval/questions", {
      method: "POST",
      body: JSON.stringify({ dataset_id: Number(state.activeEvalDatasetId), ...payload }),
    }));
  }
  resetEvalQuestionForm();
  await loadEvalQuestions(state.activeEvalDatasetId);
  await loadEvalDatasets();
});

$("cancelEvalEditBtn").addEventListener("click", resetEvalQuestionForm);

window.editEvalQuestion = (id) => {
  const q = state.evalQuestions.find(item => Number(item.id) === Number(id));
  if (!q) return;
  state.editingEvalQuestionId = id;
  $("evalQuestionText").value = q.question;
  $("evalReferenceAnswer").value = q.reference_answer || "";
  $("evalQuestionType").value = q.question_type || "fact";
  $("evalSourceSearch").value = "";
  renderEvalSourceDocs();
  setSelectedEvalSourceIds(q.source_doc_ids || []);
  $("evalQuestionSubmitBtn").textContent = "保存修改";
  $("cancelEvalEditBtn").classList.remove("hidden");
  renderEvalQuestions();
  $("evalQuestionText").focus();
};

window.deleteEvalQuestion = async (id) => {
  if (!confirm("确认删除该评测问题？")) return;
  await withLoading("删除问题", () => api(`/api/admin/eval/questions/${id}`, { method: "DELETE" }));
  await loadEvalQuestions(state.activeEvalDatasetId);
  await loadEvalDatasets();
};

$("runEvalBtn").addEventListener("click", async () => {
  if (!state.activeEvalDatasetId) return alert("请先选择测试集");
  const modes = Array.from(document.querySelectorAll('input[name="evalMode"]:checked')).map(input => input.value);
  if (!modes.length) return alert("请至少选择一个评测模式");
  const run = await withLoading("运行评测", () => api("/api/admin/eval/runs", {
    method: "POST",
    body: JSON.stringify({
      dataset_id: Number(state.activeEvalDatasetId),
      modes,
      top_k: 5,
      judge_sample_rate: 1,
    }),
  }));
  state.activeEvalRunId = run.id;
  await loadEvalRuns();
  renderEvalReport(run);
});

async function loadEvalRuns() {
  state.evalRuns = await withLoading("加载评测任务", () => api("/api/admin/eval/runs"));
  if (!state.activeEvalRunId && state.evalRuns.length) state.activeEvalRunId = state.evalRuns[0].id;
  renderEvalRuns();
  const active = state.evalRuns.find(run => run.id === state.activeEvalRunId);
  if (active) renderEvalReport(active);
  scheduleEvalRefresh();
}

function renderEvalRuns() {
  $("evalRunList").innerHTML = state.evalRuns.map(run => `
    <div class="list-item eval-run ${state.activeEvalRunId === run.id ? "active" : ""}">
      <button class="ghost wide" onclick="selectEvalRun('${run.id}')">
        <strong>${escapeHtml(run.dataset_name || run.id)}</strong><br>
        <span class="meta">${escapeHtml(run.status)} · ${evalProgressText(run)} · ${escapeHtml((run.modes || []).join("/"))} · ${judgeRateText(run)} · ${formatDateTime(run.created_at)}</span>
        ${["queued", "running"].includes(run.status) ? `<span class="eval-progress"><span style="width:${evalProgressPercent(run)}%"></span></span>` : ""}
      </button>
    </div>
  `).join("") || `<div class="empty-state"><div class="empty-icon">跑</div><strong>暂无评测任务</strong><span>选择测试集和模式后启动评测</span></div>`;
}

window.selectEvalRun = async (id) => {
  state.activeEvalRunId = id;
  renderEvalRuns();
  const run = await withLoading("加载报告", () => api(`/api/admin/eval/runs/${id}`));
  renderEvalReport(run);
};

function renderEvalReport(run) {
  const summary = run.summary || {};
  const modes = summary.modes || {};
  const questionTypes = summary.question_types || {};
  const rerank = summary.rerank || {};
  const rows = Object.entries(modes).map(([mode, data]) => `
    <tr>
      <td>${escapeHtml(mode)}</td>
      <td>${percent(data.hit_at_k)}</td>
      <td>${percent(data.recall_at_k)}</td>
      <td>${Number(data.mrr || 0).toFixed(3)}</td>
      <td>${percent(data.source_precision_at_k)}</td>
      <td>${Number(data.avg_rerank_score || 0).toFixed(1)}</td>
      <td>${score10(data.overall_score)}</td>
      <td>${Number(data.judge_count || 0)}</td>
      <td>${Number(data.retrieval_failure_count || 0)}</td>
      <td>${Number(data.generation_failure_count || 0)}</td>
      <td>${Math.round(data.avg_latency_ms || 0)}ms</td>
      <td>${data.fallback_count || 0}</td>
    </tr>
  `).join("");
  const typeRows = Object.entries(questionTypes).map(([type, data]) => `
    <tr>
      <td>${questionTypeLabel(type)}</td>
      <td>${Number(data.count || 0)}</td>
      <td>${percent(data.hit_at_k)}</td>
      <td>${percent(data.recall_at_k)}</td>
      <td>${Number(data.mrr || 0).toFixed(3)}</td>
      <td>${score10(data.overall_score)}</td>
      <td>${Number(data.judge_count || 0)}</td>
      <td>${Number(data.retrieval_failure_count || 0)}</td>
      <td>${Number(data.generation_failure_count || 0)}</td>
    </tr>
  `).join("");
  const failures = (summary.failures || []).map(item => {
    const top3 = item.retrieved_top3 || (item.retrieved_titles || []).map((title, index) => ({ title, id: "", score: index === 0 ? "" : "" }));
    return `
    <div class="failure-item">
      <div class="failure-head">
        <div class="failure-tags">
          <span class="failure-mode">${escapeHtml(item.mode)}</span>
          <span class="failure-type">${escapeHtml(item.failure_label || legacyFailureLabel(item))}</span>
          <span class="failure-type muted">${questionTypeLabel(item.question_type || "unknown")}</span>
        </div>
        <span class="failure-score">${score10(item.overall_score ?? item.overall)}</span>
      </div>
      <strong class="failure-question">${escapeHtml(item.question)}</strong>
      <div class="failure-detail">
        <div><span class="detail-label">期望</span><span class="detail-value">${escapeHtml((item.expected_doc_ids || []).join(", ") || "未标注")}</span></div>
        <div><span class="detail-label">Top3</span><div class="detail-value">${renderEvalTop3(top3)}</div></div>
        <div><span class="detail-label">命中</span><span class="detail-value">Hit@K ${percent(item.hit_at_k)} · Recall@K ${percent(item.recall_at_k)}</span></div>
        <div><span class="detail-label">评分</span><span class="detail-value">${escapeHtml(item.judge_status_label || legacyJudgeStatus(item))}</span></div>
        ${item.judge_reason || item.reason ? `<div><span class="detail-label">原因</span><span class="detail-value">${escapeHtml(localizedJudgeReason(item.judge_reason || item.reason, item))}</span></div>` : ""}
      </div>
    </div>
  `;
  }).join("");
  $("evalReport").innerHTML = `
    <div class="metric-row">
      <div class="metric">状态<strong>${escapeHtml(evalStatusLabel(run.status))}</strong></div>
      <div class="metric">测试集<strong>${escapeHtml(run.dataset_name || "")}</strong></div>
      <div class="metric">进度<strong>${evalProgressText(run)}</strong></div>
      <div class="metric">Top K<strong>${run.top_k || 5}</strong></div>
      <div class="metric">评分范围<strong>${judgeRateText(run)}</strong></div>
      <div class="metric">Rerank<strong>${rerank.enabled ? `Top ${rerank.candidate_k || 20} -> ${run.top_k || 5}` : "未启用"}</strong></div>
    </div>
    ${["queued", "running"].includes(run.status) ? `<div class="eval-progress large"><span style="width:${evalProgressPercent(run)}%"></span></div>` : ""}
    <div class="table-wrap">
      <table>
        <thead><tr><th>模式</th><th>Hit@K</th><th>Recall@K</th><th>MRR</th><th>Precision@K</th><th>Rerank分</th><th>LLM评分</th><th>评分数</th><th>检索失败</th><th>生成失败</th><th>耗时</th><th>回退</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="12">暂无指标，任务可能尚未完成。</td></tr>`}</tbody>
      </table>
    </div>
    <h3>按问题类型统计</h3>
    <div class="table-wrap">
      <table>
        <thead><tr><th>类型</th><th>题数</th><th>Hit@K</th><th>Recall@K</th><th>MRR</th><th>LLM评分</th><th>评分数</th><th>检索失败</th><th>生成失败</th></tr></thead>
        <tbody>${typeRows || `<tr><td colspan="9">暂无类型统计。</td></tr>`}</tbody>
      </table>
    </div>
    <h3>失败样本</h3>
    <div class="list eval-failure-list">${failures || "<p>暂无失败样本。</p>"}</div>
  `;
}

function renderEvalTop3(items = []) {
  if (!items.length) return "无";
  return `
    <ol class="eval-top3">
      ${items.map((item, index) => `
        <li>
          <span>${index + 1}. ${escapeHtml(item.title || item.id || "未知文档")}</span>
          ${item.score !== "" && item.score !== undefined ? `<small title="base ${Number(item.base_score ?? item.score ?? 0).toFixed(1)} / rerank ${Number(item.rerank_score ?? item.score ?? 0).toFixed(1)}">${Number(item.score || 0).toFixed(1)}</small>` : ""}
        </li>
      `).join("")}
    </ol>
  `;
}

function questionTypeLabel(type) {
  return {
    fact: "事实类",
    list: "列表类",
    event: "活动/通知类",
    person: "人物类",
    summary: "总结类",
    unknown: "未知类型",
  }[type] || type || "未知类型";
}

function scheduleEvalRefresh() {
  if (state.evalTimer) clearInterval(state.evalTimer);
  const active = state.evalRuns.find(run => run.id === state.activeEvalRunId);
  if (!active || !["queued", "running"].includes(active.status)) return;
  state.evalTimer = setInterval(async () => {
    await loadEvalRuns();
    const current = state.evalRuns.find(run => run.id === state.activeEvalRunId);
    if (!current || !["queued", "running"].includes(current.status)) {
      clearInterval(state.evalTimer);
      state.evalTimer = null;
    }
  }, 3000);
}

function evalProgressPercent(run) {
  const total = Number(run.total_items || 0);
  if (!total) return run.status === "completed" ? 100 : 0;
  return Math.min(100, Math.round(Number(run.completed_items || 0) / total * 100));
}

function evalProgressText(run) {
  const total = Number(run.total_items || 0);
  if (!total) return run.status === "completed" ? "已完成" : "等待进度";
  return `${Number(run.completed_items || 0)}/${total}`;
}

function evalStatusLabel(status) {
  return { queued: "等待中", running: "运行中", completed: "已完成", failed: "失败", cancelled: "已取消" }[status] || status || "";
}

function judgeRateText(run) {
  const rate = Number(run.judge_sample_rate ?? 0);
  if (rate >= 1) return "全量评分";
  if (rate <= 0) return "仅检索";
  return `抽样 ${Math.round(rate * 100)}%`;
}

function percent(value) {
  return `${Math.round(Number(value || 0) * 100)}%`;
}

function score10(value) {
  const score = Number(value);
  if (!Number.isFinite(score) || score <= 0) return "未评分";
  return `${(score * 2).toFixed(1)}/10`;
}

function legacyFailureLabel(item) {
  if (item.hit_at_k !== undefined && Number(item.hit_at_k || 0) === 0) return "检索失败";
  if (item.overall && Number(item.overall) < 3) return "生成失败";
  if ((item.reason || "").includes("未配置")) return "未配置远程 LLM 裁判";
  return "失败样本";
}

function legacyJudgeStatus(item) {
  if (item.overall) return "已评分";
  if ((item.reason || "").includes("未配置")) return "未配置远程 LLM 裁判";
  if ((item.reason || "").includes("裁判调用失败")) return "裁判调用失败";
  return "未评分";
}

function localizedJudgeReason(reason, item = {}) {
  const text = String(reason || "").trim();
  if (!text) return "";
  if (/[\u4e00-\u9fff]/.test(text)) return text;
  const lower = text.toLowerCase();
  const parts = [];
  if (lower.includes("does not address") || lower.includes("fails to address") || lower.includes("no relevant information")) {
    parts.push("系统回答没有正面回答用户问题，或没有给出问题要求的关键信息。");
  }
  if (lower.includes("lack of information") || lower.includes("no information available") || lower.includes("provided data does not contain")) {
    parts.push("回答主要是在说明资料不足，而不是基于正确来源给出具体答案。");
  }
  if (lower.includes("completeness") || lower.includes("complete")) {
    parts.push("完整性不足，参考答案中的关键信息没有覆盖完整。");
  }
  if (lower.includes("citation") || lower.includes("source")) {
    parts.push("引用来源或检索来源不足以支撑回答。");
  }
  if (lower.includes("hallucination") || lower.includes("faithful") || lower.includes("faithfulness")) {
    parts.push("裁判重点检查了回答是否忠实于检索来源。");
  }
  if (!parts.length) {
    if (Number(item.hit_at_k || 0) === 0) return "检索失败：Top K 没有命中标准来源，导致回答缺少正确材料支撑。";
    if (item.overall && Number(item.overall) < 3) return "生成失败：标准来源已进入检索结果，但回答仍存在未答全、答偏或来源支撑不足。";
    return "远程裁判返回了英文理由；新评测已要求裁判使用中文输出。";
  }
  return Array.from(new Set(parts)).join("");
}

async function loadSettings() {
  const data = await withLoading("加载设置", () => api("/api/settings"));
  $("ragMode").value = data.rag_mode || "mini";
  $("llmProvider").value = data.llm_provider || "local";
  $("llmModel").value = data.llm_model || "local-extractive";
  $("defaultQuota").value = data.default_daily_token_limit || "20000";
  $("siliconKey").value = "";
  $("zhipuKey").value = "";
  $("siliconKeyStatus").textContent = data.siliconflow_api_key_saved ? "已保存，留空不覆盖" : "未保存";
  $("zhipuKeyStatus").textContent = data.zhipu_api_key_saved ? "已保存，留空不覆盖" : "未保存";
}

$("llmProvider").addEventListener("change", () => {
  const provider = $("llmProvider").value;
  if (provider === "zhipu" && (!$("llmModel").value || $("llmModel").value === "local-extractive")) {
    $("llmModel").value = "glm-4-flash-250414";
  }
  if (provider === "siliconflow" && (!$("llmModel").value || $("llmModel").value === "local-extractive")) {
    $("llmModel").value = "Qwen/Qwen2.5-7B-Instruct";
  }
  if (provider === "local") $("llmModel").value = "local-extractive";
});

$("settingsForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  await withLoading("保存设置", () => api("/api/admin/settings", {
    method: "PUT",
    body: JSON.stringify({
      rag_mode: $("ragMode").value,
      llm_provider: $("llmProvider").value,
      llm_model: $("llmModel").value,
      default_daily_token_limit: Number($("defaultQuota").value),
      siliconflow_api_key: $("siliconKey").value,
      zhipu_api_key: $("zhipuKey").value,
    }),
  }));
  alert("设置已保存");
});

async function loadStatus() {
  const data = await withLoading("加载状态", () => api("/api/status"));
  const mini = data.minirag || {};
  const llm = data.llm || {};
  const items = (mini.items || []).map(item => `${escapeHtml(item.knowledge_base_name)}：${item.available ? "可用" : "回退"}，已索引 ${item.indexed_documents || 0}`).join("<br>");
  $("statusMetrics").innerHTML = `
    <div class="metric metric-icon" data-icon="文">文档数<strong>${data.documents}</strong></div>
    <div class="metric metric-icon" data-icon="库">知识库<strong>${data.knowledge_bases}</strong></div>
    <div class="metric metric-icon" data-icon="任">运行任务<strong>${data.running_tasks}</strong></div>
    <div class="metric metric-icon" data-icon="人">用户数<strong>${data.users}</strong></div>
    <div class="metric metric-icon" data-icon="额">总 Token<strong>${data.total_tokens}</strong></div>
    <div class="metric metric-icon" data-icon="图" title="${escapeAttr(items || `已索引 ${mini.indexed_documents || 0} 篇`)}">MiniRAG<strong><span class="status-tag ${mini.available ? "ok" : "warn"}">${mini.available ? "可用" : "回退"}</span></strong></div>
    <div class="metric metric-icon" data-icon="模" title="${escapeAttr(llm.message || "")}">LLM<strong><span class="status-tag ${llm.ok ? "ok" : "warn"}">${llm.ok ? "正常" : "回退"}</span></strong></div>
  `;
}

function renderKbChecks(user) {
  const selected = new Set((user.knowledge_base_ids || []).map(String));
  return state.knowledgeBases.map(kb => `
    <label class="check-item">
      <input type="checkbox" name="kb-${user.id}" value="${kb.id}" ${selected.has(String(kb.id)) ? "checked" : ""}>
      <span title="${escapeAttr(kb.name)}">${escapeHtml(kb.name)}</span>
    </label>
  `).join("");
}

function escapeHtml(text) {
  return String(text ?? "").replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;" }[ch]));
}

function escapeAttr(text) {
  return escapeHtml(text).replace(/`/g, "&#096;");
}

function cleanExcerpt(text) {
  return String(text ?? "")
    .replace(/原文链接[:：]?\s*https?:\/\/\S+/g, "")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/\s{2,}/g, " ")
    .trim();
}

function renderMarkdown(text) {
  const lines = escapeHtml(text).split(/\n/);
  const blocks = [];
  let list = [];
  const flushList = () => {
    if (!list.length) return;
    blocks.push(`<ol>${list.map(item => `<li>${formatInline(item)}</li>`).join("")}</ol>`);
    list = [];
  };
  for (const line of lines) {
    const ordered = line.match(/^\s*(\d+)[.、]\s+(.+)$/);
    if (ordered) {
      list.push(ordered[2]);
      continue;
    }
    flushList();
    if (!line.trim()) {
      blocks.push("");
    } else {
      blocks.push(`<p>${formatInline(line)}</p>`);
    }
  }
  flushList();
  return blocks.join("");
}

function formatInline(html) {
  return html
    .replace(/\*\*([^*\n][\s\S]*?[^*\n])\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
}

bootstrap();
