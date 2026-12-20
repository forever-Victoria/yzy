/** 应用主逻辑：列表 → 详情 → 各标签页。 */
const state = {
  blocks: [],
  current: null,   // block_id
  detail: null,    // /blocks/{id} 响应
  imuData: null,
  poseData: null,
  poseIndex: 0,
  metrics: null,
  charts: {},
  playback: { ws: null, running: false, chart: null },
};

const $ = (sel) => document.querySelector(sel);

/* ---------------- 列表 ---------------- */
async function loadBlocks() {
  try {
    state.blocks = await API.blocks();
    $('#conn-status').textContent = '后端已连接';
    $('#conn-status').classList.remove('bad');
  } catch (err) {
    $('#conn-status').textContent = `后端连接失败：${err.message}`;
    $('#conn-status').classList.add('bad');
    return;
  }
  renderBlocks();
}

function renderBlocks() {
  const q = ($('#filter').value || '').trim().toUpperCase();
  const list = state.blocks.filter((b) => !q || b.block_id.includes(q) || b.subject_id.includes(q));
  const box = $('#block-list');
  box.innerHTML = '';
  if (!list.length) {
    box.innerHTML = '<p class="muted">没有匹配的实验组。</p>';
    return;
  }
  for (const b of list) {
    const av = b.available;
    const card = document.createElement('div');
    card.className = 'card';
    const tags = [
      ['IMU 原始', av.imu_raw], ['视频', av.video], ['姿态', av.pose_front],
      ['IMU 预处理', av.imu_processed], ['事件表', av.manual_events], ['成员三结果', av.member3],
    ].map(([name, ok]) => `<span class="tag ${ok ? 'ok' : 'miss'}">${name}</span>`).join('');
    card.innerHTML = `
      <h3>${b.block_id}</h3>
      <div class="muted">被试 ${b.subject_id} · ${b.collection_type || '未知类型'}</div>
      <div class="tags">${tags}</div>`;
    card.onclick = () => openBlock(b.block_id);
    box.appendChild(card);
  }
}

/* ---------------- 详情 ---------------- */
async function openBlock(id) {
  state.current = id;
  state.detail = await API.block(id);
  $('#detail-title').textContent = id;
  const meta = state.detail.metadata || {};
  $('#detail-tags').innerHTML = [
    `被试 ${meta.subject_id || id.split('_')[0]}`,
    `支撑腿 ${meta.support_leg === 'L' ? '左' : meta.support_leg === 'R' ? '右' : '未知'}`,
    `距离 ${meta.target_distance_cm ? meta.target_distance_cm + ' cm' : '未知'}`,
    `状态 ${meta.status || '未知'}`,
  ].map((s) => `<span class="tag">${s}</span>`).join('');
  $('#view-list').classList.add('hidden');
  $('#view-detail').classList.remove('hidden');
  switchTab('overview');
}

function backToList() {
  stopPlayback();
  state.current = null;
  state.detail = null;
  $('#view-detail').classList.add('hidden');
  $('#view-list').classList.remove('hidden');
}

/* ---------------- 标签页 ---------------- */
function switchTab(name) {
  for (const b of document.querySelectorAll('#tabs button')) b.classList.toggle('active', b.dataset.tab === name);
  for (const el of document.querySelectorAll('.tab')) el.classList.add('hidden');
  $(`#tab-${name}`).classList.remove('hidden');
  if (name === 'overview') renderOverview();
  if (name === 'imu') renderImu();
  if (name === 'pose') renderPose();
  if (name === 'events') renderEvents();
  if (name === 'balance') renderBalance();
  if (name === 'modality') renderModality();
  if (name === 'playback') renderPlayback();
}

/* ---------------- 概览 ---------------- */
function renderOverview() {
  const d = state.detail;
  const q = d.quality;
  const meta = d.metadata;
  const el = $('#tab-overview');
  const warn = [];
  if (!q) warn.push('缺少成员二质量报告（quality.json）。');
  else if (!q.views || !Object.values(q.views).every((v) => v.sync && v.sync.reliable))
    warn.push('部分视角的自动同步未通过可靠性筛查，事件对齐可能不可用。');
  if (!meta) warn.push('缺少 metadata.json（原始采集元数据）。');
  if (d.member2_events.every((e) => e.source === 'automatic'))
    warn.push('该组事件全部为自动标注（source=automatic），不是人工真值，分析结论需保守表述。');

  const kv = (title, pairs) => `
    <div class="panel"><h3>${title}</h3>
    <div class="kv">${pairs.filter(Boolean).map(([k, v]) => `<div><span>${k}</span><span>${v ?? '—'}</span></div>`).join('')}</div></div>`;

  el.innerHTML = `
    ${warn.map((w) => `<div class="warn-box">⚠ ${w}</div>`).join('')}
    ${kv('被试与条件', [
      ['被试', meta?.subject_id], ['身高 (cm)', meta?.subject_snapshot?.height_cm],
      ['支撑腿', meta?.support_leg], ['目标距离 (cm)', meta?.target_distance_cm],
      ['预期次数', meta?.expected_trials], ['已完成次数', meta?.completed_trials],
    ])}
    ${kv('IMU 采集质量', q ? [
      ['原始样本数', q.imu?.raw_rows], ['有效样本', q.imu?.valid_rows],
      ['唯一接收时刻', q.imu?.unique_receive_times],
      ['聚合重复帧', q.imu?.duplicate_receive_times],
      ['最大接收间隔 (s)', q.imu?.max_receive_gap_s],
    ] : [['数据', '缺失']])}
    ${q?.views ? Object.entries(q.views).map(([view, v]) => kv(`${view}视频姿态`, [
      ['标称帧率', v.fps_nominal?.toFixed(2)], ['送入识别帧数', v.sampled_frames],
      ['识别成功帧数', v.pose_detected_frames],
      ['识别率', v.sampled_frames ? (100 * v.pose_detected_frames / v.sampled_frames).toFixed(1) + '%' : '—'],
      ['同步相关性', v.sync?.correlation?.toFixed?.(3)],
      ['同步可靠', v.sync?.reliable ? '是' : '否'],
    ])).join('') : ''}
    ${kv('事件表', [
      ['事件行数', d.member2_events.length],
      ['事件来源', [...new Set(d.member2_events.map((e) => e.source))].join(', ') || '无'],
      ['试次数', new Set(d.member2_events.map((e) => e.trial_id)).size],
    ])}`;
}

/* ---------------- 运动信号 ---------------- */
async function renderImu() {
  const id = state.current;
  const sel = $('#imu-channel');
  if (!sel.options.length) {
    const base = await API.imu(id, 'gyro_norm_deg_s', 10);
    for (const ch of base.available_channels) {
      const o = document.createElement('option');
      o.value = ch; o.textContent = ch;
      sel.appendChild(o);
    }
    sel.value = 'gyro_norm_deg_s';
    sel.onchange = renderImu;
  }
  const channel = sel.value || 'gyro_norm_deg_s';
  let data = await API.imu(id, channel, 5000);
  // 仅落地恢复段：以第一个落地事件为起点裁切 3 s
  let markers = [];
  let evRes = null;
  try { evRes = await API.events(id); } catch (err) { /* 无事件 */ }
  if ($('#imu-mode').value === 'stable' && evRes) {
    const firstLanding = Object.values(evRes.aligned_imu_s)
      .map((e) => e.landing).filter((t) => t != null).sort((a, b) => a - b)[0];
    if (firstLanding != null) {
      const t0 = firstLanding - 1, t1 = firstLanding + 4;
      const idx = data.t.map((t, i) => (t >= t0 && t <= t1 ? i : -1)).filter((i) => i >= 0);
      data = { ...data, t: idx.map((i) => data.t[i]), y: idx.map((i) => data.y[i]) };
    }
  }
  state.imuData = data;
  $('#imu-info').textContent = `${data.t.length} 点 · 降采样 ${data.decimation}×（原始约 100 Hz）`;

  const series = [{ name: channel, t: data.t, y: data.y, color: '#4fd1a1' }];
  // 事件对齐时间由后端 /events 提供（同步不可靠时为空）
  if (evRes) {
    const colors = { takeoff: '#58a6ff', landing: '#ffb454', stable_start: '#c792ea', release: '#8b97ab' };
    for (const [tid, evs] of Object.entries(evRes.aligned_imu_s)) {
      for (const kind of ['takeoff', 'landing', 'stable_start', 'release']) {
        const t = evs[kind];
        if (t != null) markers.push({ t, label: `${kind} ${tid.slice(-3)}`, color: colors[kind] });
      }
    }
  }

  if (!state.charts.imu) state.charts.imu = new LineChart($('#imu-chart'), { yLabel: channel });
  state.charts.imu.setSeries(series, markers);
}

/* ---------------- 姿态 ---------------- */
const POSE_EDGES = [
  ['left_shoulder', 'right_shoulder'], ['left_shoulder', 'left_hip'], ['right_shoulder', 'right_hip'],
  ['left_hip', 'right_hip'], ['left_hip', 'left_knee'], ['right_hip', 'right_knee'],
  ['left_knee', 'left_ankle'], ['right_knee', 'right_ankle'],
  ['left_ankle', 'left_heel'], ['left_ankle', 'left_foot'],
  ['right_ankle', 'right_heel'], ['right_ankle', 'right_foot'],
];

async function renderPose() {
  const id = state.current;
  const view = $('#pose-view').value;
  const data = await API.pose(id, view, 2000);
  state.poseData = data;

  // 视频：选择与当前视角匹配的片段
  try {
    const videos = await API.videos(id);
    const sel = $('#pose-video');
    sel.innerHTML = videos.map((v) => `<option value="${v.url}" ${v.view === view ? 'selected' : ''}>${v.view} · ${v.name}</option>`).join('') ||
      '<option value="">无视频</option>';
    const el = $('#pose-video-el');
    el.src = videos.find((v) => v.view === view)?.url || videos[0]?.url || '';
    sel.onchange = () => { el.src = sel.value; };
  } catch (err) { /* 无视频目录 */ }

  const slider = $('#pose-frame');
  slider.max = data.rows.length - 1;
  if (state.poseIndex >= data.rows.length) state.poseIndex = 0;
  slider.value = state.poseIndex;
  slider.oninput = () => {
    state.poseIndex = +slider.value;
    drawPose();
    // 让视频跳到对应时间
    const row = data.rows[state.poseIndex];
    const el = $('#pose-video-el');
    if (row && el.duration) el.currentTime = Math.min(+row.video_s, el.duration - 0.05);
  };
  drawPose();
}

function drawPose() {
  const data = state.poseData;
  if (!data) return;
  const row = data.rows[state.poseIndex];
  const canvas = $('#pose-canvas');
  const ctx = canvas.getContext('2d');
  const { width: W, height: H } = canvas;
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = '#171e2c';
  ctx.fillRect(0, 0, W, H);
  if (!row || row.pose_detected !== '1') {
    ctx.fillStyle = '#8b97ab';
    ctx.font = '14px sans-serif';
    ctx.fillText('该帧未检测到人体', 20, 30);
  } else {
    const pt = (name) => {
      const x = parseFloat(row[`${name}_x`]);
      const y = parseFloat(row[`${name}_y`]);
      if (!isFinite(x) || !isFinite(y)) return null;
      return [x * W, y * H];
    };
    ctx.strokeStyle = '#58a6ff';
    ctx.lineWidth = 2;
    for (const [a, b] of POSE_EDGES) {
      const pa = pt(a), pb = pt(b);
      if (!pa || !pb) continue;
      ctx.beginPath(); ctx.moveTo(...pa); ctx.lineTo(...pb); ctx.stroke();
    }
    for (const name of ['left_shoulder', 'right_shoulder', 'left_hip', 'right_hip',
      'left_knee', 'right_knee', 'left_ankle', 'right_ankle']) {
      const p = pt(name);
      if (!p) continue;
      ctx.fillStyle = name.includes('shoulder') ? '#4fd1a1' : '#ffb454';
      ctx.beginPath(); ctx.arc(p[0], p[1], 4, 0, Math.PI * 2); ctx.fill();
    }
  }
  const m = [
    ['帧号', row.frame], ['视频时间 (s)', row.video_s],
    ['对应 IMU 时间 (s)', row.aligned_imu_elapsed_s ?? '未同步'],
    ['躯干倾角 (°)', row.trunk_angle_deg],
  ];
  $('#pose-metrics').innerHTML = `<h3 style="margin-top:0">${state.current} · ${data.view}</h3>` +
    m.map(([k, v]) => `<div class="row"><span>${k}</span><span>${v ?? '—'}</span></div>`).join('');
  $('#pose-frame-label').textContent = `第 ${state.poseIndex + 1}/${data.rows.length} 帧`;
}

/* ---------------- 事件 ---------------- */
function renderEvents() {
  const d = state.detail;
  const rows = d.member2_events || [];
  const order = { takeoff: 1, landing: 2, compensatory_step: 3, stable_start: 4, release: 5 };
  const sorted = [...rows].sort((a, b) => a.trial_id.localeCompare(b.trial_id) || (order[a.event_type] || 9) - (order[b.event_type] || 9));
  $('#tab-events').innerHTML = `
    <div class="warn-box">事件表中除 S01_B01 的人工标注外均为自动估计（source=automatic），拍摄时间 video_s 为视频相对时间。</div>
    <div class="panel" style="overflow:auto;max-height:520px">
    <table><thead><tr>
      <th>试次</th><th>事件</th><th>帧</th><th>视频时间 (s)</th><th>置信度</th><th>来源</th><th>说明</th>
    </tr></thead><tbody>
    ${sorted.map((r) => `<tr>
      <td>${r.trial_id}</td><td>${r.event_type}</td>
      <td class="num">${r.frame === 'none' ? '—' : r.frame}</td>
      <td class="num">${r.video_s === 'none' ? '—' : (+r.video_s).toFixed(3)}</td>
      <td>${r.confidence || '—'}</td>
      <td>${r.source === 'manual' ? '<span class="flag">人工</span>' : '自动'}</td>
      <td class="muted">${r.note || ''}</td>
    </tr>`).join('')}
    </tbody></table></div>`;
}

/* ---------------- 平衡评价 ---------------- */
async function renderBalance() {
  const id = state.current;
  const threshold = parseFloat($('#z-threshold').value) || 3;
  const recovery = parseFloat($('#recovery-s').value) || 1.5;
  const margin = $('#pre-margin').value === '' ? 0.1 : parseFloat($('#pre-margin').value);
  try {
    state.metrics = await API.metrics(id, threshold, recovery, margin);
  } catch (err) {
    $('#balance-summary').innerHTML = `<div class="warn-box">无法计算指标：${err.message}</div>`;
    return;
  }
  const s = state.metrics.summary;
  $('#export-csv').href = `/api/blocks/${id}/metrics.csv?threshold=${threshold}&recovery_s=${recovery}&pre_event_margin_s=${margin}`;
  const stat = (label, value, unit = '') =>
    `<div class="stat"><div class="label">${label}</div><div class="value">${value ?? '—'}<span class="unit"> ${unit}</span></div></div>`;
  $('#balance-summary').innerHTML = [
    stat('有效试次', `${s.trials_valid}/${s.trials_total}`),
    stat('平均达稳时间', s.mean_time_to_stable_s, 's'),
    stat('稳定期角速度 RMS', s.mean_stable_gyro_rms, '°/s'),
    stat('落地角速度峰值', s.mean_gyro_peak, '°/s'),
    stat('落地后预警次数', s.alarms),
    stat('平均预警提前量', s.mean_lead_time_s, 's'),
    stat('补偿落脚试次', s.compensatory_step_trials),
  ].join('');

  drawRadar(s);

  const rows = state.metrics.trials;
  $('#balance-trials').innerHTML = `
    <div class="panel" style="overflow:auto">
    <table><thead><tr>
      <th>试次</th><th>达稳时间 (s)</th><th>稳定期 RMS</th><th>落地峰值</th>
      <th>加速度最大偏差</th><th>预警时刻 (s)</th><th>提前量 (s)</th><th>补偿落脚</th><th>结果</th>
    </tr></thead><tbody>
    ${rows.map((r) => r.error ? `<tr><td>${r.trial_id}</td><td colspan="8" class="muted">${r.error}</td></tr>`
      : `<tr>
        <td>${r.trial_id}</td>
        <td class="num">${r.time_to_stable_s}</td>
        <td class="num">${r.stable_gyro_rms}</td>
        <td class="num">${r.gyro_peak_deg_s ?? '—'}</td>
        <td class="num">${r.acc_max_dev_g ?? '—'}</td>
        <td class="num">${r.alarm_imu_s ?? '无预警'}</td>
        <td class="num">${r.lead_time_s ?? '—'}</td>
        <td class="num">${r.compensatory_step_imu_s ?? (r.compensatory_step_label === false ? '未发生' : '未标注')}</td>
        <td class="muted">${r.outcome || ''}</td>
      </tr>`).join('')}
    </tbody></table></div>
    <p class="muted">预警规则（成员三定稿）：以起跳前安静站立 [-1.5, -0.3] s 为基线，0.25 s 因果滑动平均角速度的稳健 z 分数 ≥ 阈值即报警；
    检测从落地后 0.3 s 开始。发生补偿落脚的试次只检测到落脚前「预留间隔」时刻，提前量 = 补偿落脚时刻 − 预警时刻；
    未发生的试次在恢复窗口内检测，有预警即误报。仅作课程演示，不代表临床跌倒风险。</p>`;
}

function drawRadar(s) {
  const canvas = $('#balance-radar');
  const ctx = canvas.getContext('2d');
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  const cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2 - 60;
  // 5 个维度，统一量纲：分数越高越稳定
  const clamp01 = (x) => Math.max(0, Math.min(1, x));
  const dims = [
    ['稳定速度', clamp01(1 - ((s.mean_time_to_stable_s ?? 3) / 3))],
    ['静态稳定', clamp01(1 - (s.mean_stable_gyro_rms ?? 10) / 20)],
    ['落地缓冲', clamp01(1 - (s.mean_gyro_peak ?? 300) / 600)],
    ['同步质量', s.sync_reliable ? 1 : 0.3],
    ['姿态识别', clamp01(s.pose_detection_rate ?? 0)],
  ];
  const n = dims.length;
  ctx.strokeStyle = '#2a3448';
  for (let ring = 1; ring <= 4; ring++) {
    ctx.beginPath();
    for (let i = 0; i <= n; i++) {
      const a = -Math.PI / 2 + (i % n) * 2 * Math.PI / n;
      const r = R * ring / 4;
      const x = cx + r * Math.cos(a), y = cy + r * Math.sin(a);
      i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
    }
    ctx.stroke();
  }
  dims.forEach(([label], i) => {
    const a = -Math.PI / 2 + i * 2 * Math.PI / n;
    ctx.beginPath(); ctx.moveTo(cx, cy);
    ctx.lineTo(cx + R * Math.cos(a), cy + R * Math.sin(a));
    ctx.stroke();
    ctx.fillStyle = '#8b97ab';
    ctx.font = '12px sans-serif';
    ctx.fillText(label, cx + (R + 10) * Math.cos(a) - 18, cy + (R + 10) * Math.sin(a) + 4);
  });
  ctx.beginPath();
  dims.forEach(([, v], i) => {
    const a = -Math.PI / 2 + i * 2 * Math.PI / n;
    const x = cx + R * v * Math.cos(a), y = cy + R * v * Math.sin(a);
    i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y);
  });
  ctx.closePath();
  ctx.fillStyle = 'rgba(79,209,161,.25)';
  ctx.strokeStyle = '#4fd1a1';
  ctx.fill();
  ctx.stroke();
}

/* ---------------- 模态对比（成员三结果） ---------------- */
const MODALITY_METHODS = [
  ['imu_instability_z', '仅 IMU', '#58a6ff'],
  ['vision_instability_z', '仅视觉', '#ffb454'],
  ['fusion_instability_z', 'IMU+视觉融合', '#4fd1a1'],
];

async function renderModality() {
  const box = $('#modality-body');
  let data;
  try {
    data = await API.member3(state.current);
  } catch (err) {
    box.innerHTML = `<div class="warn-box">该组没有成员三结果：${err.message}</div>`;
    return;
  }
  const scores = data.modality_scores || [];
  const combined = data.combined_modalities || [];
  const perTrial = data.per_trial_metrics || [];
  const visual = data.visual_metrics || [];

  const num = (v) => (v === '' || v == null ? null : parseFloat(v));
  const mean = (arr) => {
    const xs = arr.filter((x) => x != null && isFinite(x));
    return xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null;
  };
  const fmt = (x, d = 2) => (x == null ? '—' : x.toFixed(d));

  // 1) 该组三种模态的平均不稳定 z 分数
  const avg = MODALITY_METHODS.map(([key, label, color]) => ({
    label, color, value: mean(scores.map((r) => num(r[key]))),
  })).map((m) => ({ ...m, value: m.value == null ? null : +m.value.toFixed(3) }));
  const maxAbs = Math.max(0.3, ...avg.map((m) => Math.abs(m.value ?? 0)));
  const bars = avg.map((m) => {
    const v = m.value ?? 0;
    const w = Math.abs(v) / maxAbs * 50;
    return `<div class="mod-row">
      <span class="mod-label">${m.label}</span>
      <div class="mod-track"><div class="mod-zero"></div>
        <div class="mod-bar" style="--w:${w}%;--c:${m.color};${v >= 0 ? 'left:50%' : 'right:50%'}"></div>
      </div>
      <span class="mod-value">${fmt(m.value, 3)}</span>
    </div>`;
  }).join('');

  // 2) 逐试次表格：IMU / 视觉 / 融合 + 标签 + 结果
  const scoreByTrial = Object.fromEntries(scores.map((r) => [r.trial_id, r]));
  const trialRows = perTrial.map((r) => {
    const sc = scoreByTrial[r.trial_id] || {};
    return `<tr>
      <td>${r.trial_id}</td>
      <td>${r.event_source === 'manual' ? '<span class="flag">人工</span>' : '自动'}</td>
      <td class="num">${r.compensatory_step_label === 'True' ? '<b>发生</b>' : r.compensatory_step_label === 'False' ? '未发生' : '未标注'}</td>
      <td class="num">${fmt(num(r.time_to_stable_s))}</td>
      <td class="num">${fmt(num(r.stable_gyro_rms))}</td>
      <td class="num">${fmt(num(sc.imu_instability_z))}</td>
      <td class="num">${fmt(num(sc.vision_instability_z))}</td>
      <td class="num">${fmt(num(sc.fusion_instability_z))}</td>
      <td class="muted">${r.outcome || '—'}</td>
    </tr>`;
  }).join('');

  // 3) 视觉特征均值
  const visKeys = [
    ['hip_path_norm', '髋部路径 (归一化)'],
    ['trunk_range_dynamic_deg', '动态躯干角度范围 (°)'],
    ['trunk_range_stable_deg', '稳定期躯干角度范围 (°)'],
    ['pose_detection_rate_trial', '姿态识别率'],
  ];
  const visStats = visKeys.map(([k, label]) => {
    const v = mean(visual.map((r) => num(r[k])));
    return `<div class="stat"><div class="label">${label}</div><div class="value">${fmt(v, k.includes('rate') ? 2 : 3)}</div></div>`;
  }).join('');

  const notes = [];
  if (scores.some((r) => r.compensatory_step_label === 'True')) {
    notes.push('本组含补偿落脚正例，提前量可参考「平衡评价」页的逐试次结果。');
  } else {
    notes.push('本组没有补偿落脚正例，不能评估预测命中率，只能做描述性比较。');
  }

  box.innerHTML = `
    <div class="warn-box">成员三结果：${notes.join(' ')}
      模态分数是本样本内标准化后的描述性分数，不代表临床风险或已验证的预测概率。</div>
    <div class="panel"><h3>本组三种模态的平均不稳定特征（z，越高越不稳定）</h3>${bars}</div>
    <div class="panel"><h3>视觉特征均值（正面视角）</h3><div class="summary-grid">${visStats}</div></div>
    <div class="panel" style="overflow:auto">
      <h3>逐试次对照</h3>
      <table><thead><tr>
        <th>试次</th><th>事件来源</th><th>补偿落脚</th><th>达稳时间 (s)</th><th>稳定期 RMS</th>
        <th>IMU z</th><th>视觉 z</th><th>融合 z</th><th>预警结果</th>
      </tr></thead><tbody>${trialRows || '<tr><td colspan="9" class="muted">无数据</td></tr>'}</tbody></table>
    </div>
    <p class="muted">数据来源：member3/results（modality_scores.csv、per_trial_metrics.csv、visual_metrics.csv）。
    融合分数为 IMU 与视觉 z 分数的平均；60 个试次仅有 1 个补偿落脚正例，结果只适用于 S01 个案。</p>`;
}

/* ---------------- 回放 / 实时 ---------------- */
function renderPlayback() {
  if (!state.playback.chart) {
    state.playback.chart = new LineChart($('#play-chart'), { yLabel: '角速度合成 (°/s)' });
  }
  $('#play-toggle').onclick = () => (state.playback.running ? stopPlayback() : startPlayback());
  $('#play-mode').onchange = stopPlayback;
}

function startPlayback() {
  stopPlayback();
  const id = state.current;
  const mode = $('#play-mode').value;
  const speed = $('#play-speed').value;
  state.playback.chart.clear();
  const ws = mode === 'replay'
    ? new WebSocket(API.wsUrl(`/api/ws/replay/${id}?speed=${speed}`))
    : new WebSocket(API.wsUrl('/api/ws/live'));
  state.playback.ws = ws;
  state.playback.running = true;
  $('#play-toggle').textContent = '停止';
  $('#play-status').textContent = mode === 'replay' ? '回放中…' : '等待采集端推送（POST /api/live/frame）…';
  ws.onmessage = (msg) => {
    const d = JSON.parse(msg.data);
    if (d.error) { $('#play-status').textContent = d.error; stopPlayback(); return; }
    if (d.done) { $('#play-status').textContent = '回放结束'; stopPlayback(); return; }
    const frame = d.snapshot || d;
    if (frame.t != null) state.playback.chart.addPoint(mode === 'replay' ? '回放' : '实时', frame.t, frame.y);
  };
  ws.onclose = () => { state.playback.running = false; $('#play-toggle').textContent = '播放'; };
}

function stopPlayback() {
  if (state.playback.ws) {
    try { state.playback.ws.close(); } catch (e) { /* ignore */ }
    state.playback.ws = null;
  }
  state.playback.running = false;
  const btn = $('#play-toggle');
  if (btn) btn.textContent = '播放';
}

/* ---------------- 初始化 ---------------- */
$('#filter').addEventListener('input', renderBlocks);
$('#back').onclick = backToList;
for (const b of document.querySelectorAll('#tabs button')) b.onclick = () => switchTab(b.dataset.tab);
$('#recompute').onclick = renderBalance;
$('#imu-mode').onchange = renderImu;
$('#pose-view').onchange = () => { state.poseIndex = 0; renderPose(); };
loadBlocks();
