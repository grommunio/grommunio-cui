// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 grommunio GmbH
// Login page and terminal of the web console. The texts come from the server.
'use strict';

(function () {
  const $ = (id) => document.getElementById(id);
  const FALLBACK = {
    title: 'grommunio console',
    unreachable: 'The server cannot be reached.',
    retry: 'Try again',
  };
  // Seconds to wait before each reconnect.
  const BACKOFF = [1, 2, 3, 5, 8, 13, 20, 30];
  // [columns, rows] of the CUI's roomy layout and of the smallest it accepts.
  const ROOMY = [110, 34];
  const SMALLEST = [80, 24];
  // Larger pastes are sent in pieces; the server takes 64 KiB per message.
  const CHUNK = 16384;
  // Drawn bytes per ack.
  const ACK_BYTES = 65536;
  // Not a cookie, as that would also go to other ports of this host.
  const TOKEN = 'grommunio-cui-token';
  // Tells the server which window reconnects.
  const WINDOW = Array.from(crypto.getRandomValues(new Uint8Array(8)),
                            (byte) => byte.toString(16).padStart(2, '0')).join('');

  let text = FALLBACK;
  let term = null;
  let fit = null;
  let socket = null;
  let attempts = 0;
  let reconnectTimer = null;
  let finished = false;
  let drawn = 0;
  // The login, if the browser does not let the page store it.
  let memoryToken = '';

  function token() {
    try {
      return localStorage.getItem(TOKEN) || '';
    } catch (error) {
      return '';
    }
  }

  function keepToken(value) {
    try {
      if (value) {
        localStorage.setItem(TOKEN, value);
      } else {
        localStorage.removeItem(TOKEN);
      }
    } catch (error) {
      // Storage refused (private mode): the login lasts as long as the page.
    }
    memoryToken = value || '';
  }

  function t(key) {
    return text[key] || FALLBACK[key] || key;
  }

  async function call(path, body) {
    const options = { credentials: 'omit', cache: 'no-store', headers: {} };
    const login = token() || memoryToken;
    if (login) options.headers.Authorization = 'Bearer ' + login;
    if (body !== undefined) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    let data = {};
    try {
      data = await response.json();
    } catch (error) {
      // The status says enough.
    }
    return { status: response.status, data: data };
  }

  // --- messages on top of everything -------------------------------------

  // first, second: optional [label, action] pairs; first is the usual choice.
  function notice(message, first, second) {
    $('notice-text').textContent = message;
    const knobs = [[$('notice-button'), first], [$('notice-other'), second]];
    for (const [knob, choice] of knobs) {
      knob.hidden = !choice;
      knob.textContent = choice ? choice[0] : '';
      knob.onclick = choice ? choice[1] : null;
    }
    $('notice').hidden = false;
    if (first) $('notice-button').focus();
  }

  function hideNotice() {
    $('notice').hidden = true;
    if (term) term.focus();
  }

  // --- start ---------------------------------------------------------------

  async function start() {
    let answer;
    try {
      answer = await call('/api/state');
    } catch (error) {
      notice(t('unreachable'), [t('retry'), () => location.reload()]);
      return;
    }
    const state = answer.data;
    text = Object.assign({}, FALLBACK, state.text || {});
    document.documentElement.lang = state.lang || 'en';
    // Arabic runs right to left on the page; the console stays as it is.
    const direction = ['ar', 'fa', 'he', 'ur'].indexOf(state.lang) >= 0 ? 'rtl' : 'ltr';
    ['bar', 'login', 'notice'].forEach(id => { $(id).dir = direction; });
    document.title = t('title') + ' – ' + state.host;
    $('host').textContent = state.host;
    $('logout').textContent = t('logout');
    $('logout').onclick = logout;
    if (state.authenticated) {
      openConsole();
    } else {
      keepToken('');
      showLogin(state);
    }
  }

  // --- login ---------------------------------------------------------------

  function showLogin(state) {
    const otp = state.mode === 'otp';
    $('login-title').textContent = t('login_title');
    $('login-host').textContent = state.host;
    $('login-intro').textContent = otp ? t('otp_intro') : t('password_intro');
    $('secret-label').textContent = otp ? t('otp_label') : t('password_label');
    $('submit').textContent = t('login');
    const secret = $('secret');
    secret.type = otp ? 'text' : 'password';
    secret.autocomplete = otp ? 'one-time-code' : 'current-password';
    secret.setAttribute('autocapitalize', otp ? 'characters' : 'off');
    secret.placeholder = otp ? 'XXXX-XXXX-XXXX' : '';
    const note = $('login-note');
    note.hidden = false;
    note.textContent = t('certificate_note');
    $('login').hidden = false;
    $('form').onsubmit = (event) => {
      event.preventDefault();
      login(otp);
    };
    secret.focus();
  }

  async function login(otp) {
    const secret = $('secret');
    const error = $('error');
    if (!secret.value) {
      secret.focus();
      return;
    }
    $('submit').disabled = true;
    error.textContent = '';
    let answer;
    try {
      answer = await call('/api/login', { secret: secret.value });
    } catch (failure) {
      answer = { status: 0, data: { error: t('unreachable') } };
    }
    $('submit').disabled = false;
    if (answer.status === 200 && answer.data.token) {
      secret.value = '';
      keepToken(answer.data.token);
      $('login').hidden = true;
      openConsole();
      return;
    }
    if (answer.data.mode && (answer.data.mode === 'otp') !== otp) {
      // Root got a password in the meantime, or lost it.
      showLogin(answer.data);
    }
    error.textContent = answer.data.error || t('unreachable');
    secret.select();
    secret.focus();
  }

  async function logout() {
    finished = true;
    try {
      await call('/api/logout', {});
    } catch (error) {
      // Logged out or not, the page starts over.
    }
    keepToken('');
    if (socket) socket.close();
    location.reload();
  }

  // --- console -------------------------------------------------------------

  function openConsole() {
    $('bar').hidden = false;
    $('term').hidden = false;
    term = new Terminal({
      fontFamily: '"DejaVu Sans Mono", "Liberation Mono", Menlo, Consolas, "Noto Sans Mono", monospace',
      fontSize: 16,
      lineHeight: 1,
      cursorBlink: true,
      scrollback: 1000,
      drawBoldTextInBrightColors: false,
      minimumContrastRatio: 1,
      theme: { background: '#0a1220', foreground: '#cdd6e4', cursor: '#5cc8ff' },
    });
    fit = new FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open($('term'));
    try {
      // Draws block and line characters itself, without gaps between them.
      const webgl = new WebglAddon.WebglAddon();
      webgl.onContextLoss(() => webgl.dispose());
      term.loadAddon(webgl);
    } catch (error) {
      // No WebGL: the DOM renderer has to do.
    }
    resize();
    term.attachCustomKeyEventHandler((event) => {
      // Ctrl-C copies a selection, else it goes to the console.
      const copy = event.type === 'keydown' && event.ctrlKey && !event.altKey
        && !event.metaKey && (event.key === 'c' || event.key === 'C');
      if (copy && (event.shiftKey || term.hasSelection())) {
        if (term.hasSelection() && navigator.clipboard) {
          navigator.clipboard.writeText(term.getSelection()).catch(() => {});
          term.clearSelection();
        }
        event.preventDefault();
        return false;
      }
      if (event.type === 'keydown' && event.ctrlKey && event.shiftKey
          && (event.key === 'v' || event.key === 'V')) {
        // The browser pastes by itself.
        return false;
      }
      return true;
    });
    term.onData((data) => sendInput('in', data));
    term.onBinary((data) => sendInput('bin', data));
    term.onResize((size) => send({ t: 'rs', c: size.cols, r: size.rows }));
    let pending = null;
    window.addEventListener('resize', () => {
      clearTimeout(pending);
      pending = setTimeout(resize, 120);
    });
    connect();
    term.focus();
  }

  function fits(size, wanted) {
    term.options.fontSize = size;
    const room = fit.proposeDimensions();
    return room && room.cols >= wanted[0] && room.rows >= wanted[1];
  }

  // The largest font that fits the roomy layout, else the smallest layout.
  function resize() {
    let size = 0;
    for (let candidate = 18; candidate >= 13 && !size; candidate--) {
      if (fits(candidate, ROOMY)) size = candidate;
    }
    for (let candidate = 16; candidate >= 9 && !size; candidate--) {
      if (fits(candidate, SMALLEST)) size = candidate;
    }
    term.options.fontSize = size || 9;
    fit.fit();
  }

  function send(message) {
    if (socket && socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify(message));
    }
  }

  function sendInput(kind, data) {
    for (let start = 0; start < data.length; start += CHUNK) {
      send({ t: kind, d: data.slice(start, start + CHUNK) });
    }
  }

  // again: an automatic reconnect, which leaves the console to another window.
  function connect(again = false) {
    clearTimeout(reconnectTimer);
    const scheme = location.protocol === 'https:' ? 'wss://' : 'ws://';
    const ws = new WebSocket(scheme + location.host + '/ws');
    ws.binaryType = 'arraybuffer';
    socket = ws;
    ws.onopen = () => {
      attempts = 0;
      drawn = 0;
      // Not in the URL, where it could end up in logs.
      ws.send(JSON.stringify({
        t: 'auth', token: token() || memoryToken, c: term.cols, r: term.rows, ack: true,
        w: WINDOW, again,
      }));
      // The server sends the screen anew.
      term.reset();
      hideNotice();
    };
    ws.onmessage = (event) => {
      if (typeof event.data === 'string') {
        control(JSON.parse(event.data));
        return;
      }
      const data = new Uint8Array(event.data);
      term.write(data, () => {
        drawn += data.length;
        if (drawn >= ACK_BYTES && socket === ws) {
          send({ t: 'ack', n: drawn });
          drawn = 0;
        }
      });
    };
    ws.onclose = (event) => {
      if (socket === ws) socket = null;
      if (finished) return;
      if (event.code === 4401) {
        // The login has ended.
        finished = true;
        keepToken('');
        location.reload();
        return;
      }
      if (event.code === 4409) {
        notice(t('taken'), [t('take_back'), () => {
          hideNotice();
          connect();
        }]);
        return;
      }
      if (event.code === 4000) {
        // The CUI has ended; the server has said so already.
        return;
      }
      const pause = BACKOFF[Math.min(attempts, BACKOFF.length - 1)];
      attempts += 1;
      if (attempts > 3) {
        notice(t('reconnecting') + ' ' + t('reload_hint'),
               [t('reload'), () => location.reload()]);
      } else {
        notice(t('reconnecting'));
      }
      reconnectTimer = setTimeout(() => connect(true), pause * 1000);
    };
  }

  function control(message) {
    if (message.t === 'old') {
      notice(t('old'), [t('retry'), () => {
        hideNotice();
        connect();
      }], [t('logout'), logout]);
      return;
    }
    if (message.t === 'exit') {
      notice(t('ended'), [t('start_again'), () => {
        hideNotice();
        connect();
      }], [t('logout'), logout]);
    }
  }

  start();
})();
