/* Direct-to-storage private evidence uploader, retry manager, and camera helper. */
(function () {
    "use strict";

    const MAX_BYTES = 10 * 1024 * 1024;
    const ALLOWED_TYPES = new Set(["image/jpeg", "image/png"]);

    function getCsrfToken(root) {
        const input = (root && root.querySelector('input[name="csrfmiddlewaretoken"]'))
            || document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (input && input.value) return input.value;
        const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : "";
    }

    function isSameOrigin(url) {
        try { return new URL(url, window.location.origin).origin === window.location.origin; }
        catch (_e) { return false; }
    }

    function validateFile(file) {
        if (!file || file.size <= 0) return "File foto kosong. Pilih foto JPEG atau PNG.";
        if (file.size > MAX_BYTES) return "Ukuran foto melebihi batas maksimal 10 MB.";
        if (file.type && !ALLOWED_TYPES.has(file.type)) {
            return "Format foto tidak didukung. Gunakan foto JPEG atau PNG.";
        }
        return null;
    }

    async function readJsonSafe(resp) {
        try { return await resp.json(); } catch (_e) { return {}; }
    }

    function showSlotPreview(slotEl, url, altText) {
        const host = slotEl.querySelector("[data-slot-media]") || slotEl;
        let img = host.querySelector("[data-slot-preview]");
        if (!img) {
            img = document.createElement("img");
            img.setAttribute("data-slot-preview", "");
            img.className = "h-full w-full object-cover";
            img.onerror = () => img.classList.add("hidden");
            host.prepend(img);
        }
        img.src = url;
        img.alt = altText || "Pratinjau foto barang";
        img.classList.remove("hidden");
        const empty = host.querySelector("[data-slot-empty]");
        if (empty) empty.classList.add("hidden");
    }

    function setSlotState(slotEl, state, badgeText) {
        slotEl.dataset.state = state;
        const badge = slotEl.querySelector("[data-slot-badge]");
        if (badge && badgeText !== undefined) {
            badge.textContent = badgeText;
            badge.classList.toggle("hidden", !badgeText);
        }
        const retryBtn = slotEl.querySelector("[data-slot-retry]");
        if (retryBtn) retryBtn.classList.toggle("hidden", state !== "failed");
    }

    function updateWidgetError(widget, failedSlot, message) {
        const box = widget.querySelector("[data-evidence-error-box]");
        if (!box) return;
        if (!failedSlot) {
            box.classList.add("hidden");
            delete box._retrySlot;
            return;
        }
        const title = box.querySelector("[data-error-title]");
        const detail = box.querySelector("[data-error-detail]");
        if (title) title.textContent = `${failedSlot.dataset.label || "Foto"} belum tersimpan`;
        if (detail) detail.textContent = message;
        box._retrySlot = failedSlot;
        box.classList.remove("hidden");
    }

    function refreshCoverageBadge(widget) {
        const badge = widget.querySelector("[data-coverage-count]");
        if (!badge) return;
        const all = widget.querySelectorAll('[data-evidence-slot][data-kind="GUIDED"]').length;
        const saved = widget.querySelectorAll('[data-evidence-slot][data-kind="GUIDED"][data-state="saved"]').length;
        badge.textContent = `${saved}/${all}`;
    }

    async function uploadFileToSlot(widget, slotEl, file) {
        const clientErr = validateFile(file);
        if (clientErr) {
            slotEl._lastFile = file;
            setSlotState(slotEl, "failed", "Gagal");
            updateWidgetError(widget, slotEl, clientErr);
            return;
        }
        if (slotEl.dataset.state === "uploading") return;

        const stage = slotEl.dataset.stage || widget.dataset.stage;
        const kind = slotEl.dataset.kind || "GUIDED";
        const angle = slotEl.dataset.angle || "";
        const label = slotEl.dataset.label || "Foto";
        const csrf = getCsrfToken(widget);
        const objectUrl = URL.createObjectURL(file);

        slotEl._lastFile = file;
        if (kind === "GUIDED" || slotEl.dataset.previewSelf === "true") showSlotPreview(slotEl, objectUrl, label);
        setSlotState(slotEl, "uploading", "Mengunggah...");
        updateWidgetError(widget, null, "");

        try {
            const prepResp = await fetch(widget.dataset.prepareUrl, {
                method: "POST",
                credentials: "same-origin",
                headers: { "Content-Type": "application/json", "Accept": "application/json", "X-CSRFToken": csrf },
                body: JSON.stringify({ stage, kind, angle, content_type: ALLOWED_TYPES.has(file.type) ? file.type : "" }),
            });
            const ticket = await readJsonSafe(prepResp);
            if (prepResp.status === 401) throw new Error("Sesi masuk berakhir. Muat ulang halaman lalu masuk kembali.");
            if (!prepResp.ok) throw new Error(ticket.error || "Gagal menyiapkan unggahan foto.");

            const sameOriginPut = isSameOrigin(ticket.upload_url);
            const putHeaders = Object.assign({}, ticket.headers || {});
            if (sameOriginPut && csrf) putHeaders["X-CSRFToken"] = csrf;
            let putResp;
            try {
                putResp = await fetch(ticket.upload_url, {
                    method: ticket.method || "PUT",
                    credentials: sameOriginPut ? "same-origin" : "omit",
                    headers: putHeaders,
                    body: file,
                });
            } catch (_netErr) {
                throw new Error("Koneksi terputus saat mengunggah foto. Periksa internet lalu coba lagi.");
            }
            if (!putResp.ok) throw new Error("Gagal mengirim foto ke penyimpanan. Coba ulangi unggahan.");

            const finResp = await fetch(ticket.finalize_url, {
                method: "POST",
                credentials: "same-origin",
                headers: { "Accept": "application/json", "X-CSRFToken": csrf },
            });
            const fin = await readJsonSafe(finResp);
            if (!finResp.ok) throw new Error(fin.error || "Foto tidak lolos verifikasi. Gunakan foto JPEG atau PNG.");

            delete slotEl._lastFile;
            if (kind === "GUIDED" || slotEl.dataset.previewSelf === "true") showSlotPreview(slotEl, fin.photo_url, label);
            setSlotState(slotEl, "saved", slotEl.dataset.savedLabel || label);
            refreshCoverageBadge(widget);

            const prevVer = Number(widget.dataset.revisionVersion || 0);
            widget.dispatchEvent(new CustomEvent("evidence:uploaded", { bubbles: true, detail: fin }));
            if (widget.dataset.reloadOnUpload === "true" || kind === "CLOSEUP" || (prevVer && fin.revision_version && fin.revision_version !== prevVer)) {
                window.location.reload();
            }
        } catch (err) {
            setSlotState(slotEl, "failed", "Gagal");
            updateWidgetError(widget, slotEl, err.message || "Unggahan gagal. Coba lagi.");
        } finally {
            URL.revokeObjectURL(objectUrl);
        }
    }

    function initCamera(widget) {
        const video = widget.querySelector("[data-camera-video]");
        const openBtns = widget.querySelectorAll("[data-camera-open]");
        const captureBtn = widget.querySelector("[data-camera-capture]");
        const closeBtns = widget.querySelectorAll("[data-camera-close]");
        const shell = widget.querySelector("[data-camera-shell]");
        const fallback = widget.querySelector("[data-camera-fallback]");
        const angleLabel = widget.querySelector("[data-camera-angle-label]");
        if (!video || !openBtns.length) return;

        let stream = null;
        let activeSlot = null;
        const stopCamera = () => {
            if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
            video.srcObject = null;
            if (shell) shell.classList.add("hidden");
        };
        const fallbackToGallery = (slot) => {
            if (fallback) fallback.classList.remove("hidden");
            const input = (slot && slot.querySelector('input[type="file"]')) || widget.querySelector("[data-active-file-input]");
            if (input) input.click();
        };

        openBtns.forEach((openBtn) => {
            openBtn.addEventListener("click", async () => {
                activeSlot = openBtn.closest("[data-evidence-slot]");
                if (angleLabel && openBtn.dataset.cameraLabel) angleLabel.textContent = openBtn.dataset.cameraLabel;
                if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return fallbackToGallery(activeSlot);
                try {
                    stopCamera();
                    stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: false });
                    video.srcObject = stream;
                    if (shell) { shell.classList.remove("hidden"); shell.scrollIntoView({ behavior: "smooth", block: "nearest" }); }
                    if (fallback) fallback.classList.add("hidden");
                } catch (_e) { fallbackToGallery(activeSlot); }
            });
        });
        closeBtns.forEach((btn) => btn.addEventListener("click", stopCamera));
        window.addEventListener("pagehide", stopCamera);
        if (captureBtn) {
            captureBtn.addEventListener("click", () => {
                if (!stream || !video.videoWidth || !video.videoHeight) return;
                const canvas = document.createElement("canvas");
                canvas.width = video.videoWidth;
                canvas.height = video.videoHeight;
                canvas.getContext("2d").drawImage(video, 0, 0);
                canvas.toBlob((blob) => {
                    stopCamera();
                    const slot = activeSlot || widget.querySelector("[data-evidence-slot]");
                    if (blob && slot) uploadFileToSlot(widget, slot, new File([blob], "kamera-pastiaman.jpg", { type: "image/jpeg" }));
                }, "image/jpeg", 0.92);
            });
        }
    }

    function initWidget(widget) {
        widget.querySelectorAll("[data-evidence-slot]").forEach((slotEl) => {
            const input = slotEl.querySelector('input[type="file"]');
            if (input) {
                input.addEventListener("change", () => {
                    const file = input.files && input.files[0];
                    input.value = "";
                    if (file) uploadFileToSlot(widget, slotEl, file);
                });
            }
            const retry = slotEl.querySelector("[data-slot-retry]");
            if (retry) {
                retry.addEventListener("click", (ev) => {
                    ev.preventDefault();
                    if (slotEl._lastFile) uploadFileToSlot(widget, slotEl, slotEl._lastFile);
                });
            }
        });

        const globalRetry = widget.querySelector("[data-evidence-retry-btn]");
        if (globalRetry) {
            globalRetry.addEventListener("click", () => {
                const box = widget.querySelector("[data-evidence-error-box]");
                if (box && box._retrySlot && box._retrySlot._lastFile) uploadFileToSlot(widget, box._retrySlot, box._retrySlot._lastFile);
            });
        }

        widget.querySelectorAll("[data-preview-trigger]").forEach((btn) => {
            btn.addEventListener("click", () => {
                const img = widget.querySelector("[data-preview-image]");
                const cap = widget.querySelector("[data-preview-caption]");
                if (img && btn.dataset.previewSrc) { img.src = btn.dataset.previewSrc; img.alt = btn.dataset.previewLabel || "Foto kondisi barang"; }
                if (cap && btn.dataset.previewLabel) cap.textContent = btn.dataset.previewLabel;
                widget.querySelectorAll("[data-preview-trigger]").forEach((el) => el.setAttribute("aria-pressed", el === btn ? "true" : "false"));
            });
        });

        initCamera(widget);
    }

    document.addEventListener("DOMContentLoaded", () => {
        document.querySelectorAll("[data-evidence-widget]").forEach(initWidget);
    });
})();
