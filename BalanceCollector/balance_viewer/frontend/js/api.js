/** 后端 REST / WebSocket 封装。 */
const API = {
  async get(path) {
    const res = await fetch(`/api${path}`);
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.detail || `${res.status} ${res.statusText}`);
    }
    return res.json();
  },

  blocks: () => API.get('/blocks'),
  block: (id) => API.get(`/blocks/${id}`),
  events: (id) => API.get(`/blocks/${id}/events`),
  videos: (id) => API.get(`/blocks/${id}/video`),
  imu: (id, channel, maxPoints = 4000) =>
    API.get(`/blocks/${id}/imu?channel=${encodeURIComponent(channel)}&max_points=${maxPoints}`),
  pose: (id, view, maxPoints = 4000) =>
    API.get(`/blocks/${id}/pose?view=${encodeURIComponent(view)}&max_points=${maxPoints}`),
  metrics: (id, threshold, recovery, margin) =>
    API.get(`/blocks/${id}/metrics?threshold=${threshold}&recovery_s=${recovery}&pre_event_margin_s=${margin}`),
  member3: (id) => API.get(`/blocks/${id}/member3`),
  member3Availability: () => API.get('/member3/availability'),
  member3Table: (name) => API.get(`/member3/${name}`),

  wsUrl: (path) => {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    return `${proto}://${location.host}${path}`;
  },
};
