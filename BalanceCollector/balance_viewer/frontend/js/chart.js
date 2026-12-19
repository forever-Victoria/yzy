/**
 * 轻量 Canvas 折线图：支持多序列、事件竖线、滚轮缩放、拖动平移、十字光标。
 * 不依赖第三方库，避免离线演示时 CDN 不可用。
 */
class LineChart {
  constructor(canvas, opts = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.opts = Object.assign({
      padding: { left: 56, right: 16, top: 16, bottom: 30 },
      yLabel: '',
      xLabel: '时间 (s)',
      colors: ['#4fd1a1', '#58a6ff', '#ffb454', '#ff6b6b', '#c792ea'],
    }, opts);
    this.series = [];   // {name, t:[], y:[], color}
    this.markers = [];  // {t, label, color}
    this.view = null;   // {t0, t1}
    this.hover = null;
    this._bind();
    this._resize();
  }

  setSeries(series, markers = []) {
    this.series = series;
    this.markers = markers;
    this.view = null;
    this.draw();
  }

  addPoint(name, t, y) {
    let s = this.series.find((s) => s.name === name);
    if (!s) {
      s = { name, t: [], y: [], color: this.opts.colors[this.series.length % this.opts.colors.length] };
      this.series.push(s);
    }
    s.t.push(t);
    s.y.push(y);
    if (s.t.length > 3000) { s.t.shift(); s.y.shift(); }
    this.draw();
  }

  clear() { this.series = []; this.markers = []; this.view = null; this.draw(); }

  _bind() {
    const c = this.canvas;
    c.addEventListener('wheel', (e) => {
      e.preventDefault();
      const range = this._range();
      if (!range) return;
      const rect = c.getBoundingClientRect();
      const px = (e.clientX - rect.left - this.opts.padding.left) /
        (rect.width - this.opts.padding.left - this.opts.padding.right);
      const center = range.t0 + px * (range.t1 - range.t0);
      const factor = e.deltaY > 0 ? 1.25 : 0.8;
      const half = (range.t1 - range.t0) * factor / 2;
      this.view = { t0: center - half, t1: center + half };
      this.draw();
    }, { passive: false });

    let drag = null;
    c.addEventListener('mousedown', (e) => { drag = { x: e.clientX, view: { ...this.view } }; });
    window.addEventListener('mouseup', () => { drag = null; });
    c.addEventListener('mousemove', (e) => {
      const rect = c.getBoundingClientRect();
      this.hover = { x: e.clientX - rect.left, y: e.clientY - rect.top };
      if (drag) {
        const full = this._fullRange();
        const perPx = (drag.view.t1 - drag.view.t0) /
          (rect.width - this.opts.padding.left - this.opts.padding.right);
        const dt = (e.clientX - drag.x) * perPx;
        this.view = {
          t0: Math.max(full.t0, drag.view.t0 - dt),
          t1: Math.min(full.t1, drag.view.t1 - dt),
        };
      }
      this.draw();
    });
    c.addEventListener('mouseleave', () => { this.hover = null; this.draw(); });
    c.addEventListener('dblclick', () => { this.view = null; this.draw(); });
    window.addEventListener('resize', () => { this._resize(); this.draw(); });
  }

  _resize() {
    const dpr = window.devicePixelRatio || 1;
    const rect = this.canvas.getBoundingClientRect();
    this.canvas.width = Math.max(300, rect.width) * dpr;
    this.canvas.height = Math.max(200, rect.height) * dpr;
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.w = Math.max(300, rect.width);
    this.h = Math.max(200, rect.height);
  }

  _fullRange() {
    let t0 = Infinity, t1 = -Infinity;
    for (const s of this.series) {
      if (s.t.length) { t0 = Math.min(t0, s.t[0]); t1 = Math.max(t1, s.t[s.t.length - 1]); }
    }
    if (!isFinite(t0)) return null;
    return { t0, t1: t1 > t0 ? t1 : t0 + 1 };
  }

  _range() { return this.view || this._fullRange(); }

  _yRange(t0, t1) {
    let y0 = Infinity, y1 = -Infinity;
    for (const s of this.series) {
      for (let i = 0; i < s.t.length; i++) {
        if (s.t[i] >= t0 && s.t[i] <= t1 && s.y[i] != null) {
          y0 = Math.min(y0, s.y[i]); y1 = Math.max(y1, s.y[i]);
        }
      }
    }
    if (!isFinite(y0)) return { y0: -1, y1: 1 };
    if (y1 - y0 < 1e-6) { y0 -= 1; y1 += 1; }
    const pad = (y1 - y0) * 0.08;
    return { y0: y0 - pad, y1: y1 + pad };
  }

  _x(t, t0, t1) {
    const p = this.opts.padding;
    return p.left + (t - t0) / (t1 - t0) * (this.w - p.left - p.right);
  }

  _y(v, y0, y1) {
    const p = this.opts.padding;
    return p.top + (1 - (v - y0) / (y1 - y0)) * (this.h - p.top - p.bottom);
  }

  draw() {
    const ctx = this.ctx, p = this.opts.padding;
    ctx.clearRect(0, 0, this.w, this.h);
    const range = this._range();
    if (!range) return;
    const { y0, y1 } = this._yRange(range.t0, range.t1);

    // 网格
    ctx.strokeStyle = '#2a3448';
    ctx.fillStyle = '#8b97ab';
    ctx.font = '11px "Segoe UI", sans-serif';
    ctx.lineWidth = 1;
    for (let i = 0; i <= 5; i++) {
      const v = y0 + (y1 - y0) * i / 5;
      const y = this._y(v, y0, y1);
      ctx.beginPath(); ctx.moveTo(p.left, y); ctx.lineTo(this.w - p.right, y); ctx.stroke();
      ctx.fillText(v.toFixed(2), 6, y + 4);
    }
    for (let i = 0; i <= 6; i++) {
      const t = range.t0 + (range.t1 - range.t0) * i / 6;
      const x = this._x(t, range.t0, range.t1);
      ctx.beginPath(); ctx.moveTo(x, p.top); ctx.lineTo(x, this.h - p.bottom); ctx.stroke();
      ctx.fillText(t.toFixed(1), x - 8, this.h - p.bottom + 16);
    }

    // 事件竖线
    for (const m of this.markers) {
      if (m.t < range.t0 || m.t > range.t1) continue;
      const x = this._x(m.t, range.t0, range.t1);
      ctx.strokeStyle = m.color || '#ffb454';
      ctx.setLineDash([4, 4]);
      ctx.beginPath(); ctx.moveTo(x, p.top); ctx.lineTo(x, this.h - p.bottom); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = m.color || '#ffb454';
      ctx.fillText(m.label, x + 4, p.top + 12);
    }

    // 数据
    for (const s of this.series) {
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < s.t.length; i++) {
        if (s.t[i] < range.t0 || s.t[i] > range.t1 || s.y[i] == null) { started = false; continue; }
        const x = this._x(s.t[i], range.t0, range.t1);
        const y = this._y(s.y[i], y0, y1);
        if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }

    // 图例
    let lx = p.left + 8;
    for (const s of this.series) {
      ctx.fillStyle = s.color;
      ctx.fillRect(lx, p.top + 2, 10, 3);
      ctx.fillText(s.name, lx + 14, p.top + 6);
      lx += 30 + ctx.measureText(s.name).width;
    }

    // 十字光标
    if (this.hover && this.hover.x > p.left && this.hover.x < this.w - p.right) {
      ctx.strokeStyle = 'rgba(232,237,245,.35)';
      ctx.beginPath(); ctx.moveTo(this.hover.x, p.top); ctx.lineTo(this.hover.x, this.h - p.bottom); ctx.stroke();
      const t = range.t0 + (this.hover.x - p.left) / (this.w - p.left - p.right) * (range.t1 - range.t0);
      ctx.fillStyle = '#e8edf5';
      const label = `${t.toFixed(2)} s`;
      const tw = ctx.measureText(label).width;
      ctx.fillRect(this.hover.x + 4, p.top + 18, tw + 8, 16);
      ctx.fillStyle = '#0f1420';
      ctx.fillText(label, this.hover.x + 8, p.top + 30);
    }
  }
}
