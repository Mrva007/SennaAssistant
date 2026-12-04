const Senna = {
  ws: null,
  user: null,
  modules: [],
  translations: {},
  language: "bs",
  audioContext: null,
  analyser: null,
  microphone: null,
  animationFrame: null,

  async request(url, options = {}) {
    const response = await fetch(url, {
      credentials: "same-origin",
      ...options,
      headers: {
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...(options.headers || {}),
      },
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(data.detail || "Request failed");
    return data;
  },

  async init() {
    this.drawIdleWave();
    const on = (id, event, handler) =>
      document.getElementById(id).addEventListener(event, handler);

    on("login-form", "submit", event => this.login(event));
    on("initial-password-form", "submit", event => this.changeInitialPassword(event));
    on("initial-password-logout", "click", () => this.logout());
    on("profile-btn", "click", () => this.openProfile());
    on("close-profile", "click", () => this.closeProfile());
    on("profile-overlay", "click", event => {
      if (event.target.id === "profile-overlay") this.closeProfile();
    });
    on("preferences-form", "submit", event => this.savePreferences(event));
    on("logout-btn", "click", () => this.logout());
    on("voice-pill", "click", () => this.toggleVoice());
    on("pref-language", "change", event => this.changeLanguage(event.target.value));

    document.querySelectorAll("[data-theme-choice]").forEach(button => {
      button.addEventListener("click", () =>
        this.setTheme(button.dataset.themeChoice, true)
      );
    });

    try {
      this.user = (await this.request("/api/auth/me")).user;
      await this.showApplication();
    } catch (_) {
      this.showLogin();
    }
  },

  showLogin() {
    document.getElementById("login-screen").hidden = false;
    document.getElementById("password-change-screen").hidden = true;
    document.getElementById("app-shell").hidden = true;
    document.getElementById("profile-overlay").hidden = true;
    this.loadTranslations("bs");
  },

  async login(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    try {
      this.user = (await this.request("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({
          username: values.get("username"),
          password: values.get("password"),
        }),
      })).user;
      form.reset();
      document.getElementById("login-error").textContent = "";
      await this.showApplication();
    } catch (error) {
      document.getElementById("login-error").textContent = error.message;
    }
  },

  async showApplication() {
    document.getElementById("login-screen").hidden = true;
    document.getElementById("profile-overlay").hidden = true;
    this.setTheme(this.user.theme || "dark", false);
    await this.loadTranslations(this.user.lang || "bs");
    await this.loadLanguages();
    this.updateProfile();

    if (this.user.must_change_password === true) {
      document.getElementById("app-shell").hidden = true;
      document.getElementById("password-change-screen").hidden = false;
      return;
    }

    document.getElementById("password-change-screen").hidden = true;
    document.getElementById("app-shell").hidden = false;
    await this.loadMenu();
    this.connectWS();
  },

  async changeInitialPassword(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const oldPassword = String(values.get("old_password") || "");
    const newPassword = String(values.get("password") || "");
    const confirmation = String(values.get("confirm_password") || "");
    const message = document.getElementById("initial-password-error");

    if (newPassword.length < 4) {
      message.textContent = this.t("password_change.minimum");
      return;
    }
    if (newPassword !== confirmation) {
      message.textContent = this.t("password_change.mismatch");
      return;
    }
    if (newPassword === oldPassword) {
      message.textContent = this.t("password_change.different");
      return;
    }

    try {
      const result = await this.request("/api/auth/preferences", {
        method: "PATCH",
        body: JSON.stringify({
          old_password: oldPassword,
          password: newPassword,
        }),
      });
      this.user = result.user;
      form.reset();
      message.textContent = "";
      await this.showApplication();
    } catch (error) {
      message.textContent = error.message;
    }
  },

  async loadTranslations(code) {
    try {
      const response = await fetch("/gui/i18n/" + encodeURIComponent(code) + ".json");
      if (!response.ok) throw Error("Translation file unavailable");
      this.translations = await response.json();
      this.language = code;
      document.documentElement.lang = code;
      document.querySelectorAll("[data-i18n]").forEach(element => {
        const translated = this.t(element.dataset.i18n);
        if (translated) element.textContent = translated;
      });
      if (this.user) this.updateProfile();
    } catch (_) {
      this.translations = {};
    }
  },

  t(key) {
    return key.split(".").reduce((value, part) => value && value[part], this.translations) || key;
  },

  async loadLanguages() {
    const data = await this.request("/api/i18n/languages");
    const select = document.getElementById("pref-language");
    select.innerHTML = "";
    data.languages.forEach(language => {
      const option = document.createElement("option");
      option.value = language.code;
      option.textContent = language.name;
      select.appendChild(option);
    });
    select.value = this.language;
  },

  async changeLanguage(code) {
    await this.loadTranslations(code);
    if (this.user) {
      this.user.lang = code;
      await this.request("/api/auth/preferences", {
        method: "PATCH",
        body: JSON.stringify({ lang: code }),
      });
    }
  },

  setTheme(theme, persist) {
    document.documentElement.dataset.theme = theme;
    document.querySelectorAll("[data-theme-choice]").forEach(button => {
      button.classList.toggle("selected", button.dataset.themeChoice === theme);
    });
    if (persist && this.user) {
      this.user.theme = theme;
      this.request("/api/auth/preferences", {
        method: "PATCH",
        body: JSON.stringify({ theme }),
      }).catch(console.error);
    }
  },

  updateProfile() {
    if (!this.user) return;
    document.getElementById("profile-name").textContent = this.user.username;
    document.getElementById("profile-role").textContent = this.user.role;
    document.getElementById("profile-avatar").textContent = this.user.username[0].toUpperCase();
    document.getElementById("profile-panel-name").textContent = this.user.username;
    document.getElementById("profile-panel-role").textContent = this.user.role;
    document.getElementById("profile-panel-avatar").textContent = this.user.username[0].toUpperCase();
    document.getElementById("pref-language").value = this.user.lang;
  },

  async loadMenu() {
    this.modules = (await this.request("/api/modules")).modules
      .filter(module => module.gui && module.gui.show_in_menu)
      .sort((a, b) =>
        (a.gui.menu_order ?? 99) - (b.gui.menu_order ?? 99) ||
        a.name.localeCompare(b.name)
      );

    const menu = document.getElementById("menu");
    menu.innerHTML = "";
    this.modules.forEach((module, index) => {
      const button = document.createElement("button");
      button.className = "nav-item";
      const key = module.name_key || ("nav." + module.id);
      button.textContent = this.t(key) === key ? module.name : this.t(key);
      button.onclick = () => this.openModule(module.id, button);
      menu.appendChild(button);
      if (index === 0) this.openModule(module.id, button);
    });
    if (!this.modules.length) {
      document.getElementById("workspace").textContent =
        "Nemate dozvolu za pristup modulima.";
    }
  },

  async openModule(id, button) {
    document.querySelectorAll(".nav-item").forEach(item => item.classList.remove("active"));
    if (button) button.classList.add("active");
    const module = this.modules.find(item => item.id === id);
    const key = module && (module.name_key || ("nav." + id));
    document.getElementById("module-title").textContent =
      module ? (this.t(key) === key ? module.name : this.t(key)) : "SennaAssistant";

    try {
      const response = await fetch(
        "/api/modules/" + encodeURIComponent(id) + "/ui",
        { credentials: "same-origin" }
      );
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw Error(error.detail || "Module unavailable");
      }
      const workspace = document.getElementById("workspace");
      workspace.innerHTML = await response.text();
      workspace.querySelectorAll("script").forEach(oldScript => {
        const script = document.createElement("script");
        if (oldScript.src) script.src = oldScript.src;
        else script.textContent = oldScript.textContent;
        document.body.appendChild(script);
        oldScript.remove();
      });
    } catch (error) {
      document.getElementById("workspace").textContent = error.message;
    }
  },

  async callAction(moduleId, actionId, payload = {}) {
    return this.request(
      "/api/modules/" + encodeURIComponent(moduleId) + "/" + encodeURIComponent(actionId),
      { method: "POST", body: JSON.stringify(payload) }
    );
  },

  connectWS() {
    if (this.ws && this.ws.readyState < 2) return;
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    this.ws = new WebSocket(protocol + "//" + location.host + "/ws");
    this.ws.onopen = () => document.getElementById("ws-dot").classList.add("online");
    this.ws.onclose = () => document.getElementById("ws-dot").classList.remove("online");
  },

  async openProfile() {
    document.getElementById("profile-overlay").hidden = false;
    document.getElementById("preferences-message").textContent = "";
    this.updateProfile();
  },

  closeProfile() {
    document.getElementById("profile-overlay").hidden = true;
  },

  async savePreferences(event) {
    event.preventDefault();
    const oldPassword = document.getElementById("pref-old-password").value;
    const newPassword = document.getElementById("pref-new-password").value;
    const confirmation = document.getElementById("pref-confirm-password").value;
    const message = document.getElementById("preferences-message");

    if (!oldPassword && !newPassword && !confirmation) {
      message.textContent = this.t("password_change.enter_password");
      return;
    }
    if (!oldPassword || !newPassword || !confirmation) {
      message.textContent = this.t("password_change.complete_fields");
      return;
    }
    if (newPassword.length < 4) {
      message.textContent = this.t("password_change.minimum");
      return;
    }
    if (newPassword !== confirmation) {
      message.textContent = this.t("password_change.mismatch");
      return;
    }
    if (newPassword === oldPassword) {
      message.textContent = this.t("password_change.different");
      return;
    }

    try {
      const result = await this.request("/api/auth/preferences", {
        method: "PATCH",
        body: JSON.stringify({ old_password: oldPassword, password: newPassword }),
      });
      this.user = result.user;
      document.getElementById("preferences-form").reset();
      message.textContent = this.t("password_change.saved");
      this.updateProfile();
    } catch (error) {
      message.textContent = error.message;
    }
  },

  async logout() {
    await this.request("/api/auth/logout", { method: "POST" }).catch(() => {});
    if (this.ws) this.ws.close();
    this.user = null;
    this.closeProfile();
    this.showLogin();
  },

  drawIdleWave() {
    const canvas = document.getElementById("voice-wave");
    if (!canvas) return;
    const context = canvas.getContext("2d");
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.strokeStyle = getComputedStyle(document.documentElement)
      .getPropertyValue("--accent");
    context.beginPath();
    context.moveTo(2, 13);
    context.lineTo(88, 13);
    context.stroke();
  },

  async toggleVoice() {
    const label = document.getElementById("voice-label");
    if (this.analyser) {
      this.stopVoice();
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
      label.textContent = this.t("top.voice_no_mic");
      return;
    }
    try {
      this.microphone = await navigator.mediaDevices.getUserMedia({ audio: true });
      this.audioContext = new AudioContext();
      this.analyser = this.audioContext.createAnalyser();
      this.analyser.fftSize = 256;
      this.audioContext.createMediaStreamSource(this.microphone).connect(this.analyser);
      document.getElementById("voice-pill").classList.add("listening");
      document.getElementById("voice-pill").setAttribute("aria-pressed", "true");
      label.textContent = this.t("top.voice_listening");
      this.animateWave();
    } catch (_) {
      this.stopVoice();
      label.textContent = this.t("top.voice_no_mic");
    }
  },

  animateWave() {
    if (!this.analyser) return;
    const canvas = document.getElementById("voice-wave");
    const context = canvas.getContext("2d");
    const samples = new Uint8Array(this.analyser.frequencyBinCount);
    this.analyser.getByteTimeDomainData(samples);
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.strokeStyle = getComputedStyle(document.documentElement)
      .getPropertyValue("--accent");
    context.beginPath();
    samples.forEach((value, index) => {
      const x = index / (samples.length - 1) * canvas.width;
      const y = value / 255 * canvas.height;
      if (index) context.lineTo(x, y);
      else context.moveTo(x, y);
    });
    context.stroke();
    this.animationFrame = requestAnimationFrame(() => this.animateWave());
  },

  stopVoice() {
    if (this.animationFrame) cancelAnimationFrame(this.animationFrame);
    if (this.microphone) this.microphone.getTracks().forEach(track => track.stop());
    if (this.audioContext) this.audioContext.close().catch(() => {});
    this.audioContext = this.analyser = this.microphone = this.animationFrame = null;
    document.getElementById("voice-pill").classList.remove("listening");
    document.getElementById("voice-pill").setAttribute("aria-pressed", "false");
    document.getElementById("voice-label").textContent = this.t("top.voice_idle");
    this.drawIdleWave();
  },
};

window.Senna = Senna;
window.addEventListener("DOMContentLoaded", () => Senna.init());
