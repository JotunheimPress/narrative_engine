'use strict';

// ============================================================
// STATE
// ============================================================
const state = {
  session: null,          // StorySession object
  sessionId: null,
  mode: 'story',
  generating: false,
  actionType: 'continue',
  imgSettings: { width: 512, height: 512, steps: 20, cfg_scale: 7 },
  editingScenario: null,  // Scenario open in the Scenarios panel
  editingCharId: null,    // Character open in the Characters panel
  characters: {},         // id → Character, live cache of the character library
};

// Holds the portrait image (base64) for the character currently being edited
let charEditorImage = null;

// ============================================================
// API
// ============================================================
const api = {
  async get(path) {
    const r = await fetch(path);
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  },
  async post(path, body) {
    const r = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  },
  async put(path, body) {
    const r = await fetch(path, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  },
  async del(path) {
    const r = await fetch(path, { method: 'DELETE' });
    if (!r.ok) throw new Error(await r.text());
    return r.json();
  },

  async checkKobold() { return api.get('/api/kobold/status'); },
  async getKoboldSettings() { return api.get('/api/kobold/settings'); },
  async setKoboldSettings(s) { return api.post('/api/kobold/settings', s); },

  async checkComfyUI() { return api.get('/api/comfyui/status'); },
  async getComfyUISettings() { return api.get('/api/comfyui/settings'); },
  async setComfyUISettings(s) { return api.post('/api/comfyui/settings', s); },
  async listCheckpoints() { return api.get('/api/comfyui/checkpoints'); },
  async listSamplers() { return api.get('/api/comfyui/samplers'); },
  async listStyles() { return api.get('/api/comfyui/styles'); },

  async listSessions() { return api.get('/api/sessions'); },
  async createSession(data) { return api.post('/api/sessions', data); },
  async getSession(id) { return api.get(`/api/sessions/${id}`); },
  async updateSession(id, data) { return api.put(`/api/sessions/${id}`, data); },
  async deleteSession(id) { return api.del(`/api/sessions/${id}`); },
  async clearMessages(id) { return api.del(`/api/sessions/${id}/messages`); },

  async listScenarios() { return api.get('/api/scenarios'); },
  async getScenario(id) { return api.get(`/api/scenarios/${id}`); },
  async saveScenario(sc) { return api.post('/api/scenarios', sc); },
  async updateScenario(id, sc) { return api.put(`/api/scenarios/${id}`, sc); },
  async deleteScenario(id) { return api.del(`/api/scenarios/${id}`); },

  async listCharacters() { return api.get('/api/characters'); },
  async createCharacter(c) { return api.post('/api/characters', c); },
  async getCharacter(id) { return api.get(`/api/characters/${id}`); },
  async updateCharacter(id, c) { return api.put(`/api/characters/${id}`, c); },
  async deleteCharacter(id) { return api.del(`/api/characters/${id}`); },
  async pantheon() { return api.get('/api/pantheon'); },
  async pantheonSync(body) { return api.post('/api/pantheon/sync', body); },

  async generateImage(body) { return api.post('/api/generate/image', body); },
  async deleteMessageImage(sessionId, msgId) { return api.del(`/api/sessions/${sessionId}/messages/${msgId}/image`); },
  async getCheckpointDefaults(checkpoint) { return api.get(`/api/comfyui/checkpoint-defaults?checkpoint=${encodeURIComponent(checkpoint)}`); },

  /** Streaming generate — returns async iterator of tokens */
  async *generate(body) { yield* api.sse('/api/generate', body); },
  async *event(body) { yield* api.sse('/api/event', body); },
  async *draft(body) { yield* api.sse('/api/draft', body); },
  async *sse(path, body) {
    const resp = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!resp.ok) throw new Error(await resp.text());

    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = '';

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });

      const lines = buf.split('\n');
      buf = lines.pop();

      for (const line of lines) {
        if (!line.startsWith('data:')) continue;
        const raw = line.slice(5).trim();
        if (!raw) continue;
        try {
          yield JSON.parse(raw);
        } catch {}
      }
    }
  },
};

// ============================================================
// UI HELPERS
// ============================================================
const $ = (sel, ctx = document) => ctx.querySelector(sel);
const $$ = (sel, ctx = document) => [...ctx.querySelectorAll(sel)];

function escHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function timeAgo(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  const secs = Math.floor((Date.now() - d) / 1000);
  if (secs < 60) return 'just now';
  if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
  if (secs < 86400) return `${Math.floor(secs / 3600)}h ago`;
  return d.toLocaleDateString();
}

function setGenerating(val) {
  state.generating = val;
  $('#btn-generate').disabled = val;
  $('#btn-image').disabled = val;
  $$('.scene-btn').forEach(b => { b.disabled = val; });
  $('#typing-indicator').classList.toggle('hidden', !val);
  if (val) scrollStory();
}

function scrollStory() {
  const area = $('#story-area');
  area.scrollTop = area.scrollHeight;
}

// ============================================================
// STORY DISPLAY
// ============================================================
function addMessage(role, content, image = null, msgId = null) {
  const welcome = $('#story-welcome');
  if (welcome) welcome.remove();

  const el = document.createElement('div');
  el.className = `message ${_roleClass(role)}`;
  if (msgId) el.dataset.id = msgId;

  const roleLabel = document.createElement('div');
  roleLabel.className = 'msg-role';
  roleLabel.textContent = _roleLabel(role);
  el.appendChild(roleLabel);

  const body = document.createElement('div');
  body.className = 'msg-body';
  body.textContent = content;
  el.appendChild(body);

  if (image) {
    const wrap = document.createElement('div');
    wrap.className = 'msg-image-wrap';

    const img = document.createElement('img');
    img.src = `data:image/png;base64,${image}`;
    img.className = 'msg-image';
    wrap.appendChild(img);

    if (msgId) {
      const imgActions = document.createElement('div');
      imgActions.className = 'msg-image-actions';

      const regenBtn = document.createElement('button');
      regenBtn.textContent = '↺ Regen';
      regenBtn.title = 'Regenerate image';
      regenBtn.onclick = () => regenMessageImage(msgId);
      imgActions.appendChild(regenBtn);

      const delBtn = document.createElement('button');
      delBtn.textContent = '✕ Remove';
      delBtn.title = 'Remove image';
      delBtn.onclick = () => deleteMessageImage(msgId);
      imgActions.appendChild(delBtn);

      wrap.appendChild(imgActions);
    }

    el.appendChild(wrap);
  }

  // Hover actions
  const actions = document.createElement('div');
  actions.className = 'msg-actions';
  const copyBtn = document.createElement('button');
  copyBtn.textContent = '⎘';
  copyBtn.title = 'Copy';
  copyBtn.onclick = () => navigator.clipboard.writeText(content);
  actions.appendChild(copyBtn);
  el.appendChild(actions);

  $('#story-content').appendChild(el);
  scrollStory();
  return body; // return the text node for streaming
}

function addStreamingMessage(role) {
  const welcome = $('#story-welcome');
  if (welcome) welcome.remove();

  const el = document.createElement('div');
  el.id = 'streaming-msg';
  el.className = `message ${_roleClass(role)}`;

  const roleLabel = document.createElement('div');
  roleLabel.className = 'msg-role';
  roleLabel.textContent = _roleLabel(role);
  el.appendChild(roleLabel);

  const body = document.createElement('div');
  body.className = 'msg-body';
  el.appendChild(body);

  $('#story-content').appendChild(el);
  scrollStory();
  return body;
}

function _roleClass(role) {
  if (role === 'player') return 'player';
  if (role === 'event') return 'event';
  if (role.startsWith('character:')) return 'character';
  if (role === 'system') return 'system';
  return 'narrator';
}

function _roleLabel(role) {
  if (role === 'player') return 'You';
  if (role === 'narrator') return 'Narrator';
  if (role === 'event') return '✦ Event';
  if (role.startsWith('character:')) return role.slice(10);
  if (role === 'system') return 'System';
  return role;
}

function renderSessionMessages(session) {
  const content = $('#story-content');
  content.innerHTML = '';

  if (!session.messages || session.messages.length === 0) {
    const sc = session.scenario;
    if (sc && sc.opening_scene) {
      // Show opening scene as a hint (not yet a message)
      const hint = document.createElement('div');
      hint.className = 'message system';
      hint.innerHTML = `<div class="msg-role">Opening Scene</div><div class="msg-body">${escHtml(sc.opening_scene)}</div>`;
      content.appendChild(hint);
    } else {
      content.innerHTML = '<div id="story-welcome"><h2>Session started</h2><p>Type something or press Generate to begin.</p></div>';
    }
    return;
  }

  for (const msg of session.messages) {
    addMessage(msg.role, msg.content, msg.image, msg.id);
  }
  scrollStory();
}

// ============================================================
// RPG STATS
// ============================================================
function updateRPGBar(stats) {
  if (!stats) return;
  const pct = stats.max_hp > 0 ? (stats.hp / stats.max_hp) * 100 : 0;
  $('#rpg-hp-fill').style.width = pct + '%';
  $('#rpg-hp-fill').style.background = pct > 50 ? '#16a34a' : pct > 25 ? '#ca8a04' : '#dc2626';
  $('#rpg-hp-text').textContent = `${stats.hp}/${stats.max_hp}`;
  $('#rpg-level').textContent = stats.level;
  $('#rpg-gold').textContent = stats.gold;
  $('#rpg-str').textContent = stats.strength;
  $('#rpg-dex').textContent = stats.dexterity;
  $('#rpg-int').textContent = stats.intelligence;
  $('#rpg-cha').textContent = stats.charisma;
}

// ---- Relationship strip (Phase 4) ----------------------------------------
function _npcName(cid) {
  const sc = state.session && state.session.scenario;
  const c = sc && (sc.characters || []).find(x => x.id === cid);
  return (c && c.name) || (state.relationships && state.relationships[cid] && state.relationships[cid].name) || '?';
}

function renderRelationships() {
  const strip = $('#relationship-strip');
  if (!strip) return;
  const rels = state.relationships || {};
  const ids = Object.keys(rels);
  if (!ids.length) { strip.classList.add('hidden'); strip.innerHTML = ''; return; }
  const clamp = v => Math.max(0, Math.min(100, v || 0));
  const bar = (cls, label, v) =>
    `<span class="rel-bar-label">${label}</span>` +
    `<div class="rel-bar ${cls}"><span style="width:${clamp(v)}%"></span></div>`;
  strip.innerHTML = ids.map(cid => {
    const r = rels[cid] || {};
    const strained = (r.stage || '').includes('Strained');
    return `<div class="rel-card">
      <div class="rel-head">
        <span class="rel-name">${escHtml(_npcName(cid))}</span>
        <span class="rel-stage${strained ? ' strained' : ''}">${escHtml(r.stage || '')}</span>
      </div>
      <div class="rel-bars">
        ${bar('affection', 'Aff', r.affection)}
        ${bar('trust', 'Trust', r.trust)}
        ${bar('attraction', 'Attr', r.attraction)}
        ${bar('tension', 'Tens', r.tension)}
      </div>
    </div>`;
  }).join('');
  strip.classList.remove('hidden');
}

async function loadRelationships(id) {
  try {
    const list = await fetch(`/api/sessions/${id}/relationships`).then(r => r.json());
    state.relationships = {};
    for (const r of list) state.relationships[r.character_id] = r;
  } catch { state.relationships = {}; }
  renderRelationships();
}

function renderRPGSheet(stats) {
  const c = $('#rpg-sheet-content');
  c.innerHTML = '';

  const fields = [
    ['HP', 'hp', 'number'], ['Max HP', 'max_hp', 'number'],
    ['Level', 'level', 'number'], ['XP', 'experience', 'number'],
    ['Gold', 'gold', 'number'], ['', '', ''],
    ['Strength', 'strength', 'number'], ['Dexterity', 'dexterity', 'number'],
    ['Intelligence', 'intelligence', 'number'], ['Charisma', 'charisma', 'number'],
    ['Inventory', 'inventory', 'text-list'],
    ['Skills', 'skills', 'text-list'],
    ['Quests', 'quests', 'text-list'],
  ];

  for (const [label, key, type] of fields) {
    if (!label) { c.appendChild(document.createElement('div')); continue; }
    const wrap = document.createElement('div');
    wrap.className = 'rpg-field' + (type === 'text-list' ? ' rpg-full' : '');

    const lbl = document.createElement('label');
    lbl.textContent = label;

    if (type === 'text-list') {
      const inp = document.createElement('input');
      inp.type = 'text';
      inp.value = (stats[key] || []).join(', ');
      inp.dataset.key = key;
      inp.dataset.listField = '1';
      lbl.appendChild(inp);
    } else {
      const inp = document.createElement('input');
      inp.type = 'number';
      inp.value = stats[key] ?? 0;
      inp.dataset.key = key;
      lbl.appendChild(inp);
    }

    wrap.appendChild(lbl);
    c.appendChild(wrap);
  }

  // Save button inside sheet
  const saveBtn = document.createElement('button');
  saveBtn.className = 'btn-primary rpg-full';
  saveBtn.textContent = 'Save stats';
  saveBtn.onclick = saveRPGSheet;
  c.appendChild(saveBtn);
}

async function saveRPGSheet() {
  if (!state.session || !state.session.rpg_stats) return;
  const stats = state.session.rpg_stats;

  $$('#rpg-sheet-content [data-key]').forEach(inp => {
    const key = inp.dataset.key;
    if (inp.dataset.listField) {
      stats[key] = inp.value.split(',').map(s => s.trim()).filter(Boolean);
    } else {
      stats[key] = parseInt(inp.value) || 0;
    }
  });

  await api.updateSession(state.sessionId, { rpg_stats: stats });
  updateRPGBar(stats);
  $('#modal-rpg').classList.add('hidden');
}

// ============================================================
// SESSION MANAGEMENT
// ============================================================
async function loadSessionList() {
  const list = await api.listSessions();
  const el = $('#session-list');
  el.innerHTML = '';

  if (list.length === 0) {
    el.innerHTML = '<div style="color:var(--text-dim);font-size:0.8rem;padding:8px 0">No sessions yet</div>';
    return;
  }

  for (const s of list) {
    const item = document.createElement('div');
    item.className = 'session-item' + (s.id === state.sessionId ? ' active' : '');
    item.dataset.id = s.id;

    const name = document.createElement('div');
    name.className = 'si-name';
    name.textContent = s.name;

    const meta = document.createElement('div');
    meta.className = 'si-meta';
    meta.innerHTML = `<span>${escHtml(s.mode)}</span><span>${timeAgo(s.updated_at)}</span>`;

    const actions = document.createElement('div');
    actions.className = 'si-actions';

    const resetBtn = document.createElement('button');
    resetBtn.className = 'btn-sm si-btn';
    resetBtn.textContent = '↺ Reset';
    resetBtn.title = 'Clear all messages, keep scenario';
    resetBtn.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`Clear all messages in "${s.name}"?`)) return;
      await api.clearMessages(s.id);
      if (state.sessionId === s.id) {
        state.session.messages = [];
        renderSessionMessages(state.session);
      }
    };

    const delBtn = document.createElement('button');
    delBtn.className = 'btn-sm si-btn si-btn-danger';
    delBtn.textContent = '✕ Delete';
    delBtn.title = 'Delete this session permanently';
    delBtn.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`Delete "${s.name}"? This cannot be undone.`)) return;
      await api.deleteSession(s.id);
      if (state.sessionId === s.id) clearSessionUI();
      await loadSessionList();
    };

    actions.appendChild(resetBtn);
    actions.appendChild(delBtn);

    item.appendChild(name);
    item.appendChild(meta);
    item.appendChild(actions);
    item.onclick = () => loadSession(s.id);
    el.appendChild(item);
  }
}

function clearSessionUI() {
  state.session = null;
  state.sessionId = null;
  $('#session-name-label').textContent = 'No session';
  $('#rpg-bar').classList.add('hidden');
  $('#relationship-strip').classList.add('hidden');
  $('#relationship-strip').innerHTML = '';
  state.relationships = {};
  $('#mode-tabs').classList.add('hidden');
  $('#story-content').innerHTML = '<div id="story-welcome"><h2>Rhapsode</h2><p class="tagline">The Narrative Engine</p><p>Create a new session or load an existing one from the sidebar.<br>Make sure KoboldCPP is running before generating text.</p></div>';
}

async function loadSession(id) {
  const sess = await api.getSession(id);
  state.session = sess;
  state.sessionId = id;
  state.mode = sess.mode;

  // Update UI
  $('#session-name-label').textContent = sess.name;
  setMode(sess.mode);
  renderSessionMessages(sess);
  if (sess.rpg_stats) updateRPGBar(sess.rpg_stats);
  await loadRelationships(id);
  await loadSessionList();
  resetQuestsPanel();
}

async function openNewSessionModal() {
  const scenarios = await api.listScenarios().catch(() => []);
  const sel = $('#ns-scenario');
  sel.innerHTML = '<option value="">— Blank —</option>';
  for (const sc of scenarios) {
    const opt = document.createElement('option');
    opt.value = sc.id;
    opt.textContent = sc.name;
    sel.appendChild(opt);
  }
  $('#ns-name').value = '';
  $('#ns-preview').classList.add('hidden');
  $('#ns-chars-section').classList.add('hidden');
  $('#ns-char-list').innerHTML = '';
  $('input[name="ns-mode"][value="story"]').checked = true;
  $('#modal-new-session').classList.remove('hidden');
  $('#ns-name').focus();
}

async function confirmNewSession() {
  const name = $('#ns-name').value.trim() || 'New Story';
  const mode = $('input[name="ns-mode"]:checked').value;
  const scenarioId = $('#ns-scenario').value;

  let scenarioData = null;
  if (scenarioId) {
    scenarioData = await api.getScenario(scenarioId).catch(() => null);
    if (scenarioData) {
      // Include only characters the user checked
      const checkedIds = new Set(
        $$('#ns-char-list input[type="checkbox"]:checked').map(cb => cb.value)
      );
      scenarioData.characters = (scenarioData.characters || []).filter(c => checkedIds.has(c.id));
    }
  }

  const sess = await api.createSession({
    name,
    mode,
    scenario: scenarioData,
    rpg_stats: mode === 'rpg' ? {
      hp: 100, max_hp: 100, strength: 10, dexterity: 10,
      intelligence: 10, charisma: 10, level: 1, experience: 0,
      gold: 0, inventory: [], skills: [], quests: [],
    } : null,
  });

  $('#modal-new-session').classList.add('hidden');
  state.session = sess;
  state.sessionId = sess.id;
  state.mode = sess.mode;
  $('#session-name-label').textContent = sess.name;
  setMode(sess.mode);
  $('#story-content').innerHTML = '';
  renderSessionMessages(sess);
  if (sess.rpg_stats) updateRPGBar(sess.rpg_stats);
  await loadRelationships(sess.id);
  await loadSessionList();
}

// ============================================================
// MODE SWITCHING
// ============================================================
const MODE_CHIPS = {
  story: [
    { label: 'Continue', type: 'continue' },
    { label: 'Write', type: 'continue' },
  ],
  adventure: [
    { label: 'Do', type: 'do' },
    { label: 'Say', type: 'say' },
    { label: 'Look', type: 'do' },
    { label: 'Go', type: 'do' },
  ],
  rpg: [
    { label: 'Action', type: 'rpg_action' },
    { label: 'Say', type: 'say' },
    { label: 'Attack', type: 'rpg_action' },
    { label: 'Use item', type: 'rpg_action' },
    { label: 'Inspect', type: 'rpg_action' },
  ],
  chat: [
    { label: 'Say', type: 'say' },
    { label: 'Think', type: 'think' },
    { label: 'Do', type: 'do' },
  ],
};

const MODE_PLACEHOLDERS = {
  story: 'Type to add to the story, or leave blank to continue…',
  adventure: 'What do you do? (e.g. "Search the room", "Talk to the merchant")',
  rpg: 'Describe your action… (e.g. "Attack the goblin with my sword")',
  chat: 'What do you say?',
};

function setMode(mode) {
  state.mode = mode;

  const hasSess = !!state.sessionId;
  $('#mode-tabs').classList.toggle('hidden', !hasSess);
  $('#scene-tools').classList.toggle('hidden', !hasSess);
  $$('.mode-tab').forEach(t => t.classList.toggle('active', t.dataset.mode === mode));

  const isRPG = mode === 'rpg';
  $('#rpg-bar').classList.toggle('hidden', !isRPG);

  // Update chips
  const chips = $('#action-chips');
  chips.innerHTML = '';
  for (const chip of (MODE_CHIPS[mode] || [])) {
    const btn = document.createElement('button');
    btn.className = 'chip' + (chip.type === state.actionType ? ' active' : '');
    btn.textContent = chip.label;
    btn.dataset.type = chip.type;
    btn.onclick = () => {
      state.actionType = chip.type;
      $$('.chip').forEach(c => c.classList.toggle('active', c.dataset.type === chip.type));
    };
    chips.appendChild(btn);
  }
  if (MODE_CHIPS[mode]?.length) {
    state.actionType = MODE_CHIPS[mode][0].type;
    chips.querySelector('.chip')?.classList.add('active');
  }

  $('#story-input').placeholder = MODE_PLACEHOLDERS[mode] || 'Type here…';
}

// ============================================================
// GENERATION
// ============================================================
async function generate({ cont = false } = {}) {
  if (state.generating || !state.sessionId) return;

  // Continue leaves whatever is in the box alone and sends nothing.
  const input = cont ? '' : $('#story-input').value.trim();
  if (!cont) $('#story-input').value = '';

  // Show player message immediately if there's input
  if (input) {
    addMessage('player', input);
  }

  setGenerating(true);

  // Determine narrator role for display
  const sess = state.session;
  let displayRole = 'narrator';
  if (state.mode === 'chat' && sess && sess.scenario) {
    const chatChar = sess.scenario.characters.find(c => !c.is_player);
    if (chatChar) displayRole = `character:${chatChar.name}`;
  }

  const msgBody = addStreamingMessage(displayRole);

  try {
    for await (const chunk of api.generate({
      session_id: state.sessionId,
      input_text: input,
      action_type: state.actionType,
    })) {
      if (chunk.token) {
        msgBody.textContent += chunk.token;
        scrollStory();
      }
      if (chunk.error) {
        msgBody.textContent = `[Error: ${chunk.error}]`;
        $('#streaming-msg')?.classList.add('system');
        break;
      }
      if (chunk.done) {
        // Finalize message element
        const el = $('#streaming-msg');
        if (el) el.removeAttribute('id');

        // Refresh session
        state.session = await api.getSession(state.sessionId);

        // Update RPG stats if changed
        if (chunk.rpg_stats) {
          state.session.rpg_stats = chunk.rpg_stats;
          updateRPGBar(chunk.rpg_stats);
          if (chunk.rpg_deltas && Object.keys(chunk.rpg_deltas).length) {
            addMessage('system', '📊 ' + Object.entries(chunk.rpg_deltas)
              .map(([k, v]) => `${k}: ${v}`).join(' | '));
          }
        }

        // Update the relationship strip with this turn's evolution
        if (chunk.relationships) {
          state.relationships = state.relationships || {};
          for (const [cid, s] of Object.entries(chunk.relationships)) state.relationships[cid] = s;
          renderRelationships();
        }
        for (const note of chunk.milestones || []) addMessage('system', '💞 ' + note);
        break;
      }
    }
  } catch (e) {
    msgBody.textContent = `[Generation error: ${e.message}]`;
    $('#streaming-msg')?.classList.add('system');
    $('#streaming-msg')?.removeAttribute('id');
  } finally {
    setGenerating(false);
  }
}

function _buildImagePrompt(hint = '') {
  const sc = state.session?.scenario;
  const parts = [];

  // 1. Character visuals — appearance comes first so SD anchors on them.
  //    Use the live character library cache so edits to the visual builder are
  //    always reflected, even if the session's embedded snapshot is stale.
  if (sc) {
    const snapshots = sc.characters || [];
    const ordered = [
      snapshots.find(c => c.is_player),
      ...snapshots.filter(c => !c.is_player),
    ].filter(Boolean);

    for (const snap of ordered) {
      // Prefer fresh data from the library cache; fall back to session snapshot
      const c = (snap.id && state.characters[snap.id]) || snap;
      const visual = _buildAppearanceFromVisual(c.visual);
      if (visual)             parts.push(visual);
      else if (c.appearance)  parts.push(c.appearance.trim());
      else if (c.description) parts.push(c.description.trim());
    }
  }

  // 2. Scene content — strip dialogue/action markers, keep visual nouns/verbs
  let scene = hint.trim();
  if (!scene && state.session?.messages.length > 0) {
    // Walk back through messages to find the last narrator/character line
    const msgs = state.session.messages;
    for (let i = msgs.length - 1; i >= 0; i--) {
      const m = msgs[i];
      if (m.role === 'narrator' || m.role.startsWith('character:')) {
        scene = m.content;
        break;
      }
    }
  }

  if (scene) {
    // Strip dialogue in quotes, action markers like "> do thing", system tags
    const cleaned = scene
      .replace(/^>\s*/gm, '')               // adventure action markers
      .replace(/"[^"]*"/g, '')              // dialogue in quotes
      .replace(/\[[^\]]*\]/g, '')           // RPG tags like [HP: -10]
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, 350);
    if (cleaned) parts.push(cleaned);
  }

  if (!parts.length) parts.push('detailed fantasy scene');

  // 3. World / setting context
  if (sc) {
    const w = sc.world;
    if (w.genre)       parts.push(`${w.genre} setting`);
    if (w.tone)        parts.push(`${w.tone} atmosphere`);
    if (w.time_period) parts.push(w.time_period);
    if (w.location)    parts.push(w.location);
  }

  // 4. Quality tags — SD responds well to these at the end
  parts.push('detailed illustration, high quality, cinematic lighting, sharp focus');

  return parts.filter(Boolean).join(', ');
}

function _currentImageParams() {
  return {
    checkpoint: $('#img-checkpoint').value || '',
    style: $('#img-style').value || 'none',
    negative_prompt: $('#img-neg').value,
    width: parseInt($('#img-width').value) || 512,
    height: parseInt($('#img-height').value) || 512,
    steps: parseInt($('#img-steps').value) || 20,
    cfg_scale: parseFloat($('#img-cfg').value) || 7,
    sampler: $('#img-sampler').value || 'euler',
    scheduler: $('#img-scheduler').value || 'normal',
  };
}

function generateImage() {
  if (state.generating || !state.sessionId) return;
  // Build prompt and show edit modal — generation happens on confirm
  const prompt = _buildImagePrompt($('#story-input').value.trim());
  $('#img-prompt-edit').value = prompt;
  $('#modal-img-prompt').classList.remove('hidden');
  $('#img-prompt-edit').focus();
}

async function _doGenerateImage(prompt) {
  const params = _currentImageParams();
  setGenerating(true);
  addMessage('system', `🎨 Generating image…`);

  try {
    await api.generateImage({ session_id: state.sessionId, prompt, ...params });

    const lastMsg = $('#story-content .message:last-child');
    if (lastMsg && lastMsg.classList.contains('system')) lastMsg.remove();

    state.session = await api.getSession(state.sessionId);
    renderSessionMessages(state.session);
  } catch (e) {
    const last = $('#story-content .message:last-child');
    if (last && last.classList.contains('system')) {
      last.querySelector('.msg-body').textContent = `Image error: ${e.message}`;
    }
  } finally {
    setGenerating(false);
  }
}

async function deleteMessageImage(msgId) {
  if (!state.sessionId) return;
  try {
    await api.deleteMessageImage(state.sessionId, msgId);
    state.session = await api.getSession(state.sessionId);
    renderSessionMessages(state.session);
  } catch (e) {
    addMessage('system', `Could not remove image: ${e.message}`);
  }
}

async function regenMessageImage(msgId) {
  if (state.generating || !state.sessionId) return;
  const msg = state.session?.messages.find(m => m.id === msgId);
  if (!msg) return;

  const params = _currentImageParams();
  // Build prompt from the message's own text content as the scene hint
  const fullPrompt = _buildImagePrompt(msg.content);

  setGenerating(true);
  const msgEl = $(`[data-id="${msgId}"]`);
  const wrap = msgEl?.querySelector('.msg-image-wrap');
  if (wrap) wrap.style.opacity = '0.4';

  try {
    await api.generateImage({
      session_id: state.sessionId,
      target_message_id: msgId,
      prompt: fullPrompt,
      ...params,
    });
    state.session = await api.getSession(state.sessionId);
    renderSessionMessages(state.session);
  } catch (e) {
    if (wrap) wrap.style.opacity = '';
    addMessage('system', `Image regen failed: ${e.message}`);
  } finally {
    setGenerating(false);
  }
}

// ============================================================
// EVENTS + WRITE FOR ME
// An Event is a neutral thing that happens in the scene (saved as role "event"); the
// next turn — Continue, or the player's own — reacts to it. Write for me drafts the
// player's next input into the box; nothing is saved until it's sent.
// ============================================================
async function sceneEvent() {
  if (state.generating || !state.sessionId) return;
  const box = $('#story-input');
  const direction = box.value.trim();
  box.value = '';
  setGenerating(true);
  const body = addStreamingMessage('event');
  let ok = false, error = '';
  try {
    for await (const chunk of api.event({ session_id: state.sessionId, direction })) {
      if (chunk.token) { body.textContent += chunk.token; scrollStory(); }
      if (chunk.error) { error = chunk.error; break; }
      if (chunk.done) { ok = true; break; }
    }
  } catch (e) {
    error = e.message;
  } finally {
    setGenerating(false);
  }
  state.session = await api.getSession(state.sessionId);
  renderSessionMessages(state.session);
  if (!ok) {
    if (direction && !box.value) box.value = direction;
    addMessage('system', `Event failed: ${error || 'no reply'}`);
  }
}

async function draftInput() {
  if (state.generating || !state.sessionId) return;
  const box = $('#story-input');
  const direction = box.value.trim();
  const placeholder = box.placeholder;
  box.value = '';
  box.readOnly = true;
  box.placeholder = 'Writing your next move…';
  setGenerating(true);
  let acc = '', final = null, error = '';
  try {
    for await (const chunk of api.draft({ session_id: state.sessionId, direction })) {
      if (chunk.token) { acc += chunk.token; box.value = acc; }
      if (chunk.error) { error = chunk.error; break; }
      if (chunk.done) { final = chunk.text || ''; break; }
    }
  } catch (e) {
    error = e.message;
  } finally {
    setGenerating(false);
    box.readOnly = false;
    box.placeholder = placeholder;
  }
  if (final) box.value = final;
  else if (error || !acc.trim()) box.value = direction;    // give back what they typed
  if (error) addMessage('system', `Write for me failed: ${error}`);
  box.focus();
}

async function undoLast() {
  if (!state.session || state.generating) return;
  const msgs = state.session.messages;
  if (msgs.length === 0) return;

  // Remove last 1-2 messages (AI + optional player)
  const last = msgs[msgs.length - 1];
  const toRemove = last.role !== 'event' && msgs.length > 1 && msgs[msgs.length - 2].role === 'player' ? 2 : 1;
  state.session.messages = msgs.slice(0, -toRemove);
  await api.updateSession(state.sessionId, { messages: state.session.messages });
  state.session = await api.getSession(state.sessionId);

  // Re-render
  renderSessionMessages(state.session);
}

// ============================================================
// SCENARIO LIBRARY
// ============================================================
async function loadScenarioLibrary() {
  const list = await api.listScenarios().catch(() => []);
  const el = $('#scenario-lib-list');
  el.innerHTML = '';

  if (!list.length) {
    el.innerHTML = '<div style="color:var(--text-dim);font-size:0.8rem;padding:8px 0">No scenarios yet</div>';
    return;
  }

  for (const sc of list) {
    const item = document.createElement('div');
    item.className = 'scenario-lib-item' + (state.editingScenario?.id === sc.id ? ' active' : '');
    item.dataset.id = sc.id;
    item.innerHTML = `<div class="sl-name">${escHtml(sc.name)}</div>
                      <div class="sl-desc">${escHtml(sc.description || '')}</div>`;
    item.onclick = async () => {
      const full = await api.getScenario(sc.id);
      openScenarioEditor(full);
    };
    el.appendChild(item);
  }
}

function openScenarioEditor(sc) {
  state.editingScenario = sc;
  fillScenarioForm(sc);
  $('#scenario-editor').classList.remove('hidden');
  $$('#scenario-lib-list .scenario-lib-item').forEach(el =>
    el.classList.toggle('active', el.dataset.id === sc.id));
  renderScenarioChars(sc.characters || []);
}

function newScenarioInLib() {
  const sc = {
    id: crypto.randomUUID(),
    name: 'New Scenario',
    description: '',
    tags: [],
    opening_scene: '',
    world: { name: '', description: '', genre: 'fantasy', tone: '', time_period: '', location: '', lore: '' },
    narrator: { persona: '', style: '', perspective: 'third', voice: '' },
    generation: { max_tokens: 350, temperature: 0.82, top_p: 0.92, top_k: 40, rep_pen: 1.1, paragraphs: 3, stop_sequences: [] },
    characters: [],
  };
  openScenarioEditor(sc);
}

function closeScenarioEditor() {
  state.editingScenario = null;
  $('#scenario-editor').classList.add('hidden');
  $$('#scenario-lib-list .scenario-lib-item').forEach(el => el.classList.remove('active'));
  $('#sc-assigned-chars').innerHTML = '';
}

async function saveScenarioToLib() {
  if (!state.editingScenario) return;
  const sc = collectScenarioForm();
  sc.id = state.editingScenario.id;
  sc.characters = state.editingScenario.characters || [];
  try {
    await api.updateScenario(sc.id, sc);
    state.editingScenario = sc;
    // Refresh list and update active label in chars panel
    await loadScenarioLibrary();
    $$('#scenario-lib-list .scenario-lib-item').forEach(el =>
      el.classList.toggle('active', el.dataset.id === sc.id));
    renderScenarioChars(sc.characters || []);
  } catch (e) {
    alert(`Save failed: ${e.message}`);
  }
}

async function deleteScenarioFromLib() {
  if (!state.editingScenario) return;
  if (!confirm(`Delete scenario "${state.editingScenario.name}"? This cannot be undone.`)) return;
  await api.deleteScenario(state.editingScenario.id);
  closeScenarioEditor();
  await loadScenarioLibrary();
}

// ============================================================
// SCENARIO FORM helpers (fill / collect)
// ============================================================
function collectScenarioForm() {
  const stops = $('#sc-stops').value.split(',').map(s => s.trim()).filter(Boolean);
  return {
    id: state.editingScenario?.id || crypto.randomUUID(),
    name: $('#sc-name').value || 'My Scenario',
    description: $('#sc-desc').value,
    tags: [],
    opening_scene: $('#sc-opening').value,
    world: {
      name: $('#sc-world-name').value || 'World',
      description: $('#sc-world-desc').value,
      genre: $('#sc-genre').value,
      tone: $('#sc-tone').value,
      time_period: $('#sc-period').value,
      location: $('#sc-location').value,
      lore: $('#sc-lore').value,
    },
    narrator: {
      persona: $('#sc-nar-persona').value,
      style: $('#sc-nar-style').value,
      perspective: $('#sc-nar-persp').value,
      voice: $('#sc-nar-voice').value,
    },
    generation: {
      max_tokens: parseInt($('#sc-max-tokens').value) || 350,
      temperature: parseFloat($('#sc-temp').value),
      top_p: 0.92,
      top_k: 40,
      rep_pen: 1.1,
      paragraphs: parseInt($('#sc-paragraphs').value) || 3,
      stop_sequences: stops,
    },
    characters: state.editingScenario?.characters || [],
  };
}

function fillScenarioForm(sc) {
  if (!sc) return;
  $('#sc-name').value = sc.name || '';
  $('#sc-desc').value = sc.description || '';
  $('#sc-opening').value = sc.opening_scene || '';
  $('#sc-world-name').value = sc.world?.name || '';
  $('#sc-world-desc').value = sc.world?.description || '';
  $('#sc-genre').value = sc.world?.genre || 'fantasy';
  $('#sc-tone').value = sc.world?.tone || '';
  $('#sc-period').value = sc.world?.time_period || '';
  $('#sc-location').value = sc.world?.location || '';
  $('#sc-lore').value = sc.world?.lore || '';
  $('#sc-nar-persona').value = sc.narrator?.persona || '';
  $('#sc-nar-style').value = sc.narrator?.style || '';
  $('#sc-nar-persp').value = sc.narrator?.perspective || 'third';
  $('#sc-nar-voice').value = sc.narrator?.voice || '';
  $('#sc-paragraphs').value = sc.generation?.paragraphs || 3;
  $('#sc-temp').value = sc.generation?.temperature || 0.82;
  $('#sc-temp-val').textContent = (sc.generation?.temperature ?? 0.82).toFixed(2);
  $('#sc-max-tokens').value = sc.generation?.max_tokens || 350;
  $('#sc-stops').value = (sc.generation?.stop_sequences || []).join(', ');
}

// ============================================================
// CHARACTER LIBRARY
// ============================================================
async function loadCharacterLibrary() {
  const chars = await api.listCharacters().catch(() => []);
  // Keep a live id→character cache so _buildImagePrompt always has fresh visual data
  state.characters = Object.fromEntries(chars.map(c => [c.id, c]));
  const el = $('#char-lib-list');
  el.innerHTML = '';

  if (!chars.length) {
    el.innerHTML = '<div style="color:var(--text-dim);font-size:0.8rem;padding:8px 0">No characters yet</div>';
    return;
  }

  for (const c of chars) {
    const item = document.createElement('div');
    item.className = 'scenario-lib-item' + (state.editingCharId === c.id ? ' active' : '');
    item.dataset.id = c.id;
    const desc = [c.role, c.description ? c.description.slice(0, 55) : ''].filter(Boolean).join(' — ');
    item.innerHTML = `<div class="sl-name">${escHtml(c.name)}${c.is_player ? ' ⚔' : ''}${c.pantheon ? ' <span class="pt-badge" title="Imported from Pantheon">Pantheon</span>' : ''}</div>
                      <div class="sl-desc">${escHtml(desc)}</div>`;
    item.onclick = () => openLibCharEditor(c);
    el.appendChild(item);
  }
}

// ── Visual builder helpers ──────────────────────────────────────
const _CV_FIELDS = ['gender','age','build','skin','hair-color','hair-style','eyes','expression','clothing'];

function _buildAppearanceFromVisual(v) {
  if (!v) return '';
  const g = key => v[key] || '';
  const parts = [];

  const person = [g('expression'), g('age'), g('gender')].filter(Boolean).join(' ');
  if (person) parts.push(person);

  const build = g('build'), skin = g('skin');
  if (build || skin) parts.push([build, skin ? skin + ' skin' : ''].filter(Boolean).join(', '));

  const hc = g('hair-color'), hs = g('hair-style');
  if (hc || hs) parts.push([hc, hs].filter(Boolean).join(' ') + ' hair');

  const eyes = g('eyes');
  if (eyes) parts.push(eyes + ' eyes');

  const clothing = g('clothing');
  if (clothing) parts.push('wearing ' + clothing);

  const extra = (g('extra') || '').trim();
  if (extra) parts.push(extra);

  return parts.join(', ');
}

function _buildCharAppearanceFromForm() {
  return _buildAppearanceFromVisual(_collectVisual());
}

function _updateAppearancePreview() {
  const preview = $('#cv-preview');
  if (!preview) return;
  const s = _buildCharAppearanceFromForm();
  preview.textContent = s || '—';
}

function _populateVisualBuilder(visual) {
  // visual is the stored dict, or null for new/legacy characters
  const v = visual || {};
  for (const field of _CV_FIELDS) {
    const el = $(`#cv-${field}`);
    if (el) el.value = v[field] || '';
  }
  $('#cv-extra').value = v.extra || '';
  _updateAppearancePreview();
}

function _collectVisual() {
  const v = {};
  for (const field of _CV_FIELDS) {
    const el = $(`#cv-${field}`);
    if (el) v[field] = el.value;
  }
  v.extra = $('#cv-extra').value.trim();
  return v;
}
// ───────────────────────────────────────────────────────────────

function openLibCharEditor(char = null) {
  state.editingCharId = char?.id || crypto.randomUUID();
  $('#ce-id').value = char ? char.id : state.editingCharId;
  $('#ce-name').value = char?.name || '';
  $('#ce-desc').value = char?.description || '';
  $('#ce-personality').value = char?.personality || '';
  $('#ce-role').value = char?.role || 'supporting';
  $('#ce-style').value = char?.speaking_style || '';
  $('#ce-pronouns').value = char?.pronouns || '';
  $('#ce-player').checked = char?.is_player || false;
  $('#ce-questgiver').checked = char?.is_quest_giver || false;
  $('#ce-want').value = char?.want || '';
  $('#ce-need').value = char?.need || '';
  $('#ce-wound').value = char?.wound || '';
  $('#ce-constraints').value = (char?.constraints || []).join('\n');
  _toggleQuestGiverFields();
  charEditorImage = char?.image || null;
  _showCharImagePreview(charEditorImage);

  // Populate visual builder — fall back to legacy appearance string in extra field
  if (char?.visual) {
    _populateVisualBuilder(char.visual);
  } else {
    _populateVisualBuilder(null);
    if (char?.appearance) $('#cv-extra').value = char.appearance;
    _updateAppearancePreview();
  }

  const link = char?.pantheon;
  $('#ce-pantheon').classList.toggle('hidden', !link);
  if (link) {
    $('#ce-pantheon-text').textContent =
      `Imported from Pantheon (${link.kind === 'persona' ? 'persona' : 'companion'})`;
    $('#btn-ce-pantheon-update').onclick = () => openPantheonModal(`${link.kind}:${link.id}`);
  }

  $('#char-lib-editor').classList.remove('hidden');
  $$('#char-lib-list .scenario-lib-item').forEach(el =>
    el.classList.toggle('active', el.dataset.id === state.editingCharId));
}

function collectCharEditor() {
  const visual = _collectVisual();
  const id = $('#ce-id').value || crypto.randomUUID();
  return {
    // Fields the editor doesn't show (Pantheon link, starting relationship, location,
    // faction, portrait prompt) ride along from the stored copy; a save would drop them.
    ...(state.characters[id] || {}),
    id,
    name: $('#ce-name').value || 'Character',
    description: $('#ce-desc').value,
    personality: $('#ce-personality').value,
    appearance: _buildCharAppearanceFromForm(),
    visual,
    role: $('#ce-role').value,
    speaking_style: $('#ce-style').value,
    pronouns: $('#ce-pronouns').value.trim(),
    is_player: $('#ce-player').checked,
    image: charEditorImage || null,
    // Narrative engine. These have to be collected here or saving a character
    // through the editor would quietly strip them.
    is_quest_giver: $('#ce-questgiver').checked,
    want: $('#ce-want').value.trim(),
    need: $('#ce-need').value.trim(),
    wound: $('#ce-wound').value.trim(),
    constraints: $('#ce-constraints').value.split('\n').map(t => t.trim()).filter(Boolean),
  };
}

function _toggleQuestGiverFields() {
  $('#ce-questgiver-fields').classList.toggle('hidden', !$('#ce-questgiver').checked);
}

function _showCharImagePreview(b64) {
  if (b64) {
    $('#char-img-el').src = `data:image/png;base64,${b64}`;
    $('#char-img-preview').classList.remove('hidden');
  } else {
    $('#char-img-preview').classList.add('hidden');
    $('#char-img-el').src = '';
  }
}

function _buildCharPortraitPrompt() {
  const parts = [];
  const appearance = _buildCharAppearanceFromForm();
  const desc = $('#ce-desc').value.trim();
  if (appearance) parts.push(appearance);
  if (desc) parts.push(desc);
  parts.push('portrait, character art, detailed face, high quality');
  return parts.join(', ');
}

function generateCharPortrait() {
  // Show prompt modal — actual generation happens in _doGenerateCharPortrait()
  const prompt = _buildCharPortraitPrompt();
  $('#img-prompt-edit').value = prompt;
  // Store context so the modal confirm knows we're doing a portrait
  $('#modal-img-prompt').dataset.mode = 'portrait';
  $('#modal-img-prompt').classList.remove('hidden');
  $('#img-prompt-edit').focus();
}

async function _doGenerateCharPortrait(prompt) {
  const btn = $('#btn-char-gen-img');
  const regenBtn = $('#btn-char-regen-img');
  btn.disabled = true;
  if (regenBtn) regenBtn.disabled = true;
  btn.textContent = 'Generating…';
  try {
    const result = await api.generateImage({
      prompt,
      ..._currentImageParams(),
    });
    charEditorImage = result.image;
    _showCharImagePreview(charEditorImage);

    // Save prompt + image back to the character immediately
    const charId = $('#ce-id').value;
    if (charId) {
      const char = collectCharEditor();
      char.portrait_prompt = prompt;
      char.image = result.image;
      await api.updateCharacter(charId, char);
      await loadCharacterLibrary();
      $$('#char-lib-list .scenario-lib-item').forEach(el =>
        el.classList.toggle('active', el.dataset.id === charId));
    }
  } catch (e) {
    alert(`Portrait generation failed: ${e.message}`);
  } finally {
    btn.disabled = false;
    if (regenBtn) regenBtn.disabled = false;
    btn.textContent = 'Generate portrait';
  }
}

async function saveLibChar() {
  const char = collectCharEditor();
  await api.updateCharacter(char.id, char);
  state.editingCharId = char.id;
  await loadCharacterLibrary();
  $$('#char-lib-list .scenario-lib-item').forEach(el =>
    el.classList.toggle('active', el.dataset.id === char.id));
}

async function deleteLibChar() {
  const id = $('#ce-id').value;
  if (!id) return;
  if (!confirm('Delete this character from the library? It will not be removed from existing scenarios.')) return;
  await api.deleteCharacter(id);
  state.editingCharId = null;
  $('#char-lib-editor').classList.add('hidden');
  await loadCharacterLibrary();
}

// ============================================================
// PANTHEON IMPORT / UPDATE
// Companions and personas from Pantheon's library (mounted read-only) come in as library
// characters; the right-hand list picks which scenarios and adventures get them added or
// refreshed. Server side: /api/pantheon, services/pantheon.py.
// ============================================================
const pt = { data: null, sel: new Map(), targets: new Set() };   // sel: item key -> preset id

const _ptKey = it => `${it.kind}:${it.id}`;
const _ptTKey = t => `${t.type}:${t.id}`;

function _ptBadge(st) {
  if (!st) return '<span class="pt-badge new">new</span>';
  if (st.current) return '<span class="pt-badge current">up to date</span>';
  let b = st.source_changed ? '<span class="pt-badge changed">changed in Pantheon</span>' : '';
  if (st.edited_here) b += '<span class="pt-badge edited" title="An update overwrites these edits">edited here</span>';
  return b || '<span class="pt-badge changed">differs</span>';
}

async function openPantheonModal(focusKey = null) {
  $('#pantheon-result').classList.add('hidden');
  try { pt.data = await api.pantheon(); } catch (e) { alert('Pantheon: ' + e.message); return; }
  pt.sel.clear(); pt.targets.clear();
  if (focusKey) {
    const it = pt.data.items.find(i => _ptKey(i) === focusKey);
    if (it) {
      pt.sel.set(focusKey, _ptDefaultPreset(it));
      Object.keys(it.copies).forEach(k => pt.targets.add(k));
    }
  }
  renderPantheonModal();
  $('#modal-pantheon').classList.remove('hidden');
}

function _ptDefaultPreset(it) {
  if (it.kind !== 'card') return '';
  if (it.library) return it.library.preset_id || '';
  return it.preset_ids[0] || '';
}

function renderPantheonModal() {
  const d = pt.data;
  const items = $('#pantheon-items');
  items.innerHTML = '';
  if (!d.items.length) items.innerHTML = '<div class="pt-sub">Nothing in the Pantheon library.</div>';
  for (const it of d.items) {
    const key = _ptKey(it);
    const row = document.createElement('label');
    row.className = 'pt-row';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = pt.sel.has(key);
    cb.onchange = () => {
      if (cb.checked) pt.sel.set(key, sel ? sel.value : '');
      else pt.sel.delete(key);
      renderPantheonTargets();
    };
    const main = document.createElement('div');
    main.className = 'pt-main';
    const where = Object.keys(it.copies).length;
    main.innerHTML = `<div><span class="pt-name">${escHtml(it.name)}</span>${_ptBadge(it.library)}</div>
      <div class="pt-sub">${it.kind === 'persona' ? 'Persona → player character' : 'Companion → NPC'}${
        it.subtitle ? ' · ' + escHtml(it.subtitle) : ''}${where ? ` · in ${where} scenario/adventure${where > 1 ? 's' : ''}` : ''}</div>`;
    let sel = null;
    if (it.kind === 'card') {
      sel = document.createElement('select');
      sel.title = 'Starting relationship (a Pantheon preset)';
      const paired = new Set(it.preset_ids);
      const opts = [['', 'No preset — neutral start']].concat(
        [...d.presets].sort((a, b) => paired.has(b.id) - paired.has(a.id))
          .map(p => [p.id, (paired.has(p.id) ? '★ ' : '') + p.name + (p.description ? ' — ' + p.description.slice(0, 40) : '')]));
      for (const [v, t] of opts) {
        const o = document.createElement('option');
        o.value = v; o.textContent = t;
        sel.appendChild(o);
      }
      sel.value = pt.sel.has(key) ? pt.sel.get(key) : _ptDefaultPreset(it);
      sel.onchange = () => {                          // picking a preset picks the item too
        pt.sel.set(key, sel.value);
        cb.checked = true;
        renderPantheonTargets();
      };
      main.appendChild(sel);
    }
    row.appendChild(cb);
    row.appendChild(main);
    items.appendChild(row);
  }
  renderPantheonTargets();
}

function renderPantheonTargets() {
  const d = pt.data;
  const el = $('#pantheon-targets');
  el.innerHTML = '';
  const chosen = d.items.filter(i => pt.sel.has(_ptKey(i)));
  for (const type of ['scenario', 'session']) {
    const list = d.targets.filter(t => t.type === type);
    if (!list.length) continue;
    const h = document.createElement('div');
    h.className = 'pt-sub';
    h.style.margin = '6px 0 2px';
    h.textContent = type === 'scenario' ? 'Scenarios' : 'Adventures in progress';
    el.appendChild(h);
    for (const t of list) {
      const tk = _ptTKey(t);
      const notes = chosen.map(it => {
        const st = it.copies[tk];
        if (st) return st.current ? `${it.name}: up to date` : `${it.name}: update`;
        if (it.kind === 'persona' && t.player) return `${it.name}: skipped (player is ${t.player})`;
        return `${it.name}: add`;
      });
      const row = document.createElement('label');
      row.className = 'pt-row';
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = pt.targets.has(tk);
      cb.onchange = () => { cb.checked ? pt.targets.add(tk) : pt.targets.delete(tk); _ptSyncButton(); };
      const main = document.createElement('div');
      main.className = 'pt-main';
      main.innerHTML = `<div class="pt-name">${escHtml(t.name)}</div>
        <div class="pt-sub">${t.scenario ? escHtml(t.scenario) + ' · ' : ''}${escHtml(notes.join(' · ') || '—')}</div>`;
      row.appendChild(cb);
      row.appendChild(main);
      el.appendChild(row);
    }
  }
  if (!el.children.length) el.innerHTML = '<div class="pt-sub">No scenarios or adventures yet.</div>';
  _ptSyncButton();
}

function _ptSyncButton() {
  $('#btn-pantheon-sync').disabled = pt.sel.size === 0;
}

async function runPantheonSync() {
  const btn = $('#btn-pantheon-sync');
  btn.disabled = true;
  const body = {
    items: [...pt.sel].map(([key, preset_id]) => {
      const [kind, ...rest] = key.split(':');
      return { kind, id: rest.join(':'), preset_id };
    }),
    targets: [...pt.targets].map(k => {
      const [type, ...rest] = k.split(':');
      return { type, id: rest.join(':') };
    }),
  };
  let rep;
  try { rep = await api.pantheonSync(body); }
  catch (e) { alert('Pantheon sync failed: ' + e.message); _ptSyncButton(); return; }

  const lines = rep.library.map(r => `${escHtml(r.name)} — ${r.action} in the library`);
  for (const t of rep.targets) {
    if (t.changes.length)
      lines.push(`${escHtml(t.name)}: ${t.changes.map(c => `${escHtml(c.name)} ${c.action}`).join(', ')}`);
  }
  for (const s of rep.skipped) lines.push(`Skipped ${escHtml(s.name)} in ${escHtml(s.where)} — ${s.why}`);
  const res = $('#pantheon-result');
  res.innerHTML = lines.join('<br>') || 'Nothing to do.';
  res.classList.remove('hidden');

  // Refresh what's on screen so a later save doesn't write the old copy back.
  await loadCharacterLibrary();
  if (state.editingCharId && state.characters[state.editingCharId]) openLibCharEditor(state.characters[state.editingCharId]);
  await loadScenarioLibrary();
  if (state.editingScenario && pt.targets.has(`scenario:${state.editingScenario.id}`)) {
    openScenarioEditor(await api.getScenario(state.editingScenario.id));
  }
  if (state.sessionId && pt.targets.has(`session:${state.sessionId}`)) {
    state.session = await api.getSession(state.sessionId);
  }
  pt.data = await api.pantheon();
  pt.sel.clear();
  renderPantheonModal();
}

async function initPantheon() {
  try {
    const d = await api.pantheon();
    $('#btn-pantheon').classList.toggle('hidden', !d.available);
  } catch { /* Pantheon not mounted: the button stays hidden */ }
  $('#btn-pantheon').onclick = () => openPantheonModal();
  $('#btn-pantheon-cancel').onclick = () => $('#modal-pantheon').classList.add('hidden');
  $('#btn-pantheon-sync').onclick = runPantheonSync;
  $('#pt-sel-changed').onclick = e => {
    e.preventDefault();
    for (const it of pt.data.items) {
      if (it.library && !it.library.current) pt.sel.set(_ptKey(it), _ptDefaultPreset(it));
    }
    renderPantheonModal();
  };
  $('#pt-sel-none').onclick = e => { e.preventDefault(); pt.sel.clear(); renderPantheonModal(); };
  $('#pt-tgt-linked').onclick = e => {
    e.preventDefault();
    for (const it of pt.data.items) {
      if (pt.sel.has(_ptKey(it))) Object.keys(it.copies).forEach(k => pt.targets.add(k));
    }
    renderPantheonTargets();
  };
  $('#pt-tgt-none').onclick = e => { e.preventDefault(); pt.targets.clear(); renderPantheonTargets(); };
}

// ============================================================
// SCENARIO CHARACTER ASSIGNMENT
// ============================================================
function renderScenarioChars(chars = []) {
  const el = $('#sc-assigned-chars');
  el.innerHTML = '';

  if (!chars.length) {
    el.innerHTML = '<div style="color:var(--text-dim);font-size:0.78rem;padding:4px 0">No characters assigned</div>';
    return;
  }

  for (const c of chars) {
    const row = document.createElement('div');
    row.className = 'sc-char-row';

    const avatar = document.createElement('div');
    avatar.className = 'char-avatar';
    avatar.textContent = c.name.charAt(0).toUpperCase();
    avatar.style.background = c.is_player ? '#1d4ed8' : '#7c3aed';

    const name = document.createElement('span');
    name.className = 'sc-char-name';
    name.textContent = c.name + (c.is_player ? ' ⚔' : '');

    const role = document.createElement('span');
    role.className = 'sc-char-role';
    role.textContent = c.role;

    const removeBtn = document.createElement('button');
    removeBtn.className = 'btn-sm si-btn-danger';
    removeBtn.textContent = '✕';
    removeBtn.title = 'Remove from scenario';
    removeBtn.onclick = () => removeCharFromScenario(c.id);

    row.appendChild(avatar);
    row.appendChild(name);
    row.appendChild(role);
    row.appendChild(removeBtn);
    el.appendChild(row);
  }
}

async function openCharPicker() {
  if (!state.editingScenario) return;
  const chars = await api.listCharacters().catch(() => []);
  const list = $('#char-picker-list');
  list.innerHTML = '';

  if (!chars.length) {
    list.innerHTML = '<p style="color:var(--text-dim);font-size:0.85rem">No characters in library yet.<br>Create some in the Characters tab first.</p>';
  } else {
    const assignedIds = new Set((state.editingScenario.characters || []).map(c => c.id));
    for (const c of chars) {
      const item = document.createElement('div');
      const already = assignedIds.has(c.id);
      item.className = 'char-picker-item' + (already ? ' assigned' : '');

      const avatar = document.createElement('div');
      avatar.className = 'char-avatar';
      avatar.textContent = c.name.charAt(0).toUpperCase();
      avatar.style.background = c.is_player ? '#1d4ed8' : '#7c3aed';

      const info = document.createElement('div');
      info.innerHTML = `<div class="char-name">${escHtml(c.name)}${c.is_player ? ' ⚔' : ''}</div>
                        <div class="char-role">${escHtml(c.role)}${already ? ' — already assigned' : ''}</div>`;

      item.appendChild(avatar);
      item.appendChild(info);
      if (!already) item.onclick = () => assignCharToScenario(c);
      list.appendChild(item);
    }
  }

  $('#modal-char-picker').classList.remove('hidden');
}

async function assignCharToScenario(char) {
  if (!state.editingScenario) return;
  const chars = [...(state.editingScenario.characters || [])];
  if (chars.find(c => c.id === char.id)) return;
  chars.push(char);
  await _saveScenarioChars(chars);
  renderScenarioChars(chars);
  $('#modal-char-picker').classList.add('hidden');
}

async function removeCharFromScenario(charId) {
  if (!state.editingScenario) return;
  const chars = state.editingScenario.characters.filter(c => c.id !== charId);
  await _saveScenarioChars(chars);
  renderScenarioChars(chars);
}

async function _saveScenarioChars(chars) {
  const sc = collectScenarioForm();
  sc.id = state.editingScenario.id;
  sc.characters = chars;
  await api.updateScenario(sc.id, sc);
  state.editingScenario = sc;
}

// ============================================================
// KOBOLD SETTINGS
// ============================================================
async function loadKoboldSettings() {
  const s = await api.getKoboldSettings();
  $('#set-url').value = s.base_url;
  $('#set-ctx').value = s.max_context_length;
}

async function saveKoboldSettings() {
  const s = {
    base_url: $('#set-url').value.trim(),
    max_context_length: parseInt($('#set-ctx').value) || 0,
    max_tokens: 350,
    temperature: 0.82,
    top_p: 0.92,
    top_k: 40,
    rep_pen: 1.1,
    rep_pen_range: 360,
  };
  await api.setKoboldSettings(s);
  await checkKobold();
  addMessage('system', '✅ LLM settings saved.');
}

// The model's name, and a note when the text is sent to a third party (Oracle's
// leaves_machine, ORACLE_API_PLAN.md D-7).
function koboldLabel(status) {
  const name = status.model ? `${status.model}` : 'Text model';
  return status.leaves_machine ? `${name} · leaves this machine` : name;
}

async function checkKobold() {
  $('#kobold-dot').className = 'dot unknown';
  const status = await api.checkKobold().catch(() => ({ online: false }));
  const dot = $('#kobold-dot');
  const label = $('#kobold-label');
  if (status.online) {
    dot.className = 'dot online';
    label.textContent = koboldLabel(status);
    label.title = [status.engine, status.where, status.version && `v${status.version}`].filter(Boolean).join(' · ');
  } else {
    dot.className = 'dot offline';
    label.textContent = 'Text model offline';
    label.title = status.error || '';
  }
}

// ============================================================
// COMFYUI SETTINGS
// ============================================================
async function checkComfyUI() {
  const dot = $('#comfyui-dot');
  const label = $('#comfyui-label');
  dot.className = 'dot unknown';
  const status = await api.checkComfyUI().catch(() => ({ online: false }));
  if (status.online) {
    dot.className = 'dot online';
    label.textContent = `ComfyUI v${status.version}`;
  } else {
    dot.className = 'dot offline';
    label.textContent = 'ComfyUI offline';
    label.title = status.error || '';
  }
  return status.online;
}

async function loadComfyUISettings() {
  const s = await api.getComfyUISettings().catch(() => null);
  if (!s) return;
  $('#img-url').value = s.base_url || 'http://host.containers.internal:8188';
  $('#img-width').value = s.width || 512;
  $('#img-height').value = s.height || 512;
  $('#img-steps').value = s.steps || 20;
  $('#img-cfg').value = s.cfg_scale || 7;
  $('#img-neg').value = s.negative_prompt || '';

  await Promise.all([
    loadCheckpoints(s.checkpoint),  // also calls applyCheckpointDefaults
    loadSamplersAndSchedulers(s.sampler, s.scheduler),
    loadStyles(s.style),
  ]);
}

async function loadCheckpoints(selectedCheckpoint = '') {
  const sel = $('#img-checkpoint');
  sel.innerHTML = '<option value="">Loading…</option>';
  try {
    const list = await api.listCheckpoints();
    sel.innerHTML = '';
    for (const ck of list) {
      const opt = document.createElement('option');
      opt.value = ck;
      opt.textContent = ck.replace(/\.(safetensors|ckpt|pt)$/i, '');
      if (ck === selectedCheckpoint) opt.selected = true;
      sel.appendChild(opt);
    }
    if (!selectedCheckpoint && list.length) sel.value = list[0];
    if (sel.value) await applyCheckpointDefaults(sel.value);
  } catch (e) {
    sel.innerHTML = `<option value="">ComfyUI offline</option>`;
  }
}

async function loadSamplersAndSchedulers(selSampler = 'euler', selScheduler = 'normal') {
  try {
    const data = await api.listSamplers();
    const samplerSel = $('#img-sampler');
    const schedulerSel = $('#img-scheduler');
    samplerSel.innerHTML = '';
    schedulerSel.innerHTML = '';
    for (const s of data.samplers) {
      const opt = document.createElement('option');
      opt.value = s; opt.textContent = s;
      if (s === selSampler) opt.selected = true;
      samplerSel.appendChild(opt);
    }
    for (const s of data.schedulers) {
      const opt = document.createElement('option');
      opt.value = s; opt.textContent = s;
      if (s === selScheduler) opt.selected = true;
      schedulerSel.appendChild(opt);
    }
  } catch {}
}

async function loadStyles(selectedStyle = 'none') {
  const sel = $('#img-style');
  try {
    const list = await api.listStyles();
    sel.innerHTML = '';
    for (const st of list) {
      const opt = document.createElement('option');
      opt.value = st.id;
      opt.textContent = st.label;
      if (st.id === selectedStyle) opt.selected = true;
      sel.appendChild(opt);
    }
  } catch {}
}

// Apply model-appropriate defaults when the checkpoint changes.
// FLUX:  rename CFG → Guidance, hide negative prompt, set 1024x1024
// SDXL:  set 1024x1024, standard CFG label
// SD1.5: set 512x512, standard CFG label
async function applyCheckpointDefaults(checkpoint) {
  if (!checkpoint) return;
  try {
    const d = await api.getCheckpointDefaults(checkpoint);
    $('#img-steps').value = d.steps;
    $('#img-cfg').value = d.cfg;
    $('#img-width').value = d.width;
    $('#img-height').value = d.height;

    const cfgLabel = $('#img-cfg-label');
    const negLabel = $('#img-neg-label');

    if (d.is_flux) {
      // FLUX: guidance baked into conditioning, no negative prompt used
      cfgLabel.childNodes[0].textContent = 'Guidance';
      negLabel.style.display = 'none';
    } else {
      cfgLabel.childNodes[0].textContent = 'CFG scale';
      negLabel.style.display = '';
    }

    // Update sampler/scheduler selects to match recommended values
    const samplerSel = $('#img-sampler');
    const schedulerSel = $('#img-scheduler');
    if (samplerSel.querySelector(`option[value="${d.sampler}"]`)) samplerSel.value = d.sampler;
    if (schedulerSel.querySelector(`option[value="${d.scheduler}"]`)) schedulerSel.value = d.scheduler;
  } catch {}
}

async function saveComfyUISettings() {
  const s = {
    base_url: $('#img-url').value.trim(),
    checkpoint: $('#img-checkpoint').value,
    style: $('#img-style').value,
    sampler: $('#img-sampler').value,
    scheduler: $('#img-scheduler').value,
    width: parseInt($('#img-width').value) || 512,
    height: parseInt($('#img-height').value) || 512,
    steps: parseInt($('#img-steps').value) || 20,
    cfg_scale: parseFloat($('#img-cfg').value) || 7,
    negative_prompt: $('#img-neg').value,
  };
  await api.setComfyUISettings(s);
  await checkComfyUI();
  addMessage('system', `✅ Image settings saved (${s.checkpoint || 'auto checkpoint'}, ${s.style} style).`);
}

// ============================================================
// EVENT WIRING
// ============================================================
function initEvents() {
  // Sidebar toggle
  $('#sidebar-toggle').onclick = () => $('#sidebar').classList.toggle('collapsed');
  $('#topbar-toggle').onclick = () => $('#sidebar').classList.toggle('collapsed');

  // Sidebar nav
  $$('.snav-btn').forEach(btn => {
    btn.onclick = () => {
      $$('.snav-btn').forEach(b => b.classList.remove('active'));
      $$('.sidebar-panel').forEach(p => p.classList.remove('active'));
      btn.classList.add('active');
      $(`#${btn.dataset.panel}`).classList.add('active');
    };
  });

  initQuestsPanel();

  // KoboldCPP
  $('#kobold-refresh').onclick = checkKobold;

  // New session
  $('#btn-new-session').onclick = openNewSessionModal;

  // New session modal
  $('#btn-ns-create').onclick = confirmNewSession;
  $('#btn-ns-cancel').onclick = () => $('#modal-new-session').classList.add('hidden');
  $('#ns-scenario').addEventListener('change', async () => {
    const id = $('#ns-scenario').value;
    if (!id) {
      $('#ns-preview').classList.add('hidden');
      $('#ns-chars-section').classList.add('hidden');
      return;
    }
    const sc = await api.getScenario(id).catch(() => null);
    if (!sc) return;
    // Description preview
    $('#ns-preview-desc').textContent = sc.description || '';
    $('#ns-preview').classList.toggle('hidden', !sc.description);
    // Character checkboxes
    const charList = $('#ns-char-list');
    charList.innerHTML = '';
    for (const c of (sc.characters || [])) {
      const lbl = document.createElement('label');
      lbl.className = 'ns-char-check';
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.value = c.id;
      cb.checked = true;
      lbl.appendChild(cb);
      lbl.appendChild(document.createTextNode(c.name + (c.is_player ? ' ⚔' : '')));
      charList.appendChild(lbl);
    }
    $('#ns-chars-section').classList.toggle('hidden', !(sc.characters?.length));
  });
  $('#ns-name').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); confirmNewSession(); }
  });

  // Generate / image / undo
  $('#btn-generate').onclick = generate;
  $('#btn-image').onclick = generateImage;
  $('#btn-undo').onclick = undoLast;
  $('#btn-event').onclick = sceneEvent;
  $('#btn-continue').onclick = () => generate({ cont: true });
  $('#btn-draft').onclick = draftInput;

  // Enter to generate (Shift+Enter for newline)
  $('#story-input').addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      generate();
    }
  });

  // Clear story
  $('#btn-clear-story').onclick = async () => {
    if (!state.sessionId) return;
    if (!confirm('Clear all messages in this session?')) return;
    await api.clearMessages(state.sessionId);
    state.session.messages = [];
    $('#story-content').innerHTML = '';
    renderSessionMessages(state.session);
  };

  // Scenario library panel
  $('#btn-new-scenario-lib').onclick = newScenarioInLib;
  $('#btn-save-scenario-lib').onclick = saveScenarioToLib;
  $('#btn-delete-scenario-lib').onclick = deleteScenarioFromLib;
  $('#btn-close-scenario-editor').onclick = closeScenarioEditor;

  // Temperature slider
  $('#sc-temp').oninput = () => {
    $('#sc-temp-val').textContent = parseFloat($('#sc-temp').value).toFixed(2);
  };

  // Character library
  $('#btn-new-char-lib').onclick = () => openLibCharEditor(null);
  $('#btn-save-char-lib').onclick = saveLibChar;
  $('#btn-delete-char-lib').onclick = deleteLibChar;
  $('#btn-close-char-lib').onclick = () => {
    $('#char-lib-editor').classList.add('hidden');
    state.editingCharId = null;
    charEditorImage = null;
    $$('#char-lib-list .scenario-lib-item').forEach(el => el.classList.remove('active'));
  };
  $('#btn-char-gen-img').onclick = generateCharPortrait;
  $('#btn-char-regen-img').onclick = generateCharPortrait;

  // Visual builder — live preview on any field change
  for (const field of _CV_FIELDS) {
    const el = $(`#cv-${field}`);
    if (el) el.addEventListener('change', _updateAppearancePreview);
  }
  $('#cv-extra').addEventListener('input', _updateAppearancePreview);
  $('#btn-char-clear-img').onclick = () => {
    charEditorImage = null;
    _showCharImagePreview(null);
  };

  // Scenario character assignment
  $('#btn-assign-char-to-sc').onclick = openCharPicker;
  $('#btn-char-picker-cancel').onclick = () => $('#modal-char-picker').classList.add('hidden');

  // KoboldCPP settings
  $('#btn-save-settings').onclick = saveKoboldSettings;

  // ComfyUI settings
  $('#btn-save-img-settings').onclick = saveComfyUISettings;
  $('#comfyui-refresh').onclick = async () => {
    await checkComfyUI();
    await loadCheckpoints($('#img-checkpoint').value);
  };
  $('#btn-reload-checkpoints').onclick = () => loadCheckpoints($('#img-checkpoint').value);
  $('#img-checkpoint').addEventListener('change', () => applyCheckpointDefaults($('#img-checkpoint').value));

  // When the URL changes, offer to reload checkpoints
  $('#img-url').addEventListener('change', async () => {
    await api.setComfyUISettings({ base_url: $('#img-url').value.trim() }).catch(() => {});
    await checkComfyUI();
    await loadCheckpoints();
  });

  // RPG sheet
  $('#btn-rpg-sheet').onclick = () => {
    if (state.session?.rpg_stats) {
      renderRPGSheet(state.session.rpg_stats);
      $('#modal-rpg').classList.remove('hidden');
    }
  };
  $('#btn-rpg-close').onclick = () => $('#modal-rpg').classList.add('hidden');

  // Image prompt modal — shared by story image and character portrait
  $('#btn-img-prompt-confirm').onclick = () => {
    const prompt = $('#img-prompt-edit').value.trim();
    const mode = $('#modal-img-prompt').dataset.mode;
    $('#modal-img-prompt').classList.add('hidden');
    $('#modal-img-prompt').dataset.mode = '';
    if (!prompt) return;
    if (mode === 'portrait') _doGenerateCharPortrait(prompt);
    else _doGenerateImage(prompt);
  };
  $('#btn-img-prompt-cancel').onclick = () => $('#modal-img-prompt').classList.add('hidden');
  $('#img-prompt-edit').addEventListener('keydown', e => {
    if (e.key === 'Enter' && e.ctrlKey) {
      e.preventDefault();
      $('#btn-img-prompt-confirm').click();
    }
  });

  // Close modals on backdrop click
  $$('.modal').forEach(m => {
    m.onclick = e => { if (e.target === m) m.classList.add('hidden'); };
  });
}

// ============================================================
// INIT
// ============================================================
async function init() {
  initEvents();
  setMode('story');
  // Run status checks and setting loads in parallel
  await Promise.all([
    checkKobold(),
    checkComfyUI(),
    loadKoboldSettings(),
    loadComfyUISettings(),
    loadSessionList(),
    loadScenarioLibrary(),
    loadCharacterLibrary(),
    initPantheon(),
  ]);
}

document.addEventListener('DOMContentLoaded', init);


// ============================================================
// NARRATIVE ENGINE — QUESTS PANEL
//
// Arcs are session-scoped, like relationships: one adventure, one set of arcs.
// Every route below is nested under the open session, and completing a quest
// moves the same Relationship the strip at the top of the story renders.
// ============================================================
state.quests = { world: null, givers: [], arc: null, busy: 0, error: null };

const BEAT_NAMES = ['You', 'Need', 'Go', 'Search', 'Find', 'Take', 'Return', 'Change'];

function _questsBase() {
  return `/api/sessions/${state.sessionId}`;
}

// Depth-counted, because these operations nest: revealNextBeat -> openArc, and
// recordOutcome -> openArc -> loadQuestsPanel. A plain boolean let the inner
// call clear the flag while the outer one was still running.
function _questsBusy(on, label) {
  state.quests.busy = Math.max(0, state.quests.busy + (on ? 1 : -1));
  const busy = state.quests.busy > 0;
  $$('#panel-quests button').forEach(b => { b.disabled = busy; });
  if (on && label) $('#world-summary').textContent = label;
  // Whatever happened — success, failure, or a throw on the way — the progress
  // label must not outlive the work it describes.
  if (!busy) renderWorld();
}

function resetQuestsPanel() {
  state.quests = { world: null, givers: [], arc: null, busy: 0, error: null };
  $('#arc-view').classList.add('hidden');
  $('#questgiver-list').innerHTML = '';
  const hasScenario = !!(state.session && state.session.scenario);
  $('#quests-empty').classList.toggle('hidden', hasScenario);
  $('#quests-body').classList.toggle('hidden', !hasScenario);
  if (hasScenario) $('#world-summary').textContent = 'Not loaded yet.';
}

async function loadQuestsPanel() {
  // Deliberately NOT gated on `busy`: this is called from inside busy blocks to
  // refresh after work finishes, and a busy guard here made a successful
  // furnish look like a hang — the request returned 200 and the panel kept
  // showing "Furnishing the world…" forever. Concurrent clicks are already
  // prevented by disabling the buttons.
  if (!state.sessionId || !state.session?.scenario) return;
  try {
    const [world, givers] = await Promise.all([
      api.get(`${_questsBase()}/world`),
      api.get(`${_questsBase()}/quest-givers`),
    ]);
    state.quests.world = world;
    state.quests.givers = givers;
    state.quests.error = null;
    renderWorld();
    renderQuestGivers();
  } catch (e) {
    // Held in state, not written straight to the DOM: _questsBusy(false)
    // re-renders on the way out and would otherwise wipe the message.
    state.quests.error = e.message;
    renderWorld();
  }
}

function renderWorld() {
  const w = state.quests.world;
  const el = $('#world-summary');
  if (state.quests.error) {
    el.innerHTML = `<div class="quests-gap">${escHtml(state.quests.error)}</div>`;
    return;
  }
  if (!w) { el.textContent = 'Not loaded yet.'; return; }
  const counts = `${w.locations.length} places · ${w.npcs.length} people · ` +
                 `${w.creatures.length} creatures · ${w.items.length} things`;
  const gaps = w.gaps.length
    ? `<div class="quests-gap">Quests will fall back to templates: ${
        w.gaps.map(escHtml).join('; ')}</div>`
    : '';
  el.innerHTML = `<div>${escHtml(counts)}</div>${gaps}` +
    (w.authored ? '' : '<div class="quests-gap">This world has no places of its own. ' +
                       'Furnish it to give quests somewhere to happen.</div>');
}

function renderQuestGivers() {
  const el = $('#questgiver-list');
  const givers = state.quests.givers || [];
  if (!givers.length) {
    el.innerHTML = '<div class="quests-note">No quest givers. Tick “Quest giver” on a ' +
                   'character in this scenario to give them an arc.</div>';
    return;
  }
  el.innerHTML = '';
  for (const g of givers) {
    const item = document.createElement('div');
    item.className = 'qg-item';
    const status = g.arc_id
      ? `<span class="qg-status">${escHtml(g.arc_status || 'active')}</span>`
      : (g.ready ? '' : `<span class="qg-status warn">needs ${escHtml(g.missing.join(', '))}</span>`);
    item.innerHTML = `<div class="qg-name">${escHtml(g.name)}${status}</div>`;

    const btn = document.createElement('button');
    btn.className = 'btn-sm';
    btn.textContent = g.arc_id ? 'Open arc' : 'Plan arc';
    btn.disabled = !g.ready;
    btn.onclick = () => g.arc_id ? openArc(g.arc_id) : startArc(g.character_id, g.name);
    item.appendChild(btn);
    el.appendChild(item);
  }
}

async function generateWorld() {
  const authored = state.quests.world?.authored;
  if (authored && !confirm('Replace this world\'s places, factions, creatures and items?')) return;
  _questsBusy(true, 'Furnishing the world…');
  try {
    const r = await api.post(`${_questsBase()}/world/generate`, { overwrite: !!authored });
    state.session = await api.getSession(state.sessionId);
    await loadQuestsPanel();
    if (r.warnings?.length) console.warn('worldgen:', r.warnings);
  } catch (e) {
    state.quests.error = `Generation failed: ${e.message}`;
  } finally {
    _questsBusy(false);
  }
}

async function startArc(characterId, name) {
  _questsBusy(true, `Planning ${name}'s arc…`);
  try {
    state.quests.arc = await api.post(`${_questsBase()}/arcs`, { character_id: characterId });
    renderArc();
    await loadQuestsPanel();
  } catch (e) {
    alert(`Could not plan the arc:\n${e.message}`);
  } finally {
    _questsBusy(false);
  }
}

async function openArc(arcId) {
  _questsBusy(true, 'Loading arc…');
  try {
    state.quests.arc = await api.get(`${_questsBase()}/arcs/${arcId}`);
    renderArc();
  } catch (e) {
    alert(e.message);
  } finally {
    _questsBusy(false);
  }
}

function renderArc() {
  const arc = state.quests.arc;
  const view = $('#arc-view');
  if (!arc) { view.classList.add('hidden'); return; }
  view.classList.remove('hidden');
  $('#arc-title').textContent = `${arc.name} — beat ${arc.current_beat}/${arc.arc_length}`;

  const done = new Set(arc.ledger.map(e => e.beat));
  $('#arc-skeleton').innerHTML = (arc.skeleton || []).map(s => {
    const cls = done.has(s.beat) ? 'done' : (s.beat === arc.current_beat ? 'current' : '');
    return `<div class="arc-beat ${cls}">
      <span class="arc-beat-n">${s.beat}</span>
      <span class="arc-beat-name">${escHtml(s.name)}</span>
      <span class="arc-beat-intent">${escHtml(s.intent)}</span>
    </div>`;
  }).join('');

  renderCurrentBeat();
}

function renderCurrentBeat() {
  const arc = state.quests.arc;
  const el = $('#arc-current');
  if (arc.status !== 'active') {
    el.innerHTML = `<div class="quests-note">This arc is ${escHtml(arc.status)}.</div>`;
    return;
  }

  const quests = (arc.quests && arc.quests[String(arc.current_beat)]) || [];
  if (!quests.length) {
    el.innerHTML = '';
    const btn = document.createElement('button');
    btn.className = 'btn-primary full-width';
    btn.textContent = `Write beat ${arc.current_beat} — ${BEAT_NAMES[arc.current_beat - 1]}`;
    btn.onclick = revealNextBeat;
    el.appendChild(btn);
    return;
  }

  el.innerHTML = quests.map(q => {
    const objectives = q.objectives.map(o =>
      `<li><span class="obj-verb ${escHtml(o.verb)}">${escHtml(o.verb)}</span> ` +
      `${escHtml(o.target_name)}${o.count > 1 ? ` ×${o.count}` : ''} ` +
      `<span class="obj-where">at ${escHtml(o.location_name)}</span></li>`).join('');
    const settled = q.outcome
      ? `<div class="quest-outcome ${escHtml(q.outcome)}">${escHtml(q.outcome)}</div>`
      : `<div class="quest-actions" data-quest="${escHtml(q.quest_id)}">
           <button class="btn-sm" data-outcome="completed">Completed</button>
           <button class="btn-sm" data-outcome="failed">Failed</button>
           <button class="btn-sm" data-outcome="abandoned">Abandoned</button>
         </div>`;
    const fallback = q.generated_by === 'template'
      ? '<span class="quest-flag" title="Generation failed; a template quest stands in">template</span>' : '';
    return `<div class="quest-card">
      <div class="quest-title">${escHtml(q.title)}${fallback}</div>
      <div class="quest-hook">${escHtml(q.hook)}</div>
      <ul class="quest-objectives">${objectives}</ul>
      ${settled}
    </div>`;
  }).join('');

  el.querySelectorAll('.quest-actions button').forEach(btn => {
    btn.onclick = () => recordOutcome(
      btn.parentElement.dataset.quest, btn.dataset.outcome);
  });
}

async function revealNextBeat() {
  const arc = state.quests.arc;
  _questsBusy(true, `Writing beat ${arc.current_beat}…`);
  try {
    await api.get(`${_questsBase()}/arcs/${arc.arc_id}/next`);
    await openArc(arc.arc_id);
  } catch (e) {
    alert(`Could not write the quest:\n${e.message}`);
  } finally {
    _questsBusy(false);
  }
}

async function recordOutcome(questId, outcome) {
  const arc = state.quests.arc;
  _questsBusy(true);
  try {
    const r = await api.post(`${_questsBase()}/arcs/${arc.arc_id}/events`,
                             { quest_id: questId, outcome });
    // An arc event moves the session relationship; keep the strip honest.
    if (Object.keys(r.relationship_deltas || {}).length) await loadRelationships(state.sessionId);
    await openArc(arc.arc_id);
    await loadQuestsPanel();
  } catch (e) {
    alert(e.message);
  } finally {
    _questsBusy(false);
  }
}

async function replanCurrentArc() {
  const arc = state.quests.arc;
  const reason = prompt('What changed in the world?',
                        'The plan no longer fits what has happened.');
  if (reason === null) return;
  _questsBusy(true, `Replanning from beat ${arc.current_beat}…`);
  try {
    state.quests.arc = await api.post(`${_questsBase()}/arcs/${arc.arc_id}/replan`,
                                      { from_beat: arc.current_beat, reason });
    renderArc();
  } catch (e) {
    alert(e.message);
  } finally {
    _questsBusy(false);
  }
}

async function deleteCurrentArc() {
  const arc = state.quests.arc;
  if (!confirm(`Delete ${arc.name}'s arc? Their quests and history go with it.`)) return;
  await api.del(`${_questsBase()}/arcs/${arc.arc_id}`);
  state.quests.arc = null;
  $('#arc-view').classList.add('hidden');
  await loadQuestsPanel();
}

function initQuestsPanel() {
  $('#ce-questgiver').onchange = _toggleQuestGiverFields;
  $('#btn-generate-world').onclick = generateWorld;
  $('#btn-refresh-quests').onclick = loadQuestsPanel;
  $('#btn-arc-replan').onclick = replanCurrentArc;
  $('#btn-arc-delete').onclick = deleteCurrentArc;
  $('#btn-arc-close').onclick = () => {
    state.quests.arc = null;
    $('#arc-view').classList.add('hidden');
  };
  // Load on first reveal rather than on session open — planning an arc costs a
  // model call, so nothing here should happen until the panel is looked at.
  document.querySelector('.snav-btn[data-panel="panel-quests"]')
    .addEventListener('click', () => {
      resetQuestsPanel();
      loadQuestsPanel();
    });
}
