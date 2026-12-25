// S2S test call page. Plain JavaScript, no build step. The keypad digits live only in `keys` until they are sent and are never
// logged, stored or played as a sound.
'use strict';
const $ = (id) => document.getElementById(id);
let ws = null, ctx = null, micStream = null, micNode = null, nextTime = 0, sources = [], keys = [], inCall = false;

function status(t) { $('status').textContent = t; }
function addRow(box, cls, text) {
  const d = document.createElement('div'); d.className = cls; d.textContent = text;
  box.appendChild(d); box.scrollTop = box.scrollHeight;
}
function renderMask() { $('mask').textContent = '●'.repeat(keys.length) || '\u00a0'; }

// ---- keypad
for (const k of ['1','2','3','4','5','6','7','8','9','','0','']) {
  const b = document.createElement('button'); b.textContent = k; b.disabled = true; b.dataset.key = k;
  if (!k) b.style.visibility = 'hidden';
  b.onclick = () => { if (keys.length < 12) { keys.push(k); renderMask(); } };
  $('pad').appendChild(b);
}
$('clear').onclick = () => { keys = []; renderMask(); };
$('send').onclick = () => {
  if (!keys.length || !ws) return;
  ws.send(JSON.stringify({ type: 'dtmf', digits: keys.join('') }));
  addRow($('transcript'), 'muted', `(키패드 ${keys.length}자리 입력)`);
  keys = []; renderMask();
};
$('balance').onclick = () => { if (ws) ws.send(JSON.stringify({ type: 'button', button_id: 'menu_balance' })); };
function setCallUi(on) {
  inCall = on;
  $('start').disabled = on; $('stop').disabled = !on; $('balance').disabled = !on;
  $('clear').disabled = !on; $('send').disabled = !on;
  document.querySelectorAll('#pad button').forEach((b) => (b.disabled = !on));
  $('recbadge').classList.toggle('on', on);
}

// ---- playback (24 kHz PCM16 from the server)
function play(buf) {
  const i16 = new Int16Array(buf), f32 = new Float32Array(i16.length);
  for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;
  const ab = ctx.createBuffer(1, f32.length, 24000); ab.copyToChannel(f32, 0);
  const s = ctx.createBufferSource(); s.buffer = ab; s.connect(ctx.destination);
  const at = Math.max(ctx.currentTime + 0.02, nextTime); s.start(at); nextTime = at + ab.duration;
  sources.push(s); s.onended = () => { sources = sources.filter((x) => x !== s); };
}
function flushPlayback() { for (const s of sources) { try { s.stop(); } catch (e) {} } sources = []; nextTime = 0; }

// ---- the call
async function start() {
  try {
    micStream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  } catch (e) { status('마이크를 사용할 수 없습니다: ' + e.name); return; }
  ctx = new AudioContext({ latencyHint: 'interactive' });
  await ctx.audioWorklet.addModule('/worklet.js');
  micNode = new AudioWorkletNode(ctx, 'mic-processor');
  ctx.createMediaStreamSource(micStream).connect(micNode);          // not connected to the speakers
  $('transcript').textContent = ''; $('events').textContent = '';
  ws = new WebSocket(`ws://${location.host}/ws/call`);
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => { status('연결됨. 통화 준비 중…'); };
  micNode.port.onmessage = (e) => { if (ws && ws.readyState === 1) ws.send(e.data); };
  ws.onmessage = (e) => {
    if (typeof e.data !== 'string') { play(e.data); return; }
    const m = JSON.parse(e.data);
    if (m.type === 'ready') { setCallUi(true); status('통화 중 (녹음 중)'); }
    else if (m.type === 'transcript') addRow($('transcript'), m.speaker === 'customer' ? 'row-c' : 'row-b', (m.speaker === 'customer' ? '고객: ' : '봇: ') + m.text);
    else if (m.type === 'interrupted') { flushPlayback(); addRow($('events'), 'muted', '— 끼어들기: 재생 중단 —'); }
    else if (m.type === 'event') {
      const r = m.row, d = r.data || {};
      const brief = d.reply || d.why || d.reason || (d.since_s !== undefined ? d.since_s + ' s' : '') || '';
      addRow($('events'), '', `${r.type}  turn ${r.turn}  ${brief}`);
    }
    else if (m.type === 'handoff') { status('상담원 연결'); }
    else if (m.type === 'ending') { status(m.reason === 'cap' ? '사용 한도에 가까워 통화를 마칩니다' : '통화 시간이 다 되어 마칩니다'); }
    else if (m.type === 'error') { status('오류: ' + m.message); }
    else if (m.type === 'ended') { cleanup('통화 종료 (' + m.reason + ')'); }
  };
  ws.onclose = () => cleanup('연결 종료');
  ws.onerror = () => status('연결 오류');
}
function cleanup(msg) {
  setCallUi(false); keys = []; renderMask(); flushPlayback();
  if (micStream) { micStream.getTracks().forEach((t) => t.stop()); micStream = null; }
  if (micNode) { micNode.disconnect(); micNode = null; }
  if (ctx) { ctx.close(); ctx = null; }
  ws = null; status(msg); loadCalls(); loadConfig();
}
$('start').onclick = start;
$('stop').onclick = () => { if (ws) { ws.send(JSON.stringify({ type: 'hangup' })); } };

// ---- recent calls
async function loadCalls() {
  const calls = await (await fetch('/api/calls')).json();
  const tb = $('calls'); tb.textContent = '';
  for (const c of calls) {
    const tr = document.createElement('tr');
    const when = c.started ? new Date(c.started * 1000).toLocaleString('ko-KR') : c.id;
    const cells = [when, c.duration_s != null ? c.duration_s.toFixed(0) + '초' : '-',
      c.abnormal ? '비정상 종료' : (c.active ? '진행 중' : (c.reason || c.status || '')),
      c.cost_usd != null ? '$' + c.cost_usd.toFixed(3) : '-'];
    cells.forEach((t, i) => { const td = document.createElement('td'); td.textContent = t; if (i === 2 && c.abnormal) td.className = 'bad'; tr.appendChild(td); });
    const tdA = document.createElement('td');
    if (c.files.includes('call.wav') || c.files.includes('customer.wav')) {
      const a = document.createElement('audio'); a.controls = true; a.preload = 'none';
      a.src = `/api/calls/${c.id}/${c.files.includes('call.wav') ? 'call.wav' : 'customer.wav'}`; tdA.appendChild(a);
    }
    tr.appendChild(tdA);
    const tdF = document.createElement('td');
    for (const f of ['transcript.jsonl', 'events.jsonl']) if (c.files.includes(f)) {
      const l = document.createElement('a'); l.href = `/api/calls/${c.id}/${f}`; l.target = '_blank'; l.textContent = f.split('.')[0] + ' '; tdF.appendChild(l);
    }
    tr.appendChild(tdF); tb.appendChild(tr);
  }
}
async function loadConfig() {
  const c = await (await fetch('/api/config')).json();
  $('demoAcc').textContent = c.demo_customer.account_last4; $('demoPin').textContent = c.demo_customer.pin;
  $('spend').textContent = `S2S-2 사용액 $${c.spent_usd.toFixed(3)} / 한도 $${c.cap_usd.toFixed(2)}`;
}
$('refresh').onclick = loadCalls;
renderMask(); loadConfig(); loadCalls();
