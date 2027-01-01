const refresh = document.getElementById("refresh");
const photoError = document.getElementById("photo-error");

if (photoError) {
    const cover = document.querySelector("button[popovertarget=zoom]");
    const zoom = document.getElementById("zoom");
    const images = [cover.querySelector("img"), zoom.querySelector("img")];
    const retry = photoError.querySelector("button");
    const source = images[0].src;
    let attempt = 0;

    function updatePhoto() {
        if (!images.every(image => image.complete)) return;
        const unavailable = images.some(image => !image.naturalWidth);
        if (unavailable && zoom.matches(":popover-open")) zoom.hidePopover();
        cover.hidden = unavailable;
        photoError.hidden = !unavailable;
        retry.disabled = false;
    }

    retry.addEventListener("click", () => {
        retry.disabled = true;
        const url = source + "?retry=" + ++attempt;
        for (const image of images) image.src = url;
    });
    for (const image of images) {
        image.addEventListener("load", updatePhoto);
        image.addEventListener("error", updatePhoto);
    }
    updatePhoto();
}

// Only a seller's form submission starts a run. Keep that intent on this page.
let automatic = false;
let submittedToken = null;

function stopExecution() {
    automatic = false;
    submittedToken = null;
}

window.addEventListener("pagehide", stopExecution);
refresh.addEventListener("submit", () => { automatic = true; }, true);

refresh.addEventListener("htmx:beforeRequest", (event) => {
    const { requestConfig, elt } = event.detail;
    if (requestConfig.verb === "get") {
        // A delayed load may still fire after the retry button becomes visible.
        if (!elt.hidden && requestConfig.triggeringEvent?.type !== "click") event.preventDefault();
        return;
    }
    submittedToken = elt.elements.execution_token.value;
    const button = refresh.querySelector("#advance");
    button.disabled = true;
    button.textContent = document.querySelector("#guidance").dataset.action === "RETRY_PENDING"
        ? "Mencoba kembali…" : "Memeriksa foto berikutnya…";
    document.querySelector("#guidance p").textContent = "Harap tetap buka halaman ini selama pemeriksaan.";
});

// Wait until HTMX has installed the new form and all out-of-band updates.
refresh.addEventListener("htmx:afterSettle", (event) => {
    if (!automatic || event.target !== refresh) return;
    const state = refresh.querySelector("#updates").dataset.execution;
    if (state === "WAIT") {
        // An expired lease can make the same checkpoint eligible again.
        submittedToken = null;
        return;
    }
    const form = refresh.querySelector("form[hx-post]");
    if (form?.querySelector("#advance").disabled) return;
    if (state !== "READY" || !form || form.elements.execution_token.value === submittedToken) {
        stopExecution();
        return;
    }
    form.requestSubmit();
});

function pauseExecution(message) {
    stopExecution();
    const reload = refresh.querySelector("[hx-get]");
    if (!reload || !refresh.isConnected) return;
    const notice = refresh.querySelector("p");
    notice.textContent = message;
    notice.className = "mb-2 text-red-700";
    document.querySelector("#guidance p").textContent = "Pilih Muat ulang hasil untuk melihat perkembangan terbaru.";
    refresh.querySelector("form")?.remove();
    reload.hidden = false;
}

const disconnected = "Koneksi terputus. Periksa jaringan Anda.";
window.addEventListener("offline", () => {
    if (!refresh.isConnected || !refresh.querySelector("[hx-get]")) return;
    htmx.trigger(refresh, "htmx:abort");
    pauseExecution(disconnected);
});
refresh.addEventListener("htmx:sendError", () => pauseExecution(disconnected));
refresh.addEventListener("htmx:timeout", () => pauseExecution("Waktu tunggu habis. Hasil perlu diperbarui."));
refresh.addEventListener("htmx:sendAbort", () => pauseExecution("Permintaan terhenti. Hasil perlu diperbarui."));

refresh.addEventListener("htmx:afterRequest", (event) => {
    const { xhr, requestConfig, successful } = event.detail;
    // HTMX dispatches the specific network failure event next.
    if (xhr.status === 0) return;
    if (requestConfig.verb === "post" && [204, 409].includes(xhr.status)) {
        if (xhr.status === 409) stopExecution();
        const reload = refresh.querySelector("[hx-get]");
        // Wait for HTMX to release the shared request lock before reading the checkpoint.
        setTimeout(() => {
            if (reload.isConnected && reload.hidden) reload.click();
        }, 0);
        return;
    }
    if (successful) return;
    if ([401, 403, 404].includes(xhr.status)) {
        stopExecution();
        const notice = document.createElement("p");
        notice.setAttribute("role", "alert");
        notice.className = "panel col-span-full mt-5 p-4";
        notice.textContent = "Hasil pemeriksaan tidak tersedia.";
        document.querySelector("main").replaceChildren(notice);
        return;
    }
    pauseExecution(xhr.status === 503
        ? "Layanan sementara tidak tersedia."
        : "Pembaruan gagal. Hasil terakhir tetap ditampilkan.");
});

window.addEventListener("pageshow", (event) => {
    if (event.persisted) location.reload();
});
