/* ================= 基础 ================= */
const $ = id => document.getElementById(id);
let STATE = {};
let refreshVersion = 0;
let refreshing = 0;
let connectionLost = false;
let savingPresets = false;
let savingPrefs = 0;

function toast(msg, type=''){
  const t = $('toast');
  t.textContent = msg;
  t.className = 'show ' + type;
  clearTimeout(t._t);
  t._t = setTimeout(()=>{ t.className=''; }, 2400);
}

async function api(path, body, signal){
  // 让服务端拒绝旧窗口在换房后提交的操作。
  if (['/api/danmaku/send','/api/listen/start','/api/listen/config','/api/loop/start','/api/repeat/start'].includes(path)) {
    body = {room_id: STATE.room_id || 0, ...body};
  }
  const opt = body === undefined ? {} : {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify(body)
  };
  const r = await fetch(path, {...opt, signal, cache:'no-store'});
  if(!r.ok){
    let m = '请求失败';
    try{ m = (await r.json()).message || m; }catch(e){}
    throw new Error(m);
  }
  const data = await r.json();
  if(data.ok === false){
    const error = new Error(data.message || '操作失败');
    error.rejected = true;
    throw error;
  }
  return data;
}

function esc(s){ return String(s).replace(/[&<>"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
function fmt(n){ return n >= 10000 ? (n/10000).toFixed(1)+'万' : String(n); }

/* ================= 状态 ================= */
async function refresh(){
  refreshing++;
  const version = ++refreshVersion;
  try{
    const state = await api('/api/status');
    if(version !== refreshVersion) return;
    if(state.room_id !== STATE.room_id || state.logged_in !== STATE.logged_in || state.uname !== STATE.uname) resetEmoticons();
    STATE = state;
    connectionLost = false;
    render();
  }catch(e){
    if(version !== refreshVersion || connectionLost) return;
    connectionLost = true;
    toast('无法读取状态，请检查本地服务', 'err');
  }finally{
    refreshing--;
  }
}

function render(){
  const lb = $('loginBadge');
  if(STATE.logged_in){
    lb.className = 'badge on';
    lb.textContent = STATE.uname ? `已登录 · ${STATE.uname}` : '已登录';
    lb.style.cursor = 'default';
    lb.onclick = null;
    $('btnLogout').style.display = '';
  }else{
    lb.className = 'badge off';
    lb.textContent = '扫码登录';
    lb.style.cursor = 'pointer';
    lb.onclick = openLogin;
    $('btnLogout').style.display = 'none';
  }

  if(STATE.room_id){
    $('roomName').textContent = STATE.anchor || '未知主播';
    $('roomTitle').textContent = STATE.room_title ? '· ' + STATE.room_title : '';
    $('roomId').textContent = '#' + (STATE.short_id || STATE.room_id);
    $('roomLive').innerHTML = STATE.room_live == null ? '<span class="badge">查询中</span>' : STATE.room_live === 1
      ? `<span class="badge live">直播中 ${STATE.room_online?fmt(STATE.room_online):''}</span>`
      : '<span class="badge">未开播</span>';
  }else{
    $('roomName').textContent = '未识别直播间';
    $('roomTitle').textContent = '';
    $('roomId').textContent = '';
    $('roomLive').innerHTML = '';
  }

  if(!savingPresets) renderPresets(STATE.presets || []);

  $('loopBadge').className = 'badge ' + (STATE.loop_running ? 'on' : 'off');
  $('loopBadge').textContent = STATE.loop_running ? '运行中' : '已停止';
  $('btnLoopStart').disabled = STATE.loop_running;
  $('btnLoopStop').disabled = !STATE.loop_running;
  $('loopStat').textContent = STATE.loop_running
    ? `已发 ${STATE.loop_count}/${STATE.limit || 10} 条` : '';
  if(!savingPrefs && !STATE.loop_running && STATE.loop_interval && document.activeElement !== $('loopInterval')){
    $('loopInterval').value = STATE.loop_interval;
  }
  if(!savingPrefs && STATE.auto_interval && document.activeElement !== $('autoInterval')){
    $('autoInterval').value = STATE.auto_interval;
  }
  const lc = STATE.listen_cfg || {};
  if(!savingPrefs && lc.threshold && document.activeElement !== $('lisThreshold')){
    $('lisThreshold').value = lc.threshold;
  }
  if(!savingPrefs && lc.cooldown && document.activeElement !== $('lisCooldown')){
    $('lisCooldown').value = lc.cooldown;
  }

  // 自动发送（和悬浮窗共用同一个状态，两边都会同步）
  $('autoBadge').className = 'badge ' + (STATE.repeat_running ? 'on' : 'off');
  $('autoBadge').textContent = STATE.repeat_running ? '运行中' : '已停止';
  $('btnAutoStart').disabled = STATE.repeat_running;
  $('btnAutoStop').disabled = !STATE.repeat_running;
  $('autoInfo').textContent = STATE.repeat_running
    ? `已发 ${STATE.repeat_count}/${STATE.limit || 10} 条` : '';

  if(STATE.room_id) loadEmoOptions();
  loadHistory();
}

/* ================= 预设 ================= */
const checked = new Set();
let presets = [];
let lastPresetKey = '';

function renderPresets(list){
  presets = list;
  const box = $('presetList');
  const key = JSON.stringify(list);
  if(key === lastPresetKey && box.children.length) return;
  lastPresetKey = key;

  if(!list.length){
    box.innerHTML = '<span class="chip empty">暂无预设</span>';
    return;
  }
  box.innerHTML = list.map((t,i)=>`
    <span class="chip" data-i="${i}">
      <input type="checkbox" data-check="${i}" ${checked.has(t)?'checked':''}>
      <span class="txt">${esc(t)}</span>
      <span class="x" data-del="${i}">×</span>
    </span>`).join('');

  box.querySelectorAll('.chip').forEach(el=>{
    el.addEventListener('click', ev=>{
      const i = +el.dataset.i;
      if(ev.target.dataset.del !== undefined){ ev.stopPropagation(); removePreset(i); return; }
      if(ev.target.dataset.check !== undefined) return;
      sendDanmaku(list[i]);
    });
  });
  box.querySelectorAll('input[data-check]').forEach(cb=>{
    cb.addEventListener('change', ()=>{
      const t = list[+cb.dataset.check];
      cb.checked ? checked.add(t) : checked.delete(t);
    });
  });
}

async function savePresets(arr){
  if(savingPresets) return false;
  savingPresets = true;
  $('btnAddPreset').disabled = true;
  try{
    const r = await api('/api/presets', {presets: arr});
    ++refreshVersion;
    STATE.presets = r.presets;
    for(const text of checked) if(!r.presets.includes(text)) checked.delete(text);
    renderPresets(r.presets);
    return true;
  }catch(e){
    toast(e.message,'err');
    return false;
  }finally{
    savingPresets = false;
    $('btnAddPreset').disabled = false;
  }
}

function removePreset(i){
  const arr = presets.slice();
  arr.splice(i,1);
  savePresets(arr);
}

$('btnAddPreset').onclick = async ()=>{
  const v = $('newPreset').value.trim();
  if(!v) return;
  if(presets.includes(v)){ toast('该预设已存在'); return; }
  if(await savePresets([...presets, v]) && $('newPreset').value.trim() === v){
    $('newPreset').value = '';
  }
};
$('newPreset').addEventListener('keydown', e=>{ if(e.key==='Enter' && !e.isComposing) $('btnAddPreset').click(); });

/* ================= 发送 ================= */
function updateCounter(){
  const n = Array.from($('msg').value).length;
  $('counter').textContent = `${n}/20`;
  $('counter').className = 'counter' + (n>20?' over':'');
}

async function sendDanmaku(text){
  text = (text||'').trim();
  if($('btnSend').disabled) return;
  if(!text){ toast('请输入弹幕内容','err'); return; }
  if(Array.from(text).length > 20){ toast('弹幕最多 20 个字','err'); return; }
  if(!STATE.logged_in){ toast('请先点击顶部登录','err'); return; }
  if(!STATE.room_id){ toast('请先识别直播间','err'); return; }
  try{
    $('btnSend').disabled = true;
    const r = await api('/api/danmaku/send', {text});
    toast(r.message, r.ok ? 'ok' : 'err');
    if(r.ok) refresh();
  }catch(e){ toast(e.message,'err'); }
  finally{ $('btnSend').disabled = false; }
}

$('btnSend').onclick = ()=> sendDanmaku($('msg').value);
$('msg').addEventListener('keydown', e=>{
  if(e.key === 'Enter' && !e.isComposing){ e.preventDefault(); sendDanmaku($('msg').value); }
});
$('msg').addEventListener('input', updateCounter);

/* ================= 直播间 ================= */
$('btnDetect').onclick = async ()=>{
  const b = $('btnDetect');
  const label = b.lastChild;
  const text = label.nodeValue;
  b.disabled = true;
  label.nodeValue = '识别中…';
  try{
    const r = await api('/api/room/detect', {});
    toast(`已识别：${r.anchor||''} ${r.short_id}`,'ok');
    await refresh();
  }catch(e){ toast(e.message,'err'); }
  finally{ b.disabled = false; label.nodeValue = text; }
};

$('btnManual').onclick = async ()=>{
  const v = $('manualInput').value.trim();
  if(!v){ toast('请输入链接或房间号','err'); return; }
  if($('btnManual').disabled) return;
  $('btnManual').disabled = true;
  try{
    const r = await api('/api/room/set', {input:v});
    toast(`已设定：${r.anchor||''} ${r.short_id}`,'ok');
    if($('manualInput').value.trim() === v) $('manualInput').value = '';
    await refresh();
  }catch(e){ toast(e.message,'err'); }
  finally{ $('btnManual').disabled = false; }
};
$('manualInput').addEventListener('keydown', e=>{
  if(e.key==='Enter' && !e.isComposing && !e.defaultPrevented){
    e.preventDefault();
    $('btnManual').click();
  }
});

/* ================= 表情 ================= */
let emoPackages = [];
let lastEmo = null;
let emoRequest = null;
let emoRoom = 0;

function resetEmoticons(){
  if(emoRequest) emoRequest.controller.abort();
  emoRequest = null;
  emoRoom = 0;
  emoPackages = [];
  ++listenVersion;
  lastEmoKey = '';
  $('streambox').innerHTML = '<div class="streamempty">暂无弹幕</div>';
  $('emoChips').replaceChildren();
  $('emoChips').style.display = 'none';
  lastEmo = null;
  $('emoPanel').classList.remove('show');
  $('emoGrid').replaceChildren();
  $('emoTabs').replaceChildren();
  $('lisEmo').innerHTML = '<option value="">选表情</option>';
}

// 弹出层和选项列表共享同一次请求。切换房间或登录态后丢弃旧结果。
async function loadEmoOptions(){
  const room = STATE.room_id;
  if(!room) return false;
  if(emoRoom === room) return true;
  if(emoRequest) return emoRequest.promise;
  const controller = new AbortController();
  const request = {controller};
  emoRequest = request;
  request.promise = api('/api/emoticons?room_id=' + encodeURIComponent(room), undefined, controller.signal)
    .then(r => {
      if(emoRequest !== request || room !== STATE.room_id) return false;
      emoPackages = r.packages || [];
      const sel = $('lisEmo');
      sel.innerHTML = '<option value="">选表情</option>' +
        emoPackages.map(p =>
          '<optgroup label="' + esc(p.pkg) + '">' +
          p.items.map(e => '<option value="' + esc(e.unique) + '">' + esc(e.name) + '</option>').join('') +
          '</optgroup>').join('');
      emoRoom = room;
      renderEmo(0);
      return true;
    })
    .catch(error => {
      if(emoRequest === request){
        $('emoGrid').innerHTML = '<div class="emo-loading">加载失败：' + esc(error.message) + '</div>';
      }
      return false;
    })
    .finally(() => {
      if(emoRequest === request) emoRequest = null;
    });
  return request.promise;
}

async function loadEmoticons(){
  if(emoRoom !== STATE.room_id){
    $('emoGrid').innerHTML = '<div class="emo-loading">正在加载表情…</div>';
    await loadEmoOptions();
  }
}

function renderEmo(idx){
  const tabs = $('emoTabs');
  tabs.innerHTML = emoPackages.map((p,i)=>
    `<div class="emo-tab ${i===idx?'active':''}" data-i="${i}">${esc(p.pkg)}</div>`).join('');
  tabs.querySelectorAll('.emo-tab').forEach(t=>{
    // 必须阻止冒泡：重建 DOM 后点击目标已不在文档里，会被"点空白关闭"误判
    t.onclick = (ev)=>{ ev.stopPropagation(); renderEmo(+t.dataset.i); };
  });
  const pkg = emoPackages[idx];
  if(!pkg){ $('emoGrid').innerHTML = '<div class="emo-loading">没有表情</div>'; return; }
  $('emoGrid').innerHTML = pkg.items.map((e,i)=>
    `<div class="emo-item" data-i="${i}" title="${esc(e.name)}">
       <img src="${esc(e.url)}" loading="lazy" alt="${esc(e.name)}">
     </div>`).join('');
  $('emoGrid').querySelectorAll('.emo-item').forEach(el=>{
    el.onclick = ()=> sendEmoji(pkg.items[+el.dataset.i]);
  });
}

async function sendEmoji(e){
  if(!STATE.logged_in){ toast('请先点击顶部登录','err'); return; }
  if(!STATE.room_id){ toast('请先识别直播间','err'); return; }
  lastEmo = e;   // 记住它，自动发送时可以直接用
  try{
    // msg 填表情名，emoticon_unique 填编号，两个都要
    const r = await api('/api/danmaku/send', {emoticon: e.unique, emo_content: e.name});
    toast(r.ok ? `已发送表情 ${e.name}` : r.message, r.ok ? 'ok' : 'err');
    if(r.ok) $('emoPanel').classList.remove('show');
  }catch(err){ toast(err.message,'err'); }
}

$('btnEmo').onclick = async (ev)=>{
  ev.stopPropagation();
  if(!STATE.room_id){ toast('请先识别直播间','err'); return; }
  const p = $('emoPanel');
  const willShow = !p.classList.contains('show');
  p.classList.toggle('show');
  if(willShow) await loadEmoticons();
};

document.addEventListener('click', e=>{
  const p = $('emoPanel');
  if(p.classList.contains('show') && !p.contains(e.target) && !$('btnEmo').contains(e.target)){
    p.classList.remove('show');
  }
});

/* ================= 弹幕监听 ================= */
let listenVersion = 0;
let lastEmoKey = '';

async function refreshListen(){
  const version = ++listenVersion;
  try{
    const st = await api('/api/listen/status');
    if(version !== listenVersion || (st.room_id && st.room_id !== STATE.room_id)) return;
    const on = st.running;
    $('listenBadge').className = 'badge ' + (on ? 'on' : 'off');
    $('listenBadge').textContent = on ? '监听中' : '未开启';
    $('btnListenStart').disabled = on;
    $('btnListenStop').disabled = !on;
    $('listenRate').textContent = on
      ? `${st.rate} 条 / ${st.window.toFixed(0)} 秒 · 累计 ${st.total}`
      : '';
    $('listenAuto').textContent = !on && !st.auto_count ? '' : st.auto_count
      ? `已跟发 ${st.auto_count}/${st.limit || 10} 条`
      : (st.mode === 'echo' ? '跟发：复读文字'
        : st.mode === 'echo_emoticon' ? '跟发：复读表情'
        : st.emoticon ? '跟发：固定表情' : '');
    $('streamCount').textContent = st.total ? `累计 ${st.total} 条` : '';
    // 阈值/冷却由用户自己控制，不用后端值覆盖（避免刚改完又被刷回去）
    // 冷却同理，交给用户自己填
    // 收集到的表情（别人在这直播间发成功的，格式一定对）
    const chips = $('emoChips');
    const emos = st.emoticons || [];
    const emoKey = JSON.stringify([STATE.room_id,emos]);
    if(emoKey !== lastEmoKey){
      lastEmoKey = emoKey;
      if(emos.length){
        chips.style.display = '';
        chips.innerHTML = '<span class="hint" style="flex:none">可用表情</span>' +
          emos.map(e=>`<span class="ec" data-u="${esc(e.unique)}" data-c="${esc(e.content)}" title="${esc(e.unique)}">${esc(e.name || e.content)}<span class="n">${e.count}</span></span>`).join('');
        const forRoom = STATE.room_id || 0;
        chips.querySelectorAll('.ec').forEach(el=>{
          el.onclick = async ()=>{
            try{
              const r = await api('/api/danmaku/send',
                                   {room_id:forRoom, emoticon: el.dataset.u, emo_content: el.dataset.c});
              toast(r.ok ? '表情已发送' : r.message, r.ok ? 'ok' : 'err');
            }catch(e){ toast(e.message,'err'); }
          };
        });
      }else{
        chips.style.display = 'none';
      }
    }

    // 弹幕流
    const box = $('streambox');
    if(box.style.display !== 'none'){
      const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
      box.innerHTML = (st.stream || []).map(l=>`<div>${esc(l)}</div>`).join('')
        || '<div class="streamempty">暂无弹幕</div>';
      if(atBottom) box.scrollTop = box.scrollHeight;
    }
  }catch(e){}
}

// 跟发方式切换：复读 / 固定文字 / 固定表情
function updateListenModeUI(){
  const m = $('lisMode').value;
  $('lisText').style.display = m === 'text' ? '' : 'none';
  $('lisEmo').style.display = m === 'emoticon' ? '' : 'none';
  if(m === 'echo'){
    $('lisThLabel').textContent = '10 秒内同一条出现';
    $('lisThUnit').textContent = '次就跟发';
  }else if(m === 'echo_emoticon'){
    $('lisThLabel').textContent = '10 秒内同一个表情出现';
    $('lisThUnit').textContent = '次就跟发';
  }else{
    $('lisThLabel').textContent = '10 秒内超过';
    $('lisThUnit').textContent = '条自动跟发';
  }
  // 阈值数值不动，完全由用户自己填
}

$('btnListenStart').onclick = async ()=>{
  if(!STATE.room_id){ toast('请先识别直播间','err'); return; }
  const mode = $('lisMode').value;
  const th = Math.max(2, parseInt($('lisThreshold').value)||3);
  const cd = Math.max(10, parseInt($('lisCooldown').value)||60);
  const one = $('lisText').value.trim();
  const emo = $('lisEmo').value;
  const texts = one ? [one] : (presets || []);
  if(mode === 'text' && !texts.length){
    toast('请输入固定文字或添加预设','err'); return;
  }
  if(mode === 'emoticon' && !emo){ toast('请选择表情','err'); return; }
  try{
    await api('/api/listen/start', {window: 10, threshold: th, cooldown: cd,
                                    texts, emoticon: mode === 'emoticon' ? emo : '', mode});
    const desc = mode === 'echo' ? `同一条出现 ${th} 次就复读`
               : mode === 'echo_emoticon' ? `同一个表情出现 ${th} 次就复读`
               : mode === 'emoticon' ? '固定表情'
               : '固定文字';
    toast(`监听已开启：${desc}，冷却 ${cd} 秒`, 'ok');
    refreshListen();
  }catch(e){ toast(e.message,'err'); }
};

$('btnListenStop').onclick = async ()=>{
  try{ await api('/api/listen/stop', {}); toast('监听已停止'); refreshListen(); }
  catch(e){ toast(e.message,'err'); }
};

// 参数改动实时同步到正在运行的监听（不用停止再开）
// 记住上次填的监听参数，重开页面不用重填
function saveListenCfg(){
  try{
    localStorage.setItem('bili_listen_cfg', JSON.stringify({
      th: $('lisThreshold').value,
      cd: $('lisCooldown').value,
      mode: $('lisMode').value,
      text: $('lisText').value,
    }));
  }catch(e){}
}
function loadListenCfg(){
  try{
    const s = JSON.parse(localStorage.getItem('bili_listen_cfg') || '{}');
    if(s.th) $('lisThreshold').value = s.th;
    if(s.cd) $('lisCooldown').value = s.cd;
    if(s.mode) $('lisMode').value = s.mode;
    if(s.text) $('lisText').value = s.text;
  }catch(e){}
}

async function syncListenConfig(){
  saveListenCfg();
  if($('listenBadge').textContent !== '监听中') return;
  const mode = $('lisMode').value;
  const th = Math.max(2, parseInt($('lisThreshold').value)||3);
  const cd = Math.max(10, parseInt($('lisCooldown').value)||60);
  const one = $('lisText').value.trim();
  const emo = $('lisEmo').value;
  const texts = one ? [one] : (presets || []);
  if(mode === 'text' && !texts.length) return;
  if(mode === 'emoticon' && !emo) return;
  try{
    await api('/api/listen/config', {window:10, threshold:th, cooldown:cd,
                                     texts, emoticon: mode === 'emoticon' ? emo : '', mode});
    const desc = mode === 'echo' ? `复读文字（同一条 ${th} 次）`
               : mode === 'echo_emoticon' ? `复读表情（同一个 ${th} 次）`
               : mode === 'emoticon' ? '发表情' : '发文字';
    toast(`已改为${desc}`, 'ok');
  }catch(e){ toast(e.message,'err'); }
}
$('lisThreshold').addEventListener('change', syncListenConfig);
$('lisCooldown').addEventListener('change', syncListenConfig);
$('lisText').addEventListener('change', syncListenConfig);
$('lisEmo').addEventListener('change', syncListenConfig);
$('lisMode').addEventListener('change', ()=>{
  updateListenModeUI();
  syncListenConfig();
});
loadListenCfg();
updateListenModeUI();

// 看过的直播间：最近的排前面
let histSig = '';
let historyVersion = 0;
async function loadHistory(){
  const version = ++historyVersion;
  try{
    const r = await api('/api/room/history');
    if(version !== historyVersion) return;
    const items = (r.items || []).slice(0, 10);
    const sig = JSON.stringify([items.map(h => [h.room_id, h.anchor]), r.current]);
    if(sig === histSig) return;      // 没变化就不重绘，避免闪烁
    histSig = sig;
    if(!items.length){ $('histRow').style.display = 'none'; return; }
    $('histRow').style.display = 'flex';
    $('histList').innerHTML = items.map(h => {
      const on = String(h.room_id) === String(r.current) ? ' on' : '';
      const label = h.anchor || ('房间 ' + h.room_id);
      return `<button class="hist-chip${on}" data-rid="${h.room_id}" title="房间 ${h.room_id}">${esc(label)}</button>`;
    }).join('');
    $('histList').querySelectorAll('.hist-chip').forEach(b => {
      b.onclick = () => switchRoom(+b.dataset.rid, b.textContent);
    });
  }catch(e){}
}

async function switchRoom(rid, name){
  try{
    await api('/api/room/set', {input: String(rid)});
    toast(`已切到 ${name}`, 'ok');
    await refresh();
  }catch(e){ toast(e.message, 'err'); }
}

$('btnHistClear').onclick = async ()=>{
  try{
    await api('/api/room/history/clear', {});
    histSig = '';
    loadHistory();
    toast('已清空浏览记录');
  }catch(e){ toast(e.message, 'err'); }
};


// tab 切换
document.querySelectorAll('.tab[data-tab]').forEach(t=>{
  t.onclick = ()=>{
    document.querySelectorAll('.tab[data-tab]').forEach(x=>x.classList.remove('active'));
    t.classList.add('active');
    const isStream = t.dataset.tab === 'stream';
    $('streambox').style.display = isStream ? '' : 'none';
    $('logbox').style.display = isStream ? 'none' : '';
    if(isStream) refreshListen(); else refreshLogs();
  };
});

/* ================= 轮播 ================= */
$('btnLoopStart').onclick = async ()=>{
  if(!STATE.logged_in){ toast('请先扫码登录', 'err'); return; }
  if(!STATE.room_id){ toast('请先识别直播间','err'); return; }
  const items = presets.filter(t=>checked.has(t));
  if(items.some(t=>Array.from(t).length>20)){ toast('勾选的文案超过 20 个字','err'); return; }
  if(!items.length){ toast('请勾选至少一条预设','err'); return; }
  const interval = Math.max(5, parseInt($('loopInterval').value)||15);
  try{
    await api('/api/loop/start', {interval, items});
    toast(`轮播开始：${items.length} 条 / ${interval} 秒`,'ok');
    refresh();
  }catch(e){ toast(e.message,'err'); }
};
$('btnLoopStop').onclick = async ()=>{
  try{ await api('/api/loop/stop', {}); toast('已停止'); refresh(); }
  catch(e){ toast(e.message,'err'); }
};
$('loopInterval').addEventListener('change', ()=>{
  $('loopInterval').value = Math.max(5, parseInt($('loopInterval').value)||15);
});

/* 自动发送：文字或表情都能循环发，和悬浮窗共用同一套状态 */
$('btnAutoStart').onclick = async ()=>{
  if(!STATE.logged_in){ toast('请先扫码登录', 'err'); return; }
  if(!STATE.room_id){ toast('请先识别直播间','err'); return; }
  const t = $('msg').value.trim();
  if(Array.from(t).length > 20){ toast('弹幕最多 20 个字','err'); return; }
  const selected = lastEmo;
  const emo = t ? '' : (selected ? selected.unique : '');
  if(!t && !emo){
    toast('请输入文字或选择表情','err');
    return;
  }
  const iv = Math.max(5, parseInt($('autoInterval').value)||10);
  try{
    await api('/api/repeat/start', {
      text: t, emoticon: emo, interval: iv,
      emo_name: emo ? selected.name : ''
    });
    toast(emo ? `开始循环发「${selected.name}」，${iv} 秒一次`
              : `开始循环发这段文字，${iv} 秒一次`, 'ok');
    refresh();
  }catch(e){ toast(e.message,'err'); }
};
$('btnAutoStop').onclick = async ()=>{
  try{ await api('/api/repeat/stop', {}); toast('已停止'); refresh(); }
  catch(e){ toast(e.message,'err'); }
};
$('autoInterval').addEventListener('change', ()=>{
  $('autoInterval').value = Math.max(5, parseInt($('autoInterval').value)||10);
});

/* ================= 悬浮窗（原生半透明窗口） ================= */
async function openFloat(){
  try{
    const r = await api('/api/float', {});
    if(r.ok) toast('悬浮窗已打开，拖标题栏可移动','ok');
    else toast(r.message || '打开失败','err');
  }catch(e){ toast(e.message,'err'); }
}

$('btnFloat').onclick = openFloat;

/* ================= 登录 ================= */
let loginRequest = null;
let pollTimer = null;

async function openLogin(){
  if($('loginMask').classList.contains('show')) return;
  $('loginMask').classList.add('show');
  $('btnCloseLogin').focus();
  await newQR();
}

function cancelQR(){
  clearTimeout(pollTimer);
  if(loginRequest) loginRequest.abort();
  loginRequest = null;
}

function closeLogin(){
  cancelQR();
  $('loginMask').classList.remove('show');
  $('qrTarget').replaceChildren();
  $('loginBadge').focus();
}

function qrRetry(message, label = '二维码不可用'){
  cancelQR();
  $('qrStatus').textContent = message;
  const hint = $('qrbox').querySelector('.mask-layer span');
  if(hint) hint.textContent = label;
  $('qrbox').classList.add('expired');
}

async function newQR(){
  cancelQR();
  const controller = new AbortController();
  const {signal} = controller;
  loginRequest = controller;
  $('qrbox').classList.remove('expired');
  $('qrStatus').textContent = '正在获取二维码…';
  const target = $('qrTarget');
  target.replaceChildren();
  let data;
  try{
    data = await api('/api/login/qr', {}, signal);
    if(signal.aborted) return;
    if(data.qr){
      const image = document.createElement('img');
      image.alt = '登录二维码';
      image.src = data.qr;
      target.append(image);
    }else if(data.url && typeof QRCode !== 'undefined'){
      new QRCode(target, {text:data.url, width:172, height:172, correctLevel:QRCode.CorrectLevel.M});
    }else{
      throw new Error('二维码组件加载失败');
    }
    $('qrStatus').textContent = '请用哔哩哔哩 App 扫码';
  }catch(error){
    if(!signal.aborted) qrRetry('获取失败：' + error.message);
    return;
  }

  // 上一次请求返回后再安排下次查询，刷新和关闭会同时取消计时器及在途请求。
  let failures = 0;
  async function poll(){
    try{
      const r = await api('/api/login/poll', {key:data.key}, signal);
      if(signal.aborted) return;
      failures = 0;
      if(r.code === 0){
        closeLogin();
        toast(r.uname ? '已登录 · ' + r.uname : '登录成功', 'ok');
        refresh();
        return;
      }
      if(r.code === 86038){
        qrRetry('请刷新二维码后重新扫码', '二维码已过期');
        return;
      }
      $('qrStatus').textContent = r.code === 86090 ? '已扫码，请在手机上确认' : '等待扫码…';
    }catch(error){
      if(signal.aborted) return;
      if(error.rejected || ++failures >= 3){
        qrRetry('登录失败：' + error.message);
        return;
      }
      $('qrStatus').textContent = '连接异常，正在重试…';
    }
    pollTimer = setTimeout(poll, 2000);
  }
  pollTimer = setTimeout(poll, 2000);
}

$('loginBadge').onclick = openLogin;
$('btnRefreshQR').onclick = newQR;
$('btnCloseLogin').onclick = closeLogin;
$('loginMask').addEventListener('click', e => {
  if(e.target === $('loginMask')) closeLogin();
});

$('btnLogout').onclick = async ()=>{
  try{
    await api('/api/logout', {});
    toast('已退出登录');
    refresh();
  }catch(e){ toast(e.message,'err'); }
};

/* ================= 日志 ================= */
async function refreshLogs(){
  try{
    const r = await api('/api/logs');
    const box = $('logbox');
    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
    box.innerHTML = r.logs.map(l=>{
      let cls = '';
      if(/成功|已发送/.test(l)) cls='ok';
      else if(/失败|错误|出错|拒绝|频繁/.test(l)) cls='bad';
      return `<div class="${cls}">${esc(l)}</div>`;
    }).join('');
    if(atBottom) box.scrollTop = box.scrollHeight;
  }catch(e){}
}

/* ================= 表情包抓取 ================= */
const GIF_FIELDS = {
  keyword: 'gifKeyword', target: 'gifTarget', pages: 'gifPages',
  gap: 'gifGap', batch: 'gifBatch', rest: 'gifRest',
};
let gifTimer = null;
let gifVersion = 0;
let gifCommand = false;
const editedGifFields = new Set();
for(const id of Object.values(GIF_FIELDS)){
  $(id).addEventListener('input', () => editedGifFields.add(id));
}

async function loadGifDefaults(){
  try{
    const {gif} = await api('/api/gif/defaults');
    for(const [key, id] of Object.entries(GIF_FIELDS)){
      if(!editedGifFields.has(id) && gif?.[key] != null) $(id).value = gif[key];
    }
  }catch(e){ toast('无法读取抓取设置', 'err'); }
}

function gifParams(){
  const params = {};
  for(const [key, id] of Object.entries(GIF_FIELDS)){
    const field = $(id);
    if(key === 'keyword'){
      params.keyword = field.value.trim();
      continue;
    }
    if(!field.value.trim() || !field.reportValidity()){
      field.focus();
      toast('请检查抓取参数', 'err');
      return null;
    }
    params[key] = Number(field.value);
  }
  return params;
}

let lastGifResultKey = '';
function renderGifResults(list){
  const key = JSON.stringify(list || []);
  if(key === lastGifResultKey) return;
  lastGifResultKey = key;
  const box = $('gifGrid');
  if(!list || !list.length){
    box.innerHTML = '<div class="gifempty">还没有抓取结果</div>';
    return;
  }
  box.innerHTML = list.map(r=>{
    const p = '/api/gif/file?p=' + encodeURIComponent(r.file);
    return `<div class="gifcell" data-p="${esc(p)}" title="${esc(r.comment||'')}">
      <img src="${p}" loading="lazy" alt="">
      <span class="lk">${Number(r.like)||0}</span>
    </div>`;
  }).join('');
  box.querySelectorAll('.gifcell').forEach(c=>{
    c.onclick = ()=>{
      $('gifBigImg').src = c.dataset.p;
      $('gifBig').classList.add('show');
    };
  });
}

function closeGifPreview(){
  $('gifBig').classList.remove('show');
  $('gifBigImg').removeAttribute('src');
}

function renderGifState(s){
  const phase = s.phase || (s.running ? '运行中' : '空闲');
  const completed = phase === '完成';
  const badge = $('gifBadge');
  badge.className = 'badge ' + (s.error || phase === '失败' ? 'bad' : s.running || completed ? 'on' : 'off');
  badge.textContent = phase;
  $('btnGifStart').disabled = gifCommand || !!s.running;
  $('btnGifStop').disabled = gifCommand || !s.running || phase === '停止中';
  $('btnGifOpen').disabled = !s.outdir;

  const pct = s.total ? s.cur / s.total * 100 : 0;
  $('gifBar').style.width = Math.max(0, Math.min(100, completed ? 100 : pct)) + '%';
  let info = '多个关键词可用中文或英文逗号分隔';
  let detail = '';
  if(s.running){
    info = [s.keyword, '已找到 ' + s.cur + '/' + (s.total || '—') + ' 条', Math.round(s.elapsed) + ' 秒'].join(' · ');
    detail = phase === '停止中' ? '正在保存已有结果' : '请保持本地服务运行';
  }else if(phase !== '空闲'){
    const n = s.done || 0;
    const summary = n ? '已保存 ' + n + ' 张' : completed ? '未找到匹配的动图' : '暂无已保存动图';
    info = [s.keyword, summary].filter(Boolean).join(' · ');
    detail = n && s.outdir ? '已保存到：' + s.outdir : '';
  }
  $('gifInfo').textContent = info;
  $('gifStat').textContent = s.error || detail;

  const lb = $('gifLogBox');
  const atBottom = lb.scrollHeight - lb.scrollTop - lb.clientHeight < 30;
  lb.innerHTML = (s.lines || []).map(line=>{
    const cls = /限流|失败|跳过/.test(line) ? 'bad' : /完成|累计/.test(line) ? 'ok' : '';
    return '<div class="' + cls + '">' + esc(line) + '</div>';
  }).join('');
  if(atBottom) lb.scrollTop = lb.scrollHeight;
  if(!s.running) renderGifResults(s.results);
}

async function refreshGif(){
  clearTimeout(gifTimer);
  const version = ++gifVersion;
  try{
    const s = await api('/api/gif/status');
    if(version !== gifVersion) return;
    renderGifState(s);
    if(s.running) gifTimer = setTimeout(refreshGif, 2000);
  }catch(e){
    if(version !== gifVersion) return;
    $('gifStat').textContent = '暂时无法读取抓取状态，正在重试…';
    gifTimer = setTimeout(refreshGif, 4000);
  }
}

async function changeGifJob(action, params){
  if(gifCommand) return;
  gifCommand = true;
  ++gifVersion;
  clearTimeout(gifTimer);
  $('btnGifStart').disabled = $('btnGifStop').disabled = true;
  try{
    await api('/api/gif/' + action, params);
    if(action === 'start'){
      closeGifPreview();
      lastGifResultKey = '';
      $('gifGrid').innerHTML = '<div class="gifempty">正在抓取动图…</div>';
      $('gifLogBox').replaceChildren();
      $('gifLogBox').classList.add('show');
      toast('抓取已启动', 'ok');
    }else{
      toast('已请求停止');
    }
  }catch(e){
    toast(e.message,'err');
  }finally{
    gifCommand = false;
    await refreshGif();
  }
}

$('btnGifStart').onclick = ()=>{
  const params = gifParams();
  if(!params) return;
  if(!params.keyword.split(/[,，]/).some(k => k.trim())){
    toast('请输入关键词','err');
    $('gifKeyword').focus();
    return;
  }
  return changeGifJob('start', params);
};

$('btnGifStop').onclick = ()=> changeGifJob('stop', {});

$('btnGifSave').onclick = async ()=>{
  const gif = gifParams();
  if(!gif) return;
  $('btnGifSave').disabled = true;
  try{
    await api('/api/gif/defaults', {gif});
    toast('已保存默认设置','ok');
  }catch(e){ toast(e.message,'err'); }
  finally{ $('btnGifSave').disabled = false; }
};

$('btnGifOpen').onclick = async ()=>{
  try{
    const r = await api('/api/gif/open');
    if(!r.ok) toast(r.message || '还没有结果','err');
  }catch(e){ toast(e.message,'err'); }
};

$('btnGifLog').onclick = ()=>{
  $('gifLogBox').classList.toggle('show');
};

$('gifBig').onclick = closeGifPreview;
document.addEventListener('keydown', e=>{
  if(e.key !== 'Escape') return;
  if($('gifBig').classList.contains('show')) closeGifPreview();
  else if($('loginMask').classList.contains('show')) closeLogin();
  else $('emoPanel').classList.remove('show');
});

/* ================= 记住数字参数 ================= */
let pendingSave = Promise.resolve();
function savePrefs(event){
  const field = event.target;
  if(!field.reportValidity() || !field.value.trim()) return;
  const value = Number(field.value);
  const patch = {
    loopInterval: {loop_interval: value},
    autoInterval: {auto_interval: value},
    lisThreshold: {listen_cfg: {threshold: value}},
    lisCooldown: {listen_cfg: {cooldown: value}},
  }[field.id];
  // 多个控件连续更改时按顺序写入，忽略上一次保存前发出的状态响应。
  savingPrefs++;
  pendingSave = pendingSave.then(() => api('/api/settings', patch))
    .catch(err => toast('设置保存失败：' + err.message, 'err'))
    .finally(() => { savingPrefs--; ++refreshVersion; });
}
for(const id of ['loopInterval','autoInterval','lisThreshold','lisCooldown']){
  $(id).addEventListener('change', savePrefs);
}

/* ================= 今日弹幕 ================= */
async function loadTodayStats(){
  try{
    const r = await api('/api/stats/today');
    if(!r.ok) return;
    renderTodayStats(r);
  }catch(e){}
}

function renderTodayStats(r){
  const box = $('todayList');
  if(!box) return;
  const items = r.items || [];
  const limit = r.limit || 10;
  if(!items.length){
    box.innerHTML = '<div class="hint">还没有看过的直播间</div>';
    return;
  }
  const af = STATE.autofill || {};
  box.innerHTML = items.map(it => {
    const full = it.count >= limit;
    const canFill = !full && it.live === 0;
    const running = af.running && Number(af.room_id) === Number(it.room_id);
    let action;
    if(running){
      action = `<button class="danger" data-stop="1">停止补满</button>`;
    }else if(canFill){
      action = `<button class="pale" data-fill="${it.room_id}">一键补满</button>`;
    }else{
      action = full ? '<span class="hint">已满</span>' : '';
    }
    return `<div class="today-row">
      <span class="today-name" title="${esc(it.room_title || '')}">${esc(it.anchor || ('房间 ' + it.room_id))}</span>
      <span class="today-count">${it.count}/${limit}</span>
      <span class="today-live ${it.live === 0 ? 'off' : 'on'}">${esc(it.live_text || '')}</span>
      ${action}
    </div>`;
  }).join('');
  box.querySelectorAll('[data-fill]').forEach(b => {
    b.onclick = () => startAutofill(Number(b.dataset.fill));
  });
  box.querySelectorAll('[data-stop]').forEach(b => {
    b.onclick = () => stopAutofill();
  });
}

async function startAutofill(roomId){
  try{
    const r = await api('/api/autofill/start', {room_id: roomId});
    toast(r.ok ? '开始补满：每 60 秒随机发表情，发满 10 条自动停' : (r.message || '启动失败'), r.ok ? 'ok' : 'err');
    refresh(); loadTodayStats();
  }catch(e){ toast(e.message, 'err'); }
}

async function stopAutofill(){
  try{
    await api('/api/autofill/stop', {});
    toast('已停止补满');
    refresh(); loadTodayStats();
  }catch(e){ toast(e.message, 'err'); }
}

/* ================= 视频下载 ================= */
async function refreshVideo(){
  try{
    const r = await api('/api/video/status');
    if(!r.ok) return;
    renderVideo(r);
  }catch(e){}
}

function renderVideo(r){
  const badge = $('videoBadge');
  if(!badge) return;
  const running = !!r.running;
  badge.className = 'badge ' + (running ? 'on' : 'off');
  badge.textContent = running ? '下载中' : (r.status === 'done' ? '已完成' : r.status === 'error' ? '失败' : '空闲');
  $('btnVideoStart').disabled = running;
  $('btnVideoStop').disabled = !running;
  const pct = r.total ? Math.min(100, Math.round(r.done / r.total * 100)) : 0;
  $('videoBar').style.width = pct + '%';
  let info = '';
  if(running){
    info = `${r.title || r.bvid} · ${(r.done / 1048576).toFixed(1)}/${(r.total / 1048576).toFixed(1)} MB (${pct}%)`;
  }else if(r.status === 'done'){
    info = `${r.title} · ${r.message} · ${r.path}`;
  }else if(r.status === 'error'){
    info = '失败：' + (r.message || '');
  }else if(r.status === 'stopped'){
    info = '已停止';
  }
  $('videoInfo').textContent = info;
}

$('btnVideoStart').onclick = async ()=>{
  const url = $('videoUrl').value.trim();
  if(!url){ toast('先粘贴视频链接或 BV 号', 'err'); return; }
  try{
    const r = await api('/api/video/start', {url});
    if(!r.ok){ toast(r.message || '启动失败', 'err'); return; }
    toast('开始下载视频');
    refreshVideo();
  }catch(e){ toast(e.message, 'err'); }
};
$('btnVideoStop').onclick = async ()=>{
  try{
    await api('/api/video/stop', {});
    refreshVideo();
  }catch(e){ toast(e.message, 'err'); }
};
$('btnVideoOpen').onclick = async ()=>{
  try{ await api('/api/video/open', {}); }catch(e){ toast(e.message, 'err'); }
};

/* ================= 启动 ================= */
refresh();
setInterval(() => { if (!refreshing) refresh(); }, 4000);
setInterval(refreshLogs, 2500);
setInterval(refreshListen, 1500);
setInterval(loadTodayStats, 15000);
setInterval(refreshVideo, 1500);
refreshLogs();
refreshListen();
loadTodayStats();
refreshVideo();
updateCounter();
loadGifDefaults();
refreshGif();
