/* Emergency alert sounds, made with the Web Audio API (no audio files).
   Used by display screens and by the "Test sound" button on the board form.

   Browsers keep audio locked until someone clicks or presses a key on the
   page once (unless the browser was started with autoplay allowed), so the
   player reports when it is blocked and unlocks on the next interaction. */
(function () {
  "use strict";
  const Ctx = window.AudioContext || window.webkitAudioContext;

  /* Each pattern schedules one burst starting at time t and returns its length in seconds. */
  function note(ctx, out, { type = "sine", freq, start, length, peak = 0.9, attack = 0.01 }) {
    const osc = ctx.createOscillator();
    const env = ctx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, start);
    env.gain.setValueAtTime(0.0001, start);
    env.gain.exponentialRampToValueAtTime(peak, start + attack);
    env.gain.exponentialRampToValueAtTime(0.0001, start + length);
    osc.connect(env).connect(out);
    osc.start(start);
    osc.stop(start + length + 0.05);
    return osc;
  }

  const PATTERNS = {
    // Two-tone "ding-dong": noticeable but not frightening.
    chime(ctx, out, t) {
      note(ctx, out, { freq: 880, start: t, length: 1.0 });
      note(ctx, out, { freq: 1760, start: t, length: 0.5, peak: 0.15 });
      note(ctx, out, { freq: 659.25, start: t + 0.5, length: 1.4 });
      note(ctx, out, { freq: 1318.5, start: t + 0.5, length: 0.6, peak: 0.12 });
      return 2.0;
    },
    // Three short, sharp beeps.
    beeps(ctx, out, t) {
      for (let i = 0; i < 3; i++) {
        note(ctx, out, { type: "square", freq: 1046.5, start: t + i * 0.26, length: 0.16, peak: 0.35, attack: 0.005 });
      }
      return 0.9;
    },
    // Rising and falling wail.
    siren(ctx, out, t) {
      const osc = ctx.createOscillator();
      const env = ctx.createGain();
      const tone = ctx.createBiquadFilter();
      osc.type = "sawtooth";
      tone.type = "lowpass"; tone.frequency.value = 2400;
      osc.frequency.setValueAtTime(620, t);
      osc.frequency.linearRampToValueAtTime(1250, t + 1.2);
      osc.frequency.linearRampToValueAtTime(620, t + 2.4);
      env.gain.setValueAtTime(0.0001, t);
      env.gain.exponentialRampToValueAtTime(0.45, t + 0.05);
      env.gain.setValueAtTime(0.45, t + 2.3);
      env.gain.exponentialRampToValueAtTime(0.0001, t + 2.4);
      osc.connect(tone).connect(env).connect(out);
      osc.start(t); osc.stop(t + 2.45);
      return 2.4;
    },
  };

  // Gap after each burst, and how long the "short" / per-minute burst lasts.
  const GAP = { chime: 1.2, beeps: 0.7, siren: 0.15 };
  const BURST_SECONDS = 10;

  function createPlayer({ onBlocked = () => {}, onUnblocked = () => {} } = {}) {
    let ctx = null;
    let run = null;  // the sound playing now: { master, timer, stopped }
    let wanted = null;  // settings we'd like to play once audio is unlocked
    let blocked = false;

    function context() {
      if (!ctx && Ctx) ctx = new Ctx();
      return ctx;
    }
    function setBlocked(value) {
      if (value === blocked) return;
      blocked = value;
      (value ? onBlocked : onUnblocked)();
    }
    // Ask the browser for audio. Resolves true when sound can play.
    async function ready() {
      const c = context();
      if (!c) return false;
      if (c.state !== "running") {
        try {
          await Promise.race([c.resume(), new Promise((r) => setTimeout(r, 400))]);
        } catch (e) { /* still locked */ }
      }
      setBlocked(c.state !== "running");
      return c.state === "running";
    }

    function stop() {
      wanted = null;
      if (!run) return;
      run.stopped = true;
      clearTimeout(run.timer);
      const { master } = run;
      try {
        master.gain.setTargetAtTime(0, ctx.currentTime, 0.03);
        setTimeout(() => master.disconnect(), 200);
      } catch (e) { /* context gone */ }
      run = null;
    }

    async function start(cfg) {
      stop();
      if (!cfg || !PATTERNS[cfg.tone]) return;
      wanted = cfg;
      if (!(await ready()) || wanted !== cfg) return;  // plays later, when unlocked
      const master = ctx.createGain();
      master.gain.value = Math.max(0.1, Math.min(1, (cfg.volume || 80) / 100));
      master.connect(ctx.destination);
      const me = { master, timer: null, stopped: false };
      run = me;
      wanted = null;  // handled: a later click must not replay a finished sound
      const pattern = PATTERNS[cfg.tone];
      const gap = GAP[cfg.tone];
      let burstStarted = ctx.currentTime;

      const loop = () => {
        if (me.stopped) return;
        const now = ctx.currentTime;
        const inBurst = now - burstStarted < BURST_SECONDS;
        if (cfg.repeat === "continuous" || inBurst) {
          const length = pattern(ctx, master, now + 0.02);
          me.timer = setTimeout(loop, (length + gap) * 1000);
        } else if (cfg.repeat === "minute") {
          // Wait for the next minute mark, then play another burst.
          const wait = Math.max(0, burstStarted + 60 - now);
          me.timer = setTimeout(() => { burstStarted = ctx.currentTime; loop(); }, wait * 1000);
        } else {
          run = null;  // "short": done
        }
      };
      loop();
    }

    // Call from a click or key press: unlocks audio, then plays what was waiting.
    async function unlock() {
      const pending = wanted;
      if (await ready() && pending && !run) start(pending);
    }

    // One burst, for previews.
    async function test(tone, volume) {
      stop();
      if (!PATTERNS[tone] || !(await ready())) return false;
      const master = ctx.createGain();
      master.gain.value = Math.max(0.1, Math.min(1, (volume || 80) / 100));
      master.connect(ctx.destination);
      const length = PATTERNS[tone](ctx, master, ctx.currentTime + 0.02);
      setTimeout(() => master.disconnect(), (length + 0.3) * 1000);
      return true;
    }

    return { start, stop, unlock, test, ready, get blocked() { return blocked; }, get playing() { return !!run; } };
  }

  window.NBAlertSound = { createPlayer, supported: !!Ctx, tones: Object.keys(PATTERNS) };
})();
