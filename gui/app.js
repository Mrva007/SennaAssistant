const Senna = {
  ws: null,

  async init() {
    this.connectWS();
    await this.loadMenu();
  },

  connectWS() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    this.ws = new WebSocket(`${proto}//${location.host}/ws`);
    this.ws.onopen = () => document.getElementById('ws-dot').classList.add('online');
    this.ws.onclose = () => {
      document.getElementById('ws-dot').classList.remove('online');
      setTimeout(() => this.connectWS(), 3000);
    };
  },

  async loadMenu() {
    const res = await fetch('/api/modules').then(r => r.json());
    const menu = document.getElementById('menu');
    menu.innerHTML = '';

    const visible = res.modules
      .filter(m => m.gui && m.gui.show_in_menu)
      .sort((a, b) => (a.gui.menu_order || 99) - (b.gui.menu_order || 99));

    visible.forEach((mod, idx) => {
      const btn = document.createElement('button');
      btn.className = 'nav-item';
      btn.textContent = mod.name;
      btn.onclick = () => this.openModule(mod.id, btn);
      menu.appendChild(btn);
      if (idx === 0) this.openModule(mod.id, btn);
    });
  },

  async openModule(moduleId, btnEl) {
    document.querySelectorAll('.nav-item').forEach(b => b.classList.remove('active'));
    if (btnEl) btnEl.classList.add('active');

    const html = await fetch(`/api/modules/${moduleId}/ui`).then(r => r.text());
    const workspace = document.getElementById('workspace');
    workspace.innerHTML = html;

    // Izvršavanje <script> tagova unutar učitanog modula
    workspace.querySelectorAll('script').forEach(oldScript => {
      const newScript = document.createElement('script');
      newScript.textContent = oldScript.textContent;
      document.body.appendChild(newScript);
      oldScript.remove();
    });
  },

  async callAction(moduleId, actionId, payload = {}) {
    const res = await fetch(`/api/modules/${moduleId}/${actionId}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    return await res.json();
  }
};

window.addEventListener('DOMContentLoaded', () => Senna.init());