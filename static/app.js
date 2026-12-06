/* SHORTWAVE · KO — dashboard client */
(() => {
  const $ = (id) => document.getElementById(id);
  const el = {
    sourceSeg: $('sourceSeg'), preset: $('preset'), server: $('server'), port: $('port'),
    freq: $('freq'), mode: $('mode'), lang: $('lang'), seconds: $('seconds'),
    secLabel: $('secLabel'), toggle: $('toggle'), toggleText: $('toggleText'),
    signalVal: $('signalVal'), signalFill: $('signalFill'), eq: $('eq'),
    feed: $('feed'), empty: $('empty'), feedSub: $('feedSub'),
    statusPill: $('statusPill'), statusText: $('statusText'), statusDot: $('statusDot'),
    conn: $('conn'), connDot: $('connDot'), connText: $('connText'),
    clearBtn: $('clearBtn'), exportBtn: $('exportBtn'), toast: $('toast'), tip: $('tip'),
    monitorBtn: $('monitorBtn'), monitorText: $('monitorText'), volume: $('volume'),
    scanBtn: $('scanBtn'), scanBadge: $('scanBadge'), scanBand: $('scanBand'),
    scanStep: $('scanStep'), scanBar: $('scanBar'), scanList: $('scanList'),
  };

  const S = {
    source: 'kiwi', running: false, presets: { kiwi: {}, websdr: {} },
    chunks: [], ws: null, retries: 0, wantScroll: true,
    monitor: true, scanning: false, scanPoints: [], scanTotal: 0, scanDone: false,
  };

  /* ───────── websocket ───────── */
  function connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    S.ws = ws;
    ws.onopen = () => { S.retries = 0; setConn('ok', '연결됨'); };
    ws.onclose = () => {
      setConn('bad', '재연결 중');
      S.retries++;
      setTimeout(connect, Math.min(4000, 600 * S.retries));
    };
    ws.onerror = () => setConn('bad', '오류');
    ws.onmessage = (e) => {
      let msg; try { msg = JSON.parse(e.data); } catch (_) { return; }
      handle(msg);
    };
  }

  function send(obj) {
    if (S.ws && S.ws.readyState === 1) S.ws.send(JSON.stringify(obj));
  }

  function setConn(state, text) {
    el.conn.className = 'conn ' + (state || '');
    el.connText.textContent = text;
  }

  /* ───────── messages ───────── */
  function handle(msg) {
    switch (msg.type) {
      case 'state': {
        S.running = !!msg.running;
        if (msg.config && msg.config.source) S.source = msg.config.source;
        if (msg.kiwi_presets) S.presets.kiwi = msg.kiwi_presets;
        if (msg.websdr_presets) S.presets.websdr = msg.websdr_presets;
        if (msg.config) applyConfig(msg.config);
        syncSourceUI();
        populatePresets();
        renderRunning();
        if (S.running) {
          if (S.monitor) audioStart();
        } else {
          audioStop();
        }
        break;
      }
      case 'status': setStatus(msg.text, S.running ? 'busy' : ''); break;
      case 'level': updateLevel(msg); break;
      case 'chunk': addChunk(msg); break;
      case 'scan': handleScan(msg); break;
      case 'error': toast(msg.message); setStatus('오류', 'busy'); break;
      case 'pong': break;
    }
  }

  function applyConfig(c) {
    if (c.server) el.server.value = c.server;
    if (c.port) el.port.value = c.port;
    if (c.freq) el.freq.value = c.freq;
    if (c.mode) el.mode.value = c.mode;
    if (c.lang) el.lang.value = c.lang;
    if (c.seconds) setSeconds(c.seconds);
  }

  function setStatus(text, cls) {
    el.statusText.textContent = text || '대기 중';
    el.statusPill.className = 'status-pill ' + (cls || '');
  }

  function renderRunning() {
    el.toggle.classList.toggle('running', S.running);
    el.toggleText.textContent = S.running ? '수신 중지' : '수신 시작';
    el.toggle.querySelector('.btn-ico').textContent = S.running ? '■' : '▶';
    el.eq.classList.toggle('live', S.running);
    if (S.running) setStatus(el.statusText.textContent === '대기 중' ? '연결 중…' : el.statusText.textContent, 'busy');
    else setStatus('대기 중', '');
  }

  /* ───────── source / presets ───────── */
  function syncSourceUI() {
    el.sourceSeg.dataset.active = S.source;
    [...el.sourceSeg.querySelectorAll('button')].forEach((b) =>
      b.classList.toggle('active', b.dataset.source === S.source));
    el.tip.textContent = S.source === 'kiwi'
      ? 'receiverbook.de 의 KiwiSDR 을 골라 주파수를 입력하세요.'
      : 'WebSDR 은 공식 웹 클라이언트를 브라우저로 열어 오디오를 캡처합니다.';
  }

  function populatePresets() {
    const list = S.presets[S.source] || {};
    const cur = el.preset.value;
    el.preset.innerHTML = '';
    const opt0 = document.createElement('option');
    opt0.value = '';
    opt0.textContent = '— 직접 입력 —';
    el.preset.appendChild(opt0);
    Object.entries(list).forEach(([name, p]) => {
      const o = document.createElement('option');
      o.value = name;
      o.textContent = `${name}  ·  ${p.server}:${p.port}`;
      el.preset.appendChild(o);
    });
    if (cur && list[cur]) el.preset.value = cur;
    // 비어 있으면 첫 프리셋으로 기본값 채우기
    if (!el.server.value.trim() && Object.keys(list).length) {
      const first = Object.entries(list)[0];
      el.preset.value = first[0];
      el.server.value = first[1].server;
      el.port.value = first[1].port;
    }
  }

  el.preset.addEventListener('change', () => {
    const list = S.presets[S.source] || {};
    const p = list[el.preset.value];
    if (p) { el.server.value = p.server; el.port.value = p.port; }
  });

  el.sourceSeg.addEventListener('click', (e) => {
    const b = e.target.closest('button[data-source]');
    if (!b) return;
    S.source = b.dataset.source;
    syncSourceUI();
    el.preset.value = '';
    populatePresets();
    if (!el.port.value || el.port.value === '8073' || el.port.value === '8901') {
      el.port.value = S.source === 'kiwi' ? 8073 : 8901;
    }
  });

  /* ───────── range / bands ───────── */
  function setSeconds(v) {
    el.seconds.value = v;
    el.secLabel.textContent = v + '초';
    const pct = ((v - 10) / 50) * 100;
    el.seconds.style.setProperty('--pct', pct + '%');
  }
  el.seconds.addEventListener('input', () => setSeconds(el.seconds.value));
  setSeconds(el.seconds.value);

  document.querySelectorAll('.bands button').forEach((b) => {
    b.addEventListener('click', () => { el.freq.value = b.dataset.f; });
  });

  /* ───────── start / stop ───────── */
  el.toggle.addEventListener('click', () => {
    if (S.running) { audioStop(); send({ action: 'stop' }); return; }
    const server = el.server.value.trim();
    const freq = parseFloat(el.freq.value);
    const port = parseInt(el.port.value) || (S.source === 'kiwi' ? 8073 : 8901);
    if (!server) { toast('수신기 호스트를 입력하세요.'); el.server.focus(); return; }
    if (!freq || freq < 100 || freq > 30000) { toast('주파수는 100~30000 kHz 범위로 입력하세요.'); el.freq.focus(); return; }
    if (S.monitor) audioStart();
    send({
      action: 'start',
      config: {
        source: S.source, server, port, freq,
        mode: el.mode.value, seconds: parseInt(el.seconds.value),
        lang: el.lang.value,
      },
    });
    setStatus('시작 중…', 'busy');
  });

  el.freq.addEventListener('keydown', (e) => { if (e.key === 'Enter') el.toggle.click(); });

  /* ───────── signal meter ───────── */
  function updateLevel(msg) {
    let val = '—', pct = 0;
    if (msg.rssi != null) {
      val = `${msg.rssi.toFixed(1)} dBm`;
      pct = clamp(((msg.rssi + 112) / 48) * 100, 2, 100);
    } else if (msg.dbfs != null) {
      val = `${msg.dbfs.toFixed(1)} dBFS`;
      pct = clamp(((msg.dbfs + 55) / 55) * 100, 2, 100);
    }
    el.signalVal.textContent = val;
    el.signalFill.style.width = pct + '%';
  }
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

  /* ───────── feed ───────── */
  function addChunk(c) {
    S.chunks.push(c);
    if (el.empty) el.empty.style.display = 'none';
    const card = document.createElement('article');
    card.className = 'card';

    const meta = document.createElement('div');
    meta.className = 'card-meta';

    const time = document.createElement('span');
    time.className = 'time'; time.textContent = c.time || '';
    meta.appendChild(time);

    if (c.language) {
      const lang = document.createElement('span');
      lang.className = 'lang';
      lang.textContent = (c.language || '??').toUpperCase();
      const hue = hueFor(c.language);
      lang.style.color = `hsl(${hue} 90% 72%)`;
      lang.style.background = `hsl(${hue} 90% 60% / .10)`;
      lang.style.borderColor = `hsl(${hue} 90% 60% / .30)`;
      meta.appendChild(lang);
    }
    const dur = document.createElement('span');
    dur.className = 'dur'; dur.textContent = `${c.seconds ?? '—'}s`;
    meta.appendChild(dur);

    if (c.rssi != null) {
      const r = document.createElement('span');
      r.className = 'rssi'; r.textContent = `${c.rssi.toFixed(1)} dBm`;
      meta.appendChild(r);
    }

    if (c.audio) {
      const play = document.createElement('button');
      play.className = 'play'; play.title = '이 구간 다시 듣기'; play.textContent = '▶';
      play.addEventListener('click', () => {
        const a = new Audio(c.audio);
        play.textContent = '⏸';
        a.onended = () => (play.textContent = '▶');
        a.play().catch(() => (play.textContent = '▶'));
      });
      meta.appendChild(play);
    }
    if (c.korean) {
      const copy = document.createElement('button');
      copy.className = 'copy'; copy.textContent = '복사';
      copy.addEventListener('click', () => {
        navigator.clipboard.writeText(c.korean).then(() => {
          copy.textContent = '복사됨'; setTimeout(() => (copy.textContent = '복사'), 1200);
        });
      });
      meta.appendChild(copy);
    }
    card.appendChild(meta);

    if (c.original) {
      const o = document.createElement('p');
      o.className = 'orig'; o.textContent = c.original;
      card.appendChild(o);
    }
    const ko = document.createElement('p');
    ko.className = 'ko';
    ko.textContent = c.korean || (c.original ? '(번역 없음)' : '(음성 없음 — 잡음/음악)');
    if (!c.korean) ko.style.color = 'var(--muted2)';
    card.appendChild(ko);

    const nearBottom = el.feed.scrollHeight - el.feed.scrollTop - el.feed.clientHeight < 160;
    el.feed.appendChild(card);
    if (nearBottom || S.chunks.length === 1) el.feed.scrollTo({ top: el.feed.scrollHeight, behavior: 'smooth' });

    if (c.korean) setStatus('번역 완료', 'live');
    el.feedSub.textContent = `${S.chunks.length}개 구간 수신 · 원문과 한국어 번역`;
  }

  function hueFor(s) {
    let h = 0;
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
    return 160 + (h % 140); // cyan~violet 계열
  }

  /* ───────── clear / export ───────── */
  el.clearBtn.addEventListener('click', () => {
    S.chunks = [];
    el.feed.querySelectorAll('.card').forEach((n) => n.remove());
    if (el.empty) el.empty.style.display = '';
    el.feedSub.textContent = '원문과 한국어 번역이 순서대로 쌓입니다.';
    el.signalVal.textContent = '—'; el.signalFill.style.width = '0%';
  });

  el.exportBtn.addEventListener('click', () => {
    if (!S.chunks.length) { toast('내보낼 자막이 없습니다.'); return; }
    const blob = new Blob([JSON.stringify(S.chunks, null, 2)], { type: 'application/json' });
    const a = document.createElement('a');
    const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
    a.href = URL.createObjectURL(blob);
    a.download = `shortwave-ko-${stamp}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
  });

  /* ───────── 원음 재생 (WebSocket PCM → Web Audio) ───────── */
  const A = { ac: null, gain: null, ws: null, on: false, nextT: 0, rate: 48000, vol: 0.8 };
  window.__audio = A;   // 상태 확인용 (재생 중이면 nextT 가 증가)

  function audioInit() {
    if (!A.ac) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      A.ac = new AC();
      A.gain = A.ac.createGain();
      A.gain.gain.value = A.vol;
      A.gain.connect(A.ac.destination);
    }
    if (A.ac.state === 'suspended') A.ac.resume().catch(() => {});
  }

  function audioStart() {
    audioInit();
    if (!A.ac) return;
    A.on = true;
    if (!A.ws || A.ws.readyState > 1) {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws';
      const ws = new WebSocket(`${proto}://${location.host}/ws/listen`);
      ws.binaryType = 'arraybuffer';
      ws.onmessage = (e) => {
        if (typeof e.data === 'string') {
          try {
            const m = JSON.parse(e.data);
            if (m.type === 'rate') { A.rate = m.rate || 48000; A.nextT = 0; }
          } catch (_) {}
          return;
        }
        playFrame(e.data);
      };
      ws.onclose = () => { if (A.ws === ws) A.ws = null; };
      A.ws = ws;
    }
    setMonitorUI(true);
  }

  function audioStop() {
    if (A.ws) { try { A.ws.close(); } catch (_) {} A.ws = null; }
    A.nextT = 0;
    A.on = false;
  }

  function playFrame(buf) {
    if (!A.ac || !A.on) return;
    const i16 = new Int16Array(buf);
    if (!i16.length) return;
    const f32 = new Float32Array(i16.length);
    for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 32768;
    const ab = A.ac.createBuffer(1, f32.length, A.rate || 48000);
    ab.copyToChannel(f32, 0);
    const src = A.ac.createBufferSource();
    src.buffer = ab;
    src.connect(A.gain);
    const now = A.ac.currentTime;
    if (A.nextT < now + 0.06) A.nextT = now + 0.25;   // 버퍼가 비면 살짝 채움
    if (A.nextT > now + 2.0) A.nextT = now + 0.2;     // 너무 앞서면 리셋
    src.start(A.nextT);
    A.nextT += ab.duration;
  }

  function setMonitorUI(on) {
    el.monitorBtn.classList.toggle('active', on);
    el.monitorText.textContent = on ? '원음 켜짐' : '원음 꺼짐';
    el.monitorBtn.querySelector('.mon-ico').textContent = on ? '🔊' : '🔇';
  }

  el.monitorBtn.addEventListener('click', () => {
    S.monitor = !S.monitor;
    if (S.monitor) { audioInit(); if (S.running) audioStart(); setMonitorUI(true); }
    else { audioStop(); setMonitorUI(false); }
  });

  el.volume.addEventListener('input', () => {
    A.vol = Number(el.volume.value) / 100;
    if (A.gain) A.gain.gain.value = A.vol;
  });

  /* ───────── 주파수 스캔 ───────── */
  function startScan() {
    if (S.running) { toast('수신 중에는 스캔할 수 없습니다. 먼저 수신을 중지하세요.'); return; }
    const server = el.server.value.trim();
    if (!server) { toast('수신기 호스트를 먼저 입력하세요.'); return; }
    const port = parseInt(el.port.value) || (S.source === 'kiwi' ? 8073 : 8901);
    S.scanPoints = [];
    S.scanTotal = 0;
    el.scanList.innerHTML = '';
    el.scanBar.style.width = '0%';
    send({
      action: 'scan',
      config: { source: S.source, server, port, band: el.scanBand.value, step: Number(el.scanStep.value) },
    });
  }

  el.scanBtn.addEventListener('click', () => {
    if (S.scanning) { send({ action: 'stop_scan' }); return; }
    startScan();
  });

  function handleScan(msg) {
    if (msg.event === 'start') {
      S.scanning = true;
      S.scanDone = false;
      S.scanTotal = msg.total || 0;
      el.scanBtn.classList.add('running');
      el.scanBtn.textContent = '스캔 중지';
      el.scanBadge.classList.add('live');
      el.scanBadge.textContent = `0/${S.scanTotal}`;
      return;
    }
    if (msg.event === 'progress') {
      const done = msg.done || 0, total = msg.total || S.scanTotal || 1;
      el.scanBar.style.width = Math.min(100, (done / total) * 100) + '%';
      el.scanBadge.textContent = `${done}/${total}`;
      return;
    }
    if (msg.event === 'point') {
      S.scanPoints.push(msg);
      renderScanList();
      return;
    }
    if (msg.event === 'done') {
      S.scanning = false;
      S.scanDone = true;
      S.scanPoints = msg.results || S.scanPoints;
      renderScanList();
      el.scanBar.style.width = '100%';
      el.scanBadge.textContent = `${S.scanPoints.length}개 결과`;
      el.scanBtn.classList.remove('running');
      el.scanBtn.textContent = '다시 스캔';
      toast(`${S.scanPoints.length}개 주파수 스캔 완료 — 목록에서 선택하세요.`);
      return;
    }
    if (msg.event === 'end') {
      S.scanning = false;
      el.scanBtn.classList.remove('running');
      el.scanBadge.classList.remove('live');
      if (!S.scanDone) {
        if (el.scanBtn.textContent === '스캔 중지') el.scanBtn.textContent = '스캔 시작';
        if (S.scanPoints.length) el.scanBadge.textContent = `${S.scanPoints.length}개 결과`;
        else el.scanBadge.textContent = '중지됨';
      }
    }
  }

  function renderScanList() {
    const pts = [...S.scanPoints].sort((a, b) => b.score - a.score);
    el.scanList.innerHTML = '';
    pts.forEach((p) => {
      const b = document.createElement('button');
      b.className = 'scan-item';
      b.dataset.f = p.freq;
      const unit = p.unit === 'dbm' ? 'dBm' : 'S';
      b.innerHTML = `<span class="sf">${p.freq}</span>
        <span class="sbar"><i style="width:${Math.max(2, p.score)}%"></i></span>
        <span class="sv">${p.value} ${unit}</span>`;
      b.addEventListener('click', () => {
        el.freq.value = p.freq;
        toast(`${p.freq} kHz 선택 — 수신 시작을 누르세요.`);
      });
      el.scanList.appendChild(b);
    });
  }

  /* ───────── toast ───────── */
  let toastTimer = null;
  function toast(text) {
    el.toast.textContent = text;
    el.toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.toast.classList.remove('show'), 4200);
  }

  /* ───────── init ───────── */
  syncSourceUI();
  setMonitorUI(S.monitor);
  connect();
})();
