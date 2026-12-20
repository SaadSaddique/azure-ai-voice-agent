// Voice for the chat: the mic button dictates one message into the box; the call button starts a hands-free
// call (listen → send → speak → listen). Hearing and speaking run in the voice server on port 8770: Voice Live
// (menu_agent/channels/voice/transports/browser_server.py, approach 3); messages still go through the normal chat (app.js), so the
// session, cards and forms are the same whether the customer speaks, types or clicks.
(function () {
  "use strict";

  const VOICE_URL = "ws://" + (window.location.hostname || "127.0.0.1") + ":8770/voice";
  const RATE = 24000;            // PCM16 mono, both directions
  let fillerAfterMs = 600;       // a slow reply gets "One moment." first (the voice server may set it; null: never)
  const NOT_HEARD = "Sorry, I didn't catch that. Could you say it again?";
  // 40 ms blocks of PCM16 from the microphone, posted to the page.
  const WORKLET = "class MicCapture extends AudioWorkletProcessor{constructor(){super();this.b=new Int16Array(960);"
    + "this.n=0}process(inputs){const c=inputs[0][0];if(c){for(let i=0;i<c.length;i++){const s=Math.max(-1,"
    + "Math.min(1,c[i]));this.b[this.n++]=s<0?s*32768:s*32767;if(this.n===960){this.port.postMessage("
    + "this.b.buffer.slice(0));this.n=0}}}return true}}registerProcessor('mic-capture',MicCapture)";

  const chat = window.menuAgentChat;
  const micButton = document.getElementById("micButton");
  const callButton = document.getElementById("callButton");
  const input = document.getElementById("messageInput");
  if (!chat || !micButton || !window.WebSocket || !window.AudioWorkletNode || !navigator.mediaDevices) {
    if (micButton) micButton.parentElement.hidden = true;  // no voice in this browser: text chat as before
    return;
  }
  micButton.parentElement.hidden = false;  // the chat page keeps these hidden until voice is available
  const callBar = document.getElementById("callBar");
  const callState = document.getElementById("callState");
  const callHeard = document.getElementById("callHeard");
  const callSaid = document.getElementById("callSaid");
  const callOrb = document.getElementById("callOrb");
  const callTimer = document.getElementById("callTimer");
  const sessionValue = document.getElementById("sessionIdValue");
  const muteButton = document.getElementById("callMuteButton");
  const endButton = document.getElementById("callEndButton");
  const requestError = document.getElementById("requestError");

  let socket = null;
  let ready = null;           // resolves when the voice server is connected and warmed up
  let audio = null;           // { context, stream, nextTime, sources }
  let mode = null;            // null | "dictation" | "call"
  let turn = 0;               // the customer turn being listened to (0: none)
  let turns = 0;              // turn numbers only go up, so a stopped turn's late result is never taken
  let muted = false;
  let waitingReply = false;
  let fillerTimer = null;
  let pending = 0;            // speak requests not yet finished by the server
  let discard = 0;            // of those, interrupted ones whose audio is dropped
  let carry = null;           // an odd byte between audio chunks
  let dictationBase = "";
  let clock = null;           // the call timer
  let hangUpAfterReply = false;  // the order was just confirmed: end the call once the reply has been said
  let meter = null;              // the mic level that makes the call icon grow while listening
  // Twilio call button (development, shown on 127.0.0.1 only): the same call as the call button, but the
  // audio goes through Twilio (Voice SDK → TwiML App → /voice/twilio → Voice Live) instead of this page's mic and
  // speaker. The messages (listen / heard / speak) go to /voice/twilio/page, so the chat, cards and order panel
  // update and voice_reply is spoken, exactly as in the Voice Live call.
  const twilioButton = document.getElementById("twilioCallButton");
  const TWILIO_SDK = "https://cdn.jsdelivr.net/npm/@twilio/voice-sdk@2.11.2/dist/twilio.min.js";
  const TWILIO_CONNECT_MS = 30000;
  let twilio = null;             // { device, call } while a Twilio call is on
  let activeButton = callButton; // the button that started the call

  function note(text) {
    requestError.textContent = text;
    requestError.hidden = false;
  }

  function setState(state, text) {
    callBar.dataset.state = state;
    callState.textContent = text;
  }

  // --- connection ---------------------------------------------------------------------------------

  function connect(url) {
    if (ready) return ready;
    ready = new Promise(function (resolve, reject) {
      socket = new WebSocket(url || VOICE_URL);
      socket.binaryType = "arraybuffer";
      socket.onmessage = function (event) {
        if (typeof event.data !== "string") { if (!discard) play(event.data); return; }
        const message = JSON.parse(event.data);
        if (message.type === "ready") {
          if (message.filler_after_ms !== undefined) fillerAfterMs = message.filler_after_ms;
          resolve();
        }
        else handle(message);
      };
      socket.onclose = function () {
        socket = null;
        ready = null;
        pending = discard = 0;
        reject(new Error("The voice server isn't running (python -m voice_agent.transports.browser_server)"));
        if (mode === "call") { endCall(); note("The voice call was disconnected."); }
        if (mode === "dictation") finishDictation();
      };
    });
    return ready;
  }

  function disconnect() {
    if (socket) {
      socket.onclose = socket.onmessage = null;  // a closing socket must not touch the next call
      socket.close();
    }
    socket = null;
    ready = null;
    pending = discard = 0;
  }

  function send(message) {
    if (socket && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
  }

  // --- microphone and speaker ---------------------------------------------------------------------

  async function openAudio() {
    if (audio) return;
    const context = new AudioContext({ sampleRate: RATE });
    context.resume();  // created on the click, so the browser lets it play
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
    });
    await context.audioWorklet.addModule(URL.createObjectURL(new Blob([WORKLET], { type: "text/javascript" })));
    const capture = new AudioWorkletNode(context, "mic-capture");
    capture.port.onmessage = function (event) {
      if (turn && !muted && socket && socket.readyState === WebSocket.OPEN) socket.send(event.data);
    };
    const mute = context.createGain();  // keeps the capture running without playing the mic back
    mute.gain.value = 0;
    const source = context.createMediaStreamSource(stream);
    source.connect(capture).connect(mute).connect(context.destination);
    const analyser = context.createAnalyser();
    analyser.fftSize = 512;
    source.connect(analyser);
    audio = { context: context, stream: stream, nextTime: 0, sources: [], analyser: analyser };
    startMeter();
  }

  // The call icon follows the voice: it grows with the customer's voice while listening.
  function startMeter() {
    const samples = new Uint8Array(512);
    const tick = function () {
      if (!audio) { meter = null; callBar.style.setProperty("--level", "0"); return; }
      let level = 0;
      if (mode === "call" && callBar.dataset.state === "listening") {
        audio.analyser.getByteTimeDomainData(samples);
        let sum = 0;
        for (let i = 0; i < samples.length; i++) { const v = (samples[i] - 128) / 128; sum += v * v; }
        level = Math.min(1, Math.sqrt(sum / samples.length) * 6);
      }
      callBar.style.setProperty("--level", level.toFixed(2));
      meter = window.requestAnimationFrame(tick);
    };
    if (!meter) meter = window.requestAnimationFrame(tick);
  }

  function closeAudio() {
    if (!audio) return;
    audio.stream.getTracks().forEach(function (track) { track.stop(); });
    audio.context.close();
    audio = null;
    carry = null;
  }

  function play(buffer) {
    if (!audio) return;
    let bytes = new Uint8Array(buffer);
    if (carry) {
      const joined = new Uint8Array(carry.length + bytes.length);
      joined.set(carry);
      joined.set(bytes, carry.length);
      bytes = joined;
      carry = null;
    }
    if (bytes.length % 2) { carry = bytes.slice(-1); bytes = bytes.slice(0, -1); }
    if (!bytes.length) return;
    const pcm = new Int16Array(bytes.buffer, bytes.byteOffset, bytes.length / 2);
    const ctx = audio.context;
    const clip = ctx.createBuffer(1, pcm.length, RATE);
    const channel = clip.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) channel[i] = pcm[i] / 32768;
    const source = ctx.createBufferSource();
    source.buffer = clip;
    source.connect(ctx.destination);
    const at = Math.max(ctx.currentTime + 0.03, audio.nextTime);
    source.start(at);
    audio.nextTime = at + clip.duration;
    audio.sources.push(source);
    source.onended = function () { if (audio) audio.sources = audio.sources.filter(function (s) { return s !== source; }); };
  }

  function stopPlayback() {
    if (!audio) return;
    audio.sources.forEach(function (source) { try { source.stop(); } catch (_error) { /* already ended */ } });
    audio.sources = [];
    audio.nextTime = 0;
    carry = null;
  }

  function playbackLeftMs() {
    return audio ? Math.max(0, (audio.nextTime - audio.context.currentTime) * 1000) : 0;
  }

  // --- turns --------------------------------------------------------------------------------------

  function listen() {
    turn = ++turns;
    send({ type: "listen", turn: turn, stage: chat.stage(), ui: chat.ui(), session: sessionValue.textContent });
    if (mode === "call") { setState("listening", "Listening…"); callHeard.textContent = "Go ahead, I'm listening."; }
  }

  function stopListening() {
    if (turn) send({ type: "stop" });
    turn = 0;
  }

  function say(text, type) {
    pending += 1;
    if (type !== "filler" && callSaid) callSaid.textContent = text;
    send(type === "filler" ? { type: "filler" } : { type: "speak", text: text, stage: chat.stage() });
    if (mode === "call" && type !== "filler") setState("speaking", "Speaking…");
  }

  function hangUpWhenSaid() {
    if (mode !== "call") return;
    const left = playbackLeftMs();
    if (pending || left > 0) { window.setTimeout(hangUpWhenSaid, left + 300); return; }
    endCall();
    if (chat.notice) chat.notice("Call ended: your order was placed and sent to our booking team.");
  }

  function listenWhenIdle() {
    if (hangUpAfterReply) { hangUpWhenSaid(); return; }  // no more listening after confirmation
    if (mode !== "call" || muted || waitingReply || pending || turn) return;
    const left = playbackLeftMs();
    if (left > 0) { window.setTimeout(listenWhenIdle, left + 200); return; }
    listen();
  }

  function handle(message) {
    if (message.type === "partial" && message.turn === turn) {
      if (mode === "dictation") input.value = dictationBase + message.text;
      else callHeard.textContent = "You: " + message.text;
    } else if (message.type === "heard" && message.turn === turn) {
      turn = 0;
      if (message.quiet_mic) note("Your microphone sounds very quiet. Check its input volume.");
      if (mode === "dictation") {
        input.value = (dictationBase + (message.sent || "")).trim();
        finishDictation();
        input.focus();
      } else if (mode === "call") {
        if (message.status === "Success" && message.sent) {
          callHeard.textContent = "You: " + message.sent;
          chat.send(message.sent);
        } else if (message.speech_ms > 0) {
          say(NOT_HEARD);            // something was said but not understood
        } else {
          listen();                  // nobody spoke: keep listening quietly
        }
      }
    } else if (message.type === "spoken") {
      pending = Math.max(0, pending - 1);
      if (discard) { discard -= 1; return; }
      if (message.kind === "reply") listenWhenIdle();
    } else if (message.type === "error") {
      note(message.message);
      if (message.message.indexOf("Listening") === 0) { turn = 0; listenWhenIdle(); }
    }
  }

  // The chat (typed, clicked or spoken) sends a message: stop listening, play a filler if the reply is slow.
  document.addEventListener("menu-agent:sending", function () {
    if (mode !== "call") return;
    stopListening();
    if (pending) send({ type: "cancel" });  // the voice server stops it too, so the next reply is quick
    discard = pending;   // a reply still being read out is cut off
    stopPlayback();
    waitingReply = true;
    setState("thinking", "Thinking…");
    window.clearTimeout(fillerTimer);
    if (fillerAfterMs !== null) {
      fillerTimer = window.setTimeout(function () { if (waitingReply) say("", "filler"); }, fillerAfterMs);
    }
  });

  document.addEventListener("menu-agent:reply", function (event) {
    if (mode !== "call") return;
    hangUpAfterReply = Boolean(event.detail.confirmed);
    waitingReply = false;
    window.clearTimeout(fillerTimer);
    say(event.detail.voice || event.detail.text);
  });

  // --- call ---------------------------------------------------------------------------------------

  function startClock() {
    const started = Date.now();
    const tick = function () {
      const seconds = Math.floor((Date.now() - started) / 1000);
      callTimer.textContent = Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
    };
    tick();
    clock = window.setInterval(tick, 1000);
  }

  async function startCall(button) {
    if (mode) return;
    mode = "call";
    activeButton = button || callButton;
    muted = false;
    muteButton.setAttribute("aria-pressed", "false");
    activeButton.setAttribute("aria-pressed", "true");
    callButton.disabled = activeButton !== callButton;
    if (twilioButton) twilioButton.disabled = activeButton !== twilioButton;
    micButton.disabled = true;
    callBar.hidden = false;
    setState("thinking", "Connecting…");
    callHeard.textContent = "Allow the microphone if your browser asks.";
    if (callSaid) callSaid.textContent = "";
    callBar.classList.remove("is-min");
    if (callOrb) callOrb.setAttribute("aria-expanded", "true");
    try {
      if (activeButton === twilioButton) await startTwilioCall();
      else { await openAudio(); await connect(); }
    } catch (error) {
      if (activeButton === twilioButton) { endCall(); note("Twilio call failed: " + error.message + "."); return; }
      endCall();
      note("Voice isn't available: " + (error.message || "microphone blocked") + ".");
      return;
    }
    if (mode !== "call") return;
    startClock();
    if (chat.busy()) { waitingReply = true; setState("thinking", "Thinking…"); }
    else say(chat.lastVoice ? chat.lastVoice() : chat.lastReply());
  }

  function loadTwilioSdk() {
    if (window.Twilio && window.Twilio.Device) return Promise.resolve();
    return new Promise(function (resolve, reject) {
      const script = document.createElement("script");
      script.src = TWILIO_SDK;
      script.onload = resolve;
      script.onerror = function () { reject(new Error("the Twilio Voice SDK could not be loaded")); };
      document.head.appendChild(script);
    });
  }

  async function startTwilioCall() {
    await loadTwilioSdk();
    const response = await fetch("/voice/twilio/token", { cache: "no-store" });
    const body = await response.json().catch(function () { return {}; });
    if (!response.ok || !body.token) {
      throw new Error(body.detail || "no Twilio token (HTTP " + response.status + "; open the page on 127.0.0.1)");
    }
    // The page's messages first (the server pairs them with the Twilio call by the link), then the call itself.
    const linked = connect("ws://" + window.location.host + "/voice/twilio/page?link=" + encodeURIComponent(body.link));
    linked.catch(function () { /* reported below */ });
    const device = new window.Twilio.Device(body.token, { codecPreferences: ["opus", "pcmu"], logLevel: "error" });
    device.on("error", function (error) { note("Twilio: " + (error.message || error)); });
    twilio = { device: device, call: null };
    callHeard.textContent = "Calling through Twilio…";
    const call = await device.connect({ params: { link: body.link } });
    if (!twilio) { call.disconnect(); return; }  // ended while connecting
    twilio.call = call;
    call.on("disconnect", function () { if (twilio && mode === "call") endCall(); });
    call.on("error", function (error) { note("Twilio: " + (error.message || error)); });
    await Promise.race([linked, new Promise(function (_resolve, reject) {
      window.setTimeout(function () { reject(new Error("Twilio did not connect the call in time")); }, TWILIO_CONNECT_MS);
    })]);
  }

  function endTwilioCall() {
    if (!twilio) return;
    const ending = twilio;
    twilio = null;
    try {
      if (ending.call) ending.call.disconnect();
      ending.device.destroy();
    } catch (_error) { /* already closed */ }
  }

  function endCall() {
    mode = null;
    endTwilioCall();
    hangUpAfterReply = false;
    stopListening();
    waitingReply = false;
    window.clearTimeout(fillerTimer);
    stopPlayback();
    closeAudio();
    disconnect();
    callBar.hidden = true;
    window.clearInterval(clock);
    callTimer.textContent = "0:00";
    callButton.setAttribute("aria-pressed", "false");
    callButton.disabled = false;
    if (twilioButton) { twilioButton.setAttribute("aria-pressed", "false"); twilioButton.disabled = false; }
    micButton.disabled = false;
  }

  muteButton.addEventListener("click", function () {
    muted = !muted;
    muteButton.setAttribute("aria-pressed", String(muted));
    muteButton.setAttribute("aria-label", muted ? "Unmute microphone" : "Mute microphone");
    if (twilio && twilio.call) twilio.call.mute(muted);
    if (muted) { stopListening(); setState("muted", "Muted"); callHeard.textContent = "Unmute to keep talking."; }
    else listenWhenIdle();
  });
  endButton.addEventListener("click", endCall);
  if (callOrb) {  // the icon folds the call card away and back (the call goes on)
    callOrb.addEventListener("click", function () {
      const folded = callBar.classList.toggle("is-min");
      callOrb.setAttribute("aria-expanded", String(!folded));
      callOrb.setAttribute("aria-label", folded ? "Show the call" : "Minimise the call");
    });
  }
  callButton.addEventListener("click", function () { if (mode === "call") endCall(); else startCall(callButton); });
  if (twilioButton && ["127.0.0.1", "localhost"].indexOf(window.location.hostname) >= 0) {
    twilioButton.hidden = false;
    twilioButton.addEventListener("click", function () { if (mode === "call") endCall(); else startCall(twilioButton); });
  }

  // --- dictation ----------------------------------------------------------------------------------

  function finishDictation() {
    stopListening();
    mode = null;
    micButton.setAttribute("aria-pressed", "false");
    micButton.setAttribute("aria-label", "Speak your message");
    callButton.disabled = false;
    if (twilioButton) twilioButton.disabled = false;
    input.placeholder = "Tell me what you’re arranging…";
    closeAudio();
  }

  micButton.addEventListener("click", async function () {
    if (mode === "dictation") { finishDictation(); return; }
    if (mode) return;
    mode = "dictation";
    dictationBase = input.value.trim() ? input.value.trim() + " " : "";
    micButton.setAttribute("aria-pressed", "true");
    micButton.setAttribute("aria-label", "Stop dictation");
    callButton.disabled = true;
    if (twilioButton) twilioButton.disabled = true;
    input.placeholder = "Listening… it stops when you pause.";
    try {
      await openAudio();
      await connect();
    } catch (error) {
      finishDictation();
      note("Voice isn't available: " + (error.message || "microphone blocked") + ".");
      return;
    }
    if (mode === "dictation") listen();
  });
})();
