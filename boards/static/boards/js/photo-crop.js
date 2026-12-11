/* Profile photo cropper.

   Choosing a picture opens a modal where it can be moved, zoomed and rotated
   inside a square, avatar-style crop, and the cropped square is what the form
   sends. It is plain JavaScript with a canvas, so there is no library to load
   and it keeps working on a machine with no internet.

   Progressive enhancement: the wrapper is only "enhanced" when the browser
   can do everything below. Without this file, or on a browser too old for
   <dialog> or DataTransfer, the original file input is left alone and the
   photo is uploaded whole, exactly as before. */
(function () {
  "use strict";

  const OUT_SIZE = 512;      // the saved square, in pixels
  const MAX_ZOOM = 4;        // how far past "just covering the square" the zoom goes
  const T = window.NB_PHOTO_I18N || {};

  const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

  document.querySelectorAll("[data-photo-crop]").forEach(setup);

  function setup(wrap) {
    const input = wrap.querySelector('input[type="file"]');
    const dialog = wrap.querySelector("dialog[data-photo-dialog]");
    const chooseButton = wrap.querySelector("[data-photo-choose]");
    if (!input || !dialog || !chooseButton) return;
    if (typeof dialog.showModal !== "function" || typeof DataTransfer !== "function") return;

    // Translations travel with the markup (data-msg-* on the wrapper), so the
    // cropper speaks the page's language without a separate strings file.
    const say = (key) => wrap.dataset["msg" + key.charAt(0).toUpperCase() + key.slice(1)] || T[key] || "";

    const frame = dialog.querySelector("[data-crop-frame]");
    const canvas = dialog.querySelector("[data-crop-canvas]");
    const zoom = dialog.querySelector("[data-crop-zoom]");
    const saveButton = dialog.querySelector("[data-crop-save]");
    const rotateButton = dialog.querySelector("[data-crop-rotate]");
    const resetButton = dialog.querySelector("[data-crop-reset]");
    const clearBox = wrap.querySelector('input[type="checkbox"][name$="-clear"]');
    const preview = wrap.querySelector("[data-photo-preview]");
    const ctx = canvas && canvas.getContext("2d");
    if (!frame || !canvas || !ctx) return;

    // From here on the custom button and the modal do the work, so the plain
    // file input is hidden (see .photo-field.is-enhanced in the stylesheet).
    wrap.classList.add("is-enhanced");

    let img = null;           // ImageBitmap or <img>
    let imgW = 0, imgH = 0;
    let rot = 0;              // quarter turns, 0..3
    let zoomFactor = 1;       // 1 .. MAX_ZOOM, relative to the "cover" scale
    let tx = 0, ty = 0;       // image centre offset from the square's centre, CSS px
    let size = 0;             // square side, CSS px
    let dpr = 1;
    let objectUrl = "";       // for the decoded <img> fallback
    let stagedFile = null;    // the last confirmed crop, to restore on Cancel
    let committing = false;

    const pointers = new Map();
    let drag = null;
    let pinch = null;

    // ---- geometry -------------------------------------------------------
    // Only quarter turns are offered, so the rotated image swaps width and
    // height on odd turns. "Cover" means the image always fills the square.
    function rotatedDims() {
      const odd = rot % 2 === 1;
      return { w: odd ? imgH : imgW, h: odd ? imgW : imgH };
    }
    function coverScale() {
      const { w, h } = rotatedDims();
      return Math.max(size / w, size / h);
    }
    function scaleNow() {
      return coverScale() * zoomFactor;
    }
    function clampPan() {
      const { w, h } = rotatedDims();
      const s = scaleNow();
      const maxX = Math.max(0, (w * s - size) / 2);
      const maxY = Math.max(0, (h * s - size) / 2);
      tx = clamp(tx, -maxX, maxX);
      ty = clamp(ty, -maxY, maxY);
    }

    // ---- drawing --------------------------------------------------------
    function draw() {
      if (!img) return;
      clampPan();
      const s = scaleNow();
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, size, size);
      ctx.save();
      ctx.translate(size / 2, size / 2);
      ctx.translate(tx, ty);
      ctx.rotate((rot * Math.PI) / 2);
      ctx.scale(s, s);
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(img, -imgW / 2, -imgH / 2, imgW, imgH);
      ctx.restore();
      if (zoom) zoom.value = String(Math.round(((zoomFactor - 1) / (MAX_ZOOM - 1)) * 100));
    }

    function resize() {
      const rect = frame.getBoundingClientRect();
      size = Math.max(120, Math.round(Math.min(rect.width, rect.height) || 320));
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(size * dpr);
      canvas.height = Math.round(size * dpr);
      if (img) draw();
    }

    // Zoom about a point (CSS px from the square's centre), so the picture
    // under the cursor or fingers stays put.
    function zoomTo(nextFactor, atX, atY) {
      const oldScale = scaleNow();
      zoomFactor = clamp(nextFactor, 1, MAX_ZOOM);
      const newScale = scaleNow();
      const ratio = oldScale ? newScale / oldScale : 1;
      tx = atX + (tx - atX) * ratio;
      ty = atY + (ty - atY) * ratio;
      draw();
    }

    // ---- pointers: drag to move, pinch to zoom -------------------------
    function pinchState() {
      const [a, b] = Array.from(pointers.values());
      const dx = a.x - b.x, dy = a.y - b.y;
      return {
        dist: Math.hypot(dx, dy),
        mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
        zoom: zoomFactor, tx, ty,
      };
    }

    canvas.addEventListener("pointerdown", (event) => {
      if (!img) return;
      canvas.setPointerCapture(event.pointerId);
      pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (pointers.size === 1) {
        drag = { x: event.clientX, y: event.clientY, tx, ty };
      } else if (pointers.size === 2) {
        drag = null;
        pinch = pinchState();
      }
    });

    canvas.addEventListener("pointermove", (event) => {
      if (!pointers.has(event.pointerId)) return;
      pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      if (pointers.size === 1 && drag) {
        tx = drag.tx + (event.clientX - drag.x);
        ty = drag.ty + (event.clientY - drag.y);
        draw();
      } else if (pointers.size === 2 && pinch) {
        const state = pinchState();
        if (state.dist > 0 && pinch.dist > 0) {
          const rect = canvas.getBoundingClientRect();
          const atX = pinch.mid.x - rect.left - size / 2;
          const atY = pinch.mid.y - rect.top - size / 2;
          const oldScale = coverScale() * pinch.zoom;
          const nextZoom = clamp(pinch.zoom * (state.dist / pinch.dist), 1, MAX_ZOOM);
          zoomFactor = nextZoom;
          const ratio = oldScale ? (coverScale() * nextZoom) / oldScale : 1;
          tx = atX + (pinch.tx - atX) * ratio;
          ty = atY + (pinch.ty - atY) * ratio;
          draw();
        }
      }
    });

    function endPointer(event) {
      pointers.delete(event.pointerId);
      if (pointers.size < 2) pinch = null;
      if (pointers.size === 0) drag = null;
    }
    ["pointerup", "pointercancel", "pointerleave"].forEach((name) => {
      canvas.addEventListener(name, endPointer);
    });

    canvas.addEventListener("wheel", (event) => {
      if (!img) return;
      event.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const atX = event.clientX - rect.left - size / 2;
      const atY = event.clientY - rect.top - size / 2;
      zoomTo(zoomFactor * Math.exp(-event.deltaY * 0.0016), atX, atY);
    }, { passive: false });

    // ---- keyboard: arrows move, +/- zoom -------------------------------
    canvas.addEventListener("keydown", (event) => {
      if (!img) return;
      const step = event.shiftKey ? 40 : 12;
      const handled = {
        ArrowLeft: () => { tx += step; },
        ArrowRight: () => { tx -= step; },
        ArrowUp: () => { ty += step; },
        ArrowDown: () => { ty -= step; },
      }[event.key];
      if (handled) { handled(); draw(); event.preventDefault(); return; }
      if (event.key === "+" || event.key === "=") { zoomTo(zoomFactor * 1.1, 0, 0); event.preventDefault(); }
      if (event.key === "-" || event.key === "_") { zoomTo(zoomFactor / 1.1, 0, 0); event.preventDefault(); }
    });

    // ---- controls -------------------------------------------------------
    zoom?.addEventListener("input", () => {
      zoomTo(1 + (Number(zoom.value) / 100) * (MAX_ZOOM - 1), 0, 0);
    });
    rotateButton?.addEventListener("click", () => {
      rot = (rot + 1) % 4;
      draw();
    });
    resetButton?.addEventListener("click", () => {
      rot = 0;
      zoomFactor = 1;
      tx = ty = 0;
      draw();
    });

    // ---- opening a picture ---------------------------------------------
    async function decode(file) {
      if (window.createImageBitmap) {
        try {
          const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
          return { el: bitmap, w: bitmap.width, h: bitmap.height };
        } catch (error) {
          try {
            const bitmap = await createImageBitmap(file);
            return { el: bitmap, w: bitmap.width, h: bitmap.height };
          } catch (error2) { /* fall through to <img> */ }
        }
      }
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      objectUrl = URL.createObjectURL(file);
      const image = await new Promise((resolve, reject) => {
        const el = new Image();
        el.onload = () => resolve(el);
        el.onerror = () => reject(new Error("decode"));
        el.src = objectUrl;
      });
      // <img> already applies the photo's own orientation in modern browsers.
      return { el: image, w: image.naturalWidth || image.width, h: image.naturalHeight || image.height };
    }

    async function openWith(file) {
      let decoded;
      try {
        decoded = await decode(file);
      } catch (error) {
        const message = say("unreadable") || "That file could not be opened.";
        if (window.nbToast) window.nbToast(message, "error");
        else window.alert(message);
        restoreInput();
        return;
      }
      img = decoded.el;
      imgW = decoded.w;
      imgH = decoded.h;
      rot = 0;
      zoomFactor = 1;
      tx = ty = 0;
      dialog.showModal();
      // The square has no size until it has been laid out.
      requestAnimationFrame(() => requestAnimationFrame(() => {
        resize();
        draw();
        canvas.focus();
      }));
    }

    // ---- staged file handling ------------------------------------------
    function stageFile(file) {
      stagedFile = file;
      const transfer = new DataTransfer();
      transfer.items.add(file);
      try {
        input.files = transfer.files;
      } catch (error) { /* very old browser: leave the input as it was */ }
    }

    function restoreInput() {
      if (stagedFile) {
        stageFile(stagedFile);
      } else {
        try { input.value = ""; } catch (error) { /* ignore */ }
      }
    }

    function showPreview(url) {
      if (!preview) return;
      const previous = preview.querySelector("img[data-object-url]");
      if (previous && previous.dataset.objectUrl) URL.revokeObjectURL(previous.dataset.objectUrl);
      preview.replaceChildren();
      const image = document.createElement("img");
      image.className = "avatar avatar-lg avatar-photo";
      image.alt = "";
      image.dataset.objectUrl = url;
      image.src = url;
      preview.append(image);
    }

    function commit() {
      if (!img) return;
      const out = document.createElement("canvas");
      out.width = out.height = OUT_SIZE;
      const octx = out.getContext("2d");
      if (!octx) return;
      // JPEG has no transparency, so the (invisible) corners are filled white
      // rather than coming out black.
      octx.fillStyle = "#ffffff";
      octx.fillRect(0, 0, OUT_SIZE, OUT_SIZE);
      const k = OUT_SIZE / size;
      octx.save();
      octx.translate(OUT_SIZE / 2, OUT_SIZE / 2);
      octx.translate(tx * k, ty * k);
      octx.rotate((rot * Math.PI) / 2);
      const s = scaleNow() * k;
      octx.scale(s, s);
      octx.imageSmoothingEnabled = true;
      octx.imageSmoothingQuality = "high";
      octx.drawImage(img, -imgW / 2, -imgH / 2, imgW, imgH);
      octx.restore();

      if (saveButton) saveButton.disabled = true;
      out.toBlob((blob) => {
        if (saveButton) saveButton.disabled = false;
        if (!blob) return;
        const file = new File([blob], "avatar.jpg", { type: "image/jpeg" });
        stageFile(file);
        if (clearBox) clearBox.checked = false;
        showPreview(URL.createObjectURL(blob));
        committing = true;
        dialog.close();
        const ready = say("ready");
        if (ready && window.nbToast) window.nbToast(ready);
      }, "image/jpeg", 0.92);
    }

    // ---- wiring ---------------------------------------------------------
    chooseButton.addEventListener("click", () => {
      // Clearing first means picking the same file again still fires "change".
      input.value = "";
      input.click();
    });

    input.addEventListener("change", () => {
      const file = input.files && input.files[0];
      if (file) openWith(file);
    });

    dialog.querySelectorAll("[data-crop-close]").forEach((button) => {
      button.addEventListener("click", () => dialog.close());
    });
    saveButton?.addEventListener("click", commit);

    // Esc, the backdrop, or Cancel all put back whatever was staged before.
    dialog.addEventListener("close", () => {
      if (!committing) restoreInput();
      committing = false;
    });
    // The crop is thrown away as soon as the page goes: free the decoded image.
    window.addEventListener("pagehide", () => {
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    });

    if (window.ResizeObserver) {
      new ResizeObserver(() => { if (dialog.open && img) resize(); }).observe(frame);
    }
  }
})();
