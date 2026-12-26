/* Operating Studio frontend controller (zero-build vanilla ES6) */

const state = {
  presets: {},
  envKeys: {},
  sampleTopics: [],
  currentScriptMetric: null,
  busy: false,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function getRuntimeConfig() {
  const provider = $("providerSelect").value;
  return {
    provider,
    api_key: $("apiKeyInput").value.trim(),
    base_url: $("baseUrlInput").value.trim(),
    llm_model: $("llmModelInput").value.trim(),
    image_model: $("imageModelInput").value.trim(),
    video_model: $("videoModelInput").value.trim(),
    visual_mode: $("visualModeSelect").value,
    tts_engine: $("ttsEngineSelect").value,
    tts_voice: $("ttsVoiceSelect").value,
    offline_demo: $("offlineDemoToggle").checked,
    seed: Math.max(0, parseInt($("seedInput").value || "42", 10) || 42),
  };
}

function getTopicInput() {
  return {
    title: $("topicTitle").value.trim(),
    audience: $("topicAudience").value.trim(),
    visual_style: $("topicStyle").value.trim(),
    duration_seconds: parseInt($("topicDuration").value || "25", 10) || 25,
    scene_count: parseInt($("topicScenes").value || "4", 10) || 4,
    selling_points: $("topicPoints")
      .value.split("\n")
      .map((s) => s.trim())
      .filter(Boolean),
  };
}

function setPipelineStage(activeStage) {
  const order = ["config", "script", "tts", "image", "assemble", "done"];
  const mapStage = {
    init: "tts",
    video_gen: "image",
    scene_image_ready: "image",
    subtitles: "assemble",
    qc: "assemble",
  };
  const normalized = mapStage[activeStage] || activeStage;
  const activeIdx = order.indexOf(normalized);

  document.querySelectorAll(".step-pill").forEach((pill) => {
    const idx = order.indexOf(pill.dataset.stage);
    pill.classList.remove("active", "done");
    if (activeIdx === -1) return;
    if (idx < activeIdx || (normalized === "done" && idx <= activeIdx)) {
      pill.classList.add("done");
    } else if (idx === activeIdx) {
      pill.classList.add("active");
    }
  });
}

function fillDatalist(listId, values) {
  const dl = $(listId);
  dl.innerHTML = "";
  (values || []).forEach((v) => {
    const opt = document.createElement("option");
    opt.value = v;
    dl.appendChild(opt);
  });
}

function applyProviderPreset(providerId, preserveKey = false) {
  const preset = state.presets[providerId];
  if (!preset) return;

  $("providerNotes").textContent = preset.notes || "";
  $("baseUrlInput").value = preset.base_url || "";
  $("llmModelInput").value = preset.default_llm_model || "";
  $("imageModelInput").value = preset.default_image_model || "";
  $("videoModelInput").value = preset.default_video_model || "";

  fillDatalist("llmModelList", preset.llm_suggestions);
  fillDatalist("imageModelList", preset.image_suggestions);
  fillDatalist("videoModelList", preset.video_suggestions);

  const linksDiv = $("providerLinks");
  linksDiv.innerHTML = "";
  if (preset.signup_url) {
    const a = document.createElement("a");
    a.href = preset.signup_url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.className = "link-pill";
    a.textContent = "去申请 API Key ↗";
    linksDiv.appendChild(a);
  }
  if (preset.open_models_url) {
    const a = document.createElement("a");
    a.href = preset.open_models_url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.className = "link-pill";
    a.textContent = "查看 / 开通模型 ↗";
    linksDiv.appendChild(a);
  }

  const hasEnv = Boolean(state.envKeys[providerId]);
  $("envKeyBadge").classList.toggle("hidden", !hasEnv);
  if (!preserveKey) {
    const saved = sessionStorage.getItem(`op_key_${providerId}`) || "";
    $("apiKeyInput").value = saved;
  }

  const videoOpt = $("visualModeSelect").querySelector('option[value="seedance"]');
  if (videoOpt) {
    videoOpt.disabled = !preset.supports_video;
    if (!preset.supports_video && $("visualModeSelect").value === "seedance") {
      $("visualModeSelect").value = "ken_burns";
    }
  }
  syncVisualModeUI();
  $("connStatus").textContent = "";
}

function syncVisualModeUI() {
  const isSeedance = $("visualModeSelect").value === "seedance";
  $("videoModelField").classList.toggle("hidden", !isSeedance);
}

function syncTtsUI() {
  $("ttsVoiceField").classList.toggle("hidden", $("ttsEngineSelect").value !== "edge");
}

function setBusy(flag) {
  state.busy = flag;
  ["genScriptBtn", "oneClickBtn", "produceFromScriptBtn", "startBatchBtn"].forEach((id) => {
    const btn = $(id);
    if (btn) btn.disabled = flag;
  });
}

function fillTopicForm(topic) {
  $("topicTitle").value = topic.title || "";
  $("topicAudience").value = topic.audience || "";
  $("topicStyle").value = topic.visual_style || "";
  $("topicDuration").value = topic.duration_seconds || 25;
  $("topicScenes").value = topic.scene_count || 4;
  $("topicPoints").value = (topic.selling_points || []).join("\n");
}

function renderScriptEditor(script, metric) {
  state.currentScriptMetric = metric || null;
  $("scriptCard").classList.remove("hidden");
  $("scriptTitleInput").value = script.title || "";
  $("scriptHookInput").value = script.hook || "";
  $("scriptCaptionInput").value = script.caption_summary || "";

  const hits = script.forbidden_hits || [];
  const badge = $("complianceBadge");
  const alertBox = $("forbiddenAlert");
  if (hits.length > 0) {
    badge.className = "badge badge-warn";
    badge.textContent = `检测到 ${hits.length} 个广告法敏感词`;
    alertBox.textContent = `建议修改以下可能触发平台限流的敏感词：${hits.join("、")}`;
    alertBox.classList.remove("hidden");
  } else {
    badge.className = "badge badge-success";
    badge.textContent = "广告法合规检测通过";
    alertBox.classList.add("hidden");
  }

  if (metric) {
    $("scriptMetricBadge").textContent = `脚本耗时 ${(metric.duration_ms / 1000).toFixed(2)}s · 预估费用 ¥${metric.cost_cny.toFixed(4)}`;
  }

  const container = $("scenesEditor");
  container.innerHTML = "";
  (script.scenes || []).forEach((scene, idx) => {
    container.appendChild(createSceneCard(scene, idx));
  });
}

function createSceneCard(scene, idx) {
  const el = document.createElement("div");
  el.className = "scene-item";
  el.innerHTML = `
    <div class="scene-item-head">
      <span>分镜 ${String(idx + 1).padStart(2, "0")}</span>
      <button type="button" class="btn btn-ghost btn-sm remove-scene-btn">删除</button>
    </div>
    <div class="grid-2">
      <div class="field">
        <label>口播文案（配音与字幕内容）</label>
        <textarea rows="2" class="scene-narration"></textarea>
      </div>
      <div class="field">
        <label>AI 画面描述 Prompt</label>
        <textarea rows="2" class="scene-visual"></textarea>
      </div>
    </div>
  `;
  el.querySelector(".scene-narration").value = scene.narration || "";
  el.querySelector(".scene-visual").value = scene.visual_prompt || "";
  el.dataset.duration = String(scene.estimated_duration_sec || 6.0);
  el.querySelector(".remove-scene-btn").addEventListener("click", () => {
    if ($("scenesEditor").children.length <= 1) return;
    el.remove();
    renumberScenes();
  });
  return el;
}

function renumberScenes() {
  Array.from($("scenesEditor").children).forEach((el, idx) => {
    const titleSpan = el.querySelector(".scene-item-head span");
    if (titleSpan) titleSpan.textContent = `分镜 ${String(idx + 1).padStart(2, "0")}`;
  });
}

function collectEditedScript() {
  const scenes = Array.from($("scenesEditor").children).map((el, idx) => ({
    scene_index: idx + 1,
    narration: el.querySelector(".scene-narration").value.trim(),
    visual_prompt: el.querySelector(".scene-visual").value.trim(),
    estimated_duration_sec: parseFloat(el.dataset.duration || "6.0") || 6.0,
  }));
  return {
    title: $("scriptTitleInput").value.trim(),
    hook: $("scriptHookInput").value.trim(),
    caption_summary: $("scriptCaptionInput").value.trim(),
    scenes,
    forbidden_hits: [],
  };
}

function resetResultView() {
  $("resultCard").classList.remove("hidden");
  $("errorBanner").classList.add("hidden");
  $("finalOutputGrid").classList.add("hidden");
  $("liveGalleryWrap").classList.add("hidden");
  $("liveGallery").innerHTML = "";
  $("runIdBadge").textContent = "执行中...";
  $("progressFill").style.width = "3%";
  $("progressPercent").textContent = "3%";
  $("progressMessage").textContent = "正在启动工作流...";
  $("resultCard").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function appendSceneThumb(sceneIndex, imageUrl) {
  $("liveGalleryWrap").classList.remove("hidden");
  const card = document.createElement("div");
  card.className = "scene-thumb";
  card.innerHTML = `<img src="${escapeHtml(imageUrl)}" alt="Scene ${Number(sceneIndex)}" /><span>分镜 ${String(sceneIndex).padStart(2, "0")}</span>`;
  $("liveGallery").appendChild(card);
}

function renderFinalResult(result) {
  setPipelineStage("done");
  $("runIdBadge").textContent = result.run_id;
  $("progressFill").style.width = "100%";
  $("progressPercent").textContent = "100%";
  $("progressMessage").textContent = "成片生成与质检已完成，可直接播放或下载发布包！";

  if ($("liveGallery").children.length === 0 && (result.scene_images || []).length > 0) {
    result.scene_images.forEach((url, i) => appendSceneThumb(i + 1, url));
  }

  $("finalOutputGrid").classList.remove("hidden");
  const videoEl = $("resultVideo");
  videoEl.src = result.video_url;
  videoEl.poster = result.cover_url;
  videoEl.load();

  const downloads = [
    ["下载 MP4 成片", result.video_url],
    ["封面 PNG", result.cover_url],
    ["字幕 SRT", result.srt_url],
    ["字幕 ASS", result.ass_url],
    ["发布文案 TXT", result.copy_url],
    ["元数据 JSON", result.meta_url],
  ];
  $("downloadRow").innerHTML = downloads
    .map(([label, href]) => `<a href="${escapeHtml(href)}" target="_blank" download>${escapeHtml(label)}</a>`)
    .join("");

  $("kpiRow").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">成片时长</div>
      <div class="kpi-val">${Number(result.duration_sec).toFixed(1)}s</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">总耗时</div>
      <div class="kpi-val">${(result.total_duration_ms / 1000).toFixed(1)}s</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">单条预估成本</div>
      <div class="kpi-val">¥${Number(result.total_cost_cny).toFixed(3)}</div>
    </div>
  `;

  $("qcList").innerHTML = (result.qc?.checks || [])
    .map(
      (c) => `
      <div class="qc-item">
        <div>
          <strong>${escapeHtml(c.name)}</strong>
          <div class="hint" style="margin:0">${escapeHtml(c.value)}</div>
        </div>
        <span class="${c.passed ? "qc-pass" : "qc-fail"}">${c.passed ? "PASS" : "WARN"}</span>
      </div>
    `
    )
    .join("");

  $("stepsTableBody").innerHTML = (result.steps || [])
    .map(
      (s) => `
      <tr>
        <td>${escapeHtml(s.step)}</td>
        <td><code>${escapeHtml(s.model)}</code></td>
        <td>${(s.duration_ms / 1000).toFixed(2)}s</td>
        <td>¥${Number(s.cost_cny).toFixed(4)}</td>
      </tr>
    `
    )
    .join("");

  refreshHistory();
}

async function consumeSSE(url, body, onEvent) {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(errText || `HTTP ${resp.status}`);
  }
  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";
    for (const chunk of parts) {
      const line = chunk.trim();
      if (!line.startsWith("data:")) continue;
      const jsonStr = line.slice(5).trim();
      if (!jsonStr) continue;
      onEvent(JSON.parse(jsonStr));
    }
  }
}

async function runProduceFlow(scriptOrNull) {
  const topic = getTopicInput();
  if (!topic.title) {
    alert("请先输入短视频选题标题");
    return;
  }
  setBusy(true);
  resetResultView();
  setPipelineStage(scriptOrNull ? "tts" : "script");

  try {
    await consumeSSE(
      "/api/produce",
      {
        topic,
        script: scriptOrNull,
        script_metric: scriptOrNull ? state.currentScriptMetric : null,
        config: getRuntimeConfig(),
      },
      (ev) => {
        if (ev.type === "progress") {
          setPipelineStage(ev.stage);
          $("progressFill").style.width = `${ev.percent}%`;
          $("progressPercent").textContent = `${ev.percent}%`;
          $("progressMessage").textContent = ev.message;
          if (ev.stage === "scene_image_ready" && ev.image_url) {
            appendSceneThumb(ev.scene_index, ev.image_url);
          }
          if (ev.stage === "done" && ev.result) {
            renderFinalResult(ev.result);
          }
        } else if (ev.type === "error") {
          $("errorBanner").textContent = `执行出错：${ev.message}`;
          $("errorBanner").classList.remove("hidden");
          $("runIdBadge").textContent = "失败";
        }
      }
    );
  } catch (err) {
    $("errorBanner").textContent = `请求失败：${err.message}`;
    $("errorBanner").classList.remove("hidden");
  } finally {
    setBusy(false);
  }
}

function renderHistory(items) {
  const list = items || [];
  $("historyCount").textContent = String(list.length);
  const grid = $("historyGrid");
  if (list.length === 0) {
    grid.innerHTML = `<p class="hint">暂无历史成片，去「单条精编工作台」生成你的第一条视频吧！</p>`;
    return;
  }
  grid.innerHTML = "";
  list.forEach((item) => {
    const title = item.script?.title || item.topic?.title || item.run_id;
    const card = document.createElement("div");
    card.className = "history-card";
    card.innerHTML = `
      <img src="${escapeHtml(item.cover_url)}" alt="${escapeHtml(title)}" />
      <div class="history-card-body">
        <div class="history-card-title">${escapeHtml(title)}</div>
        <div class="history-card-meta">${Number(item.duration_sec).toFixed(1)}s · ¥${Number(item.total_cost_cny).toFixed(3)} · QC ${item.qc?.passed ? "PASS" : "WARN"}</div>
        <div class="action-row">
          <button type="button" class="btn btn-secondary btn-sm play-history-btn">播放预览</button>
          <a href="${escapeHtml(item.video_url)}" class="link-pill" target="_blank" download>下载 MP4</a>
        </div>
      </div>
    `;
    card.querySelector(".play-history-btn").addEventListener("click", () => {
      switchTab("single");
      resetResultView();
      renderFinalResult(item);
    });
    grid.appendChild(card);
  });
}

async function refreshHistory() {
  try {
    const resp = await fetch("/api/history");
    const data = await resp.json();
    renderHistory(data.items || []);
  } catch {
    // ignore transient load error
  }
}

function switchTab(tabName) {
  document.querySelectorAll(".nav-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
}

async function init() {
  const resp = await fetch("/api/bootstrap");
  const data = await resp.json();
  state.presets = data.presets || {};
  state.envKeys = data.env_keys_configured || {};
  state.sampleTopics = data.sample_topics || [];

  // Populate providers
  const providerSel = $("providerSelect");
  Object.values(state.presets).forEach((preset) => {
    const opt = document.createElement("option");
    opt.value = preset.id;
    opt.textContent = preset.label;
    providerSel.appendChild(opt);
  });
  providerSel.value = data.default_provider || "ark";
  applyProviderPreset(providerSel.value);

  // Populate TTS voices
  const voiceSel = $("ttsVoiceSelect");
  (data.tts_voices || []).forEach((v) => {
    const opt = document.createElement("option");
    opt.value = v.id;
    opt.textContent = v.label;
    voiceSel.appendChild(opt);
  });
  voiceSel.value = data.default_tts_voice || "zh-CN-XiaoxiaoNeural";

  // Populate sample topic chips, default form from first sample, & batch textarea
  const chips = $("sampleTopicChips");
  state.sampleTopics.forEach((topic, idx) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "chip";
    btn.textContent = `示例 ${idx + 1}: ${topic.title.slice(0, 12)}...`;
    btn.addEventListener("click", () => fillTopicForm(topic));
    chips.appendChild(btn);
  });
  if (state.sampleTopics.length > 0) {
    fillTopicForm(state.sampleTopics[0]);
  }
  $("batchJsonInput").value = JSON.stringify(state.sampleTopics, null, 2);

  // Render initial history directly from bootstrap payload (avoids duplicate /api/history fetch)
  renderHistory(data.history || []);
  setPipelineStage("config");

  // Bind UI events
  providerSel.addEventListener("change", () => applyProviderPreset(providerSel.value));
  $("apiKeyInput").addEventListener("input", () => {
    sessionStorage.setItem(`op_key_${providerSel.value}`, $("apiKeyInput").value);
  });
  $("toggleKeyBtn").addEventListener("click", () => {
    const inp = $("apiKeyInput");
    const isPwd = inp.type === "password";
    inp.type = isPwd ? "text" : "password";
    $("toggleKeyBtn").textContent = isPwd ? "隐藏" : "显示";
  });
  $("visualModeSelect").addEventListener("change", syncVisualModeUI);
  $("ttsEngineSelect").addEventListener("change", syncTtsUI);

  document.querySelectorAll(".nav-tab").forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });

  $("testConnBtn").addEventListener("click", async () => {
    const statusEl = $("connStatus");
    statusEl.className = "conn-status";
    statusEl.textContent = "测试中...";
    try {
      const r = await fetch("/api/test-connection", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ config: getRuntimeConfig() }),
      });
      const res = await r.json();
      statusEl.className = `conn-status ${res.ok ? "ok" : "err"}`;
      statusEl.textContent = res.message;
    } catch (err) {
      statusEl.className = "conn-status err";
      statusEl.textContent = `请求异常：${err.message}`;
    }
  });

  $("genScriptBtn").addEventListener("click", async () => {
    const topic = getTopicInput();
    if (!topic.title) {
      alert("请先输入选题标题");
      return;
    }
    setBusy(true);
    setPipelineStage("script");
    $("genScriptBtn").textContent = "正在生成分镜脚本...";
    try {
      const r = await fetch("/api/script", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ topic, config: getRuntimeConfig() }),
      });
      const res = await r.json();
      if (!r.ok) {
        alert(`脚本生成失败：${res.detail || r.statusText}`);
        return;
      }
      renderScriptEditor(res.script, res.metric);
      $("scriptCard").scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      alert(`请求失败：${err.message}`);
    } finally {
      $("genScriptBtn").textContent = "① 生成分镜脚本（先审核微调）";
      setBusy(false);
    }
  });

  $("addSceneBtn").addEventListener("click", () => {
    const idx = $("scenesEditor").children.length;
    $("scenesEditor").appendChild(
      createSceneCard(
        {
          narration: "这里填写新增分镜的口播文案。",
          visual_prompt: $("topicStyle").value || "现代科技感画面，清晰主体",
          estimated_duration_sec: 5.5,
        },
        idx
      )
    );
  });

  $("produceFromScriptBtn").addEventListener("click", () => {
    runProduceFlow(collectEditedScript());
  });

  $("oneClickBtn").addEventListener("click", () => {
    runProduceFlow(null);
  });

  $("loadSampleBatchBtn").addEventListener("click", () => {
    $("batchJsonInput").value = JSON.stringify(state.sampleTopics, null, 2);
  });

  $("startBatchBtn").addEventListener("click", async () => {
    let topics;
    try {
      topics = JSON.parse($("batchJsonInput").value);
      if (!Array.isArray(topics) || topics.length === 0) throw new Error("必须是非空数组");
    } catch (err) {
      alert(`批量 JSON 格式错误：${err.message}`);
      return;
    }

    setBusy(true);
    const listEl = $("batchResultsList");
    listEl.innerHTML = "";
    $("batchStatusText").textContent = `正在批量生产 ${topics.length} 条视频...`;

    const rowMap = new Map();
    topics.forEach((t, idx) => {
      const row = document.createElement("div");
      row.className = "batch-row";
      row.innerHTML = `
        <div>
          <strong>#${idx + 1} ${escapeHtml(t.title || "未命名选题")}</strong>
          <div class="hint batch-msg" style="margin:2px 0 0">排队中...</div>
        </div>
        <div class="batch-actions"><span class="badge badge-muted">等待</span></div>
      `;
      listEl.appendChild(row);
      rowMap.set(idx + 1, row);
    });

    try {
      await consumeSSE(
        "/api/batch",
        { topics, config: getRuntimeConfig() },
        (ev) => {
          const row = rowMap.get(ev.index);
          if (ev.type === "batch_item_start" && row) {
            row.querySelector(".batch-msg").textContent = "开始执行...";
            row.querySelector(".batch-actions").innerHTML = `<span class="badge badge-warn">进行中</span>`;
          } else if (ev.type === "batch_item_progress" && row) {
            row.querySelector(".batch-msg").textContent = `[${ev.percent}%] ${ev.message}`;
          } else if (ev.type === "batch_item_done" && row) {
            const res = ev.result;
            row.querySelector(".batch-msg").textContent = `完成 · ${Number(res.duration_sec).toFixed(1)}s · 成本 ¥${Number(res.total_cost_cny).toFixed(3)} · QC ${res.qc?.passed ? "PASS" : "WARN"}`;
            const act = row.querySelector(".batch-actions");
            act.innerHTML = `<button type="button" class="btn btn-secondary btn-sm">播放</button> <a class="link-pill" href="${escapeHtml(res.video_url)}" target="_blank" download>下载 MP4</a>`;
            act.querySelector("button").addEventListener("click", () => {
              switchTab("single");
              resetResultView();
              renderFinalResult(res);
            });
          } else if (ev.type === "batch_item_error" && row) {
            row.querySelector(".batch-msg").textContent = `失败：${ev.error}`;
            row.querySelector(".batch-actions").innerHTML = `<span class="badge badge-warn">失败</span>`;
          } else if (ev.type === "batch_done") {
            $("batchStatusText").textContent = `批量完成：${ev.succeeded}/${ev.total} 成功，累计估算成本 ¥${Number(ev.total_cost_cny).toFixed(4)}`;
            refreshHistory();
          }
        }
      );
    } catch (err) {
      $("batchStatusText").textContent = `批量执行异常：${err.message}`;
    } finally {
      setBusy(false);
    }
  });

  $("refreshHistoryBtn").addEventListener("click", refreshHistory);
}

init();
