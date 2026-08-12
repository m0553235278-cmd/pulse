(() => {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];

  const state = {
    settings: null,
    conversations: [],
    active: null,
    messages: [],
    memory: null,
    lastIntent: "—",
    sending: false,
    talk: /^\/t\//.test(location.pathname),
  };

  const el = {
    threads: $("#threads"),
    thread: $("#thread"),
    empty: $("#empty"),
    draft: $("#draft"),
    composer: $("#composer"),
    send: $("#send"),
    pill: $("#live-pill"),
    liveLabel: $("#live-label"),
    phoneCap: $("#phone-cap"),
    imName: $("#im-name"),
    imSub: $("#im-sub"),
    who: $("#who"),
    facts: $("#facts"),
    lists: $("#lists"),
    rems: $("#rems"),
    intent: $("#intent"),
    brainTitle: $("#brain-title"),
    q: $("#q"),
    webhook: $("#webhook"),
    toast: $("#toast"),
    setupMsg: $("#setup-msg"),
    clock: $("#clock"),
  };

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function prettyPhone(p) {
    const d = String(p || "").replace(/[^\d+]/g, "");
    const m = d.match(/^\+1(\d{3})(\d{3})(\d{4})$/);
    if (m) return `+1 ${m[1]} ${m[2]} ${m[3]}`;
    return d || p;
  }

  function initials(c) {
    const n = c.name || c.label;
    if (n) return n.slice(0, 1).toUpperCase();
    const d = (c.phone || "").replace(/\D/g, "");
    return d.slice(-2) || "?";
  }

  function relTime(iso) {
    if (!iso) return "";
    const t = new Date(iso).getTime();
    if (Number.isNaN(t)) return "";
    const s = Math.max(0, (Date.now() - t) / 1000);
    if (s < 45) return "now";
    if (s < 3600) return `${Math.round(s / 60)}m`;
    if (s < 86400) return `${Math.round(s / 3600)}h`;
    return `${Math.round(s / 86400)}d`;
  }

  function tickClock() {
    const n = new Date();
    let h = n.getHours();
    const m = String(n.getMinutes()).padStart(2, "0");
    const am = h >= 12 ? "" : "";
    h = h % 12 || 12;
    el.clock.textContent = `${h}:${m}${am}`;
  }
  tickClock();
  setInterval(tickClock, 10000);

  function toast(msg) {
    el.toast.hidden = false;
    el.toast.textContent = msg;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => {
      el.toast.hidden = true;
    }, 2400);
  }

  function setTab(name) {
    $$(".tab").forEach((b) => b.classList.toggle("is-on", b.dataset.tab === name));
    $("#view-studio").classList.toggle("hidden", name !== "studio");
    $("#view-setup").classList.toggle("hidden", name !== "setup");
  }

  $$(".tab").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));
  $(".brand").addEventListener("click", () => setTab("studio"));

  async function api(path, opts) {
    const r = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.detail || r.statusText);
    return data;
  }

  function applyLine(s) {
    el.pill.classList.toggle("is-live", !!(s.twilio_configured || s.gvoice_configured));
    el.liveLabel.textContent = s.live_number
      ? prettyPhone(s.live_number)
      : s.line_code || "No number";
    if (el.webhook) el.webhook.textContent = s.webhook_url || "—";
    const talk = s.talk_url || "";
    const talkEl = $("#talk-url");
    if (talkEl) talkEl.textContent = talk;
    const code = $("#line-code");
    if (code) code.textContent = s.line_code || "PULSE";
    const qr = $("#qr");
    if (qr) qr.src = "/api/line/qr?" + encodeURIComponent(s.personal_token || "");
    const open = $("#btn-open-talk");
    if (open && talk) open.href = talk;
    const pings = $("#btn-pings");
    if (pings && s.ntfy_url) pings.href = s.ntfy_url;
    const smsSelf = $("#btn-sms-self");
    if (smsSelf && talk) {
      smsSelf.href = "sms:?body=" + encodeURIComponent("My Pulse line: " + talk);
    }
    const f = $("#twilio-form");
    if (f) {
      f.twilio_account_sid.value = s.twilio_account_sid || "";
      if (f.twilio_phone_number) f.twilio_phone_number.value = s.twilio_phone_number || "";
      if (f.public_base_url) f.public_base_url.value = s.public_base_url || "";
      if (s.twilio_auth_token_set) {
        f.twilio_auth_token.placeholder = "saved · leave blank to keep";
      }
    }
    const hero = $("#number-hero");
    const big = $("#big-num");
    const live = s.live_number || s.twilio_phone_number || s.gvoice_number;
    if (hero && big) {
      if (live) {
        hero.hidden = false;
        big.textContent = prettyPhone(live);
      } else {
        hero.hidden = true;
      }
    }
    el.pill.classList.toggle("is-live", !!(s.twilio_configured || s.gvoice_configured));
    el.liveLabel.textContent = live
      ? prettyPhone(live)
      : s.line_code || "Free line";
    const gv = $("#gvoice-form");
    if (gv) {
      if (s.gvoice_number) gv.gvoice_number.value = s.gvoice_number;
      if (s.gmail_address) gv.gmail_address.value = s.gmail_address;
      if (s.gmail_app_password_set) {
        gv.gmail_app_password.placeholder = "saved · leave blank to keep";
      }
    }
  }

  async function loadSettings() {
    state.settings = await api("/api/settings");
    applyLine(state.settings);
  }

  async function loadInbox() {
    const data = await api("/api/conversations");
    state.conversations = data.conversations || [];
    renderInbox();
    if (!state.active && state.conversations.length) {
      await openThread(state.conversations[0].phone);
    } else if (state.active) {
      renderInbox();
    }
  }

  function renderInbox() {
    const q = (el.q.value || "").toLowerCase();
    const rows = state.conversations.filter((c) => {
      const hay = `${c.name || ""} ${c.label || ""} ${c.phone}`.toLowerCase();
      return !q || hay.includes(q);
    });
    if (!rows.length) {
      el.threads.innerHTML = `<div class="hint">No threads yet.</div>`;
      return;
    }
    el.threads.innerHTML = rows
      .map((c) => {
        const title = c.name || c.label || prettyPhone(c.phone);
        const on = c.phone === state.active ? "is-on" : "";
        return `<button class="thread ${on}" data-phone="${esc(c.phone)}">
          <div class="t-av">${esc(initials(c))}</div>
          <div>
            <div class="t-top">
              <div class="t-name">${esc(title)}</div>
              <div class="t-time">${esc(relTime(c.last_at || c.last_seen))}</div>
            </div>
            <div class="t-preview">${esc(c.last_body || "New thread")}</div>
          </div>
        </button>`;
      })
      .join("");
    $$(".thread", el.threads).forEach((b) => {
      b.addEventListener("click", () => openThread(b.dataset.phone));
    });
  }

  el.q.addEventListener("input", renderInbox);

  async function openThread(phone) {
    state.active = phone;
    renderInbox();
    const data = await api(`/api/conversations/${encodeURIComponent(phone)}`);
    state.messages = data.messages || [];
    state.memory = data.memory;
    const u = data.user || {};
    const title = u.name || u.label || prettyPhone(u.phone);
    el.imName.textContent = "Pulse";
    el.imSub.textContent = `${prettyPhone(u.phone)} · Text Message`;
    el.brainTitle.textContent = title;
    const sim = (u.phone || "").startsWith("+1555555") || (data.messages || []).every((m) => m.source !== "sms");
    el.phoneCap.innerHTML = `Talking as <strong>${esc(prettyPhone(u.phone))}</strong> · ${
      state.talk ? "your free line" : u.phone === "+15555550100" ? "your line" : sim ? "thread" : "live SMS"
    }`;
    renderThread();
    renderBrain();
  }

  function renderThread() {
    const box = el.thread;
    const msgs = state.messages;
    if (!msgs.length) {
      box.innerHTML = `<div class="im-empty">No messages yet. Say hi.</div>`;
      return;
    }
    let html = `<div class="day">Today</div>`;
    for (const m of msgs) {
      if (m.source === "system") {
        html += `<div class="bubble system">${esc(m.body)}</div>`;
        continue;
      }
      const side = m.direction === "in" ? "in" : "out";
      html += `<div class="bubble ${side}">${esc(m.body)}</div>`;
    }
    box.innerHTML = html;
    box.scrollTop = box.scrollHeight;
  }

  function showTyping(on) {
    $("#typing")?.remove();
    if (!on) return;
    const d = document.createElement("div");
    d.className = "typing";
    d.id = "typing";
    d.innerHTML = "<i></i><i></i><i></i>";
    el.thread.appendChild(d);
    el.thread.scrollTop = el.thread.scrollHeight;
  }

  function renderBrain() {
    const mem = state.memory;
    if (!mem) {
      el.who.innerHTML = "";
      return;
    }
    const u = mem.user || {};
    const rows = [
      ["Name", u.name || "—"],
      ["Phone", prettyPhone(u.phone)],
      ["Home", u.location_name || "—"],
      ["Zone", u.timezone || "—"],
    ];
    el.who.innerHTML = rows
      .map(
        ([k, v]) =>
          `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`
      )
      .join("");

    const facts = (mem.facts || []).filter((f) => !["name", "location"].includes(f.key));
    el.facts.innerHTML = facts.length
      ? facts.map((f) => `<li>${esc(f.key)} · ${esc(f.value)}</li>`).join("")
      : `<li class="empty">Nothing saved yet.</li>`;

    const lists = mem.lists || [];
    el.lists.innerHTML = lists.length
      ? lists
          .map((l) => {
            const open = (l.items || []).filter((i) => !i.done);
            const names = open.map((i) => i.body).join(", ") || "empty";
            return `<div class="lst"><b>${esc(l.name)}</b> — ${esc(names)}</div>`;
          })
          .join("")
      : `<div class="empty">No lists.</div>`;

    const rems = mem.reminders || [];
    el.rems.innerHTML = rems.length
      ? rems
          .map((r) => {
            const d = new Date(r.fire_at);
            const when = Number.isNaN(d.getTime())
              ? r.fire_at
              : d.toLocaleString(undefined, {
                  weekday: "short",
                  hour: "numeric",
                  minute: "2-digit",
                });
            return `<li>${esc(r.body)} · ${esc(when)}</li>`;
          })
          .join("")
      : `<li class="empty">No upcoming reminders.</li>`;

    el.intent.textContent = state.lastIntent;
  }

  el.composer.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (state.sending) return;
    const text = el.draft.value.trim();
    if (!text || !state.active) return;
    el.draft.value = "";
    state.sending = true;
    el.send.disabled = true;
    state.messages.push({
      direction: "in",
      body: text,
      source: "sim",
      created_at: new Date().toISOString(),
    });
    renderThread();
    showTyping(true);
    try {
      const data = await api(
        `/api/conversations/${encodeURIComponent(state.active)}/simulate`,
        { method: "POST", body: JSON.stringify({ body: text }) }
      );
      state.lastIntent = `${data.result.intent}${
        data.result.tools?.length ? " · " + data.result.tools.join(", ") : ""
      }`;
      await openThread(state.active);
      await loadInbox();
    } catch (err) {
      toast(err.message);
      showTyping(false);
    } finally {
      state.sending = false;
      el.send.disabled = false;
      el.draft.focus();
    }
  });

  $("#btn-new").addEventListener("click", () => {
    $("#new-phone").value = "";
    $("#new-label").value = "";
    $("#new-dlg").showModal();
  });

  $("#new-go").addEventListener("click", async (e) => {
    e.preventDefault();
    const phone = $("#new-phone").value.trim() || `+1555555${String(Math.floor(Math.random() * 9000) + 1000)}`;
    const label = $("#new-label").value.trim();
    try {
      const data = await api("/api/conversations", {
        method: "POST",
        body: JSON.stringify({ phone, label }),
      });
      $("#new-dlg").close();
      await loadInbox();
      await openThread(data.user.phone);
    } catch (err) {
      toast(err.message);
    }
  });

  $("#btn-wipe").addEventListener("click", async () => {
    if (!state.active) return;
    if (!confirm("Delete this thread and all of its memory?")) return;
    await api(`/api/conversations/${encodeURIComponent(state.active)}`, {
      method: "DELETE",
    });
    state.active = null;
    state.messages = [];
    state.memory = null;
    await loadInbox();
    if (!state.conversations.length) {
      el.thread.innerHTML = `<div class="im-empty">Pick a thread or start a new one.</div>`;
    }
  });

  async function provisionNumber() {
    const f = $("#twilio-form");
    if (!f) return;
    const payload = {
      twilio_account_sid: f.twilio_account_sid.value.trim(),
      twilio_auth_token: f.twilio_auth_token.value.trim(),
      area_code: (f.area_code && f.area_code.value.trim()) || "845",
    };
    el.setupMsg.textContent = "Talking to Twilio — buying or connecting a number…";
    const btn = $("#btn-provision");
    if (btn) btn.disabled = true;
    try {
      const data = await api("/api/settings/provision", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      await loadSettings();
      const num = prettyPhone(data.phone);
      el.setupMsg.textContent =
        data.action === "purchased"
          ? `Bought ${num}. Text it from the cell you verified on Twilio.`
          : `Connected ${num}. Text it from the cell you verified on Twilio.`;
      toast("Text " + num);
    } catch (err) {
      el.setupMsg.textContent = err.message;
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  $("#twilio-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    provisionNumber();
  });
  $("#btn-provision")?.addEventListener("click", provisionNumber);
  $("#btn-copy-num")?.addEventListener("click", () =>
    copyText(state.settings?.twilio_phone_number, "Number copied")
  );

  async function copyText(text, ok) {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      toast(ok);
    } catch {
      toast(text);
    }
  }

  $("#btn-copy")?.addEventListener("click", () =>
    copyText(state.settings?.webhook_url, "Webhook copied")
  );
  $("#btn-copy-talk")?.addEventListener("click", () =>
    copyText(state.settings?.talk_url, "Your line is copied")
  );

  async function enablePings() {
    try {
      if ("Notification" in window && Notification.permission === "default") {
        await Notification.requestPermission();
      }
    } catch {}
    const url = state.settings?.ntfy_url;
    if (url) window.open(url, "_blank", "noopener");
    const banner = $("#talk-banner");
    if (banner) banner.hidden = true;
    toast("Subscribe on that page — then Pulse can tap your lock screen");
  }

  $("#btn-pings")?.addEventListener("click", (e) => {
    if (!state.settings?.ntfy_url) e.preventDefault();
  });
  $("#btn-allow-pings")?.addEventListener("click", enablePings);

  $("#btn-test").addEventListener("click", async () => {
    const to = $("#test-to").value.trim();
    el.setupMsg.textContent = "Sending…";
    try {
      await api("/api/settings/test-sms", { method: "POST", body: JSON.stringify({ to }) });
      el.setupMsg.textContent = "Test text sent. Check your phone.";
      toast("Test SMS sent");
    } catch (err) {
      el.setupMsg.textContent = err.message;
    }
  });

  function connectWs() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    ws.onmessage = async (ev) => {
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (msg.type === "message" && msg.direction === "out" && document.hidden) {
        try {
          if ("Notification" in window && Notification.permission === "granted") {
            new Notification("Pulse", {
              body: msg.body,
              icon: "/static/img/pulse-avatar.png",
            });
          }
        } catch {}
      }
      if (msg.type === "refresh" || msg.type === "message") {
        await loadInbox();
        if (state.active && (!msg.phone || msg.phone === state.active)) {
          await openThread(state.active);
        }
      }
    };
    ws.onclose = () => setTimeout(connectWs, 2000);
  }

  function enterTalkMode() {
    if (!state.talk) return;
    document.body.classList.add("talk");
    const banner = $("#talk-banner");
    if (banner) banner.hidden = false;
  }

  async function boot() {
    try {
      enterTalkMode();
      if ("serviceWorker" in navigator) {
        navigator.serviceWorker.register("/sw.js").catch(() => {});
      }
      await loadSettings();
      if (state.talk && !state.active) {
        /* loadInbox still runs */
      }
      await loadInbox();
      connectWs();
      if (state.talk) el.draft?.focus();
    } catch (err) {
      toast(err.message || "Couldn't reach Pulse");
    }
  }

  boot();
})();
